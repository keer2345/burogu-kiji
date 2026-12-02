"""收藏夹相关模型。

写入用严格的长度/URL 约束（错在 422，而不是数据库层报 500）；
读出宽容 —— 旧库里的历史数据可能是任意形状，不能让一条坏记录把列表打崩。
"""

import json
import logging
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger(__name__)

# 与 models 里的 max_length 对齐
NAME_MAX = 100
URL_MAX = 300
ICON_MAX = 500
DESC_MAX = 300
PLATFORM_MAX_ITEMS = 10


def _clean_url(raw: str) -> str:
    """只允许 http(s)。

    url 会被前台直接渲染成 `<a href>`，`javascript:` / `data:` 开头的值
    等于同源 XSS。这里拦在写入口，读出口不校验（历史数据要能照常显示）。
    """
    url = raw.strip()
    if not url:
        raise ValueError("url 不能为空")
    if not url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头")
    return url


def _parse_platforms(value: object) -> list[str]:
    """把一个可能是 JSON 字符串 / 列表 / None 的值规范成 list[str]。

    `platforms` 在库里是 TEXT 存 JSON。手工改库、早期版本写坏的情况都出现过，
    解析失败只告警并退回空数组：少显示几个平台标签，好过整页 500。
    """
    if value is None:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value) if value.strip() else []
        except (TypeError, ValueError):
            logger.warning(
                "收藏夹站点 platforms 不是合法 JSON，已按空数组处理：%r", value[:80]
            )
            return []
    if not isinstance(value, list):
        return []
    # 只留非空字符串元素：库里可能混进 null / 数字
    return [str(item).strip() for item in value if str(item).strip()]


# ---- Category ----


class BookmarkCategoryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    icon: str = Field(default="", max_length=50)
    description: str = Field(default="", max_length=200)
    sort: int = 0

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        # 首尾空白很常见；不归一化就会出现两个「看着一模一样」的分类
        name = value.strip()
        if not name:
            raise ValueError("名称不能为空")
        return name


class BookmarkCategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=50)
    icon: str | None = Field(default=None, max_length=50)
    description: str | None = Field(default=None, max_length=200)
    sort: int | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        name = value.strip()
        if not name:
            raise ValueError("名称不能为空")
        return name


class BookmarkCategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    icon: str
    description: str
    sort: int
    created_at: datetime
    updated_at: datetime | None = None


# ---- Site ----


class BookmarkSiteCreate(BaseModel):
    category_id: int
    name: str = Field(min_length=1, max_length=NAME_MAX)
    url: str = Field(min_length=1, max_length=URL_MAX)
    icon: str = Field(default="", max_length=ICON_MAX)
    description: str = Field(default="", max_length=DESC_MAX)
    platforms: list[str] = Field(default_factory=list, max_length=PLATFORM_MAX_ITEMS)
    sort: int = 0

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return _clean_url(value)


class BookmarkSiteUpdate(BaseModel):
    category_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX)
    url: str | None = Field(default=None, min_length=1, max_length=URL_MAX)
    icon: str | None = Field(default=None, max_length=ICON_MAX)
    description: str | None = Field(default=None, max_length=DESC_MAX)
    platforms: list[str] | None = Field(default=None, max_length=PLATFORM_MAX_ITEMS)
    sort: int | None = None

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        return None if value is None else _clean_url(value)


class BookmarkSiteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    category_id: int
    name: str
    url: str
    icon: str
    description: str
    platforms: list[str] = Field(default_factory=list)
    sort: int
    created_at: datetime
    updated_at: datetime | None = None

    @field_validator("platforms", mode="before")
    @classmethod
    def _decode_platforms(cls, value: object) -> list[str]:
        return _parse_platforms(value)


class BookmarkFull(BookmarkCategoryOut):
    sites: list[BookmarkSiteOut] = Field(default_factory=list)
