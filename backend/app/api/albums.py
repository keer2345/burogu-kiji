"""相册接口。

读写权限与分类一致：**读公开**（相册页游客也要能看），**写要登录**。
响应直接返回数据（不套 `{code, data}` 信封），与 `api/posts.py` / `api/categories.py`
保持同一套约定 —— 前端 `admin/src/api/album.ts` 就是按这个形状写的。

路径顺序有讲究：`/photos`、`/photos/{photo_id}` 这些字面量路由必须排在
`/{album_id}` 之前。反过来写的话，`GET /api/albums/photos` 会被当作
`album_id="photos"` 去做 int 解析，直接 422，而且从路由表上看不出问题。
"""

from fastapi import APIRouter
from fastapi import status as http_status

from app.deps import CurrentUser, SessionDep
from app.schemas import AlbumCreate, AlbumOut, AlbumUpdate, PhotoCreate, PhotoOut
from app.services import album_service

router = APIRouter(prefix="/api/albums", tags=["相册"])

_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_ALBUM_NOT_FOUND = {404: {"description": "相册不存在"}}
_PHOTO_NOT_FOUND = {404: {"description": "照片不存在"}}


@router.get(
    "",
    response_model=list[AlbumOut],
    summary="相册列表",
    description="公开接口，按 sort 升序（相同 sort 按 id）返回，含每个相册的照片数。",
)
def list_albums(session: SessionDep):
    return album_service.get_albums(session)


@router.post(
    "",
    response_model=AlbumOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建相册",
    responses=_UNAUTHORIZED,
)
def create_album(data: AlbumCreate, session: SessionDep, user: CurrentUser):
    return album_service.create_album(session, data)


@router.post(
    "/photos",
    response_model=PhotoOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="往相册里添加照片",
    description=(
        "`url` 用 `/api/upload/image` 返回的地址；`orientation` 也取它的返回值。"
        "相册不存在返回 404。"
    ),
    responses={**_UNAUTHORIZED, **_ALBUM_NOT_FOUND},
)
def add_photo(data: PhotoCreate, session: SessionDep, user: CurrentUser):
    return album_service.add_photo(session, data)


@router.delete(
    "/photos/{photo_id}",
    summary="删除照片",
    responses={**_UNAUTHORIZED, **_PHOTO_NOT_FOUND},
)
def delete_photo(photo_id: int, session: SessionDep, user: CurrentUser):
    album_service.delete_photo(session, photo_id)
    return {"ok": True}


@router.get(
    "/{album_id}",
    response_model=AlbumOut,
    summary="相册详情",
    responses=_ALBUM_NOT_FOUND,
)
def get_album(album_id: int, session: SessionDep):
    return album_service.get_album_by_id(session, album_id)


@router.get(
    "/{album_id}/photos",
    response_model=list[PhotoOut],
    summary="相册里的照片",
    description="公开接口，按 sort 升序（相同 sort 按 id）返回。相册不存在返回 404。",
    responses=_ALBUM_NOT_FOUND,
)
def get_album_photos(album_id: int, session: SessionDep):
    return album_service.get_photos(session, album_id)


@router.put(
    "/{album_id}",
    response_model=AlbumOut,
    summary="更新相册",
    description="只更新请求里出现过的字段，未传的保持不变。",
    responses={**_UNAUTHORIZED, **_ALBUM_NOT_FOUND},
)
def update_album(
    album_id: int, data: AlbumUpdate, session: SessionDep, user: CurrentUser
):
    return album_service.update_album(session, album_id, data)


@router.delete(
    "/{album_id}",
    summary="删除相册",
    description="连同相册里的照片一起删除，不会留下孤儿行。",
    responses={**_UNAUTHORIZED, **_ALBUM_NOT_FOUND},
)
def delete_album(album_id: int, session: SessionDep, user: CurrentUser):
    album_service.delete_album(session, album_id)
    return {"ok": True}
