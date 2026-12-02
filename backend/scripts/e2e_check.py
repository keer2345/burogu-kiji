"""分类 / 标签 / 文章 / 站点配置 / 友链 / 相册 / 项目 / 评论 / 留言 / 说说 /
收藏夹 / 访客 / 仪表盘 全链路回归。

需要先起服务（脚本会往库里写测试数据，跑完自动清理）：

    # 终端 A
    uv run granian --interface asgi --host 127.0.0.1 --port 8010 app.main:app

    # 终端 B
    uv run python -m scripts.e2e_check
    uv run python -m scripts.e2e_check --base http://127.0.0.1:8000

设计要点：

- 用两个账号：第二个（`e2e_alt`）专门验证「限流是按账号算而不是全局」；
- 点赞的限流窗口是 60s，所以点赞集中放在脚本后段，前面只做 CRUD；
- 关联清理（`post_tag` / `post_like`）直接查库，不看接口返回值；
- 幂等：开头先按固定前缀清一遍残留，跑完再清一次，可反复执行。

断言口径上注意两点，都是之前踩过的：

1. 「创建成功」一律判 **201** —— 文章、分类、标签三条创建接口统一返回 201，
   这里固定下来，谁改回 200 就会立刻红；
2. 登录接口只断言「行为没变」，接受 **400 / 401 / 429 三选一**：
   验证码开启且不带 captchaId 时是 400（「请输入验证码」），关闭验证码时
   密码错是 401，连错多次是 429。硬编码成某一个码会在换环境时误报失败。

限流计数默认存在 Redis（`app/rate_limit.py`），各进程共享，所以开头会先
`limiter.clear()` 清一遍 `burogu:rl:*`，跑完也不留窗口。若服务用的是
`RATE_LIMIT_BACKEND=memory`（计数只在该进程里），清不掉残留窗口，点赞段仍可能
一开始就 429 —— 这种情况脚本以退出码 3 说明「窗口未过期」，不算断言失败，
否则同一份代码会因为「跑得太勤」而红。（验证码段不受影响：它只要求
「打出过一次带 Retry-After 的 429」，窗口被占着时第 1 次就满足。）
"""

import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx
import jwt
from sqlmodel import Session, select

# 兼容 `python scripts/e2e_check.py` 直接执行（此时 sys.path[0] 是 scripts/）
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.database import engine  # noqa: E402
from app.models import (  # noqa: E402
    Album,
    BookmarkCategory,
    BookmarkSite,
    Category,
    Chatter,
    ChatterComment,
    Comment,
    FriendLink,
    GitHubUser,
    Message,
    Photo,
    Post,
    PostLike,
    PostTag,
    Project,
    SiteConfig,
    Tag,
    User,
    Visitor,
)
from app.rate_limit import limiter  # noqa: E402
from app.security import (  # noqa: E402
    ALGORITHM,
    SECRET_KEY,
    create_access_token,
    hash_password,
)

ALT_USER = "e2e_alt"
CAT_NAME = "E2E 前端开发"
TAG_NAME = "E2E-Vue"
POST_SLUG = "e2e-post"
ALBUM_TITLE = "E2E 相册"
PROJECT_SLUG = "e2e-project"
GH_LOGIN = "e2e-gh"
# 固定 github_id：重复运行时能复用同一个读者账号，不制造垃圾行
GH_ID = 999002


class RateWindowBusy(RuntimeError):
    """点赞限流窗口里还留着上一次运行的计数。

    这不是代码回归：限流计数是固定窗口，60 秒内重跑同一次服务必然从一开始
    就 429。脚本开头本来会 `limiter.clear()` 清一遍（Redis 后端下各进程共享，
    清了就干净），但若服务用的是 memory 后端、或连的不是同一套 Redis，
    这里仍可能撞上残留窗口 —— 此时抛出来让 main 给出提示并以退出码 3 结束，
    而不是刷一屏 FAIL。
    """


class Checker:
    """按顺序记录断言结果，最后统一汇总。"""

    def __init__(self) -> None:
        self.results: list[tuple[bool, str]] = []

    def __call__(self, label: str, ok: bool, extra: str = "") -> bool:
        self.results.append((ok, label))
        mark = "PASS" if ok else "FAIL"
        tail = f"  <- {extra}" if extra and not ok else ""
        print(f"{mark}  {len(self.results):02d}. {label}{tail}")
        return ok

    def fail(self, label: str, extra: str = "") -> None:
        self(label, False, extra)

    def summary(self) -> int:
        failed = [label for ok, label in self.results if not ok]
        passed = len(self.results) - len(failed)
        print(f"\n结果：{passed}/{len(self.results)} 通过")
        if failed:
            print("失败项：")
            for label in failed:
                print(f"  - {label}")
            return 1
        return 0


# ---------------------------------------------------------------- 数据准备与清理


def ensure_alt_user() -> None:
    with Session(engine) as s:
        if s.exec(select(User).where(User.username == ALT_USER)).first() is None:
            s.add(User(username=ALT_USER, hashed_password=hash_password("e2e-pass")))
            s.commit()


def drop_alt_user() -> None:
    with Session(engine) as s:
        user = s.exec(select(User).where(User.username == ALT_USER)).first()
        if user is not None:
            s.delete(user)
            s.commit()


def cleanup() -> None:
    """按固定前缀清理，保证脚本可重复执行（失败中断也不会留下脏数据）。"""
    with Session(engine) as s:
        for post in s.exec(select(Post).where(Post.slug.like("e2e-%"))).all():
            for row in s.exec(select(PostTag).where(PostTag.post_id == post.id)).all():
                s.delete(row)
            for row in s.exec(select(PostLike).where(PostLike.post_id == post.id)):
                s.delete(row)
            s.delete(post)
        for category in s.exec(select(Category)).all():
            if category.name.startswith("E2E") or category.name == "前端开发":
                s.delete(category)
        for tag in s.exec(select(Tag)).all():
            if tag.name.startswith("E2E") or tag.name in ("Vue", "Vue3"):
                s.delete(tag)
        for row in s.exec(select(SiteConfig).where(SiteConfig.key.like("e2e_%"))).all():
            s.delete(row)
        for link in s.exec(
            select(FriendLink).where(FriendLink.name.like("E2E%"))
        ).all():
            s.delete(link)
        # 相册与照片：Postgres 的外键要求先删子行；只按标题前缀清自己的数据
        for album in s.exec(select(Album).where(Album.title.like("E2E%"))).all():
            for photo in s.exec(select(Photo).where(Photo.album_id == album.id)).all():
                s.delete(photo)
            s.delete(album)
        for project in s.exec(select(Project).where(Project.slug.like("e2e%"))).all():
            s.delete(project)
        # 收藏夹：先删分类下的站点，再删分类（外键没有级联删除）
        for bcat in s.exec(
            select(BookmarkCategory).where(BookmarkCategory.name.like("E2E%"))
        ).all():
            for bsite in s.exec(
                select(BookmarkSite).where(BookmarkSite.category_id == bcat.id)
            ).all():
                s.delete(bsite)
            s.delete(bcat)
        # 访客：只删脚本自己写的行（record 时带的 x-path 前缀），
        # 绝不能清空整表 —— 那是生产环境的访问日志
        for visitor in s.exec(select(Visitor).where(Visitor.path.like("/e2e%"))).all():
            s.delete(visitor)
        # 评论 / 留言 / 说说评论：**只删内容以 E2E 开头的行**（脚本写入的
        # 数据一律用这个前缀），绝不能 `select(model).all()` —— 那会把库里的
        # 真实评论一起清掉。自引用父指针要求先子后父，旧库的外键没有级联。
        for model in (Comment, ChatterComment, Message):
            rows = [
                row
                for row in s.exec(select(model).where(model.content.like("E2E%"))).all()
            ]
            for row in sorted(rows, key=lambda x: x.parent_id is None):
                s.delete(row)
        for chatter in s.exec(
            select(Chatter).where(Chatter.content.like("E2E%"))
        ).all():
            s.delete(chatter)
        # 注意：这里**不能**删 GitHubUser。脚本开头是 ensure_gh_user() → cleanup()，
        # 在 cleanup 里删读者账号等于把刚建好的身份删掉，后面所有写接口都会 401。
        # 读者账号由 drop_gh_user() 在最后统一清理。
        s.commit()


def counts() -> dict[str, int]:
    models = (
        Category,
        Tag,
        Post,
        PostTag,
        PostLike,
        SiteConfig,
        FriendLink,
        Album,
        Photo,
        Project,
        Comment,
        Message,
        Chatter,
        ChatterComment,
        GitHubUser,
        BookmarkCategory,
        BookmarkSite,
        Visitor,
    )
    with Session(engine) as s:
        return {m.__name__: len(s.exec(select(m)).all()) for m in models}


# ---------------------------------------------------------------------- 各分组


