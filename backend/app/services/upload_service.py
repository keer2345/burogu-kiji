"""图片上传：校验 → 命名 → 上传到阿里云 OSS。

为什么单独一层：这里的校验顺序和判定依据都需要写清楚，而且要被回归脚本
以「不真正连 OSS」的方式验证（替换 `_get_bucket`）。

校验分三层，任何一层都不能省：

1. **大小**：先看 `file.size`（Starlette 会给，但可能为 None），再边读边累计，
   超限立即中断。原实现是 `await file.read()` 读完全部再比大小 —— 传一个 1GB
   的文件，内存会先被占满，10MB 限制形同虚设；
2. **声明类型**：`file.content_type` 来自客户端，只能用于「明显不是图片就早点
   拒绝」，不能作为信任依据；
3. **真实内容**：用 Pillow 打开校验，**扩展名与 Content-Type 都取真实格式**，
   完全忽略 filename 的后缀。否则把 `shell.html` 命名成 `x.png`、再把
   content_type 写成 `image/png`，就能把 HTML 塞进对象存储，同域访问时
   是一个存储型 XSS。

不接受 SVG：Pillow 不解析它，无法校验内容，而 SVG 可以内嵌 `<script>`，
等于允许往存储里放任意 HTML/JS。
"""

import io
import logging
import uuid
from typing import Any

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError

from app.config import (
    OSS_ACCESS_KEY_ID,
    OSS_ACCESS_KEY_SECRET,
    OSS_BUCKET_NAME,
    OSS_CONFIGURED,
    OSS_ENDPOINT,
    OSS_PREFIX,
    oss_public_url,
)

logger = logging.getLogger(__name__)

# 单张上限。与前端 `compressImage` 的压缩目标（长边 800、JPEG 0.8）相比
# 留了很大余量，正常截图/头像远低于这个值。
MAX_BYTES = 10 * 1024 * 1024

# 分块读取的块大小：64KB 是 join 开销与循环次数的折中
_CHUNK = 64 * 1024

# 解压炸弹保护：一张 50000×50000 的 PNG 压缩后可能只有几百 KB，
# 真正解码却要几十 GB 内存。Pillow 自带的 MAX_IMAGE_PIXELS 只发警告不抛错，
# 这里按像素数直接拒。
MAX_PIXELS = 40_000_000

# Pillow 的真实格式 → (扩展名, Content-Type)。这就是全部允许的类型。
_ALLOWED: dict[str, tuple[str, str]] = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
    "GIF": ("gif", "image/gif"),
}

# 客户端声明的 MIME 只用于快速拒绝；真实判定看 _inspect。
# 有些客户端（含部分系统的拖拽上传）识别不出类型时会给
# application/octet-stream 甚至空值，这两种放过去交给内容校验 ——
# 安全性不依赖这一层，不该因为声明不精确就拒绝一张真图片。
_DECLARED_HINTS = {mime for _, mime in _ALLOWED.values()}
_DECLARED_UNKNOWN = {"", "application/octet-stream"}

# 文件名是 uuid，内容永不改变，可以放心长缓存
_CACHE_CONTROL = "public, max-age=31536000, immutable"


def _bad(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


def _too_large() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        detail=f"图片不能超过 {MAX_BYTES // 1024 // 1024}MB",
    )


def _unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="上传功能未启用：未配置 OSS（见 backend/.env 的 OSS_* 项）",
    )


def _storage_failed() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="上传到对象存储失败，请稍后重试",
    )


def _oss2() -> Any:
    """延迟导入 oss2。

    依赖已在 pyproject 里声明，但上传是可选的对外能力：仅仅缺这一个 SDK 时
    不该让整个站点起不来（只跑接口回归的环境用不到上传）。
    """
    try:
        import oss2
    except ModuleNotFoundError as exc:  # pragma: no cover - 正常装了不会走到
        logger.error("缺少 oss2 依赖，上传接口不可用：%s", exc)
        raise _unavailable() from exc
    return oss2


