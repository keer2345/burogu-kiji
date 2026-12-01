from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

# SQLModel 0.0.50 起把裸 `datetime` 映射成 TIMESTAMP WITH TIME ZONE，
# 并在写入**无时区**的值时直接抛
# "Datetime values must have timezone information"。
# 本项目其它表（见 app/models/user.py）存的都是无时区的本地时间，
# 这里显式给出 sa_type 与之对齐 —— 漏掉的话连 Category 都插不进去。
_TIMESTAMP = DateTime(timezone=False)


def _now() -> datetime:
    return datetime.now()


class Category(SQLModel, table=True):
    __tablename__ = "category"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=50, unique=True)
    slug: str = Field(max_length=50, unique=True, index=True)
    description: str = Field(default="", max_length=200)
    sort: int = Field(default=0)
    post_count: int = Field(default=0)
    created_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
    updated_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)


class Tag(SQLModel, table=True):
    __tablename__ = "tag"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=50, unique=True)
    slug: str = Field(max_length=50, unique=True, index=True)
    post_count: int = Field(default=0)


class PostTag(SQLModel, table=True):
    __tablename__ = "post_tag"

    post_id: int = Field(foreign_key="post.id", primary_key=True)
    # tag_id 单独建索引：主键是 (post_id, tag_id)，按标签反查文章用不上
    # 这个复合索引的前缀，只能靠单独的 tag_id 索引（之前按标签筛要全表扫）。
    tag_id: int = Field(foreign_key="tag.id", primary_key=True, index=True)


class Post(SQLModel, table=True):
    __tablename__ = "post"

    id: int | None = Field(default=None, primary_key=True)
    title: str = Field(max_length=200)
    slug: str = Field(max_length=200, unique=True, index=True)
    description: str = Field(default="", max_length=500)
    content: str = Field(default="")
    cover: str = Field(default="", max_length=500)
    # 分类与状态是列表页的主要过滤条件，都要索引；
    # category_id 原本没建，按分类筛会退化成全表扫描。
    category_id: int | None = Field(default=None, foreign_key="category.id", index=True)
    status: str = Field(default="draft", max_length=20, index=True)
    is_pinned: bool = Field(default=False)
    views: int = Field(default=0)
    likes: int = Field(default=0)
    word_count: int = Field(default=0)
    reading_time: int = Field(default=0)
    published_at: datetime | None = Field(default=None, sa_type=_TIMESTAMP)
    # 默认排序是 (is_pinned desc, created_at desc)
    created_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP, index=True)
    updated_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
