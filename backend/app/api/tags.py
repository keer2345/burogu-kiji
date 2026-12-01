"""标签接口。

读写权限分开：**读公开**（标签云、文章页的标签筛选未登录就要能用），
**写要登录**（后台字典表，被所有文章引用）。

路径与字段形状按前端现有的 `admin/src/api/tag.ts`（`TagItem`）来，直接返回
数组 / 对象，不带 `{code, data}` 信封。
"""

from fastapi import APIRouter
from fastapi import status as http_status

from app.deps import CurrentUser, SessionDep
from app.schemas import TagCreate, TagOut, TagUpdate
from app.services import tag_service

router = APIRouter(prefix="/api/tags", tags=["标签"])

_NOT_FOUND = {404: {"description": "标签不存在"}}
_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_CONFLICT = {409: {"description": "名称或 slug 与已有标签冲突"}}
_BAD_REQUEST = {400: {"description": "名称或 slug 不合法"}}


@router.get(
    "",
    response_model=list[TagOut],
    summary="标签列表",
    description="公开接口，按名称排序，含每个标签下的文章数。",
)
def list_tags(session: SessionDep):
    return tag_service.list_tags(session)


@router.get(
    "/{tag_id}",
    response_model=TagOut,
    summary="标签详情",
    responses=_NOT_FOUND,
)
def get_tag(tag_id: int, session: SessionDep):
    return tag_service.get_tag(session, tag_id)


@router.post(
    "",
    response_model=TagOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建标签",
    description=(
        "与文章写库时隐式建标签同一套规则：名称大小写不敏感去重，"
        "所以已经有「Vue」时再建「vue」会返回 409 而不是多出一个同名标签。"
    ),
    responses={**_UNAUTHORIZED, **_CONFLICT, **_BAD_REQUEST},
)
def create_tag(data: TagCreate, session: SessionDep, user: CurrentUser):
    return tag_service.create_tag(session, data)


@router.put(
    "/{tag_id}",
    response_model=TagOut,
    summary="更新标签",
    description="只更新请求体里出现的字段；改名不动文章与关联关系（引用的都是 id）。",
    responses={**_UNAUTHORIZED, **_NOT_FOUND, **_CONFLICT, **_BAD_REQUEST},
)
def update_tag(tag_id: int, data: TagUpdate, session: SessionDep, user: CurrentUser):
    return tag_service.update_tag(session, tag_id, data)


@router.delete(
    "/{tag_id}",
    summary="删除标签",
    description=(
        "同时清掉 post_tag 关联行，文章本身不受影响；"
        "残留的孤儿关联会让文章详情 join 出空标签名，所以必须一起删。"
    ),
    responses={**_UNAUTHORIZED, **_NOT_FOUND},
)
def delete_tag(tag_id: int, session: SessionDep, user: CurrentUser):
    tag_service.delete_tag(session, tag_id)
    return {"ok": True}
