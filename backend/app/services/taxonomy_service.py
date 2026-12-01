"""分类与标签（字典表）的增删改查。

这两张表被所有文章引用，删除与改名最容易出事，所以规则写死在这里：

1. 分类下还有文章时**拒绝删除**（409），不静默把文章改成"未分类" ——
   用户看不出数据被动过，等发现时已经找不到是哪几篇了。
2. 删标签要先删 `post_tag` 关联行，否则留下孤儿行；Postgres 外键约束下
   会直接删不掉（和 `post_service.delete_post` 是同一个坑）。
3. 名称按大小写不敏感判重。文章写库时隐式建标签已经在按 casefold 合并
   （见 `post_service._normalize_tags`），这里必须对齐，否则后台手动
   建一个 "Vue"，文章里再用 "vue"，就又变回两个标签。
4. slug 冲突分两种：调用方**显式指定**时返回 409（他明确要这个地址，
   悄悄改成 `-2` 会让人以为保存成功了）；由 name 自动生成时才依次
   追加 `-2`、`-3`。
"""

import re
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import func
from sqlmodel import Session, select

from app.models import Category, Post, PostTag, Tag
from app.schemas import CategoryCreate, CategoryUpdate, TagCreate, TagUpdate

# 与 Category.name / Tag.name / *.slug 的 max_length 对齐
_MAX_LEN = 50

# \w 在 Python 里默认按 Unicode 匹配：字母、数字、下划线、中文都算，
# 正好覆盖 slug 需要的字符集，额外放开短横线。空白在规范化阶段换成短横线。
# 拦掉 "/"、"."、"?" 这类字符，避免 slug 被拼进 URL 后产生歧义。
_SLUG_RE = re.compile(r"^[\w-]+$")


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


def _clean_name(raw: str) -> str:
    """压缩内部空白并校验长度。

    "  Vue 基础  " 与 "Vue 基础" 是同一个名字 —— 前端输入框里带首尾空格很常见，
    不归一化就会出现两个看着完全一样的分类。
    """
    name = " ".join(raw.split())
    if not name:
        raise _bad_request("名称不能为空")
    if len(name) > _MAX_LEN:
        raise _bad_request(f"名称不能超过 {_MAX_LEN} 个字符")
    return name


def slug_from_name(name: str) -> str:
    """由名称生成 slug：转小写、空白换短横线、截断到长度上限。

    中文原样保留（`/api/posts?category=前端开发` 能用，前端会做 URL 编码），
    比强行音译或丢弃更可控。
    """
    return "-".join(name.lower().split())[:_MAX_LEN] or "item"


def _clean_slug(raw: str) -> str:
    slug = "-".join(raw.split()).lower()
    if not slug:
        raise _bad_request("slug 不能为空")
    if len(slug) > _MAX_LEN:
        raise _bad_request(f"slug 不能超过 {_MAX_LEN} 个字符")
    if not _SLUG_RE.match(slug):
        raise _bad_request("slug 只能包含字母、数字、中文、下划线与短横线")
    return slug


def _slug_taken(
    session: Session,
    model: type[Category] | type[Tag],
    slug: str,
    exclude_id: int | None,
) -> bool:
    q = select(model.id).where(model.slug == slug)
    if exclude_id is not None:
        q = q.where(model.id != exclude_id)
    return session.exec(q).first() is not None


def unique_slug(
    session: Session,
    model: type[Category] | type[Tag],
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
    while _slug_taken(session, model, slug, exclude_id):
        suffix += 1
        tail = f"-{suffix}"
        slug = base[: _MAX_LEN - len(tail)] + tail
    return slug


def _ensure_unique(
    session: Session,
    model: type[Category] | type[Tag],
    *,
    name: str | None = None,
    slug: str | None = None,
    exclude_id: int | None = None,
) -> None:
    """名称与 slug 都按"不区分大小写"判重，冲突返回 409。"""
    if name is not None:
        q = select(model.id).where(func.lower(model.name) == name.lower())
        if exclude_id is not None:
            q = q.where(model.id != exclude_id)
        if session.exec(q).first() is not None:
            raise _conflict(f"名称「{name}」已存在")
    if slug is not None and _slug_taken(session, model, slug, exclude_id):
        raise _conflict(f"slug「{slug}」已被占用")


def _category_out(category: Category) -> dict:
    return {
        "id": category.id,
        "name": category.name,
        "slug": category.slug,
        "description": category.description,
        "sort": category.sort,
        "post_count": category.post_count,
        "created_at": category.created_at,
        "updated_at": category.updated_at,
    }


def _tag_out(tag: Tag) -> dict:
    return {
        "id": tag.id,
        "name": tag.name,
        "slug": tag.slug,
        "post_count": tag.post_count,
    }


# ---------------------------------------------------------------- 分类


def list_categories(session: Session) -> list[dict]:
    """按 sort 升序、同序再按 id —— sort 是给后台手动排序用的。"""
    rows = session.exec(select(Category).order_by(Category.sort, Category.id)).all()
    return [_category_out(c) for c in rows]


def get_category(session: Session, category_id: int) -> dict:
    category = session.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="分类不存在")
    return _category_out(category)


