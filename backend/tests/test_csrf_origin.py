"""CSRF 防护：带会话 Cookie 的写请求做 Origin 校验（`security.check_origin`）。

逐条覆盖五种情形（决策与取舍见 `docs/ADR/ADR-011`）：

| # | 情形 | 期望 |
|---|------|------|
| ① | 带 Cookie + 跨站 Origin | 403 |
| ② | 带 Cookie + Origin 与**请求自身**一致 | 放行 |
| ②' | 带 Cookie + Origin = **已配置 public_url 的域名**，请求自身是源站地址 | 放行 |
| ③ | 带 Cookie + **无** Origin | 放行 |
| ④ | **API-Key**（无 Cookie）+ 跨站 Origin | 放行 |

判"放行"的锚点：请求抵达业务路由后由 Pydantic 校验拦住空载荷 → **422**。
若被 Origin 校验拦下则是 403；因此"非 401/403 且为 422"即证明确实过了闸门、
不是被认证/授权层面挡的。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import TEST_INGEST_TOKEN, TEST_PASSWORD

#: 一个显然跨站的来源
CROSS_SITE_ORIGIN = "https://evil.example"
#: ②' 模拟的"公网域名"（生产里经 Cloudflare 隧道访问时浏览器 Origin 即此类）
PUBLIC_DOMAIN = "https://workbench.example.com"


def _login_via_cookie(client: TestClient) -> None:
    """登录，让 TestClient 记住会话 Cookie（后续请求自动携带）。"""
    resp = client.post("/api/auth/login", json={"password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text


def _guarded_write(client: TestClient, headers: dict[str, str]):
    """一次落进 Origin 校验范围的写请求；空载荷 → 过闸后是 422。"""
    return client.post("/api/customers", json={}, headers=headers)


# ① 带 Cookie + 跨站 Origin → 403
def test_cross_site_write_with_cookie_is_forbidden(client: TestClient) -> None:
    _login_via_cookie(client)

    resp = _guarded_write(client, {"Origin": CROSS_SITE_ORIGIN})

    assert resp.status_code == 403
    assert resp.json()["detail"] == "跨站请求被拒绝"


# ② 带 Cookie + Origin 与请求自身一致 → 放行（局域网直连）
def test_same_origin_write_with_cookie_is_allowed(client: TestClient) -> None:
    _login_via_cookie(client)

    # TestClient 的请求自身 origin 即 http://testserver
    resp = _guarded_write(client, {"Origin": "http://testserver"})

    assert resp.status_code not in (401, 403)
    assert resp.status_code == 422  # 抵达路由、被载荷校验拦下


# ②' 带 Cookie + Origin = 已配置 public_url，而请求自身是源站地址 → 放行
#     （生产的真实情形：隧道下 request.base_url 被改写为源站地址）
def test_public_url_origin_write_is_allowed(client: TestClient, db_session) -> None:
    from app.services import settings as settings_service

    settings_service.update_public_url(db_session, PUBLIC_DOMAIN)
    db_session.commit()

    _login_via_cookie(client)

    # Origin 是公网域名，而请求自身 base_url 是 http://testserver —— 只有 (c) 能放行
    resp = _guarded_write(client, {"Origin": PUBLIC_DOMAIN})

    assert resp.status_code not in (401, 403)
    assert resp.status_code == 422


# ③ 带 Cookie + 无 Origin → 放行（非浏览器发起，如 curl / 采集脚本）
def test_write_with_cookie_without_origin_is_allowed(client: TestClient) -> None:
    _login_via_cookie(client)

    resp = _guarded_write(client, {})

    assert resp.status_code not in (401, 403)
    assert resp.status_code == 422


# ④ API-Key（无 Cookie）+ 跨站 Origin → 放行（API-Key 请求天然免疫 CSRF）
def test_api_key_write_with_cross_site_origin_is_allowed(client: TestClient) -> None:
    # 刻意不登录：无会话 Cookie，Origin 校验不触发
    resp = client.post(
        "/api/ingest/events",
        json={},
        headers={
            "Authorization": f"Bearer {TEST_INGEST_TOKEN}",
            "Origin": CROSS_SITE_ORIGIN,
        },
    )

    assert resp.status_code not in (401, 403)
    assert resp.status_code == 422


# ============================================================
# Origin 归一：抹平大小写 / 默认端口这类**无意义写法差异**（防误 403）
# ============================================================
# 背景：运维把"对外地址"填成带**显式默认端口**的形态（如 `https://x:443`），
# 浏览器 `Origin` 却是隐式端口（`https://x`）—— 若不归一，两个字符串对不上，
# 公网上的写请求会**全量 403**。归一只做消除同源写法差异，方向只会更宽松，
# 不会把两个本就不同的源判成同一个。


def test_origin_normalization_matches_case_and_default_port() -> None:
    """`https://X:443` 与 `https://x` 视为**同一个** origin（大小写 + 默认端口）。"""
    from app.security import _origin_of

    assert _origin_of("https://X:443") == _origin_of("https://x")
    assert _origin_of("https://X:443") == "https://x"
    # 默认端口对照：显式 `:80` 的 http 也归一到不带端口
    assert _origin_of("http://Example.COM:80") == "http://example.com"


def test_origin_normalization_keeps_non_default_port() -> None:
    """`https://x:8443` 与 `https://x` 是**不同**的 origin（非默认端口保留）。"""
    from app.security import _origin_of

    assert _origin_of("https://x:8443") != _origin_of("https://x")
    assert _origin_of("https://x:8443") == "https://x:8443"


# ②'' 归一化的端到端效果：对外地址填成带显式默认端口的形态，仍能放行隧道写请求
def test_public_url_with_explicit_default_port_origin_is_allowed(client: TestClient, db_session) -> None:
    from app.services import settings as settings_service

    # 对外地址带显式默认端口（也就是"填歪"了的形态）
    settings_service.update_public_url(db_session, "https://workbench.example.com:443")
    db_session.commit()

    _login_via_cookie(client)

    # 浏览器 Origin 是隐式端口形态；只有归一化生效才能被 (c) 放行
    resp = _guarded_write(client, {"Origin": "https://workbench.example.com"})

    assert resp.status_code not in (401, 403)
    assert resp.status_code == 422


# ============================================================
# 畸形 authority：归一失败 → 干净 403，**不是 500**
# ============================================================
# 背景：`urlsplit(...).port` 是**惰性属性**，端口非法（`:bad`）或越界（`:99999`）
# 时才抛 ValueError。若不接住，异常会穿透 check_origin → AuthGateMiddleware，
# 把"来源被拒"伪装成"服务故障"（500）。归一失败应一律返回 None → 403。


def test_malformed_origin_port_write_is_forbidden_not_500(client: TestClient) -> None:
    """端到端：带 Cookie 的写请求 + 畸形端口 Origin → **403**（而非 500）。"""
    _login_via_cookie(client)

    resp = _guarded_write(client, {"Origin": "https://x:bad"})

    # 状态码**恰为** 403 —— 精确断言，避免"不是 200"这类宽松判断漏掉 500
    assert resp.status_code == 403
    assert resp.json()["detail"] == "请求来源不合法"


def test_origin_of_malformed_authority_returns_none() -> None:
    """函数级：`_origin_of` 对畸形端口 / 畸形 IPv6 返回 None（调用方据此拒绝）。"""
    from app.security import _origin_of

    assert _origin_of("https://x:bad") is None
    assert _origin_of("https://x:99999") is None
    assert _origin_of("https://[") is None
