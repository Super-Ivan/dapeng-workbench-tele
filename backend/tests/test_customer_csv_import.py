"""客户 CSV 导入/模板（HTTP 通道）测试。

覆盖点：模板可下（BOM + 表头 + 1 行示例）、幂等 upsert by 直营码、
非空字段更新、板块多值与未匹配板块报错、客户经理按名解析与未匹配报错、
主归属不变式、行级错误不整批回滚、审计、重点客户只增不减。
"""

from __future__ import annotations

import csv
import io

from sqlalchemy import select

from app.models.customer import Customer, CustomerSector, Sector
from app.services.customer_csv import split_sector_names

from .conftest import TEST_PASSWORD  # noqa: F401 —— 触发 conftest 环境注入

HEADER = "直营码,客户名,板块,客户经理,区县,服务中心,重点客户,联系人,电话,地址,备注"
_COLUMNS = HEADER.split(",")


def _row(**kw) -> str:
    """按模板列序拼一行；未给的列留空，避免手数逗号出错。"""
    return ",".join(kw.get(column, "") for column in _COLUMNS)


def _body(rows: list[str], header: str = HEADER) -> bytes:
    return ("\ufeff" + header + "\n" + "\n".join(rows) + "\n").encode("utf-8")


def _import(api, rows: list[str], header: str = HEADER):
    return api.post(
        "/api/customers/import",
        files={"file": ("customers.csv", _body(rows, header), "text/csv")},
    )


def _customer(db_session, code: str) -> Customer | None:
    return (
        db_session.execute(select(Customer).where(Customer.direct_sales_code == code))
        .scalars()
        .first()
    )


def _sector_names_of(db_session, customer_id: int) -> tuple[set[str], str | None]:
    rows = db_session.execute(
        select(Sector.name, CustomerSector.is_primary)
        .join(Sector, Sector.id == CustomerSector.sector_id)
        .where(CustomerSector.customer_id == customer_id)
    ).all()
    names = {name for name, _ in rows}
    primary = next((name for name, is_primary in rows if is_primary), None)
    return names, primary


# ============================================================
# 模板
# ============================================================


class TestCustomerTemplate:
    def test_template_is_bom_csv(self, api):
        resp = api.get("/api/customers/import-template")
        assert resp.status_code == 200, resp.text
        assert "text/csv" in resp.headers["content-type"]
        assert "customers-template.csv" in resp.headers["content-disposition"]
        assert resp.text.startswith("\ufeff")

        lines = resp.text.lstrip("\ufeff").splitlines()
        assert lines[0] == HEADER
        assert len(lines) == 2, "模板应恰好含 1 行示例"
        example = next(csv.reader(io.StringIO(lines[1])))
        assert len(example) == len(_COLUMNS)

    def test_split_sector_names_unit(self):
        assert split_sector_names("海洋经济|文旅升级") == ["海洋经济", "文旅升级"]
        assert split_sector_names("甲、乙，丙,丁") == ["甲", "乙", "丙", "丁"]
        assert split_sector_names(" 甲 、 乙 | 丙 ") == ["甲", "乙", "丙"]
        assert split_sector_names("") == []
        assert split_sector_names(None) == []


# ============================================================
# 新建 / 更新 / 幂等
# ============================================================


class TestCustomerImportUpsert:
    def test_create_then_repeat_is_idempotent(self, api, seed_org, db_session):
        row = _row(
            直营码="CSV001",
            客户名="示例客户一",
            板块="文旅升级",
            客户经理="张三",
            区县="示例新区局",
            服务中心="示例服务中心",
            重点客户="是",
            联系人="联系人甲",
            电话="13800000000",
            地址="地址甲",
            备注="备注甲",
        )
        first = _import(api, [row])
        assert first.status_code == 200, first.text
        body = first.json()
        assert body["created"] == 1
        assert body["updated"] == 0
        assert body["failed"] == 0

        db_session.expire_all()
        customer = _customer(db_session, "CSV001")
        assert customer is not None
        assert customer.name == "示例客户一"
        assert customer.district == "示例新区局"
        assert customer.manager_id == seed_org["manager_ids"][0]
        assert customer.is_key_customer is True

        names, primary = _sector_names_of(db_session, customer.id)
        assert names == {"文旅升级"}
        assert primary == "文旅升级"

        # 同一份文件再导 → 0 新建 / 0 更新 / 跳过
        second = _import(api, [row]).json()
        assert second["created"] == 0
        assert second["updated"] == 0
        assert second["skipped"] == 1

    def test_update_non_empty_fields_only(self, api, seed_org, db_session):
        _import(api, [_row(直营码="CSV002", 客户名="旧名", 联系人="旧联系人", 地址="旧地址")])
        db_session.expire_all()
        original = _customer(db_session, "CSV002")
        original_id = original.id

        # 只改名，联系方式留空 → 不得被洗掉
        result = _import(api, [_row(直营码="CSV002", 客户名="新名")]).json()
        assert result["updated"] == 1

        db_session.expire_all()
        updated = _customer(db_session, "CSV002")
        assert updated.id == original_id
        assert updated.name == "新名"
        assert updated.contact_person == "旧联系人"
        assert updated.address == "旧地址"

    def test_key_customer_only_ever_added(self, api, seed_org, db_session):
        """写「是」标上；再写「否」不取消（双源字段只增不减）。"""
        _import(api, [_row(直营码="CSV003", 客户名="重点客户", 重点客户="是")])
        _import(api, [_row(直营码="CSV003", 客户名="重点客户", 重点客户="否")])

        db_session.expire_all()
        customer = _customer(db_session, "CSV003")
        assert customer.is_key_customer is True
        assert "crm" in (customer.key_customer_source or "")