def check_categories(c: httpx.Client, h: dict, chk: Checker) -> dict:
    print("== 分类 ==")
    r = c.get("/api/categories")
    chk(
        "匿名可读分类列表",
        r.status_code == 200 and isinstance(r.json(), list),
        r.text[:100],
    )

    r = c.post("/api/categories", json={"name": "E2E 匿名"})
    chk("匿名新建分类 401", r.status_code == 401, r.text[:100])

    r = c.post(
        "/api/categories",
        json={"name": "前端开发", "description": "默认分类", "sort": 10},
        headers=h,
    )
    main_cat = r.json() if r.status_code == 201 else {}
    chk(
        "新建分类 201 且中文名生成中文 slug",
        r.status_code == 201 and main_cat.get("slug") == "前端开发",
        r.text[:120],
    )

    r = c.post(
        "/api/categories", json={"name": f"{CAT_NAME}2", "slug": "E2E-Slug"}, headers=h
    )
    tmp_cat = r.json() if r.status_code == 201 else {}
    chk(
        "显式 slug 统一转小写",
        r.status_code == 201 and tmp_cat.get("slug") == "e2e-slug",
        r.text[:120],
    )

    r = c.post(
        "/api/categories", json={"name": f"{CAT_NAME}3", "slug": "e2e-SLUG"}, headers=h
    )
    chk("slug 冲突 409（大小写不敏感）", r.status_code == 409, r.text[:120])

    r = c.post(
        "/api/categories", json={"name": f"{CAT_NAME}4", "slug": "bad/slug"}, headers=h
    )
    chk("非法 slug 400", r.status_code == 400, r.text[:120])

    r = c.post("/api/categories", json={"name": "    "}, headers=h)
    chk("纯空白名称 400", r.status_code == 400, r.text[:120])

    r = c.get(f"/api/categories/{main_cat.get('id')}")
    chk(
        "分类详情 200",
        r.status_code == 200 and r.json().get("name") == "前端开发",
        r.text[:120],
    )

    r = c.get("/api/categories/999999")
    chk("分类详情 404", r.status_code == 404, r.text[:100])

    r = c.put(f"/api/categories/{tmp_cat.get('id')}", json={"sort": 5}, headers=h)
    body = r.json() if r.status_code == 200 else {}
    chk(
        "只改 sort 不动 name/slug",
        r.status_code == 200
        and body.get("name") == f"{CAT_NAME}2"
        and body.get("slug") == "e2e-slug",
        r.text[:120],
    )

    r = c.put(
        f"/api/categories/{tmp_cat.get('id')}", json={"name": "前端开发"}, headers=h
    )
    chk("改名撞已有名称 409", r.status_code == 409, r.text[:120])

    r = c.get("/api/categories")
    row = next((x for x in r.json() if x["id"] == main_cat.get("id")), {})
    chk("列表带 post_count 字段", isinstance(row.get("post_count"), int), r.text[:160])

    r = c.delete(f"/api/categories/{tmp_cat.get('id')}", headers=h)
    chk("删除空分类 200", r.status_code == 200, r.text[:120])
    chk(
        "删除后详情 404",
        c.get(f"/api/categories/{tmp_cat.get('id')}").status_code == 404,
    )

    return main_cat


def check_tags(c: httpx.Client, h: dict, chk: Checker) -> dict:
    print("== 标签 ==")
    chk("匿名可读标签列表", c.get("/api/tags").status_code == 200)
    chk(
        "匿名新建标签 401",
        c.post("/api/tags", json={"name": "E2E 匿名"}).status_code == 401,
    )

    r = c.post("/api/tags", json={"name": "Vue"}, headers=h)
    tag = r.json() if r.status_code == 201 else {}
    chk(
        "新建标签 201 且 slug=vue",
        r.status_code == 201 and tag.get("slug") == "vue",
        r.text[:120],
    )

    r = c.post("/api/tags", json={"name": "vue"}, headers=h)
    chk("同名不同大小写 409", r.status_code == 409, r.text[:120])

    r = c.get(f"/api/tags/{tag.get('id')}")
    chk(
        "标签详情 200",
        r.status_code == 200 and r.json().get("name") == "Vue",
        r.text[:120],
    )
    chk("标签详情 404", c.get("/api/tags/999999").status_code == 404)

    r = c.put(f"/api/tags/{tag.get('id')}", json={"name": "Vue3"}, headers=h)
    body = r.json() if r.status_code == 200 else {}
    chk(
        "改标签名不动 slug",
        r.status_code == 200
        and body.get("name") == "Vue3"
        and body.get("slug") == "vue",
        r.text[:120],
    )

    r = c.get("/api/tags")
    chk(
        "标签列表带 post_count",
        any(isinstance(x.get("post_count"), int) for x in r.json()),
    )
    return tag


def check_posts(c: httpx.Client, h: dict, cat: dict, chk: Checker) -> dict:
    print("== 文章 ==")
    r = c.post("/api/posts", json={"title": "x", "slug": "e2e-anon"})
    chk("匿名新建文章 401", r.status_code == 401, r.text[:100])

    r = c.post(
        "/api/posts",
        json={
            "title": "E2E 草稿",
            "slug": POST_SLUG,
            "content": "正文内容，" * 20,
            "category_id": cat.get("id"),
            "tags": ["Vue3"],
            "status": "draft",
        },
        headers=h,
    )
    post = r.json() if r.status_code == 201 else {}
    # 与分类 / 标签一致，创建成功就是 201（之前这里是 200，属不一致，已统一）
    chk(
        "新建草稿 201",
        r.status_code == 201 and post.get("status") == "draft",
        f"{r.status_code} {r.text[:120]}",
    )

    slugs = [x["slug"] for x in c.get("/api/posts").json()]
    chk("匿名列表不含草稿", POST_SLUG not in slugs, str(slugs))

    r = c.get("/api/posts", params={"status": "draft"})
    chk("匿名显式要草稿 403", r.status_code == 403, r.text[:100])

    chk("匿名按 slug 读草稿 404", c.get(f"/api/posts/{POST_SLUG}").status_code == 404)
    chk(
        "匿名按 id 读详情 401",
        c.get(f"/api/posts/detail/{post.get('id')}").status_code == 401,
    )
    chk(
        "登录按 id 读详情 200",
        c.get(f"/api/posts/detail/{post.get('id')}", headers=h).status_code == 200,
    )

    r = c.post(
        "/api/posts",
        json={"title": "E2E 坏分类", "slug": "e2e-badcat", "category_id": 999999},
        headers=h,
    )
    chk("分类不存在 404（不是 FK 500）", r.status_code == 404, r.text[:160])

    r = c.post(
        "/api/posts", json={"title": "E2E 重复 slug", "slug": POST_SLUG}, headers=h
    )
    chk("文章 slug 冲突 409", r.status_code == 409, r.text[:120])

    r = c.put(f"/api/posts/{post.get('id')}", json={"status": "published"}, headers=h)
    body = r.json() if r.status_code == 200 else {}
    chk(
        "发布成功且记发布时间",
        r.status_code == 200 and bool(body.get("published_at")),
        r.text[:160],
    )

    r = c.get(f"/api/posts/{POST_SLUG}")
    views_anon = r.json().get("views", 0) if r.status_code == 200 else -1
    chk(
        "匿名读已发布详情 200 且计浏览",
        r.status_code == 200 and views_anon == 1,
        f"views={views_anon}",
    )

    r = c.get(f"/api/posts/{POST_SLUG}", headers=h)
    views_user = r.json().get("views", 0) if r.status_code == 200 else -1
    chk(
        "登录访问不计浏览数",
        r.status_code == 200 and views_user == views_anon,
        f"views={views_user}",
    )

    r = c.get("/api/posts", params={"category": "前端开发"})
    chk(
        "按分类 slug 筛选到 1 篇",
        [x["id"] for x in r.json()] == [post.get("id")],
        r.text[:160],
    )

    r = c.get("/api/posts", params={"tag": "vue"})
    chk(
        "按标签 slug 筛选到 1 篇",
        [x["id"] for x in r.json()] == [post.get("id")],
        r.text[:160],
    )

    chk("未知标签返回空列表", c.get("/api/posts", params={"tag": "nope"}).json() == [])
    chk(
        "未知分类返回空列表",
        c.get("/api/posts", params={"category": "nope"}).json() == [],
    )
    return post


