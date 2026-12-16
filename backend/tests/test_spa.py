"""单页应用静态托管测试（`app/spa.py`）。

分两层：

- **单元层**：用临时目录造一份最小构建产物，直接验证 `SPAStaticFiles` 的回落规则；
- **集成层**：真实认证闸门 + 真实路由 + 临时静态目录，验证"登录页资源免认证"
  与"已登录深链回落 index.html"这两个跨模块交互。

两层都**刻意不依赖 `backend/static` 里的真实构建产物** —— 那份产物要先跑
`npm run build` 才存在。让测试依赖它，新人 clone 下来跑 pytest 就会因为
"还没构建前端"而看到一堆莫名其妙的红灯。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.spa import SPAStaticFiles, _is_api_path, _looks_like_file
from tests.conftest import TEST_PASSWORD

INDEX_MARKER = "SPA-INDEX-MARKER"
ASSET_BODY = "console.log('spa-asset')"


def _make_static_dir(root: Path) -> Path:
    """造一份最小的前端构建产物结构：index.html + assets/app.js + favicon.svg。

    favicon 刻意用**不含哈希**的文件名，用来验证「非哈希静态文件必须回源校验」——
    它的内容变了文件名不变，长缓存会让用户一直看到旧图标。
    """
    static_dir = root / "static"
    (static_dir / "assets").mkdir(parents=True)
    (static_dir / "index.html").write_text(
        f"<!doctype html><html><body>{INDEX_MARKER}</body></html>", encoding="utf-8"
    )
    (static_dir / "assets" / "app.js").write_text(ASSET_BODY, encoding="utf-8")
    (static_dir / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    return static_dir


@pytest.fixture
def spa_client(tmp_path: Path) -> TestClient:
    """不带认证的最简应用，只挂 SPAStaticFiles。"""
    app = FastAPI()
    app.mount("/", SPAStaticFiles(directory=_make_static_dir(tmp_path), html=True), name="static")
    return TestClient(app)


@pytest.fixture
def gated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app_engine) -> Iterator[TestClient]:
    """真实应用（认证闸门 + 路由），但静态目录指向临时产物。

    `app.main.create_app` 在调用时读取模块级 `STATIC_DIR`，因此这里替换它即可
    让真实应用托管临时目录，无需真的构建前端。
    """
    import app.main

    monkeypatch.setattr(app.main, "STATIC_DIR", _make_static_dir(tmp_path))

    from app.main import create_app
    from app.security import login_rate_limiter

    login_rate_limiter.clear()
    with TestClient(create_app()) as client:
        client.post(
            "/api/auth/login", json={"password": TEST_PASSWORD}, follow_redirects=False
        )
        yield client
    login_rate_limiter.clear()


# ============================================================
# 单元层：路径归一化（Windows 反斜杠陷阱）
# ============================================================


def test_path_normalization_handles_windows_separators() -> None:
    """Windows 上 Starlette 传入的路径用反斜杠，判定必须照样生效。

    这条是从真实故障里补的：Starlette 用 `os.path.normpath` 拼路径，
    Windows 上拿到 `api\\customers`、Linux 上才是 `api/customers`。
    只按 "/" 判断时，`/api/*` 在开发机（Windows）会被误判成页面路由
    回落成 index.html，而 Linux 服务器上表现正常 —— 属于"本地复现不了、
    上线自己好了"的反向陷阱，必须用测试钉住。
    """
    assert _is_api_path("api\\customers")
    assert _is_api_path("/api/customers")
    assert _is_api_path("api")
    assert not _is_api_path("customers")
    assert not _is_api_path("apix/customers")

    assert _looks_like_file("assets\\app.js")
    assert _looks_like_file("/favicon.svg")
    assert not _looks_like_file("customers")


# ============================================================
# 单元层：回落规则
# ============================================================


def test_root_serves_index(spa_client: TestClient) -> None:
    resp = spa_client.get("/")

    assert resp.status_code == 200
    assert INDEX_MARKER in resp.text


def test_client_route_falls_back_to_index(spa_client: TestClient) -> None:
    """核心用例：前端路由必须回落 index.html，否则刷新页面即白屏。"""
    resp = spa_client.get("/customers")

    assert resp.status_code == 200
    assert INDEX_MARKER in resp.text


def test_nested_client_route_falls_back_to_index(spa_client: TestClient) -> None:
    resp = spa_client.get("/scores/entry")

    assert resp.status_code == 200
    assert INDEX_MARKER in resp.text


def test_existing_asset_is_served_directly(spa_client: TestClient) -> None:
    """命中的真实文件必须原样返回，不能被 index.html 顶掉。"""
    resp = spa_client.get("/assets/app.js")

    assert resp.status_code == 200
    assert resp.text == ASSET_BODY


def test_missing_asset_returns_404_not_html(spa_client: TestClient) -> None:
    """带扩展名的路径未命中就 404。

    若回落成 HTML，浏览器会抛 "MIME 类型不匹配"，把排查引向完全错误的方向。
    """
    resp = spa_client.get("/assets/not-built.js")

    assert resp.status_code == 404


def test_api_path_never_falls_back(spa_client: TestClient) -> None:
    """API 未命中就是 404，不能回落到 HTML。"""
    resp = spa_client.get("/api/customers")

    assert resp.status_code == 404


def test_non_get_method_never_falls_back(spa_client: TestClient) -> None:
    """非 GET/HEAD 不得回落到 index.html。

    Starlette 的 StaticFiles 自己对非 GET/HEAD 抛 405（HTML 模式下亦然），
    该异常在回落逻辑之前就抛出了。所以这里不写死状态码（404/405 都算合理），
    只钉住真正的不变式：**响应体不能是首页 HTML** ——
    否则 POST 打到错误地址会拿到 200 的页面，让人以为请求成功了。
    """
    for response in (spa_client.post("/customers"), spa_client.put("/customers")):
        assert response.status_code in (404, 405)
        assert INDEX_MARKER not in response.text


# ============================================================
# 集成层：与认证闸门的交互
# ============================================================


def test_login_page_assets_are_public(client: TestClient) -> None:
    """登录页自身要加载的资源必须免认证。

    否则浏览器拿不到 JS 与 favicon，登录页白屏 —— 形成"必须登录才能登录"的死锁。
    这里只断言"没被认证拦下"，不关心文件是否存在（取决于有没有构建过前端）。
    """
    for path in ("/assets/index-abc123.js", "/favicon.svg", "/favicon.ico"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code not in (401, 303), f"{path} 被认证拦下，登录页会白屏"


def test_authenticated_deep_link_serves_index(gated_client: TestClient) -> None:
    """已登录用户直接访问前端路由 → index.html（而不是 404）。"""
    resp = gated_client.get("/customers", follow_redirects=False)

    assert resp.status_code == 200
    assert INDEX_MARKER in resp.text


def test_unauthenticated_deep_link_still_redirects(gated_client: TestClient) -> None:
    """回归保护：加了 SPA 回落之后，未登录访问页面**仍须**跳转登录页。

    回落逻辑写在挂载的静态服务里，而认证闸门在更外层 —— 这条钉住二者顺序不会颠倒。
    """
    from app.security import SESSION_COOKIE_NAME

    gated_client.cookies.delete(SESSION_COOKIE_NAME)
    resp = gated_client.get("/customers", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_unknown_api_path_404_after_login(gated_client: TestClient) -> None:
    """已登录时打不存在的 API 路径 → 404，且响应体不是 HTML。"""
    resp = gated_client.get("/api/not-implemented-yet", follow_redirects=False)

    assert resp.status_code == 404
    assert "text/html" not in resp.headers.get("content-type", "")


# ============================================================
# 缓存策略
#
# 背景：不设 Cache-Control 时浏览器会启发式缓存 index.html。发版后旧 HTML 去请求
# 已被删除的旧哈希 JS → 404 → 整页白屏，且只有强刷能恢复。下面四条把它钉住。
# ============================================================


def test_hashed_asset_is_immutable(spa_client: TestClient) -> None:
    """`assets/` 下的内容哈希产物可永久缓存。"""
    resp = spa_client.get("/assets/app.js")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_entry_html_must_revalidate(spa_client: TestClient) -> None:
    """入口 HTML 必须每次回源校验（否则发版后白屏）。"""
    resp = spa_client.get("/")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-cache"


def test_spa_fallback_html_must_revalidate(spa_client: TestClient) -> None:
    """回落出的 HTML 同样是入口文档，缓存策略不能与 index.html 不一致。

    实现上这里有个坑：判断得按 "index.html" 看，不能按请求路径看 ——
    否则请求 `/customers` 时既不是 assets/ 也不算文件，容易漏掉；
    而若误按 assets/ 判断则会给出 immutable，正是要防的误判。
    """
    resp = spa_client.get("/customers")

    assert resp.status_code == 200
    assert INDEX_MARKER in resp.text
    assert resp.headers["cache-control"] == "no-cache"


def test_missing_asset_is_not_immutable_cacheable(spa_client: TestClient) -> None:
    """缺失的资源仍是 404，且不应被授予长缓存（否则错误状态被固化在浏览器里）。"""
    resp = spa_client.get("/assets/nope.js")

    assert resp.status_code == 404
    assert "immutable" not in resp.headers.get("cache-control", "")


def test_favicon_must_revalidate(spa_client: TestClient) -> None:
    """非哈希命名的静态文件（favicon 等）也要回源校验 —— 它的文件名不随内容变化。"""
    resp = spa_client.get("/favicon.svg")

    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-cache"
