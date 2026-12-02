"""进程内限流 —— 固定窗口计数，零外部依赖。

两层配合使用：

1. `AuthRateLimitMiddleware`：按客户端 IP 对整个 `/api/auth/*` 前缀做粗粒度限流，
   在路由匹配与依赖解析之前就挡掉高频请求（含 `/me`），成本极低；
2. `@rate_limit(...)` 装饰器：对单个端点做细粒度限流，支持「同 IP + 同账号」
   与「同账号跨 IP」两个维度，登录这类接口靠它挡住撞库。

**部署前提**：单进程。granian / uvicorn 默认只起 1 个 worker，此时计数是全局
准确的；多 worker 或多机部署时每个进程各自计数，实际额度会变成 limit × 进程数。
那种场景应把存储换成 Redis（slowapi 之类），接口形态可以保持不变。

多 worker 下额度到底漏多少，实测过（/api/auth/captcha，limit=5/分钟）：

- workers=1 → 第 6 次 429，成功 5 次；
- workers=2 → 成功 10 次（第 9 次起开始零星 429）；
- workers=4 → 成功 20 次。

也就是说**限流仍然生效，但额度被放大到 workers 倍**。还有一个更隐蔽的副作用：
HTTP/1.1 keep-alive 会把一条连接钉在同一个 worker 上，所以「单连接连续请求」
只消耗那一个 worker 的额度（仍是 5 次就 429），而「每次新连接」才能打满 5×N。
同一个客户端换个连接方式，感受到的额度就变了 —— 这也是不能靠调大 limit
去凑多 worker 的原因。
"""

import functools
import inspect
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.config import RATE_LIMIT_ENABLED, RATE_LIMIT_TRUST_PROXY

TOO_MANY_REQUESTS = "请求过于频繁，请稍后再试"

# 单个窗口最长按 1 小时保留，超过仍未被访问的键可以安全丢弃
_MAX_WINDOW = 3600.0


@dataclass(slots=True)
class _Bucket:
    """一个计数窗口：起点 + 次数。"""

    start: float
    count: int


class MemoryRateLimiter:
    """进程内固定窗口计数器。

    键是任意字符串（由调用方拼出 IP / 账号 / 路由等维度）。
    用固定窗口而不是滑动窗口：实现简单、内存占用恒定，
    边界处最多允许两倍突发，对登录限流来说完全可以接受。
    """

    def __init__(self, max_keys: int = 10_000) -> None:
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()
        self._max_keys = max_keys

    def hit(self, key: str, limit: int, window: float) -> tuple[bool, float]:
        """记一次命中。

        返回 (是否放行, 还需等待的秒数)。放行时等待秒数恒为 0。
        """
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

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear(self) -> None:
        """清空所有计数（测试用）。"""
        with self._lock:
            self._buckets.clear()

    def _purge(self, now: float) -> None:
        expired = [k for k, b in self._buckets.items() if now - b.start >= _MAX_WINDOW]
        for key in expired:
            del self._buckets[key]


# 进程级单例：中间件与装饰器共用一个存储，只是键前缀不同
limiter = MemoryRateLimiter()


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

    `reset_on_success=False` 留给**每次调用都算数**的写操作（点赞、收藏之类）：
    这类端点几乎总是正常返回，成功即清零等于完全没有限流 —— 计数永远停在 0，
    只有被拒的那一刻才短暂累积。关掉后额度只在窗口里自然过期，要按操作的
    真实上限来定 limit。
    """
    if not per_ip and not per_account:
        raise ValueError("rate_limit 至少需要配置 per_ip 或 per_account 之一")

    def decorator(func: Callable) -> Callable:
        scope = f"{func.__module__}.{func.__qualname__}"

        def _find_request(kwargs: dict[str, Any]) -> Request:
            request = next((v for v in kwargs.values() if isinstance(v, Request)), None)
            if request is None:
                raise RuntimeError(
                    f"{scope} 使用了 @rate_limit，但签名里没有 "
                    "`request: Request` 参数，无法获取客户端信息。"
                )
            return request

        def _guard(kwargs: dict[str, Any]) -> list[str]:
            """执行限流检查，返回本次命中的键（成功后用于清零）。"""
            if not RATE_LIMIT_ENABLED:
                return []

            request = _find_request(kwargs)
            ip = get_client_ip(request)
            keys: list[str] = []

            if per_ip:
                key = f"{scope}:ip:{ip}"
                allowed, retry_after = limiter.hit(key, per_ip, ip_window)
                if not allowed:
                    raise _too_many(retry_after)
                keys.append(key)

            account = account_key(kwargs) if account_key else None
            if per_account and account:
                key = f"{scope}:acct:{account}"
                allowed, retry_after = limiter.hit(key, per_account, account_window)
                if not allowed:
                    raise _too_many(retry_after)
                keys.append(key)

            return keys

        def _release(keys: list[str]) -> None:
            # 成功不清零时什么都不做：计数留给窗口自然过期
            if not reset_on_success:
                return
            for key in keys:
                limiter.reset(key)

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                keys = _guard(kwargs)
                result = await func(*args, **kwargs)
                _release(keys)
                return result

            return async_wrapper

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            keys = _guard(kwargs)
            result = func(*args, **kwargs)
            _release(keys)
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
            allowed, retry_after = limiter.hit(key, self.limit, self.window)
            if not allowed:
                return JSONResponse(
                    {"detail": TOO_MANY_REQUESTS},
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
                )
        return await call_next(request)


__all__ = [
    "AuthRateLimitMiddleware",
    "MemoryRateLimiter",
    "get_client_ip",
    "limiter",
    "rate_limit",
]
