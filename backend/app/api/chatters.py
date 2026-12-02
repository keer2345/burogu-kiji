"""说说接口。

**路径顺序很重要**：`/comments/...`、`/count`、`/admin` 这些字面量全部排在
`/{chatter_id}` 之前。`/{chatter_id}` 是 int 类型，一旦排在前面，
`GET /api/chatters/admin` 会先命中它、因 "admin" 不是整数返回 422 —— 这是
FastAPI 里最常见的一类"接口莫名 422"。

出参：公开 `ChatterCommentOut` 不含 IP，管理 `ChatterCommentAdminOut` 带 IP。
"""

from fastapi import APIRouter, Query, Request, status

from app.api.github_auth import get_github_user_optional
from app.deps import CurrentUser, SessionDep
from app.rate_limit import get_client_ip
from app.schemas import (
    ChatterCommentAdminOut,
    ChatterCommentCreate,
    ChatterCommentOut,
    ChatterCreate,
    ChatterOut,
    ChatterUpdate,
    CommentAdminUpdate,
)
from app.services import chatter_service

router = APIRouter(prefix="/api/chatters", tags=["说说"])


# ---- 公开接口 ----


@router.get(
    "",
    response_model=list[ChatterOut],
    summary="说说列表（公开）",
    description="只返回已发布（published）的说说。",
)
def list_chatters(
    session: SessionDep,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
):
    return chatter_service.get_chatters(session, "published", page, size)


@router.get("/count", summary="说说总数")
def chatter_count(session: SessionDep, status: str = "published"):
    return {"count": chatter_service.count_chatters(session, status)}


@router.post(
    "/comments",
    response_model=ChatterCommentOut,
    status_code=status.HTTP_201_CREATED,
    summary="发表说说评论",
    description="需要 GitHub 登录。",
    responses={
        401: {"description": "请先登录 GitHub"},
        404: {"description": "说说不存在"},
    },
)
def create_chatter_comment(
    data: ChatterCommentCreate, request: Request, session: SessionDep
):
    user = get_github_user_optional(request, session)
    return chatter_service.create_chatter_comment(
        session, data, user, get_client_ip(request)
    )


@router.get(
    "/{chatter_id}/comments",
    response_model=list[ChatterCommentOut],
    summary="说说评论（公开）",
    description="只返回已审核评论；说说不存在时返回 404。",
    responses={404: {"description": "说说不存在"}},
)
def get_chatter_comments(chatter_id: int, session: SessionDep):
    return chatter_service.get_chatter_comments(session, chatter_id)


@router.post(
    "/{chatter_id}/like",
    summary="点赞说说",
    responses={404: {"description": "说说不存在"}},
)
def like_chatter(chatter_id: int, session: SessionDep):
    return chatter_service.toggle_like(session, chatter_id, unlike=False)


@router.post(
    "/{chatter_id}/unlike",
    summary="取消点赞说说",
    responses={404: {"description": "说说不存在"}},
)
def unlike_chatter(chatter_id: int, session: SessionDep):
    return chatter_service.toggle_like(session, chatter_id, unlike=True)


# ---- 管理接口 ----


@router.get(
    "/admin",
    response_model=list[ChatterOut],
    summary="说说列表（管理）",
    description="status 不传表示全部状态（含草稿）。",
)
def admin_list_chatters(
    session: SessionDep,
    user: CurrentUser,
    status: str | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=200),
):
    return chatter_service.get_chatters(session, status, page, size)


@router.get(
    "/comments/admin",
    response_model=list[ChatterCommentAdminOut],
    summary="说说评论列表（管理）",
    description="按顶层评论分页，带 IP 与全部子回复（不限审核状态）。",
)
def admin_list_chatter_comments(
    session: SessionDep,
    user: CurrentUser,
    status: str | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
):
    return chatter_service.get_chatter_comments_admin(session, status, page, size)


@router.post(
    "",
    response_model=ChatterOut,
    status_code=status.HTTP_201_CREATED,
    summary="新建说说",
)
def create_chatter(data: ChatterCreate, session: SessionDep, user: CurrentUser):
    return chatter_service.create_chatter(session, data)


@router.put(
    "/comments/{comment_id}/status",
    response_model=ChatterCommentAdminOut,
    summary="审核说说评论",
    responses={404: {"description": "评论不存在"}},
)
def update_chatter_comment_status(
    comment_id: int,
    data: CommentAdminUpdate,
    session: SessionDep,
    user: CurrentUser,
):
    return chatter_service.update_chatter_comment_status(
        session, comment_id, data.status
    )


@router.delete(
    "/comments/{comment_id}",
    summary="删除说说评论",
    description="连同子回复一起删；所属说说的 comments_count 同步重算。",
    responses={404: {"description": "评论不存在"}},
)
def delete_chatter_comment(comment_id: int, session: SessionDep, user: CurrentUser):
    chatter_service.delete_chatter_comment(session, comment_id)
    return {"ok": True}


@router.post(
    "/comments/{comment_id}/like",
    response_model=ChatterCommentOut,
    summary="点赞说说评论",
    responses={404: {"description": "评论不存在"}},
)
def like_chatter_comment(comment_id: int, session: SessionDep):
    return chatter_service.toggle_comment_like(session, comment_id, unlike=False)


@router.post(
    "/comments/{comment_id}/unlike",
    response_model=ChatterCommentOut,
    summary="取消点赞说说评论",
    responses={404: {"description": "评论不存在"}},
)
def unlike_chatter_comment(comment_id: int, session: SessionDep):
    return chatter_service.toggle_comment_like(session, comment_id, unlike=True)


@router.get(
    "/{chatter_id}",
    response_model=ChatterOut,
    summary="说说详情",
    responses={404: {"description": "说说不存在"}},
)
def get_chatter(chatter_id: int, session: SessionDep):
    return chatter_service.get_chatter_by_id(session, chatter_id)


@router.put(
    "/{chatter_id}",
    response_model=ChatterOut,
    summary="更新说说",
    responses={404: {"description": "说说不存在"}},
)
def update_chatter(
    chatter_id: int, data: ChatterUpdate, session: SessionDep, user: CurrentUser
):
    return chatter_service.update_chatter(session, chatter_id, data)


@router.delete(
    "/{chatter_id}",
    summary="删除说说",
    description="连同它的全部评论一起删除。",
    responses={404: {"description": "说说不存在"}},
)
def delete_chatter(chatter_id: int, session: SessionDep, user: CurrentUser):
    chatter_service.delete_chatter(session, chatter_id)
    return {"ok": True}
