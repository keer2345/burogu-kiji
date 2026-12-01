"""分类接口。

读写权限分开：**读公开**（文章页的分类筛选在未登录时就要能用），
**写要登录**（后台字典表，被所有文章引用，误改影响面很大）。

路径与字段形状是按前端现有的 `admin/src/api/category.ts` 定的 —— 前端页面
早就写好了、一直是 404，所以不返回 `{code, data}` 信封，直接给数组 / 对象，
与 `api/posts.py` 一致。
"""

from fastapi import APIRouter
from fastapi import status as http_status

from app.deps import CurrentUser, SessionDep
from app.schemas import CategoryCreate, CategoryOut, CategoryUpdate
from app.services import category_service

router = APIRouter(prefix="/api/categories", tags=["分类"])

_NOT_FOUND = {404: {"description": "分类不存在"}}
_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_CONFLICT = {409: {"description": "名称或 slug 与已有分类冲突"}}
_BAD_REQUEST = {400: {"description": "名称或 slug 不合法"}}


@router.get(
    "",
    response_model=list[CategoryOut],
    summary="分类列表",
    description="公开接口，按 sort 升序返回，含每个分类下的文章数。",
)
def list_categories(session: SessionDep):
    return category_service.list_categories(session)


@router.get(
    "/{category_id}",
    response_model=CategoryOut,
    summary="分类详情",
    responses=_NOT_FOUND,
)
def get_category(category_id: int, session: SessionDep):
    return category_service.get_category(session, category_id)


@router.post(
    "",
    response_model=CategoryOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建分类",
    description=(
        "名称按大小写不敏感判重；slug 可以不传，默认由名称生成"
        "（中文原样保留）。显式传的 slug 若已被占用返回 409，"
        "不会自动加后缀 —— 悄悄改掉地址比报错更让人困惑。"
    ),
    responses={**_UNAUTHORIZED, **_CONFLICT, **_BAD_REQUEST},
)
def create_category(data: CategoryCreate, session: SessionDep, user: CurrentUser):
    return category_service.create_category(session, data)


@router.put(
    "/{category_id}",
    response_model=CategoryOut,
    summary="更新分类",
    description="只更新请求体里出现的字段；改名不影响文章（文章引用的是 id）。",
    responses={**_UNAUTHORIZED, **_NOT_FOUND, **_CONFLICT, **_BAD_REQUEST},
)
def update_category(
    category_id: int, data: CategoryUpdate, session: SessionDep, user: CurrentUser
):
    return category_service.update_category(session, category_id, data)


@router.delete(
    "/{category_id}",
    summary="删除分类",
    description=(
        "分类下还有文章时返回 409 并给出篇数，不会静默把文章改成未分类 —— "
        "否则文章会从分类页突然消失，使用者很难联想到是删分类导致的。"
    ),
    responses={**_UNAUTHORIZED, **_NOT_FOUND, 409: {"description": "分类下仍有文章"}},
)
def delete_category(category_id: int, session: SessionDep, user: CurrentUser):
    category_service.delete_category(session, category_id)
    return {"ok": True}
