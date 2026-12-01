"""文章 / 分类 / 标签的读写逻辑。

集中记几个反复踩到的点，供后来者参考：

1. 时间列必须显式 `sa_type`（见 `app/models/post.py`）。SQLModel 0.0.50 把裸
   `datetime` 映射成 timestamptz 并拒绝无时区的值，漏写连一条 Category 都插不进去。
2. 列表接口不能逐条查分类和标签 —— 那是 N+1：10 条文章原本要 30 多次查询。
   现在分类一次取、标签一次 join 取，整页固定 3 次查询。
3. 标签是全局复用的，同步时只重算**受影响**的那几个；原来每次同步都扫全表
   重算所有标签计数，标签一多就明显拖慢。
4. 删文章必须先删 `post_tag` / `post_like`，否则留下孤儿关联行 —— SQLite 默认
   不校验外键时看不出来，Postgres 在外键约束下会直接删不掉。
5. 点赞不是"给计数器 +1"，而是往 `post_like` 插一条 (post_id, user_id)：
   旧写法没有鉴权、没有去重，同一请求连发一千次就能把票数刷到一千。
"""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import delete as sa_delete
from sqlalchemy import func
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from app.models import Category, Post, PostLike, PostTag, Tag
from app.schemas import PostCreate, PostUpdate
from app.services.taxonomy_service import slug_from_name, unique_slug

# 标签名上限与 Tag.name 的 max_length 对齐：不提前拦，Postgres 会以
# "value too long for type character varying(50)" 的形式报 500
_TAG_MAX_LEN = 50

# 列表接口只取这些列，避免把 content 这种大字段整页拉回来
_LIST_COLUMNS = (
    Post.id,
    Post.title,
    Post.slug,
    Post.description,
    Post.cover,
    Post.category_id,
    Post.status,
    Post.is_pinned,
    Post.views,
    Post.likes,
    Post.word_count,
    Post.reading_time,
    Post.published_at,
    Post.created_at,
    Post.updated_at,
)


def _normalize_tags(raw: list[str] | None) -> list[str]:
    """去空白、去重（大小写不敏感），保留首次出现的大小写与顺序。

    去重是必须的：同名标签会往 post_tag 里插两条主键相同的行，直接主键冲突。
    大小写不敏感是为了避免 "Vue" / "vue" 变成两个标签 —— 用户视角是同一个。
    """
    if not raw:
        return []

    seen: set[str] = set()
    names: list[str] = []
    for item in raw:
        name = " ".join(item.split())
        if not name:
            continue
        if len(name) > _TAG_MAX_LEN:
            raise HTTPException(
                status_code=400,
                detail=f"标签「{name[:_TAG_MAX_LEN]}…」超过 {_TAG_MAX_LEN} 个字符",
            )
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def _resolve_tag(session: Session, name: str) -> Tag:
    """按名称取标签，没有就建一个。

    slug 冲突交给 `unique_slug` 自动加后缀 —— 标签名重名太常见，
    隐式创建不该因为地址撞车就让整篇保存失败（显式建标签才报 409）。
    """
    existing = session.exec(
        select(Tag).where(func.lower(Tag.name) == name.lower())
    ).first()
    if existing is not None:
        return existing

    tag = Tag(name=name, slug=unique_slug(session, Tag, slug_from_name(name)))
    session.add(tag)
    session.flush()
    return tag


def _sync_tags(session: Session, post_id: int, names: list[str]) -> set[int]:
    """重设文章标签，返回**受影响的标签 id**（旧的 + 新的），供计数重算用。"""
    old_ids = set(
        session.exec(select(PostTag.tag_id).where(PostTag.post_id == post_id)).all()
    )
    if old_ids:
        session.exec(sa_delete(PostTag).where(PostTag.post_id == post_id))

    new_ids: set[int] = set()
    for name in names:
        tag = _resolve_tag(session, name)
        if tag.id is None:  # pragma: no cover - flush 之后一定有 id
            continue
        new_ids.add(tag.id)
        session.add(PostTag(post_id=post_id, tag_id=tag.id))
    return old_ids | new_ids


def _recount_tags(session: Session, tag_ids: set[int]) -> None:
    """只重算给定的标签。一次 group by 拿到全部计数，避免逐个 count。"""
    ids = {tid for tid in tag_ids if tid}
    if not ids:
        return
    rows = session.exec(
        select(PostTag.tag_id, func.count(PostTag.post_id))
        .where(PostTag.tag_id.in_(ids))
        .group_by(PostTag.tag_id)
    ).all()
    counts = dict(rows)
    for tid in ids:
        tag = session.get(Tag, tid)
        if tag is not None:
            tag.post_count = counts.get(tid, 0)


def _recount_category(session: Session, category_id: int | None) -> None:
    if category_id is None:
        return
    category = session.get(Category, category_id)
    if category is None:  # 分类可能已被删掉
        return
    category.post_count = session.exec(
        select(func.count(Post.id)).where(Post.category_id == category_id)
    ).one()


