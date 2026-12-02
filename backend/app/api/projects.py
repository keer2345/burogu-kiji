"""项目展示接口。

读写权限：**读公开**（作品页游客要能看），**写要登录**（后台维护）。
响应直接给数据，不套 `{code, data}` 信封，与 `api/posts.py` / `api/categories.py`
一致 —— 前端 `admin/src/api/project.ts` 就是按这个形状写的。

地址参数有两种：公开详情按 `slug`（可读、可做 SEO），后台的改/删按 `id`
（slug 改动后仍能定位到同一行）。两者不冲突，因为没有任何端点同时接受两种
参数；如果以后加 `GET /{project_id}`，要注意它会被 `GET /{slug}` 先吃掉。
"""

from fastapi import APIRouter
from fastapi import status as http_status

from app.deps import CurrentUser, SessionDep
from app.schemas import ProjectCreate, ProjectOut, ProjectUpdate
from app.services import project_service

router = APIRouter(prefix="/api/projects", tags=["项目"])

_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_NOT_FOUND = {404: {"description": "项目不存在"}}
_CONFLICT = {409: {"description": "slug 已被占用"}}
_BAD_REQUEST = {400: {"description": "name 或 slug 不合法"}}


@router.get(
    "",
    response_model=list[ProjectOut],
    summary="项目列表",
    description="公开接口，按 sort 升序（相同 sort 按 id）返回。",
)
def list_projects(session: SessionDep):
    return project_service.get_projects(session)


@router.post(
    "",
    response_model=ProjectOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建项目",
    description=(
        "slug 会被规范成小写、空白转短横线；显式给出的 slug 与小写后重复时返回 "
        "409，不会自动加后缀。`tech_stack` 传字符串数组，库里存 JSON 文本。"
    ),
    responses={**_UNAUTHORIZED, **_CONFLICT, **_BAD_REQUEST},
)
def create_project(data: ProjectCreate, session: SessionDep, user: CurrentUser):
    return project_service.create_project(session, data)


@router.get(
    "/{slug}",
    response_model=ProjectOut,
    summary="项目详情（按 slug）",
    responses=_NOT_FOUND,
)
def get_project(slug: str, session: SessionDep):
    return project_service.get_project_by_slug(session, slug)


@router.put(
    "/{project_id}",
    response_model=ProjectOut,
    summary="更新项目",
    description=(
        "只更新请求里出现过的字段；显式传 null 会被忽略（列是 NOT NULL），"
        "要清空请传空串或空数组。"
    ),
    responses={**_UNAUTHORIZED, **_NOT_FOUND, **_CONFLICT, **_BAD_REQUEST},
)
def update_project(
    project_id: int, data: ProjectUpdate, session: SessionDep, user: CurrentUser
):
    return project_service.update_project(session, project_id, data)


@router.delete(
    "/{project_id}",
    summary="删除项目",
    responses={**_UNAUTHORIZED, **_NOT_FOUND},
)
def delete_project(project_id: int, session: SessionDep, user: CurrentUser):
    project_service.delete_project(session, project_id)
    return {"ok": True}
