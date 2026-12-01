from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

# 与 app/models/post.py、site_config.py 同一处理：SQLModel 0.0.50 起把裸
# `datetime` 当作带时区，写入 naive 值会抛
# "Datetime values must have timezone information"，而本库（含这张表）的列
# 都是 `timestamp without time zone`。少了 sa_type，新建/更新友链直接 500。
_TIMESTAMP = DateTime(timezone=False)


def _now() -> datetime:
    return datetime.now()


class FriendLink(SQLModel, table=True):
    __tablename__ = "friend_link"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=100)
    # 同一个站点只该有一条友链。唯一约束把"手滑提交两次"挡在数据库层，
    # service 里另有一次不区分大小写的预检查，用于返回带原因的 409。
    url: str = Field(max_length=300, unique=True, index=True)
    avatar: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=300)
    sort: int = Field(default=0)
    # 默认待审核：普通站点提交的友链不该直接出现在公开列表里。
    # 管理台新建时前端会显式带上 is_approved=true（表单默认开启）。
    is_approved: bool = Field(default=False)
    created_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
    updated_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
