"""单页应用静态托管。

**要解决的问题**：`StaticFiles(html=True)` 只在请求目录（如 `/`）时返回
`index.html`。用户直接访问或刷新 `/customers` 这类前端路由时，Starlette 会去找
`static/customers` 这个文件，找不到就 404 —— 页面白屏。

**解法**：静态文件优先，未命中再回落到 `index.html`，由前端路由接管。
但回落必须带三个刹车，否则会制造更难查的问题：

1. **API 路径不回落** —— `/api/xxx` 未命中就是真 404。若回落成 HTML，
   前端会把一坨 HTML 当 JSON 解析，报出与真实原因毫无关系的错。
2. **带扩展名的路径不回落** —— `/assets/app.js` 未命中就 404。回落成
   `text/html` 会让浏览器抛 "MIME 类型不匹配"，同样指向错误的方向。
3. **非 GET/HEAD 不回落** —— POST 到不存在的地址应该老实报 404，
   而不是返回一个 200 的 HTML 让人以为请求成功了。

> ⚠️ 第 3 道的**判断顺序**很关键：它必须在查静态文件**之前**。
> 放在之后的话，`StaticFiles` 会先对非 GET/HEAD 抛 405（「方法不允许」），
> 那段逻辑永远走不到 —— 这是集成测试实测发现的偏差（POST/PUT/DELETE
> 到未知路径全返回 405，而文档声明的是 404）。

**还有一件必须在这里做的事：缓存策略**（`_apply_cache_headers`）。
不设 `Cache-Control` 时浏览器会启发式缓存 `index.html`，发版后旧 HTML 会去请求
已被删除的旧哈希 JS，直接白屏。详见该函数的文档。
"""

from __future__ import annotations

from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

#: 视为页面导航、可以回落到 index.html 的方法
_NAVIGATION_METHODS = frozenset({"GET", "HEAD"})

#: Vite 的内容哈希产物目录（`build.assetsDir` 默认值）。
_ASSETS_PREFIX = "assets/"

#: 无法确定内容是否随发版变化 → 必须回源校验（走 ETag/304，几乎不耗带宽）。
_NO_CACHE = "no-cache"
#: 文件名里带内容哈希 → 内容变了文件名就变了，可以放心永久缓存。
_IMMUTABLE = "public, max-age=31536000, immutable"


def _apply_cache_headers(response: Response, path: str) -> Response:
    """按「文件名是否含内容哈希」给静态资源打缓存策略。

    **不设 Cache-Control 是这里最容易埋下的白屏陷阱**：Starlette 的 `StaticFiles`
    只发 `ETag` / `Last-Modified`，不发 `Cache-Control`，于是浏览器改用**启发式缓存**
    （通常按 `Last-Modified` 推一个新鲜期）。在此期间：

    - `index.html` 被直接用缓存，**不会**回源校验；
    - 而它引用的是 `assets/index-<旧哈希>.js` —— 那个文件在发版时已被删除；
    - 结果是 `index.html` 拿着 200（缓存），JS 请求拿到 404 → **整页白屏**，
      且强刷才恢复。运维看到的现象是"发版后部分人打不开"，极难归因到这行缺失。

    所以规则是两条，按文件名判断而非按目录拍脑袋：

    - 命中 `assets/`（Vite 输出内容哈希文件名的唯一目录）→ 永久缓存 immutable；
    - 其余（`index.html`、`favicon.svg`、`/login` 回落出的 HTML 等）→ `no-cache`，
      即"可缓存但每次必须回源校验"。带上 ETag 后未变更时返回 304，开销可忽略。
    """
    normalized = _normalize(path)
    if normalized.startswith(_ASSETS_PREFIX):
        response.headers["Cache-Control"] = _IMMUTABLE
    else:
        response.headers["Cache-Control"] = _NO_CACHE
    return response



