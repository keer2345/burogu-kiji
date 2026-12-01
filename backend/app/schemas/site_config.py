"""站点配置（SiteConfig）的出入参。

字段与前端 `admin/src/api/siteConfig.ts` 的 `SiteConfigItem` 对齐：id / key /
value / description / **updated_at** —— 原先 `SiteConfigOut` 漏了 updated_at，
而前端表格要用它渲染「更新时间」列，导致那一列永远是空的。

`value` 用 `Any` 而不是 `str`：库里的值以 JSON 文本存储，可能是字符串，
也可能是布尔/数字（比如 `enable_comments: true`）。用 `str` 会把这些值
在出入参上"压平"成字符串，与存储形态对不上。
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# 与 SiteConfig.key 的 max_length 对齐；超长在 schema 层就 422，
# 不要留到数据库抛 StringDataRightTruncation 变成 500
MAX_KEY_LEN = 100


class SiteConfigCreate(BaseModel):
    key: str = Field(min_length=1, max_length=MAX_KEY_LEN)
    value: Any = ""
    description: str = Field(default="", max_length=200)


class SiteConfigUpdate(BaseModel):
    # 只改传进来的字段：description 用 None 表示"没传"，因此传空串可以把说明清空
    # （原实现写的是 `if data.description:`，传 "" 会被当成"没传"，永远清不掉）
    value: Any = ""
    description: str | None = Field(default=None, max_length=200)


class SiteConfigOut(BaseModel):
    id: int
    key: str
    value: Any
    description: str
    updated_at: datetime
