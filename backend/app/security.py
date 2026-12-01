"""密码哈希与 JWT 签发/校验 —— 认证相关的密码学操作统一收敛在这里。

密码哈希用 pwdlib（FastAPI 官方文档当前推荐的库）：
- 新哈希一律用 **Argon2id**（Password Hashing Competition 冠军算法，抗 GPU/ASIC
  暴力破解优于 bcrypt，且没有 bcrypt 的 72 字节长度截断问题）；
- 同时保留 **Bcrypt** 作为第二顺位校验器，用于兼容历史 bcrypt 哈希
  （库里已有的 `$2b$` 账号照常能登录），登录成功时自动升级为 Argon2。
  BcryptHasher 依赖 `bcrypt` 包，pyproject 中已声明 `pwdlib[argon2,bcrypt]`。

JWT 用 PyJWT（HS256），密钥取 .env 的 SECRET_KEY。
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from warnings import warn

import jwt
from pwdlib import PasswordHash, exceptions
from pwdlib.hashers import argon2, bcrypt

from app.config import ACCESS_TOKEN_EXPIRE_HOURS, ALGORITHM, SECRET_KEY

# HS256 的密钥短于 256 bit 时签名强度会被削弱，PyJWT 也会对每次签/验发警告。
# 这里在启动时提示一次可执行的修复方式，避免刷屏且没人看懂。
if len(SECRET_KEY.encode()) < 32:
    warn(
        f"SECRET_KEY 只有 {len(SECRET_KEY.encode())} 字节，HS256 建议至少 32 字节。"
        "可用 `openssl rand -hex 32` 生成新值写入 backend/.env"
        "（会让已签发的 token 失效）。",
        stacklevel=1,
    )

# 顺序即优先级：hash() 只用第一个（Argon2），verify() 按顺序逐个尝试。
_password_hash = PasswordHash((argon2.Argon2Hasher(), bcrypt.BcryptHasher()))

# 用户不存在时拿它"陪跑"一次校验，让两条分支耗时接近，
# 避免通过响应时间差异枚举出哪些用户名真实存在。
# 每个进程启动时随机生成，不写死在源码里。
DUMMY_HASH = _password_hash.hash("dummy-password-for-timing-equalization")


def hash_password(plain_password: str) -> str:
    """生成密码哈希（Argon2id）。"""
    return _password_hash.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """校验密码。哈希格式损坏、算法不可用等情况一律按"不匹配"处理，不抛 500。"""
    try:
        return _password_hash.verify(plain_password, hashed_password)
    except exceptions.PwdlibError:
        return False


def verify_and_upgrade(
    plain_password: str, hashed_password: str
) -> tuple[bool, str | None]:
    """校验密码，并在需要时顺带返回升级后的哈希。

    返回 (是否匹配, 新哈希)。新哈希为 None 表示无需更新（已经是当前算法的最优参数）；
    不为 None 时应由调用方写回数据库（典型场景：老 bcrypt 账号登录后自动转 Argon2）。
    """
    try:
        return _password_hash.verify_and_update(plain_password, hashed_password)
    except exceptions.PwdlibError:
        return False, None


def create_access_token(subject: str, expires_delta: timedelta | None = None) -> str:
    """签发访问令牌。

    subject 用 username（人类可读，方便排查；且 username 有唯一索引）。
    载荷含 iat / exp，PyJWT 在 decode 时会自动校验过期。
    """
    now = datetime.now(UTC)
    expire = now + (expires_delta or timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS))
    payload: dict[str, Any] = {"sub": subject, "iat": now, "exp": expire}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    """解码并校验令牌。签名错误、格式错误、已过期都会抛 jwt.PyJWTError。"""
    return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
