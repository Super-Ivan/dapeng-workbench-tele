"""成员名单导入通道的测试。

除了「能导入」，这一组守住两条**这条通道存在的理由**：

1. **小组自动创建** —— 名单就是权威。若实现成"小组不存在就报错"，
   生产上第一次导入必然全军覆没（工作台是空库，一个组都没有）。
2. **幂等** —— 名单是月度/季度重复导入的，第 2 次起必须「无变化」且不产生写入。

以及与客户导入刻意不同的一点：**不做删除**（名单可能是部分导出，
误停用会让客户归属凭空消失）。这条用测试钉住，防止以后被"顺手加上清理逻辑"。
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.models.org import Group, Manager
from app.services.org_import import build_report, apply_report


def _write_csv(path: Path, rows: list[list[str]], *, encoding: str = "utf-8-sig") -> Path:
    with path.open("w", encoding=encoding, newline="") as handle:
        csv.writer(handle).writerows(rows)
    return path


def _rows() -> list[list[str]]:
    return [
        ["姓名", "所属小组", "联系电话"],  # 工作台不关心「联系电话」
        ["张三", "政企一组", "13800000001"],
        ["李四", "政企一组", "13800000002"],
        ["王五", "政企二组", "13800000003"],
    ]


def test_dry_run_does_not_touch_database(db_session, tmp_path) -> None:
    """⚠️ 缺省不写库：解析阶段不能有任何写入。"""
    path = _write_csv(tmp_path / "managers.csv", _rows())

    report, prepared = build_report(db_session, path)

    assert report.created == 3
    assert report.applied is False
    assert db_session.scalar(select(func.count()).select_from(Manager)) == 0
    assert db_session.scalar(select(func.count()).select_from(Group)) == 0


def test_creates_missing_groups_and_assigns_members(db_session, tmp_path) -> None:
    """空库上第一次导入：小组必须被自动创建，成员归属正确。

    若写成"小组不存在就报错"，生产上第一次导入会全军覆没 ——
    工作台这时一个组都没有。
    """
    path = _write_csv(tmp_path / "managers.csv", _rows())

    report, prepared = build_report(db_session, path)
    assert set(report.groups_to_create) == {"政企一组", "政企二组"}
    assert report.groups_matched == []

    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    groups = {
        group.name: sorted(member.name for member in group.managers)
        for group in db_session.execute(select(Group)).scalars()
    }
    assert groups == {"政企一组": ["张三", "李四"], "政企二组": ["王五"]}


def test_existing_group_is_reused(db_session, tmp_path) -> None:
    """已有同名小组时复用它，不重复建。"""
    db_session.add(Group(name="政企一组"))
    db_session.commit()

    path = _write_csv(tmp_path / "managers.csv", _rows())
    report, _ = build_report(db_session, path)

    assert report.groups_to_create == ["政企二组"]
    assert report.groups_matched == ["政企一组"]


def test_idempotent(db_session, tmp_path) -> None:
    """⚠️ 第 2 次导入必须「无变化」且不产生写入。"""
    path = _write_csv(tmp_path / "managers.csv", _rows())

    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    report2, prepared2 = build_report(db_session, path)
    apply_report(db_session, report2, prepared2, actor="test")
    db_session.commit()

    assert report2.created == 0
    assert report2.updated == 0
    assert report2.unchanged == 3
    assert db_session.scalar(select(func.count()).select_from(Manager)) == 3


def test_group_change_counts_as_update(db_session, tmp_path) -> None:
    """换组要算一次「更新」—— 否则"调岗了但报告说无变化"，用户不会去核实。"""
    db_session.add(Group(name="政企一组"))
    db_session.add(Group(name="政企二组"))
    # ⚠️ 必须显式 flush：`SessionLocal` 刻意关掉了 autoflush（见 app/database.py），
    # 不 flush 的话下面的 select 查不到刚 add 的行
    db_session.flush()
    group_one = db_session.execute(select(Group).where(Group.name == "政企一组")).scalar_one()
    db_session.add(Manager(name="张三", group_id=group_one.id))
    db_session.commit()

    rows = [["姓名", "所属小组"], ["张三", "政企二组"]]
    path = _write_csv(tmp_path / "move.csv", rows)
    report, prepared = build_report(db_session, path)

    assert report.updated == 1
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    manager = db_session.execute(select(Manager).where(Manager.name == "张三")).scalar_one()
    assert manager.group.name == "政企二组"


def test_manager_without_group_is_allowed(db_session, tmp_path) -> None:
    """小组列缺失/为空时不报错 —— 该成员落到「未分组」，之后可以在界面上补。"""
    rows = [["姓名"], ["张三"]]
    path = _write_csv(tmp_path / "nogroup.csv", rows)

    report, prepared = build_report(db_session, path)
    assert report.skipped == 0
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    manager = db_session.execute(select(Manager).where(Manager.name == "张三")).scalar_one()
    assert manager.group_id is None


def test_missing_name_and_duplicate_are_reported(db_session, tmp_path) -> None:
    rows = _rows() + [
        ["", "政企二组", ""],
        ["张三", "政企一组", ""],
    ]
    path = _write_csv(tmp_path / "managers.csv", rows)

    report, _ = build_report(db_session, path)

    blocking = report.blocking_issues
    assert len(blocking) == 2
    assert report.skipped == 2
    # `_rows()` 是表头 + 3 行数据，追加的 2 行落在第 5、6 行
    assert {item.row_number for item in blocking} == {5, 6}


def test_does_not_deactivate_missing_managers(db_session, tmp_path) -> None:
    """⚠️ **名单里没有的人不得被停用**。

    名单可能是"部分导出"（例如只导了某几个组），而误停用会让客户的归属凭空消失，
    风险远大于收益。需要停用请在界面上手工处理。
    """
    db_session.add(Manager(name="已离职的老王", is_active=True))
    db_session.commit()

    path = _write_csv(tmp_path / "managers.csv", _rows())
    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="test")
    db_session.commit()

    veteran = db_session.execute(
        select(Manager).where(Manager.name == "已离职的老王")
    ).scalar_one()
    assert veteran.is_active is True, "名单未提及的人不该被自动停用"
    assert db_session.scalar(select(func.count()).select_from(Manager)) == 4


def test_unrecognized_columns_are_listed(db_session, tmp_path) -> None:
    path = _write_csv(tmp_path / "managers.csv", _rows())
    report, _ = build_report(db_session, path)
    assert report.unrecognized_columns == ["联系电话"]


def test_map_override_works(db_session, tmp_path) -> None:
    """列名与别名表对不上时，`--map` 能救回来。"""
    rows = [["工号", "成员"], ["A001", "张三"]]
    path = _write_csv(tmp_path / "odd.csv", rows)

    report, prepared = build_report(db_session, path, overrides={"成员": "name"})

    assert report.created == 1
    assert prepared[0]["name"] == "张三"


def test_missing_name_column_raises_with_hint(db_session, tmp_path) -> None:
    path = _write_csv(tmp_path / "bad.csv", [["列一", "列二"], ["a", "b"]])
    with pytest.raises(ValueError, match="--map"):
        build_report(db_session, path)


def test_audit_written_once(db_session, tmp_path) -> None:
    from app.models.audit import AuditLog

    path = _write_csv(tmp_path / "managers.csv", _rows())
    report, prepared = build_report(db_session, path)
    apply_report(db_session, report, prepared, actor="cli:test")
    db_session.commit()

    entries = (
        db_session.execute(select(AuditLog).where(AuditLog.action == "org_import"))
        .scalars()
        .all()
    )
    assert len(entries) == 1
    assert entries[0].after_json["created"] == 3
    assert set(entries[0].after_json["groups_created"]) == {"政企一组", "政企二组"}


def test_report_lists_groups_to_create(db_session, tmp_path) -> None:
    """报告要显式列出将新建的小组 —— 否则用户看到组数变多会以为导错了。"""
    path = _write_csv(tmp_path / "managers.csv", _rows())
    report, _ = build_report(db_session, path)
    text = report.render()

    assert "将新建的小组" in text
    assert "政企一组" in text
    assert "试运行" in text