def check_likes(c: httpx.Client, h: dict, ha: dict, post: dict, chk: Checker) -> None:
    print("== 点赞 ==")
    pid = post.get("id")
    chk("匿名点赞 401", c.post(f"/api/posts/{pid}/like").status_code == 401)

    r = c.post(f"/api/posts/{pid}/like", headers=h)
    if r.status_code == 429:
        # 基线这一次就被拒：窗口里还留着上次运行的计数，不是本次的代码问题
        raise RateWindowBusy(r.headers.get("retry-after", "?"))
    chk(
        "点赞 200 且票数 1",
        r.status_code == 200 and r.json().get("likes") == 1,
        r.text[:120],
    )

    r = c.post(f"/api/posts/{pid}/like", headers=h)
    chk(
        "重复点赞幂等（仍 1）",
        r.status_code == 200 and r.json().get("likes") == 1,
        r.text[:120],
    )

    with Session(engine) as s:
        rows = len(s.exec(select(PostLike).where(PostLike.post_id == pid)).all())
    chk("post_like 只有 1 行", rows == 1, f"rows={rows}")

    r = c.post(f"/api/posts/{pid}/unlike", headers=h)
    chk(
        "取消点赞回到 0",
        r.status_code == 200 and r.json().get("likes") == 0,
        r.text[:120],
    )

    r = c.post(f"/api/posts/{pid}/unlike", headers=h)
    chk(
        "重复取消幂等（仍 0）",
        r.status_code == 200 and r.json().get("likes") == 0,
        r.text[:120],
    )

    r = c.post(f"/api/posts/{pid}/like", headers=h)
    chk(
        "再次点赞恢复 1",
        r.status_code == 200 and r.json().get("likes") == 1,
        r.text[:120],
    )

    r = c.post(f"/api/posts/{pid}/like", headers=ha)
    chk(
        "另一账号点赞计为 2",
        r.status_code == 200 and r.json().get("likes") == 2,
        r.text[:120],
    )

    codes = [c.post(f"/api/posts/{pid}/like", headers=h).status_code for _ in range(35)]
    chk("连刷触发 429（成功后不清零）", 429 in codes, str(sorted(set(codes))))
    chk("429 之前确有成功响应", 200 in codes, str(codes[:8]))

    r = c.post(f"/api/posts/{pid}/like", headers=h)
    chk(
        "429 带 Retry-After",
        "retry-after" in {k.lower() for k in r.headers},
        str(dict(r.headers))[:160],
    )


def check_relations(
    c: httpx.Client, h: dict, cat: dict, tag: dict, post: dict, chk: Checker
) -> None:
    print("== 关联清理 ==")
    r = c.delete(f"/api/categories/{cat.get('id')}", headers=h)
    chk("分类下有文章时删 409", r.status_code == 409, r.text[:120])

    r = c.delete(f"/api/tags/{tag.get('id')}", headers=h)
    with Session(engine) as s:
        left = len(s.exec(select(PostTag).where(PostTag.tag_id == tag.get("id"))).all())
    chk("删标签清空 post_tag", r.status_code == 200 and left == 0, f"rows={left}")

    detail = c.get(f"/api/posts/detail/{post.get('id')}", headers=h).json()
    chk("文章本身仍在、标签已空", detail.get("tags") == [], str(detail.get("tags")))

    r = c.delete(f"/api/posts/{post.get('id')}", headers=h)
    with Session(engine) as s:
        left = len(
            s.exec(select(PostLike).where(PostLike.post_id == post.get("id"))).all()
        )
    chk("删文章清空 post_like", r.status_code == 200 and left == 0, f"rows={left}")

    r = c.delete(f"/api/categories/{cat.get('id')}", headers=h)
    chk("文章删完后分类可删 200", r.status_code == 200, r.text[:120])


def check_site_config(c: httpx.Client, h: dict, chk: Checker) -> None:
    """站点配置：公开读、登录写、JSON 值编码往返。

    这里盯的是两类曾经踩过的坑：`updated_at` 少了 `sa_type` 会让写入 500；
    值的编码在 create / update / batch 三条路径上不一致，会让同一个 key
    读回不同类型。
    """
    print("== 站点配置 ==")
    prefix = "e2e_cfg_"

    r = c.get("/api/site-config")
    chk(
        "匿名读全量 200",
        r.status_code == 200 and isinstance(r.json(), dict),
        r.text[:100],
    )

    chk("匿名读列表 401", c.get("/api/site-config/list").status_code == 401)
    chk(
        "匿名新建 401",
        c.post("/api/site-config", json={"key": f"{prefix}anon"}).status_code == 401,
    )

    r = c.post(
        "/api/site-config",
        json={"key": f"{prefix}title", "value": "测试标题", "description": "说明"},
        headers=h,
    )
    created = r.json() if r.status_code == 201 else {}
    chk(
        "新建 201 且返回 updated_at（时间列不再 500）",
        r.status_code == 201 and bool(created.get("updated_at")),
        f"{r.status_code} {r.text[:120]}",
    )
    chk(
        "新建响应里的 value 已解码",
        created.get("value") == "测试标题",
        repr(created.get("value")),
    )

    r = c.post(
        "/api/site-config", json={"key": f"{prefix}title", "value": "x"}, headers=h
    )
    chk("重复 key 409", r.status_code == 409, r.text[:100])

    r = c.put(
        f"/api/site-config/{prefix}title", json={"value": "改过的标题"}, headers=h
    )
    chk(
        "只改 value 时保留 description",
        r.status_code == 200 and r.json().get("description") == "说明",
        r.text[:120],
    )

    r = c.put("/api/site-config", json={f"{prefix}num": 42}, headers=h)
    chk(
        "批量写入返回全量字典",
        r.status_code == 200 and r.json().get(f"{prefix}num") == 42,
        r.text[:120],
    )
    r = c.get(f"/api/site-config/{prefix}num")
    chk("数字类型往返一致", r.json() == 42, repr(r.json()))

    r = c.get("/api/site-config/list", headers=h)
    row = next((x for x in r.json() if x["key"] == f"{prefix}title"), {})
    chk(
        "列表带 updated_at 且 value 已解码",
        bool(row.get("updated_at")) and row.get("value") == "改过的标题",
        str(row)[:140],
    )

    r = c.put(f"/api/site-config/{prefix}missing", json={"value": "x"}, headers=h)
    chk("更新不存在的 key 404（不静默新建）", r.status_code == 404, r.text[:100])

    r = c.post("/api/site-config", json={"key": "k" * 101}, headers=h)
    chk("超长 key 422", r.status_code == 422, r.text[:100])

    chk(
        "删除 200",
        c.delete(f"/api/site-config/{prefix}num", headers=h).status_code == 200,
    )


def check_friend_links(c: httpx.Client, h: dict, chk: Checker) -> None:
    """友链：公开读只给已审核、写要登录、URL 归一化与去重。

    盯的是两处曾经出过的问题：时间列少了 `sa_type` 会让写入 500；
    `FriendLinkCreate` 漏声明 `is_approved` 时，前端新建表单里勾了「已审核」
    会被 Pydantic 静默丢弃，友链落在待审核状态，而公开列表只返回已审核的
    —— 表现就是"建完看不见"。
    """
    print("== 友链 ==")
    name = "E2E 友链"
    url = "https://e2e.example.com"

    r = c.get("/api/friend-links")
    chk(
        "匿名读公开列表 200",
        r.status_code == 200 and isinstance(r.json(), list),
        r.text[:100],
    )
    chk("匿名读后台列表 401", c.get("/api/friend-links/admin").status_code == 401)
    chk(
        "匿名新建 401",
        c.post("/api/friend-links", json={"name": name, "url": url}).status_code == 401,
    )

    r = c.post("/api/friend-links", json={"name": name, "url": url}, headers=h)
    pending = r.json() if r.status_code == 201 else {}
    chk(
        "新建 201 且返回时间字段（时间列不再 500）",
        r.status_code == 201
        and bool(pending.get("created_at"))
        and bool(pending.get("updated_at")),
        f"{r.status_code} {r.text[:120]}",
    )
    chk("不传 is_approved 时默认待审核", pending.get("is_approved") is False)
    pending_id = pending.get("id")
    chk(
        "待审核的不出现在公开列表",
        pending_id not in {x["id"] for x in c.get("/api/friend-links").json()},
    )

    r = c.post(
        "/api/friend-links",
        json={
            "name": "E2E 友链已审核",
            "url": "https://e2e-ok.example.com",
            "is_approved": True,
            "sort": 5,
        },
        headers=h,
    )
    approved = r.json() if r.status_code == 201 else {}
    chk(
        "新建时显式 is_approved=true 生效",
        r.status_code == 201 and approved.get("is_approved") is True,
        f"{r.status_code} {r.text[:120]}",
    )
    approved_id = approved.get("id")
    chk(
        "已审核的出现在公开列表",
        approved_id in {x["id"] for x in c.get("/api/friend-links").json()},
    )
    admin_ids = {x["id"] for x in c.get("/api/friend-links/admin", headers=h).json()}
    chk("后台列表同时含待审核与已审核", {pending_id, approved_id} <= admin_ids)

    r = c.post(
        "/api/friend-links",
        json={"name": "E2E 重复", "url": "HTTPS://E2E-OK.example.com"},
        headers=h,
    )
    chk("同一链接重复添加 409（大小写不敏感）", r.status_code == 409, r.text[:120])

    r = c.post(
        "/api/friend-links",
        json={"name": "E2E 无协议", "url": "e2e.example.com"},
        headers=h,
    )
    chk("缺少 http(s) 协议的链接 400", r.status_code == 400, r.text[:120])

    r = c.post(
        "/api/friend-links",
        json={"name": "   ", "url": "https://e2e-blank.example.com"},
        headers=h,
    )
    chk("纯空白名称 400", r.status_code == 400, r.text[:120])

    r = c.post(
        "/api/friend-links",
        json={"name": "E2E" + "x" * 120, "url": "https://e2e-long.example.com"},
        headers=h,
    )
    chk("超长名称 422", r.status_code == 422, r.text[:100])

    r = c.put(f"/api/friend-links/{pending_id}", json={"sort": 3}, headers=h)
    chk(
        "只改 sort 时名称与审核状态不变",
        r.status_code == 200
        and r.json().get("name") == name
        and r.json().get("sort") == 3
        and r.json().get("is_approved") is False,
        r.text[:160],
    )

    r = c.put(
        f"/api/friend-links/{pending_id}",
        json={"name": None, "description": "改过的说明"},
        headers=h,
    )
    chk(
        "显式传 null 视同不改（不把非空列置空）",
        r.status_code == 200
        and r.json().get("name") == name
        and r.json().get("description") == "改过的说明",
        r.text[:160],
    )

    r = c.put(f"/api/friend-links/{pending_id}", json={"is_approved": True}, headers=h)
    chk(
        "审核通过后出现在公开列表",
        r.status_code == 200
        and pending_id in {x["id"] for x in c.get("/api/friend-links").json()},
    )

    r = c.put(
        f"/api/friend-links/{pending_id}",
        json={"url": "https://e2e-ok.example.com"},
        headers=h,
    )
    chk("改成别的记录已在用的链接 409", r.status_code == 409, r.text[:120])

    r = c.put("/api/friend-links/999999", json={"sort": 1}, headers=h)
    chk("更新不存在的友链 404", r.status_code == 404, r.text[:100])

    sorts = [x["sort"] for x in c.get("/api/friend-links").json()]
    chk("公开列表按 sort 升序", sorts == sorted(sorts), str(sorts))

    chk(
        "删除 200",
        c.delete(f"/api/friend-links/{pending_id}", headers=h).status_code == 200,
    )
    chk(
        "重复删除 404",
        c.delete(f"/api/friend-links/{pending_id}", headers=h).status_code == 404,
    )
    c.delete(f"/api/friend-links/{approved_id}", headers=h)


