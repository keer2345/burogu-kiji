"""分类 / 标签的出入参。

字段与前端 `admin/src/api/category.ts`、`admin/src/api/tag.ts` 里的
`CategoryItem` / `TagItem` 对齐 —— 前端页面早就写好了，之前只是后端没接口，
所以这里不再改动形状，只是把后端补上。

名称与 slug 的长度上限都取自模型（50），字符集与大小写去重放在
service 里做：那是业务规则（同一个名字不许出现 "Vue" 和 "vue"），
放在 Pydantic 校验器里会让"清理后为空"这类情况变成 422 而不是带原因的 400。
"""

from datetime import datetime

from pydantic import BaseModel, Field


class CategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    # slug 可以不给：不给就按 name 生成（中文名会原样保留）。显式给出时
    # 一旦与已有分类冲突直接 409 —— 用户明确指定了 slug，静默加后缀会让人困惑。
    slug: str | None = Field(default=None, max_length=50)
    description: str = Field(default="", max_length=200)
    sort: int = Field(default=0, ge=0, le=9999)


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    slug: str | None = Field(default=None, min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=200)
    sort: int | None = Field(default=None, ge=0, le=9999)


class CategoryOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str
    sort: int
    post_count: int
    created_at: datetime
    updated_at: datetime


class TagCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    slug: str | None = Field(default=None, max_length=50)


class TagUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    slug: str | None = Field(default=None, min_length=1, max_length=50)


class TagOut(BaseModel):
    id: int
    name: str
    slug: str
    post_count: int
