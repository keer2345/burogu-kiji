"""说说（短动态）与它的评论。

两个旧库遗留点必须在这里消化，不能漏到接口层：

1. `chatter.images` 是 **TEXT 存 JSON**：接口收 `list[str]`，库里是字符串。
   解析一律包 try/except —— 手工改库、早期版本写坏的数据都可能让
   `json.loads` 抛异常，一条坏记录不该把整个列表打成 500。
2. `chatter.comments_count` 是**冗余计数**：用 `+1/-1` 维护迟早漂移
   （删评论、删说说、并发写入），所以每次变动都在事务里按 `count(*)` 重算，
   并 `FOR UPDATE` 锁住父行 —— 并发新增时两个事务会各自数到 1、双双写回 1。
"""

import json
import logging
from datetime import datetime

from fastapi import HTTPException
from sqlmodel import Session, func, select

from app.models import Chatter, ChatterComment, GitHubUser
from app.schemas import ChatterCommentCreate, ChatterCreate, ChatterUpdate

logger = logging.getLogger(__name__)

_MAX_DEPTH = 10


def _decode_images(raw: str | None) -> list[str]:
    """库里 TEXT → list[str]。坏数据退回空列表并告警，不抛异常。"""
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("说说配图不是合法 JSON，已按空列表处理：%r", raw[:120])
        return []
    if not isinstance(value, list):
        logger.warning("说说配图不是数组，已按空列表处理：%r", raw[:120])
        return []
    return [str(item) for item in value]


def _dump_images(images: list[str]) -> str:
    return json.dumps(images, ensure_ascii=False)


def _user_dict(session: Session, github_user_id: int | None) -> dict | None:
    if not github_user_id:
        return None
    gh = session.get(GitHubUser, github_user_id)
    if gh is None:
        return None
    return {
        "id": gh.id,
        "login": gh.login,
        "avatar": gh.avatar or "",
        "bio": gh.bio or "",
    }


def _chatter_out(c: Chatter) -> dict:
    return {
        "id": c.id,
        "content": c.content,
        "images": _decode_images(c.images),
        "mood": c.mood or "",
        "likes": c.likes,
        "comments_count": c.comments_count,
        "status": c.status,
        "created_at": c.created_at,
        "updated_at": c.updated_at,
    }


def get_chatters(
    session: Session,
    status: str | None = "published",
    page: int = 1,
    size: int = 20,
) -> list[dict]:
    """`status=None` 表示不限状态（管理端）；公开端只传 "published"。"""
    q = select(Chatter)
    if status:
        q = q.where(Chatter.status == status)
    q = q.order_by(Chatter.created_at.desc()).offset((page - 1) * size).limit(size)
    return [_chatter_out(r) for r in session.exec(q).all()]


def get_chatter_by_id(session: Session, chatter_id: int) -> dict:
    c = session.get(Chatter, chatter_id)
    if c is None:
        raise HTTPException(404, "说说不存在")
    return _chatter_out(c)


def count_chatters(session: Session, status: str | None = "published") -> int:
    q = select(func.count(Chatter.id))
    if status:
        q = q.where(Chatter.status == status)
    return session.exec(q).one()


def create_chatter(session: Session, data: ChatterCreate) -> dict:
    content = data.content.strip()
    if not content:
        raise HTTPException(400, "内容不能为空")

    # created_at / updated_at 交给模型的 default_factory：之前这里写
    # `if status == "published": created_at = now()` 是多余的，
    # 而且会让"先存草稿、后发布"的说说排到列表最前面（时间被改成发布时刻）。
    c = Chatter(
        content=content,
        images=_dump_images(data.images),
        mood=data.mood,
        status=data.status,
    )
    session.add(c)
    session.commit()
    session.refresh(c)
    return _chatter_out(c)


