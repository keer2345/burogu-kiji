"""留言板（顶层留言 + 回复）。

结构与评论一致，坑也一致：自引用外键、旧表没有级联删除、公开口径不能带 IP。
`message` 表还多一个 `parent_id` 上的索引（旧库有），删除同样要先清理回复。
"""

from fastapi import HTTPException
from sqlmodel import Session, func, select

from app.models import GitHubUser, Message
from app.schemas import MessageCreate

_MAX_DEPTH = 10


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


def _message_to_dict(
    session: Session,
    msg: Message,
    *,
    include_ip: bool = False,
    only_approved: bool = True,
    depth: int = 0,
) -> dict:
    d: dict = {
        "id": msg.id,
        "github_user_id": msg.github_user_id,
        "parent_id": msg.parent_id,
        "content": msg.content,
        "status": msg.status,
        "likes": msg.likes,
        "created_at": msg.created_at,
        "github_user": _user_dict(session, msg.github_user_id),
        "replies": [],
    }
    if include_ip:
        d["ip"] = msg.ip or ""

    if depth < _MAX_DEPTH:
        q = select(Message).where(Message.parent_id == msg.id)
        if only_approved:
            q = q.where(Message.status == "approved")
        q = q.order_by(Message.created_at)
        for reply in session.exec(q).all():
            d["replies"].append(
                _message_to_dict(
                    session,
                    reply,
                    include_ip=include_ip,
                    only_approved=only_approved,
                    depth=depth + 1,
                )
            )
    return d


def get_messages(
    session: Session,
    status: str | None = "approved",
    page: int = 1,
    size: int = 20,
    *,
    include_ip: bool = False,
) -> list[dict]:
    """只返回顶层留言，回复挂在 `replies` 里。

    `status=None` 表示不限状态（管理端用）；公开端永远传 "approved"，
    此时子回复也只取已审核的 —— 否则一条待审回复会从公开接口漏出去。
    """
    q = select(Message).where(Message.parent_id.is_(None))
    if status:
        q = q.where(Message.status == status)
    q = q.order_by(Message.created_at.desc()).offset((page - 1) * size).limit(size)
    rows = list(session.exec(q).all())
    return [
        _message_to_dict(
            session,
            msg,
            include_ip=include_ip,
            only_approved=status == "approved",
        )
        for msg in rows
    ]


def count_messages(session: Session, status: str | None = "approved") -> int:
    """只数顶层留言：一个主题下十条回复不该让总数变成 11。"""
    q = select(func.count(Message.id)).where(Message.parent_id.is_(None))
    if status:
        q = q.where(Message.status == status)
    return session.exec(q).one()


def create_message(
    session: Session,
    data: MessageCreate,
    github_user: GitHubUser | None = None,
    ip: str = "",
) -> dict:
    if github_user is None:
        raise HTTPException(401, "请先登录 GitHub")

    content = data.content.strip()
    if not content:
        raise HTTPException(400, "留言内容不能为空")

    if data.parent_id:
        parent = session.get(Message, data.parent_id)
        if parent is None:
            raise HTTPException(404, "被回复的留言不存在")
        if parent.parent_id is not None:
            # 只允许两层：再深下去前台的缩进会一路往右跑出屏幕
            raise HTTPException(400, "只能回复顶层留言")

    msg = Message(
        github_user_id=github_user.id,
        parent_id=data.parent_id,
        content=content,
        ip=ip,
    )
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return _message_to_dict(session, msg)


def update_message_status(session: Session, msg_id: int, status: str) -> dict:
    msg = session.get(Message, msg_id)
    if msg is None:
        raise HTTPException(404, "留言不存在")
    msg.status = status
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return _message_to_dict(session, msg, include_ip=True)


def _descendant_ids(session: Session, root_id: int) -> list[int]:
    seen: set[int] = {root_id}
    order: list[int] = []
    frontier = [root_id]
    while frontier:
        children = list(
            session.exec(
                select(Message.id).where(Message.parent_id.in_(frontier))
            ).all()
        )
        frontier = [cid for cid in children if cid not in seen]
        seen.update(frontier)
        order.extend(frontier)
    return order


def delete_message(session: Session, msg_id: int) -> None:
    """删除留言及其回复：自引用外键没有 ON DELETE CASCADE，必须先删子行。"""
    msg = session.get(Message, msg_id)
    if msg is None:
        raise HTTPException(404, "留言不存在")

    for cid in reversed(_descendant_ids(session, msg_id)):
        child = session.get(Message, cid)
        if child is not None:
            session.delete(child)
    session.delete(msg)
    session.commit()


def toggle_like(session: Session, msg_id: int, unlike: bool = False) -> dict:
    """点赞 / 取消。锁行再改，避免并发下丢更新。"""
    msg = session.exec(
        select(Message).where(Message.id == msg_id).with_for_update()
    ).first()
    if msg is None:
        raise HTTPException(404, "留言不存在")
    msg.likes = max(0, msg.likes + (-1 if unlike else 1))
    session.add(msg)
    session.commit()
    session.refresh(msg)
    return {"likes": msg.likes}
