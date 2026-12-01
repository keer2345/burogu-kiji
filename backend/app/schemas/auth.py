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


class RefreshRequest(BaseModel):
    """刷新令牌请求体。字段名 camelCase 是为了对齐前端 refreshTokenApi 的入参。"""

    refreshToken: str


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
    # 服务端不存状态，所以是「轮换」而非「吊销」——旧刷新令牌在自身过期前仍可用。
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
