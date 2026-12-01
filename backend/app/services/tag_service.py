"""标签（Tag）的增删改查。

1. 删标签要先删 `post_tag` 关联行，否则留下孤儿行；Postgres 外键约束下
   会直接删不掉（和 `post_service.delete_post` 是同一个坑）。文章本身不动 ——
   删标签只是把它从标签云里摘掉，不该影响文章内容。
2. 名称按大小写不敏感判重，与文章写库时隐式建标签的规则对齐
   （见 `post_service._normalize_tags` / `_resolve_tag`）。不对齐的话，
   后台手动建一个 "Vue"、文章里再用 "vue"，就又变回两个标签。
3. 规范化与判重逻辑在 `app.services.naming`，与分类共用。
"""

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlmodel import Session, select

from app.models import PostTag, Tag
from app.schemas import TagCreate, TagUpdate
from app.services.naming import (
    clean_name,
    clean_slug,
    ensure_unique,
    slug_from_name,
    unique_slug,
)


def _out(tag: Tag) -> dict:
    return {
        "id": tag.id,
        "name": tag.name,
        "slug": tag.slug,
        "post_count": tag.post_count,
    }


def list_tags(session: Session) -> list[dict]:
    """按名称排序，与文章详情里 tags 的顺序保持一致。"""
    rows = session.exec(select(Tag).order_by(Tag.name)).all()
    return [_out(t) for t in rows]


def get_tag(session: Session, tag_id: int) -> dict:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")
    return _out(tag)


def create_tag(session: Session, data: TagCreate) -> dict:
    name = clean_name(data.name)
    explicit_slug = clean_slug(data.slug) if data.slug else None
    ensure_unique(session, Tag, name=name, slug=explicit_slug)

    slug = explicit_slug or unique_slug(session, Tag, slug_from_name(name))
    tag = Tag(name=name, slug=slug)
    session.add(tag)
    session.commit()
    session.refresh(tag)
    return _out(tag)


def update_tag(session: Session, tag_id: int, data: TagUpdate) -> dict:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")

    update = data.model_dump(exclude_unset=True)
    name = clean_name(update.pop("name")) if update.get("name") is not None else None
    slug = clean_slug(update.pop("slug")) if update.get("slug") else None
    ensure_unique(session, Tag, name=name, slug=slug, exclude_id=tag_id)

    if name is not None:
        tag.name = name
    if slug is not None:
        tag.slug = slug

    session.add(tag)
    session.commit()
    session.refresh(tag)
    return _out(tag)


def delete_tag(session: Session, tag_id: int) -> None:
    tag = session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")

    # 先删关联再删标签：否则 post_tag 留下指向已删标签的行，文章详情里
    # 会 join 出一个空名字（外键约束开启时更是直接删不掉）。
    session.exec(sa_delete(PostTag).where(PostTag.tag_id == tag_id))
    session.delete(tag)
    session.commit()
