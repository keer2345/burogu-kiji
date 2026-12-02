import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi import APIRouter, HTTPException, Request, status
from redis.exceptions import RedisError
from sqlmodel import select

from app.captcha import consume_captcha, create_captcha
from app.config import (
    ACCESS_TOKEN_EXPIRE_HOURS,
    CAPTCHA_ENABLED,
    CAPTCHA_RATE_LIMIT_PER_MINUTE,
    CAPTCHA_TTL_SECONDS,
    REFRESH_TOKEN_EXPIRE_DAYS,
)
from app.deps import BearerDep, CurrentUser, SessionDep
from app.models import User
from app.rate_limit import rate_limit
from app.schemas import (
    CaptchaData,
    CaptchaResponse,
    LoginData,
    LoginRequest,
    LoginResponse,
    LogoutData,
    LogoutRequest,
    LogoutResponse,
    MeResponse,
    RefreshRequest,
    UserInfo,
)
from app.security import (
    DUMMY_HASH,
    create_access_token,
    create_refresh_token,
    decode_access_token,
    decode_refresh_token,
    verify_and_upgrade,
    verify_password,
)
from app.token_revocation import RevocationEntry, is_token_revoked, revoke_tokens

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["认证"])

# "用户不存在" 与 "密码错误" 必须返回完全一致的响应体与状态码，
# 否则调用方可以用它来枚举哪些用户名真实存在。
_INVALID_CREDENTIALS = "用户名或密码错误"
# 刷新令牌无效时统一文案：不区分「格式错 / 过期 / 类型不符 / 用户已删」，
# 具体原因只进服务端日志。
_SESSION_EXPIRED = "登录状态已失效，请重新登录"


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_INVALID_CREDENTIALS,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _session_expired() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=_SESSION_EXPIRED,
        headers={"WWW-Authenticate": "Bearer"},
    )


# 验证码：默认 2 分钟内有效、一次一用（详见 app/captcha.py）。
# 关闭 CAPTCHA_ENABLED 只影响登录时的校验，不影响验证码接口本身。
_CAPTCHA_MISSING = "请输入验证码"
_CAPTCHA_WRONG = "验证码错误或已过期，请点击图片刷新"
_CAPTCHA_UNAVAILABLE = "验证码服务暂不可用，请稍后再试"


def _refresh_lifetime(remember_me: bool, remember_days: int) -> timedelta:
    """按「是否记住我」决定刷新令牌的存活时间。

    这是「7 天免登录」在服务端的落点：勾了就把刷新令牌签到 rememberDays 天，
    关掉浏览器后靠它静默换新令牌；没勾则只给与访问令牌同量级的短效刷新令牌，
    即便 localStorage 被盗，窗口也小得多。
    """
    if not remember_me:
        return timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    # schema 里已经约束 1..30，这里再兜一次：直接构造对象调用也不该越界
    return timedelta(days=max(1, min(remember_days, 30)))


def _remaining_lifetime(payload: dict[str, Any]) -> timedelta:
    """刷新时沿用原刷新令牌的到期时刻，而不是重新发一个满期的。

    否则每刷新一次就把有效期往后推，一个 7 天的「免登录」可以被一直续成
    无限期 —— 用户以为 7 天后要重新登录，实际永远不会。
    """
    exp = payload.get("exp")
    if not isinstance(exp, int | float):
        return timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS)
    return datetime.fromtimestamp(exp, UTC) - datetime.now(UTC)


def _require_captcha(req: LoginRequest) -> None:
    """校验并作废本次登录携带的验证码。

    放在密码校验**之前**：验证码不对就没必要去查库、算哈希，
    也不会因为"用户名不存在"和"密码错误"的响应差异泄漏账号是否存在。
    """
    if not req.captchaId or not req.captchaCode:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _CAPTCHA_MISSING)
    try:
        passed = consume_captcha(req.captchaId, req.captchaCode)
    except RedisError as exc:
        # Redis 挂了就明确报 503，而不是当成"验证码错误"让用户反复重试
        logger.error("验证码服务不可用：%s - %s", type(exc).__name__, exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, _CAPTCHA_UNAVAILABLE
        ) from None
    if not passed:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, _CAPTCHA_WRONG)


