from datetime import datetime, timedelta

from app.database import get_session
from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app.schemas import LoginRequest

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login")
def login(req: LoginRequest, session: Session = Depends(get_session)):
    print("hello login session")
