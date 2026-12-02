"""上传接口的离线自检 —— **不需要起服务，也不会真的连 OSS**。

`scripts/e2e_check.py` 是「起服务 + 走真实 HTTP」的端到端脚本，而上传的成功
路径必须真的写对象存储。为了能反复验证、又不把测试绑到某个 bucket 上，
这里用 TestClient 在本进程内跑，并把 `upload_service._get_bucket` 换成假
bucket，只验证「交给 OSS 的 key 与 headers 是什么」。

覆盖：鉴权、类型 / 大小 / 内容校验、伪造扩展名、URL 与 Content-Type 生成、
未配置 OSS、账号限流（20 次/分钟，成功不清零）。

    uv run python -m scripts.upload_check

只跑失败路径（鉴权、类型、大小）的检查也在 `scripts/e2e_check.py` 里，
那几条不需要替换 OSS 也能跑，用来在端到端链路上守住「路由被漏注册」。
"""

import io
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

# 兼容 `python scripts/upload_check.py` 直接执行（此时 sys.path[0] 是 scripts/）
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import OSS_CUSTOM_DOMAIN, OSS_PREFIX  # noqa: E402
from app.main import app  # noqa: E402
from app.rate_limit import limiter  # noqa: E402
from app.security import create_access_token  # noqa: E402
from app.services import upload_service  # noqa: E402

MAX_UPLOAD = 10 * 1024 * 1024


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0

    def __call__(self, name: str, ok: bool, extra: str = "") -> None:
        if ok:
            self.passed += 1
            print(f"PASS  {name}")
        else:
            self.failed += 1
            print(f"FAIL  {name}  {extra}")

    def summary(self) -> int:
        total = self.passed + self.failed
        print(f"\n结果：{self.passed}/{total} 通过")
        return 0 if self.failed == 0 else 1