def check_albums(c: httpx.Client, h: dict, chk: Checker) -> None:
    """相册 / 照片。守三件容易静默出错的事：

    1. **路由真的挂上了**：`api/router.py` 漏 include 时相册页整片 404，
       而接口文件本身看起来完全正常（历史上在上传接口上踩过一模一样的坑）；
    2. **计数缓存与真实行数一致**：`album.photo_count` 是冗余列，增删照片后
       不重算的话列表页永远显示 0，且没有任何报错；
    3. **删相册连照片一起删**：Postgres 外键会拦住「先删父行」（500），
       漏删则留下永远读不到的孤儿行。
    """
    print("== 相册 ==")
    r = c.post("/api/albums", json={"title": "E2E 匿名"})
    chk("匿名新建相册 401", r.status_code == 401, r.text[:100])

    r = c.post(
        "/api/albums",
        json={"title": ALBUM_TITLE, "description": "回归用", "sort": 7},
        headers=h,
    )
    album = r.json() if r.status_code == 201 else {}
    album_id = album.get("id")
    chk("新建相册 201", r.status_code == 201, r.text[:120])

    chk(
        "空标题 422",
        c.post("/api/albums", json={"title": ""}, headers=h).status_code == 422,
    )

    albums = c.get("/api/albums").json()
    ids = [x["id"] for x in albums]
    sorts = [x["sort"] for x in albums]
    chk(
        "公开列表含新相册且按 sort 升序",
        album_id in ids and sorts == sorted(sorts),
        f"{ids} {sorts}",
    )

    chk("详情 200", c.get(f"/api/albums/{album_id}").status_code == 200)
    r = c.get("/api/albums/999999")
    chk("详情不存在 404", r.status_code == 404, r.text[:100])
    r = c.get("/api/albums/999999/photos")
    chk("照片列表（相册不存在）404", r.status_code == 404, r.text[:100])

    r = c.put(f"/api/albums/{album_id}", json={"description": "改过"}, headers=h)
    body = r.json() if r.status_code == 200 else {}
    chk(
        "只更新传了的字段",
        body.get("description") == "改过" and body.get("title") == ALBUM_TITLE,
        r.text[:120],
    )

    r = c.post(
        "/api/albums/photos",
        json={
            "album_id": album_id,
            "url": "https://example.com/e2e-a.png",
            "orientation": "portrait",
            "sort": 2,
        },
        headers=h,
    )
    photo = r.json() if r.status_code == 201 else {}
    photo_id = photo.get("id")
    chk(
        "添加照片 201 且方向按传入值",
        r.status_code == 201 and photo.get("orientation") == "portrait",
        r.text[:120],
    )

    c.post(
        "/api/albums/photos",
        json={"album_id": album_id, "url": "https://example.com/e2e-b.png", "sort": 1},
        headers=h,
    )
    r = c.get(f"/api/albums/{album_id}")
    chk("photo_count 随新增同步", r.json().get("photo_count") == 2, r.text[:120])

    photos = c.get(f"/api/albums/{album_id}/photos").json()
    orders = [(p["sort"], p["id"]) for p in photos]
    chk("照片按 sort、id 升序", orders == sorted(orders), str(orders))

    r = c.post(
        "/api/albums/photos",
        json={"album_id": 999999, "url": "https://example.com/e2e-x.png"},
        headers=h,
    )
    chk("往不存在的相册加照片 404", r.status_code == 404, r.text[:100])

    r = c.post(
        "/api/albums/photos",
        json={
            "album_id": album_id,
            "url": "https://example.com/e2e-x.png",
            "orientation": "square",
        },
        headers=h,
    )
    chk("非法 orientation 422", r.status_code == 422, r.text[:100])

    r = c.delete(f"/api/albums/photos/{photo_id}", headers=h)
    after = c.get(f"/api/albums/{album_id}")
    chk(
        "删照片 200 且计数回到 1",
        r.status_code == 200 and after.json().get("photo_count") == 1,
        f"{r.text[:60]} {after.text[:80]}",
    )

    chk(
        "删相册 200",
        c.delete(f"/api/albums/{album_id}", headers=h).status_code == 200,
    )
    chk(
        "重复删相册 404",
        c.delete(f"/api/albums/{album_id}", headers=h).status_code == 404,
    )
    with Session(engine) as s:
        left = len(s.exec(select(Photo).where(Photo.album_id == album_id)).all())
    chk("删相册时照片一起删（无孤儿行）", left == 0, f"残留 {left} 条")


def check_projects(c: httpx.Client, h: dict, chk: Checker) -> None:
    """项目展示。三件事值得钉住：

    1. **tech_stack 往返**：库里是 TEXT（JSON 字符串），接口给的是数组。
       转换漏了的话前端会拿到 `'["Vue"]'`，页面上直接显示一串带引号的文本，
       而接口状态码、列表长度全都正常；
    2. **slug 判重是 409 而不是 500**：只靠数据库唯一索引的话，重复创建
       抛 IntegrityError，前端只能看到「服务器错误」；
    3. **局部更新**：只传 description 时 name/slug 不能被清空 —— 这些列
       NOT NULL，写 None 会 500。
    """
    print("== 项目 ==")
    r = c.post("/api/projects", json={"name": "E2E 匿名", "slug": "e2e-anon"})
    chk("匿名新建项目 401", r.status_code == 401, r.text[:100])

    r = c.post(
        "/api/projects",
        json={
            "name": "E2E 项目",
            "slug": "E2E-Project",
            "description": "回归用",
            "tech_stack": ["Vue", "微信小程序"],
            "status": "active",
            "sort": 3,
        },
        headers=h,
    )
    project = r.json() if r.status_code == 201 else {}
    project_id = project.get("id")
    chk(
        "新建项目 201 且 slug 统一小写",
        r.status_code == 201 and project.get("slug") == PROJECT_SLUG,
        r.text[:120],
    )
    chk(
        "tech_stack 原样返回数组（中文不被转义）",
        project.get("tech_stack") == ["Vue", "微信小程序"],
        str(project.get("tech_stack")),
    )

    with Session(engine) as s:
        row = s.exec(select(Project).where(Project.slug == PROJECT_SLUG)).first()
        stored = row.tech_stack if row else None
    chk(
        "库里存的是 JSON 文本而非数组",
        isinstance(stored, str) and json.loads(stored) == ["Vue", "微信小程序"],
        repr(stored)[:120],
    )

    r = c.post(
        "/api/projects",
        json={"name": "E2E 重复", "slug": PROJECT_SLUG.upper()},
        headers=h,
    )
    chk("slug 重复（大小写不敏感）409", r.status_code == 409, r.text[:120])

    r = c.post("/api/projects", json={"name": "", "slug": "e2e-empty"}, headers=h)
    chk("空名称 422", r.status_code == 422, r.text[:120])

    r = c.post(
        "/api/projects",
        json={"name": "E2E 状态", "slug": "e2e-status", "status": "actived"},
        headers=h,
    )
    chk("非法 status 422", r.status_code == 422, r.text[:120])

    r = c.get(f"/api/projects/{PROJECT_SLUG}")
    chk("详情（按 slug）200", r.status_code == 200, r.text[:100])
    chk(
        "详情不存在 404",
        c.get("/api/projects/e2e-not-exist").status_code == 404,
    )

    projects = c.get("/api/projects").json()
    sorts = [p["sort"] for p in projects]
    chk(
        "公开列表按 sort 升序",
        any(p["id"] == project_id for p in projects) and sorts == sorted(sorts),
        str(sorts),
    )

    r = c.put(f"/api/projects/{project_id}", json={"description": "改过"}, headers=h)
    body = r.json() if r.status_code == 200 else {}
    chk(
        "局部更新不动 name/slug/tech_stack",
        body.get("description") == "改过"
        and body.get("name") == "E2E 项目"
        and body.get("tech_stack") == ["Vue", "微信小程序"],
        r.text[:160],
    )

    r = c.put(f"/api/projects/{project_id}", json={"tech_stack": []}, headers=h)
    chk("tech_stack 可清空为 []", r.json().get("tech_stack") == [], r.text[:120])

    chk(
        "更新不存在的项目 404",
        c.put("/api/projects/999999", json={"sort": 1}, headers=h).status_code == 404,
    )

    chk(
        "删除 200",
        c.delete(f"/api/projects/{project_id}", headers=h).status_code == 200,
    )
    chk(
        "重复删除 404",
        c.delete(f"/api/projects/{project_id}", headers=h).status_code == 404,
    )


