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
# 刷新接口会成对下发新的刷新令牌，旧刷新令牌同时被记入吊销名单（见下）。
REFRESH_TOKEN_EXPIRE_DAYS = 7

# 令牌吊销名单的落地文件。JWT 本身无法撤回，登出与刷新轮换时把 jti 记进来，
# 鉴权时比对即可实现「退出即失效」。
# 默认放在 backend/data/ 下（已被 .gitignore 忽略）；部署到容器里时请挂载
# 持久卷或把 TOKEN_REVOCATION_FILE 指到持久路径，否则重启容器会丢名单。
TOKEN_REVOCATION_FILE = Path(
    os.getenv(
        "TOKEN_REVOCATION_FILE",
        str(BASE_DIR / "data" / "token_revocations.json"),
    )
)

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

# Redis：图形验证码等临时数据的存储。
# 密码等凭据不要写进代码，放 .env（该文件已被 .gitignore 忽略），
# 例如 REDIS_URL=redis://:密码@127.0.0.1:6379/0
REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")

# 图形验证码。关掉后登录不再校验验证码（仅本地调试或自动化测试使用）。
CAPTCHA_ENABLED = _env_flag("CAPTCHA_ENABLED", True)
# 有效期：超过这个时间未使用即失效（Redis TTL 自动清理）。
# 太短用户来不及输入，太长等于给撞库留时间窗；120 秒是常见取值。
CAPTCHA_TTL_SECONDS = int(os.getenv("CAPTCHA_TTL_SECONDS", "120"))
# 字符个数。4 位 32 字符表 ≈ 100 万种组合，配合 120 秒过期与登录限流足够。
CAPTCHA_LENGTH = int(os.getenv("CAPTCHA_LENGTH", "4"))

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
