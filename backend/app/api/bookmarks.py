"""收藏夹接口。

权限：**读公开，写要管理员**。收藏夹是给前台展示的导航页，匿名可读；
增删改只在后台，统一走 `CurrentUser`。
"""

from fastapi import APIRouter, status

from app.deps import CurrentUser, SessionDep
from app.schemas.bookmark import (
    BookmarkCategoryCreate,
    BookmarkCategoryOut,
    BookmarkCategoryUpdate,
    BookmarkFull,
    BookmarkSiteCreate,
    BookmarkSiteOut,
    BookmarkSiteUpdate,
)
from app.services import bookmark_service

router = APIRouter(prefix="/api/bookmarks", tags=["收藏夹"])


# ---- 前台：完整收藏夹（分类 + 站点） ----


@router.get(
    "",
    response_model=list[BookmarkFull],
    summary="收藏夹（公开）",
    description="按 sort 升序返回分类，每个分类内嵌其站点；不含敏感字段。",
)
def list_bookmarks(session: SessionDep):
    return bookmark_service.get_full_bookmarks(session)


# ---- 分类 CRUD（需登录） ----


@router.get(
    "/categories",
    response_model=list[BookmarkCategoryOut],
    summary="分类列表",
)
def list_categories(session: SessionDep):
    return bookmark_service.get_categories(session)


@router.post(
    "/categories",
    response_model=BookmarkCategoryOut,
    status_code=status.HTTP_201_CREATED,
    summary="新建分类",
    responses={401: {"description": "请先登录"}},
)
def create_category(data: BookmarkCategoryCreate, session: SessionDep, _: CurrentUser):
    return bookmark_service.create_category(session, data)


@router.put(
    "/categories/{cat_id}",
    response_model=BookmarkCategoryOut,
    summary="更新分类",
    responses={401: {"description": "请先登录"}, 404: {"description": "分类不存在"}},
)
def update_category(
    cat_id: int,
    data: BookmarkCategoryUpdate,
    session: SessionDep,
    _: CurrentUser,
):
    return bookmark_service.update_category(session, cat_id, data)


@router.delete(
    "/categories/{cat_id}",
    summary="删除分类",
    description="连带删除该分类下的所有站点。",
    responses={401: {"description": "请先登录"}, 404: {"description": "分类不存在"}},
)
def delete_category(cat_id: int, session: SessionDep, _: CurrentUser):
    bookmark_service.delete_category(session, cat_id)
    return {"ok": True}


# ---- 站点 CRUD（需登录） ----


@router.get(
    "/sites",
    response_model=list[BookmarkSiteOut],
    summary="站点列表",
)
def list_sites(session: SessionDep, category_id: int | None = None):
    return bookmark_service.get_sites(session, category_id)


@router.post(
    "/sites",
    response_model=BookmarkSiteOut,
    status_code=status.HTTP_201_CREATED,
    summary="新建站点",
    responses={
        401: {"description": "请先登录"},
        404: {"description": "分类不存在"},
    },
)
def create_site(data: BookmarkSiteCreate, session: SessionDep, _: CurrentUser):
    return bookmark_service.create_site(session, data)


@router.put(
    "/sites/{site_id}",
    response_model=BookmarkSiteOut,
    summary="更新站点",
    responses={
        401: {"description": "请先登录"},
        404: {"description": "站点或目标分类不存在"},
    },
)
def update_site(
    site_id: int,
    data: BookmarkSiteUpdate,
    session: SessionDep,
    _: CurrentUser,
):
    return bookmark_service.update_site(session, site_id, data)


@router.delete(
    "/sites/{site_id}",
    summary="删除站点",
    responses={401: {"description": "请先登录"}, 404: {"description": "站点不存在"}},
)
def delete_site(site_id: int, session: SessionDep, _: CurrentUser):
    bookmark_service.delete_site(session, site_id)
    return {"ok": True}