def _normalize(path: str) -> str:
    """归一化路径：统一分隔符、去掉前导斜杠。

    ⚠️ 必须处理反斜杠。Starlette 的 `StaticFiles.get_path` 用
    `os.path.normpath(os.path.join(...))` 拼路径，**Windows 上分隔符会变成反斜杠**
    （实测拿到的是 `api\\customers`），Linux 上才是 `api/customers`。
    只按 "/" 判断会让判定逻辑在开发机（Windows）静默失效、
    到服务器（Linux）又"自己好了" —— 这类 bug 最难定位，所以在这里一次性归一。
    """
    return path.replace("\\", "/").lstrip("/")


def _is_api_path(path: str) -> bool:
    """判断是否为 API 路径。

    API 路径未命中就是真 404，绝不能回落到 index.html ——
    否则前端会把一坨 HTML 当作 JSON 解析，报出与真实原因无关的错。
    """
    normalized = _normalize(path)
    return normalized == "api" or normalized.startswith("api/")


def _looks_like_file(path: str) -> bool:
    """最后一段含 `.` 即视为静态文件请求（app.js、logo.png、favicon.svg）。

    代价是"路由里带点"的页面不会被回落（如 /reports/2026.09）。
    本项目路由表（system-overview §3）全部是固定短路径，不含点，故可接受。
    """
    return "." in _normalize(path).rsplit("/", maxsplit=1)[-1]


class SPAStaticFiles(StaticFiles):
    """静态文件优先、未命中回落 index.html 的单页应用托管。"""

    async def get_response(self, path: str, scope: Scope) -> Response:
        # 1) API 路径一律不由静态服务处理，未命中直接 404。
        #    放在最前面而不是只在回落前判断，是为了避开 StaticFiles 对非 GET/HEAD
        #    抛出的 405 —— 「方法不允许」会让客户端误以为"路径是存在的，只是方法错了"，
        #    而事实是这个接口还没实现。对 REST 客户端来说 404 才是准确的。
        if _is_api_path(path):
            raise StarletteHTTPException(status_code=404)

        # 2) 非导航方法一律 404 —— **必须在查静态文件之前判断**。
        #
        #    ⚠️ 这里踩过一次：原先这段判断放在 `_static_response` **之后**，
        #    于是 `POST /not-a-real-page` 先撞上 StaticFiles 抛的 405，
        #    永远走不到这段逻辑 —— 行为与模块文档写的「非 GET/HEAD 应该老实报 404」
        #    不符（集成测试实测发现：POST/PUT/DELETE 到未知路径全是 405）。
        #    危害正如上面那条注释：405 暗示"地址存在、方法错了"，
        #    而事实是这个地址没实现 —— 会把人引向错误的排查方向。
        method = scope.get("method", "GET")
        if method not in _NAVIGATION_METHODS:
            raise StarletteHTTPException(status_code=404)

        # 3) 命中静态文件就原样返回
        response = await self._static_response(path, scope)
        if response is not None:
            return _apply_cache_headers(response, path)

        # 4) 带扩展名 = 客户端在要一个具体文件，未命中就是 404，不回落到 HTML
        if _looks_like_file(path):
            raise StarletteHTTPException(status_code=404)

        # 5) 其余视为页面导航 → 回落 index.html。
        # 回落出的同样是"入口 HTML"，必须按非哈希资源处理（no-cache）。
        # 这里刻意传 "index.html" 而不是原 path：原 path 可能是 /assets/xxx（不存在），
        # 按它判断会得出 immutable —— 那正是本函数要防的那类误判。
        fallback = await super().get_response("index.html", scope)
        return _apply_cache_headers(fallback, "index.html")

    async def _static_response(self, path: str, scope: Scope) -> Response | None:
        """命中静态文件则返回响应，未命中返回 None（而不是抛异常）。"""
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404:
                return None
            raise
        # 不同 Starlette 版本对未命中的表现不一致：有的抛 404，有的返回 404 响应。
        # 两种都归一到 None，避免升级依赖后行为悄悄变化。
        return None if response.status_code == 404 else response
