"""限流 —— Redis 固定窗口计数，多进程共用同一份额度。

为什么不再用进程内存：进程内存的计数每个 worker 各一份，额度会被 worker 数
直接放大。实测（`/api/auth/captcha`，limit=5/分钟）：

    workers=1 → 第 6 次 429，成功 5 次
    workers=2 → 成功 10 次
    workers=4 → 成功 20 次

而且 HTTP/1.1 keep-alive 会把一条连接钉在同一个 worker 上，所以「单连接连续
请求」仍是 5 次就 429、「每次新连接」才能打满 5×N —— 同一个客户端换个连接
方式，感受到的额度就变了。要「同 IP 每分钟 5 次」在多 worker 下成立，计数
必须放到进程外。进程内版本保留为 `RATE_LIMIT_BACKEND=memory`，只给没有 Redis
的 CI / 离线自检用。

两层配合使用（与之前一致）：

1. `AuthRateLimitMiddleware`：按客户端 IP 对整个 `/api/auth/*` 前缀做粗粒度
   限流，在路由匹配与依赖解析之前就挡掉高频请求（含 `/me`），成本极低；
2. `@rate_limit(...)` 装饰器：对单个端点做细粒度限流，支持「同 IP + 同账号」
   与「同账号跨 IP」两个维度，登录这类接口靠它挡住撞库。

实现上的四个决定：

- **固定窗口 + Lua 原子化**。`INCR` 与「首次设置过期」必须在一次往返里完成：
  拆成两条命令时，进程若在中间退出，会留下「有计数、无过期」的键，那个 IP
  就永久被限（或永久不限）。脚本顺带返回剩余 TTL，正好填 `Retry-After`。
- **键名统一走 `redis_key()`**：`burogu:rl:<模块.函数>:ip:<ip>`。与验证码等
  其它键同一个前缀，`KEYS burogu:rl:*` 就能观察/清理，不会碰到别人的数据。
- **两套客户端**：`def` 端点跑在线程池里，用同步客户端最省事；中间件与
  `async def` 端点跑在事件循环上，必须用 `redis.asyncio` —— 限流是每个请求
  都要过的路径，在那里同步等 Redis 比限流本身更伤吞吐。
- **Redis 抖动时退化为进程内计数**：放行等于关掉防护，全拒等于把站点打成
  503，两者都比「各进程各算一份」更糟。退化本身会打一条日志（按 30 秒节流），
  否则故障期间每个请求刷一行，日志反而没法看。
"""

import functools
import inspect
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status
from redis.exceptions import RedisError
from starlette.middleware.base import BaseHTTPMiddleware

from app.cache import get_async_redis, get_redis, redis_key
from app.config import RATE_LIMIT_BACKEND, RATE_LIMIT_ENABLED, RATE_LIMIT_TRUST_PROXY
from app.errors import error_response

logger = logging.getLogger(__name__)

TOO_MANY_REQUESTS = "请求过于频繁，请稍后再试"

# 单个窗口最长按 1 小时保留，超过仍未被访问的键可以安全丢弃（仅内存后端用）
_MAX_WINDOW = 3600.0

# 固定窗口计数脚本。返回 {是否放行, 剩余毫秒}：
#   1) INCR 后如果是新键，立刻设置过期 —— 窗口从**第一次**请求开始算；
#   2) 若键存在却没有 TTL（被外部改过、或历史脏数据），补一次，避免永久计数；
#   3) 超过阈值返回剩余 TTL，调用方据此填 Retry-After。
_COUNTER_SCRIPT = """
local key = KEYS[1]
local limit = tonumber(ARGV[1])
local window_ms = tonumber(ARGV[2])
local count = redis.call('INCR', key)
if count == 1 then
  redis.call('PEXPIRE', key, window_ms)
end
local ttl = redis.call('PTTL', key)
if ttl < 0 then
  redis.call('PEXPIRE', key, window_ms)
  ttl = window_ms
end
if count > limit then
  return {0, ttl}
end
return {1, 0}
"""

# Redis 故障时的日志节流（秒）
_DEGRADE_LOG_INTERVAL = 30.0


