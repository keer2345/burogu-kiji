"""文章评论接口。

权限切分：**读公开、写要 GitHub 登录、审核要管理员**。

出参用两个模型：公开接口给 `CommentOut`（不含 IP），管理接口给
`CommentAdminOut`（带 IP，管理页有这一列）。详见 `app/schemas/comment.py`。
"""

from fastapi import APIRouter, Request, status

from app.api.github_auth import get_github_user_optional
from app.deps import CurrentUser, SessionDep
from app.rate_limit import get_client_ip
from app.schemas import CommentAdminOut, CommentAdminUpdate, CommentCreate, CommentOut
from app.services import comment_service

router = APIRouter(prefix="/api/comments", tags=["评论"])


@router.get(
    "/post/{post_id}",
    response_model=list[CommentOut],
    summary="文章评论（公开）",
    description="只返回已审核评论，按层级组装；不含评论者 IP。",
)
def get_post_comments(post_id: int, session: SessionDep):
    return comment_service.get_comments_by_post(session, post_id)


@router.post(
    "",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
    summary="发表评论",
    description="需要 GitHub 登录；未登录返回 401。",
    responses={
        401: {"description": "请先登录 GitHub"},
        404: {"description": "文章不存在"},
    },
)
def create_comment(data: CommentCreate, request: Request, session: SessionDep):
    user = get_github_user_optional(request, session)
    return comment_service.create_comment(session, data, user, get_client_ip(request))


@router.get(
    "/admin",
    response_model=list[CommentAdminOut],
    summary="评论列表（管理）",
    description="按顶层评论分页，带 IP 与全部子回复（不限审核状态）。",
)
def admin_list_comments(
    session: SessionDep,
    user: CurrentUser,
    status: str | None = None,
    page: int = 1,
    size: int = 20,
):
    return comment_service.get_comments_admin(session, status, page, size)


@router.put(
    "/{comment_id}/status",
    response_model=CommentAdminOut,
    summary="审核评论",
    responses={404: {"description": "评论不存在"}},
)
def update_comment_status(
    comment_id: int,
    data: CommentAdminUpdate,
    session: SessionDep,
    user: CurrentUser,
):
    return comment_service.update_comment_status(session, comment_id, data.status)


@router.post(
    "/{comment_id}/like",
    response_model=CommentOut,
    summary="点赞评论",
    responses={404: {"description": "评论不存在"}},
)
def like_comment(comment_id: int, session: SessionDep):
    return comment_service.toggle_comment_like(session, comment_id, unlike=False)


@router.post(
    "/{comment_id}/unlike",
    response_model=CommentOut,
    summary="取消点赞",
    responses={404: {"description": "评论不存在"}},
)
def unlike_comment(comment_id: int, session: SessionDep):
    return comment_service.toggle_comment_like(session, comment_id, unlike=True)


@router.delete(
    "/{comment_id}",
    summary="删除评论",
    description="连同其下所有回复一起删除（自引用外键，旧库无级联删除）。",
    responses={404: {"description": "评论不存在"}},
)
def delete_comment(comment_id: int, session: SessionDep, user: CurrentUser):
    comment_service.delete_comment(session, comment_id)
    return {"ok": True}
