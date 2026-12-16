"""存量合同批量恢复（`POST /api/contracts/batch-restore`，`batch-archive` 的镜像）。

覆盖点：空 ids → 422；正常恢复（archived → active）；幂等（重复 → restored=0 /
skipped=N）；不存在的 id → missing 不 500；整批只写一条审计；无改动不写审计；
**以及恢复后归档的 renewal 提醒能否回来** —— 见 `TestRestoreRenewalReminderRestored`。
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import EventMarkKind
from app.models import ExistingContract, MonitorEvent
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


def _archive(api, ids: list[int]):
    return api.post("/api/contracts/batch-archive", json={"ids": ids})


def _restore(api, ids: list[int]):
    return api.post("/api/contracts/batch-restore", json={"ids": ids})


def _own_event_rows(db_session, contract_id: int) -> list[MonitorEvent]:
    """该合同名下全部自产 renewal 事件行（**含已归档**，归档是打标记不删除）。"""
    return [
        e
        for e in db_session.scalars(
            select(MonitorEvent).where(
                MonitorEvent.event_type == "renewal",
                MonitorEvent.source_group == "internal",
            )
        ).all()
        if (e.raw_data or {}).get("contract_id") == contract_id
    ]


def _active_own_events(db_session, contract_id: int) -> list[MonitorEvent]:
    """该合同名下**活跃**（无归档标记）的自产 renewal 事件 —— 即看板上可见的提醒。"""
    return [
        e
        for e in _own_event_rows(db_session, contract_id)
        if not any(m.kind == EventMarkKind.ARCHIVE.value for m in e.marks)
    ]


class TestContractBatchRestore:
    def test_empty_ids_rejected(self, api):
        resp = _restore(api, [])
        assert resp.status_code == 422

    def test_batch_restore_and_status(self, api):
        a = _seed_contract(api, "恢甲")
        b = _seed_contract(api, "恢乙")
        c = _seed_contract(api, "恢丙")

        _archive(api, [a, b])
        assert api.get("/api/contracts").json()["total"] == 1

        resp = _restore(api, [a, b])
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"restored": 2, "skipped": 0, "missing": []}

        # 恢复后：默认（active）重新可见，archived 列表清空
        assert api.get("/api/contracts").json()["total"] == 3
        archived = api.get("/api/contracts", params={"status": "archived"}).json()
        assert archived["total"] == 0
        active = api.get("/api/contracts").json()
        assert {a, b, c} <= {item["id"] for item in active["items"]}

    def test_idempotent_repeat(self, api):
        a = _seed_contract(api, "恢幂甲")
        b = _seed_contract(api, "恢幂乙")
        _archive(api, [a, b])

        first = _restore(api, [a, b]).json()
        assert first == {"restored": 2, "skipped": 0, "missing": []}

        again = _restore(api, [a, b]).json()
        assert again == {"restored": 0, "skipped": 2, "missing": []}

    def test_restore_from_lost_becomes_active(self, api):
        """恢复一律置 active：原本 lost（已丢单）的合同恢复后变「在履约」。"""
        contract_id = _seed_contract(api, "丢单恢复")
        # 编辑为 lost（走 PUT 状态变更）
        put = api.put(
            f"/api/contracts/{contract_id}",
            json={**_payload("丢单恢复"), "status": "lost"},
        )
        assert put.status_code == 200, put.text
        assert put.json()["status"] == "lost"

        assert _restore(api, [contract_id]).json()["restored"] == 1
        detail = api.get("/api/contracts", params={"q": "丢单恢复"}).json()
        assert detail["total"] == 1
        assert detail["items"][0]["status"] == "active"

    def test_missing_ids_reported_not_500(self, api):
        a = _seed_contract(api, "恢缺甲")
        _archive(api, [a])
        resp = _restore(api, [a, 999999])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["restored"] == 1
        assert body["missing"] == [999999]

    def test_batch_restore_writes_single_audit(self, api, audit_reader):
        a = _seed_contract(api, "恢审计甲")
        b = _seed_contract(api, "恢审计乙")
        _archive(api, [a, b])
        _restore(api, [a, b])

        entries = [
            row for row in audit_reader() if row["action"] == "contracts_batch_restore"
        ]
        assert len(entries) == 1, "一次批量恢复只记一条审计"
        after = entries[-1]["after"]
        assert after["restored"] == 2
        assert after["ids"] == [a, b]
        assert after["skipped"] == 0
        assert after["missing"] == []

    def test_no_change_writes_no_audit(self, api, audit_reader):
        """无任何改动（全部已 active）时不写审计 —— 审计是「发生过的写操作」的证据。"""
        a = _seed_contract(api, "恢无改动")
        assert _restore(api, [a]).json() == {"restored": 0, "skipped": 1, "missing": []}
        assert [
            row for row in audit_reader() if row["action"] == "contracts_batch_restore"
        ] == []


class TestRestoreRenewalReminderRestored:
    """恢复合同 → 重跑扫描 → 被**系统**归档的 renewal 提醒重新可见。

    修复前的裂缝：归档 renewal 提醒 = 打 `MonitorEventMark(kind=archive)` 标记（不删
    事件行）；恢复合同只改 `status`。恢复后重跑扫描时 `_ensure_event` 按 `content_hash`
    命中那条**已归档**旧事件，原实现走「刷新」分支，归档标记原样保留 → 事件既不可见、
    又占着 hash 唯一约束挡住新建，提醒**永久回不来**（批量恢复与逐条 PUT 改回 active
    走的是同一条路，是「整类」而非只 batch）。

    修复后：`_ensure_event` 命中已存在事件时做**受控重新激活** —— 若该事件**仅被系统
    归档**（不存在任何 `actor != "system"` 的 archive 标记）、合同已回到 active、且处于
    提醒窗口（临期/空窗），则撤销系统归档标记并照常刷新 → 提醒回来。**人工归档保持粘性**。
    """

    def test_archived_reminder_returns_after_batch_restore(self, api, db_session):
        contract_id = _seed_contract(api, "恢复提醒", days=10)
        run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id), "扫描应为临期合同生成活跃提醒"

        # 归档：提醒被一并归档（标记，不删除）
        archived_body = _archive(api, [contract_id]).json()
        assert archived_body["archived"] == 1
        assert archived_body["reminders_archived"] >= 1
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id) == [], "归档后提醒不可见"

        # 批量恢复合同
        assert _restore(api, [contract_id]).json() == {
            "restored": 1,
            "skipped": 0,
            "missing": [],
        }
        db_session.expire_all()

        # 重跑扫描 —— 提醒回来
        result = run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()

        rows = _own_event_rows(db_session, contract_id)
        assert rows, "事件行仍在（归档是打标记，不删除）"
        assert _active_own_events(
            db_session, contract_id
        ), "修复后：系统归档被撤销，提醒重新可见"
        assert all(
            not any(m.kind == EventMarkKind.ARCHIVE.value for m in e.marks) for e in rows
        ), "不再有任何归档标记"
        # hash 命中已归档旧事件 → 就地重新激活（updated），而非新建事件
        assert result.created == 0
        assert result.updated >= 1

    def test_archived_reminder_returns_after_put_reactivate(self, api, db_session):
        """逐条 PUT 改回 active 走同一条路 —— 证明修的是「整类」，不只是 batch。"""
        contract_id = _seed_contract(api, "逐条恢复", days=10)
        run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id)

        # 逐条改为 lost → PUT 联动归档提醒
        put_lost = api.put(
            f"/api/contracts/{contract_id}",
            json={**_payload("逐条恢复", days=10), "status": "lost"},
        )
        assert put_lost.status_code == 200, put_lost.text
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id) == [], "改 lost 后提醒归档"

        # 逐条改回 active（不经过 batch-restore）
        put_active = api.put(
            f"/api/contracts/{contract_id}",
            json={**_payload("逐条恢复", days=10), "status": "active"},
        )
        assert put_active.status_code == 200, put_active.text
        assert put_active.json()["status"] == "active"
        db_session.expire_all()

        result = run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()

        assert _active_own_events(db_session, contract_id), "逐条恢复同样让提醒回来"
        assert result.created == 0
        assert result.updated >= 1

    def test_manual_archive_mark_is_not_revoked(self, api, db_session):
        """人工归档必须粘性：人的显式决定不能被子系统悄悄撤销。"""
        contract_id = _seed_contract(api, "人工归档", days=10)
        run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()
        event = _active_own_events(db_session, contract_id)[0]

        # 用户在界面手动归档这条提醒（actor = 登录标识，非 system）
        resp = api.post(
            f"/api/monitor/events/{event.id}/mark",
            json={"kind": "archive", "note": "人工不关心"},
        )
        assert resp.status_code == 200, resp.text
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id) == []

        # 合同仍 active、窗口仍临期，但存在人工归档标记 → 扫描不得撤销
        run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()

        rows = _own_event_rows(db_session, contract_id)
        assert _active_own_events(db_session, contract_id) == [], "人工归档不得被撤销"
        human = [
            m
            for e in rows
            for m in e.marks
            if m.kind == EventMarkKind.ARCHIVE.value and m.actor != "system"
        ]
        assert human, "人工归档标记应仍在（actor 为登录标识）"

    def test_lost_window_archive_is_not_revoked(self, api, db_session):
        """失守窗口（到期超 90 天）不撤销：继续由既有失守规则归档。"""
        contract_id = _seed_contract(api, "失守恢复", days=10)
        run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id)

        # 归档合同 → 提醒被系统归档
        _archive(api, [contract_id])
        db_session.expire_all()

        # 到期日推到失守（>90 天），再把合同恢复为 active
        row = db_session.get(ExistingContract, contract_id)
        row.expiry_date = date.today() - timedelta(days=100)
        db_session.commit()
        db_session.expire_all()
        assert _restore(api, [contract_id]).json()["restored"] == 1
        db_session.expire_all()

        run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()

        assert (
            _active_own_events(db_session, contract_id) == []
        ), "失守窗口的归档不被撤销"
        rows = _own_event_rows(db_session, contract_id)
        assert rows
        assert all(
            any(m.kind == EventMarkKind.ARCHIVE.value for m in e.marks) for e in rows
        ), "失守事件仍带归档标记"

    def test_reactivation_is_idempotent_across_scans(self, api, db_session):
        """连续扫描两次结果稳定：不产生重复标记、不抖动，保持「活跃且无归档标记」。"""
        contract_id = _seed_contract(api, "幂等恢复", days=10)
        run_renewal_scan(db_session)
        db_session.commit()
        _archive(api, [contract_id])
        _restore(api, [contract_id])
        db_session.expire_all()

        first = run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id)
        assert first.updated >= 1
        marks_first = [
            (m.kind, m.actor)
            for e in _own_event_rows(db_session, contract_id)
            for m in e.marks
        ]
        assert marks_first == [], "重新激活后无残留标记"

        second = run_renewal_scan(db_session)
        db_session.commit()
        db_session.expire_all()
        assert _active_own_events(db_session, contract_id), "第二次扫描后仍活跃"

        rows = _own_event_rows(db_session, contract_id)
        assert len(rows) == 1, "重复扫描不新增事件行"
        marks_second = [(m.kind, m.actor) for e in rows for m in e.marks]
        assert marks_second == marks_first == [], "第二次扫描不产生标记，结果不抖动"
        assert second.created == 0
        assert second.updated >= 1
