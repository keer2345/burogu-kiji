import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.admin_static import AdminStaticFiles
from app.api import api_router
from app.cache import close_async_redis, close_redis, redis_status
from app.config import CORS_ORIGINS
from app.database import init_db
from app.errors import install_error_handlers
from app.rate_limit import AuthRateLimitMiddleware
from app.token_revocation import revocation_store

# ASGI 服务器（uvicorn / granian）只给自己的 logger 配 handler，app.* 的日志
# 默认没有出口 —— 之前加的 logger.warning（令牌校验失败、限流触发、吊销名单
# 损坏）在本机一条都打不出来。这里补一个根 handler。
#
# 服务器的 logger 都是 propagate=False（granian 的访问日志更是直接从 Rust 侧
# 打到 stdout），不会因此重复输出。注意由此产生的两路输出：本行以下的
# app.* 日志走 stderr（basicConfig 的默认），granian 自己的 INFO / 访问日志走
# stdout —— 用 `> 文件` 只收 stdout 时看不到应用日志，重定向时别只收一路。
#
# LOG_LEVEL 可覆盖，默认 INFO。
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("---Burogu Kiji Start ... ---")
    init_db()
    # 令牌过期之后，它的吊销记录就没有意义了，启动时清一遍防止文件无限增长
    revocation_store.purge()
    logger.info(
        "令牌吊销名单：%s（当前 %d 条）",
        revocation_store.path,
        revocation_store.count(),
    )
    # 图形验证码依赖 Redis。探测一次并打出来：没起来时启动日志就能看到，
    # 不用等用户点登录才 503。
    print(f"--- Redis：{redis_status()} ---")
    yield
    # 限流中间件用的是异步客户端，和同步连接池分开关（异步池只能在事件循环里关）
    await close_async_redis()
    close_redis()
    print("---Burogu Kiji End ... ---")


app = FastAPI(
    title="Burogu Kiji Backend",
    version="1.0.0",
    lifespan=lifespan,
)

# 错误响应统一成 {code, message, data}，与成功响应同一套信封。
# 必须在挂路由之前注册 —— 注册的是异常处理器，越早越不会漏。
# 详见 app/errors.py 开头对「为什么状态码不动、只统一响应体」的说明。
install_error_handlers(app)

# 注意顺序：Starlette 后注册的中间件在外层。限流先注册、CORS 后注册，
# 这样 CORS 位于最外层 —— 限流返回的 429 也会带上跨域头，
# 前端才能读到真实状态码，而不是一个看不出原因的 CORS 错误。
app.add_middleware(AuthRateLimitMiddleware, limit=60, window=60)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 一行挂载所有 API 路由
app.include_router(api_router)


# 挂载上传文件目录
uploads_dir = Path(__file__).resolve().parent.parent / "uploads"
uploads_dir.mkdir(exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(uploads_dir)), name="uploads")


# 挂载 Vue 管理后台
admin_dist = Path(__file__).resolve().parent.parent / "admin" / "dist"
if admin_dist.exists():
    app.mount(
        "/admin",
        AdminStaticFiles(directory=str(admin_dist), html=True),
        name="admin",
    )


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/routes")
def get_routes():
    return {"code": 0, "message": "success", "data": []}
