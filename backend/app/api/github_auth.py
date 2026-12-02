"""GitHub OAuth 登录 —— 站点读者（前言评论 / 留言板 / 说说）的身份来源。

和后台管理员是**两套完全独立的身份体系**：管理员用 `user` 表 + 用户名密码，
读者用 `github_user` 表 + GitHub 授权。两者共用同一把 SECRET_KEY，因此令牌
载荷里的 `token_type` 必须区分（`access` / `refresh` / `github`）：

- `deps.decode_access_token` 只认 `access`，GitHub 令牌**不能**当管理员用；
- 这里只认 `github`，管理员令牌也**不能**冒充某个读者发评论。

state 采用「时间戳 + HMAC 自签」而不是存 Redis：state 只是一次性防 CSRF 的
随机数，自签同样能达到目的（伪造不了签名），却不需要额外存储、多 worker
下也天然一致 —— 换成 Redis 存，回调落到另一个 worker 就会「state 不存在」。
"""

import hashlib
import hmac
import logging
import time
from typing import Annotated
from uuid import uuid4

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.config import (
    ALGORITHM,
    FRONTEND_ORIGIN,
    GITHUB_CLIENT_ID,
    GITHUB_CLIENT_SECRET,
    GITHUB_OAUTH_CONFIGURED,
    GITHUB_OAUTH_STATE_TTL_SECONDS,
    GITHUB_TOKEN_EXPIRE_DAYS,
    SECRET_KEY,
)
from app.deps import SessionDep
from app.models import GitHubUser

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth/github", tags=["GitHub 登录"])

GITHUB_TOKEN_TYPE = "github"

# GitHub 的接口偶尔会慢；10 秒足够完成 code→token 与取用户两步，
# 再久就是异常，不能把后台线程一直占着。
_TIMEOUT = httpx.Timeout(10.0)

_UNAVAILABLE = HTTPException(
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    detail="GitHub 登录未启用：缺少 GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET",
)


def _sign_state() -> str:
    """生成 `<时间戳>.<HMAC>` 形态的 state。"""
    ts = str(int(time.time()))
    sig = hmac.new(SECRET_KEY.encode(), ts.encode(), hashlib.sha256).hexdigest()
    return f"{ts}.{sig}"


def _verify_state(state: str) -> bool:
    """校验 state 的签名与时效。

    过期判断放在这里而不是只靠签名：签名永远有效，没有时间窗等于给攻击者
    无限期的重放窗口。
    """
    ts_raw, _, sig = state.partition(".")
    if not ts_raw.isdigit() or not sig:
        return False
    expected = hmac.new(
        SECRET_KEY.encode(), ts_raw.encode(), hashlib.sha256
    ).hexdigest()
    # compare_digest：普通 == 会在第一个不同字节处返回，可被计时攻击逐步猜出签名
    if not hmac.compare_digest(sig, expected):
        return False
    return abs(time.time() - int(ts_raw)) <= GITHUB_OAUTH_STATE_TTL_SECONDS