def _issue_session(
    user: User,
    *,
    refresh_delta: timedelta | None = None,
) -> LoginData:
    """签发一对令牌并组装响应体（登录与刷新共用同一套字段）。"""
    # expires 截到秒：前端用 new Date(expires) 解析，微秒位（如 .336128Z）
    # 在部分浏览器里不符合 ECMAScript 的日期格式，可能得到 Invalid Date。
    expires_at = (
        datetime.now(UTC) + timedelta(hours=ACCESS_TOKEN_EXPIRE_HOURS)
    ).replace(microsecond=0)
    return LoginData.from_user(
        user,
        access_token=create_access_token(user.username),
        refresh_token=create_refresh_token(user.username, refresh_delta),
        expires=expires_at,
    )


@router.get(
    "/captcha",
    response_model=CaptchaResponse,
    summary="获取图形验证码",
    description=(
        "返回 captchaId 与一张 PNG 图片（data URI）。验证码存在 Redis，"
        f"默认 {CAPTCHA_TTL_SECONDS} 秒过期，且**只能使用一次** —— "
        "登录失败后需要重新获取。"
    ),
    responses={
        429: {"description": "同一 IP 每分钟请求次数超限，按 Retry-After 等待后重试"},
        503: {"description": "验证码服务（Redis）不可用"},
    },
)
# 同 IP 每分钟 5 次（CAPTCHA_RATE_LIMIT_PER_MINUTE 可调）。
#
# **必须 reset_on_success=False**：这个端点成功时就是 200，用默认的「成功即
# 清零」会让计数每次都被抹平，等于完全没有限流。这是本仓库最容易踩的配置错误，
# 所以单独写在这里而不是靠读装饰器定义去推断。
#
# 计数发生在进入函数体之前，因此 Redis 挂掉期间的重试风暴（全部 503）同样被计数，
# 不会出现「服务越坏、被刷得越狠」。
@rate_limit(
    per_ip=CAPTCHA_RATE_LIMIT_PER_MINUTE,
    ip_window=60,
    reset_on_success=False,
)
def get_captcha(request: Request):
    try:
        captcha_id, image = create_captcha()
    except RedisError as exc:
        logger.error("生成验证码失败：%s - %s", type(exc).__name__, exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, _CAPTCHA_UNAVAILABLE
        ) from None
    return CaptchaResponse(
        data=CaptchaData(
            captchaId=captcha_id,
            image=image,
            expiresIn=CAPTCHA_TTL_SECONDS,
        )
    )


