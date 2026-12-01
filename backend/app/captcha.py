"""图形验证码：生成、渲染、Redis 存取。

为什么不用前端原来的 canvas 组件：那套的答案就存在浏览器内存里
（`store.verifyCode`），脚本读一下即可通过，对自动化撞库没有任何拦截作用。
搬到服务端后，答案只存在 Redis 里，客户端拿到的只是一张 PNG。

时效与一次性：
- TTL 默认 120 秒，到期由 Redis 自动删除；
- 校验用 GETDEL 原子取走 —— 同一个 captchaId 只能成功用一次。
  否则拿到一张图就能对着那一刻的答案反复试，"时效"也就名存实亡了。

存储与标识：
- 键名 `burogu:captcha:<captcha_id>`（`burogu:` 是项目级前缀，见 `app/cache.py`）；
- captcha_id 是 uuid4 的十六进制形式（去掉连字符，32 位）。
"""

import base64
import io
import random
import secrets
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.cache import get_redis, redis_key
from app.config import CAPTCHA_LENGTH, CAPTCHA_TTL_SECONDS

# 去掉 0/O、1/I/L 这类肉眼易混的字符：验证码是用来"看"的，
# 因为字形歧义让用户反复重试，比提高字符集更能拖累体验。
_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

# 业务名。实际键名由 cache.redis_key 拼成 `burogu:captcha:<id>`，
# 前缀统一由 cache 模块负责，这里不再自己拼。
_KEY_PREFIX = "captcha"

# 按顺序取第一个能加载的字体；都失败则退回 Pillow 内置位图字体，
# 界面会难看一点，但验证码功能不受影响。
_FONT_CANDIDATES = (
    "/usr/share/fonts/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
)


def new_code(length: int = CAPTCHA_LENGTH) -> str:
    """生成验证码文本。用 secrets 而不是 random：答案是安全凭据。"""
    return "".join(secrets.choice(_CHARS) for _ in range(length))


def render_png(code: str, *, width: int = 120, height: int = 40) -> bytes:
    """把验证码渲染成 PNG 字节。

    干扰分三层：背景噪点、贯穿的干扰线、逐字符随机旋转 —— 足够让简单的
    模板匹配失效，又不至于人到看不清。
    """
    rnd = random.Random()
    image = Image.new("RGB", (width, height), (245, 247, 250))
    draw = ImageDraw.Draw(image)

    for _ in range(3):
        draw.line(
            (
                (rnd.randint(0, width), rnd.randint(0, height)),
                (rnd.randint(0, width), rnd.randint(0, height)),
            ),
            fill=_color(rnd, 165, 215),
            width=1,
        )
    for _ in range(90):
        draw.point(
            (rnd.randint(0, width), rnd.randint(0, height)),
            fill=_color(rnd, 150, 210),
        )

    font = _font(26)
    slot = width / (len(code) + 1)
    for index, char in enumerate(code):
        # 每个字符单独画在透明小图上再旋转贴回去：直接 draw.text 没法逐字倾斜
        glyph = Image.new("RGBA", (40, height), (0, 0, 0, 0))
        ImageDraw.Draw(glyph).text((6, 2), char, font=font, fill=_color(rnd, 25, 105))
        glyph = glyph.rotate(rnd.uniform(-26, 26), resample=Image.Resampling.BICUBIC)
        image.paste(
            glyph,
            (int(slot * (index + 1)) - 20, rnd.randint(-2, 3)),
            glyph,
        )

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def create_captcha() -> tuple[str, str]:
    """生成一枚验证码并写入 Redis。

    返回 (captchaId, data URI)。data URI 让前端可以直接塞进 `<img src>`，
    不用再多一个需要鉴权的图片接口。
    """
    code = new_code()
    # uuid4 的十六进制形式（去掉连字符，32 位）：纯十六进制字符，
    # 放进 URL、日志、Redis 键里都不需要再做转义，也不会出现大小写歧义。
    captcha_id = uuid.uuid4().hex
    get_redis().set(_key(captcha_id), code, ex=CAPTCHA_TTL_SECONDS)
    png = render_png(code)
    return captcha_id, "data:image/png;base64," + base64.b64encode(png).decode()


def consume_captcha(captcha_id: str, answer: str) -> bool:
    """校验并作废一枚验证码。

    用 GETDEL 而不是 GET + DELETE：后者在高并发下可以让同一枚验证码
    被两个请求同时读到，等于一次一密退化成一码多用。
    """
    if not captcha_id or not answer:
        return False
    expected = get_redis().getdel(_key(captcha_id))
    if expected is None:
        # 不存在 = 过期、已用过，或者 captchaId 是编的。三种情况一视同仁。
        return False
    # 大小写不敏感：图片里的字符用户可能输成小写，没必要为此判错
    return secrets.compare_digest(expected.upper(), answer.strip().upper())


def _key(captcha_id: str) -> str:
    """Redis 键：`burogu:captcha:<captcha_id>`（前缀由 cache 模块统一加）。"""
    return redis_key(_KEY_PREFIX, captcha_id)


def _color(rnd: random.Random, low: int, high: int) -> tuple[int, int, int]:
    return (rnd.randint(low, high), rnd.randint(low, high), rnd.randint(low, high))


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)