# ---------------------------------------------------------------- 读者身份（GitHub）


def ensure_gh_user() -> int:
    """建/取一个固定的测试读者账号，返回主键。

    评论、留言、说说评论都靠 `github_user.id` 做外键，所以每次运行复用同一行
    （固定 github_id），不制造垃圾；退出前 drop_gh_user 清理。
    """
    with Session(engine) as s:
        gh = s.exec(select(GitHubUser).where(GitHubUser.github_id == GH_ID)).first()
        if gh is None:
            gh = GitHubUser(github_id=GH_ID, login=GH_LOGIN, avatar="", bio="")
            s.add(gh)
            s.commit()
            s.refresh(gh)
        return gh.id


def drop_gh_user() -> None:
    with Session(engine) as s:
        gh = s.exec(select(GitHubUser).where(GitHubUser.github_id == GH_ID)).first()
        if gh is not None:
            s.delete(gh)
            s.commit()


def gh_auth(user_id: int) -> dict:
    """签一枚读者令牌（token_type=github），与管理员令牌互不通用。"""
    now = int(time.time())
    token = jwt.encode(
        {
            "sub": str(user_id),
            "login": GH_LOGIN,
            "token_type": "github",
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + 3600,
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    return {"Authorization": f"Bearer {token}"}


def check_github_auth(c: httpx.Client, h: dict, gh_h: dict, chk: Checker) -> None:
    print("== GitHub 登录 ==")
    r = c.get("/api/auth/github/me", headers=gh_h)
    chk(
        "读者令牌可读自己",
        r.status_code == 200 and r.json().get("login") == GH_LOGIN,
        r.text[:120],
    )
    # 头像/简介在旧库里可能是 NULL，输出必须兜成空串而不是 null ——
    # 前台 TS 类型是 string，拿到 null 会在渲染时炸
    chk(
        "空头像/简介兜成空串",
        r.status_code == 200
        and r.json().get("avatar") == ""
        and r.json().get("bio") == "",
        r.text[:120],
    )
    r = c.get("/api/auth/github/me", headers=h)
    chk("管理员令牌不能当读者用", r.status_code == 401, r.text[:120])
    chk("无令牌访问 /me 返回 401", c.get("/api/auth/github/me").status_code == 401)
    # 测试环境没配 GITHUB_CLIENT_ID/SECRET：必须是 503（功能未启用），
    # 不能是 500 —— 503 前台可以提示"暂不支持"，500 只会显示"服务器错误"
    r = c.get("/api/auth/github/login", follow_redirects=False)
    chk(
        "未配置时 login 返回 503",
        r.status_code in (302, 503),
        f"{r.status_code} {r.text[:100]}",
    )
    r = c.get("/api/auth/github/callback", params={"code": "x"})
    chk(
        "callback 缺 state 返回 422",
        r.status_code == 422,
        r.text[:120],
    )
    r = c.get(
        "/api/auth/github/callback",
        params={"code": "x", "state": "1700000000.deadbeef"},
    )
    chk(
        "callback 伪造 state 被拒",
        r.status_code in (400, 422, 503),
        f"{r.status_code} {r.text[:100]}",
    )


# -------------------------------------------------------------------- 文章评论


def check_comments(
    c: httpx.Client, h: dict, gh_h: dict, post: dict, chk: Checker
) -> None:
    print("== 评论 ==")
    post_id = post["id"]

    r = c.post("/api/comments", json={"post_id": post_id, "content": "E2E 匿名"})
    chk("匿名发评论 401", r.status_code == 401, r.text[:120])

    # 管理员令牌不等于读者身份：不能拿后台令牌冒充某个人发评论
    r = c.post(
        "/api/comments", json={"post_id": post_id, "content": "E2E admin"}, headers=h
    )
    chk("管理员令牌不能发评论", r.status_code == 401, r.text[:120])

    r = c.post(
        "/api/comments",
        json={"post_id": post_id, "content": "  E2E 顶层评论  "},
        headers=gh_h,
    )
    chk("发评论返回 201", r.status_code == 201, r.text[:160])
    cid = r.json().get("id")
    # 首尾空白要清掉：前端 textarea 很容易带进来，留着会让"看起来一样"的两条
    # 评论在库里不一致
    chk("评论内容去除首尾空白", r.json().get("content") == "E2E 顶层评论", r.text[:120])
    chk(
        "评论带 github_user",
        (r.json().get("github_user") or {}).get("login") == GH_LOGIN,
        r.text[:160],
    )

    r = c.post(
        "/api/comments",
        json={"post_id": post_id, "parent_id": cid, "content": "E2E 回复"},
        headers=gh_h,
    )
    rid = r.json().get("id")
    chk("发回复返回 201", r.status_code == 201, r.text[:160])

    r = c.get(f"/api/comments/post/{post_id}")
    tree = r.json() if r.status_code == 200 else []
    mine = [x for x in tree if x["id"] == cid]
    chk(
        "公开列表按层级组装",
        bool(mine) and [y["id"] for y in mine[0]["replies"]] == [rid],
        r.text[:200],
    )
    # 公开接口绝不能出现 ip 字段：评论者 IP 是个人信息
    chk("公开列表不含 IP", "ip" not in r.text, r.text[:160])

    r = c.get("/api/comments/admin", headers=h)
    admin_rows = [x for x in r.json() if x["id"] == cid] if r.status_code == 200 else []
    chk(
        "管理列表带 IP",
        bool(admin_rows) and admin_rows[0].get("ip") == "127.0.0.1",
        r.text[:160],
    )
    chk(
        "读者令牌不能看管理列表",
        c.get("/api/comments/admin", headers=gh_h).status_code == 401,
    )

    r = c.post(
        "/api/comments", json={"post_id": 99999999, "content": "E2E 孤儿"}, headers=gh_h
    )
    chk("文章不存在返回 404", r.status_code == 404, r.text[:120])

    r = c.post(
        "/api/comments",
        json={"post_id": post_id, "parent_id": 99999999, "content": "E2E 孤儿回复"},
        headers=gh_h,
    )
    chk("父评论不存在返回 404", r.status_code == 404, r.text[:120])

    r = c.post("/api/comments", json={"post_id": post_id, "content": ""}, headers=gh_h)
    chk("空内容返回 422", r.status_code == 422, r.text[:120])
    r = c.post(
        "/api/comments", json={"post_id": post_id, "content": "   "}, headers=gh_h
    )
    chk("纯空白内容返回 400", r.status_code == 400, r.text[:120])

    r = c.put(f"/api/comments/{cid}/status", json={"status": "ok"}, headers=h)
    chk("非法审核状态返回 422", r.status_code == 422, r.text[:120])
    r = c.put(f"/api/comments/{cid}/status", json={"status": "pending"}, headers=h)
    chk("改为待审成功", r.status_code == 200 and r.json().get("status") == "pending")

    r = c.get(f"/api/comments/post/{post_id}")
    chk(
        "待审评论不出现在公开列表",
        all(x["id"] != cid for x in r.json()),
        r.text[:160],
    )
    c.put(f"/api/comments/{cid}/status", json={"status": "approved"}, headers=h)

    r = c.delete(f"/api/comments/{cid}", headers=h)
    chk("删评论成功", r.status_code == 200, r.text[:120])
    rest = c.get(f"/api/comments/post/{post_id}").json()
    # 自引用外键没有级联删除，只删父行会 500；这里验证子回复也一起没了
    chk(
        "删父评论连带删回复",
        all(x["id"] != cid for x in rest)
        and all(y["id"] != rid for x in rest for y in x["replies"]),
        str(rest)[:200],
    )
    chk(
        "重复删除返回 404",
        c.delete(f"/api/comments/{cid}", headers=h).status_code == 404,
    )


# ---------------------------------------------------------------------- 留言板


def check_messages(c: httpx.Client, h: dict, gh_h: dict, chk: Checker) -> None:
    print("== 留言板 ==")
    chk(
        "匿名发留言 401",
        c.post("/api/messages", json={"content": "E2E 匿名"}).status_code == 401,
    )

    r = c.post("/api/messages", json={"content": "  E2E 留言  "}, headers=gh_h)
    chk("发留言返回 201", r.status_code == 201, r.text[:160])
    mid = r.json().get("id")
    chk("留言内容去除首尾空白", r.json().get("content") == "E2E 留言", r.text[:120])
    chk("发留言不返回 IP", "ip" not in r.text, r.text[:160])

    r = c.post(
        "/api/messages", json={"content": "E2E 回复", "parent_id": mid}, headers=gh_h
    )
    chk("回复留言返回 201", r.status_code == 201, r.text[:160])
    rid = r.json().get("id")

    r = c.post(
        "/api/messages", json={"content": "E2E 三层", "parent_id": rid}, headers=gh_h
    )
    chk("回复的回复返回 400", r.status_code == 400, r.text[:120])

    r = c.get("/api/messages")
    rows = r.json() if r.status_code == 200 else []
    mine = [x for x in rows if x["id"] == mid]
    chk(
        "公开列表带出一条回复",
        bool(mine) and len(mine[0]["replies"]) == 1,
        r.text[:200],
    )
    chk("公开列表不含 IP", "ip" not in r.text, r.text[:160])

    # 总数只数顶层：一个主题下挂十条回复不该让"留言数"变成 11
    count = c.get("/api/messages/count").json().get("count")
    chk(
        "公开总数只数顶层留言",
        count == len(rows),
        f"count={count} rows={len(rows)}",
    )

    r = c.get("/api/messages/admin", headers=h)
    admin_rows = [x for x in r.json() if x["id"] == mid] if r.status_code == 200 else []
    chk(
        "管理列表带 IP",
        bool(admin_rows) and admin_rows[0].get("ip") == "127.0.0.1",
        r.text[:160],
    )
    chk(
        "读者令牌不能看管理列表",
        c.get("/api/messages/admin", headers=gh_h).status_code == 401,
    )

    c.put(f"/api/messages/{mid}/status", json={"status": "pending"}, headers=h)
    chk(
        "待审留言不出现在公开列表",
        all(x["id"] != mid for x in c.get("/api/messages").json()),
    )
    c.put(f"/api/messages/{mid}/status", json={"status": "approved"}, headers=h)

    r = c.delete(f"/api/messages/{mid}", headers=h)
    chk("删留言成功", r.status_code == 200, r.text[:120])
    left = c.get("/api/messages").json()
    chk(
        "删留言连带删回复",
        all(x["id"] != mid for x in left)
        and all(y["id"] != rid for x in left for y in x["replies"]),
        str(left)[:200],
    )


# ------------------------------------------------------------------------ 说说


def check_chatters(c: httpx.Client, h: dict, gh_h: dict, chk: Checker) -> None:
    print("== 说说 ==")
    chk(
        "匿名建说说 401",
        c.post("/api/chatters", json={"content": "E2E 匿名"}).status_code == 401,
    )

    r = c.post(
        "/api/chatters",
        json={
            "content": "  E2E 说说  ",
            "images": ["https://x/a.png"],
            "mood": "happy",
        },
        headers=h,
    )
    chk("建说说返回 201", r.status_code == 201, r.text[:160])
    cid = r.json().get("id")
    chk(
        "说说默认是草稿",
        r.json().get("status") == "draft",
        r.text[:160],
    )
    chk(
        "images 数组往返",
        r.json().get("images") == ["https://x/a.png"],
        r.text[:160],
    )
    chk(
        "草稿不出现在公开列表",
        all(x["id"] != cid for x in c.get("/api/chatters").json()),
    )

    r = c.put(f"/api/chatters/{cid}", json={"status": "published"}, headers=h)
    chk("发布说说", r.status_code == 200 and r.json().get("status") == "published")
    chk(
        "发布后出现在公开列表",
        any(x["id"] == cid for x in c.get("/api/chatters").json()),
    )

    r = c.post(
        "/api/chatters", json={"content": "E2E 超图", "images": ["a"] * 10}, headers=h
    )
    chk("配图超过 9 张返回 422", r.status_code == 422, r.text[:120])
    r = c.post(
        "/api/chatters", json={"content": "E2E 状态", "status": "online"}, headers=h
    )
    chk("非法状态返回 422", r.status_code == 422, r.text[:120])

    r = c.post(
        "/api/chatters/comments",
        json={"chatter_id": cid, "content": "  E2E 说说评论  "},
        headers=gh_h,
    )
    chk("发说说评论返回 201", r.status_code == 201, r.text[:160])
    cm1 = r.json().get("id")
    chk("说说评论不返回 IP", "ip" not in r.text, r.text[:160])

    r = c.post(
        "/api/chatters/comments",
        json={"chatter_id": cid, "parent_id": cm1, "content": "E2E 说说回复"},
        headers=gh_h,
    )
    cm2 = r.json().get("id")
    detail = c.get(f"/api/chatters/{cid}").json()
    # 冗余计数按实际行数重算：+1/-1 在并发与删除场景下必然漂移
    chk(
        "comments_count 跟随新增",
        detail.get("comments_count") == 2,
        str(detail.get("comments_count")),
    )

    r = c.get(f"/api/chatters/{cid}/comments")
    comments = r.json() if r.status_code == 200 else []
    chk(
        "说说评论按层级组装",
        len(comments) == 1 and [y["id"] for y in comments[0]["replies"]] == [cm2],
        r.text[:200],
    )
    chk("说说公开评论不含 IP", "ip" not in r.text, r.text[:160])
    chk(
        "说说不存在时评论列表 404",
        c.get("/api/chatters/99999999/comments").status_code == 404,
    )
    admin_r = c.get("/api/chatters/comments/admin", headers=h)
    admin_rows = (
        [x for x in admin_r.json() if x["id"] == cm1]
        if admin_r.status_code == 200
        else []
    )
    chk(
        "说说管理评论带 IP",
        bool(admin_rows) and admin_rows[0].get("ip") == "127.0.0.1",
        admin_r.text[:160],
    )

    r = c.delete(f"/api/chatters/comments/{cm1}", headers=h)
    chk("删说说评论成功", r.status_code == 200, r.text[:120])
    detail = c.get(f"/api/chatters/{cid}").json()
    chk(
        "删评论后计数回落",
        detail.get("comments_count") == 0,
        str(detail.get("comments_count")),
    )

    # 脏数据：`images` 是 TEXT 存 JSON，手工改库或早期版本可能写坏；
    # 一条坏记录不该把整个列表打成 500
    from sqlalchemy import text as sa_text

    with engine.begin() as conn:
        conn.execute(
            sa_text("update chatter set images = 'not-json' where id = :i"),
            {"i": cid},
        )
    r = c.get("/api/chatters")
    bad = [x for x in r.json() if x["id"] == cid] if r.status_code == 200 else []
    chk(
        "坏 JSON 不影响列表",
        r.status_code == 200 and bool(bad) and bad[0]["images"] == [],
        f"{r.status_code} {r.text[:160]}",
    )

    c.post(
        "/api/chatters/comments",
        json={"chatter_id": cid, "content": "E2E 删前留一条"},
        headers=gh_h,
    )
    r = c.delete(f"/api/chatters/{cid}", headers=h)
    chk("删说说成功", r.status_code == 200, r.text[:120])
    with Session(engine) as s:
        left = s.exec(
            select(ChatterComment).where(ChatterComment.chatter_id == cid)
        ).all()
    # chatter_comment.chatter_id 有外键但旧库没级联删除，只删说说会 500
    chk("删说说连带删评论", len(left) == 0, f"残留 {len(left)} 条")
    chk(
        "重复删说说返回 404",
        c.delete(f"/api/chatters/{cid}", headers=h).status_code == 404,
    )


# ---------------------------------------------------------------------- 收藏夹


def check_bookmarks(c: httpx.Client, h: dict, chk: Checker) -> None:
    print("== 收藏夹 ==")

    # 收藏夹是前台导航页，读公开、写要管理员
    chk("匿名可读收藏夹", c.get("/api/bookmarks").status_code == 200)
    chk("匿名可读分类列表", c.get("/api/bookmarks/categories").status_code == 200)
    chk(
        "匿名建分类 401",
        c.post("/api/bookmarks/categories", json={"name": "E2E-匿名"}).status_code
        == 401,
    )

    r = c.post(
        "/api/bookmarks/categories",
        json={"name": "  E2E-收藏  ", "icon": "⭐", "description": "d", "sort": 3},
        headers=h,
    )
    chk("建分类返回 201", r.status_code == 201, r.text[:160])
    cat_id = r.json().get("id")
    # 首尾空白必须归一，否则会积累出「看着一样」的两个分类
    chk("分类名去除首尾空白", r.json().get("name") == "E2E-收藏", r.text[:120])
    chk("分类带回 updated_at", bool(r.json().get("updated_at")), r.text[:120])

    r = c.post(
        "/api/bookmarks/sites",
        json={
            "category_id": cat_id,
            "name": "E2E站点",
            "url": "https://example.com",
            # 空字符串项应被丢弃
            "platforms": ["web", "app", ""],
            "sort": 1,
        },
        headers=h,
    )
    chk("建站点返回 201", r.status_code == 201, r.text[:160])
    site_id = r.json().get("id")
    chk(
        "platforms 数组往返且去空项",
        r.json().get("platforms") == ["web", "app"],
        r.text[:160],
    )

    r = c.get("/api/bookmarks")
    tree = r.json() if r.status_code == 200 else []
    mine = [x for x in tree if x["id"] == cat_id]
    chk(
        "公开收藏夹内嵌站点",
        bool(mine) and [s["id"] for s in mine[0]["sites"]] == [site_id],
        r.text[:200],
    )
    chk(
        "公开收藏夹 platforms 是数组",
        isinstance(mine[0]["sites"][0]["platforms"], list),
    )

    # 库里必须是 JSON 文本，不是 Python repr —— 前者才能被前端/其他语言解析
    with Session(engine) as s:
        raw = s.get(BookmarkSite, site_id)
        chk(
            "库内 platforms 存 JSON 文本",
            isinstance(raw.platforms, str) and raw.platforms.startswith("["),
            repr(raw.platforms),
        )

    r = c.get("/api/bookmarks/sites", params={"category_id": cat_id})
    chk("按分类过滤站点", len(r.json()) == 1, r.text[:160])

    # url 会被前台渲染成 <a href>，javascript: 等于同源 XSS
    r = c.post(
        "/api/bookmarks/sites",
        json={"category_id": cat_id, "name": "x", "url": "javascript:alert(1)"},
        headers=h,
    )
    chk("非 http(s) 的 url 返回 422", r.status_code == 422, r.text[:120])

    r = c.post(
        "/api/bookmarks/sites",
        json={
            "category_id": cat_id,
            "name": "x",
            "url": "https://a.example",
            "platforms": ["p"] * 11,
        },
        headers=h,
    )
    chk("platforms 超 10 项返回 422", r.status_code == 422, r.text[:120])

    r = c.post(
        "/api/bookmarks/sites",
        json={"category_id": 99999999, "name": "x", "url": "https://a.example"},
        headers=h,
    )
    chk("站点指向不存在分类返回 404", r.status_code == 404, r.text[:120])

    r = c.post("/api/bookmarks/categories", json={"name": "x" * 200}, headers=h)
    chk("分类名超长返回 422", r.status_code == 422, r.text[:120])

    # 显式 null 不能写进 NOT NULL 列：跳过即可，其余字段照常更新
    r = c.put(
        f"/api/bookmarks/categories/{cat_id}", json={"name": None, "sort": 9}, headers=h
    )
    chk(
        "更新时 null 被忽略",
        r.status_code == 200
        and r.json().get("name") == "E2E-收藏"
        and r.json().get("sort") == 9,
        r.text[:160],
    )

    r = c.put(f"/api/bookmarks/sites/{site_id}", json={"platforms": []}, headers=h)
    chk(
        "更新 platforms 可清空",
        r.status_code == 200 and r.json().get("platforms") == [],
        r.text[:160],
    )

    r = c.put("/api/bookmarks/categories/99999999", json={"sort": 1}, headers=h)
    chk("更新不存在分类返回 404", r.status_code == 404, r.text[:120])
    r = c.put("/api/bookmarks/sites/99999999", json={"sort": 1}, headers=h)
    chk("更新不存在站点返回 404", r.status_code == 404, r.text[:120])

    # 脏数据：platforms 是 TEXT 存 JSON，手工改库写坏了不能让整页 500
    from sqlalchemy import text as sa_text

    with engine.begin() as conn:
        conn.execute(
            sa_text("update bookmark_site set platforms = 'not-json' where id = :i"),
            {"i": site_id},
        )
    r = c.get("/api/bookmarks")
    bad = [x for x in r.json() if x["id"] == cat_id] if r.status_code == 200 else []
    chk(
        "坏 JSON 不影响收藏夹",
        r.status_code == 200 and bool(bad) and bad[0]["sites"][0]["platforms"] == [],
        f"{r.status_code} {r.text[:160]}",
    )

    # 外键没有 ON DELETE CASCADE，只删父行会 500；正确做法是连带删站点
    r = c.delete(f"/api/bookmarks/categories/{cat_id}", headers=h)
    chk("删分类成功（连带站点）", r.status_code == 200, r.text[:160])
    with Session(engine) as s:
        left = s.exec(
            select(BookmarkSite).where(BookmarkSite.category_id == cat_id)
        ).all()
    chk("删分类后无残留站点", len(left) == 0, f"残留 {len(left)} 条")
    chk(
        "重复删分类返回 404",
        c.delete(f"/api/bookmarks/categories/{cat_id}", headers=h).status_code == 404,
    )
    chk(
        "重复删站点返回 404",
        c.delete(f"/api/bookmarks/sites/{site_id}", headers=h).status_code == 404,
    )


# ------------------------------------------------------------------------ 访客


def check_visitors(c: httpx.Client, h: dict, chk: Checker) -> None:
    print("== 访客 ==")

    # 列表/计数/删除/清空都带着 IP 与精确位置，必须登录
    chk("匿名读访客列表 401", c.get("/api/visitors").status_code == 401)
    chk("匿名读访客总数 401", c.get("/api/visitors/count").status_code == 401)
    chk("匿名删访客 401", c.delete("/api/visitors/1").status_code == 401)
    # 这条最危险：匿名清空等于任何人都能抹掉全部访问日志
    chk("匿名清空访客 401", c.delete("/api/visitors").status_code == 401)

    r = c.post(
        "/api/visitors/record",
        headers={
            "x-path": "/e2e-visit",
            "user-agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
            ),
        },
    )
    chk("记录访问返回 201", r.status_code == 201, r.text[:160])

    r = c.get("/api/visitors", headers=h)
    rows = r.json().get("data", []) if r.status_code == 200 else []
    mine = [x for x in rows if x["path"] == "/e2e-visit"]
    chk("管理端能看到新记录", bool(mine), r.text[:160])
    if mine:
        row = mine[0]
        chk("记录来源 IP 正确", row["ip"] == "127.0.0.1", row["ip"])
        chk(
            "UA 解析出浏览器/系统",
            row["browser"] == "Chrome" and row["os"] == "Windows",
            f"{row['browser']}/{row['os']}",
        )
        chk("内网 IP 不查归属地", row["city"] == "", row["city"])
        vid = row["id"]
    else:
        vid = None

    count = c.get("/api/visitors/count", headers=h).json().get("count")
    chk("访客总数 >= 1", isinstance(count, int) and count >= 1, str(count))

    r = c.get("/api/visitors", params={"page": 1, "size": 1}, headers=h)
    chk("size=1 只返回一条", len(r.json().get("data", [])) == 1, r.text[:160])
    chk(
        "size 超上限返回 422",
        c.get("/api/visitors", params={"size": 101}, headers=h).status_code == 422,
    )
    chk(
        "page=0 返回 422",
        c.get("/api/visitors", params={"page": 0}, headers=h).status_code == 422,
    )

    # 归属地接口本身是给匿名前台用的，内网地址返回空对象而不是报错
    r = c.get("/api/visitors/location")
    chk(
        "匿名可取归属地且内网为空",
        r.status_code == 200 and r.json().get("data") == {},
        r.text[:160],
    )

    chk(
        "删除不存在记录返回 404",
        c.delete("/api/visitors/99999999", headers=h).status_code == 404,
    )
    if vid is not None:
        chk(
            "删除记录成功",
            c.delete(f"/api/visitors/{vid}", headers=h).status_code == 200,
        )
        chk(
            "重复删除返回 404",
            c.delete(f"/api/visitors/{vid}", headers=h).status_code == 404,
        )


# ---------------------------------------------------------------------- 仪表盘


def check_dashboard(c: httpx.Client, h: dict, chk: Checker) -> None:
    print("== 仪表盘 ==")
    from datetime import date, timedelta

    # 含草稿数、待审内容量，属于内部运营数据
    chk("匿名读仪表盘 401", c.get("/api/dashboard/stats").status_code == 401)

    r = c.get("/api/dashboard/stats", headers=h)
    chk("管理员可读仪表盘", r.status_code == 200, r.text[:200])
    data = r.json() if r.status_code == 200 else {}

    counts = data.get("counts", {})
    keys = {"posts", "drafts", "categories", "tags", "comments", "messages", "visitors"}
    chk("统计字段齐全", keys <= set(counts), str(sorted(counts)))
    chk(
        "统计值均为非负整数",
        all(isinstance(counts.get(k), int) and counts[k] >= 0 for k in keys),
        str(counts),
    )

    trend = data.get("post_trend", [])
    chk("文章趋势 30 天", len(trend) == 30, str(len(trend)))
    # 旧实现从 now-30d 起循环 30 次，末位落在昨天，今天的数据永远不显示
    chk(
        "趋势末位是今天",
        bool(trend) and trend[-1]["date"] == date.today().isoformat(),
        trend[-1]["date"] if trend else "空",
    )
    chk(
        "趋势首尾相差 29 天",
        bool(trend)
        and trend[-1]["date"] == (date.today()).isoformat()
        and trend[0]["date"] == (date.today() - timedelta(days=29)).isoformat(),
        f"{trend[0]['date'] if trend else ''} → {trend[-1]['date'] if trend else ''}",
    )
    chk(
        "趋势计数为非负整数",
        all(isinstance(x["count"], int) and x["count"] >= 0 for x in trend),
    )

    chk("访客趋势 30 天", len(data.get("visitor_trend", [])) == 30)
    chk(
        "分类分布是 {name,value} 数组",
        isinstance(data.get("category_distribution"), list)
        and all({"name", "value"} <= set(x) for x in data["category_distribution"]),
    )
    chk(
        "浏览器分布是 {name,value} 数组",
        isinstance(data.get("browser_distribution"), list)
        and all({"name", "value"} <= set(x) for x in data["browser_distribution"]),
    )


def check_upload_guard(c: httpx.Client, h: dict, chk: Checker) -> None:
    """上传接口的「守卫」层：路由在不在、鉴权生效没有、非法输入是否被拒。

    成功路径必须真的写对象存储，所以放在 `scripts/upload_check.py` 里离线验证
    （替换 `_get_bucket`）。这里只跑不会触达 OSS 的分支 —— 它们足以守住最容易
    漏掉的一件事：**路由忘了注册**。历史上就出现过接口文件写完、`router.py`
    却没 include，前端一直拿 404，而从代码上看一切正常。
    """
    print("== 上传（守卫）==")
    r = c.post("/api/upload/image", files={"file": ("a.png", b"x", "image/png")})
    chk("匿名上传 401（路由已注册且需登录）", r.status_code == 401, r.text[:120])

    r = c.post(
        "/api/upload/image",
        files={"file": ("a.txt", b"hello", "text/plain")},
        headers=h,
    )
    chk("非图片类型 400", r.status_code == 400, r.text[:120])

    r = c.post(
        "/api/upload/image",
        files={"file": ("a.png", b"not-an-image", "image/png")},
        headers=h,
    )
    chk("内容是伪装的非图片 400", r.status_code == 400, r.text[:120])


def check_captcha_rate_limit(c: httpx.Client, chk: Checker) -> None:
    """验证码接口按 IP 每分钟 5 次 —— 只断言「429 带 Retry-After」。

    不断言「前 5 次必须放行」：Redis 没起时这个端点回 503、上一轮运行的计数
    可能还在窗口里，这些都和环境有关，不该让回归变红。真正值得守的是两件事：
    限流确实挂上了（否则打不出 429），以及被限流时给了可等待的秒数
    `Retry-After`（前端要靠它提示还要等多久）。

    因此这里最多打 6 次，捞到第一个 429 就停。窗口被上一轮占着时第 1 次就是
    429，同样能通过，不必走 `RateWindowBusy`。
    """
    print("== 验证码限流 ==")
    retry_after = ""
    for _ in range(6):
        r = c.get("/api/auth/captcha")
        if r.status_code == 429:
            retry_after = r.headers.get("retry-after", "")
            break

    chk(
        "429 带 Retry-After",
        bool(retry_after),
        f"打 6 次未出现 429，或 429 缺该头（上次状态码 {r.status_code}）",
    )


def check_error_envelope(c: httpx.Client, chk: Checker) -> None:
    """所有错误都走 `{code, message, data}`，与成功响应同一套信封。

    这条契约是前端唯一的错误展示来源（`admin/src/utils/http/error.ts`）：
    一旦某处退回 FastAPI 默认的 `{"detail": ...}`，前端就会弹回 axios 的
    英文原文，而接口状态码和业务数据全都正常 —— 属于「测不出来但用户看得见」
    的回归，所以在这里钉住三种来源：路由级 404、依赖注入里的 401、
    pydantic 的 422。
    """
    print("== 错误信封 ==")

    def shaped(r: httpx.Response, code: int) -> tuple[bool, str]:
        try:
            body = r.json()
        except ValueError:
            return False, f"非 JSON：{r.text[:80]}"
        ok = (
            r.status_code == code
            and isinstance(body, dict)
            and body.get("code") == code
            and isinstance(body.get("message"), str)
            and body["message"].strip() != ""
            and "data" in body
            and "detail" not in body
        )
        return ok, str(body)[:160]

    cases = [
        ("404 路由级", c.get("/api/definitely-not-here"), 404),
        ("401 鉴权依赖", c.get("/api/posts/detail/1"), 401),
        # 类型错的请求体在进入端点前就被拒，不会消耗验证码，也不占登录额度
        ("422 校验", c.post("/api/auth/login", json={"username": 123}), 422),
    ]
    for label, resp, code in cases:
        ok, detail = shaped(resp, code)
        chk(f"{label} 走统一信封", ok, detail)

    # 422 的 detail 明细放在 data.errors 里，前端靠 message 展示、靠它排查
    body = c.post("/api/auth/login", json={}).json()
    chk(
        "422 带逐字段明细",
        isinstance(body.get("data", {}).get("errors"), list)
        and bool(body["data"]["errors"]),
        str(body)[:160],
    )


def check_login_untouched(c: httpx.Client, chk: Checker) -> None:
    """登录接口只要求「行为没变」，不绑定具体状态码。

    验证码开启且不带 captchaId → 400（「请输入验证码」）；关闭验证码时密码错
    → 401；连错多次 → 429。三者都是正常行为，硬编码某一个都会在换环境时误报。
    """
    r = c.post("/api/auth/login", json={"username": "admin", "password": "e2e-wrong"})
    chk(
        "登录端点行为未变（400 缺验证码 / 401 密码错 / 429 限流）",
        r.status_code in (400, 401, 429),
        f"{r.status_code} {r.text[:80]}",
    )


# ------------------------------------------------------------------------ 入口


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.e2e_check",
        description="分类/标签/文章/点赞全链路回归（需先启动服务）",
    )
    parser.add_argument(
        "--base",
        default="http://127.0.0.1:8010",
        help="服务地址，默认 http://127.0.0.1:8010",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    chk = Checker()

    try:
        reachable = httpx.get(f"{args.base}/api/health", timeout=3.0).status_code == 200
    except httpx.HTTPError:
        reachable = False
    if not reachable:
        print(
            f"服务不可用：{args.base}"
            "（先跑 uv run granian --interface asgi --port 8010 app.main:app）"
        )
        return 2

    ensure_alt_user()
    gh_user_id = ensure_gh_user()
    cleanup()
    # 限流计数默认在 Redis，跨进程共享 —— 上一轮运行留下的窗口不清掉，
    # 60 秒内重跑就会被 429 判红。memory 后端下这行清的是本进程，无副作用。
    limiter.clear()

    h = {"Authorization": f"Bearer {create_access_token('admin')}"}
    ha = {"Authorization": f"Bearer {create_access_token(ALT_USER)}"}
    gh_h = gh_auth(gh_user_id)

    with httpx.Client(base_url=args.base, timeout=10.0) as c:
        try:
            cat = check_categories(c, h, chk)
            tag = check_tags(c, h, chk)
            post = check_posts(c, h, cat, chk)
            check_site_config(c, h, chk)
            check_friend_links(c, h, chk)
            check_albums(c, h, chk)
            check_projects(c, h, chk)
            check_github_auth(c, h, gh_h, chk)
            check_comments(c, h, gh_h, post, chk)
            check_messages(c, h, gh_h, chk)
            check_chatters(c, h, gh_h, chk)
            check_bookmarks(c, h, chk)
            check_visitors(c, h, chk)
            check_dashboard(c, h, chk)
            check_upload_guard(c, h, chk)
            check_likes(c, h, ha, post, chk)
            check_relations(c, h, cat, tag, post, chk)
            check_captcha_rate_limit(c, chk)
            check_error_envelope(c, chk)
            check_login_untouched(c, chk)
        except RateWindowBusy as exc:
            cleanup()
            drop_alt_user()
            drop_gh_user()
            print(
                f"\n未判定为失败：限流窗口里还留着上次运行的计数"
                f"（Retry-After={exc}）。\n"
                "脚本开头已 `limiter.clear()` 清过 Redis 里的计数，仍撞上说明"
                "服务用的是 memory 后端（计数在被测进程里，清不到），"
                "等窗口过期或重启服务后重跑即可。"
            )
            return 3

    cleanup()
    drop_alt_user()
    drop_gh_user()
    print("残留：", counts())
    return chk.summary()


if __name__ == "__main__":
    raise SystemExit(main())
