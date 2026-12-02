from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

# 与 app/models/post.py 用同一套时间列定义：SQLModel 0.0.50 起裸 `datetime`
# 会被映射成 TIMESTAMP WITH TIME ZONE，写入不带时区的 `datetime.now()` 直接抛
# "Datetime values must have timezone information" —— 表能建出来，但一插入就炸。
_TIMESTAMP = DateTime(timezone=False)


def _now() -> datetime:
    return datetime.now()


class Album(SQLModel, table=True):
    __tablename__ = "album"

    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(max_length=100)
    description: str = Field(default="", max_length=500)
    cover: str = Field(default="", max_length=500)
    # 冗余计数：列表页要显示「N 张」，不存这一列就得为每个相册再查一次。
    # 只在增删照片后按实际行数重算（见 album_service._sync_photo_count），
    # 不做 +1/-1 累加 —— 并发或中途异常都会让计数器永久漂移。
    photo_count: int = Field(default=0)
    sort: int = Field(default=0)
    created_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
    updated_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)


class Photo(SQLModel, table=True):
    __tablename__ = "photo"

    id: int | None = Field(default=None, primary_key=True)
    # 按相册取照片是唯一的查询路径，索引必须有。
    # 排序字段不并进索引：过滤后通常只剩几十行，内存排序可忽略。
    album_id: int = Field(foreign_key="album.id", index=True)
    url: str = Field(max_length=500)
    caption: str = Field(default="", max_length=200)
    # landscape / portrait，由上传接口按图片真实宽高判定后带回来
    orientation: str = Field(default="landscape", max_length=20)
    sort: int = Field(default=0)
    created_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
