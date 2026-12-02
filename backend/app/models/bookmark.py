"""收藏夹（分类 + 站点）。

表是旧站遗留下来的，列都可空；`create_all` 只建不改，所以模型上的类型
声明必须与库里**实际**类型一致，否则新环境建出来的是另一套结构。
"""

from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

# 旧库的 created_at / updated_at 是 TIMESTAMP（无时区）。SQLModel 0.0.50+
# 会把裸 `datetime` 映射成 TIMESTAMP WITH TIME ZONE，写入 naive 的
# datetime.now() 时直接抛 "Datetime values must have timezone information"。
# 必须显式 sa_type 才能保持无时区 —— 这是本项目踩过四次的同一个坑
# （post / album / project / 这里）。
_NAIVE_DT = DateTime(timezone=False)


class BookmarkCategory(SQLModel, table=True):
    __tablename__ = "bookmark_category"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=50)
    icon: str = Field(default="", max_length=50)
    description: str = Field(default="", max_length=200)
    sort: int = Field(default=0)
    created_at: datetime = Field(default_factory=datetime.now, sa_type=_NAIVE_DT)
    updated_at: datetime = Field(default_factory=datetime.now, sa_type=_NAIVE_DT)


class BookmarkSite(SQLModel, table=True):
    __tablename__ = "bookmark_site"

    id: int | None = Field(default=None, primary_key=True)
    category_id: int = Field(foreign_key="bookmark_category.id")
    name: str = Field(max_length=100)
    url: str = Field(max_length=300)
    icon: str = Field(default="", max_length=500)
    description: str = Field(default="", max_length=300)
    # TEXT 存 JSON 数组；读写都要经过 bookmark_service 的编解码，
    # 且解析失败必须退回空数组 —— 一条脏数据不该把整个收藏夹打成 500。
    platforms: str = Field(default="[]")
    sort: int = Field(default=0)
    created_at: datetime = Field(default_factory=datetime.now, sa_type=_NAIVE_DT)
    updated_at: datetime = Field(default_factory=datetime.now, sa_type=_NAIVE_DT)