def _revocation_entry(
    token: str,
    decode: Callable[[str], dict[str, Any]],
    reason: str,
) -> RevocationEntry | None:
    """把一枚令牌折叠成吊销名单条目；令牌不可用（过期/损坏/类型不符）时返回 None。

    登出是「尽最大努力」的语义：前端手上可能只剩一枚已经过期的令牌，
    此时吊销它没有意义（它本来就失效了），但也不该让整个请求失败。
    """
    try:
        payload = decode(token)
    except jwt.PyJWTError as exc:
        logger.info("登出时跳过一枚不可用的令牌：%s - %s", type(exc).__name__, exc)
        return None

    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        logger.info("登出时跳过一枚缺少 jti 的令牌")
        return None
    subject = payload.get("sub")
    return (
        jti,
        payload.get("exp"),
        subject if isinstance(subject, str) else "",
        reason,
    )


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="账号密码登录",
    description=(
        "校验图形验证码与用户名密码，返回 JWT 与用户信息。"
        "rememberMe=true 时刷新令牌按 rememberDays 天签发（对应前端的"
        "「N 天内免登录」），否则只签发短效刷新令牌。"
    ),
    responses={
        400: {"description": "验证码错误、已过期或已被使用"},
        401: {"description": "用户名或密码错误"},
        429: {"description": "请求过于频繁，按 Retry-After 等待后重试"},
        503: {"description": "验证码服务（Redis）不可用"},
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
    if CAPTCHA_ENABLED:
        _require_captcha(req)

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

    return LoginResponse(
        data=_issue_session(
            user,
            refresh_delta=_refresh_lifetime(req.rememberMe, req.rememberDays),
        )
    )


@router.post(
    "/refresh-token",
    response_model=LoginResponse,
    summary="刷新访问令牌",
    description=(
        "用 refreshToken 换一对新的 accessToken / refreshToken。"
        "旧 refreshToken 当场记入吊销名单（轮换），再次提交会被拒；"
        "旧 accessToken 不随刷新失效，它有自己的 exp，"
        "要立刻作废请调用 /api/auth/logout。"
    ),
    responses={401: {"description": "刷新令牌无效、已吊销、类型不符或已过期"}},
)
def refresh_token(req: RefreshRequest, session: SessionDep):
    # 只接受 refresh 类型：访问令牌拿到这里会被 decode 拒绝（token_type 不符）。
    try:
        payload = decode_refresh_token(req.refreshToken)
    except jwt.PyJWTError as exc:
        # 常见：ExpiredSignatureError（过期）、InvalidSignatureError（换过密钥）、
        # InvalidTokenError（拿访问令牌来刷新，或格式损坏）
        logger.warning("刷新令牌校验失败：%s - %s", type(exc).__name__, exc)
        raise _session_expired() from None

    username = payload.get("sub")
    if not isinstance(username, str) or not username:
        logger.warning("刷新令牌缺少有效的 sub 声明")
        raise _session_expired()

    # 已吊销的刷新令牌被再次使用，通常意味着它已经从别处泄漏出去了：
    # 正常客户端刷新成功后会立刻换用新令牌，不会拿旧的重放。
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        logger.warning("刷新令牌缺少 jti 声明：sub=%r", username)
        raise _session_expired()
    if is_token_revoked(jti):
        logger.warning("已吊销的刷新令牌被重复使用：sub=%r jti=%s", username, jti)
        raise _session_expired()

    user = session.exec(select(User).where(User.username == username)).first()
    if user is None:
        # 账号被删后，手里未过期的刷新令牌不能继续换新令牌
        logger.warning("刷新令牌有效，但用户已不存在：%r", username)
        raise _session_expired()

    data = _issue_session(user, refresh_delta=_remaining_lifetime(payload))
    # 轮换：旧刷新令牌立刻作废。放在签发**之后**，这样万一签发失败，
    # 用户手上的旧令牌还是可用的，不至于被直接踢下线。
    revoke_tokens([(jti, payload.get("exp"), username, "rotate")])
    return LoginResponse(data=data)


@router.post(
    "/logout",
    response_model=LogoutResponse,
    summary="退出登录（吊销令牌）",
    description=(
        "把当前 accessToken（Authorization 头）与 refreshToken（请求体）的 jti "
        "记入吊销名单，这两个令牌即使还在有效期内，之后也会被 401 拒绝。"
        "接口幂等：重复登出、令牌已过期或已损坏都不会报错，"
        "前端可以在本地清理存储之前放心调用。"
    ),
)
def logout(credentials: BearerDep, req: LogoutRequest | None = None):
    candidates: list[tuple[str, Callable[[str], dict[str, Any]]]] = []

    # accessToken 可以从 Authorization 头来（标准做法），也可以放在 body
    # （前端拦截器被排除在登出接口之外，见 LogoutRequest 的说明）。
    if credentials is not None:
        candidates.append((credentials.credentials, decode_access_token))
    if req is not None and req.accessToken:
        candidates.append((req.accessToken, decode_access_token))
    # refreshToken 没法放请求头，只能走 body。没有它也能登出，
    # 只是那枚刷新令牌会一直活到自己的 exp。
    if req is not None and req.refreshToken:
        candidates.append((req.refreshToken, decode_refresh_token))

    # 头与 body 可能带同一枚令牌，按 jti 去重，否则 revoked 计数会重复。
    entries: list[RevocationEntry] = []
    seen: set[str] = set()
    for token, decode in candidates:
        entry = _revocation_entry(token, decode, "logout")
        if entry is not None and entry[0] not in seen:
            seen.add(entry[0])
            entries.append(entry)

    revoked = revoke_tokens(entries)
    logger.info("用户登出，吊销令牌 %d 枚", revoked)
    return LogoutResponse(data=LogoutData(revoked=revoked))


@router.get(
    "/me",
    response_model=MeResponse,
    summary="获取当前登录用户",
    description="凭 Authorization: Bearer <token> 获取自己的信息，可用于校验登录态。",
    responses={401: {"description": "缺少令牌、令牌无效或已过期"}},
)
def read_me(current_user: CurrentUser):
    return MeResponse(data=UserInfo.from_user(current_user))
