"""说说的出入参。

`images` 在库里是 TEXT 存 JSON 数组（旧库结构），接口出入口一律是
`list[str]`，转换只发生在 `chatter_service` 里。

与管理出参同样拆开：`ChatterCommentOut` 不含 `ip`，`ChatterCommentAdminOut`
才有 —— 理由见 `app/schemas/comment.py` 的模块说明。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.github_user import GitHubUserOut

CONTENT_MAX = 5000
COMMENT_MAX = 2000

# 一条说说配图上限。前端九宫格是 9 张，多了会破坏排版；
# 也挡住"一次塞 200 个 URL"这种把评论表撑大的写法。
IMAGES_MAX = 9

ChatterStatus = Literal["draft", "published"]


class ChatterCreate(BaseModel):
    content: str = Field(min_length=1, max_length=CONTENT_MAX)
    images: list[str] = Field(default_factory=list, max_length=IMAGES_MAX)
    mood: str = Field(default="", max_length=20)
    status: ChatterStatus = "draft"


class ChatterUpdate(BaseModel):
    content: str | None = Field(default=None, min_length=1, max_length=CONTENT_MAX)
    images: list[str] | None = Field(default=None, max_length=IMAGES_MAX)
    mood: str | None = Field(default=None, max_length=20)
    status: ChatterStatus | None = None


class ChatterOut(BaseModel):
    id: int
    content: str
    images: list[str] = Field(default_factory=list)
    mood: str
    likes: int
    comments_count: int
    # 读出用 str 而不是 Literal：旧库里可能存在非法状态值，
    # 用 Literal 会让管理列表因为一条脏数据整体 500
    status: str
    created_at: datetime
    updated_at: datetime | None = None


class ChatterCommentCreate(BaseModel):
    chatter_id: int = Field(ge=1)
    parent_id: int | None = Field(default=None, ge=1)
    content: str = Field(min_length=1, max_length=COMMENT_MAX)


class ChatterCommentOut(BaseModel):
    id: int
    chatter_id: int
    parent_id: int | None
    content: str
    likes: int = 0
    status: str
    created_at: datetime
    github_user: GitHubUserOut | None = None
    replies: list["ChatterCommentOut"] = Field(default_factory=list)


class ChatterCommentAdminOut(ChatterCommentOut):
    ip: str = ""
