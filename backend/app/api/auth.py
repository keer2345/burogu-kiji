from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, status
from sqlmodel import select

from app.config import ACCESS_TOKEN_EXPIRE_HOURS
from app.deps import CurrentUser, SessionDep
from app.models import User
from app.rate_limit import rate_limit
from app.schemas import LoginData, LoginRequest, LoginResponse, MeResponse, UserInfo
from app.security import (
    DUMMY_HASH,
    create_access_token,
    verify_and_upgrade,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["认证"])

# "用户不存在" 与 "密码错误" 必须返回完全一致的响应体与状态码，
# 否则调用方可以用它来枚举哪些用户名真实存在。
_INVALID_CREDENTIALS = "用户名或密码错误"


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_INVALID_CREDENTIALS,
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="账号密码登录",
    description="校验用户名密码，返回 JWT 与用户信息。",
    responses={
        401: {"description": "用户名或密码错误"},
        429: {"description": "请求过于频繁，按 Retry-After 等待后重试"},
    },
)
# 两个维度同时限制：
# - 同 IP 每分钟 5 次：挡住单个来源的暴力破解；
# - 同账号 5 分钟 20 次：即使攻击者换 IP，也没法对同一个账号无限试。
# 计数在进入函数体之前完成，成功登录后清零，账号是否存在不影响计数方式。
@rate_limit(
    per_ip=5,
    ip_window=60,
    per_account=20,
    account_window=300,
    account_key=lambda kwargs: kwargs["req"].username,
)
def login(req: LoginRequest, session: SessionDep, request: Request):
    user = session.exec(select(User).where(User.username == req.username)).first()

    if user is None:
        # 用户不存在时也跑一次哈希校验，让两条分支耗时接近，
        # 避免通过响应时间差推断用户名是否存在（时序侧信道）。
        verify_password(req.password, DUMMY_HASH)
        raise _invalid_credentials()

    matched, upgraded_hash = verify_and_upgrade(req.password, user.hashed_password)
    if not matched:
        raise _invalid_credentials()

    # 老 bcrypt 哈希在登录成功时自动升级为 Argon2（对用户无感）
    if upgraded_hash:
        user.hashed_password = upgraded_hash
        user.updated_at = datetime.now()
        session.add(user)
        session.commit()
        session.refresh(user)

    token = create_access_token(user.username)
    # expires 截到秒：前端用 new Date(expires) 解析，微秒位（如 .336128Z）
    # 在部分浏览器里不符合 ECMAScript 的日期格式，可能得到 Invalid Date。
    expires_at = (
        datetime.now(UTC) + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    ).replace(microsecond=0)
    return LoginResponse(
        data=LoginData.from_user(user, access_token=token, expires=expires_at)
    )


@router.get(
    "/me",
    response_model=MeResponse,
    summary="获取当前登录用户",
    description="凭 Authorization: Bearer <token> 获取自己的信息，可用于校验登录态。",
    responses={401: {"description": "缺少令牌、令牌无效或已过期"}},
)
def read_me(current_user: CurrentUser):
    return MeResponse(data=UserInfo.from_user(current_user))