def _fill_metrics(
    post: Post, *, recompute: bool = False, explicit: set[str] | None = None
) -> None:
    """按内容算字数与阅读时长。

    - 新建/未提供时自动计算（0 视为未提供）；
    - `recompute=True`（正文改动时）强制重算，但调用方显式给出的字段仍然优先。
    """
    if not post.content:
        return
    provided = explicit or set()
    # 只数非空白字符：中英混排时 len() 会把换行和缩进也算进去
    if (recompute or not post.word_count) and "word_count" not in provided:
        post.word_count = len("".join(post.content.split()))
    if (recompute or not post.reading_time) and "reading_time" not in provided:
        post.reading_time = max(1, post.word_count // 300)


def _ensure_slug_free(
    session: Session, slug: str, exclude_id: int | None = None
) -> None:
    """slug 冲突提前拦成 409，别让唯一索引抛出 500。"""
    q = select(Post.id).where(Post.slug == slug)
    if exclude_id is not None:
        q = q.where(Post.id != exclude_id)
    if session.exec(q).first() is not None:
        raise HTTPException(status_code=409, detail=f"slug「{slug}」已被占用")


def _ensure_category_exists(session: Session, category_id: int | None) -> None:
    """分类不存在就返回 404。

    不校验的话，写入时 PostgreSQL 外键会抛 IntegrityError，前端只能看到
    一个 500，看不出是"分类 id 填错了"。
    """
    if category_id is None:
        return
    if session.get(Category, category_id) is None:
        raise HTTPException(status_code=404, detail=f"分类 id={category_id} 不存在")


def _relations(
    session: Session, posts: list[Post]
) -> tuple[dict[int, str], dict[int, list[str]]]:
    """批量取分类名与标签名，替代逐条查询。

    分类一次 IN 查询、标签一次 join 查询；整页文章因此只多 2 次查询，
    与条数无关（原本是每条 2 次，10 条就是 20 次）。
    """
    post_ids = [p.id for p in posts if p.id is not None]
    if not post_ids:
        return {}, {}

    category_ids = {p.category_id for p in posts if p.category_id is not None}
    category_names: dict[int, str] = {}
    if category_ids:
        for cid, name in session.exec(
            select(Category.id, Category.name).where(Category.id.in_(category_ids))
        ).all():
            category_names[cid] = name

    tag_names: dict[int, list[str]] = {pid: [] for pid in post_ids}
    for pid, name in session.exec(
        select(PostTag.post_id, Tag.name)
        .join(Tag, Tag.id == PostTag.tag_id)
        .where(PostTag.post_id.in_(post_ids))
        .order_by(Tag.name)
    ).all():
        tag_names.setdefault(pid, []).append(name)

    return category_names, tag_names


def _post_to_dict(
    post: Post,
    category_name: str = "",
    tag_names: list[str] | None = None,
    *,
    include_content: bool = False,
) -> dict:
    data = {
        "id": post.id,
        "title": post.title,
        "slug": post.slug,
        "description": post.description,
        "cover": post.cover,
        "category": category_name,
        "tags": tag_names or [],
        "status": post.status,
        "is_pinned": post.is_pinned,
        "views": post.views,
        "likes": post.likes,
        "word_count": post.word_count,
        "reading_time": post.reading_time,
        "published_at": post.published_at,
        "created_at": post.created_at,
        "updated_at": post.updated_at,
    }
    if include_content:
        data["content"] = post.content
    return data


def _serialize_one(session: Session, post: Post, *, include_content: bool) -> dict:
    category_names, tag_names = _relations(session, [post])
    return _post_to_dict(
        post,
        category_names.get(post.category_id or 0, ""),
        tag_names.get(post.id or 0, []),
        include_content=include_content,
    )


def get_posts(
    session: Session,
    status: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    page: int = 1,
    size: int = 10,
) -> list[dict]:
    q = select(Post).options(load_only(*_LIST_COLUMNS))

    if status:
        q = q.where(Post.status == status)

    if category:
        category_id = session.exec(
            select(Category.id).where(Category.slug == category)
        ).first()
        if category_id is None:
            # 分类不存在就返回空，而不是"不过滤" —— 原来会退化成返回全部文章
            return []
        q = q.where(Post.category_id == category_id)

    if tag:
        tag_id = session.exec(select(Tag.id).where(Tag.slug == tag)).first()
        if tag_id is None:
            return []
        q = q.where(
            Post.id.in_(select(PostTag.post_id).where(PostTag.tag_id == tag_id))
        )

    q = q.order_by(Post.is_pinned.desc(), Post.created_at.desc())
    q = q.offset((page - 1) * size).limit(size)
    posts = list(session.exec(q).all())

    category_names, tag_names = _relations(session, posts)
    return [
        _post_to_dict(
            post,
            category_names.get(post.category_id or 0, ""),
            tag_names.get(post.id or 0, []),
        )
        for post in posts
    ]


def get_post_by_slug(
    session: Session,
    slug: str,
    *,
    published_only: bool = False,
    count_view: bool = True,
) -> dict:
    post = session.exec(select(Post).where(Post.slug == slug)).first()
    if post is None:
        raise HTTPException(status_code=404, detail="文章不存在")
    if published_only and post.status != "published":
        # 未登录时草稿一律按"不存在"处理，不泄漏"这里确实有篇文章"
        raise HTTPException(status_code=404, detail="文章不存在")

    if count_view:
        post.views += 1
        session.add(post)
        session.commit()
        session.refresh(post)

    return _serialize_one(session, post, include_content=True)


def get_post_by_id(session: Session, post_id: int) -> dict:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="文章不存在")
    return _serialize_one(session, post, include_content=True)


