"""OSS 配置自检 —— **会真的连一次对象存储**，把「上传失败」的原因问清楚。

`upload_check.py` 用假 bucket 验证代码逻辑，不碰网络；本脚本反过来，专门验证
`backend/.env` 里那六项配置是否真的能用。上传接口报 502 时，接口本身只会返回
「上传到对象存储失败」这种对外话术（不泄漏 bucket 与 RequestId），真实原因只在
后端日志里。跑一遍这个脚本就能拿到阿里云返回的原始错误码。

检查三件事，正好对应上传链路上的三个环节：

1. **配置形态**：`OSS_CUSTOM_DOMAIN` 是否带 bucket 前缀。写成区域域名
   （`https://oss-cn-shenzhen.aliyuncs.com`）时 OSS 会正常收下文件，但拼出的
   图片 URL 是 400，属于「上传成功、页面全裂」的隐性故障；
2. **写权限**：`PutObject` 能否成功。AccessKey 是 RAM 子账号且没挂 OSS 权限时，
   阿里云会回 403 `AccessDenied`；
3. **读权限**：用拼出来的 URL 匿名 GET 一次。bucket 是私有读时这里 403，
   前端 `<img>` 全裂，而上传接口本身是「成功」的。

    uv run python -m scripts.oss_check

退出码：0 全通过 / 1 有检查项失败 / 2 配置缺失或环境不可用。
"""

import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# 兼容 `python scripts/oss_check.py` 直接执行（此时 sys.path[0] 是 scripts/）
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import config  # noqa: E402

# 探测对象的 key。放在配置的前缀下，与真实上传同一个目录，顺带验证前缀可写。
_PROBE_KEY = f"{config.OSS_PREFIX}__oss_check_probe.jpg"

# 1×1 的 JPEG，几十字节，不占空间也不需要 Pillow
_PROBE_DATA = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300ffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
    "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffc0001108"
    "0001000103012200021101031101ffc4001f0000010501010101010100000000000000"
    "000102030405060708090a0bffc40014100100000000000000000000000000000000ff"
    "da0008010100003f00d2cf20ffd9"
).replace(b" ", b"")


def _mask(value: str, keep: int = 4) -> str:
    if not value:
        return "<空>"
    if len(value) <= keep * 2:
        return "*" * len(value)
    return f"{value[:keep]}{'*' * (len(value) - keep * 2)}{value[-keep:]}"


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed = 0
        self.hints: list[str] = []

    def __call__(self, name: str, ok: bool, extra: str = "") -> None:
        if ok:
            self.passed += 1
            print(f"PASS  {name}")
        else:
            self.failed += 1
            print(f"FAIL  {name}  {extra}")

    def hint(self, text: str) -> None:
        self.hints.append(text)

    def summary(self) -> int:
        total = self.passed + self.failed
        print(f"\n结果：{self.passed}/{total} 通过")
        if self.hints:
            print("\n怎么修：")
            for i, text in enumerate(self.hints, 1):
                print(f"  {i}. {text}")
        return 0 if self.failed == 0 else 1


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower()


def _explain(exc: Exception) -> str:
    """把 OssError 压成「错误码 + 一句话」，日志与终端都能直接看懂。"""
    details = getattr(exc, "details", None) or {}
    code = details.get("Code") or type(exc).__name__
    message = details.get("Message") or str(exc)
    return f"{code}: {message}"


def _acl_hint(exc: Exception) -> None:
    """按阿里云的错误码给出对应的修法，避免只丢一句 AccessDenied。"""
    details = getattr(exc, "details", None) or {}
    message = str(details.get("Message", ""))
    if "does not belong to you" in message or "bucket acl" in message:
        print(
            "       → 这个 AccessKey 对该 bucket 没有写权限。常见两种原因：\n"
            "         a) AccessKey 属于 RAM 子账号，但没有挂 OSS 权限：\n"
            "            RAM 控制台 → 用户 → 该子账号 → 添加权限，选\n"
            "            AliyunOSSFullAccess；或自定义策略只给\n"
            "            oss:PutObject / oss:GetObject；\n"
            "         b) AccessKey 与 bucket 不在同一个阿里云账号下。"
        )
        return
    if "InvalidAccessKeyId" in message or "SignatureDoesNotMatch" in message:
        print("       → AccessKey ID / Secret 填错了，或 Secret 含首尾空格。")
        return
    if "NoSuchBucket" in message:
        print(
            "       → bucket 名不对或不在这个 region："
            "检查 OSS_BUCKET_NAME 与 OSS_ENDPOINT。"
        )


