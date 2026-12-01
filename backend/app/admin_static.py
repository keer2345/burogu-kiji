"""管理后台静态资源托管：给不同文件设置不同的缓存策略。

`StaticFiles` 只带 `ETag` / `Last-Modified`，没有 `Cache-Control`，
于是浏览器（Firefox 尤其明显）会套用启发式缓存：`index.html` 文件名固定，
一旦被缓存住，它引用的仍是上一版 `index-<hash>.js`，页面看起来「更新了」
其实跑的是旧代码 —— 表现为改了前端、刷新却毫无变化。

这里做分层：
- `index.html`：`no-cache`（每次回源校验，304 也行，不能直接用本地副本）
- `static/**`：文件名带内容哈希，内容变了文件名就变，放心长缓存
- 其余（favicon.ico、icon.png 等）：不干预，沿用 `StaticFiles` 的默认行为
"""

from starlette.responses import Response
from starlette.staticfiles import StaticFiles

# 一年，且声明内容不可变（immutable 让浏览器连校验都省掉）
IMMUTABLE = "public, max-age=31536000, immutable"

# no-cache 不等于不缓存：允许存，但每次使用前必须回源校验。
# 用 no-store 会让每次刷新都整份重下，对一个 2KB 的入口文件没必要。
REVALIDATE = "no-cache"


class AdminStaticFiles(StaticFiles):
    """给挂载在 `/admin` 下的前端产物设置缓存头。"""

    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)

        # 304 也要带上缓存策略：协商缓存命中时浏览器会沿用这一轮的头部。
        # 其他状态（404/405）不动，避免把错误响应也标记成长缓存。
        if response.status_code not in (200, 304):
            return response

        if _is_index(path):
            response.headers["cache-control"] = REVALIDATE
        elif path.startswith("static/"):
            response.headers["cache-control"] = IMMUTABLE
        return response


def _is_index(path: str) -> bool:
    """判断本次请求最终返回的是不是 `index.html`。

    不能只比 `""`：Starlette 的 `get_path()` 会对挂载点下的根路径做
    `os.path.normpath`，`/admin/` 得到的路径是 `"."`（实测 starlette 1.10）。
    漏掉这一支的话，正是最要紧的入口文件拿不到 `no-cache`。
    """
    return path in ("", ".", "index.html") or path.endswith("/index.html")
