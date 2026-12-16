"""事件人工关联项目 / 板块（`link-project` / `link-sector`）测试。

覆盖点：link-project 后板块继承；解除后板块置 null；项目不存在 404；
link-sector 直接标板块；已关联项目时 409；审计；来源标记（采集匹配 vs 人工关联）；
link-customer / 转商机回归。
"""

from __future__ import annotations

from datetime import date

from fastapi.testclient import TestClient

from app.enums import Confidence, EventType
from tests.conftest import TEST_INGEST_TOKEN

TODAY = date.today()


def _ingest_h() -> dict[str, str]:
    return {"Authorization": f"Bearer {TEST_INGEST_TOKEN}"}


def _event(title: str, **kw) -> dict:
    base: dict = {
        "title": title,
        "event_date": TODAY.isoformat(),
        "source": "新区政府采购",
        "source_group": "procurement",
        "event_type": EventType.PROCUREMENT.value,
        "confidence": Confidence.STRONG.value,
    }
    base.update(kw)
    return base


def _seed_events(client: TestClient, events: list[dict]) -> None:
    run = client.post(
        "/api/ingest/runs",
        headers=_ingest_h(),
        json={"slot": "morning", "trigger": "scheduled"},
    )
    assert run.status_code == 201, run.text
    run_id = run.json()["run_id"]
    resp = client.post(
        "/api/ingest/events",
        headers=_ingest_h(),
        json={"contract_version": "1.1", "run_id": run_id, "events": events},
    )
    assert resp.status_code == 200, resp.text
    client.post(
        f"/api/ingest/runs/{run_id}/finish",
        headers=_ingest_h(),
        json={"status": "success"},
    )


def _seed_project(client: TestClient, project_id: str, name: str, sector: str | None) -> None:
    payload: dict = {"id": project_id, "name": name, "priority": "A"}
    if sector is not None:
        payload["sector"] = sector
    resp = client.post(
        "/api/ingest/projects", headers=_ingest_h(), json={"projects": [payload]}
    )
    assert resp.status_code == 200, resp.text


def _event_id_by_title(api, title: str) -> int:
    resp = api.get("/api/monitor/events", params={"keyword": title, "page_size": 50})
    assert resp.status_code == 200, resp.text
    matched = [item for item in resp.json()["items"] if item["title"] == title]
    assert matched, f"未找到事件：{title}"
    return matched[0]["id"]


# ============================================================
# 关联项目（含板块继承）
# ============================================================


