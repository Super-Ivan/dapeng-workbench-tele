"""批量端点的**五条正确性属性**锁定测试（A：通用 `batch_apply`）。

五个被锁定的属性：去重保序 / missing / skipped / 整批一条审计 / 无改动不写审计。

⚠️ **两处刻意的不对称（锁定现状，不是缺陷）**：

- `follow_ups.batch_complete` 对 missing 的处置是 **404**（不是记入 `missing` 后继续），
  `test_m2b_visit_followup.py::test_batch_complete_rejects_unknown_ids` 已锁死该契约；
- `batch_complete` **无改动也写审计**（其余三者无改动不写）。

本文件按**实际行为**锁定这四处，正是为了让「以为四者同构」的误判在测试层就暴露 ——
把 batch_complete 的行为改成与其余三者一致会破坏既有 404 契约。
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import event

from tests.conftest import TEST_INGEST_TOKEN

ARCHIVE = "/api/contracts/batch-archive"
RESTORE = "/api/contracts/batch-restore"
PROJECT_BATCH = "/api/monitor/projects/batch-active"
FOLLOW_UP_BATCH = "/api/follow-ups/batch-complete"


# ============================================================
# 小工具
# ============================================================


def _contract(api, name: str, *, days: int = 200) -> int:
    resp = api.post(
        "/api/contracts",
        json={
            "customer_name": f"客户{name}",
            "contract_name": f"合同{name}",
            "expiry_date": (date.today() + timedelta(days=days)).isoformat(),
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _customer(api, code: str, name: str) -> int:
    resp = api.post("/api/customers", json={"direct_sales_code": code, "name": name})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _follow_up(api, cid: int, content: str) -> dict:
    resp = api.post(
        "/api/follow-ups",
        json={
            "customer_id": cid,
            "content": content,
            "due_date": (date.today() + timedelta(days=1)).isoformat(),
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _seed_projects(client, items: list[dict]) -> None:
    resp = client.post(
        "/api/ingest/projects",
        headers={"Authorization": f"Bearer {TEST_INGEST_TOKEN}"},
        json={"projects": items},
    )
    assert resp.status_code == 200, resp.text


def _audits(audit_reader, action: str) -> list[dict]:
    return [row for row in audit_reader() if row["action"] == action]


# ============================================================
# 存量合同 · 批量归档
# ============================================================


class TestBatchArchiveProperties:
    def _batch(self, api, ids):
        return api.post(ARCHIVE, json={"ids": ids})

    def test_dedup_and_order(self, api):
        a = _contract(api, "归档去甲")
        b = _contract(api, "归档去乙")
        resp = self._batch(api, [a, a, b, 999, 998, 999])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["archived"] == 2, "重复 id 不得重复计数"
        assert body["missing"] == [999, 998], "missing 去重且保输入顺序"

    def test_missing_not_500_and_others_proceed(self, api):
        a = _contract(api, "归档缺甲")
        resp = self._batch(api, [a, 999999])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["archived"] == 1, "缺失 id 不得中断其余 id"
        assert body["missing"] == [999999]

    def test_target_state_skipped(self, api):
        a = _contract(api, "归档跳甲")
        self._batch(api, [a])
        again = self._batch(api, [a]).json()
        assert again == {"archived": 0, "skipped": 1, "missing": [], "reminders_archived": 0}

    def test_single_audit_and_none_when_no_change(self, api, audit_reader):
        a = _contract(api, "归档审甲")
        b = _contract(api, "归档审乙")
        self._batch(api, [a, b])
        assert len(_audits(audit_reader, "contracts_batch_archive")) == 1, "整批一条审计"
        self._batch(api, [a, b])  # 已是 archived → 无改动
        assert len(_audits(audit_reader, "contracts_batch_archive")) == 1, "无改动不写审计"


# ============================================================
# 存量合同 · 批量恢复
# ============================================================


class TestBatchRestoreProperties:
    def test_dedup_order_and_missing(self, api):
        a = _contract(api, "恢复去甲")
        b = _contract(api, "恢复去乙")
        api.post(ARCHIVE, json={"ids": [a, b]})
        resp = api.post(RESTORE, json={"ids": [b, b, a, 777]})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["restored"] == 2, "重复 id 不得重复计数"
        assert body["missing"] == [777]

    def test_target_state_skipped(self, api):
        a = _contract(api, "恢复跳甲")  # 新建即 active
        resp = api.post(RESTORE, json={"ids": [a]}).json()
        assert resp == {"restored": 0, "skipped": 1, "missing": []}

    def test_single_audit_and_none_when_no_change(self, api, audit_reader):
        a = _contract(api, "恢复审甲")
        api.post(ARCHIVE, json={"ids": [a]})
        api.post(RESTORE, json={"ids": [a]})
        assert len(_audits(audit_reader, "contracts_batch_restore")) == 1, "整批一条审计"
        api.post(RESTORE, json={"ids": [a]})  # 已是 active → 无改动
        assert len(_audits(audit_reader, "contracts_batch_restore")) == 1, "无改动不写审计"


# ============================================================
# 项目池 · 批量启停
# ============================================================


class TestProjectBatchActiveProperties:
    def _batch(self, api, ids, is_active):
        return api.post(PROJECT_BATCH, json={"ids": ids, "is_active": is_active})

    def test_dedup_order_and_missing(self, api, seed_org, client):
        _seed_projects(
            client,
            [
                {"id": "bp-a", "name": "属性甲", "priority": "A"},
                {"id": "bp-b", "name": "属性乙", "priority": "B"},
            ],
        )
        resp = self._batch(api, ["bp-a", "bp-a", "bp-b", "nope1", "nope2", "nope1"], False)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["updated"] == 2, "重复 id 不得重复计数"
        assert body["missing"] == ["nope1", "nope2"], "missing 去重且保输入顺序"

    def test_target_state_skipped(self, api, seed_org, client):
        _seed_projects(client, [{"id": "bp-s", "name": "跳过项目", "priority": "A"}])
        self._batch(api, ["bp-s"], False)
        again = self._batch(api, ["bp-s"], False).json()
        assert again == {"updated": 0, "skipped": 1, "missing": []}

    def test_single_audit_and_none_when_no_change(self, api, seed_org, client, audit_reader):
        _seed_projects(client, [{"id": "bp-audit", "name": "审计项目", "priority": "A"}])
        self._batch(api, ["bp-audit"], False)
        assert len(_audits(audit_reader, "monitor_projects_batch_active")) == 1, "整批一条审计"
        self._batch(api, ["bp-audit"], False)  # 已是目标状态 → 无改动
        assert len(_audits(audit_reader, "monitor_projects_batch_active")) == 1, "无改动不写审计"


# ============================================================
# 跟进事项 · 批量办结（⚠️ 与其余三者不同构，按实际行为锁定）
# ============================================================


class TestBatchCompleteProperties:
    def test_dedup(self, api, seed_org):
        cid = _customer(api, "DPB001", "办结客户")
        a = _follow_up(api, cid, "办结事项甲")
        b = _follow_up(api, cid, "办结事项乙")
        resp = api.post(FOLLOW_UP_BATCH, json={"ids": [a["id"], a["id"], b["id"]]})
        assert resp.status_code == 200, resp.text
        assert resp.json()["completed"] == 2, "重复 id 不得重复计数"

    def test_target_state_skipped(self, api, seed_org):
        cid = _customer(api, "DPB002", "办结跳过")
        a = _follow_up(api, cid, "已关闭事项")
        api.put(f"/api/follow-ups/{a['id']}/status", json={"status": "closed"})
        body = api.post(FOLLOW_UP_BATCH, json={"ids": [a["id"]]}).json()
        assert body["completed"] == 0
        assert body["skipped"] == 1

    def test_single_audit(self, api, seed_org, audit_reader):
        cid = _customer(api, "DPB003", "办结审计")
        a = _follow_up(api, cid, "审计事项甲")
        b = _follow_up(api, cid, "审计事项乙")
        api.post(FOLLOW_UP_BATCH, json={"ids": [a["id"], b["id"]]})
        assert len(_audits(audit_reader, "follow_up_batch_complete")) == 1, "整批一条审计"

    def test_missing_is_404_not_reported(self, api, seed_org):
        """与其余三者**不同**：batch_complete 对 missing 报 404，而非记入 missing 后继续。"""
        cid = _customer(api, "DPB004", "办结缺失")
        a = _follow_up(api, cid, "存在事项甲")
        resp = api.post(FOLLOW_UP_BATCH, json={"ids": [a["id"], 999999]})
        assert resp.status_code == 404

    def test_audit_written_even_with_no_change(self, api, seed_org, audit_reader):
        """与其余三者**不同**：batch_complete 无改动也写审计（总是写）。"""
        cid = _customer(api, "DPB005", "办结无改动")
        a = _follow_up(api, cid, "已办结事项")
        api.post(FOLLOW_UP_BATCH, json={"ids": [a["id"]]})
        first = len(_audits(audit_reader, "follow_up_batch_complete"))
        assert first == 1
        api.post(FOLLOW_UP_BATCH, json={"ids": [a["id"]]})  # 已是终止态 → 无改动
        assert len(_audits(audit_reader, "follow_up_batch_complete")) == first + 1, (
            "batch_complete 与其余三者不同：无改动也写审计"
        )


# ============================================================
# 属性②：批量取行走**单条 IN 查询**，不做 N+1
# ============================================================


def _count_selects(engine, fn) -> int:
    """执行 `fn()` 期间，该引擎上执行的 **SELECT 语句条数**。

    用 SQLAlchemy 的 `before_cursor_execute` 事件在数据库层计数 —— 与 ORM 无关，
    任何真的发到 SQLite 的 SELECT 都算，改实现绕不过去。
    """
    counter = {"selects": 0}

    def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counter["selects"] += 1

    event.listen(engine, "before_cursor_execute", _before_cursor_execute)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before_cursor_execute)
    return counter["selects"]


class TestBatchSingleInQuery:
    """属性②：批量取行只发**一条 `WHERE id IN (…)`**，SELECT 语句数与 N 无关。

    若把 `services/batch.py` 的
    `select(model).where(model.id.in_(unique_ids))` 改成逐 id `db.get(...)`，
    语句数会随 N 线性增长（N+1 回归），而 `missing` / `skipped` / 计数**全都不会变** ——
    本测试是唯一能变红的地方。
    """

    def test_contract_batch_archive_select_count_is_constant(self, api, app_engine):
        small = [_contract(api, f"计数甲{index}") for index in range(3)]
        large = [_contract(api, f"计数乙{index}") for index in range(30)]

        n3 = _count_selects(app_engine, lambda: api.post(ARCHIVE, json={"ids": small}))
        n30 = _count_selects(app_engine, lambda: api.post(ARCHIVE, json={"ids": large}))

        print(f"\n[合同批量归档] SELECT 语句数：N=3 → {n3}，N=30 → {n30}")
        assert n30 == n3, f"SELECT 语句数应不随 N 增长：N=3={n3}, N=30={n30}（N+1 回归）"

    def test_project_batch_active_select_count_is_constant(
        self, api, seed_org, client, app_engine
    ):
        # 33 个项目：前 3 个给 N=3、后 30 个给 N=30，两组初始都是 active（对称）。
        _seed_projects(
            client,
            [
                {"id": f"qc-{index}", "name": f"计数项目{index}", "priority": "A"}
                for index in range(33)
            ],
        )
        small = [f"qc-{index}" for index in range(3)]
        large = [f"qc-{index}" for index in range(3, 33)]

        n3 = _count_selects(
            app_engine,
            lambda: api.post(PROJECT_BATCH, json={"ids": small, "is_active": False}),
        )
        n30 = _count_selects(
            app_engine,
            lambda: api.post(PROJECT_BATCH, json={"ids": large, "is_active": False}),
        )

        print(f"\n[项目池批量启停] SELECT 语句数：N=3 → {n3}，N=30 → {n30}")
        assert n30 == n3, f"SELECT 语句数应不随 N 增长：N=3={n3}, N=30={n30}（N+1 回归）"