def update_chatter(session: Session, chatter_id: int, data: ChatterUpdate) -> dict:
    c = session.get(Chatter, chatter_id)
    if c is None:
        raise HTTPException(404, "说说不存在")

    if data.content is not None:
        content = data.content.strip()
        if not content:
            raise HTTPException(400, "内容不能为空")
        c.content = content
    if data.images is not None:
        c.images = _dump_images(data.images)
    if data.mood is not None:
        c.mood = data.mood
    if data.status is not None:
        c.status = data.status
    c.updated_at = datetime.now()

    session.add(c)
    session.commit()
    session.refresh(c)
    return _chatter_out(c)


def _comment_to_dict(
    session: Session,
    c: ChatterComment,
    *,
    include_ip: bool = False,
    fetch_replies: bool = False,
    only_approved: bool = True,
    depth: int = 0,
) -> dict:
    d: dict = {
        "id": c.id,
        "chatter_id": c.chatter_id,
        "parent_id": c.parent_id,
        "content": c.content,
        "likes": c.likes,
        "status": c.status,
        "created_at": c.created_at,
        "github_user": _user_dict(session, c.github_user_id),
        "replies": [],
    }
    if include_ip:
        d["ip"] = c.ip or ""

    if fetch_replies and depth < _MAX_DEPTH:
        q = select(ChatterComment).where(ChatterComment.parent_id == c.id)
        if only_approved:
            q = q.where(ChatterComment.status == "approved")
        q = q.order_by(ChatterComment.created_at)
        for reply in session.exec(q).all():
            d["replies"].append(
                _comment_to_dict(
                    session,
                    reply,
                    include_ip=include_ip,
                    fetch_replies=True,
                    only_approved=only_approved,
                    depth=depth + 1,
                )
            )
    return d


def get_chatter_comments(session: Session, chatter_id: int) -> list[dict]:
    """公开口径。先确认说说存在：不存在应给 404，而不是一片空白让人以为没人评论。"""
    if session.get(Chatter, chatter_id) is None:
        raise HTTPException(404, "说说不存在")

    rows = list(
        session.exec(
            select(ChatterComment)
            .where(
                ChatterComment.chatter_id == chatter_id,
                ChatterComment.status == "approved",
            )
            .order_by(ChatterComment.created_at.desc())
        ).all()
    )
    by_id = {c.id: _comment_to_dict(session, c) for c in rows}
    roots: list[dict] = []
    for c in rows:
        node = by_id[c.id]
        parent = by_id.get(c.parent_id) if c.parent_id else None
        if parent is not None:
            parent["replies"].append(node)
        elif c.parent_id is None:
            roots.append(node)
    return roots


def get_chatter_comments_admin(
    session: Session,
    status: str | None = None,
    page: int = 1,
    size: int = 20,
) -> list[dict]:
    q = select(ChatterComment).where(ChatterComment.parent_id.is_(None))
    if status:
        q = q.where(ChatterComment.status == status)
    q = (
        q.order_by(ChatterComment.created_at.desc())
        .offset((page - 1) * size)
        .limit(size)
    )
    rows = list(session.exec(q).all())
    return [
        _comment_to_dict(
            session, c, include_ip=True, fetch_replies=True, only_approved=False
        )
        for c in rows
    ]


def _sync_comment_count(session: Session, chatter_id: int) -> None:
    """按实际行数重算 comments_count（调用方负责锁住父行）。"""
    total = session.exec(
        select(func.count(ChatterComment.id)).where(
            ChatterComment.chatter_id == chatter_id
        )
    ).one()
    chatter = session.get(Chatter, chatter_id)
    if chatter is not None and chatter.comments_count != total:
        chatter.comments_count = total
        session.add(chatter)


