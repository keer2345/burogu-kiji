"""图片上传接口。

目前只有「上传图片到 OSS」一个端点，返回 `{url, orientation}` —— 与前端
`admin/src/api/friend-link.ts` 里 `uploadImage` 的返回类型一致（友链头像在用）。

为什么这个端点要限流：它是本项目唯一会消耗**外部计费资源**（OSS 存储与
流量）的写接口。一个被盗的账号不该能无限往上灌文件，否则账单和存储都不可控。
限流用 `reset_on_success=False`：上传每次都算数，成功即清零等于没限流。
"""

from fastapi import APIRouter, File, Request, UploadFile

from app.deps import CurrentUser
from app.rate_limit import rate_limit
from app.services import upload_service

router = APIRouter(prefix="/api/upload", tags=["上传"])

_UNAUTHORIZED = {401: {"description": "缺少令牌、令牌无效或已过期"}}
_BAD_REQUEST = {400: {"description": "不是有效图片、类型不支持或文件为空"}}
_TOO_LARGE = {413: {"description": "图片超过 10MB"}}
_UNAVAILABLE = {503: {"description": "未配置 OSS（backend/.env 的 OSS_* 项）"}}
_BAD_GATEWAY = {502: {"description": "对象存储写入失败"}}


@router.post(
    "/image",
    summary="上传图片到对象存储",
    description=(
        "支持 JPEG / PNG / WebP / GIF，单张上限 10MB。"
        "扩展名与返回的 Content-Type 由服务端按**真实图片内容**判定，"
        "客户端给的文件名后缀不参与 —— 改名伪装成图片的 HTML/JS 会被拒。"
        "返回对象 URL 与方向（landscape / portrait）。"
    ),
    responses={
        **_UNAUTHORIZED,
        **_BAD_REQUEST,
        **_TOO_LARGE,
        **_UNAVAILABLE,
        **_BAD_GATEWAY,
    },
)
@rate_limit(
    per_account=20,
    account_window=60,
    account_key=lambda kwargs: kwargs["user"].username,
    per_ip=60,
    ip_window=60,
    reset_on_success=False,
)
async def upload_image(
    request: Request,
    user: CurrentUser,
    file: UploadFile = File(...),
):
    return await upload_service.upload_image(file, declared_type=file.content_type)
