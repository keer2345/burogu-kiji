"""友链的读写。

两条业务规则放在这里而不是 schema 里，因为它们要返回**带原因的 400**：

- 名称压缩空白后不能为空（前端输入框带首尾空格很常见，不归一化就会出现
  两条看着一样的记录）；
- URL 必须是 http(s) 的绝对地址 —— 只写 `example.com` 的友链在页面上点不动，
  存进去也发现不了。

判重按「不区分大小写的 URL」做：同一个站点 `Example.com` 与 `example.com`
是两条记录没有意义，重复时返回 409。
"""

from datetime import datetime
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.models import FriendLink
from app.schemas import FriendLinkCreate, FriendLinkUpdate
from app.schemas.friend_link import MAX_NAME_LEN, MAX_URL_LEN

_ALLOWED_SCHEMES = ("http", "https")


def _not_found(link_id: int) -> HTTPException:
    return HTTPException(status_code=404, detail=f"友链 {link_id} 不存在")


def _bad_request(detail: str) -> HTTPException:
    return HTTPException(status_code=400, detail=detail)


def _conflict(detail: str) -> HTTPException:
    return HTTPException(status_code=409, detail=detail)


def _clean_name(raw: str) -> str:
    name = " ".join(raw.split())
    if not name:
        raise _bad_request("友链名称不能为空")
    if len(name) > MAX_NAME_LEN:
        raise _bad_request(f"友链名称不能超过 {MAX_NAME_LEN} 个字符")
    return name


def _clean_url(raw: str) -> str:
    url = raw.strip()
    if not url:
        raise _bad_request("链接地址不能为空")
    if len(url) > MAX_URL_LEN:
        raise _bad_request(f"链接地址不能超过 {MAX_URL_LEN} 个字符")

    parsed = urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not parsed.netloc:
        raise _bad_request("链接必须是 http:// 或 https:// 开头的完整地址")
    return url


def _ensure_url_free(
    session: Session, url: str, *, exclude_id: int | None = None
) -> None:
    q = select(FriendLink.id).where(func.lower(FriendLink.url) == url.lower())
    if exclude_id is not None:
        q = q.where(FriendLink.id != exclude_id)
    if session.exec(q).first() is not None:
        raise _conflict(f"链接「{url}」已经添加过了")


def get_friend_links(
    session: Session, *, approved_only: bool = True
) -> list[FriendLink]:
    q = select(FriendLink)
    if approved_only:
        q = q.where(FriendLink.is_approved.is_(True))
    # sort 相同时（新记录默认都是 0）必须有个兜底顺序，否则同一批数据
    # 每次查询的顺序都可能不同，表格看起来会"自己跳动"。
    q = q.order_by(FriendLink.sort, FriendLink.id)
    return list(session.exec(q).all())


def create_friend_link(session: Session, data: FriendLinkCreate) -> FriendLink:
    payload = data.model_dump()
    payload["name"] = _clean_name(payload["name"])
    payload["url"] = _clean_url(payload["url"])
    payload["avatar"] = payload["avatar"].strip()
    payload["description"] = payload["description"].strip()
    _ensure_url_free(session, payload["url"])

    link = FriendLink(**payload)
    session.add(link)
    try:
        session.commit()
    except IntegrityError:
        # 并发下两个请求同时通过上面的预检查时，靠数据库唯一约束兜底
        session.rollback()
        raise _conflict(f"链接「{payload['url']}」已经添加过了") from None
    session.refresh(link)
    return link


def update_friend_link(
    session: Session, link_id: int, data: FriendLinkUpdate
) -> FriendLink:
    link = session.get(FriendLink, link_id)
    if link is None:
        raise _not_found(link_id)

    changes = data.model_dump(exclude_unset=True)
    # 显式传 null 视同"不改这个字段"：这些列在库里都非空，直接 setattr(None)
    # 会撞约束变成 500，而调用方很难从 500 看出是自己传了 null。
    changes = {k: v for k, v in changes.items() if v is not None}

    if "name" in changes:
        changes["name"] = _clean_name(changes["name"])
    if "url" in changes:
        changes["url"] = _clean_url(changes["url"])
        _ensure_url_free(session, changes["url"], exclude_id=link_id)
    if "avatar" in changes:
        changes["avatar"] = changes["avatar"].strip()
    if "description" in changes:
        changes["description"] = changes["description"].strip()

    for key, value in changes.items():
        setattr(link, key, value)
    link.updated_at = datetime.now()

    session.add(link)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise _conflict(f"链接「{link.url}」已经添加过了") from None
    session.refresh(link)
    return link


def delete_friend_link(session: Session, link_id: int) -> None:
    link = session.get(FriendLink, link_id)
    if link is None:
        raise _not_found(link_id)
    session.delete(link)
    session.commit()
