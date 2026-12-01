from datetime import datetime

from pydantic import BaseModel, Field

from app.models import User

# 管理员的通配权限。前端拿它判断按钮/菜单可见性，
# 后端鉴权仍然只认 DB 里的 is_admin（见 app/deps.py 的 get_current_user）。
_ADMIN_WILDCARD = "*:*:*"

# 管理员标识。roles / permissions 现在都按 is_admin 推导，
# 登录与 /me 两个接口共用，将来接入 RBAC 只改这里。
_ADMIN_ROLE = "admin"


def _authz(user: User) -> tuple[list[str], list[str]]:
    """返回 (roles, permissions)。"""
    if user.is_admin:
        return [_ADMIN_ROLE], [_ADMIN_WILDCARD]
    return [], []


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class LoginRequest(BaseModel):
    username: str
    password: str
    # 图形验证码。captchaId 由 GET /api/auth/captcha 下发，captchaCode 是
    # 用户从图片里读到的字符（服务端比对时大小写不敏感）。
    # 二者都给了默认空串而不是必填：CAPTCHA_ENABLED=false 时（本地调试、
    # 自动化测试）可以不传，否则老脚本会直接 422。
    captchaId: str = ""
    captchaCode: str = ""
    # 「N 天免登录」：勾选后刷新令牌按 rememberDays 天签发；
    # 不勾则只签发与访问令牌同等量级的短期刷新令牌，浏览器一关就要重新登录。
    rememberMe: bool = False
    # 上限 30 天，避免前端传个 3650 把令牌变成永久凭证。
    rememberDays: int = Field(default=7, ge=1, le=30)


class CaptchaData(BaseModel):
    """图形验证码。

    图片直接给 data URI（`data:image/png;base64,...`），前端塞进 `<img src>`
    即可，不必再单独开一个需要鉴权的图片端点。
    """

    captchaId: str
    image: str
    # 剩余有效期（秒）。前端可以据此显示倒计时或自动刷新，主要是给调试用。
    expiresIn: int


class CaptchaResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: CaptchaData


class RefreshRequest(BaseModel):
    """刷新令牌请求体。字段名 camelCase 是为了对齐前端 refreshTokenApi 的入参。"""

    refreshToken: str


class LogoutRequest(BaseModel):
    """登出请求体，字段全部可选。

    标准做法是 accessToken 走 Authorization 头，这里额外允许放进 body：
    前端的通用拦截器会在 accessToken 过期时自动去刷新，刷新失败又回调登出，
    登出再发请求 —— 会形成递归，所以登出接口被排除在拦截器之外，
    令牌由调用方显式带上。两种方式都支持，curl 调试也方便。

    两枚令牌都容错：前端清理本地存储时可能只剩一枚过期令牌，
    登出不该因此失败。
    """

    accessToken: str | None = None
    refreshToken: str | None = None


class UserInfo(BaseModel):
    """对外暴露的用户信息 —— 刻意不含 hashed_password 等敏感字段。

    字段命名对齐 vue-pure-admin 的 getUserInfo 契约（description / roles /
    permissions 等），前端登录后可直接塞进 store，不用再做一次字段映射。
    """

    id: int
    username: str
    nickname: str
    avatar: str
    email: str
    description: str  # 对应 User.bio
    phone: str = ""  # user 表暂无该列，先占位
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)

    @classmethod
    def from_user(cls, user: User) -> "UserInfo":
        """由 ORM 对象构造。"""
        roles, permissions = _authz(user)
        return cls(
            id=user.id or 0,
            username=user.username,
            nickname=user.nickname or user.username,
            avatar=user.avatar or "",
            email=user.email or "",
            description=user.bio or "",
            phone="",
            roles=roles,
            permissions=permissions,
        )


class LoginData(BaseModel):
    """登录响应的 `data` —— 用户信息与令牌**平铺**在同一层。

    前端 `src/store/modules/user.ts` 是 `setToken(data.data)`，而
    `setToken` 直接从这一层读 `accessToken` / `expires` / `username` / `roles`。
    一旦把用户信息嵌进 `user` 子对象、或把令牌命名为 `access_token`，
    前端就会存下 accessToken=undefined，之后所有请求都带
    `Authorization: Bearer undefined`，表现是「登录成功但每个接口 401」。

    所以这里的字段名对齐 vue-pure-admin 的 `UserResult`（camelCase），
    不跟随后端其余模型的 snake_case —— 这是对外契约，不是内部风格。
    只保留前端真正会用的字段，其余详情由 /api/auth/me 提供。
    """

    # 字段顺序即 JSON 输出顺序，与前端 UserResult 的声明保持一致
    accessToken: str
    # 刷新令牌：accessToken 过期后用它换一对新令牌。
    # 刷新即轮换：旧刷新令牌当场记入吊销名单（app/token_revocation.py），
    # 不能再次使用。
    refreshToken: str = ""
    # 序列化为 ISO 8601 字符串（如 2026-12-04T03:32:08Z），
    # 前端 `new Date(expires).getTime()` 取过期时间戳
    expires: datetime
    avatar: str
    username: str
    nickname: str
    roles: list[str] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)

    @classmethod
    def from_user(
        cls,
        user: User,
        *,
        access_token: str,
        expires: datetime,
        refresh_token: str = "",
    ) -> "LoginData":
        roles, permissions = _authz(user)
        return cls(
            accessToken=access_token,
            refreshToken=refresh_token,
            expires=expires,
            avatar=user.avatar or "",
            username=user.username,
            nickname=user.nickname or user.username,
            roles=roles,
            permissions=permissions,
        )


class LoginResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: LoginData


class MeResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: UserInfo


class LogoutData(BaseModel):
    """登出结果。revoked 是本次新记入吊销名单的令牌数（幂等，重复登出为 0）。"""

    revoked: int = 0


class LogoutResponse(BaseModel):
    code: int = 0
    message: str = "已退出登录"
    data: LogoutData = Field(default_factory=LogoutData)
