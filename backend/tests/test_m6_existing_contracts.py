"""M6 存量合同台账与到期提醒测试（m6-existing-renewal.md §7 验收 1-10）。

覆盖四块：
1. 台账 CRUD + 导入幂等（业务键 upsert、错误逐条不整批回滚）
2. 到期扫描：窗口生成 / 幂等 / 失守归档 / 续约联动（ADR-009 全链路）
3. 契约 1.4：采集器提交 `source_group=internal` 被拒；renewal+公开渠道正常接收
4. 窗口分类纯函数
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta

import pytest
from openpyxl import Workbook
from sqlalchemy import event, select, text

from app.enums import EventMarkKind
from app.models import ExistingContract, MonitorEvent
from app.services.existing_contracts import normalize_customer_name
from app.services.renewal_scan import classify_window, is_lost, run_renewal_scan
from app.services.tabular_import import parse_loose_date

from .conftest import TEST_PASSWORD  # noqa: F401 —— 确保 conftest 导入


# ============================================================
# 窗口分类纯函数
# ============================================================


class TestWindowClassification:
    def test_pre_expiry(self):
        assert classify_window(30) == "pre_expiry"
        assert classify_window(1) == "pre_expiry"
        assert classify_window(31) is None

    def test_gap(self):
        assert classify_window(0) == "gap"
        assert classify_window(-90) == "gap"
        assert classify_window(-91) is None

    def test_lost(self):
        assert is_lost(-91) is True
        assert is_lost(-90) is False
        assert is_lost(30) is False


# ============================================================
# 台账 CRUD + 导入（api fixture）
# ============================================================


def _csv_bytes(rows: list[str], header: str = "\uFEFF客户名,合同名,金额,签约日,到期日,负责人,备注\n") -> bytes:
    return (header + "\n".join(rows)).encode("utf-8")


#: V1.1 模板表头（含归属/竞对方两列，m6 §3.3）
_HEADER_V11 = "\uFEFF客户名,合同名,归属,竞对方,金额,签约日,到期日,负责人,备注\n"


def _import(api, rows: list[str], header: str | None = None):
    return api.post(
        "/api/contracts/import",
        files={"file": ("contracts.csv", _csv_bytes(rows, header or "\uFEFF客户名,合同名,金额,签约日,到期日,负责人,备注\n"), "text/csv")},
    )


def _xlsx_bytes(header: list, rows: list[list]) -> bytes:
    """内存构造 xlsx（第一个工作表），用于直读 xlsx 的接口测试。"""
    workbook = Workbook()
    sheet = workbook.worksheets[0]
    sheet.append(header)
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _import_xlsx(api, header: list, rows: list[list], filename: str = "contracts.xlsx"):
    return api.post(
        "/api/contracts/import",
        files={
            "file": (
                filename,
                _xlsx_bytes(header, rows),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )


class TestExistingContractCrud:
    def test_create_and_list(self, api):
        resp = api.post(
            "/api/contracts",
            json={
                "customer_name": "某核电工程",
                "contract_name": "OTN 专线服务",
                "expiry_date": (date.today() + timedelta(days=10)).isoformat(),
            },
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["remaining_days"] == 10
        assert body["status"] == "active"

        listing = api.get("/api/contracts", params={"status": "active"})
        assert listing.status_code == 200
        assert listing.json()["total"] == 1

    def test_business_key_conflict(self, api):
        payload = {
            "customer_name": "某核电工程",
            "contract_name": "同名合同",
            "expiry_date": "2027-06-30",
        }
        assert api.post("/api/contracts", json=payload).status_code == 201
        dup = api.post("/api/contracts", json=payload)
        assert dup.status_code == 409

    def test_import_idempotent_and_renewal_update(self, api):
        """验收 5 + 续约场景：重复导入不建重复行；新到期日覆盖旧行。"""
        rows = ["客户A,运维合同,50万,2025-07-01,{},张三,".format(date.today() + timedelta(days=10))]
        first = _import(api, rows)
        assert first.status_code == 200, first.text
        assert first.json()["created"] == 1
        # 客户A 不在客户主数据里 → 导入结果如实报出，供界面提示补录（m6 §2.2）
        assert first.json()["unmatched_customers"] == ["客户A"]

        second = _import(api, rows)
        assert second.json()["created"] == 0
        assert second.json()["skipped"] == 1

        # 续约：改到期日再导入 → updated 而非新建
        rows2 = ["客户A,运维合同,50万,2025-07-01,{},张三,".format(date.today() + timedelta(days=200))]
        third = _import(api, rows2)
        assert third.json()["updated"] == 1
        assert api.get("/api/contracts").json()["total"] == 1

    def test_import_bad_row_no_rollback(self, api):
        """验收 6：1 行日期非法 → 该行进错误明细，其余行正常入库。"""
        rows = [
            "客户B,合同一,10万,2025-01-01,{},,".format(date.today() + timedelta(days=5)),
            "客户B,合同二,10万,2025-01-01,not-a-date,,",
        ]
        resp = _import(api, rows)
        assert resp.status_code == 200
        body = resp.json()
        assert body["created"] == 1
        assert body["failed"] == 1
        assert body["errors"][0]["line"] == 3
        assert "到期日" in body["errors"][0]["reason"]

    def test_list_window_filters(self, api):
        """窗口筛选是用户视角的「N 天内到期」（m6 §3.2），与提醒窗口常数解耦。"""
        def _create(name: str, offset: int):
            api.post(
                "/api/contracts",
                json={
                    "customer_name": "客户W",
                    "contract_name": name,
                    "expiry_date": (date.today() + timedelta(days=offset)).isoformat(),
                },
            )

        _create("10 天内", 10)
        _create("60 天内", 60)
        _create("100 天内", 100)
        _create("已过期", -20)

        assert api.get("/api/contracts", params={"window": "due30"}).json()["total"] == 1
        due90 = api.get("/api/contracts", params={"window": "due90"}).json()
        assert due90["total"] == 2  # 10 天 + 60 天；100 天不在 90 天窗口内
        assert api.get("/api/contracts", params={"window": "overdue"}).json()["total"] == 1

    def test_list_status_all_includes_archived(self, api):
        """默认只看在履约；`all` 哨兵值能看到停用/丢单行（m6 §3.2 状态筛选）。"""
        payload = {
            "customer_name": "客户S",
            "contract_name": "合同S",
            "expiry_date": (date.today() + timedelta(days=200)).isoformat(),
        }
        created = api.post("/api/contracts", json=payload).json()
        assert api.put(f"/api/contracts/{created['id']}", json={**payload, "status": "archived"}).status_code == 200

        assert api.get("/api/contracts").json()["total"] == 0
        assert api.get("/api/contracts", params={"status": "all"}).json()["total"] == 1
        assert api.get("/api/contracts", params={"status": "archived"}).json()["total"] == 1


# ============================================================
# 到期扫描（ADR-009 核心链路）
# ============================================================


class TestRenewalScan:
    def _seed(self, db_session, **kwargs) -> ExistingContract:
        row = ExistingContract(
            customer_name=kwargs.get("customer_name", "客户X"),
            contract_name=kwargs.get("contract_name", "合同X"),
            expiry_date=kwargs["expiry_date"],
            status=kwargs.get("status", "active"),
            ownership=kwargs.get("ownership", "ours"),
            counterparty=kwargs.get("counterparty"),
        )
        db_session.add(row)
        db_session.commit()
        return row

    def _own_events(self, db_session) -> list[MonitorEvent]:
        return list(
            db_session.scalars(
                select(MonitorEvent).where(
                    MonitorEvent.event_type == "renewal",
                    MonitorEvent.source_group == "internal",
                )
            ).all()
    )

    def test_scan_creates_pre_expiry_and_gap(self, db_session):
        """验收 1：临期 + 空窗各生成一条，第三条 200 天后到期无事件。"""
        self._seed(db_session, contract_name="临期", expiry_date=date.today() + timedelta(days=10))
        self._seed(db_session, contract_name="空窗", expiry_date=date.today() - timedelta(days=20))
        self._seed(db_session, contract_name="远处", expiry_date=date.today() + timedelta(days=200))

        result = run_renewal_scan(db_session)
        db_session.commit()

        assert result.contracts_scanned == 3
        assert result.created == 2
        events = {e.title.split(" · ")[2].split("（")[0]: e for e in self._own_events(db_session)}
        assert set(events) == {"临期", "空窗"}

        for ev in self._own_events(db_session):
            assert ev.confidence == "strong"
            assert ev.source_group == "internal"
            assert ev.is_noise is False
            assert ev.raw_data["origin"] == "workbench_scheduler"
            assert "存量到期" in events["临期"].title
            assert "已过期未续约" in events["空窗"].title
            assert events["空窗"].summary.startswith("已过期 20 天")

    def test_scan_idempotent_refreshes_days(self, db_session):
        """验收 2：重复扫描不新增；已有事件的剩余天数被刷新。"""
        self._seed(db_session, expiry_date=date.today() + timedelta(days=10))
        first = run_renewal_scan(db_session)
        db_session.commit()
        assert first.created == 1

        second = run_renewal_scan(db_session)
        db_session.commit()
        assert second.created == 0
        assert second.updated == 1
        assert len(self._own_events(db_session)) == 1

    def test_lost_auto_archives(self, db_session):
        """验收 3：过期超 90 天 → 事件自动归档，默认视图不可见。"""
        row = self._seed(db_session, expiry_date=date.today() - timedelta(days=100))
        first = run_renewal_scan(db_session)  # 第一次仍在空窗（>90 判定按 days<-90）
        db_session.commit()
        # -100 天已属失守（is_lost: days < -90）
        assert first.created == 0
        # 造一个仍活跃的事件再验证归档：把到期日改近一些让它先生成，再改远
        row.expiry_date = date.today() - timedelta(days=20)
        db_session.commit()
        run_renewal_scan(db_session)
        db_session.commit()
        events = self._own_events(db_session)
        assert len(events) == 1
        assert not any(m.kind == EventMarkKind.ARCHIVE.value for m in events[0].marks)

        row.expiry_date = date.today() - timedelta(days=100)
        db_session.commit()
        result = run_renewal_scan(db_session)
        db_session.commit()
        assert result.archived == 1
        events = self._own_events(db_session)
        assert any(m.kind == EventMarkKind.ARCHIVE.value for m in events[0].marks)

    def test_renewal_archives_old_window_and_creates_new(self, db_session):
        """验收 4：改到期日（续约）→ 旧事件归档 + 新窗口事件生成。"""
        row = self._seed(db_session, expiry_date=date.today() + timedelta(days=10))
        run_renewal_scan(db_session)
        db_session.commit()
        old = self._own_events(db_session)[0]
        old_hash = old.content_hash

        # 续约：到期日推到 200 天后（超出窗口）
        row.expiry_date = date.today() + timedelta(days=200)
        db_session.commit()
        run_renewal_scan(db_session)
        db_session.commit()

        events = self._own_events(db_session)
        assert len(events) == 1
        assert events[0].content_hash == old_hash
        assert any(m.kind == EventMarkKind.ARCHIVE.value for m in events[0].marks)

        # 再续约到 15 天后 → 新窗口事件生成（新 hash），旧事件仍归档
        row.expiry_date = date.today() + timedelta(days=15)
        db_session.commit()
        result = run_renewal_scan(db_session)
        db_session.commit()
        events = self._own_events(db_session)
        assert len(events) == 2
        assert result.created == 1
        archived_hashes = {
            e.content_hash for e in events if any(m.kind == EventMarkKind.ARCHIVE.value for m in e.marks)
        }
        assert old_hash in archived_hashes

    def test_lost_status_contract_not_scanned(self, db_session):
        """status=lost 的合同不参与扫描（m6 §2.4）。"""
        self._seed(db_session, expiry_date=date.today() + timedelta(days=10), status="lost")
        result = run_renewal_scan(db_session)
        db_session.commit()
        assert result.contracts_scanned == 0
        assert result.created == 0

    def test_manual_scan_endpoint(self, api, db_session):
        """验收 10（手动触发部分）：POST /api/contracts/scan 可用并返回计数。"""
        self._seed(db_session, contract_name="接口合同", expiry_date=date.today() + timedelta(days=8))
        db_session.commit()
        resp = api.post("/api/contracts/scan")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["contracts_scanned"] == 1
        assert body["created"] == 1
        assert body["run_id"] > 0


# ============================================================
# 竞对合同视角（V1.1，D96~D98）
# ============================================================


class TestCompetitorView:
    """验收 13~17：四组文案、失守分化、翻转、旧模板兼容、归属筛选。"""

    def _seed(self, db_session, **kwargs) -> ExistingContract:
        row = ExistingContract(
            customer_name=kwargs.get("customer_name", "客户C"),
            contract_name=kwargs.get("contract_name", "合同C"),
            expiry_date=kwargs["expiry_date"],
            status=kwargs.get("status", "active"),
            ownership=kwargs.get("ownership", "competitor"),
            counterparty=kwargs.get("counterparty", "某运营商"),
        )
        db_session.add(row)
        db_session.commit()
        return row

    def _events(self, db_session) -> list[MonitorEvent]:
        return list(
            db_session.scalars(
                select(MonitorEvent).where(
                    MonitorEvent.event_type == "renewal",
                    MonitorEvent.source_group == "internal",
                )
            ).all()
        )

    def test_competitor_pre_expiry_and_gap_titles(self, db_session):
        """验收 13/14：竞对临期与空窗事件文案分化，raw_data 带归属，summary 含竞对方。"""
        self._seed(db_session, contract_name="临期竞对", expiry_date=date.today() + timedelta(days=10))
        self._seed(db_session, contract_name="空窗竞对", expiry_date=date.today() - timedelta(days=20))

        run_renewal_scan(db_session)
        db_session.commit()

        events = {e.title.split(" · ")[2].split("（")[0]: e for e in self._events(db_session)}
        assert set(events) == {"临期竞对", "空窗竞对"}
        assert events["临期竞对"].title.startswith("竞对合同临期 ·")
        assert "提前接触窗口" in events["临期竞对"].title
        assert events["空窗竞对"].title.startswith("竞对合同到期 ·")
        assert "抢回机会窗口" in events["空窗竞对"].title

        for ev in events.values():
            assert ev.raw_data["ownership"] == "competitor"
            assert ev.raw_data["counterparty"] == "某运营商"
            assert "竞对方 某运营商" in ev.summary

    def test_ours_titles_unchanged(self, db_session):
        """我方两组保持 V1.0 措辞不变（避免存量事件无谓迁移）。"""
        self._seed(db_session, ownership="ours", counterparty=None, contract_name="我方临期", expiry_date=date.today() + timedelta(days=10))
        self._seed(db_session, ownership="ours", counterparty=None, contract_name="我方空窗", expiry_date=date.today() - timedelta(days=20))

        run_renewal_scan(db_session)
        db_session.commit()

        events = {e.title.split(" · ")[2].split("（")[0]: e for e in self._events(db_session)}
        assert events["我方临期"].title.startswith("存量到期 ·")
        assert events["我方空窗"].title.startswith("已过期未续约 ·")
        assert events["我方临期"].raw_data["ownership"] == "ours"
        assert "竞对" not in events["我方临期"].summary

    def test_lost_archive_reason_differs_by_ownership(self, db_session):
        """验收 15：失守归档理由按归属分化（我方推定失守 / 竞对机会关闭）。"""
        ours = self._seed(db_session, ownership="ours", counterparty=None, contract_name="我方失守", expiry_date=date.today() - timedelta(days=100))
        comp = self._seed(db_session, contract_name="竞对失守", expiry_date=date.today() - timedelta(days=100))

        # 先把两行拉回空窗生成事件，再推到失守，验证归档理由
        for row in (ours, comp):
            row.expiry_date = date.today() - timedelta(days=20)
        db_session.commit()
        run_renewal_scan(db_session)
        db_session.commit()
        assert len(self._events(db_session)) == 2

        ours.expiry_date = date.today() - timedelta(days=100)
        comp.expiry_date = date.today() - timedelta(days=100)
        db_session.commit()
        run_renewal_scan(db_session)
        db_session.commit()

        for ev in self._events(db_session):
            note = next(m.note for m in ev.marks if m.kind == EventMarkKind.ARCHIVE.value)
            if "竞对失守" in ev.title:
                assert "推定竞对已续约，机会关闭" in note
            else:
                assert "推定失守" in note
                assert "竞对已续约" not in note

    def test_ownership_flip_archives_and_rebuilds(self, api, db_session):
        """验收 16：抢回成功 = 编辑翻转（归属改我方 + 新到期日），不建新行，措辞重建。"""
        row = self._seed(db_session, contract_name="专线服务", expiry_date=date.today() + timedelta(days=10))
        db_session.commit()
        run_renewal_scan(db_session)
        db_session.commit()
        old = self._events(db_session)[0]
        assert "竞对合同临期" in old.title

        # 抢回成功：归属翻转 + 新周期到期日（PUT 联动归档）
        resp = api.put(
            f"/api/contracts/{row.id}",
            json={
                "customer_name": row.customer_name,
                "contract_name": row.contract_name,
                "expiry_date": (date.today() + timedelta(days=300)).isoformat(),
                "ownership": "ours",
                "counterparty": None,
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["ownership"] == "ours"
        db_session.expire_all()
        assert any(m.kind == EventMarkKind.ARCHIVE.value for m in self._events(db_session)[0].marks)

        # 台账不建新行（业务键不变）
        listing = api.get("/api/contracts", params={"status": "all"}).json()
        assert listing["total"] == 1

    def test_import_with_ownership_columns(self, api):
        """验收 13/17：带归属列导入（中文写法）；无归属列重复导入不覆盖竞对行。"""
        rows = ["客户D,合同一,竞对,某集成商,10万,2025-01-01,{},,", "客户D,合同二,我方,,5万,2025-01-01,{},,"]
        d = (date.today() + timedelta(days=10)).isoformat()
        resp = _import(api, [r.format(d) for r in rows], header=_HEADER_V11)
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 2

        items = {c["contract_name"]: c for c in api.get("/api/contracts", params={"status": "all", "page_size": 50}).json()["items"]}
        assert items["合同一"]["ownership"] == "competitor"
        assert items["合同一"]["counterparty"] == "某集成商"
        assert items["合同二"]["ownership"] == "ours"

        # 旧模板（无归属/竞对方列）重复导入 → 不覆盖归属（缺列 ≠ 改回我方）
        legacy = "客户D,合同一,10万,2025-01-01,{},,"
        resp2 = _import(api, [legacy.format(d)])
        assert resp2.status_code == 200
        assert resp2.json()["skipped"] == 1  # 其余字段未变 → 跳过；归属保持 competitor
        items = {c["contract_name"]: c for c in api.get("/api/contracts", params={"status": "all", "page_size": 50}).json()["items"]}
        assert items["合同一"]["ownership"] == "competitor"

    def test_old_template_defaults_ours(self, api):
        """验收 17：无归属列的旧模板导入 → 默认我方，不报错。"""
        d = (date.today() + timedelta(days=15)).isoformat()
        resp = _import(api, [f"客户E,合同三,8万,2025-01-01,{d},,"])
        assert resp.status_code == 200
        assert resp.json()["created"] == 1
        row = api.get("/api/contracts", params={"status": "all"}).json()["items"][0]
        assert row["ownership"] == "ours"

    def test_list_ownership_filter(self, api):
        """列表归属筛选：ours / competitor 互不串。"""
        d = (date.today() + timedelta(days=10)).isoformat()
        _import(api, [f"客户F,合同四,竞对,某对手,10万,2025-01-01,{d},,"], header=_HEADER_V11)
        _import(api, [f"客户F,合同五,我方,,10万,2025-01-01,{d},,"], header=_HEADER_V11)

        comp = api.get("/api/contracts", params={"ownership": "competitor"}).json()
        assert comp["total"] == 1
        assert comp["items"][0]["contract_name"] == "合同四"
        ours = api.get("/api/contracts", params={"ownership": "ours"}).json()
        assert ours["total"] == 1
        assert ours["items"][0]["contract_name"] == "合同五"


# ============================================================
# 导入健壮性（同文件重复键 / DB 异常隔离 / GBK / 归属 / 未识别列）
# ============================================================


class TestImportRobustness:
    def _listing_by_name(self, api) -> dict[str, dict]:
        items = api.get(
            "/api/contracts", params={"status": "all", "page_size": 50}
        ).json()["items"]
        return {c["contract_name"]: c for c in items}

    def test_duplicate_business_key_same_file_updates(self, api):
        """同一文件两行同键（客户名+合同名）：第二行按幂等语义更新第一行，不 500、不整批回滚。"""
        d1 = (date.today() + timedelta(days=10)).isoformat()
        d2 = (date.today() + timedelta(days=200)).isoformat()
        rows = [
            f"客户J,重复合同,10万,2025-01-01,{d1},,",
            f"客户J,重复合同,10万,2025-01-01,{d2},,",
        ]
        resp = _import(api, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["updated"] == 1
        assert body["failed"] == 0
        items = self._listing_by_name(api)
        assert set(items) == {"重复合同"}
        assert items["重复合同"]["expiry_date"] == d2

    def test_duplicate_business_key_same_file_identical_skips(self, api):
        """同文件同键且内容完全相同：第二行计 skipped（仍是 1 行，不撞唯一约束）。"""
        d = (date.today() + timedelta(days=10)).isoformat()
        row = f"客户J2,完全重复,10万,2025-01-01,{d},,"
        resp = _import(api, [row, row])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["skipped"] == 1
        assert body["failed"] == 0
        assert api.get("/api/contracts", params={"status": "all"}).json()["total"] == 1

    def test_db_error_isolated_per_row(self, api, db_session):
        """单行触发数据库级异常（触发器 RAISE）→ 只该行 failed，其余行照常入库、不整批回滚。"""
        # 用 SQLite 触发器模拟「某些行在 INSERT 时违反数据库约束」
        db_session.execute(
            text(
                "CREATE TRIGGER block_bad_contract BEFORE INSERT ON existing_contracts "
                "WHEN NEW.contract_name = '坏合同' "
                "BEGIN SELECT RAISE(ABORT, 'blocked for test'); END"
            )
        )
        db_session.commit()

        d = (date.today() + timedelta(days=10)).isoformat()
        rows = [
            f"客户K,好合同一,10万,2025-01-01,{d},,",
            f"客户K,坏合同,10万,2025-01-01,{d},,",
            f"客户K,好合同二,10万,2025-01-01,{d},,",
        ]
        resp = _import(api, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 2
        assert body["failed"] == 1
        assert body["errors"][0]["line"] == 3
        assert "数据库" in body["errors"][0]["reason"]
        assert set(self._listing_by_name(api)) == {"好合同一", "好合同二"}

    def test_gbk_encoded_csv_parses_chinese_names(self, api):
        """中文 Windows Excel 导出的 GBK CSV：正确解出中文客户名，不再静默乱码。"""
        d = (date.today() + timedelta(days=10)).isoformat()
        header = "客户名,合同名,金额,签约日,到期日,负责人,备注\n"
        row = f"客户甲,合同甲,10万,2025-01-01,{d},,"
        payload = (header + row).encode("gbk")
        resp = api.post(
            "/api/contracts/import",
            files={"file": ("gbk.csv", payload, "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["unmatched_customers"] == ["客户甲"]
        item = api.get("/api/contracts", params={"status": "all"}).json()["items"][0]
        assert item["customer_name"] == "客户甲"
        assert item["contract_name"] == "合同甲"

    def test_unknown_ownership_value_fails_row(self, api):
        """非空未知归属（如「我司」）→ 该行失败且原因可读，不再静默洗成我方。"""
        d = (date.today() + timedelta(days=10)).isoformat()
        resp = _import(api, [f"客户G,合同G,我司,,10万,2025-01-01,{d},,"], header=_HEADER_V11)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 0
        assert body["failed"] == 1
        assert "归属" in body["errors"][0]["reason"]
        assert "我司" in body["errors"][0]["reason"]

    def test_empty_ownership_does_not_override_existing(self, api):
        """空归属不失败、也不覆盖既有值（缺省 ≠ 改回我方）。"""
        d1 = (date.today() + timedelta(days=10)).isoformat()
        d2 = (date.today() + timedelta(days=200)).isoformat()
        first = _import(api, [f"客户H,合同H,竞对,某运营商,10万,2025-01-01,{d1},,"], header=_HEADER_V11)
        assert first.json()["created"] == 1

        # 归属留空 + 新到期日 → 走更新路径，但归属保持 competitor
        second = _import(api, [f"客户H,合同H,,,10万,2025-01-01,{d2},,"], header=_HEADER_V11)
        assert second.json()["updated"] == 1
        assert second.json()["failed"] == 0
        assert self._listing_by_name(api)["合同H"]["ownership"] == "competitor"

    def test_unrecognized_columns_reported(self, api):
        """表头带模板之外的列 → 出现在 unrecognized_columns，导入仍成功。"""
        d = (date.today() + timedelta(days=10)).isoformat()
        header = "\uFEFF客户名,合同名,金额,签约日,到期日,负责人,备注,联系电话,更新日期\n"
        resp = _import(api, [f"客户I,合同I,10万,2025-01-01,{d},,"], header=header)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["unrecognized_columns"] == ["联系电话", "更新日期"]


# ============================================================
# 客户名归一匹配（源数据机构名写法不统一 → 大量 unmatched）
# ============================================================


def _contracts_by_name(api) -> dict[str, dict]:
    items = api.get(
        "/api/contracts", params={"status": "all", "page_size": 50}
    ).json()["items"]
    return {c["contract_name"]: c for c in items}


class TestCustomerNameNormalization:
    """导入客户名匹配：精确优先、归一兜底、歧义不匹配、无关名不误配。"""

    def _customer(self, api, code: str, name: str) -> int:
        resp = api.post("/api/customers", json={"direct_sales_code": code, "name": name})
        assert resp.status_code == 201, resp.text
        return resp.json()["id"]

    def _import_one(self, api, customer_name: str, contract_name: str):
        d = (date.today() + timedelta(days=10)).isoformat()
        return _import(api, [f"{customer_name},{contract_name},10万,2025-01-01,{d},,"])

    def test_normalize_rules(self):
        """归一纯函数：全角/空白/分隔符/前缀各规则，且不把纯前缀名剥空。"""
        assert normalize_customer_name("星海市示范新区 政务服务数据管理局") == "政务服务数据管理局"
        assert normalize_customer_name("星海市示范新区（政务服务）数据管理局") == "政务服务数据管理局"
        assert normalize_customer_name("示范新区·政务服务数据管理局") == "政务服务数据管理局"
        assert normalize_customer_name("南岭省星海市示范新区政务服务数据管理局") == "政务服务数据管理局"
        # 名字本身就是前缀 → 保留原样，不剥成空串
        assert normalize_customer_name("示范新区") == "示范新区"
        assert normalize_customer_name("  星海市  ") == "星海市"

    def test_fullwidth_space_and_punctuation_match(self, api):
        """全角/半角、空白、「（）」等书写差异 → 归一后命中同一客户。"""
        cid = self._customer(api, "NORM001", "星海市示范新区政务服务数据管理局")
        body = self._import_one(api, "星海市示范新区 政务服务数据管理局", "合同空白").json()
        assert body["created"] == 1
        assert body["unmatched_customers"] == []
        assert _contracts_by_name(api)["合同空白"]["customer_id"] == cid

        body2 = self._import_one(api, "星海市示范新区（政务服务）数据管理局", "合同全角").json()
        assert body2["unmatched_customers"] == []
        assert _contracts_by_name(api)["合同全角"]["customer_id"] == cid

    def test_prefix_variants_match(self, api):
        """「星海市」/「示范新区」前缀差异 → 剥前缀后命中。"""
        cid = self._customer(api, "NORM002", "示范新区政务服务数据管理局")
        body = self._import_one(api, "星海市示范新区政务服务数据管理局", "合同前缀1").json()
        assert body["unmatched_customers"] == []
        assert _contracts_by_name(api)["合同前缀1"]["customer_id"] == cid

        # 反向：库里带「星海市」，导入不带
        cid2 = self._customer(api, "NORM003", "星海市示范新区政务服务和数据管理局")
        body2 = self._import_one(api, "示范新区政务服务和数据管理局", "合同前缀2").json()
        assert body2["unmatched_customers"] == []
        assert _contracts_by_name(api)["合同前缀2"]["customer_id"] == cid2

    def test_exact_match_wins_over_ambiguous_key(self, api):
        """同 key 下精确命中的客户优先；非精确写法因歧义不匹配。"""
        a = self._customer(api, "NORM010", "星海市生态环境局")
        b = self._customer(api, "NORM011", "示范新区生态环境局")
        assert a != b

        # 精确写法 → 命中对应客户（不被同 key 的另一个客户干扰）
        body = self._import_one(api, "星海市生态环境局", "合同精确").json()
        assert body["unmatched_customers"] == []
        assert _contracts_by_name(api)["合同精确"]["customer_id"] == a

        # 第三种非精确写法（两客户归一 key 撞车）→ 不匹配，进 unmatched
        body2 = self._import_one(api, "生态环境局", "合同歧义").json()
        assert body2["unmatched_customers"] == ["生态环境局"]
        assert _contracts_by_name(api)["合同歧义"]["customer_id"] is None

    def test_ambiguous_key_marks_unmatched(self, api):
        """多个客户同归一 key → 该行 customer_id 为 NULL 且进 unmatched_customers。"""
        self._customer(api, "NORM012", "星海市生态环境局")
        self._customer(api, "NORM013", "示范新区生态环境局")
        # 带空格的第三种写法：非精确 → 归一 key 撞车 → 不猜
        body = self._import_one(api, "星海市 生态环境局", "合同歧义2").json()
        assert body["unmatched_customers"] == ["星海市 生态环境局"]
        assert _contracts_by_name(api)["合同歧义2"]["customer_id"] is None

    def test_unrelated_names_stay_unmatched(self, api):
        """归一不越界：无关名字仍不匹配。"""
        self._customer(api, "NORM020", "客户甲")
        body = self._import_one(api, "客户乙", "合同无关").json()
        assert body["unmatched_customers"] == ["客户乙"]
        assert _contracts_by_name(api)["合同无关"]["customer_id"] is None

    def test_import_counts_unaffected(self, api):
        """归一匹配不改变 created/updated/skipped/failed 语义。"""
        cid = self._customer(api, "NORM030", "星海市示范新区政务服务数据管理局")
        d = (date.today() + timedelta(days=10)).isoformat()
        rows = [
            f"星海市示范新区 政务服务数据管理局,合同归一一,10万,2025-01-01,{d},,",
            f"无此客户,合同归一二,10万,2025-01-01,{d},,",
        ]
        first = _import(api, rows).json()
        assert first["created"] == 2
        assert first["failed"] == 0
        assert first["unmatched_customers"] == ["无此客户"]
        assert _contracts_by_name(api)["合同归一一"]["customer_id"] == cid
        assert _contracts_by_name(api)["合同归一二"]["customer_id"] is None

        second = _import(api, rows).json()
        assert second["created"] == 0
        assert second["skipped"] == 2
        assert second["failed"] == 0


# ============================================================
# 契约 1.4：internal 保留值
# ============================================================

class TestContractInternalGuard:
    def _ingest_headers(self, client):
        from app.config import settings

        return {"Authorization": f"Bearer {settings.ingest_token}"}

    def test_collector_cannot_submit_internal(self, client):
        """验收 7：采集器提交 source_group=internal → 400 + 原因说明。"""
        headers = self._ingest_headers(client)
        run = client.post("/api/ingest/runs", json={"slot": "ad_hoc", "trigger": "manual"}, headers=headers)
        assert run.status_code == 201, run.text
        run_id = run.json()["run_id"]

        resp = client.post(
            "/api/ingest/events",
            json={
                "run_id": run_id,
                "events": [
                    {
                        "title": "伪造的内部事件",
                        "event_date": date.today().isoformat(),
                        "source": "伪造来源",
                        "source_group": "internal",
                        "event_type": "renewal",
                        "confidence": "strong",
                    }
                ],
            },
            headers=headers,
        )
        assert resp.status_code == 400
        assert "保留值" in resp.json()["detail"]
        assert resp.json()["field"] == "source_group"

    def test_collector_can_submit_renewal_with_public_group(self, client):
        """验收 8：采集器按 renewal + 公开渠道上报（重新招标情报）正常接收。"""
        headers = self._ingest_headers(client)
        run = client.post("/api/ingest/runs", json={"slot": "ad_hoc", "trigger": "manual"}, headers=headers)
        run_id = run.json()["run_id"]

        resp = client.post(
            "/api/ingest/events",
            json={
                "run_id": run_id,
                "events": [
                    {
                        "title": "XX 视频门禁运维项目重新招标公告",
                        "event_date": date.today().isoformat(),
                        "source": "某交易平台",
                        "source_group": "procurement",
                        "event_type": "renewal",
                        "confidence": "candidate",
                        "url": "https://example.com/notice/1",
                    }
                ],
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 1


# ============================================================
# 模板下载
# ============================================================


def test_import_template(api):
    resp = api.get("/api/contracts/import-template")
    assert resp.status_code == 200
    text = resp.text.lstrip("\uFEFF")
    # V1.1 模板加归属/竞对方两列（m6 §3.3）；示例行含我方与竞对各一条
    assert text.splitlines()[0] == "客户名,合同名,归属,竞对方,金额,签约日,到期日,负责人,备注"
    assert "竞对" in text


# ============================================================
# 宽松日期解析（tabular_import.parse_loose_date）
# ============================================================


class TestLooseDateParsing:
    """日期宽容：常见写法都能解析，缺年份/月在前等歧义写法仍拒绝。"""

    def test_supported_formats(self):
        expected = date(2024, 3, 15)
        for raw in (
            "2024-03-15",
            "2024/3/15",
            "2024.3.15",
            "2024-3-15",
            "2024年3月15日",
            "2024年3月15",
            "20240315",
            "2024-03-15 00:00:00",
            "2024-03-15T00:00:00",
            "  2024/3/15  ",
        ):
            assert parse_loose_date(raw) == expected, raw

    def test_excel_datetime_and_date_objects(self):
        expected = date(2024, 3, 15)
        assert parse_loose_date(datetime(2024, 3, 15, 8, 30)) == expected
        assert parse_loose_date(date(2024, 3, 15)) == expected

    def test_rejects_ambiguous_and_garbage(self):
        for raw in ("3/15", "15/3/2024", "2024/3", "24-3-15", "not-a-date", "", "20241301"):
            with pytest.raises(ValueError):
                parse_loose_date(raw)

    def test_error_message_is_readable(self):
        with pytest.raises(ValueError, match="格式无法识别"):
            parse_loose_date("not-a-date")


class TestLooseDateImport:
    def test_csv_accepts_loose_date_formats(self, api):
        """CSV 导入：`2024/3/15`、`2024年3月15日`、`2024.3.15`、`20240315` 均可解析。"""
        rows = [
            "客户L,合同斜杠,10万,2025/7/1,2027/3/15,,",
            "客户L,合同点,10万,2025.7.1,2027.3.15,,",
            "客户L,合同中文,10万,2025年7月1日,2027年3月15日,,",
            "客户L,合同紧凑,10万,20250701,20270315,,",
        ]
        resp = _import(api, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 4
        assert body["failed"] == 0

        items = {c["contract_name"]: c for c in api.get(
            "/api/contracts", params={"status": "all", "page_size": 50}
        ).json()["items"]}
        assert set(items) == {"合同斜杠", "合同点", "合同中文", "合同紧凑"}
        for item in items.values():
            assert item["expiry_date"] == "2027-03-15"
            assert item["signed_date"] == "2025-07-01"

    def test_unrecognized_date_reports_received_value(self, api):
        resp = _import(api, ["客户L,合同坏日期,10万,,无法识别的日期,,"])
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 0
        assert body["failed"] == 1
        reason = body["errors"][0]["reason"]
        assert "到期日" in reason
        assert "格式无法识别" in reason
        assert "无法识别的日期" in reason


# ============================================================
# 直读 xlsx
# ============================================================


class TestXlsxImport:
    def test_xlsx_basic_import(self, api):
        """xlsx 第一张工作表直读：中文表头、空值、数字单元格按字符串处理。"""
        header = ["客户名", "合同名", "金额", "签约日", "到期日", "负责人", "备注"]
        rows = [
            ["客户X1", "xlsx合同一", 50000, "2025-01-01", "2027-03-15", "张三", ""],
            ["客户X1", "xlsx合同二", "", None, "2027-06-30", None, "备注"],
        ]
        resp = _import_xlsx(api, header, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 2
        assert body["failed"] == 0
        assert body["unmatched_customers"] == ["客户X1"]

        items = {c["contract_name"]: c for c in api.get(
            "/api/contracts", params={"status": "all", "page_size": 50}
        ).json()["items"]}
        assert items["xlsx合同一"]["amount"] == "50000"
        assert items["xlsx合同一"]["expiry_date"] == "2027-03-15"
        assert items["xlsx合同一"]["owner"] == "张三"
        # 空值 → 空串/None，等同 CSV 缺列语义；第二行内容未变则再次导入 skipped
        assert items["xlsx合同二"]["amount"] is None
        assert items["xlsx合同二"]["notes"] == "备注"

        again = _import_xlsx(api, header, rows)
        assert again.json()["created"] == 0
        assert again.json()["skipped"] == 2

    def test_xlsx_date_cell_recognized(self, api):
        """日期单元格（openpyxl 返回 datetime）→ 被宽松解析成对应日期，而非报格式错误。"""
        header = ["客户名", "合同名", "到期日"]
        rows = [
            ["客户X2", "单元格日期", datetime(2027, 3, 15)],
            ["客户X2", "文本日期", "2027/03/15"],
        ]
        resp = _import_xlsx(api, header, rows)
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 2
        assert resp.json()["failed"] == 0
        items = {c["contract_name"]: c for c in api.get(
            "/api/contracts", params={"status": "all", "page_size": 50}
        ).json()["items"]}
        assert items["单元格日期"]["expiry_date"] == "2027-03-15"
        assert items["文本日期"]["expiry_date"] == "2027-03-15"

    def test_xlsx_unrecognized_columns_and_missing_required(self, api):
        header = ["客户名", "合同名", "到期日", "联系电话"]
        rows = [
            ["客户X3", "有效行", "2027-03-15", "13800000000"],
            ["客户X3", "缺到期日", None, ""],
        ]
        resp = _import_xlsx(api, header, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["failed"] == 1
        assert body["errors"][0]["line"] == 3
        assert "到期日" in body["errors"][0]["reason"]
        assert body["unrecognized_columns"] == ["联系电话"]

    def test_xlsx_detected_by_content_when_suffix_missing(self, api):
        """上传丢了后缀：靠 zip 魔数识别为 xlsx，而不是当 CSV 解码报编码错。"""
        header = ["客户名", "合同名", "到期日"]
        rows = [["客户X4", "无后缀合同", "2027-03-15"]]
        resp = _import_xlsx(api, header, rows, filename="contracts")
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 1

    def test_xlsx_ownership_column(self, api):
        header = ["客户名", "合同名", "归属", "竞对方", "到期日"]
        rows = [["客户X5", "竞对xlsx", "竞对", "某运营商", "2027-03-15"]]
        resp = _import_xlsx(api, header, rows)
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 1
        item = api.get("/api/contracts", params={"status": "all"}).json()["items"][0]
        assert item["ownership"] == "competitor"
        assert item["counterparty"] == "某运营商"


# ============================================================
# 性能：批量导入不再逐行查询既有合同（N+1 → 1 次预加载）
# ============================================================


class TestImportPerformance:
    def test_import_does_not_query_contracts_per_row(self, api, app_engine):
        """30 行的导入，对 existing_contracts 的 SELECT 次数应与行数无关（预加载 1 次）。"""
        counter = {"n": 0}

        def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            normalized = statement.lstrip().upper()
            if normalized.startswith("SELECT") and "FROM EXISTING_CONTRACTS" in normalized:
                counter["n"] += 1

        event.listen(app_engine, "before_cursor_execute", _before_cursor_execute)
        try:
            d = (date.today() + timedelta(days=10)).isoformat()
            rows = [f"客户N{i},批量合同{i},10万,2025-01-01,{d},," for i in range(30)]
            resp = _import(api, rows)
            assert resp.status_code == 200, resp.text
            assert resp.json()["created"] == 30
        finally:
            event.remove(app_engine, "before_cursor_execute", _before_cursor_execute)

        # 预加载索引是 1 次；若仍是 N+1 这里会是 30+。给少量浮动余量（<5）。
        assert counter["n"] < 5, counter


# ============================================================
# 性能：到期扫描的事件加载（每合同全表 → 一次加载 + 分组复用）
# ============================================================


class TestScanEventIndexConsistency:
    def _seed(self, db_session, **kwargs) -> ExistingContract:
        row = ExistingContract(
            customer_name=kwargs.get("customer_name", "客户Y"),
            contract_name=kwargs["contract_name"],
            expiry_date=kwargs["expiry_date"],
            status=kwargs.get("status", "active"),
            ownership=kwargs.get("ownership", "ours"),
        )
        db_session.add(row)
        db_session.commit()
        return row

    def _own_events(self, db_session) -> list[MonitorEvent]:
        return list(
            db_session.scalars(
                select(MonitorEvent).where(
                    MonitorEvent.event_type == "renewal",
                    MonitorEvent.source_group == "internal",
                )
            ).all()
        )

    def test_scan_groups_events_per_contract(self, db_session):
        """多合同批量扫描：每份合同的事件互不串，重复扫描刷新而非新增，失守只归档对应行。"""
        rows = [
            self._seed(db_session, contract_name=f"批量{i}", expiry_date=date.today() + timedelta(days=10 + i))
            for i in range(6)
        ]

        first = run_renewal_scan(db_session)
        db_session.commit()
        assert first.created == 6
        assert first.archived == 0
        events = self._own_events(db_session)
        assert len(events) == 6
        assert len({e.raw_data["contract_id"] for e in events}) == 6

        second = run_renewal_scan(db_session)
        db_session.commit()
        assert second.created == 0
        assert second.updated == 6
        assert second.archived == 0

        # 前三份推到失守：只归档这三份的事件，其余仍活跃
        for row in rows[:3]:
            row.expiry_date = date.today() - timedelta(days=100)
        db_session.commit()
        third = run_renewal_scan(db_session)
        db_session.commit()
        assert third.archived == 3
        assert third.created == 0

        archived = [
            e for e in self._own_events(db_session)
            if any(m.kind == EventMarkKind.ARCHIVE.value for m in e.marks)
        ]
        active = [e for e in self._own_events(db_session) if e not in archived]
        assert len(archived) == 3
        assert len(active) == 3
        assert {e.raw_data["contract_id"] for e in archived} == {r.id for r in rows[:3]}
        assert {e.raw_data["contract_id"] for e in active} == {r.id for r in rows[3:]}
