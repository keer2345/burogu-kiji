from pydantic import BaseModel, ConfigDict


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class LoginRequest(BaseModel):
    username: str
    password: str


class UserInfo(BaseModel):
    """对外暴露的用户信息 —— 刻意不含 hashed_password 等敏感字段。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    nickname: str
    avatar: str
    email: str
    bio: str
    is_admin: bool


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
