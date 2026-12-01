"""友链接口。

读分两档：

- `GET /api/friend-links` **公开，只返回已审核**的 —— 公共站点友链页用它，
  未登录也要能读到；
- `GET /api/friend-links/admin` 要登录、返回全部（含待审核），后台表格用它。

写操作（增改删）全部要登录。路径按前端 `admin/src/api/friend-link.ts`
已有契约来，不改形状。
"""

from fastapi import APIRouter
from fastapi import status as http_status

from app.deps import CurrentUser, SessionDep
from app.schemas import FriendLinkCreate, FriendLinkOut, FriendLinkUpdate
from app.services import friend_link_service

router = APIRouter(prefix="/api/friend-links", tags=["友链"])

_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_NOT_FOUND = {404: {"description": "友链不存在"}}
_CONFLICT = {409: {"description": "相同链接的友链已存在"}}
_BAD_REQUEST = {400: {"description": "名称或链接地址不合法"}}


@router.get(
    "",
    response_model=list[FriendLinkOut],
    summary="友链列表（公开，仅已审核）",
    description="公共站点用；只返回 is_approved=true 的记录，按 sort、id 升序。",
)
def list_friend_links(session: SessionDep):
    return friend_link_service.get_friend_links(session, approved_only=True)


# 静态路径要排在 /{link_id} 之前，否则以后加 GET /{link_id} 时 "admin"
# 会被当成 id 吃掉
@router.get(
    "/admin",
    response_model=list[FriendLinkOut],
    summary="友链列表（后台，含待审核）",
    responses=_UNAUTHORIZED,
)
def admin_list_friend_links(session: SessionDep, user: CurrentUser):
    return friend_link_service.get_friend_links(session, approved_only=False)


@router.post(
    "",
    response_model=FriendLinkOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建友链",
    description=(
        "默认 is_approved=false（待审核）；管理台新建时前端会显式传 true。"
        "同一链接重复添加返回 409。"
    ),
    responses={**_UNAUTHORIZED, **_CONFLICT, **_BAD_REQUEST},
)
def create_friend_link(data: FriendLinkCreate, session: SessionDep, user: CurrentUser):
    return friend_link_service.create_friend_link(session, data)


@router.put(
    "/{link_id}",
    response_model=FriendLinkOut,
    summary="更新友链",
    description=(
        "只更新请求体里出现的字段；显式传 null 视同不修改（这些列在库里非空）。"
    ),
    responses={**_UNAUTHORIZED, **_NOT_FOUND, **_CONFLICT, **_BAD_REQUEST},
)
def update_friend_link(
    link_id: int, data: FriendLinkUpdate, session: SessionDep, user: CurrentUser
):
    return friend_link_service.update_friend_link(session, link_id, data)


@router.delete(
    "/{link_id}",
    summary="删除友链",
    responses={**_UNAUTHORIZED, **_NOT_FOUND},
)
def delete_friend_link(link_id: int, session: SessionDep, user: CurrentUser):
    friend_link_service.delete_friend_link(session, link_id)
    return {"ok": True}