class TestLinkProject:
    def test_link_project_inherits_sector(self, api, seed_org, client, audit_reader):
        _seed_project(client, "lp-a", "关联项目甲", "文旅升级")
        _seed_events(client, [_event("待关联项目公告")])
        event_id = _event_id_by_title(api, "待关联项目公告")

        resp = api.post(
            f"/api/monitor/events/{event_id}/link-project",
            json={"project_id": "lp-a"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["project"]["id"] == "lp-a"
        assert body["sector_name"] == "文旅升级", "板块由项目继承（ADR-010 R4）"
        assert body["project_link_source"] == "manual"
        assert body["sector_link_source"] == "inherited"

        actions = [row["action"] for row in audit_reader()]
        assert "monitor_event_link_project" in actions

    def test_clear_project_clears_sector(self, api, seed_org, client):
        _seed_project(client, "lp-b", "关联项目乙", "海洋经济")
        _seed_events(client, [_event("解除项目公告")])
        event_id = _event_id_by_title(api, "解除项目公告")

        api.post(
            f"/api/monitor/events/{event_id}/link-project", json={"project_id": "lp-b"}
        )
        cleared = api.post(
            f"/api/monitor/events/{event_id}/link-project", json={"project_id": None}
        )
        assert cleared.status_code == 200, cleared.text
        body = cleared.json()
        assert body["project"] is None
        assert body["sector_id"] is None, "解除项目后回到「未归类」"
        assert body["project_link_source"] is None

    def test_link_project_not_found_404(self, api, seed_org, client):
        _seed_events(client, [_event("项目不存在公告")])
        event_id = _event_id_by_title(api, "项目不存在公告")

        resp = api.post(
            f"/api/monitor/events/{event_id}/link-project",
            json={"project_id": "no-such-project"},
        )
        assert resp.status_code == 404, resp.text
        assert resp.json()["field"] == "project_id"

    def test_matched_source_is_matched(self, api, seed_org, client):
        """采集时就匹配到项目的事件，来源标 `matched`（没写审计）。"""
        _seed_project(client, "lp-c", "匹配项目丙", "文旅升级")
        _seed_events(client, [_event("采集即匹配公告", project_id="lp-c")])
        event_id = _event_id_by_title(api, "采集即匹配公告")

        body = api.get(f"/api/monitor/events/{event_id}").json()
        assert body["project_link_source"] == "matched"
        assert body["sector_link_source"] == "inherited"


# ============================================================
# 直接标板块
# ============================================================


class TestLinkSector:
    def test_link_sector_directly(self, api, seed_org, client, audit_reader):
        sector_id = seed_org["sector_ids"][0]
        _seed_events(client, [_event("无项目直标板块公告")])
        event_id = _event_id_by_title(api, "无项目直标板块公告")

        resp = api.post(
            f"/api/monitor/events/{event_id}/link-sector", json={"sector_id": sector_id}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["sector_id"] == sector_id
        assert body["project_link_source"] is None
        assert body["sector_link_source"] == "manual"

        actions = [row["action"] for row in audit_reader()]
        assert "monitor_event_link_sector" in actions

    def test_link_sector_can_be_cleared(self, api, seed_org, client):
        sector_id = seed_org["sector_ids"][1]
        _seed_events(client, [_event("清空板块公告")])
        event_id = _event_id_by_title(api, "清空板块公告")

        api.post(
            f"/api/monitor/events/{event_id}/link-sector", json={"sector_id": sector_id}
        )
        cleared = api.post(
            f"/api/monitor/events/{event_id}/link-sector", json={"sector_id": None}
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["sector_id"] is None

    def test_link_sector_404_for_unknown(self, api, seed_org, client):
        _seed_events(client, [_event("板块不存在公告")])
        event_id = _event_id_by_title(api, "板块不存在公告")
        resp = api.post(
            f"/api/monitor/events/{event_id}/link-sector", json={"sector_id": 999999}
        )
        assert resp.status_code == 404, resp.text
        assert resp.json()["field"] == "sector_id"

    def test_link_sector_conflicts_with_project(self, api, seed_org, client):
        """项目优先：已关联项目时直接标板块 → 409，说明理由。"""
        _seed_project(client, "ls-a", "优先项目", "文旅升级")
        _seed_events(client, [_event("项目优先公告")])
        event_id = _event_id_by_title(api, "项目优先公告")

        api.post(
            f"/api/monitor/events/{event_id}/link-project", json={"project_id": "ls-a"}
        )
        conflict = api.post(
            f"/api/monitor/events/{event_id}/link-sector",
            json={"sector_id": seed_org["sector_ids"][0]},
        )
        assert conflict.status_code == 409, conflict.text
        assert "项目" in conflict.json()["detail"]

        # 原继承值未被改动
        detail = api.get(f"/api/monitor/events/{event_id}").json()
        assert detail["sector_name"] == "文旅升级"


# ============================================================
# 回归：既有事件写入口不受影响
# ============================================================


def test_link_customer_still_works(api, seed_org, client):
    _seed_events(client, [_event("补关联客户回归公告")])
    customer = api.post(
        "/api/customers", json={"direct_sales_code": "REG001", "name": "回归客户"}
    )
    assert customer.status_code == 201, customer.text
    cid = customer.json()["id"]
    event_id = _event_id_by_title(api, "补关联客户回归公告")

    resp = api.post(
        f"/api/monitor/events/{event_id}/link-customer", json={"customer_id": cid}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["customer"]["id"] == cid


def test_to_opportunity_regression(api, seed_org, client):
    _seed_events(client, [_event("转商机回归公告")])
    customer = api.post(
        "/api/customers", json={"direct_sales_code": "REG002", "name": "商机客户"}
    )
    cid = customer.json()["id"]
    event_id = _event_id_by_title(api, "转商机回归公告")

    resp = api.post(
        f"/api/monitor/events/{event_id}/to-opportunity", json={"customer_id": cid}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["created"] is True
