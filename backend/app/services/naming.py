"""名称与 slug 的规范化、判重 —— 分类、标签、项目共用的一套规则。

为什么不各写一份：`Category` 与 `Tag` 都是 "name + slug" 的字典表，判重口径
必须完全一致。同样的逻辑写两遍迟早会漂移（一边压缩空白、一边不压缩），
结果就是"看着一模一样、其实是两个条目"。文章写库时隐式建标签
（`post_service._resolve_tag`）用的也是这里的函数。项目只有 slug 唯一，
同样借这里的规范化与判重。

这个模块只做纯数据规范化 + 一次判重查询，**不碰事务**：commit 由各 service
自己负责，避免"顺手提交"把别人的未完成改动一起落库。
"""

import re

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.models import Category, Project, Tag

# 默认长度上限，与 Category.name / Tag.name / *.slug 的 max_length 对齐。
# 项目的 name/slug 是 100，调用时传 max_len 覆盖。
MAX_LEN = 50

# \w 在 Python 里默认按 Unicode 匹配：字母、数字、下划线、中文都算，
# 正好覆盖 slug 需要的字符集，额外放开短横线。空白在规范化阶段换成短横线。
# 拦掉 "/"、"."、"?" 这类字符，避免 slug 被拼进 URL 后产生歧义。
_SLUG_RE = re.compile(r"^[\w-]+$")

# 这几张表结构一致（都有 id / name / slug），判重函数通用。
# 项目的 name 不唯一，只借这里的 slug 判重。
Model = type[Category] | type[Project] | type[Tag]


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


def clean_name(raw: str, *, max_len: int = MAX_LEN) -> str:
    """压缩内部空白并校验长度。

    "  Vue 基础  " 与 "Vue 基础" 是同一个名字 —— 前端输入框里带首尾空格很常见，
    不归一化就会出现两个看着完全一样的条目。
    """
    name = " ".join(raw.split())
    if not name:
        raise _bad_request("名称不能为空")
    if len(name) > max_len:
        raise _bad_request(f"名称不能超过 {max_len} 个字符")
    return name


def clean_slug(raw: str, *, max_len: int = MAX_LEN) -> str:
    """规范并校验调用方**显式给出**的 slug。"""
    slug = "-".join(raw.split()).lower()
    if not slug:
        raise _bad_request("slug 不能为空")
    if len(slug) > max_len:
        raise _bad_request(f"slug 不能超过 {max_len} 个字符")
    if not _SLUG_RE.match(slug):
        raise _bad_request("slug 只能包含字母、数字、中文、下划线与短横线")
    return slug


def slug_from_name(name: str) -> str:
    """由名称生成 slug：转小写、空白换短横线、截断到长度上限。

    中文原样保留（`/api/posts?category=前端开发` 能用，前端会做 URL 编码），
    比强行音译或丢弃更可控。
    """
    return "-".join(name.lower().split())[:MAX_LEN] or "item"


def slug_taken(
    session: Session,
    model: Model,
    slug: str,
    exclude_id: int | None = None,
) -> bool:
    q = select(model.id).where(model.slug == slug)
    if exclude_id is not None:
        q = q.where(model.id != exclude_id)
    return session.exec(q).first() is not None


def unique_slug(
    session: Session,
    model: Model,
    base: str,
    *,
    exclude_id: int | None = None,
) -> str:
    """base 已被占用就依次追加 -2、-3……，用于**自动生成**的 slug。

    文章写库时隐式建标签走的也是这里：标签名重名很常见（"Python" 换个大小写），
    自动创建不该因为 slug 撞车就整个请求失败。
    """
    slug = base
    suffix = 1
    while slug_taken(session, model, slug, exclude_id):
        suffix += 1
        tail = f"-{suffix}"
        slug = base[: MAX_LEN - len(tail)] + tail
    return slug


def ensure_unique(
    session: Session,
    model: Model,
    *,
    name: str | None = None,
    slug: str | None = None,
    exclude_id: int | None = None,
) -> None:
    """名称与 slug 都按"不区分大小写"判重，冲突返回 409。

    只检查传进来的那一项：更新接口常常只改描述，不该因为 name 为 None
    就去查"名称 None 是否存在"。
    """
    if name is not None:
        q = select(model.id).where(func.lower(model.name) == name.lower())
        if exclude_id is not None:
            q = q.where(model.id != exclude_id)
        if session.exec(q).first() is not None:
            raise _conflict(f"名称「{name}」已存在")
    if slug is not None and slug_taken(session, model, slug, exclude_id):
        raise _conflict(f"slug「{slug}」已被占用")
