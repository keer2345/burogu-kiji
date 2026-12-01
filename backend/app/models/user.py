from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class User(SQLModel, table=True):
    __tablename__ = "user"

    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(max_length=50, unique=True, index=True)
    hashed_password: str = Field(max_length=128)
    nickname: str = Field(default="", max_length=50)
    avatar: str = Field(default="", max_length=500)
    email: str = Field(default="", max_length=100)
    bio: str = Field(default="", max_length=500)
    is_admin: bool = Field(default=False)

    # SQLModel 0.0.50 起把裸 `datetime` 映射成 TIMESTAMP WITH TIME ZONE，
    # 并在写入时拒绝无时区的值；而本表的历史列是 `timestamp without time zone`，
    # 数据也是无时区的本地时间。显式指定 sa_type 保持原语义，
    # 否则 `default_factory=datetime.now` 会直接抛
    # "Datetime values must have timezone information"。
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
    updated_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
