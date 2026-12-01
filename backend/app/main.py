from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import api_router
from app.config import CORS_ORIGINS
from app.database import init_db
from app.rate_limit import AuthRateLimitMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI):
    print("---Burogu Kiji Start ... ---")
    init_db()
    yield
    print("---Burogu Kiji End ... ---")


app = FastAPI(
    title="Burogu Kiji Backend",
    version="1.0.0",
    lifespan=lifespan,
)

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


# todo

# 挂载 Vue 管理后台
admin_dist = Path(__file__).resolve().parent.parent / "admin" / "dist"
if admin_dist.exists():
    app.mount("/admin", StaticFiles(directory=str(admin_dist), html=True), name="admin")


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/routes")
def get_routes():
    return {"code": 0, "message": "success", "data": []}
