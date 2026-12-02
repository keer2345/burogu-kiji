"""文章评论与留言板的出入参。

**公开出参与管理出参是两个模型**，不是同一个模型加可选字段：

- `CommentOut` / `MessageOut` 给前台，**不含 `ip`** —— 评论者的 IP 属于个人
  信息，挂在公开接口上等于对全网公开；
- `CommentAdminOut` / `MessageAdminOut` 给后台，带 `ip`（管理页有这一列，
  用来识别灌水与攻击来源）。

写成两个模型而不是 `ip: str | None = None`：后者会让"公开接口有没有 IP"
取决于某个 service 分支的细心程度，一次漏传就是长期泄漏；类型上分开，
公开接口根本没有这个字段，想漏也漏不出来。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.github_user import GitHubUserOut

# 评论/留言的审核状态。写入严格（只接受这三个值），读出宽松（用 str，
# 免得旧库里某个方言值把整个列表打成 500）。
CommentStatus = Literal["approved", "pending", "rejected"]

# 内容长度上限：评论框不是文章编辑器，2000 字足够表达，也挡住明显的灌水
CONTENT_MAX = 2000


class CommentCreate(BaseModel):
    post_id: int = Field(ge=1)
    parent_id: int | None = Field(default=None, ge=1)
    content: str = Field(min_length=1, max_length=CONTENT_MAX)


class CommentOut(BaseModel):
    id: int
    post_id: int
    parent_id: int | None
    content: str
    likes: int = 0
    status: str
    created_at: datetime
    github_user: GitHubUserOut | None = None
    replies: list["CommentOut"] = Field(default_factory=list)


class CommentAdminOut(CommentOut):
    ip: str = ""


class CommentAdminUpdate(BaseModel):
    status: CommentStatus


# ---- 留言板 ----


class MessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=CONTENT_MAX)
    parent_id: int | None = Field(default=None, ge=1)


class MessageOut(BaseModel):
    id: int
    github_user_id: int | None
    parent_id: int | None
    content: str
    status: str
    likes: int
    created_at: datetime
    github_user: GitHubUserOut | None = None
    replies: list["MessageOut"] = Field(default_factory=list)


class MessageAdminOut(MessageOut):
    ip: str = ""


class MessageAdminUpdate(BaseModel):
    status: CommentStatus
