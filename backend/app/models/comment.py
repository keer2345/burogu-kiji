from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class Comment(SQLModel, table=True):
    """文章评论。旧库已有此表，列类型按真实结构声明（见下方 created_at）。"""

    __tablename__ = "comment"

    id: int | None = Field(default=None, primary_key=True)
    post_id: int = Field(foreign_key="post.id", index=True)
    parent_id: int | None = Field(default=None, foreign_key="comment.id")
    github_user_id: int | None = Field(
        default=None, foreign_key="github_user.id", index=True
    )
    content: str
    likes: int = Field(default=0)
    ip: str = Field(default="", max_length=45)
    status: str = Field(default="approved", max_length=20, index=True)
    # 库里是 timestamp without time zone；不显式声明会变成 timestamptz，
    # 写入 naive datetime 直接抛（同 user / post 表）
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
