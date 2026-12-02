"""访客记录。

一行 = 一次页面访问。IP / UA / 地理位置都是**个人信息**，只有管理端
（带管理员令牌）能读，公开接口一个字段都不返回。
"""

from datetime import datetime

from sqlalchemy import DateTime
from sqlmodel import Field, SQLModel


class Visitor(SQLModel, table=True):
    __tablename__ = "visitor"

    id: int | None = Field(default=None, primary_key=True)
    # 45 字符：IPv6 全展开最长 45
    ip: str = Field(max_length=45)
    path: str = Field(default="", max_length=500)
    # 旧库是 TEXT；UA 动辄两三百字符，别声明成 VARCHAR(n)
    user_agent: str = Field(default="")
    city: str = Field(default="", max_length=100)
    region: str = Field(default="", max_length=100)
    country: str = Field(default="", max_length=100)
    district: str = Field(default="", max_length=100)
    org: str = Field(default="", max_length=200)
    asn: str = Field(default="", max_length=50)
    is_mobile: bool = Field(default=False)
    is_proxy: bool = Field(default=False)
    is_hosting: bool = Field(default=False)
    browser: str = Field(default="", max_length=50)
    os: str = Field(default="", max_length=50)
    device_type: str = Field(default="", max_length=20)
    # 旧库是 TIMESTAMP（无时区）。裸 datetime 会被 SQLModel 映射成 timestamptz，
    # 写入 naive 值直接抛异常，按日期过滤的仪表盘查询也会炸。
    created_at: datetime = Field(
        default_factory=datetime.now, sa_type=DateTime(timezone=False)
    )
