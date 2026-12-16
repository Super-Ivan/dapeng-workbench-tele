"""生产客户清单导入通道的测试。

对应 `app/services/customer_import.py` 与 `app/scripts/import_customers.py`。
这一组要守住的核心不是"能导入"，而是**四条不变式**：

1. **缺省不写库** —— 不加 `--apply` 时数据库必须一字未改。这是"默认安全"的全部意义：
   生产导入不可逆，忘了加参数只能打印报告。
2. **字段权属** —— 上游字段覆盖、`is_key_customer` **只增不减**、
   本地字段（联系人/电话/地址/备注）导入时保留。
3. **幂等** —— 同一文件导入 N 次，第 2 次起必须「无变化」且不产生任何写入。
4. **问题行不得静默** —— 缺编码/缺名称/重复编码的行必须被跳过并**指明 Excel 行号**；
   而单字段看不懂（如「是否重点客户」写了奇怪的词）**不该丢掉整个客户**。
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models.customer import Customer
from app.models.org import Manager
from app.services.customer_import import (
    FIELD_ALIASES,
    apply_report,
    build_report,
)
from app.services.tabular_import import normalize_header, resolve_mapping

REAL_HEADER = [
    "直销编码",
    "直销客户名称",
    "区县局",
    "营服中心",
    "直销人员",
    "是否重点客户",
    "客户经理",
    "是否有效",  # 工作台不关心的列
    "更新日期",
]


def _write_csv(path: Path, rows: list[list[str]], *, encoding: str = "utf-8-sig") -> Path:
    with path.open("w", encoding=encoding, newline="") as handle:
        csv.writer(handle).writerows(rows)
    return path


def _sample_rows() -> list[list[str]]:
    return [
        REAL_HEADER,
        ["DPX001", "某某科技公司", "示范新区局", "示范政企", "李工", "是", "张三", "Y", "2026-08-01"],
        ["DPX002", "某某海洋工程", "示范新区局", "工业物流文旅", "王工", "否", "李四", "Y", "2026-08-01"],
        ["DPX003", "某某文旅公司", "示范新区局", "工业物流文旅", "张工", "Y", "王五", "Y", "2026-08-02"],
    ]


@pytest.fixture
def manager(db_session) -> Manager:
    """一个真实存在的客户经理，用于验证「姓名 → id」的解析。"""
    row = Manager(name="张三", sort_order=1)
    db_session.add(row)
    db_session.commit()
    return row


# ============================================================
# 列映射
# ============================================================


def test_resolve_mapping_recognizes_real_export() -> None:
    """真实 CRM 导出的 7 列必须全部自动识别，零配置即可导入。"""
    mapping, unrecognized = resolve_mapping(REAL_HEADER, FIELD_ALIASES)

    assert mapping["direct_sales_code"] == 0
    assert mapping["name"] == 1
    assert mapping["district"] == 2
    assert mapping["service_center"] == 3
    assert mapping["direct_sales_person"] == 4
    assert mapping["is_key_customer"] == 5
    assert mapping["manager_name"] == 6
    # 工作台不关心的列如实列出，但**不报错** —— 真实导出常带这类列
    assert unrecognized == ["是否有效", "更新日期"]


def test_resolve_mapping_override_beats_auto() -> None:
    """`--map` 优先级高于自动识别（列名变了、或自动认错时用它）。"""
    header = ["编码", "客户全称", "客户经理"]
    mapping, _ = resolve_mapping(header, FIELD_ALIASES, {"客户全称": "name"})
    assert mapping["name"] == 1


def test_resolve_mapping_rejects_unknown_target() -> None:
    with pytest.raises(ValueError, match="不存在"):
        resolve_mapping(REAL_HEADER, FIELD_ALIASES, {"直销编码": "not_a_field"})


def test_resolve_mapping_rejects_missing_column() -> None:
    with pytest.raises(ValueError, match="不在表头"):
        resolve_mapping(REAL_HEADER, FIELD_ALIASES, {"不存在的列": "name"})


def test_header_normalization_handles_fullwidth_and_case() -> None:
    """列名归一：全角括号、大小写、下划线、空格都要能对上。"""
    assert normalize_header("Direct_Sales_Code") == "directsalescode"
    assert normalize_header("　直销编码　") == "直销编码"
    assert normalize_header("客户名称（全称）") == "客户名称(全称)"


def test_every_alias_target_is_a_real_field() -> None:
    """别名表里的目标字段必须都能落到模型上 —— 打错字在这里就暴露，而不是运行时。"""
    columns = {column.name for column in Customer.__table__.columns}
    allowed = columns | {"manager_name"}
    unknown = set(FIELD_ALIASES) - allowed
    assert not unknown, f"别名表里有模型上不存在的字段：{unknown}"


# ============================================================
# 缺省不写库
# ============================================================


def test_dry_run_does_not_touch_database(db_session, tmp_path, manager) -> None:
    """⚠️ 最重要的一条：解析阶段不能有任何写入。"""
    path = _write_csv(tmp_path / "list.csv", _sample_rows())

    report, prepared = build_report(db_session, path)

    assert report.created == 3
    assert report.applied is False
    # 没有显式 apply，库里必须一条都没有
    assert db_session.scalar(select(func.count()).select_from(Customer)) == 0
    assert len(prepared) == 3


# ============================================================
# 问题行
# ============================================================


def test_skips_rows_without_code_or_name(db_session, tmp_path) -> None:
    """缺编码 / 缺名称的行必须跳过，且**指明 Excel 行号**（用户要拿着去改）。"""
    rows = _sample_rows() + [
        ["", "没有编码的客户", "示范新区局", "示范政企", "李工", "否", "", "Y", ""],
        ["DPX900", "", "示范新区局", "示范政企", "李工", "否", "", "Y", ""],
    ]
    path = _write_csv(tmp_path / "list.csv", rows)

    report, _ = build_report(db_session, path)

    blocking = report.blocking_issues
    assert len(blocking) == 2
    assert report.skipped == 2
    # 表头是第 1 行，所以两条问题行是第 5、第 6 行
    assert {item.row_number for item in blocking} == {5, 6}
    assert all(item.skipped for item in blocking)


def test_duplicate_code_in_file_is_reported_with_both_lines(db_session, tmp_path) -> None:
    rows = _sample_rows() + [
        ["DPX001", "重复编码的客户", "示范新区局", "示范政企", "李工", "否", "", "Y", ""],
    ]
    path = _write_csv(tmp_path / "list.csv", rows)

    report, _ = build_report(db_session, path)

    assert len(report.blocking_issues) == 1
    message = report.blocking_issues[0].describe()
    assert "DPX001" in message
    assert "第 2 行" in message, "应当指出首次出现的行号，否则用户不知道该留哪一行"


def test_unrecognized_key_customer_value_warns_but_keeps_row(db_session, tmp_path) -> None:
    """单字段看不懂**不该丢掉整个客户** —— 名称与经理都是有价值的信息。"""
    rows = _sample_rows() + [
        ["DPX004", "写法不规范的客户", "示范新区局", "示范政企", "周工", "可能是重点", "", "Y", ""],
    ]
    path = _write_csv(tmp_path / "list.csv", rows)

    report, prepared = build_report(db_session, path)

    assert report.skipped == 0, "该行仍应导入"
    assert len(report.field_warnings) == 1
    assert not report.field_warnings[0].skipped
    assert any(item["code"] == "DPX004" for item in prepared)
    # 看不懂就按保守值处理：不设为重点
    assert next(i for i in prepared if i["code"] == "DPX004")["is_key_customer"] is None


def test_blank_rows_are_skipped_silently(db_session, tmp_path) -> None:
    """整行空白（Excel 末尾常见）不算问题，也不该进 prepared。"""
    rows = _sample_rows() + [["", "", "", "", "", "", "", "", ""]]
    path = _write_csv(tmp_path / "list.csv", rows)

    report, prepared = build_report(db_session, path)

    assert report.issues == []
    assert report.skipped == 0
    assert len(prepared) == 3


def test_missing_required_column_raises_with_hint(db_session, tmp_path) -> None:
    """连必需列都认不出时要**明确报错并给 --map 的例子**，而不是导入一堆空客户。"""
    path = _write_csv(tmp_path / "list.csv", [["列一", "列二"], ["a", "b"]])
    with pytest.raises(ValueError, match="--map"):
        build_report(db_session, path)


# ============================================================
# 经理解析
# ============================================================


def test_unknown_manager_warns_and_leaves_field_empty(db_session, tmp_path, manager) -> None:
    """经理查不到 → 置空 + 警告，**不阻止导入**。

    新入职的经理还没进工作台组织表是完全正常的事；为此让整批失败不可接受。
    """
    path = _write_csv(tmp_path / "list.csv", _sample_rows())

    report, prepared = build_report(db_session, path)

    assert report.unknown_managers == {"李四": 1, "王五": 1}
    matched = next(item for item in prepared if item["code"] == "DPX001")
    assert matched["manager_id"] == manager.id
    unmatched = next(item for item in prepared if item["code"] == "DPX002")
    assert unmatched["manager_id"] is None


# ============================================================
# 写入语义
# ============================================================


def test_apply_creates_then_is_idempotent(db_session, tmp_path, manager) -> None:
    """⚠️ 幂等：第 2 次导入必须「无变化」，且不产生任何写入。"""
    path = _write_csv(tmp_path / "list.csv", _sample_rows())

    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()
    assert report.created == 3

    report2, prepared2 = build_report(db_session, path)
    apply_report(db_session, report2, prepared2, actor="test")
    db_session.commit()

    assert report2.created == 0
    assert report2.updated == 0
    assert report2.unchanged == 3
    assert db_session.scalar(select(func.count()).select_from(Customer)) == 3


def test_upstream_fields_are_overwritten(db_session, tmp_path, manager) -> None:
    """上游字段（名称/区县/营服/直销人员）导入时覆盖 —— CRM 是权威源。"""
    path = _write_csv(tmp_path / "list.csv", _sample_rows())
    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    # 上游改了名称
    rows = _sample_rows()
    rows[1][1] = "某某科技公司（已更名）"
    path2 = _write_csv(tmp_path / "list2.csv", rows)
    report2, prepared2 = build_report(db_session, path2)
    apply_report(db_session, report2, prepared2, actor="test")
    db_session.commit()

    customer = db_session.execute(
        select(Customer).where(Customer.direct_sales_code == "DPX001")
    ).scalar_one()
    assert customer.name == "某某科技公司（已更名）"
    assert report2.updated == 1


def test_key_customer_is_additive_only(db_session, tmp_path, manager) -> None:
    """⚠️ 双源字段**只增不减**（Customer 模型的字段权属约定）。

    清单这次写「否」不代表取消 —— 工作台上人工标的重点不该被上游一次"这列没写"抹掉。
    """
    path = _write_csv(tmp_path / "list.csv", _sample_rows())
    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    rows = _sample_rows()
    rows[1][5] = "否"  # DPX001 由「是」改「否」
    path2 = _write_csv(tmp_path / "list2.csv", rows)
    report2, prepared2 = build_report(db_session, path2)
    apply_report(db_session, report2, prepared2, actor="test")
    db_session.commit()

    customer = db_session.execute(
        select(Customer).where(Customer.direct_sales_code == "DPX001")
    ).scalar_one()
    assert customer.is_key_customer is True, "上游标「否」不得取消已有重点标记"


def test_local_fields_are_preserved_when_absent_from_list(db_session, tmp_path, manager) -> None:
    """本地字段（工作台上人工填的联系人/电话）不该被清单抹掉。

    真实导出**没有**联系人/电话/地址这几列，所以导入必须"不碰"它们 ——
    若实现成"清空未提供的字段"，用户手工补的资料会在每次导入后消失。
    """
    path = _write_csv(tmp_path / "list.csv", _sample_rows())
    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    customer = db_session.execute(
        select(Customer).where(Customer.direct_sales_code == "DPX001")
    ).scalar_one()
    customer.contact_person = "王主任"
    customer.contact_phone = "13800000000"
    customer.local_note = "已在 8 月上门拜访"
    db_session.commit()

    report2, prepared2 = build_report(db_session, path)
    apply_report(db_session, report2, prepared2, actor="test")
    db_session.commit()
    db_session.refresh(customer)

    assert customer.contact_person == "王主任"
    assert customer.contact_phone == "13800000000"
    assert customer.local_note == "已在 8 月上门拜访"


def test_audit_written_once_per_import(db_session, tmp_path, manager) -> None:
    """审计只写**一条汇总**，不逐行写 —— 287 行会把审计表淹没。"""
    from app.models.audit import AuditLog

    path = _write_csv(tmp_path / "list.csv", _sample_rows())
    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="cli:test")
    db_session.commit()

    entries = (
        db_session.execute(select(AuditLog).where(AuditLog.action == "customer_import"))
        .scalars()
        .all()
    )
    assert len(entries) == 1
    assert entries[0].actor == "cli:test"
    assert entries[0].after_json["created"] == 3
    assert entries[0].after_json["sha256"] == report.file_sha256


def test_demo_data_detected(db_session, tmp_path, manager) -> None:
    """生产库里混进演示客户时必须提示（编码以 DPC 开头即为演示数据）。"""
    db_session.add(Customer(direct_sales_code="DPC001", name="演示客户", data_source="demo"))
    db_session.commit()

    path = _write_csv(tmp_path / "list.csv", _sample_rows())
    report, _ = build_report(db_session, path)

    assert report.demo_rows_present == 1
    assert "演示客户" in report.render()


# ============================================================
# 编码与文件类型
# ============================================================


def test_gbk_csv_is_read(db_session, tmp_path, manager) -> None:
    """中文 Windows 的 Excel 常存成 GBK —— 必须能读，否则用户只看到一句"编码错误"。"""
    path = _write_csv(tmp_path / "gbk.csv", _sample_rows(), encoding="gbk")

    report, prepared = build_report(db_session, path)

    assert report.created == 3
    assert prepared[0]["values"]["name"] == "某某科技公司"


def test_unsupported_suffix_raises(db_session, tmp_path) -> None:
    path = tmp_path / "list.json"
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="不支持的文件类型"):
        build_report(db_session, path)


def test_xlsx_without_openpyxl_gives_install_hint(db_session, tmp_path) -> None:
    """没装 openpyxl 时给的是**安装指引**，不是一段 ModuleNotFoundError 堆栈。"""
    path = tmp_path / "list.xlsx"
    path.write_bytes(b"not a real workbook")

    try:
        import openpyxl  # noqa: F401
    except ImportError:
        with pytest.raises(RuntimeError, match="pip install openpyxl"):
            build_report(db_session, path)
    else:
        # 装了 openpyxl 时这个文件不是合法工作簿，应当是解析错误而不是缺库错误
        with pytest.raises(Exception):
            build_report(db_session, path)


def test_missing_file_raises(db_session, tmp_path) -> None:
    with pytest.raises(FileNotFoundError, match="找不到文件"):
        build_report(db_session, tmp_path / "nope.csv")


# ============================================================
# 报告可读性
# ============================================================


def test_report_separates_blocking_from_warnings(db_session, tmp_path) -> None:
    """报告必须把「需修正（不导入）」与「提醒（仍导入）」分开 —— 否则
    "跳过 3 条"与"问题 4 条"并列会让人发懵。
    """
    rows = _sample_rows() + [
        ["", "没编码", "", "", "", "否", "", "", ""],
        ["DPX007", "重点写法怪", "", "", "", "可能吧", "", "", ""],
    ]
    path = _write_csv(tmp_path / "list.csv", rows)

    report, _ = build_report(db_session, path)
    text = report.render()

    assert "需修正" in text
    assert "提醒" in text
    assert "这些行不会导入" in text
    assert "行仍会导入" in text
    assert "试运行" in text


def test_report_warns_loudly_when_most_managers_unmatched(db_session, tmp_path) -> None:
    """⚠️ 空库上导入的陷阱：组织表没建 → 所有客户的经理都被静默置空。

    未匹配比例高时必须给出显著警告，否则用户会 `--apply` 拿到一份
    "客户都在、经理全空"的数据却不知道哪里错了。
    """
    path = _write_csv(tmp_path / "list.csv", _sample_rows())

    report, _ = build_report(db_session, path)
    text = report.render()

    assert "未匹配比例很高" in text
    assert "组织表" in text
