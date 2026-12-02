from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class Message(SQLModel, table=True):
    """留言板条目（顶层留言 + 回复共用一张表，靠 parent_id 分层）。"""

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
    # 旧库为 timestamp without time zone，显式声明避免 timestamptz 写入报错
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
