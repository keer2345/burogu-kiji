"""站点配置接口。

读公开、写要登录 —— 与分类 / 标签一致：公共站点渲染标题、备案号时需要
未登录就能读到，而改配置属于后台操作。

**注意**：`GET /api/site-config` 会把所有配置原样公开，所以这里只适合放
「公开可见」的内容（站点名、描述、备案号、统计 ID 之类）。任何密钥
（SMTP 密码、第三方 API Secret）都不能往这张表里塞 —— 需要存密钥时
应另外建一张只有后台可读的表，或走环境变量。

路径按前端 `admin/src/api/siteConfig.ts` 已有契约来，直接返回数组 / 对象。
"""

from typing import Any

from fastapi import APIRouter
from fastapi import status as http_status

from app.deps import CurrentUser, SessionDep
from app.schemas import SiteConfigCreate, SiteConfigOut, SiteConfigUpdate
from app.services import site_config_service

router = APIRouter(prefix="/api/site-config", tags=["站点配置"])

_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_NOT_FOUND = {404: {"description": "配置不存在"}}
_CONFLICT = {409: {"description": "同名配置键已存在"}}


@router.get(
    "",
    response_model=dict[str, Any],
    summary="全部配置（公开，key-value）",
    description=(
        "给公共站点用：一次拿到所有配置的键值，值已从 JSON 还原成真实类型。"
        "只包含公开可见的配置项。"
    ),
)
def get_all_config(session: SessionDep):
    return site_config_service.get_all_config(session)


# 必须排在 /{key} 之前，否则 "list" 会被当成 key 吃掉
@router.get(
    "/list",
    response_model=list[SiteConfigOut],
    summary="配置列表（后台）",
    description="含 id、说明与更新时间，供管理页表格使用。",
    responses=_UNAUTHORIZED,
)
def get_all_config_list(session: SessionDep, user: CurrentUser):
    return site_config_service.get_all_config_list(session)


@router.put(
    "",
    response_model=dict[str, Any],
    summary="批量写入配置",
    description="存在即更新、不存在则新建，返回写入后的全量字典。",
    responses=_UNAUTHORIZED,
)
def batch_update_config(
    configs: dict[str, Any], session: SessionDep, user: CurrentUser
):
    return site_config_service.batch_update_config(session, configs)


@router.post(
    "",
    response_model=SiteConfigOut,
    status_code=http_status.HTTP_201_CREATED,
    summary="新建配置",
    description="key 重复返回 409；值会以 JSON 文本存库，读出时还原原类型。",
    responses={**_UNAUTHORIZED, **_CONFLICT},
)
def create_config(data: SiteConfigCreate, session: SessionDep, user: CurrentUser):
    return site_config_service.create_config(session, data)


@router.get(
    "/{key}",
    summary="按 key 取单个配置（公开）",
    description="直接返回该配置的值（标量 / 数组 / 对象），不是配置对象。",
    responses=_NOT_FOUND,
    # 返回值类型随配置项而变，交给 FastAPI 直接序列化，不做 response_model 校验
    response_model=None,
)
def get_config(key: str, session: SessionDep) -> Any:
    return site_config_service.get_config(session, key)


@router.put(
    "/{key}",
    response_model=SiteConfigOut,
    summary="更新配置",
    description=(
        "只更新请求体里出现的字段；key 不存在返回 404（不会静默新建）。"
        "description 传空串可以清空。"
    ),
    responses={**_UNAUTHORIZED, **_NOT_FOUND},
)
def update_config(
    key: str, data: SiteConfigUpdate, session: SessionDep, user: CurrentUser
):
    return site_config_service.update_config(session, key, data)


@router.delete(
    "/{key}",
    summary="删除配置",
    responses={**_UNAUTHORIZED, **_NOT_FOUND},
)
def delete_config(key: str, session: SessionDep, user: CurrentUser):
    site_config_service.delete_config(session, key)
    return {"ok": True}