@dataclass(slots=True)
class _Bucket:
    """一个计数窗口：起点 + 次数（仅内存后端）。"""

    start: float
    count: int


class MemoryRateLimiter:
    """进程内固定窗口计数器 —— **只用于没有 Redis 的 CI / 离线自检**。

    键是任意字符串（由调用方拼出 IP / 账号 / 路由等维度）。
    用固定窗口而不是滑动窗口：实现简单、内存占用恒定，
    边界处最多允许两倍突发，对登录限流来说完全可以接受。

    注意：它的计数**不能跨进程共享**，多 worker 下额度会变成 limit × 进程数。
    """

    def __init__(self, max_keys: int = 10_000) -> None:
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str, limit: int, window: float) -> tuple[bool, float]:
        """记一次命中。返回 (是否放行, 还需等待的秒数)；放行时等待秒数为 0。"""
        now = time.monotonic()
        with self._lock:
            # 防止被大量不同 IP 撑爆内存：超阈值才做一次全量清理
            if len(self._buckets) > self._max_keys:
                self._purge(now)

            bucket = self._buckets.get(key)
            if bucket is None or now - bucket.start >= window:
                self._buckets[key] = _Bucket(now, 1)
                return True, 0.0
            if bucket.count >= limit:
                return False, window - (now - bucket.start)
            bucket.count += 1
            return True, 0.0

    async def ahit(self, key: str, limit: int, window: float) -> tuple[bool, float]:
        """异步入口：内存计数本来就没有 IO，直接复用同步实现。"""
        return self.hit(key, limit, window)

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    async def areset(self, key: str) -> None:
        self.reset(key)

    def clear(self) -> None:
        """清空所有计数（测试用）。"""
        with self._lock:
            self._buckets.clear()

    def _purge(self, now: float) -> None:
        expired = [k for k, b in self._buckets.items() if now - b.start >= _MAX_WINDOW]
        for key in expired:
            del self._buckets[key]


class RedisRateLimiter:
    """Redis 固定窗口计数器 —— 多进程/多机共用一份计数。

    对外签名与 `MemoryRateLimiter` 完全一致，`rate_limit` 装饰器与中间件
    不关心实际用的是哪一个。
    """

    # 键名里的业务段：`burogu:rl:...`
    _NS = "rl"

    def __init__(self) -> None:
        self._fallback = MemoryRateLimiter()
        # (客户端, 已注册的脚本)：客户端可能被 close_redis() 重建，
        # 届时脚本对象绑的是旧连接池，必须重新注册
        self._sync_script: tuple[Any, Any] | None = None
        self._async_script: tuple[Any, Any] | None = None
        self._degraded_at = 0.0

    # ---------------------------------------------------------------- 内部
    def _key(self, key: str) -> str:
        return redis_key(self._NS, key)

    def _sync(self) -> Any:
        client = get_redis()
        if self._sync_script is None or self._sync_script[0] is not client:
            self._sync_script = (client, client.register_script(_COUNTER_SCRIPT))
        return self._sync_script[1]

    def _async(self) -> Any:
        client = get_async_redis()
        if self._async_script is None or self._async_script[0] is not client:
            self._async_script = (client, client.register_script(_COUNTER_SCRIPT))
        return self._async_script[1]

    def _degraded(self, key: str, limit: int, window: float, exc: Exception) -> Any:
        """Redis 不可用时的兜底：退回进程内计数，并节流地记一条日志。"""
        now = time.monotonic()
        if now - self._degraded_at > _DEGRADE_LOG_INTERVAL:
            self._degraded_at = now
            logger.warning(
                "限流计数读取 Redis 失败（%s: %s），暂时退化为进程内计数，"
                "多进程下额度将不再准确",
                type(exc).__name__,
                exc,
            )
        return self._fallback.hit(key, limit, window)

    @staticmethod
    def _unpack(result: list[int]) -> tuple[bool, float]:
        allowed, ttl_ms = int(result[0]), int(result[1])
        return bool(allowed), 0.0 if allowed else max(ttl_ms, 0) / 1000

    # ---------------------------------------------------------------- 对外
    def hit(self, key: str, limit: int, window: float) -> tuple[bool, float]:
        try:
            result = self._sync()(
                keys=[self._key(key)], args=[int(limit), int(window * 1000)]
            )
        except RedisError as exc:
            return self._degraded(key, limit, window, exc)
        return self._unpack(result)

    async def ahit(self, key: str, limit: int, window: float) -> tuple[bool, float]:
        try:
            result = await self._async()(
                keys=[self._key(key)], args=[int(limit), int(window * 1000)]
            )
        except RedisError as exc:
            return self._degraded(key, limit, window, exc)
        return self._unpack(result)

    def reset(self, key: str) -> None:
        """清零某个键（登录成功时用）。失败只记 debug：少清一次不影响正确性。"""
        try:
            get_redis().delete(self._key(key))
        except RedisError as exc:  # pragma: no cover - 故障路径
            logger.debug("清零限流键失败：%s", exc)

    async def areset(self, key: str) -> None:
        try:
            await get_async_redis().delete(self._key(key))
        except RedisError as exc:  # pragma: no cover - 故障路径
            logger.debug("清零限流键失败：%s", exc)

    def clear(self) -> None:
        """删掉本前缀下所有计数 —— **只给测试脚本用**，不要放进业务代码。"""
        client = get_redis()
        for key in client.scan_iter(match=redis_key(self._NS, "*"), count=500):
            client.delete(key)