def main() -> int:
    chk = Checker()

    print("当前配置：")
    print(f"  OSS_ENDPOINT      = {config.OSS_ENDPOINT or '<空>'}")
    print(f"  OSS_BUCKET_NAME   = {config.OSS_BUCKET_NAME or '<空>'}")
    print(f"  OSS_CUSTOM_DOMAIN = {config.OSS_CUSTOM_DOMAIN or '<空>'}")
    print(f"  OSS_PREFIX        = {config.OSS_PREFIX or '<空>'}")
    print(f"  OSS_ACCESS_KEY_ID = {_mask(config.OSS_ACCESS_KEY_ID)}")
    print(f"  OSS_ACCESS_KEY_SECRET = {_mask(config.OSS_ACCESS_KEY_SECRET)}")
    print()

    if not config.OSS_CONFIGURED:
        print("OSS 六项未配齐，上传接口会直接返回 503。")
        print("请先补全 backend/.env 再跑本脚本。")
        return 2

    # ---- 1. 配置形态：自定义域名里必须有 bucket（或换成自己的 CDN 域名）
    domain_host = _host(config.OSS_CUSTOM_DOMAIN)
    endpoint_host = _host(config.OSS_ENDPOINT)
    bucket_in_domain = config.OSS_BUCKET_NAME.lower() in domain_host
    chk(
        "OSS_CUSTOM_DOMAIN 是可访问的对象域名（含 bucket 前缀或为自有 CDN 域名）",
        bucket_in_domain or domain_host != endpoint_host,
        f"当前是区域域名 {domain_host}，缺 bucket 前缀，拼出的 URL 会 400",
    )
    if not bucket_in_domain and domain_host == endpoint_host:
        chk.hint(
            "把 OSS_CUSTOM_DOMAIN 改成 bucket 域名："
            f"https://{config.OSS_BUCKET_NAME}.{endpoint_host}"
            "（或你在 OSS 上绑的 CDN 域名）"
        )

    # ---- 2. 写权限：真正 Put 一个小对象
    try:
        import oss2
    except ModuleNotFoundError as exc:  # pragma: no cover
        print(f"缺少 oss2 依赖：{exc}\n请先 `uv sync`。")
        return 2

    auth = oss2.Auth(config.OSS_ACCESS_KEY_ID, config.OSS_ACCESS_KEY_SECRET)
    bucket = oss2.Bucket(auth, config.OSS_ENDPOINT, config.OSS_BUCKET_NAME)

    written = False
    try:
        bucket.put_object(
            _PROBE_KEY,
            _PROBE_DATA,
            headers={"Content-Type": "image/jpeg"},
        )
        written = True
        chk("PutObject 写入成功", True)
    except Exception as exc:
        chk("PutObject 写入成功", False, _explain(exc))
        _acl_hint(exc)
        chk.hint("写成 502 的根因就在这里；修好权限后重跑本脚本确认。")

    # ---- 3. 读权限：用「返回给前端的那条 URL」匿名 GET
    #
    # 写失败时也要查：拿一个必定不存在的 key 去 GET，能区分「公共读」与「私有读」
    # —— 公共读回 404 NoSuchKey（bucket 可匿名列/读，只是没这个文件），
    # 私有读回 403。这一步和写权限是两回事，经常只有一个是对的。
    url = f"{config.OSS_CUSTOM_DOMAIN}/{_PROBE_KEY}"
    print(f"      探测 URL：{url}")
    readable = False
    probe_url = (
        url if written else f"{config.OSS_CUSTOM_DOMAIN}/__oss_check_missing.jpg"
    )
    try:
        with urllib.request.urlopen(probe_url, timeout=10) as resp:
            resp.read()
            readable = resp.status == 200
        chk("匿名 GET 能取到对象（bucket 公共读 / CDN 回源正常）", readable)
    except urllib.error.HTTPError as exc:
        # 404 说明「bucket 允许匿名访问，只是这个对象不存在」—— 对未写入的场景
        # 这就是通过；对已写入的场景则是真的读不到，要报失败。
        public_readable = (not written) and exc.code == 404
        chk(
            "匿名 GET 能取到对象（bucket 公共读 / CDN 回源正常）",
            public_readable,
            f"HTTP {exc.code}",
        )
        if exc.code in (401, 403):
            print(
                "       → bucket 是「私有」读写权限：上传会成功，但图片在页面上 403。\n"
                "         OSS 控制台 → bucket → 权限控制 → 读写权限 → 公共读；\n"
                "         或者走 CDN 并开启私有 bucket 回源。"
            )
            chk.hint("把 bucket 读写权限改为「公共读」，否则图片 URL 打不开。")
        elif exc.code == 400:
            print("       → 400 通常是域名形态不对（区域域名后面不能直接跟 key）。")
    except Exception as exc:
        chk("匿名 GET 能取到对象（bucket 公共读 / CDN 回源正常）", False, repr(exc))

    # ---- 清理
    if written:
        try:
            bucket.delete_object(_PROBE_KEY)
            print("      已清理探测对象")
        except Exception as exc:
            print(f"      探测对象清理失败（可手动删 {_PROBE_KEY}）：{_explain(exc)}")

    return chk.summary()


if __name__ == "__main__":
    raise SystemExit(main())