def _get_bucket() -> Any:
    """按当前配置构造 Bucket。独立成函数方便回归脚本替换掉真实 OSS。"""
    oss2 = _oss2()
    auth = oss2.Auth(OSS_ACCESS_KEY_ID, OSS_ACCESS_KEY_SECRET)
    return oss2.Bucket(auth, OSS_ENDPOINT, OSS_BUCKET_NAME)


async def _read_limited(file: UploadFile) -> bytes:
    """分块读取并累计校验大小，超限立刻中断。"""
    declared_size = getattr(file, "size", None)
    if isinstance(declared_size, int) and declared_size > MAX_BYTES:
        raise _too_large()

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_CHUNK)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_BYTES:
            raise _too_large()
        chunks.append(chunk)
    return b"".join(chunks)


def _inspect(data: bytes) -> tuple[str, str, str]:
    """按真实内容判定格式，返回 (扩展名, content_type, orientation)。

    `verify()` 只能校验一次，且校验后的 Image 对象不可再用，所以打开两次：
    第一次只做完整性校验，第二次取格式与尺寸。
    """
    try:
        with Image.open(io.BytesIO(data)) as probe:
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            fmt = (img.format or "").upper()
            width, height = img.size
    except UnidentifiedImageError:
        raise _bad("不是有效的图片文件") from None
    except Exception:
        raise _bad("图片已损坏或格式不受支持") from None

    ext_mime = _ALLOWED.get(fmt)
    if ext_mime is None:
        raise _bad(f"不支持的图片格式：{fmt or '未知'}（支持 JPEG / PNG / WebP / GIF）")

    if width * height > MAX_PIXELS:
        raise _bad("图片像素过大，请压缩后再上传")

    ext, mime = ext_mime
    orientation = "landscape" if width >= height else "portrait"
    return ext, mime, orientation


async def upload_image(file: UploadFile, *, declared_type: str | None) -> dict:
    """校验并上传，返回 `{"url": ..., "orientation": ...}`。"""
    if not OSS_CONFIGURED:
        raise _unavailable()

    if (
        declared_type
        and declared_type not in _DECLARED_HINTS
        and declared_type not in _DECLARED_UNKNOWN
    ):
        raise _bad(f"不支持的文件类型：{declared_type}")

    data = await _read_limited(file)
    if not data:
        raise _bad("文件为空")

    ext, mime, orientation = _inspect(data)

    # 文件名完全由服务端生成：客户端给的 filename 只用于日志，
    # 不参与扩展名（防伪造）也不参与路径（防目录穿越）。
    name = f"{uuid.uuid4().hex}.{ext}"
    key = f"{OSS_PREFIX}{name}"

    bucket = _get_bucket()
    try:
        bucket.put_object(
            key,
            data,
            headers={"Content-Type": mime, "Cache-Control": _CACHE_CONTROL},
        )
    except Exception as exc:
        oss_error = getattr(_oss2().exceptions, "OssError", None)
        if oss_error is not None and isinstance(exc, oss_error):
            # 鉴权失败、bucket 不存在、网络超时都会走到这里。
            # 只记日志，不把 OSS 的原始错误（可能含 bucket 名与 RequestId）
            # 直接返回给前端。
            #
            # 日志里单独拆出 Code：阿里云的 403 全部叫 AccessDenied，真正的原因
            # （无权限 / 私有读 / 账号不匹配）只在 Message 里，混在一整段 dict
            # 里很难 grep。排障入口是 `uv run python -m scripts.oss_check`。
            details = getattr(exc, "details", None) or {}
            logger.warning(
                "上传 OSS 失败：key=%s 原始文件名=%r code=%s 错误=%s",
                key,
                file.filename,
                details.get("Code") or type(exc).__name__,
                exc,
            )
            raise _storage_failed() from exc
        raise

    return {"url": oss_public_url(key), "orientation": orientation}
