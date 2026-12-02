import logging
import os
import urllib.parse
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
# 限流计数存哪：
# - redis（默认）：多进程/多机共用一份额度，这是线上唯一正确的选择；
# - memory：进程内计数，额度会被 worker 数放大（见 app/rate_limit.py 的实测），
#   只留给「没有 Redis 的 CI / 离线自检」用。
# 拼错时直接抛错而不是悄悄退回 memory —— 静默失效比起不来更难查。
RATE_LIMIT_BACKEND = os.getenv("RATE_LIMIT_BACKEND", "redis").strip().lower()
if RATE_LIMIT_BACKEND not in {"redis", "memory"}:
    raise ValueError(
        f"RATE_LIMIT_BACKEND 只能是 redis 或 memory，当前是 {RATE_LIMIT_BACKEND!r}"
    )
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
# 验证码接口的按 IP 限流（次/分钟）。每请求都要生成一张 PNG 并往 Redis 写
# 一个键，成本远高于普通查询；限流既防刷也防把 Redis 打爆。
# 放配置里便于压测时临时放宽，不需要改代码。
CAPTCHA_RATE_LIMIT_PER_MINUTE = int(os.getenv("CAPTCHA_RATE_LIMIT_PER_MINUTE", "5"))

# GitHub OAuth（站点读者的「第三方登录」，与后台管理员账号体系互不相干）
#
# 同 OSS：缺配置时只有 GitHub 登录相关接口返回 503，不能让整个应用起不来。
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID", "").strip()
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET", "").strip()
GITHUB_OAUTH_CONFIGURED = bool(GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET)

# 登录成功后跳回的前端地址（前台博客，不在本仓库）。必须与 GitHub OAuth App
# 里登记的回调同源，否则浏览器会带着 token 跳到别处。
FRONTEND_ORIGIN = os.getenv("FRONTEND_ORIGIN", "https://boke.hiromu.top").rstrip("/")

# GitHub 登录令牌的有效期。读者身份不需要像管理员那样频繁重登，
# 但也不该永久有效；7 天与刷新令牌口径一致。
GITHUB_TOKEN_EXPIRE_DAYS = int(os.getenv("GITHUB_TOKEN_EXPIRE_DAYS", "7"))

# OAuth state 的有效期。state 用「时间戳 + HMAC」自签，不落库：
# 一次性存储（Redis）在多 worker 下要靠共享实例，而本项目默认单 worker，
# 自签方案既不需要额外依赖，多 worker 也天然一致。
GITHUB_OAUTH_STATE_TTL_SECONDS = int(os.getenv("GITHUB_OAUTH_STATE_TTL_SECONDS", "600"))

# 阿里云 OSS（图片上传）
#
# 这里用 os.getenv 而不是 os.environ[...]：缺键时 os.environ 直接 KeyError，
# 会让**整个应用起不来**，而 CI / 只跑接口回归的环境根本不需要 OSS。
# 缺配置时只有上传接口返回 503，其它功能照常。
OSS_ACCESS_KEY_ID = os.getenv("OSS_ACCESS_KEY_ID", "").strip()
OSS_ACCESS_KEY_SECRET = os.getenv("OSS_ACCESS_KEY_SECRET", "").strip()
OSS_BUCKET_NAME = os.getenv("OSS_BUCKET_NAME", "").strip()

# endpoint 必须带协议：oss2.Bucket 要 "https://oss-cn-beijing.aliyuncs.com"，
# 而 .env 里通常只写域名部分，这里统一补齐，两种写法都能用。
_raw_oss_endpoint = os.getenv("OSS_ENDPOINT", "").strip().rstrip("/")
OSS_ENDPOINT = (
    _raw_oss_endpoint
    if not _raw_oss_endpoint or "://" in _raw_oss_endpoint
    else f"https://{_raw_oss_endpoint}"
)

# 对外访问域名（CDN 或 bucket 域名），拼 URL 时要去掉尾部斜杠
OSS_CUSTOM_DOMAIN = os.getenv("OSS_CUSTOM_DOMAIN", "").strip().rstrip("/")

# 对象键前缀，规范成 "a/b/" 形态（两侧斜杠由这里统一处理，配置里写
# "uploads"、"/uploads"、"uploads/" 效果相同）；空表示直接放 bucket 根目录
_raw_oss_prefix = os.getenv("OSS_PREFIX", "").strip().strip("/")
OSS_PREFIX = f"{_raw_oss_prefix}/" if _raw_oss_prefix else ""

# 上传接口是否可用：关键项齐全才启用，缺项时接口返回 503 而不是在
# 上传到一半时抛一个看不出原因的 500
OSS_CONFIGURED = all(
    [
        OSS_ACCESS_KEY_ID,
        OSS_ACCESS_KEY_SECRET,
        OSS_BUCKET_NAME,
        OSS_ENDPOINT,
        OSS_CUSTOM_DOMAIN,
    ]
)

# 域名形态检查：把 OSS_CUSTOM_DOMAIN 写成区域域名（"https://oss-cn-shenzhen.
# aliyuncs.com"）是最容易踩的一脚 —— PutObject 照常成功，但拼出的图片 URL
# 少一层 bucket，浏览器拿到 400，表现为「上传成功、页面全裂」。
# 这里只在「域名与 endpoint 完全相同」时告警：自有 CDN 域名合法，不能一概而论。
if OSS_CONFIGURED:
    _domain_host = urllib.parse.urlsplit(OSS_CUSTOM_DOMAIN).netloc.lower()
    _endpoint_host = urllib.parse.urlsplit(OSS_ENDPOINT).netloc.lower()
    if _domain_host == _endpoint_host:
        logging.getLogger(__name__).warning(
            "OSS_CUSTOM_DOMAIN 是区域域名，缺 bucket 前缀：%s。"
            "图片 URL 会 400，请改成 https://%s.%s",
            OSS_CUSTOM_DOMAIN,
            OSS_BUCKET_NAME,
            _endpoint_host,
        )


def oss_public_url(key: str) -> str:
    """对象键 → 对外 URL。统一从这里拼，避免各处手写 f-string 漏掉斜杠。"""
    return f"{OSS_CUSTOM_DOMAIN}/{key.lstrip('/')}"
