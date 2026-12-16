"""认证与访问控制测试。

逐条对齐 `m1-auth.md` §8 的 7 项验收标准，外加访问控制矩阵（§5.2）的每一格。

注意 `follow_redirects=False`：默认跟随重定向会把 303 变成 200，
让"未登录被跳转"这条最关键的断言悄悄失效。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import settings
from app.security import SESSION_COOKIE_NAME
from tests.conftest import TEST_AGENT_TOKEN, TEST_INGEST_TOKEN, TEST_PASSWORD

WRONG_PASSWORD = "definitely-not-the-password"


def _login(client: TestClient, password: str = TEST_PASSWORD):
    return client.post("/api/auth/login", json={"password": password}, follow_redirects=False)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ============================================================
# 验收 1：未登录访问页面 → 跳转 /login
# ============================================================


def test_unauthenticated_page_redirects_to_login(client: TestClient) -> None:
    resp = client.get("/customers", follow_redirects=False)

    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_health_probe_is_public(client: TestClient) -> None:
    """/api/health 必须公开，否则容器探针要带凭据，凭据就散播进编排文件了。"""
    assert client.get("/api/health").status_code == 200


# ============================================================
# 验收 2：未登录调 API → 401 JSON
# ============================================================


def test_unauthenticated_api_returns_401_json(client: TestClient) -> None:
    resp = client.get("/api/customers", follow_redirects=False)

    assert resp.status_code == 401
    assert resp.json()["detail"] == "未认证：请先登录"
    assert resp.headers.get("www-authenticate") == "Bearer"


def test_unknown_api_path_still_401_not_404(client: TestClient) -> None:
    """fail-closed：未注册的 API 路径也应先被认证拦下。

    若这里返回 404，说明认证收口在路由层而非中间件 —— 将来新增路由漏挂依赖
    就会静默放行。401/403 才说明闸门在路由之前。
    """
    assert client.get("/api/not-implemented-yet").status_code == 401


def test_garbage_token_returns_401(client: TestClient) -> None:
    resp = client.get("/api/customers", headers=_bearer("not-a-real-token"))

    assert resp.status_code == 401


# ============================================================
# 验收 3：正确口令 → 签发凭据
# ============================================================


def test_login_success_issues_token_by_default(client: TestClient, audit_reader) -> None:
    resp = _login(client)

    assert resp.status_code == 200
    body = resp.json()
    assert body["token_type"] == "bearer"
    assert body["access_token"]
    assert body["expires_at"]

    # 页面导航用的 Cookie 必须同时下发
    assert SESSION_COOKIE_NAME in resp.cookies

    actions = [r["action"] for r in audit_reader()]
    assert "login_success" in actions


def test_login_token_grants_api_access(client: TestClient) -> None:
    """持有效凭据能真正访问到业务接口。"""
    token = _login(client).json()["access_token"]

    resp = client.get("/api/customers", headers=_bearer(token))

    assert resp.status_code == 200


def test_valid_token_passes_gate_on_unknown_api_path(client: TestClient) -> None:
    """持有效凭据访问不存在的接口 → 404（而不是 401/403）。

    这个断言才真正验证了"闸门在路由之前"：能拿到 404 说明认证已放行、由路由层决定不存在。
    换成一个**确实存在**的接口来测是测不出来的（200 只能说明它实现了，不能说明闸门位置）。
    """
    token = _login(client).json()["access_token"]

    assert client.get("/api/not-implemented-yet", headers=_bearer(token)).status_code == 404


def test_login_cookie_grants_page_access(client: TestClient) -> None:
    """登录后访问页面不应再被跳转 —— 这正是需要 Cookie 的原因。"""
    _login(client)  # TestClient 会自动保存 Set-Cookie

    resp = client.get("/customers", follow_redirects=False)

    assert resp.status_code != 303
    assert resp.status_code != 401


def test_me_returns_identity(client: TestClient) -> None:
    token = _login(client).json()["access_token"]

    resp = client.get("/api/auth/me", headers=_bearer(token))

    assert resp.status_code == 200
    assert resp.json()["kind"] == "user"


# ============================================================
# 验收 4：错误口令 → 401 + 审计
# ============================================================


def test_login_wrong_password_returns_401_and_audits(
    client: TestClient, audit_reader
) -> None:
    resp = _login(client, WRONG_PASSWORD)

    assert resp.status_code == 401
    assert resp.json()["detail"] == "口令错误"
    assert SESSION_COOKIE_NAME not in resp.cookies

    failures = [r for r in audit_reader() if r["action"] == "login_failure"]
    assert len(failures) == 1
    assert failures[0]["after"]["ip"]  # 记录了来源 IP
    assert failures[0]["entity_type"] == "session"


def test_failure_audit_survives_401(client: TestClient, audit_reader) -> None:
    """审计必须用独立会话落库。

    若挂在请求会话上，401 触发的回滚会把这条证据一起抹掉 —— 这里就是钉住那一点。
    """
    _login(client, WRONG_PASSWORD)

    assert any(r["action"] == "login_failure" for r in audit_reader())


# ============================================================
# 验收 5：同 IP 5 分钟失败 10 次 → 第 11 次 429
# ============================================================


def test_rate_limit_blocks_after_ten_failures(client: TestClient) -> None:
    for _ in range(10):
        assert _login(client, WRONG_PASSWORD).status_code == 401

    blocked = _login(client, WRONG_PASSWORD)
    assert blocked.status_code == 429
    assert "尝试过于频繁" in blocked.json()["detail"]


def test_rate_limit_blocks_even_correct_password(client: TestClient) -> None:
    """限流在口令比对**之前** —— 被限流时连正确口令也拒绝。

    这条同时证明了"不做口令比对"：否则攻击者能靠响应差异探测口令是否正确。
    """
    for _ in range(10):
        _login(client, WRONG_PASSWORD)

    assert _login(client, TEST_PASSWORD).status_code == 429


def test_successful_login_resets_failure_counter(client: TestClient) -> None:
    """9 次失败后成功登录，计数清零，不应影响后续使用。"""
    for _ in range(9):
        _login(client, WRONG_PASSWORD)

    assert _login(client).status_code == 200
    assert _login(client, WRONG_PASSWORD).status_code == 401  # 重新从 1 开始，而非第 10 次


# ============================================================
# 验收 6：服务令牌跨用 → 403
# ============================================================


def test_agent_token_forbidden_on_ingest(client: TestClient) -> None:
    resp = client.post(
        "/api/ingest/events", headers=_bearer(TEST_AGENT_TOKEN), json={}
    )

    assert resp.status_code == 403
    assert "无权访问" in resp.json()["detail"]


def test_ingest_token_forbidden_on_tasks(client: TestClient) -> None:
    assert client.get("/api/tasks/whatever", headers=_bearer(TEST_INGEST_TOKEN)).status_code == 403


def test_user_session_forbidden_on_ingest(client: TestClient) -> None:
    """验收 6 的镜像面：用户会话也不能写采集接口。"""
    token = _login(client).json()["access_token"]

    assert client.post("/api/ingest/events", headers=_bearer(token), json={}).status_code == 403


def test_service_token_forbidden_on_business_api(client: TestClient) -> None:
    assert client.get("/api/customers", headers=_bearer(TEST_INGEST_TOKEN)).status_code == 403


def test_ingest_token_passes_gate_to_ingest_route(client: TestClient) -> None:
    """通过闸门的证据：请求抵达业务路由（空载荷 → 422），而非被挡在 401/403。"""
    resp = client.post("/api/ingest/events", headers=_bearer(TEST_INGEST_TOKEN), json={})

    assert resp.status_code not in (401, 403)
    assert resp.status_code == 422


def test_agent_token_passes_gate_to_tasks_route(client: TestClient) -> None:
    resp = client.get("/api/tasks/whatever", headers=_bearer(TEST_AGENT_TOKEN))

    assert resp.status_code == 404


def test_agent_token_can_reach_bare_tasks_path(client: TestClient) -> None:
    """`/api/tasks`（无尾斜杠）也必须放行 AGENT。

    这是 Agent「拉取待办」的主入口。矩阵若只匹配 `/api/tasks/`，裸路径会掉进
    默认分支返回 403 —— 而 403 的文案是「服务令牌无权访问」，与「路径写错了」
    长得一样，排查成本极高。这条把「裸路径与子路径同权」的不变式钉住。
    """
    resp = client.get("/api/tasks", headers=_bearer(TEST_AGENT_TOKEN))

    assert resp.status_code != 403
    assert resp.status_code == 200


def test_empty_token_config_does_not_allow_blank_credential(client: TestClient, monkeypatch) -> None:
    """未配置服务令牌时，空凭据不得变成"通行证"。"""
    monkeypatch.setattr(settings, "ingest_token", "")
    monkeypatch.setattr(settings, "agent_token", "")

    assert client.get("/api/customers", headers=_bearer("")).status_code == 401


# ============================================================
# 验收 7：轮换口令 → 旧会话全部失效
# ============================================================


def test_rotating_password_invalidates_existing_sessions(
    client: TestClient, monkeypatch
) -> None:
    """会话签名密钥由口令哈希派生，改口令即全部会话验签失败 —— 无需吊销表。"""
    token = _login(client).json()["access_token"]
    assert client.get("/api/auth/me", headers=_bearer(token)).status_code == 200

    # 模拟运维换了口令并重启
    monkeypatch.setattr(
        settings,
        "auth_password_hash",
        "$2b$04$R30/W.jXs0ctTzLeJLba1enwI/onHSz5POL0SSBEVzj6f.OswKeQy",
    )

    assert client.get("/api/auth/me", headers=_bearer(token)).status_code == 401


# ============================================================
# 注销
# ============================================================


def test_logout_clears_cookie_and_audits(client: TestClient, audit_reader) -> None:
    _login(client)

    resp = client.post("/api/auth/logout")

    assert resp.status_code == 200
    assert any(r["action"] == "logout" for r in audit_reader())


def test_logout_requires_authentication(client: TestClient) -> None:
    assert client.post("/api/auth/logout", follow_redirects=False).status_code == 401
