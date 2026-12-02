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

# 字符集：大小写字母 + 2-9，只剔除肉眼易混的那几个 ——
# 大写里的 I / L / O，小写里的 i / l / o，以及数字 0 / 1。
# 验证码是用来"看"的，字形歧义让用户反复重试，比字符集小更拖累体验。
# （渲染时每个字符还会随机旋转 ±22°，字形越相似越容易被读错。）
_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"

# 业务名。实际键名由 cache.redis_key 拼成 `burogu:captcha:<id>`，
# 前缀统一由 cache 模块负责，这里不再自己拼。
_KEY_PREFIX = "captcha"

# 字号，以及每个字符单独旋转时用的正方形画布边长。画布比目标图高（40）
# 一圈，是为了让旋转后的字符（含 g/j/p/q/y 的下伸部）不被切边 ——
# 详见 render_png 里的注释。
_FONT_SIZE = 26
_CELL = 64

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

    font = _font(_FONT_SIZE)
    slot = width / (len(code) + 1)
    for index, char in enumerate(code):
        # 每个字符先画在独立小图上再旋转贴回来 —— 直接 draw.text 没法逐字倾斜。
        #
        # 小图取 64×64 而目标图只有 40 高，是刻意的：
        # 1) 字符必须画在小图正中（anchor="mm"），旋转才绕字符自身中心转。早先是
        #    画在左上角、绕画布中心转，两者不同心，字符会被甩出画布切掉 ——
        #    当时字符集只有大写字母和数字，切掉的是空白所以看不出来；加了小写
        #    之后 g/j/p/q/y 的下伸部正好落在被切的位置。
        # 2) 尺寸 64 让 ±22° 旋转后的最大外接框（约 28×27）四周都留 6px 以上余量，
        #    贴回 40 高的目标图时不会触边。
        glyph = Image.new("RGBA", (_CELL, _CELL), (0, 0, 0, 0))
        _draw_centered(
            ImageDraw.Draw(glyph), char, font, _CELL / 2, _color(rnd, 25, 105)
        )
        glyph = glyph.rotate(
            rnd.uniform(-22, 22),
            resample=Image.Resampling.BICUBIC,
            center=(_CELL / 2, _CELL / 2),
        )
        # 贴回目标图时按「墨迹外接框」定位，而不是按小图左上角：字符的墨迹本来
        # 就不居中（j 带勾、x 没有），旋转后更不对称，按画布对齐会让某些字符
        # 偶尔探出上下边界。先按框居中，再夹一次，保证墨迹一定落在图内。
        box = glyph.getbbox()
        if box is None:  # 空图（不该出现），跳过即可，不要为此抛错
            continue
        offset_y = (height - (box[3] - box[1])) // 2 - box[1]
        offset_y = max(
            -box[1],
            min(offset_y + rnd.randint(-2, 2), height - 1 - box[3]),
        )
        image.paste(
            glyph,
            (int(slot * (index + 1)) - (box[0] + box[2]) // 2, offset_y),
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
    # 大小写不敏感：图上字符有大小写两种写法，但旋转 + 抗锯齿之后用户
    # 常常分不清 a/A，为此判错纯属为难人。
    # 代价是 54 个字符的字符集在比对时被折成 31 种有效取值（23 大写 + 8 数字），
    # 4 位仍有 31^4 ≈ 92 万种组合；配合 120 秒过期、一次一用、同 IP 5 次/分钟
    # 的限流，撞库没有可行空间。若哪天要提高强度，先把这里改成大小写敏感，
    # 同时得接受"用户必须照着大小写输入"的体验代价。
    return secrets.compare_digest(expected.upper(), answer.strip().upper())


def _key(captcha_id: str) -> str:
    """Redis 键：`burogu:captcha:<captcha_id>`（前缀由 cache 模块统一加）。"""
    return redis_key(_KEY_PREFIX, captcha_id)


def _color(rnd: random.Random, low: int, high: int) -> tuple[int, int, int]:
    return (rnd.randint(low, high), rnd.randint(low, high), rnd.randint(low, high))


def _draw_centered(
    draw: ImageDraw.ImageDraw,
    char: str,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    center: float,
    fill: tuple[int, int, int],
) -> None:
    """把单个字符画在画布正中（含下伸部的整体居中，不是基线居中）。

    `anchor="mm"` 的纵向 "m" 是「上伸部与下伸部的中点」，对所有字符固定，
    所以不同字母的基线仍然对齐，不会上下跳。位图后备字体不支持 anchor，
    退化为按字号粗估位置 —— 难看但能认。
    """
    try:
        draw.text((center, center), char, font=font, fill=fill, anchor="mm")
    except ValueError:
        size = getattr(font, "size", 11)
        draw.text(
            (center - size * 0.3, center - size * 0.6),
            char,
            font=font,
            fill=fill,
        )


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default(size=size)