def create_post(session: Session, data: PostCreate) -> dict:
    tag_names = _normalize_tags(data.tags)
    payload = data.model_dump(exclude={"tags"})
    payload["slug"] = payload["slug"].strip()
    _ensure_slug_free(session, payload["slug"])
    _ensure_category_exists(session, payload["category_id"])

    post = Post(**payload)
    _fill_metrics(post)
    if post.status == "published" and post.published_at is None:
        post.published_at = datetime.now()

    session.add(post)
    session.flush()

    tag_ids = _sync_tags(session, post.id, tag_names) if tag_names else set()
    _recount_tags(session, tag_ids)
    _recount_category(session, post.category_id)

    session.commit()
    session.refresh(post)
    return _serialize_one(session, post, include_content=True)


def update_post(session: Session, post_id: int, data: PostUpdate) -> dict:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="文章不存在")

    tag_names = data.tags
    update_data = data.model_dump(exclude_unset=True, exclude={"tags"})

    if "slug" in update_data:
        update_data["slug"] = update_data["slug"].strip()
        _ensure_slug_free(session, update_data["slug"], exclude_id=post_id)
    if "category_id" in update_data:
        _ensure_category_exists(session, update_data["category_id"])

    old_category_id = post.category_id
    old_status = post.status
    for key, value in update_data.items():
        setattr(post, key, value)

    # 正文变了就重算字数/时长；调用方同一次显式给出的值仍然优先。
    # 原来只在"字数为 0"时算，改完正文再保存，字数会一直停在第一次的值上。
    if "content" in update_data:
        _fill_metrics(
            post,
            recompute=True,
            explicit=set(update_data) & {"word_count", "reading_time"},
        )

    if post.status == "published" and old_status != "published":
        # 首次发布才记发布时间；改回草稿不清空，保留历史
        post.published_at = post.published_at or datetime.now()

    post.updated_at = datetime.now()
    session.add(post)
    session.flush()

    if tag_names is not None:
        _recount_tags(session, _sync_tags(session, post_id, _normalize_tags(tag_names)))

    _recount_category(session, old_category_id)
    if post.category_id != old_category_id:
        _recount_category(session, post.category_id)

    session.commit()
    session.refresh(post)
    return _serialize_one(session, post, include_content=True)


def delete_post(session: Session, post_id: int) -> None:
    post = session.get(Post, post_id)
    if post is None:
        raise HTTPException(status_code=404, detail="文章不存在")

    tag_ids = set(
        session.exec(select(PostTag.tag_id).where(PostTag.post_id == post_id)).all()
    )
    category_id = post.category_id

    # 先删关联再删主表：否则 post_tag / post_like 留下孤儿行
    # （外键约束开启时更是直接删不掉）
    session.exec(sa_delete(PostTag).where(PostTag.post_id == post_id))
    session.exec(sa_delete(PostLike).where(PostLike.post_id == post_id))
    session.delete(post)
    session.flush()

    _recount_tags(session, tag_ids)
    _recount_category(session, category_id)
    session.commit()


def count_posts(session: Session, status: str | None = None) -> int:
    q = select(func.count(Post.id))
    if status:
        q = q.where(Post.status == status)
    return session.exec(q).one()


def set_like(
    session: Session, post_id: int, user_id: int | None, *, liked: bool
) -> dict:
    """把「当前用户对这篇文章的点赞状态」设成 liked，并返回最新票数。

    幂等是关键：重复 like 不会把计数刷上去，重复 unlike 也不会把别人的票
    算到自己头上。真正的票数只由 `post_like` 的行数决定，`post.likes`
    每次重算 —— 历史脏数据（老版本计数器被刷过）会因此自愈。
    """
    if user_id is None:  # pragma: no cover - 登录用户必然有 id
        raise HTTPException(status_code=401, detail="登录状态无效或已过期")

    post = session.get(Post, post_id)
    if post is None or post.status != "published":
        # 草稿不给点赞，也不告诉匿名/普通用户"这里确实有篇草稿"
        raise HTTPException(status_code=404, detail="文章不存在")

    existing = session.get(PostLike, (post_id, user_id))
    if liked and existing is None:
        session.add(PostLike(post_id=post_id, user_id=user_id))
        session.flush()
    elif not liked and existing is not None:
        session.delete(existing)
        session.flush()

    post.likes = session.exec(
        select(func.count()).select_from(PostLike).where(PostLike.post_id == post_id)
    ).one()
    session.add(post)
    session.commit()
    session.refresh(post)
    return {"likes": post.likes, "liked": liked}
