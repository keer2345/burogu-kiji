"""相册 / 照片的请求与响应模型。

字段形状直接对齐前端 `admin/src/api/album.ts` 的 `AlbumItem` / `PhotoItem`：
页面早就写好了（在此之前接口一直是 404），改名会让前端静默拿到 `undefined`。
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

# 图片方向只有这两种，由 `/api/upload/image` 按真实宽高判定后带回来。
# 写成 Literal：拼错的值在入口就 422，而不是存进库以后前端的布局判断
# 永远落到 else 分支、怎么也查不出为什么「竖图当横图显示」。
PhotoOrientation = Literal["landscape", "portrait"]


class AlbumCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    cover: str = Field(default="", max_length=500)
    sort: int = 0


class AlbumUpdate(BaseModel):
    """全部可选：只更新请求里出现过的字段（service 用 exclude_unset）。

    `title` 传空串会被 min_length 拦下 —— 否则相册名可以变成空，
    在后台列表里只剩一个 ID 可认。
    """

    title: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    cover: str | None = Field(default=None, max_length=500)
    sort: int | None = None


class AlbumOut(BaseModel):
    id: int
    title: str
    description: str
    cover: str
    photo_count: int
    sort: int
    created_at: datetime
    updated_at: datetime


class PhotoCreate(BaseModel):
    # album_id 由 service 查一次是否存在：不存在就 404，而不是让数据库的
    # 外键约束抛 IntegrityError（那会变成 500，前端只能看到「服务器错误」）。
    album_id: int = Field(gt=0)
    url: str = Field(min_length=1, max_length=500)
    caption: str = Field(default="", max_length=200)
    orientation: PhotoOrientation = "landscape"
    sort: int = 0


class PhotoOut(BaseModel):
    id: int
    album_id: int
    url: str
    caption: str
    orientation: PhotoOrientation
    sort: int
    created_at: datetime
