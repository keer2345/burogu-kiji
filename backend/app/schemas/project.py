"""项目展示的请求与响应模型。

字段形状对齐前端 `admin/src/api/project.ts` 的 `ProjectItem`（含 `updated_at`）。

`tech_stack` 的两副面孔：对外是 `list[str]`，库里是 JSON 字符串（见 model
注释）。转换只在 service 里做，schema 这一层不参与 —— 但 `ProjectOut` 必须
声明成 list，否则前端拿到的是 `'["Vue"]'` 这样的字符串。

输入严格、输出宽容：`status` 在写入时是 Literal（拼错直接 422，不会把
`actived` 这种值落库），读出时用普通 `str` —— 旧数据里万一是别的取值，
列表接口不该因此整页 500，前端本来就有按 status 兜底的展示逻辑。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# 与前端 views/project/index.vue 的 statusOptions 一一对应
ProjectStatus = Literal["developing", "active", "archived", "planned"]


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    long_description: str = ""
    cover_image: str = Field(default="", max_length=500)
    tech_stack: list[str] = []
    link_github: str = Field(default="", max_length=300)
    link_gitee: str = Field(default="", max_length=300)
    link_live: str = Field(default="", max_length=300)
    link_docs: str = Field(default="", max_length=300)
    status: ProjectStatus = "developing"
    status_label: str = Field(default="", max_length=20)
    is_featured: bool = False
    sort: int = 0


class ProjectUpdate(BaseModel):
    """全部可选：只更新请求里出现过的字段（service 用 exclude_unset）。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    slug: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    long_description: str | None = None
    cover_image: str | None = Field(default=None, max_length=500)
    tech_stack: list[str] | None = None
    link_github: str | None = Field(default=None, max_length=300)
    link_gitee: str | None = Field(default=None, max_length=300)
    link_live: str | None = Field(default=None, max_length=300)
    link_docs: str | None = Field(default=None, max_length=300)
    status: ProjectStatus | None = None
    status_label: str | None = Field(default=None, max_length=20)
    is_featured: bool | None = None
    sort: int | None = None


class ProjectOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str
    long_description: str
    cover_image: str
    tech_stack: list[str] = []
    link_github: str
    link_gitee: str
    link_live: str
    link_docs: str
    status: str
    status_label: str
    is_featured: bool
    sort: int
    created_at: datetime
    updated_at: datetime