# ============================================================
# 板块 / 经理解析与行级错误
# ============================================================


class TestCustomerImportRowErrors:
    def test_multi_sector_and_primary_is_first(self, api, seed_org, db_session):
        result = _import(
            api,
            [_row(直营码="CSV010", 客户名="多板块客户", 板块="海洋经济|文旅升级")],
        ).json()
        assert result["created"] == 1

        db_session.expire_all()
        customer = _customer(db_session, "CSV010")
        names, primary = _sector_names_of(db_session, customer.id)
        assert names == {"海洋经济", "文旅升级"}
        assert primary == "海洋经济", "列表中第一个板块为主归属"

        # 主归属不变式：至多一条 is_primary
        links = db_session.execute(
            select(CustomerSector).where(CustomerSector.customer_id == customer.id)
        ).scalars().all()
        assert sum(1 for link in links if link.is_primary) == 1

    def test_reimport_switches_primary_and_drops_removed(self, api, seed_org, db_session):
        """板块列非空 = 替换：移出的板块删除，新的第一个成为主归属。"""
        _import(api, [_row(直营码="CSV011", 客户名="换板块客户", 板块="海洋经济|文旅升级")])
        result = _import(api, [_row(直营码="CSV011", 客户名="换板块客户", 板块="文旅升级")]).json()
        assert result["updated"] == 1

        db_session.expire_all()
        customer = _customer(db_session, "CSV011")
        names, primary = _sector_names_of(db_session, customer.id)
        assert names == {"文旅升级"}
        assert primary == "文旅升级"

    def test_unmatched_sector_fails_row_and_is_listed(self, api, seed_org, db_session):
        resp = _import(
            api,
            [
                _row(直营码="CSV020", 客户名="正常客户", 板块="海洋经济"),
                _row(直营码="CSV021", 客户名="坏板块客户", 板块="不存在的板块"),
            ],
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["failed"] == 1
        assert body["unmatched_sectors"] == ["不存在的板块"]
        assert body["errors"][0]["row"] == 3
        assert "板块不存在" in body["errors"][0]["reason"]

        db_session.expire_all()
        assert _customer(db_session, "CSV021") is None
        assert _customer(db_session, "CSV020") is not None, "坏行不影响其余行入库"

    def test_unmatched_manager_fails_row_and_is_listed(self, api, seed_org, db_session):
        body = _import(
            api,
            [_row(直营码="CSV030", 客户名="坏经理客户", 客户经理="查无此人")],
        ).json()
        assert body["created"] == 0
        assert body["failed"] == 1
        assert body["unmatched_managers"] == ["查无此人"]
        assert "客户经理" in body["errors"][0]["reason"]

    def test_missing_required_and_duplicate_code(self, api, seed_org, db_session):
        body = _import(
            api,
            [
                _row(客户名="缺编码"),
                _row(直营码="CSV040", 客户名="重复甲"),
                _row(直营码="CSV040", 客户名="重复乙"),
            ],
        ).json()
        assert body["created"] == 1
        assert body["failed"] == 2
        reasons = {error["row"]: error["reason"] for error in body["errors"]}
        assert "缺少直营码" in reasons[2]
        assert "重复" in reasons[4]

    def test_bad_header_rejected_whole_file(self, api, seed_org):
        resp = _import(api, ["x,y"], header="直营码,区县")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["failed"] == 1
        assert "表头" in body["errors"][0]["reason"]


# ============================================================
# 审计
# ============================================================


def test_import_writes_single_audit(api, seed_org, audit_reader):
    _import(api, [_row(直营码="CSV050", 客户名="审计客户", 板块="海洋经济")])
    entries = [row for row in audit_reader() if row["action"] == "customer_import"]
    assert entries
    assert entries[-1]["entity_type"] == "customer_import"
    assert entries[-1]["after"]["created"] == 1
