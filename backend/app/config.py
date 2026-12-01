import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # ./backend
load_dotenv(BASE_DIR / ".env", override=True)  # ./backend/.env

DATABASE_URL = os.environ["DATABASE_URL"]
SECRET_KEY = os.environ["SECRET_KEY"]
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_HOURS = 72
# 刷新令牌有效期。前端「记住我」默认 7 天，保持一致。
# 刷新接口会成对下发新的刷新令牌，但服务端不存状态，
# 旧刷新令牌在自身过期前仍可用（要真正吊销需引入 jti + 存储）。
REFRESH_TOKEN_EXPIRE_DAYS = 7

CORS_ORIGINS = os.getenv(
    "CORS_ORIGINS",
    "http://localhost:3000,http://localhost:5173,https://boke.hiromu.top",
).split(",")


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# 限流开关。压测或本地调试时可以 RATE_LIMIT_ENABLED=false 关掉。
RATE_LIMIT_ENABLED = _env_flag("RATE_LIMIT_ENABLED", True)
# 是否信任反向代理传来的 X-Forwarded-For。
# 只有确实部署在 Nginx 等代理后面时才开启：否则客户端可以伪造该头绕过限流。
RATE_LIMIT_TRUST_PROXY = _env_flag("RATE_LIMIT_TRUST_PROXY", False)

# GitHub OAuth
GITHUB_CLIENT_ID = os.environ.get("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET = os.environ.get("GITHUB_CLIENT_SECRET", "")

# 阿里云 OSS 配置
OSS_ACCESS_KEY_ID = os.environ["OSS_ACCESS_KEY_ID"]
OSS_ACCESS_KEY_SECRET = os.environ["OSS_ACCESS_KEY_SECRET"]
OSS_BUCKET_NAME = os.environ["OSS_BUCKET_NAME"]
OSS_ENDPOINT = os.environ["OSS_ENDPOINT"]
OSS_CUSTOM_DOMAIN = os.environ["OSS_CUSTOM_DOMAIN"]
OSS_PREFIX = os.environ["OSS_PREFIX"]