def _encode_github_token(user: GitHubUser) -> str:
    now = int(time.time())
    payload = {
        "sub": str(user.id),
        "login": user.login,
        "token_type": GITHUB_TOKEN_TYPE,
        "jti": uuid4().hex,
        "iat": now,
        "exp": now + GITHUB_TOKEN_EXPIRE_DAYS * 86400,
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def _user_payload(user: GitHubUser) -> dict:
    return {
        "id": user.id,
        "login": user.login,
        # 旧库里 avatar/bio 可能是 NULL，统一兜成空串，
        # 否则 `avatar: str` 的响应模型会在校验时抛 500
        "avatar": user.avatar or "",
        "bio": user.bio or "",
    }


@router.get("/login", summary="跳转 GitHub 授权页")
def github_login():
    """302 到 GitHub 授权页，带上自签 state 防 CSRF。"""
    if not GITHUB_OAUTH_CONFIGURED:
        raise _UNAVAILABLE
    url = (
        "https://github.com/login/oauth/authorize"
        f"?client_id={GITHUB_CLIENT_ID}"
        "&scope=read:user"
        f"&state={_sign_state()}"
    )
    return RedirectResponse(url)


@router.get("/callback", summary="GitHub 回调：换令牌并签发登录态")
def github_callback(
    code: str,
    state: str,
    request: Request,
    session: SessionDep,
):
    """用 code 换 access_token → 取用户信息 → upsert → 签发本站令牌 → 回前端。"""
    if not GITHUB_OAUTH_CONFIGURED:
        raise _UNAVAILABLE
    if not _verify_state(state):
        # 不区分「签名错」与「已过期」：两者对调用方都是「请重新登录」
        raise HTTPException(400, "登录状态已失效，请重新发起 GitHub 登录")

    try:
        token_resp = httpx.post(
            "https://github.com/login/oauth/access_token",
            data={
                "client_id": GITHUB_CLIENT_ID,
                "client_secret": GITHUB_CLIENT_SECRET,
                "code": code,
            },
            headers={"Accept": "application/json"},
            timeout=_TIMEOUT,
        )
        token_resp.raise_for_status()
        access_token = token_resp.json().get("access_token")

        if not access_token:
            raise HTTPException(400, "GitHub 授权失败，请重新登录")

        user_resp = httpx.get(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
            timeout=_TIMEOUT,
        )
        user_resp.raise_for_status()
        gh_user = user_resp.json()
    except httpx.HTTPError as exc:
        # 网络/超时/GitHub 5xx：不是调用方的错，也不该暴露上游细节
        logger.warning("GitHub OAuth 请求失败：%s - %s", type(exc).__name__, exc)
        raise HTTPException(502, "GitHub 暂时不可用，请稍后再试") from exc

    if not isinstance(gh_user, dict) or "id" not in gh_user:
        raise HTTPException(502, "GitHub 返回的用户信息异常")

    db_user = _upsert_user(session, gh_user)
    token = _encode_github_token(db_user)

    # token 放 query 交给前台存下来。理论上会进浏览器历史与 Referer，
    # 但 GitHub OAuth 的前端回调页没有第三方资源，落地页随即跳转，
    # 且令牌只代表「读者身份」（不能进后台），风险可接受；改成 fragment
    # 需要前台同步改造，这里保持既有约定。
    return RedirectResponse(f"{FRONTEND_ORIGIN}/auth/callback?token={token}")


def _upsert_user(session: Session, gh_user: dict) -> GitHubUser:
    """按 github_id 查或建。

    并发下两个回调可能同时判定「不存在」并各自插入，唯一索引会挡住第二个；
    捕获后回滚再查一次，拿到先插入的那条 —— 比直接 500 好。
    """
    github_id = int(gh_user["id"])
    login = str(gh_user.get("login") or f"gh-{github_id}")
    avatar = gh_user.get("avatar_url") or ""
    bio = gh_user.get("bio") or ""

    def find() -> GitHubUser | None:
        return session.exec(
            select(GitHubUser).where(GitHubUser.github_id == github_id)
        ).first()

    user = find()
    if user is not None:
        user.login = login
        user.avatar = avatar
        user.bio = bio
        session.add(user)
        session.commit()
        session.refresh(user)
        return user

    user = GitHubUser(github_id=github_id, login=login, avatar=avatar, bio=bio)
    session.add(user)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = find()
        if existing is None:  # 唯一索引冲突却查不到，说明不是并发插入，别再吞
            raise
        return existing
    session.refresh(user)
    return user


def _decode_github_payload(request: Request) -> dict:
    """从 Authorization 头解出载荷；任何异常都归为 401。"""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "未登录", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(auth[7:], SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError as exc:
        logger.warning("GitHub 令牌校验失败：%s - %s", type(exc).__name__, exc)
        raise HTTPException(
            401, "登录已过期，请重新登录", headers={"WWW-Authenticate": "Bearer"}
        ) from None
    if payload.get("token_type") != GITHUB_TOKEN_TYPE:
        # 管理员令牌带到这里：明确拒绝，别让它顺着 sub 去查一个不存在的读者
        raise HTTPException(
            401, "登录方式不匹配", headers={"WWW-Authenticate": "Bearer"}
        )
    return payload


def _get_github_user(request: Request, session: SessionDep) -> GitHubUser:
    payload = _decode_github_payload(request)
    try:
        user_id = int(payload.get("sub", ""))
    except (TypeError, ValueError):
        raise HTTPException(401, "登录状态无效，请重新登录") from None
    user = session.get(GitHubUser, user_id)
    if user is None:
        raise HTTPException(401, "账号不存在，请重新登录")
    return user


def get_github_user_optional(request: Request, session: Session) -> GitHubUser | None:
    """可选登录：没带令牌或令牌无效时返回 None，让公开页面按匿名处理。

    令牌过期不该让「看评论」变成 401 —— 只有写操作才需要身份。
    """
    if not request.headers.get("Authorization", "").startswith("Bearer "):
        return None
    try:
        return _get_github_user(request, session)
    except HTTPException:
        return None


type GitHubUserDep = Annotated[GitHubUser, Depends(_get_github_user)]


@router.get("/me", summary="当前登录的 GitHub 用户")
def get_me(user: GitHubUserDep):
    return _user_payload(user)
