"""公共依赖 —— 统一从这里导入 SessionDep / CurrentUser / get_current_user"""

import logging
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlmodel import Session, select

from app.database import get_session
from app.models import User
from app.security import decode_access_token

logger = logging.getLogger(__name__)

# 数据库会话依赖。
# 用 Annotated 而不是 `session: Session = Depends(get_session)`：
# 1. 依赖声明在类型注解里而非参数默认值，不会触发 ruff B008
#    （"Do not perform function call in argument defaults"）；
# 2. 是 FastAPI 0.95+ 官方推荐写法，可复用，类型检查器也能正确识别。
# 用 PEP 695 的 `type` 语句声明别名（Python 3.12+）：IDE 能识别为类型别名，
# 不会误报 "Variable not allowed in type expression"，也满足 ruff UP040。
type SessionDep = Annotated[Session, Depends(get_session)]

# 从请求头 `Authorization: Bearer <token>` 取令牌。
# auto_error=False 是为了自己抛 401 并带上 WWW-Authenticate 头：
# HTTPBearer 默认在缺少/格式错误时返回 403，而语义上这属于认证失败（401）。
bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    bearerFormat="JWT",
    description="登录接口返回的 access_token",
)
type BearerDep = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)]


def _unauthorized(detail: str = "登录状态无效或已过期") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(credentials: BearerDep, session: SessionDep) -> User:
    """从 Bearer 令牌解析出当前用户。

    任何一步失败（无令牌 / 签名错 / 已过期 / 用户被删）统一返回 401，
    不区分具体原因，避免向调用方泄漏"令牌有效但用户不存在"这类信息。
    具体原因只写服务端日志：排查时看得到，攻击者看不到。
    """
    if credentials is None:
        raise _unauthorized("缺少访问令牌")

    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.PyJWTError as exc:
        # 最常见的两种：ExpiredSignatureError（过期）、
        # InvalidSignatureError（SECRET_KEY 换过，旧 token 全部失效）
        logger.warning("令牌校验失败：%s - %s", type(exc).__name__, exc)
        raise _unauthorized() from None

    username = payload.get("sub")
    if not isinstance(username, str) or not username:
        raise _unauthorized()

    user = session.exec(select(User).where(User.username == username)).first()
    if user is None:
        logger.warning("令牌有效，但用户已不存在：%r", username)
        raise _unauthorized()
    return user


type CurrentUser = Annotated[User, Depends(get_current_user)]

__all__ = [
    "BearerDep",
    "CurrentUser",
    "SessionDep",
    "bearer_scheme",
    "get_current_user",
    "get_session",
]