def get_client_ip(request: Request) -> str:
    """取客户端 IP。

    默认只信任 TCP 对端地址（`request.client.host`）。只有显式设置
    `RATE_LIMIT_TRUST_PROXY=true` 时才读 `X-Forwarded-For` 的第一段 ——
    该头客户端可以随便伪造，盲信等于把限流开关交给攻击者。
    """
    if RATE_LIMIT_TRUST_PROXY:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _too_many(retry_after: float) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=TOO_MANY_REQUESTS,
        headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
    )


# 进程级单例：中间件与装饰器共用一个实例，只是键前缀不同。
# 默认走 Redis；没有 Redis 的 CI 用 RATE_LIMIT_BACKEND=memory 切回进程内计数。
limiter: RedisRateLimiter | MemoryRateLimiter = (
    MemoryRateLimiter() if RATE_LIMIT_BACKEND == "memory" else RedisRateLimiter()
)


def rate_limit(
    *,
    per_ip: int | None = None,
    ip_window: float = 60.0,
    per_account: int | None = None,
    account_window: float = 300.0,
    account_key: Callable[[dict[str, Any]], str | None] | None = None,
    reset_on_success: bool = True,
) -> Callable:
    """端点级限流装饰器。

    用法（被装饰的端点必须声明 `request: Request` 参数，FastAPI 会注入）::

        @router.post("/login")
        @rate_limit(
            per_ip=5, ip_window=60,                  # 同 IP 每分钟 5 次
            per_account=20, account_window=300,      # 同账号 5 分钟 20 次（跨 IP）
            account_key=lambda kwargs: kwargs["req"].username,
        )
        def login(req: LoginRequest, session: SessionDep, request: Request): ...

    计数在进入端点之前完成，因此无论账号是否存在、密码对不对都会被计数，
    不会因为 429 的时机差异泄漏「用户名是否存在」。

    校验通过（端点正常返回）时会把相关计数清零 —— 这适合「只有失败才该被计数」
    的认证场景：合法用户偶尔输错几次、随后登录成功，不该继续背着前面的失败次数。

    `reset_on_success=False` 留给**每次调用都算数**的写操作（点赞、上传、验证码
    之类）：这类端点几乎总是正常返回，成功即清零等于完全没有限流 —— 计数永远
    停在 0，只有被拒的那一刻才短暂累积。关掉后额度只在窗口里自然过期，
    要按操作的真实上限来定 limit。
    """
    if not per_ip and not per_account:
        raise ValueError("rate_limit 至少需要配置 per_ip 或 per_account 之一")

    def decorator(func: Callable) -> Callable:
        scope = f"{func.__module__}.{func.__qualname__}"

        def _plan(kwargs: dict[str, Any]) -> list[tuple[str, int, float]]:
            """算出这次请求要计哪些键 —— 同步/异步两条路径共用同一套键规则。"""
            request = next((v for v in kwargs.values() if isinstance(v, Request)), None)
            if request is None:
                raise RuntimeError(
                    f"{scope} 使用了 @rate_limit，但签名里没有 "
                    "`request: Request` 参数，无法获取客户端信息。"
                )

            plan: list[tuple[str, int, float]] = []
            if per_ip:
                plan.append((f"{scope}:ip:{get_client_ip(request)}", per_ip, ip_window))

            account = account_key(kwargs) if account_key else None
            if per_account and account:
                plan.append((f"{scope}:acct:{account}", per_account, account_window))
            return plan

        def _check_sync(plan: list[tuple[str, int, float]]) -> list[str]:
            for key, limit, window in plan:
                allowed, retry_after = limiter.hit(key, limit, window)
                if not allowed:
                    raise _too_many(retry_after)
            return [key for key, _, _ in plan]

        async def _check_async(plan: list[tuple[str, int, float]]) -> list[str]:
            for key, limit, window in plan:
                allowed, retry_after = await limiter.ahit(key, limit, window)
                if not allowed:
                    raise _too_many(retry_after)
            return [key for key, _, _ in plan]

        def _release_sync(keys: list[str]) -> None:
            # 成功不清零时什么都不做：计数留给窗口自然过期
            if not reset_on_success:
                return
            for key in keys:
                limiter.reset(key)

        async def _release_async(keys: list[str]) -> None:
            if not reset_on_success:
                return
            for key in keys:
                await limiter.areset(key)

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                keys: list[str] = []
                if RATE_LIMIT_ENABLED:
                    keys = await _check_async(_plan(kwargs))
                result = await func(*args, **kwargs)
                if RATE_LIMIT_ENABLED:
                    await _release_async(keys)
                return result

            return async_wrapper

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            keys: list[str] = []
            if RATE_LIMIT_ENABLED:
                keys = _check_sync(_plan(kwargs))
            result = func(*args, **kwargs)
            if RATE_LIMIT_ENABLED:
                _release_sync(keys)
            return result

        return sync_wrapper

    return decorator


