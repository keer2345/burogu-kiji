from fastapi import APIRouter

from app.deps import SessionDep
from app.schemas import LoginRequest

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login")
def login(req: LoginRequest, session: SessionDep):
    print("hello login session")
