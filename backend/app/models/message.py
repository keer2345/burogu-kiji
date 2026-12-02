from datetime import datetime
from typing import Optional
from sqlmodel import SQLModel, Field


class Message(SQLModel, table=True):
    __tablename__ = "message"

    id: int | None = Field(default=None, primary_key=True)
    github_user_id: int | None = Field(
        default=None, foreign_key="github_user.id", index=True
    )
    parent_id: int | None = Field(default=None, foreign_key="message.id", index=True)
    content: str
    ip: str = Field(default="", max_length=45)
    status: str = Field(default="approved", max_length=20, index=True)
    likes: int = Field(default=0)
    created_at: datetime = Field(default_factory=datetime.now)
