"""文章评论的读写。

三条约束都在这里落地，因为它们是数据一致性问题，不该指望每个 API 都记得：

1. **父实体必须存在**：不校验就直接插入，Postgres 会抛外键冲突（500），
   SQLite 更糟 —— 外键默认不生效，会写进一条永远读不到的孤儿评论。
2. **删父评论要连子回复一起删**：`comment.parent_id` 是自引用外键，且旧库
   建表时没有 `ON DELETE CASCADE`，只删父行会直接 500。
3. **公开口径不含 IP**：出参由 `CommentOut` / `CommentAdminOut` 两个模型保证，
   service 只负责"要不要把 ip 放进字典"，默认不放。
"""

from fastapi import HTTPException
from sqlmodel import Session, func, select

from app.models import Comment, GitHubUser, Post
from app.schemas import CommentCreate

# 回复层级上限。评论是树，正常两层（评论 + 回复）；设个硬上限是为了防
# 人为构造的深链把递归撑爆（父指针成环时也能停下）。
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
        # 旧库里这两列可空，直接透传 None 会让 `avatar: str` 校验失败
        "avatar": gh.avatar or "",
        "bio": gh.bio or "",
    }


def _comment_to_dict(
    session: Session,
    c: Comment,
    *,
    include_ip: bool = False,
    fetch_replies: bool = False,
    only_approved: bool = True,
    depth: int = 0,
) -> dict:
    d: dict = {
        "id": c.id,
        "post_id": c.post_id,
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
        q = select(Comment).where(Comment.parent_id == c.id)
        if only_approved:
            q = q.where(Comment.status == "approved")
        q = q.order_by(Comment.created_at)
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


def get_comments_by_post(session: Session, post_id: int) -> list[dict]:
    """公开口径：只给已审核评论，按层级组装成一棵树。"""
    rows = list(
        session.exec(
            select(Comment)
            .where(Comment.post_id == post_id, Comment.status == "approved")
            .order_by(Comment.created_at.desc())
        ).all()
    )
    # 先全部转成字典再挂父子关系：只转一次，避免每层都重复查 GitHubUser
    by_id = {c.id: _comment_to_dict(session, c) for c in rows}
    roots: list[dict] = []
    for c in rows:
        node = by_id[c.id]
        parent = by_id.get(c.parent_id) if c.parent_id else None
        if parent is not None:
            parent["replies"].append(node)
        else:
            # 父评论未过审时子回复也一并隐藏，而不是升成顶层
            # （公开口径里父评论不出现，子回复单独冒出来会让人看不懂上下文）
            if c.parent_id is None:
                roots.append(node)
    return roots


def get_comments_admin(
    session: Session,
    status: str | None = None,
    page: int = 1,
    size: int = 20,
) -> list[dict]:
    """管理口径：按顶层评论分页，带 IP 与全部子回复（不分审核状态）。"""
    q = select(Comment).where(Comment.parent_id.is_(None))
    if status:
        q = q.where(Comment.status == status)
    q = q.order_by(Comment.created_at.desc()).offset((page - 1) * size).limit(size)
    rows = list(session.exec(q).all())
    return [
        _comment_to_dict(
            session,
            c,
            include_ip=True,
            fetch_replies=True,
            only_approved=False,
        )
        for c in rows
    ]


def count_comments(session: Session, status: str | None = None) -> int:
    q = select(func.count(Comment.id))
    if status:
        q = q.where(Comment.status == status)
    return session.exec(q).one()


def create_comment(
    session: Session,
    data: CommentCreate,
    github_user: GitHubUser | None = None,
    ip: str = "",
) -> dict:
    if github_user is None:
        raise HTTPException(401, "请先登录 GitHub")

    content = data.content.strip()
    if not content:
        raise HTTPException(400, "评论内容不能为空")

    # 文章不存在时 Postgres 外键会抛 IntegrityError（500），这里提前给 404
    if session.get(Post, data.post_id) is None:
        raise HTTPException(404, "文章不存在")

    if data.parent_id:
        parent = session.get(Comment, data.parent_id)
        if parent is None:
            raise HTTPException(404, "被回复的评论不存在")
        if parent.post_id != data.post_id:
            # 跨文章挂回复会让评论出现在它没写过的文章下
            raise HTTPException(400, "被回复的评论不属于这篇文章")

    comment = Comment(
        post_id=data.post_id,
        parent_id=data.parent_id,
        github_user_id=github_user.id,
        content=content,
        ip=ip,
    )
    session.add(comment)
    session.commit()
    session.refresh(comment)
    return _comment_to_dict(session, comment)


def update_comment_status(session: Session, comment_id: int, status: str) -> dict:
    comment = session.get(Comment, comment_id)
    if comment is None:
        raise HTTPException(404, "评论不存在")
    comment.status = status
    session.add(comment)
    session.commit()
    session.refresh(comment)
    return _comment_to_dict(session, comment, include_ip=True)


def _descendant_ids(session: Session, root_id: int) -> list[int]:
    """收集所有后代的 id（按层展开，父在前）。

    用 Python 逐层查而不是递归 CTE：表很小，且必须对"父子成环"这种脏数据
    有界退出 —— 递归 CTE 遇到环会一直跑到 max_recursion。
    """
    seen: set[int] = {root_id}
    order: list[int] = []
    frontier = [root_id]
    while frontier:
        children = list(
            session.exec(
                select(Comment.id).where(Comment.parent_id.in_(frontier))
            ).all()
        )
        frontier = [cid for cid in children if cid not in seen]
        seen.update(frontier)
        order.extend(frontier)
    return order


def delete_comment(session: Session, comment_id: int) -> None:
    """删除评论及其所有回复。

    先删后代再删自己：`parent_id` 是自引用外键，旧库的表没有
    `ON DELETE CASCADE`，顺序反了会直接外键冲突。
    """
    comment = session.get(Comment, comment_id)
    if comment is None:
        raise HTTPException(404, "评论不存在")

    descendants = _descendant_ids(session, comment_id)
    for cid in reversed(descendants):
        child = session.get(Comment, cid)
        if child is not None:
            session.delete(child)
    session.delete(comment)
    session.commit()


def toggle_comment_like(
    session: Session, comment_id: int, unlike: bool = False
) -> dict:
    """点赞 / 取消点赞。

    先 `SELECT ... FOR UPDATE` 锁住这一行再改：直接读-改-写时，两个并发请求
    会各自读到同一个旧值、双双写回旧值+1，少算一次。
    """
    comment = session.exec(
        select(Comment).where(Comment.id == comment_id).with_for_update()
    ).first()
    if comment is None:
        raise HTTPException(404, "评论不存在")
    comment.likes = max(0, comment.likes + (-1 if unlike else 1))
    session.add(comment)
    session.commit()
    session.refresh(comment)
    return _comment_to_dict(session, comment)
