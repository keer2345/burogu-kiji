from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class Chatter(SQLModel, table=True):
    """说说（短动态）。

    `images` 用 TEXT 存 JSON 数组 —— 旧库就是这结构，不是本项目的坏习惯；
    代价是"库里可能存着没法解析的文本"，所以读取侧必须容错（见
    `chatter_service._decode_images`）。
    """

    __tablename__ = "chatter"

    id: int | None = Field(default=None, primary_key=True)
    content: str
    images: str = Field(default="[]")
    mood: str = Field(default="", max_length=20)
    likes: int = Field(default=0)
    comments_count: int = Field(default=0)
    status: str = Field(default="draft", max_length=20, index=True)
    # 旧库为 timestamp without time zone；不声明 sa_type 会映射成 timestamptz，
    # 写入 naive datetime 时抛错（表建得出来但一条都插不进）
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
    updated_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )


class ChatterComment(SQLModel, table=True):
    __tablename__ = "chatter_comment"

    id: int | None = Field(default=None, primary_key=True)
    chatter_id: int = Field(foreign_key="chatter.id", index=True)
    parent_id: int | None = Field(default=None, foreign_key="chatter_comment.id")
    github_user_id: int | None = Field(default=None, foreign_key="github_user.id")
    content: str
    ip: str = Field(default="", max_length=45)
    likes: int = Field(default=0)
    status: str = Field(default="approved", max_length=20, index=True)
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