def create_chatter_comment(
    session: Session,
    data: ChatterCommentCreate,
    github_user: GitHubUser | None = None,
    ip: str = "",
) -> dict:
    if github_user is None:
        raise HTTPException(401, "请先登录 GitHub")

    content = data.content.strip()
    if not content:
        raise HTTPException(400, "评论内容不能为空")

    # 锁父行：并发新增时两个事务各自数到 1、双双写回 1，计数会永久偏小
    chatter = session.exec(
        select(Chatter).where(Chatter.id == data.chatter_id).with_for_update()
    ).first()
    if chatter is None:
        raise HTTPException(404, "说说不存在")

    if data.parent_id:
        parent = session.get(ChatterComment, data.parent_id)
        if parent is None:
            raise HTTPException(404, "被回复的评论不存在")
        if parent.chatter_id != data.chatter_id:
            raise HTTPException(400, "被回复的评论不属于这条说说")

    comment = ChatterComment(
        chatter_id=data.chatter_id,
        parent_id=data.parent_id,
        github_user_id=github_user.id,
        content=content,
        ip=ip,
    )
    session.add(comment)
    session.flush()
    _sync_comment_count(session, data.chatter_id)
    session.commit()
    session.refresh(comment)
    return _comment_to_dict(session, comment)


def update_chatter_comment_status(
    session: Session, comment_id: int, status: str
) -> dict:
    # 锁行再改：和删/建共用同一条加锁顺序（先父后子），避免死锁
    comment = session.exec(
        select(ChatterComment).where(ChatterComment.id == comment_id).with_for_update()
    ).first()
    if comment is None:
        raise HTTPException(404, "评论不存在")
    comment.status = status
    session.add(comment)
    session.commit()
    session.refresh(comment)
    return _comment_to_dict(session, comment, include_ip=True)


def _descendant_ids(session: Session, root_id: int) -> list[int]:
    seen: set[int] = {root_id}
    order: list[int] = []
    frontier = [root_id]
    while frontier:
        children = list(
            session.exec(
                select(ChatterComment.id).where(ChatterComment.parent_id.in_(frontier))
            ).all()
        )
        frontier = [cid for cid in children if cid not in seen]
        seen.update(frontier)
        order.extend(frontier)
    return order


def delete_chatter_comment(session: Session, comment_id: int) -> None:
    """删评论连同子回复，然后重算所属说说的评论数。"""
    comment = session.get(ChatterComment, comment_id)
    if comment is None:
        raise HTTPException(404, "评论不存在")

    chatter_id = comment.chatter_id
    # 先锁父行再动子行：与 create 的加锁顺序一致，避免交叉等待
    session.exec(
        select(Chatter).where(Chatter.id == chatter_id).with_for_update()
    ).first()

    for cid in reversed(_descendant_ids(session, comment_id)):
        child = session.get(ChatterComment, cid)
        if child is not None:
            session.delete(child)
    session.delete(comment)
    session.flush()
    _sync_comment_count(session, chatter_id)
    session.commit()


def delete_chatter(session: Session, chatter_id: int) -> None:
    """删说说连同它的全部评论：`chatter_comment.chatter_id` 有外键但旧库没级联。"""
    c = session.get(Chatter, chatter_id)
    if c is None:
        raise HTTPException(404, "说说不存在")

    for comment in session.exec(
        select(ChatterComment).where(ChatterComment.chatter_id == chatter_id)
    ).all():
        session.delete(comment)
    session.flush()
    session.delete(c)
    session.commit()


def toggle_like(session: Session, chatter_id: int, unlike: bool = False) -> dict:
    c = session.exec(
        select(Chatter).where(Chatter.id == chatter_id).with_for_update()
    ).first()
    if c is None:
        raise HTTPException(404, "说说不存在")
    c.likes = max(0, c.likes + (-1 if unlike else 1))
    session.add(c)
    session.commit()
    session.refresh(c)
    return {"likes": c.likes}


def toggle_comment_like(
    session: Session, comment_id: int, unlike: bool = False
) -> dict:
    c = session.exec(
        select(ChatterComment).where(ChatterComment.id == comment_id).with_for_update()
    ).first()
    if c is None:
        raise HTTPException(404, "评论不存在")
    c.likes = max(0, c.likes + (-1 if unlike else 1))
    session.add(c)
    session.commit()
    session.refresh(c)
    return _comment_to_dict(session, c)
