"""Redis 连接。

**同步客户端**：这个项目的数据访问层（SQLModel + Session）整体是同步的，
FastAPI 的 `def` 端点本身跑在线程池里，验证码顺路用同步 Redis 最自然。

**异步客户端**：只给运行在事件循环上的路径用 —— 限流中间件与 `async def`
端点。两者不能混用：在事件循环里调同步客户端，每个请求都会阻塞循环等 IO，
而限流恰好是每个请求都要过的路径。

连接**惰性建立**：模块导入时不连，避免只跑 /api/health、或本地没起 Redis 时
整个应用起不来。真正需要 Redis 的请求会拿到明确的错误，而不是启动就崩。
"""

import asyncio
import logging
import threading
import weakref

import redis
import redis.asyncio as aioredis

from app.config import REDIS_URL

logger = logging.getLogger(__name__)

# 连接与读写都设上限：Redis 卡住时不能让登录接口一起挂住。
# 2 秒足够本地/内网往返，超时应该视为故障而不是慢。
_TIMEOUT = 2.0

# 键名前缀（项目级约定）：本项目写入 Redis 的键一律以它开头，后面再接
# 「业务名:标识」。本机或共享实例上常有别的应用共用同一个 db0，
# 加了前缀才能放心用 `KEYS burogu:*` 查看/清理，也不会误删别人的键。
KEY_PREFIX = "burogu:"


def redis_key(*parts: str) -> str:
    """拼装带项目前缀的 Redis 键：`redis_key("captcha", cid)` → `burogu:captcha:<cid>`。

    统一走这个函数而不是到处手写 f-string，前缀以后要改只改一处。
    """
    return KEY_PREFIX + ":".join(p.strip(":") for p in parts if p)


_client: redis.Redis | None = None
_lock = threading.Lock()


def get_redis() -> redis.Redis:
    """返回全局复用的 Redis 客户端（首次调用时建立连接池）。"""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = redis.Redis.from_url(
                    REDIS_URL,
                    decode_responses=True,
                    socket_timeout=_TIMEOUT,
                    socket_connect_timeout=_TIMEOUT,
                    health_check_interval=30,
                )
    return _client


def close_redis() -> None:
    """释放同步连接池（应用关闭时调用）。"""
    global _client
    with _lock:
        if _client is not None:
            try:
                _client.close()
            except Exception as exc:  # noqa: BLE001 - 关闭失败不该影响退出
                logger.warning("关闭 Redis 连接失败：%s", exc)
            _client = None


_async_clients: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def get_async_redis() -> aioredis.Redis:
    """返回**当前事件循环**的异步客户端（首次使用时建立连接池）。

    只给中间件与 `async def` 端点用，理由见模块开头的说明。

    为什么按事件循环分池，而不是一个全局单例：redis-py 的连接对象绑定在创建
    它的事件循环上，跨循环复用会抛 `attached to a different loop`。生产环境
    只有一个循环，等价于单例；但测试里每个 `TestClient` / `asyncio.run()`
    都会新开一个循环，全局单例在第二个用例就炸。用 WeakKeyDictionary 让旧
    循环的池跟着循环一起被回收，不会在测试进程里越攒越多。
    """
    loop = asyncio.get_running_loop()
    client = _async_clients.get(loop)
    if client is None:
        client = aioredis.Redis.from_url(
            REDIS_URL,
            decode_responses=True,
            socket_timeout=_TIMEOUT,
            socket_connect_timeout=_TIMEOUT,
            health_check_interval=30,
        )
        _async_clients[loop] = client
    return client


async def close_async_redis() -> None:
    """释放当前事件循环的连接池（应用关闭时调用）。"""
    client = _async_clients.pop(asyncio.get_running_loop(), None)
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:  # noqa: BLE001 - 关闭失败不该影响退出
            logger.warning("关闭 Redis 异步连接失败：%s", exc)


def redis_status() -> str:
    """探测 Redis 可用性，用于启动日志。不抛异常，返回人类可读的一行。"""
    try:
        get_redis().ping()
    except Exception as exc:  # noqa: BLE001 - 启动探测只做展示
        logger.warning("Redis 不可用（%s）：图形验证码将无法使用", exc)
        return f"不可用（{type(exc).__name__}）"
    return f"已连接（{_mask(REDIS_URL)}）"


def _mask(url: str) -> str:
    """隐藏 URL 里的密码，避免把凭据打进日志。"""
    if "@" not in url:
        return url
    scheme, rest = url.split("://", 1) if "://" in url else ("", url)
    credentials, host = rest.rsplit("@", 1)
    if ":" in credentials:
        user = credentials.split(":", 1)[0]
        credentials = f"{user}:***"
    return f"{scheme}://{credentials}@{host}" if scheme else f"{credentials}@{host}"
