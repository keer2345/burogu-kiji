from pydantic import BaseModel, Field

from app.models import User

# 管理员的通配权限。前端拿它判断按钮/菜单可见性，
# 后端鉴权仍然只认 DB 里的 is_admin（见 app/deps.py 的 get_current_user）。
_ADMIN_WILDCARD = "*:*:*"


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class LoginRequest(BaseModel):
    username: str
    password: str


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
        """由 ORM 对象构造。

        roles / permissions 现在按 is_admin 推导；将来接入 RBAC 后，
        只需改这一个方法，两个接口同时生效。
        """
        is_admin = bool(user.is_admin)
        return cls(
            id=user.id or 0,
            username=user.username,
            nickname=user.nickname or user.username,
            avatar=user.avatar or "",
            email=user.email or "",
            description=user.bio or "",
            phone="",
            roles=["admin"] if is_admin else [],
            permissions=[_ADMIN_WILDCARD] if is_admin else [],
        )


class LoginData(BaseModel):
    user: UserInfo
    access_token: str
    token_type: str = "bearer"
    expires_in: int  # 有效期（秒），方便前端提前刷新


class LoginResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: LoginData


class MeResponse(BaseModel):
    code: int = 0
    message: str = "success"
    data: UserInfo
