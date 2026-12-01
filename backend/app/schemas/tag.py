"""标签（Tag）的出入参。

字段与前端 `admin/src/api/tag.ts` 里的 `TagItem` 对齐（id / name / slug /
post_count）。标签没有描述与排序字段，管理页只按名称展示，所以这里也保持精简。
"""

from pydantic import BaseModel, Field


class TagCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    # 与分类一致：不给就按 name 生成；显式给出且冲突时返回 409
    slug: str | None = Field(default=None, max_length=50)


class TagUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    slug: str | None = Field(default=None, min_length=1, max_length=50)


class TagOut(BaseModel):
    id: int
    name: str
    slug: str
    post_count: int
