"""组织维度**写入**接口的测试（V0.3 阶段 2a）。

守住三条纪律：
1. **停用不级联**：停用小组后其成员的小组归属仍在 —— 强改会扰动按组汇总的积分榜。
2. **不做物理删除**：停用只是 `is_active=false`，历史归因仍指向同一行。
3. **审计留痕**：每次写都有操作者 / 动作 / 前后值。
"""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_create_group_then_duplicate_conflicts(api, seed_org) -> None:
    created = api.post("/api/org/groups", json={"name": "示范二组"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "示范二组"
    assert body["is_active"] is True

    # 重名（含已停用的）→ 409，不是静默复用
    dup = api.post("/api/org/groups", json={"name": "政企一组"})
    assert dup.status_code == 409
    assert dup.json().get("field") == "name"


def test_update_group_rename_and_reorder(api, seed_org) -> None:
    gid = seed_org["group_id"]

    resp = api.put(f"/api/org/groups/{gid}", json={"name": "示范改名组", "sort_order": 99})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["name"] == "示范改名组"
    assert body["is_active"] is True

    groups = api.get("/api/org/groups").json()
    assert any(g["name"] == "示范改名组" for g in groups)


def test_update_group_duplicate_name_conflicts(api, seed_org) -> None:
    api.post("/api/org/groups", json={"name": "示范二组"})
    gid = seed_org["group_id"]

    resp = api.put(f"/api/org/groups/{gid}", json={"name": "示范二组"})
    assert resp.status_code == 409


def test_toggle_group_does_not_cascade_to_members(api, seed_org, db_session) -> None:
    """⚠️ 停用小组后成员的 `group_id` 必须保持原样。"""
    gid = seed_org["group_id"]
    manager_id = seed_org["manager_ids"][0]

    resp = api.post(f"/api/org/groups/{gid}/toggle-active")
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_active"] is False

    # 默认列表不再包含该组；带 include_inactive 仍能取到
    assert api.get("/api/org/groups").json() == []
    inactive = api.get("/api/org/groups", params={"include_inactive": "true"}).json()
    assert any(g["id"] == gid and g["is_active"] is False for g in inactive)

    # 成员的归属仍在
    managers = api.get("/api/org/managers").json()
    moved = next(m for m in managers if m["id"] == manager_id)
    assert moved["group_id"] == gid, "停用小组不得改成员归属"
    assert moved["group_name"] == "政企一组"

    # 再切换回启用
    again = api.post(f"/api/org/groups/{gid}/toggle-active")
    assert again.json()["is_active"] is True


def test_create_manager_with_missing_group_is_404(api, seed_org) -> None:
    resp = api.post("/api/org/managers", json={"name": "王五", "group_id": 999999})
    assert resp.status_code == 404
    assert resp.json().get("field") == "group_id"


def test_create_manager_without_group_is_allowed(api, seed_org) -> None:
    resp = api.post("/api/org/managers", json={"name": "未分组小王"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["group_id"] is None
    assert resp.json()["is_active"] is True


def test_update_manager_rename_move_and_unassign(api, seed_org) -> None:
    gid = seed_org["group_id"]
    mid = seed_org["manager_ids"][0]

    moved = api.put(
        f"/api/org/managers/{mid}",
        json={"name": "张三（改）", "group_id": gid, "sort_order": 7},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["name"] == "张三（改）"
    assert moved.json()["group_id"] == gid

    # 显式传 null = 移出小组（与"不传=不改组"必须区分开）
    unassigned = api.put(f"/api/org/managers/{mid}", json={"group_id": None})
    assert unassigned.status_code == 200, unassigned.text
    assert unassigned.json()["group_id"] is None

    # 不传 group_id 时保持原值（此时已是 None，改名仍为 None）
    renamed = api.put(f"/api/org/managers/{mid}", json={"name": "张三（再改）"})
    assert renamed.json()["group_id"] is None


def test_update_manager_missing_group_is_404(api, seed_org) -> None:
    mid = seed_org["manager_ids"][0]
    resp = api.put(f"/api/org/managers/{mid}", json={"group_id": 999999})
    assert resp.status_code == 404


def test_toggle_manager_active(api, seed_org) -> None:
    mid = seed_org["manager_ids"][0]

    resp = api.post(f"/api/org/managers/{mid}/toggle-active")
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_active"] is False

    assert all(m["id"] != mid for m in api.get("/api/org/managers").json())
    inactive = api.get("/api/org/managers", params={"include_inactive": "true"}).json()
    target = next(m for m in inactive if m["id"] == mid)
    assert target["is_active"] is False


def test_writes_record_audit(api, seed_org, audit_reader) -> None:
    """每次写入都要有操作者 / 动作 / 前后值。"""
    gid = seed_org["group_id"]
    mid = seed_org["manager_ids"][0]

    created = api.post("/api/org/groups", json={"name": "示范二组"}).json()
    api.put(f"/api/org/groups/{created['id']}", json={"name": "示范二组（改）"})
    api.post(f"/api/org/groups/{gid}/toggle-active")
    api.post("/api/org/managers", json={"name": "新经理", "group_id": gid})
    api.put(f"/api/org/managers/{mid}", json={"name": "张三（改）"})
    api.post(f"/api/org/managers/{mid}/toggle-active")

    entries = audit_reader()
    actions = {e["action"] for e in entries}
    assert {
        "group_create",
        "group_update",
        "group_toggle_active",
        "manager_create",
        "manager_update",
        "manager_toggle_active",
    } <= actions

    # 只看组织相关的审计（登录本身也会写一条 session 审计）
    org_entries = [e for e in entries if e["entity_type"] in {"group", "manager"}]
    assert len(org_entries) == 6
    for entry in org_entries:
        assert entry["actor"], f"审计缺少操作者：{entry}"
        assert entry["entity_id"], f"审计缺少实体 id：{entry}"


def test_create_group_requires_name(api, seed_org) -> None:
    resp = api.post("/api/org/groups", json={"name": ""})
    assert resp.status_code == 422


def test_org_write_requires_auth(client: TestClient, seed_org) -> None:
    assert client.post("/api/org/groups", json={"name": "无认证"}).status_code == 401
