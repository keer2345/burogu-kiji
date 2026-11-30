from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.deps import SessionDep
from app.models import User
from app.schemas import LoginRequest

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login")
def login(req: LoginRequest, session: SessionDep):
    user = session.exec(select(User).where(User.username == req.username)).first()
    if not user:
        raise HTTPException(status_code=401, detail="用户名或密码错误")

    return {
        "code": 0,
        "message": "success",
        "data": {
            "username": user.username,
            "nickname": user.nickname or user.username,
        },
    }
