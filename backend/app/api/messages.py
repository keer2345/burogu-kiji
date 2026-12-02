"""留言板接口。

公开读（只给已审核）、GitHub 登录后可写、审核与删除要管理员。

出参两个模型：公开 `MessageOut` 不含 IP，管理 `MessageAdminOut` 带 IP。
路由顺序上字面量路径（`/count`、`/admin`）排在动态路径之前 —— 现在还没加
`GET /{msg_id}`，但一旦加了，顺序错了它会把 "admin" 解析成 int 并返回 422。
"""

from fastapi import APIRouter, Query, Request, status

from app.api.github_auth import get_github_user_optional
from app.deps import CurrentUser, SessionDep
from app.rate_limit import get_client_ip
from app.schemas import MessageAdminOut, MessageAdminUpdate, MessageCreate, MessageOut
from app.services import message_service

router = APIRouter(prefix="/api/messages", tags=["留言板"])


# ---- 公开接口 ----


@router.get(
    "",
    response_model=list[MessageOut],
    summary="留言列表（公开）",
    description="只返回已审核的顶层留言，回复挂在 replies 里；不含 IP。",
)
def list_messages(
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
):
    return message_service.get_messages(session, "approved", page, size)


@router.get("/count", summary="留言总数（公开）")
def message_count(session: SessionDep):
    return {"count": message_service.count_messages(session, "approved")}


@router.post(
    "",
    response_model=MessageOut,
    status_code=status.HTTP_201_CREATED,
    summary="发表留言",
    description="需要 GitHub 登录；只支持「留言」与「回复留言」两层。",
    responses={
        401: {"description": "请先登录 GitHub"},
        404: {"description": "被回复的留言不存在"},
    },
)
def create_message(data: MessageCreate, request: Request, session: SessionDep):
    user = get_github_user_optional(request, session)
    return message_service.create_message(session, data, user, get_client_ip(request))


@router.post(
    "/{msg_id}/like",
    summary="点赞留言",
    responses={404: {"description": "留言不存在"}},
)
def like_message(msg_id: int, session: SessionDep):
    return message_service.toggle_like(session, msg_id, unlike=False)


@router.post(
    "/{msg_id}/unlike",
    summary="取消点赞留言",
    responses={404: {"description": "留言不存在"}},
)
def unlike_message(msg_id: int, session: SessionDep):
    return message_service.toggle_like(session, msg_id, unlike=True)


# ---- 管理接口（字面量路径全部排在 /{msg_id} 之前）----


@router.get("/admin/count", summary="留言总数（管理，可按状态筛）")
def admin_message_count(
    session: SessionDep,
    user: CurrentUser,
    status: str | None = None,
):
    return {"count": message_service.count_messages(session, status)}


@router.get(
    "/admin",
    response_model=list[MessageAdminOut],
    summary="留言列表（管理）",
    description="status 不传表示全部状态；带 IP 与全部子回复。",
)
def admin_list_messages(
    session: SessionDep,
    user: CurrentUser,
    status: str | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
):
    return message_service.get_messages(session, status, page, size, include_ip=True)


@router.put(
    "/{msg_id}/status",
    response_model=MessageAdminOut,
    summary="审核留言",
    responses={404: {"description": "留言不存在"}},
)
def update_message_status(
    msg_id: int,
    data: MessageAdminUpdate,
    session: SessionDep,
    user: CurrentUser,
):
    return message_service.update_message_status(session, msg_id, data.status)


@router.delete(
    "/{msg_id}",
    summary="删除留言",
    description="连同其下所有回复一起删除。",
    responses={404: {"description": "留言不存在"}},
)
def delete_message(msg_id: int, session: SessionDep, user: CurrentUser):
    message_service.delete_message(session, msg_id)
    return {"ok": True}
