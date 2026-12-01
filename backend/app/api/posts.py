"""文章端点。

可见性规则（很重要，之前是「谁都能读草稿」）：

- 列表：匿名访客一律只看得到 `published`；显式要求其它状态会得到 403。
- 详情（按 slug）：匿名访问未发布的文章返回 404 —— 不告诉对方「确实有这篇文章」。
- 详情（按 id）：后台编辑用，要求登录。
- 点赞/取消：要求登录，且每人每篇只算一票（见 `post_service.set_like`）。
"""

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi import status as http_status

from app.deps import CurrentUser, OptionalUser, SessionDep
from app.rate_limit import rate_limit
from app.schemas import PostCreate, PostDetail, PostOut, PostUpdate
from app.services import post_service

router = APIRouter(prefix="/api/posts", tags=["文章"])


@router.get("", response_model=list[PostOut], summary="文章列表")
def list_posts(
    session: SessionDep,
    user: OptionalUser,
    status: str | None = None,
    category: str | None = None,
    tag: str | None = None,
    page: int = Query(1, ge=1),
    size: int = Query(10, ge=1, le=200),
):
    if user is None:
        if status not in (None, "published"):
            raise HTTPException(
                status_code=http_status.HTTP_403_FORBIDDEN,
                detail="未登录只能查看已发布文章",
            )
        status = "published"
    return post_service.get_posts(session, status, category, tag, page, size)


@router.get("/count", summary="文章数量")
def post_count(session: SessionDep, status: str | None = None):
    return {"count": post_service.count_posts(session, status)}


# 必须排在 /{slug} 之前，否则 "detail" 会被当成 slug 吃掉
@router.get(
    "/detail/{post_id}",
    response_model=PostDetail,
    summary="文章详情（按 ID，后台编辑用）",
)
def get_post_by_id(post_id: int, session: SessionDep, user: CurrentUser):
    return post_service.get_post_by_id(session, post_id)


@router.get("/{slug}", response_model=PostDetail, summary="文章详情（按 slug）")
def get_post(slug: str, session: SessionDep, user: OptionalUser):
    # 匿名读草稿 → 404；登录用户（后台预览）可以看，但浏览数只统计真实访客
    return post_service.get_post_by_slug(
        session, slug, published_only=user is None, count_view=user is None
    )


@router.post(
    "",
    response_model=PostOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建文章",
)
def create_post(data: PostCreate, session: SessionDep, user: CurrentUser):
    return post_service.create_post(session, data)


@router.put("/{post_id}", response_model=PostOut, summary="更新文章")
def update_post(post_id: int, data: PostUpdate, session: SessionDep, user: CurrentUser):
    return post_service.update_post(session, post_id, data)


@router.post(
    "/{post_id}/like",
    summary="点赞",
    description=(
        "需要登录。每人每篇文章只记一票：重复调用是幂等的，返回的 likes 是"
        "当前真实票数。同一账号每分钟 30 次、同一 IP 每分钟 120 次，"
        "超限返回 429（按 Retry-After 等待）。"
    ),
    responses={
        401: {"description": "缺少令牌、令牌无效或已过期"},
        404: {"description": "文章不存在或尚未发布"},
        429: {"description": "请求过于频繁，按 Retry-After 等待后重试"},
    },
)
# reset_on_success=False 是这里的关键：点赞几乎每次都"成功"，
# 而 @rate_limit 默认成功后清零 —— 那样计数永远停在 0，等于没限流。
@rate_limit(
    per_ip=120,
    ip_window=60,
    per_account=30,
    account_window=60,
    account_key=lambda kwargs: kwargs["user"].username,
    reset_on_success=False,
)
def like_post(post_id: int, session: SessionDep, user: CurrentUser, request: Request):
    return post_service.set_like(session, post_id, user.id, liked=True)


@router.post(
    "/{post_id}/unlike",
    summary="取消点赞",
    description="需要登录。同样幂等：没点过赞时调用也不会报错，返回最新票数。",
    responses={
        401: {"description": "缺少令牌、令牌无效或已过期"},
        404: {"description": "文章不存在或尚未发布"},
        429: {"description": "请求过于频繁，按 Retry-After 等待后重试"},
    },
)
@rate_limit(
    per_ip=120,
    ip_window=60,
    per_account=30,
    account_window=60,
    account_key=lambda kwargs: kwargs["user"].username,
    reset_on_success=False,
)
def unlike_post(post_id: int, session: SessionDep, user: CurrentUser, request: Request):
    return post_service.set_like(session, post_id, user.id, liked=False)


@router.delete("/{post_id}", summary="删除文章")
def delete_post(post_id: int, session: SessionDep, user: CurrentUser):
    post_service.delete_post(session, post_id)
    return {"ok": True}
