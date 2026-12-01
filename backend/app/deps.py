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
from app.token_revocation import is_token_revoked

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

    任何一步失败（无令牌 / 签名错 / 已过期 / 已被吊销 / 用户被删）统一返回 401，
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

    # 吊销校验：登出、刷新轮换之后的旧令牌，签名和有效期都还成立，
    # 只能靠 jti 名单否掉。没有 jti 的令牌无从判断是否被吊销，
    # 一律拒掉 —— 现在的签发逻辑必然带 jti，缺它只能说明是伪造或极旧的令牌。
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        logger.warning("令牌缺少 jti 声明，无法校验吊销状态：sub=%r", username)
        raise _unauthorized()
    if is_token_revoked(jti):
        logger.info("已吊销的访问令牌被使用：sub=%r jti=%s", username, jti)
        raise _unauthorized()

    user = session.exec(select(User).where(User.username == username)).first()
    if user is None:
        logger.warning("令牌有效，但用户已不存在：%r", username)
        raise _unauthorized()
    return user


type CurrentUser = Annotated[User, Depends(get_current_user)]


def get_current_user_optional(
    credentials: BearerDep, session: SessionDep
) -> User | None:
    """同 get_current_user，但"没带令牌/令牌无效"时返回 None 而不是 401。

    用在「登录与否都能访问、但可见内容不同」的端点上，例如文章列表：
    匿名只能看已发布，登录后（后台）能看草稿。
    令牌无效时按匿名处理，不报错 —— 公开页面不该因为令牌过期变成一片 401。
    """
    if credentials is None:
        return None
    try:
        return get_current_user(credentials, session)
    except HTTPException:
        return None


type OptionalUser = Annotated[User | None, Depends(get_current_user_optional)]

__all__ = [
    "BearerDep",
    "CurrentUser",
    "OptionalUser",
    "SessionDep",
    "bearer_scheme",
    "get_current_user",
    "get_current_user_optional",
    "get_session",
]
