"""分类（Category）的增删改查。

分类被所有文章引用，删除最容易出事，所以规则写死在这里：

1. 分类下还有文章时**拒绝删除**（409），不静默把文章改成"未分类" ——
   用户看不出数据被动过，等发现时已经找不到是哪几篇了。
2. 名称与 slug 的规范化、判重走 `app.services.naming`，与标签同一套口径。
3. slug 冲突分两种：调用方**显式指定**时返回 409（他明确要这个地址，
   悄悄改成 `-2` 会让人以为保存成功了）；由 name 自动生成时才依次追加
   `-2`、`-3`。
"""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.models import Category, Post
from app.schemas import CategoryCreate, CategoryUpdate
from app.services.naming import (
    clean_name,
    clean_slug,
    ensure_unique,
    slug_from_name,
    unique_slug,
)


def _out(category: Category) -> dict:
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


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


def list_categories(session: Session) -> list[dict]:
    """按 sort 升序、同序再按 id —— sort 是给后台手动排序用的。"""
    rows = session.exec(select(Category).order_by(Category.sort, Category.id)).all()
    return [_out(c) for c in rows]


def get_category(session: Session, category_id: int) -> dict:
    category = session.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="分类不存在")
    return _out(category)


def create_category(session: Session, data: CategoryCreate) -> dict:
    name = clean_name(data.name)
    explicit_slug = clean_slug(data.slug) if data.slug else None
    ensure_unique(session, Category, name=name, slug=explicit_slug)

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
    return _out(category)


def update_category(session: Session, category_id: int, data: CategoryUpdate) -> dict:
    category = session.get(Category, category_id)
    if category is None:
        raise HTTPException(status_code=404, detail="分类不存在")

    update = data.model_dump(exclude_unset=True)
    name = clean_name(update.pop("name")) if update.get("name") is not None else None
    # slug 传了空串等于没传（前端表单清空时可能这样），不要变成 400
    slug = clean_slug(update.pop("slug")) if update.get("slug") else None
    ensure_unique(session, Category, name=name, slug=slug, exclude_id=category_id)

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
    return _out(category)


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
