"""项目批量启停（`POST /api/monitor/projects/batch-active`）测试。

覆盖点：批量停用 / 启用、幂等（已是目标状态计 skipped）、missing 计数不 500、
一次操作一条审计、停用不删数据。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import TEST_INGEST_TOKEN


def _ingest_h() -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_INGEST_TOKEN}"}


def _seed_projects(client: TestClient, items: list[dict]) -> None:
    resp = client.post(
        "/api/ingest/projects", headers=_ingest_h(), json={"projects": items}
    )
    assert resp.status_code == 200, resp.text


def _project_states(api) -> dict[str, bool]:
    listing = api.get("/api/monitor/projects")
    assert listing.status_code == 200, listing.text
    return {item["id"]: item["is_active"] for item in listing.json()["items"]}


def _batch(api, ids: list[str], is_active: bool):
    return api.post(
        "/api/monitor/projects/batch-active",
        json={"ids": ids, "is_active": is_active},
    )


class TestProjectBatchActive:
    def test_batch_disable_then_idempotent(self, api, seed_org, client):
        _seed_projects(
            client,
            [
                {"id": "ba-a", "name": "批量甲", "priority": "A"},
                {"id": "ba-b", "name": "批量乙", "priority": "B"},
                {"id": "ba-c", "name": "批量丙", "priority": "C"},
            ],
        )
        first = _batch(api, ["ba-a", "ba-b"], False)
        assert first.status_code == 200, first.text
        assert first.json() == {"updated": 2, "skipped": 0, "missing": []}

        states = _project_states(api)
        assert states["ba-a"] is False and states["ba-b"] is False
        assert states["ba-c"] is True, "未在列表中的项目不受影响"

        # 重复同一操作 → 幂等：0 改动 / 2 跳过
        again = _batch(api, ["ba-a", "ba-b"], False).json()
        assert again == {"updated": 0, "skipped": 2, "missing": []}

    def test_missing_ids_reported_not_500(self, api, seed_org, client):
        _seed_projects(client, [{"id": "bm-a", "name": "存在项目", "priority": "A"}])
        resp = _batch(api, ["bm-a", "bm-nope"], False)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["updated"] == 1
        assert body["missing"] == ["bm-nope"]

    def test_batch_enable(self, api, seed_org, client):
        _seed_projects(client, [{"id": "be-a", "name": "启用项目", "priority": "A"}])
        _batch(api, ["be-a"], False)
        result = _batch(api, ["be-a"], True).json()
        assert result == {"updated": 1, "skipped": 0, "missing": []}
        assert _project_states(api)["be-a"] is True

    def test_deactivate_is_not_delete(self, api, seed_org, client, db_session):
        _seed_projects(client, [{"id": "bd-a", "name": "停用不删项目", "priority": "A"}])
        _batch(api, ["bd-a"], False)

        from sqlalchemy import select

        from app.models import Project

        db_session.expire_all()
        project = (
            db_session.execute(select(Project).where(Project.id == "bd-a")).scalars().first()
        )
        assert project is not None, "停用 ≠ 删除"

    def test_batch_writes_single_audit(self, api, seed_org, client, audit_reader):
        _seed_projects(
            client,
            [
                {"id": "bau-a", "name": "审计甲", "priority": "A"},
                {"id": "bau-b", "name": "审计乙", "priority": "B"},
            ],
        )
        _batch(api, ["bau-a", "bau-b"], False)

        entries = [row for row in audit_reader() if row["action"] == "monitor_projects_batch_active"]
        assert len(entries) == 1, "一次批量操作只记一条审计"
        assert entries[-1]["after"]["updated"] == 2
        assert entries[-1]["after"]["ids"] == ["bau-a", "bau-b"]

    def test_empty_ids_rejected(self, api, seed_org):
        resp = _batch(api, [], False)
        assert resp.status_code == 422
