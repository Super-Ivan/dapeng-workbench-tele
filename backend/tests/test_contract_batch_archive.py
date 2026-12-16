"""存量合同批量归档（`POST /api/contracts/batch-archive`）与全量 id 契约测试。

覆盖点：正常批量归档、幂等（已是 archived 计 skipped）、missing 计数不 500、
到期提醒随合同一并归档、一次操作一条审计、`GET /api/contracts/ids` 与
`GET /api/contracts` 口径一致。
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import EventMarkKind
from app.models import MonitorEvent
from app.services.renewal_scan import run_renewal_scan


def _payload(name: str, *, days: int = 200) -> dict:
    return {
        "customer_name": f"客户{name}",
        "contract_name": f"合同{name}",
        "expiry_date": (date.today() + timedelta(days=days)).isoformat(),
    }


def _seed_contract(api: TestClient, name: str, *, days: int = 200) -> int:
    resp = api.post("/api/contracts", json=_payload(name, days=days))
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _batch(api, ids: list[int]):
    return api.post("/api/contracts/batch-archive", json={"ids": ids})


def _own_events(db_session) -> list[MonitorEvent]:
    return list(
        db_session.scalars(
            select(MonitorEvent).where(
                MonitorEvent.event_type == "renewal",
                MonitorEvent.source_group == "internal",
            )
        ).all()
    )


class TestContractBatchArchive:
    def test_empty_ids_rejected(self, api):
        resp = _batch(api, [])
        assert resp.status_code == 422

    def test_batch_archive_and_status(self, api):
        a = _seed_contract(api, "批甲")
        b = _seed_contract(api, "批乙")
        c = _seed_contract(api, "批丙")

        resp = _batch(api, [a, b])
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "archived": 2,
            "skipped": 0,
            "missing": [],
            "reminders_archived": 0,
        }

        # 归档后：默认（active）不再可见，status=archived 可见
        assert api.get("/api/contracts").json()["total"] == 1
        archived = api.get("/api/contracts", params={"status": "archived"}).json()
        assert archived["total"] == 2
        assert {item["id"] for item in archived["items"]} == {a, b}
        # 未在列表中的合同不受影响
        assert c not in {item["id"] for item in archived["items"]}

    def test_idempotent_repeat(self, api):
        a = _seed_contract(api, "幂甲")
        b = _seed_contract(api, "幂乙")

        first = _batch(api, [a, b]).json()
        assert first == {"archived": 2, "skipped": 0, "missing": [], "reminders_archived": 0}

        again = _batch(api, [a, b]).json()
        assert again == {"archived": 0, "skipped": 2, "missing": [], "reminders_archived": 0}

    def test_missing_ids_reported_not_500(self, api):
        a = _seed_contract(api, "缺甲")
        resp = _batch(api, [a, 999999])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["archived"] == 1
        assert body["missing"] == [999999]

    def test_reminders_archived(self, api, db_session):
        # 先把合同造成临期（30 天内），跑扫描生成 renewal 事件
        contract_id = _seed_contract(api, "提醒甲", days=10)
        result = run_renewal_scan(db_session)
        db_session.commit()
        assert result.created >= 1

        db_session.expire_all()
        events = _own_events(db_session)
        assert any(
            (e.raw_data or {}).get("contract_id") == contract_id for e in events
        ), "扫描应为该合同生成 renewal 事件"
        assert not any(
            m.kind == EventMarkKind.ARCHIVE.value
            for e in events
            if (e.raw_data or {}).get("contract_id") == contract_id
            for m in e.marks
        ), "归档前事件不应带归档标记"

        resp = _batch(api, [contract_id])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["archived"] == 1
        assert body["reminders_archived"] > 0

        db_session.expire_all()
        own = [
            e for e in _own_events(db_session)
            if (e.raw_data or {}).get("contract_id") == contract_id
        ]
        assert own, "事件行仍在（归档是打标记，不删除）"
        assert all(
            any(m.kind == EventMarkKind.ARCHIVE.value for m in e.marks) for e in own
        ), "合同归档后其到期提醒应被标记归档"

    def test_batch_archive_writes_single_audit(self, api, audit_reader):
        a = _seed_contract(api, "审计甲")
        b = _seed_contract(api, "审计乙")
        _batch(api, [a, b])

        entries = [
            row for row in audit_reader() if row["action"] == "contracts_batch_archive"
        ]
        assert len(entries) == 1, "一次批量归档只记一条审计"
        after = entries[-1]["after"]
        assert after["archived"] == 2
        assert after["ids"] == [a, b]
        assert after["missing"] == []
        assert "reminders_archived" in after

    def test_batch_archive_loads_event_index_once(self, api, db_session, monkeypatch):
        """性能回归：一次批量归档 N 份合同**只加载一次**活跃事件索引。

        旧实现每归档一份合同都会 `_find_own_events` 全表加载一次（N 份 = N 次全表）。
        这里给索引加载与单条加载各挂一个计数器，直接断言批量路径只走一次索引，
        且**完全不**回退到逐合同全表加载。
        """
        import app.services.existing_contracts as ec
        import app.services.renewal_scan as rs

        n = 5
        # 全部造成临期，跑一次扫描为每份合同生成 renewal 事件（归档才有活干）。
        contract_ids = [_seed_contract(api, f"索引{n_}", days=10) for n_ in range(n)]
        run_renewal_scan(db_session)
        db_session.commit()

        calls = {"index": 0, "find": 0}
        real_index_loader = ec._load_own_events_index

        def counting_index_loader(db):
            calls["index"] += 1
            return real_index_loader(db)

        def forbidden_single_loader(db, contract_id):
            calls["find"] += 1
            raise AssertionError(
                "批量归档不应回退到逐合同全表加载（_find_own_events）—— N+1 回归"
            )

        monkeypatch.setattr(ec, "_load_own_events_index", counting_index_loader)
        monkeypatch.setattr(rs, "_find_own_events", forbidden_single_loader)

        resp = _batch(api, contract_ids)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["archived"] == n
        assert body["reminders_archived"] >= n, "两份合同都有待归档的 renewal 事件"
        assert calls["index"] == 1, f"{n} 份合同只应加载一次事件索引，实际 {calls['index']} 次"
        assert calls["find"] == 0, "批量路径不得逐合同全表加载"

    def test_ids_endpoint_matches_list(self, api, db_session):
        a = _seed_contract(api, "筛选甲", days=10)
        _seed_contract(api, "筛选乙", days=50)
        c = _seed_contract(api, "筛选丙", days=200)

        # 归档 c，验证 status=archived 口径
        _batch(api, [c])

        listing = api.get("/api/contracts").json()
        ids = api.get("/api/contracts/ids").json()
        assert ids["total"] == listing["total"]
        assert len(ids["ids"]) == listing["total"]
        assert set(ids["ids"]) == {item["id"] for item in listing["items"]}

        # 带筛选条件（q + window）口径仍然一致
        filtered_list = api.get(
            "/api/contracts", params={"q": "筛选甲", "window": "due30"}
        ).json()
        filtered_ids = api.get(
            "/api/contracts/ids", params={"q": "筛选甲", "window": "due30"}
        ).json()
        assert filtered_ids["total"] == filtered_list["total"] == 1
        assert filtered_ids["ids"] == [a]

        # status=archived 能取到刚归档的项
        arch_ids = api.get("/api/contracts/ids", params={"status": "archived"}).json()
        assert arch_ids["ids"] == [c]
