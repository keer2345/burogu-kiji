from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# 文章状态只有这两种：写成 Literal 后，前端传错值直接 422，
# 而不是把一个拼错的状态写进库、之后列表过滤永远查不到。
PostStatus = Literal["draft", "published"]


class PostCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=500)
    content: str = ""
    cover: str = Field(default="", max_length=500)
    category_id: int | None = None
    tags: list[str] = []
    status: PostStatus = "draft"
    is_pinned: bool = False
    reading_time: int = 0
    word_count: int = 0


class PostUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    slug: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    content: str | None = None
    cover: str | None = Field(default=None, max_length=500)
    category_id: int | None = None
    tags: list[str] | None = None
    status: PostStatus | None = None
    is_pinned: bool | None = None
    reading_time: int | None = None
    word_count: int | None = None


class PostOut(BaseModel):
    id: int
    title: str
    slug: str
    description: str
    cover: str
    category: str = ""
    tags: list[str] = []
    status: PostStatus
    is_pinned: bool
    views: int
    likes: int
    word_count: int
    reading_time: int
    published_at: datetime | None
    created_at: datetime
    updated_at: datetime


class PostDetail(PostOut):
    content: str
