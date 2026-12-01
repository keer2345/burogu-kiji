"""友链（FriendLink）的出入参。

字段与前端 `admin/src/api/friend-link.ts` 的 `FriendLinkItem` 对齐，并补上
`is_approved`：前端新增/编辑表单里本来就有「审核」开关（默认开启），提交时
也会带上这个字段 —— 原先 `FriendLinkCreate` 没声明它，Pydantic 默认丢弃
未声明字段，于是"新建时勾了已审核"被静默吞掉，友链永远落在待审核状态，
而公开接口只返回已审核，等于**建完就看不见**。

长度上限全部取自模型，超长在 schema 层就 422，不要留到 PostgreSQL 抛
StringDataRightTruncation 变成 500。名称压缩空白、URL 协议校验这类需要
「带原因的 400」的规则放在 service 里。
"""

from datetime import datetime

from pydantic import BaseModel, Field

MAX_NAME_LEN = 100
MAX_URL_LEN = 300
MAX_AVATAR_LEN = 500
MAX_DESC_LEN = 300
MAX_SORT = 9999


class FriendLinkCreate(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_NAME_LEN)
    url: str = Field(min_length=1, max_length=MAX_URL_LEN)
    avatar: str = Field(default="", max_length=MAX_AVATAR_LEN)
    description: str = Field(default="", max_length=MAX_DESC_LEN)
    sort: int = Field(default=0, ge=0, le=MAX_SORT)
    # 管理台默认「已审核」；公共站点提交时应保持 False，等后台审核
    is_approved: bool = False


class FriendLinkUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=MAX_NAME_LEN)
    url: str | None = Field(default=None, min_length=1, max_length=MAX_URL_LEN)
    avatar: str | None = Field(default=None, max_length=MAX_AVATAR_LEN)
    description: str | None = Field(default=None, max_length=MAX_DESC_LEN)
    sort: int | None = Field(default=None, ge=0, le=MAX_SORT)
    is_approved: bool | None = None


class FriendLinkOut(BaseModel):
    id: int
    name: str
    url: str
    avatar: str
    description: str
    sort: int
    is_approved: bool
    # 前端表格要渲染「创建时间」「修改时间」两列，模型里两列都非空，
    # 这里不要写成 Optional —— 否则前端拿到 null 再 replace() 会抛错。
    created_at: datetime
    updated_at: datetime