def create_category(session: Session, data: CategoryCreate) -> dict:
    name = _clean_name(data.name)
    explicit_slug = _clean_slug(data.slug) if data.slug else None
    _ensure_unique(session, Category, name=name, slug=explicit_slug)

    slug = explicit_slug or unique_slug(session, Category, slug_from_name(name))
    category = Category(
        name=name,
        slug=slug,
        description=data.description.strip(),
        sort=data.sort,
    )
    session.add(category)
    session.commit()
    session.refresh(category)
    return _category_out(category)


def update_category(session: Session, category_id: int, data: CategoryUpdate) -> dict:
    category = session.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="分类不存在")

    update = data.model_dump(exclude_unset=True)
    name = _clean_name(update.pop("name")) if update.get("name") is not None else None
    # slug 传了空串等于没传（前端表单清空时可能这样），不要变成 400
    slug = _clean_slug(update.pop("slug")) if update.get("slug") else None
    _ensure_unique(session, Category, name=name, slug=slug, exclude_id=category_id)

    if name is not None:
        category.name = name
    if slug is not None:
        category.slug = slug
    if update.get("description") is not None:
        category.description = update["description"].strip()
    if update.get("sort") is not None:
        category.sort = update["sort"]

    category.updated_at = datetime.now()
    session.add(category)
    session.commit()
    session.refresh(category)
    return _category_out(category)


def delete_category(session: Session, category_id: int) -> None:
    category = session.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="分类不存在")

    # 有文章就拒绝：静默把 category_id 置空等于让文章从分类页消失，
    # 而使用者只会看到"分类没了、文章还在"，很难联想到是删分类导致的。
    count = session.exec(
        select(func.count(Post.id)).where(Post.category_id == category_id)
    ).one()
    if count:
        raise _conflict(f"该分类下还有 {count} 篇文章，请先移动或删除这些文章")

    session.delete(category)
    session.commit()


# ---------------------------------------------------------------- 标签


def list_tags(session: Session) -> list[dict]:
    """按名称排序，与文章详情里 tags 的顺序保持一致。"""
    rows = session.exec(select(Tag).order_by(Tag.name)).all()
    return [_tag_out(t) for t in rows]


def get_tag(session: Session, tag_id: int) -> dict:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")
    return _tag_out(tag)


def create_tag(session: Session, data: TagCreate) -> dict:
    name = _clean_name(data.name)
    explicit_slug = _clean_slug(data.slug) if data.slug else None
    _ensure_unique(session, Tag, name=name, slug=explicit_slug)

    slug = explicit_slug or unique_slug(session, Tag, slug_from_name(name))
    tag = Tag(name=name, slug=slug)
    session.add(tag)
    session.commit()
    session.refresh(tag)
    return _tag_out(tag)


def update_tag(session: Session, tag_id: int, data: TagUpdate) -> dict:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")

    update = data.model_dump(exclude_unset=True)
    name = _clean_name(update.pop("name")) if update.get("name") is not None else None
    slug = _clean_slug(update.pop("slug")) if update.get("slug") else None
    _ensure_unique(session, Tag, name=name, slug=slug, exclude_id=tag_id)

    if name is not None:
        tag.name = name
    if slug is not None:
        tag.slug = slug

    session.add(tag)
    session.commit()
    session.refresh(tag)
    return _tag_out(tag)


def delete_tag(session: Session, tag_id: int) -> None:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")

    # 先删关联再删标签：否则 post_tag 留下指向已删标签的行，文章详情里
    # 会 join 出一个空名字（外键约束开启时更是直接删不掉）。
    # 文章本身不动 —— 删标签不该影响文章内容，只是从标签云里摘掉。
    session.exec(sa_delete(PostTag).where(PostTag.tag_id == tag_id))
    session.delete(tag)
    session.commit()