class AuthRateLimitMiddleware(BaseHTTPMiddleware):
    """对 `/api/auth/*` 做按 IP 的粗粒度限流。

    放在中间件层而不是逐端点装饰的意义：请求在进入路由、依赖注入、
    数据库会话创建之前就被拒掉，被刷时不会浪费连接池和 CPU。

    注意注册顺序：`main.py` 里必须先 add 本中间件、再 add CORS，
    这样 CORS 才在最外层 —— 否则 429 响应不带跨域头，浏览器里
    前端只能看到 CORS 报错，拿不到真实状态码。
    """

    def __init__(
        self,
        app: Any,
        *,
        limit: int = 60,
        window: float = 60.0,
        path_prefix: str = "/api/auth/",
    ) -> None:
        super().__init__(app)
        self.limit = limit
        self.window = window
        self.path_prefix = path_prefix

    async def dispatch(self, request: Request, call_next: Callable) -> Any:
        if RATE_LIMIT_ENABLED and request.url.path.startswith(self.path_prefix):
            key = f"middleware:{self.path_prefix}:{get_client_ip(request)}"
            allowed, retry_after = await limiter.ahit(key, self.limit, self.window)
            if not allowed:
                # 走统一的错误信封。这里的响应由中间件直接返回，不经过异常
                # 处理器 —— 忘记统一的话，中间件限流仍然是 {"detail": ...}，
                # 而装饰器限流是信封，同一种 429 两种形状。
                return error_response(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    TOO_MANY_REQUESTS,
                    headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
                )
        return await call_next(request)


__all__ = [
    "AuthRateLimitMiddleware",
    "MemoryRateLimiter",
    "RedisRateLimiter",
    "get_client_ip",
    "limiter",
    "rate_limit",
]
