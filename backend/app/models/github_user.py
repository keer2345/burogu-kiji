from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class GitHubUser(SQLModel, table=True):
    """GitHub 账号 —— 站点的「读者身份」，与后台管理员 `User` 是两张表。

    这张表旧库里已经存在（JPA 时期建的），`create_all` 不会改动它，所以字段
    必须逐一对齐真实结构：`avatar` / `bio` 可空且默认空串、`created_at` 是
    `timestamp without time zone`。

    时间列显式写 `sa_type` 的理由同 `user` 表：SQLModel 0.0.50+ 会把裸
    `datetime` 映射成 timestamptz，写入无时区的 `datetime.now()` 直接抛
    "Datetime values must have timezone information" —— 表现为登录回调 500。
    """

    __tablename__ = "github_user"

    id: int | None = Field(default=None, primary_key=True)
    # 旧库已有 UNIQUE(github_user_github_id_key)：OAuth 回调靠它挡住并发重复插入
    github_id: int = Field(unique=True, index=True)
    login: str = Field(max_length=100)
    # 可空是为读旧数据：列定义允许 NULL，历史行里可能真的是 NULL。
    # 输出时统一 `or ""`，不让一个空头像把整个评论列表打成 500。
    avatar: str | None = Field(default="", max_length=500)
    bio: str | None = Field(default="", max_length=500)
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
