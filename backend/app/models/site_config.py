from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel

# 与 app/models/post.py 同一处理：SQLModel 0.0.50 起把裸 `datetime` 当作带时区，
# 写入 naive 值会抛 "Datetime values must have timezone information"，
# 而本表（以及库里其它表）的历史列都是 `timestamp without time zone`。
# 少了 sa_type，创建/更新配置会直接 500。
_TIMESTAMP = DateTime(timezone=False)


def _now() -> datetime:
    return datetime.now()


class SiteConfig(SQLModel, table=True):
    __tablename__ = "site_config"

    id: int | None = Field(default=None, primary_key=True)
    # key 是外部使用的字符串标识（site_title / icp_number ...），
    # 唯一约束同时充当按 key 查询的索引
    key: str = Field(max_length=100, unique=True)
    # 值统一以 **JSON 文本** 存储：字符串存成 "abc"（带引号），数字/布尔原样。
    # 库里既有数据（site_title 等）就是这个形态，所以写入也必须 json.dumps ——
    # 之前 create/update 存裸字符串、batch 存 JSON，导致同一个 key 读回来
    # 可能是 str 也可能是 int，完全取决于当初是哪条路径写进去的。
    value: str = Field(default="")
    description: str = Field(default="", max_length=200)
    updated_at: datetime = Field(default_factory=_now, sa_type=_TIMESTAMP)
