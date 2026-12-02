from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

# 与 app/models/post.py 同一套时间列定义：SQLModel 0.0.50 起裸 `datetime`
# 会被映射成 TIMESTAMP WITH TIME ZONE，写入不带时区的 `datetime.now()` 直接抛
# "Datetime values must have timezone information"。
# 旧库里这张表建的是 TIMESTAMP（无时区），新环境由 create_all 建表时
# 必须与之一致，否则同一份代码在旧库能跑、在新库一插入就炸。
_TIMESTAMP = DateTime(timezone=False)


def _now() -> datetime:
    return datetime.now()


class Project(SQLModel, table=True):
    __tablename__ = "project"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=100)
    # slug 是公开地址的一部分（GET /api/projects/{slug}），必须唯一
    slug: str = Field(max_length=100, unique=True, index=True)
    description: str = Field(default="", max_length=500)
    # 详情正文，前端按 Markdown 渲染，长度不设上限
    long_description: str = Field(default="")
    cover_image: str = Field(default="", max_length=500)
    # 存 JSON 字符串（TEXT 列）。历史表结构如此，改成 JSONB 要迁移数据，
    # 而它只在展示时读；读写转换集中在 project_service，别在别处当 list 用。
    tech_stack: str = Field(default="[]")
    link_github: str = Field(default="", max_length=300)
    link_gitee: str = Field(default="", max_length=300)
    link_live: str = Field(default="", max_length=300)
    link_docs: str = Field(default="", max_length=300)
    # developing / active / archived / planned，取值由 schema 的 Literal 约束
    status: str = Field(default="developing", max_length=20)
    # 自定义展示文案，留空时前端按 status 取默认中文
    status_label: str = Field(default="", max_length=20)
    is_featured: bool = Field(default=False)
    sort: int = Field(default=0)
    created_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
    updated_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