class FakeBucket:
    """只记录调用参数，不产生任何网络请求。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def put_object(self, key: str, data: bytes, headers: dict | None = None) -> None:
        self.calls.append({"key": key, "size": len(data), "headers": headers or {}})


class FailingBucket:
    """模拟 OSS 拒绝写入（403 AccessDenied）。"""

    def put_object(self, key: str, data: bytes, headers: dict | None = None) -> None:
        oss2 = upload_service._oss2()
        raise oss2.exceptions.ServerError(
            403,
            {"x-oss-request-id": "test-request-id"},
            b"",
            {"Code": "AccessDenied", "Message": "denied"},
        )


def image_bytes(fmt: str = "PNG", size: tuple[int, int] = (120, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, format=fmt)
    return buf.getvalue()


def main() -> int:
    chk = Checker()
    headers = {"Authorization": f"Bearer {create_access_token('admin')}"}
    bucket = FakeBucket()

    with patch.object(upload_service, "_get_bucket", return_value=bucket):
        with TestClient(app) as c:
            print("== 鉴权与基础校验 ==")
            r = c.post(
                "/api/upload/image",
                files={"file": ("a.png", image_bytes(), "image/png")},
            )
            chk("匿名上传 401", r.status_code == 401, r.text[:120])

            r = c.post(
                "/api/upload/image",
                files={"file": ("a.txt", b"hello", "text/plain")},
                headers=headers,
            )
            chk("非图片类型 400", r.status_code == 400, r.text[:120])

            r = c.post(
                "/api/upload/image",
                files={"file": ("empty.png", b"", "image/png")},
                headers=headers,
            )
            chk("空文件 400", r.status_code == 400, r.text[:120])

            r = c.post(
                "/api/upload/image",
                files={"file": ("big.png", b"x" * (MAX_UPLOAD + 1), "image/png")},
                headers=headers,
            )
            chk(
                "超过 10MB 413", r.status_code == 413, f"{r.status_code} {r.text[:120]}"
            )

            r = c.post(
                "/api/upload/image",
                files={"file": ("fake.png", b"<script>alert(1)</script>", "image/png")},
                headers=headers,
            )
            chk("HTML 伪装成 PNG 被拒 400", r.status_code == 400, r.text[:120])

            print("== 正常上传 ==")
            r = c.post(
                "/api/upload/image",
                files={"file": ("avatar.png", image_bytes(), "image/png")},
                headers=headers,
            )
            body = r.json() if r.status_code == 200 else {}
            chk(
                "横图 200 且 orientation=landscape",
                r.status_code == 200 and body.get("orientation") == "landscape",
                f"{r.status_code} {r.text[:160]}",
            )
            chk(
                "URL 以配置的域名与前缀开头",
                str(body.get("url", "")).startswith(
                    f"{OSS_CUSTOM_DOMAIN}/{OSS_PREFIX}"
                ),
                f"{body.get('url')} 期望前缀 {OSS_CUSTOM_DOMAIN}/{OSS_PREFIX}",
            )
            last = bucket.calls[-1] if bucket.calls else {}
            chk(
                "OSS key 是 uuid.png",
                str(last.get("key", "")).endswith(".png")
                and "://" not in str(last.get("key", "")),
                str(last.get("key")),
            )
            chk(
                "写入带正确 Content-Type 与长缓存",
                last.get("headers", {}).get("Content-Type") == "image/png"
                and "immutable" in str(last.get("headers", {}).get("Cache-Control")),
                str(last.get("headers")),
            )

            r = c.post(
                "/api/upload/image",
                files={"file": ("tall.png", image_bytes(size=(60, 200)), "image/png")},
                headers=headers,
            )
            chk(
                "竖图 orientation=portrait",
                r.status_code == 200 and r.json().get("orientation") == "portrait",
                r.text[:120],
            )

            before = len(bucket.calls)
            r = c.post(
                "/api/upload/image",
                files={"file": ("shell.html", image_bytes(fmt="JPEG"), "image/png")},
                headers=headers,
            )
            last = bucket.calls[-1] if len(bucket.calls) > before else {}
            chk(
                "文件名 shell.html 但内容是真图 → 按真实格式存 .jpg",
                r.status_code == 200 and str(last.get("key", "")).endswith(".jpg"),
                f"{r.status_code} {last.get('key')} {r.text[:100]}",
            )

            r = c.post(
                "/api/upload/image",
                files={"file": ("a.webp", image_bytes(fmt="WEBP"), "image/webp")},
                headers=headers,
            )
            chk("WebP 通过", r.status_code == 200, r.text[:120])

            r = c.post(
                "/api/upload/image",
                files={"file": ("blob", image_bytes(), "application/octet-stream")},
                headers=headers,
            )
            chk(
                "声明 octet-stream 的真图片仍然可用",
                r.status_code == 200,
                r.text[:120],
            )

            payload = b"<script>alert(1)</script>"
            r = c.post(
                "/api/upload/image",
                files={"file": ("blob", payload, "application/octet-stream")},
                headers=headers,
            )
            chk(
                "octet-stream 伪装仍被内容校验拒 400",
                r.status_code == 400,
                r.text[:100],
            )

            print("== 边界 ==")
            with patch.object(upload_service, "MAX_PIXELS", 100):
                r = c.post(
                    "/api/upload/image",
                    files={"file": ("huge.png", image_bytes(), "image/png")},
                    headers=headers,
                )
                chk("像素超限 400", r.status_code == 400, r.text[:120])

            with patch.object(upload_service, "OSS_CONFIGURED", False):
                r = c.post(
                    "/api/upload/image",
                    files={"file": ("a.png", image_bytes(), "image/png")},
                    headers=headers,
                )
                chk("未配置 OSS 时 503", r.status_code == 503, r.text[:120])

            with patch.object(
                upload_service, "_get_bucket", return_value=FailingBucket()
            ):
                r = c.post(
                    "/api/upload/image",
                    files={"file": ("a.png", image_bytes(), "image/png")},
                    headers=headers,
                )
                chk("OSS 写入失败 → 502", r.status_code == 502, r.text[:120])
                chk(
                    "502 不泄漏 OSS 原始错误与请求 ID",
                    "AccessDenied" not in r.text and "x-oss-request-id" not in r.text,
                    r.text[:160],
                )

            print("== 限流（20 次/分钟/账号，成功不清零）==")
            # 计数在 Redis 里跨进程残留：不清掉的话，60 秒内重跑本脚本会一上来
            # 就 429，「429 之前确有成功响应」必然失败。
            limiter.clear()
            codes: list[int] = []
            for _ in range(30):
                r = c.post(
                    "/api/upload/image",
                    files={"file": ("a.png", image_bytes(), "image/png")},
                    headers=headers,
                )
                codes.append(r.status_code)
                if r.status_code == 429:
                    break
            chk("连续上传出现 429", 429 in codes, str(codes))
            chk("429 之前确有成功响应", 200 in codes, str(codes[:5]))
            chk(
                "429 带 Retry-After",
                "retry-after" in {k.lower() for k in r.headers},
                str(dict(r.headers)),
            )

    return chk.summary()


if __name__ == "__main__":
    raise SystemExit(main())
