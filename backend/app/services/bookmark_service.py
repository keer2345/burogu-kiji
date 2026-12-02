"""收藏夹服务。

两条纪律：

1. **不把 ORM 实例直接交给 FastAPI，也不在 ORM 实例上改字段值。**
   `platforms` 在库里是 TEXT，接口要的是 `list[str]`。旧写法是
   `site.platforms = json.loads(...)` 就地改成列表 —— 那个实例仍在 session
   里且被标记为 dirty，同一请求里只要再有 commit，就会把 list 写进 TEXT 列。
   这里统一转成 Pydantic 对象返回，会话里的实体保持数据库原样。
2. **删分类必须连带删站点。** 旧库的 `bookmark_site_category_id_fkey`
   没有 ON DELETE CASCADE，只删父行会外键冲突（500）。
"""

import json
import logging
from datetime import datetime

from fastapi import HTTPException
from sqlmodel import Session, select

from app.models.bookmark import BookmarkCategory, BookmarkSite
from app.schemas.bookmark import (
    BookmarkCategoryCreate,
    BookmarkCategoryOut,
    BookmarkCategoryUpdate,
    BookmarkFull,
    BookmarkSiteCreate,
    BookmarkSiteOut,
    BookmarkSiteUpdate,
)

logger = logging.getLogger(__name__)


def _category_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="分类不存在")


def _site_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="站点不存在")


def _dump_platforms(platforms: list[str]) -> str:
    """list[str] → JSON 文本，顺带清理空项。"""
    cleaned = [str(item).strip() for item in platforms if str(item).strip()]
    return json.dumps(cleaned, ensure_ascii=False)


def _category_out(cat: BookmarkCategory) -> BookmarkCategoryOut:
    return BookmarkCategoryOut.model_validate(cat)


def _site_out(site: BookmarkSite) -> BookmarkSiteOut:
    # model_validate 会走 BookmarkSiteOut 的 before-validator：
    # platforms 的 JSON 文本在这里被解析，脏数据退回空数组
    return BookmarkSiteOut.model_validate(site)


# ---- Category ----


def get_categories(session: Session) -> list[BookmarkCategoryOut]:
    # sort 默认全是 0，只按 sort 排会在刷新后换位，用 id 兜底
    rows = session.exec(
        select(BookmarkCategory).order_by(BookmarkCategory.sort, BookmarkCategory.id)
    ).all()
    return [_category_out(row) for row in rows]


def create_category(
    session: Session, data: BookmarkCategoryCreate
) -> BookmarkCategoryOut:
    cat = BookmarkCategory(**data.model_dump())
    session.add(cat)
    session.commit()
    session.refresh(cat)
    return _category_out(cat)


def update_category(
    session: Session, cat_id: int, data: BookmarkCategoryUpdate
) -> BookmarkCategoryOut:
    cat = session.get(BookmarkCategory, cat_id)
    if cat is None:
        raise _category_not_found()

    # exclude_unset 保留「没传就不动」；再滤掉显式 null ——
    # name 是 NOT NULL，把 null 写进去会在 commit 时炸成 500
    changes = {
        key: value
        for key, value in data.model_dump(exclude_unset=True).items()
        if value is not None
    }
    for key, value in changes.items():
        setattr(cat, key, value)
    cat.updated_at = datetime.now()

    session.add(cat)
    session.commit()
    session.refresh(cat)
    return _category_out(cat)


def delete_category(session: Session, cat_id: int) -> None:
    cat = session.get(BookmarkCategory, cat_id)
    if cat is None:
        raise _category_not_found()

    # 先删子行：外键没有级联删除，顺序反了就是 500
    sites = session.exec(
        select(BookmarkSite).where(BookmarkSite.category_id == cat_id)
    ).all()
    for site in sites:
        session.delete(site)
    session.flush()

    session.delete(cat)
    session.commit()


# ---- Site ----


def get_sites(
    session: Session, category_id: int | None = None
) -> list[BookmarkSiteOut]:
    q = select(BookmarkSite)
    if category_id is not None:
        q = q.where(BookmarkSite.category_id == category_id)
    rows = session.exec(q.order_by(BookmarkSite.sort, BookmarkSite.id)).all()
    return [_site_out(row) for row in rows]


def create_site(session: Session, data: BookmarkSiteCreate) -> BookmarkSiteOut:
    # 先确认分类存在：否则 Postgres 直接外键冲突（500），
    # SQLite 则写进一条永远读不到的孤儿站点
    if session.get(BookmarkCategory, data.category_id) is None:
        raise _category_not_found()

    site = BookmarkSite(
        category_id=data.category_id,
        name=data.name,
        url=data.url,
        icon=data.icon,
        description=data.description,
        platforms=_dump_platforms(data.platforms),
        sort=data.sort,
    )
    session.add(site)
    session.commit()
    session.refresh(site)
    return _site_out(site)


def update_site(
    session: Session, site_id: int, data: BookmarkSiteUpdate
) -> BookmarkSiteOut:
    site = session.get(BookmarkSite, site_id)
    if site is None:
        raise _site_not_found()

    changes = {
        key: value
        for key, value in data.model_dump(exclude_unset=True).items()
        if value is not None
    }

    # 换分类同样要先确认目标分类存在
    new_category_id = changes.get("category_id")
    if (
        new_category_id is not None
        and session.get(BookmarkCategory, new_category_id) is None
    ):
        raise _category_not_found()

    if "platforms" in changes:
        changes["platforms"] = _dump_platforms(changes["platforms"])

    for key, value in changes.items():
        setattr(site, key, value)
    site.updated_at = datetime.now()

    session.add(site)
    session.commit()
    session.refresh(site)
    return _site_out(site)


def delete_site(session: Session, site_id: int) -> None:
    site = session.get(BookmarkSite, site_id)
    if site is None:
        raise _site_not_found()
    session.delete(site)
    session.commit()


def get_full_bookmarks(session: Session) -> list[BookmarkFull]:
    """公开收藏夹：分类 + 各自站点。

    一次查全部站点再按 category_id 分组，避免「每个分类一次查询」的 N+1。
    """
    categories = session.exec(
        select(BookmarkCategory).order_by(BookmarkCategory.sort, BookmarkCategory.id)
    ).all()
    sites = session.exec(
        select(BookmarkSite).order_by(BookmarkSite.sort, BookmarkSite.id)
    ).all()

    grouped: dict[int, list[BookmarkSiteOut]] = {}
    for site in sites:
        grouped.setdefault(site.category_id, []).append(_site_out(site))

    return [
        BookmarkFull(
            **_category_out(cat).model_dump(),
            sites=grouped.get(cat.id or 0, []),
        )
        for cat in categories
    ]
