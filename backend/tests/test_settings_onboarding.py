"""新手引导「已看过」标记（`app_settings.onboarding_seen_at`）。

口径：
- 这是**部署级单行标记**（与 `public_url` 同表 `id=1`）；`seen_at` 为 null = 从没看过，
  引导应自动展示；非空 = 看过的时刻。
- `PUT {"seen": true}` 写当前时间，`false` 置回 null（供「重新显示引导」）。
- 两个键**互不干扰**：写这个标记不应动到对外地址，反之亦然。

覆盖的风险：未设置时为 null、写后持久化、清除后回 null、未登录 401、
重复写入幂等、与 `public_url` 的隔离。
"""

from __future__ import annotations

from datetime import datetime

from app.models import AppSettings


# ============================================================
# 未设置 → null
# ============================================================


def test_get_returns_null_when_never_seen(api) -> None:
    """全新库 / 未设置时 `seen_at` 为 null。"""
    resp = api.get("/api/settings/onboarding")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"seen_at": None}


# ============================================================
# 标记已看过 → 非空且持久化
# ============================================================


def test_put_true_returns_timestamp_and_persists(api) -> None:
    put = api.put("/api/settings/onboarding", json={"seen": True})
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["seen_at"] is not None
    # 返回的是**完整最新状态**，不是回显请求
    stamp = datetime.fromisoformat(body["seen_at"])

    got = api.get("/api/settings/onboarding")
    assert got.status_code == 200, got.text
    assert got.json()["seen_at"] is not None
    assert datetime.fromisoformat(got.json()["seen_at"]) == stamp


def test_put_true_writes_row_column(api, db_session) -> None:
    """落库断言：标记真的写进了 `app_settings` 单行。"""
    api.put("/api/settings/onboarding", json={"seen": True})

    row = db_session.get(AppSettings, 1)
    assert row is not None
    assert row.onboarding_seen_at is not None


# ============================================================
# 清除（重新显示引导）→ 回 null
# ============================================================


def test_put_false_clears_back_to_null(api) -> None:
    api.put("/api/settings/onboarding", json={"seen": True})
    body = api.put("/api/settings/onboarding", json={"seen": False}).json()
    assert body == {"seen_at": None}

    assert api.get("/api/settings/onboarding").json() == {"seen_at": None}


def test_put_false_on_fresh_db_is_noop(api, db_session) -> None:
    """从未看过时清除是空操作：不应为一次 no-op 凭空建行。"""
    body = api.put("/api/settings/onboarding", json={"seen": False}).json()
    assert body == {"seen_at": None}
    assert db_session.get(AppSettings, 1) is None


# ============================================================
# 幂等 / 入参校验
# ============================================================


def test_repeated_put_true_is_idempotent(api) -> None:
    """重复标记已看不报错；第二次时间戳不早于第一次。"""
    first = api.put("/api/settings/onboarding", json={"seen": True})
    assert first.status_code == 200, first.text
    second = api.put("/api/settings/onboarding", json={"seen": True})
    assert second.status_code == 200, second.text

    assert datetime.fromisoformat(second.json()["seen_at"]) >= datetime.fromisoformat(
        first.json()["seen_at"]
    )


def test_put_missing_field_is_422(api) -> None:
    """`seen` 必填：不传字段是调用错误，而不是"顺手清掉标记"。"""
    assert api.put("/api/settings/onboarding", json={}).status_code == 422


# ============================================================
# 访问控制：仅用户会话
# ============================================================


def test_get_requires_auth(client) -> None:
    assert client.get("/api/settings/onboarding").status_code == 401


def test_put_requires_auth(client) -> None:
    assert client.put("/api/settings/onboarding", json={"seen": True}).status_code == 401


# ============================================================
# 与 public_url 互不干扰（同表不同列）
# ============================================================


def test_onboarding_does_not_touch_public_url(api) -> None:
    api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})

    api.put("/api/settings/onboarding", json={"seen": True})
    api.put("/api/settings/onboarding", json={"seen": False})

    public = api.get("/api/settings/public-url").json()
    assert public["override"] == "https://wb.example.com"
    assert public["effective"] == "https://wb.example.com"
    assert public["source"] == "db"


def test_public_url_does_not_touch_onboarding(api) -> None:
    api.put("/api/settings/onboarding", json={"seen": True})

    api.put("/api/settings/public-url", json={"public_url": "https://wb.example.com"})
    api.put("/api/settings/public-url", json={"public_url": None})

    assert api.get("/api/settings/onboarding").json()["seen_at"] is not None


# ============================================================
# 写操作记审计（沿用既有 action）
# ============================================================


def test_put_writes_audit(api, audit_reader) -> None:
    api.put("/api/settings/onboarding", json={"seen": True})

    rows = [
        r
        for r in audit_reader()
        if r["entity_type"] == "app_settings" and "onboarding_seen_at" in (r["after"] or {})
    ]
    assert rows, "更新新手引导标记必须留下审计记录"
    assert rows[-1]["action"] == "app_settings_update"
    assert rows[-1]["entity_id"] == "1"
    assert rows[-1]["after"]["onboarding_seen_at"] is not None
