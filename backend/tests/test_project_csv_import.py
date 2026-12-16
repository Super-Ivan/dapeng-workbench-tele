"""项目池 CSV 导入/导出/模板 + JSON 备份/恢复测试。

对齐本次改造的目标接口：

| 方法 | 路径 | 语义 |
|------|------|------|
| GET  | /api/monitor/projects/template | CSV 模板（表头 + 1 行示例） |
| GET  | /api/monitor/projects/export   | 当前池 CSV |
| POST | /api/monitor/projects/import   | CSV 逐行幂等 upsert（业务键=项目名） |
| GET  | /api/monitor/projects/backup   | JSON 备份（含 region / id） |
| POST | /api/monitor/projects/restore  | JSON 全量恢复（覆盖式替换） |

覆盖点：往返一致（多值 `|`、中文阶段）、幂等、行级错误不整批回滚、
板块归属、列数不一致不 500、JSON 备份/恢复回归。
"""

from __future__ import annotations

import csv
import io

from sqlalchemy import func, select

from app.models import Project, Sector
from app.services.monitor import _split_multi_cell

from .conftest import TEST_PASSWORD  # noqa: F401 —— 触发 conftest 环境注入

_HEADER = "项目名,优先级,板块,阶段,简述,别名,地理锚点,主体锚点"


def _csv_body(rows: list[str], header: str = _HEADER) -> bytes:
    return ("\ufeff" + header + "\n" + "\n".join(rows) + "\n").encode("utf-8")


def _import(api, rows: list[str], header: str = _HEADER):
    return api.post(
        "/api/monitor/projects/import",
        files={"file": ("projects.csv", _csv_body(rows, header), "text/csv")},
    )


def _import_text(api, text: str):
    return api.post(
        "/api/monitor/projects/import",
        files={"file": ("projects.csv", text.encode("utf-8"), "text/csv")},
    )


def _find_project(db_session, name: str) -> Project | None:
    return (
        db_session.execute(select(Project).where(Project.name == name))
        .scalars()
        .first()
    )


# ============================================================
# 模板
# ============================================================


class TestProjectTemplate:
    def test_template_is_bom_csv_without_any_project(self, api, db_session):
        """模板是静态的：池内无项目也能下载，且带 BOM（Excel 不乱码）。"""
        assert db_session.execute(select(func.count(Project.id))).scalar_one() == 0

        resp = api.get("/api/monitor/projects/template")
        assert resp.status_code == 200, resp.text
        assert "text/csv" in resp.headers["content-type"]
        assert "projects-template.csv" in resp.headers["content-disposition"]

        assert resp.text.startswith("\ufeff")
        body = resp.text.lstrip("\ufeff")
        lines = body.splitlines()
        assert lines[0] == _HEADER
        assert len(lines) == 2, "模板应恰好含 1 行示例"

        # 示例行必须与表头同列数
        example = next(csv.reader(io.StringIO(lines[1])))
        assert len(example) == len(_HEADER.split(","))


# ============================================================
# 导入 / 导出往返
# ============================================================


class TestProjectCsvRoundTrip:
    def test_export_import_roundtrip_multi_and_stage(self, api, seed_org, db_session):
        """导出 → 导入往返一致：多值列 `|` 与中文阶段都不丢。"""
        row = "项目甲,A,海洋经济,在建,示例简述,别名甲|别名乙,中心街道|示范街道,建设方甲|运营方乙"
        first = _import(api, [row])
        assert first.status_code == 200, first.text
        assert first.json()["created"] == 1

        # 落库校验：阶段存枚举值、多值列存列表、板块按名解析
        project = _find_project(db_session, "项目甲")
        assert project is not None
        sector = db_session.execute(
            select(Sector).where(Sector.name == "海洋经济")
        ).scalars().first()
        assert project.sector_id == sector.id
        assert project.stage == "construction"
        assert project.aliases == ["别名甲", "别名乙"]
        assert project.geography_anchors == ["中心街道", "示范街道"]
        assert project.entity_anchors == ["建设方甲", "运营方乙"]

        exported = api.get("/api/monitor/projects/export")
        assert exported.status_code == 200
        assert "text/csv" in exported.headers["content-type"]
        assert exported.text.startswith("\ufeff")
        body_lines = exported.text.lstrip("\ufeff").splitlines()
        assert body_lines[0] == _HEADER
        assert body_lines[1] == row

        # 原样回灌 → 不新建、不更新、跳过
        again = _import_text(api, exported.text)
        assert again.status_code == 200, again.text
        assert again.json()["created"] == 0
        assert again.json()["updated"] == 0
        assert again.json()["skipped"] == 1

    def test_repeat_import_is_idempotent(self, api, seed_org, db_session):
        """同 CSV 重复导入：0 新建 + 跳过，台账无重复行。"""
        row = "幂等项目,B,文旅升级,规划,,别名X,,主体X"
        assert _import(api, [row]).json()["created"] == 1
        second = _import(api, [row]).json()
        assert second["created"] == 0
        assert second["updated"] == 0
        assert second["skipped"] == 1

        count = db_session.execute(
            select(func.count(Project.id)).where(Project.name == "幂等项目")
        ).scalar_one()
        assert count == 1

    def test_non_empty_field_update(self, api, seed_org, db_session):
        """存在则更新非空字段：改名不改 id、空单元格不洗掉旧值。"""
        assert _import(api, ["更新项目,C,海洋经济,,,别名旧,,主体旧"]).json()["created"] == 1
        original = _find_project(db_session, "更新项目")
        original_id = original.id

        # 只给优先级与别名，其余留空 → 板块/阶段/主体保持
        result = _import(api, ["更新项目,A,,,,别名新|别名二,,"]).json()
        assert result["updated"] == 1
        assert result["created"] == 0

        db_session.expire_all()
        updated = _find_project(db_session, "更新项目")
        assert updated.id == original_id, "更新不应换 id"
        assert updated.priority == "A"
        assert updated.aliases == ["别名新", "别名二"]
        assert updated.entity_anchors == ["主体旧"], "空单元格不得洗掉已有值"
        assert updated.sector_id is not None


# ============================================================
# 行级错误 / 兼容性
# ============================================================


class TestProjectCsvRowErrors:
    def test_bad_rows_reported_others_imported(self, api, seed_org, db_session):
        """阶段非法 / 板块不存在 → 各自带行号报错，其余行照常入库。"""
        rows = [
            "有效项目,A,海洋经济,规划,,,,",
            "阶段非法项目,A,海洋经济,不存在的阶段,,,,",
            "板块非法项目,A,不存在的板块,在建,,,,",
        ]
        resp = _import(api, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["failed"] == 2

        reasons = {error["row"]: error["reason"] for error in body["errors"]}
        assert set(reasons) == {3, 4}
        assert "阶段" in reasons[3]
        assert "板块" in reasons[4]

        assert _find_project(db_session, "有效项目") is not None
        assert _find_project(db_session, "阶段非法项目") is None
        assert _find_project(db_session, "板块非法项目") is None

    def test_column_count_mismatch_is_row_error_not_500(self, api, seed_org, db_session):
        """列数多出 → 该行报错，不 500；正常行仍入库。"""
        rows = [
            "正常项目,A,海洋经济,在建,,,,",
            "多列项目,A,海洋经济,在建,述,别名,地理,主体,多出来的一列",
        ]
        resp = _import(api, rows)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 1
        assert body["failed"] == 1
        assert body["errors"][0]["row"] == 3
        assert "列数" in body["errors"][0]["reason"]
        assert _find_project(db_session, "正常项目") is not None
        assert _find_project(db_session, "多列项目") is None

    def test_bad_header_rejected_whole_file(self, api, seed_org):
        """缺列的表头是唯一「整批拒绝」的情况，且不 500。"""
        resp = _import(api, ["x,A"], header="项目名,优先级")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["created"] == 0
        assert body["failed"] == 1
        assert "表头" in body["errors"][0]["reason"]

    def test_missing_bom_still_parses(self, api, seed_org, db_session):
        """导入解析兼容无 BOM 文件。"""
        payload = (_HEADER + "\n无BOM项目,A,海洋经济,运营,,,,\n").encode("utf-8")
        resp = api.post(
            "/api/monitor/projects/import",
            files={"file": ("projects.csv", payload, "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 1
        assert _find_project(db_session, "无BOM项目") is not None

    def test_gbk_encoded_csv_parses_chinese_names(self, api, seed_org, db_session):
        """中文 Windows Excel 另存的 GBK CSV：解出中文项目名，不得静默乱码。

        回归：旧实现 `decode("utf-8-sig", errors="replace")` 会把 GBK 静默解成
        U+FFFD —— 项目名全乱**且不报错**、直接入库（与合同导入曾犯的是同一个错）。
        """
        payload = (_HEADER + "\n光电项目,A,海洋经济,在建,,,,\n").encode("gbk")
        resp = api.post(
            "/api/monitor/projects/import",
            files={"file": ("projects-gbk.csv", payload, "text/csv")},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["created"] == 1, resp.text

        db_session.expire_all()
        project = _find_project(db_session, "光电项目")
        assert project is not None, "GBK 文件里的中文项目名必须能解出"
        assert "\ufffd" not in project.name, "不得把 GBK 静默解成 U+FFFD"
        assert project.name == "光电项目"


# ============================================================
# 新增项目 → 板块归属（列表可见）
# ============================================================


def test_new_project_appears_with_sector(api, seed_org, db_session):
    """CSV 新增的项目出现在池中，且板块归属正确。"""
    _import(api, ["池中新项目,B,文旅升级,竣工,简述,别名甲,,主体甲"])

    listing = api.get("/api/monitor/projects")
    assert listing.status_code == 200
    item = next(
        (p for p in listing.json()["items"] if p["name"] == "池中新项目"), None
    )
    assert item is not None
    assert item["sector_name"] == "文旅升级"
    assert item["stage"] == "completed"
    assert item["priority"] == "B"


# ============================================================
# 多值单元格分隔符宽容（导入侧）
# ============================================================


class TestProjectCsvMultiValueSeparators:
    """导入多值列认 `|` / `、` / `，` / `,` 任一；导出仍固定用 `|`。"""

    def test_pipe_and_chinese_separators_all_split(self, api, seed_org, db_session):
        """同一格用 `甲|乙`、`甲、乙`、`甲，乙` 都解析为两个值。"""
        cases = {
            "竖线项目": ("别名甲|别名乙", ["别名甲", "别名乙"]),
            "顿号项目": ("别名甲、别名乙", ["别名甲", "别名乙"]),
            "全角逗号项目": ("别名甲，别名乙", ["别名甲", "别名乙"]),
        }
        for name, (cell, expected) in cases.items():
            row = f"{name},A,,,,{cell},,"
            result = _import(api, [row]).json()
            assert result["created"] == 1, (name, result)
            db_session.expire_all()
            project = _find_project(db_session, name)
            assert project.aliases == expected, name

    def test_ascii_comma_split_when_quoted(self, api, seed_org, db_session):
        """ASCII 逗号须在 CSV 里加引号才落到同一格，落格后同样按分隔符拆开。"""
        row = '逗号项目,A,,,,"别名甲,别名乙",,'
        result = _import(api, [row]).json()
        assert result["created"] == 1, result

        db_session.expire_all()
        project = _find_project(db_session, "逗号项目")
        assert project.aliases == ["别名甲", "别名乙"]

    def test_mixed_separators_merge_in_order(self, api, seed_org, db_session):
        """混合分隔符（`甲、乙|丙`）合并为三个，且保持书写顺序。"""
        result = _import(api, ["混合项目,A,,,,锚点甲、锚点乙|锚点丙,,"]).json()
        assert result["created"] == 1, result

        db_session.expire_all()
        project = _find_project(db_session, "混合项目")
        assert project.aliases == ["锚点甲", "锚点乙", "锚点丙"]

    def test_split_trims_drops_empty_keeps_order_no_dedup(self):
        """单元级：去首尾空白、丢空项、保序、不去重；全空返回 None。"""
        assert _split_multi_cell(" 甲 、 乙 | 丙 ") == ["甲", "乙", "丙"]
        assert _split_multi_cell("甲,,乙") == ["甲", "乙"]
        assert _split_multi_cell("甲、甲") == ["甲", "甲"], "行为固定为不去重"
        assert _split_multi_cell("、|,，") is None
        assert _split_multi_cell(None) is None
        assert _split_multi_cell("  ") is None

    def test_export_always_uses_pipe(self, api, seed_org, db_session):
        """导入用顿号，导出仍规范化为 `|`；回灌零漂移。"""
        _import(api, ["导出规范项目,A,,,,别名甲、别名乙,,主体甲、主体乙"])

        exported = api.get("/api/monitor/projects/export")
        assert exported.status_code == 200
        body = exported.text.lstrip("\ufeff")
        row = next(line for line in body.splitlines() if line.startswith("导出规范项目,"))
        assert "别名甲|别名乙" in row
        assert "主体甲|主体乙" in row
        assert "、" not in row, "导出不得沿用顿号"

        again = _import_text(api, exported.text).json()
        assert again["created"] == 0
        assert again["skipped"] == 1


# ============================================================
# JSON 备份 / 恢复（原 export/import 能力回归）
# ============================================================


class TestProjectBackupRestore:
    def test_backup_contains_id_and_region(self, api, seed_org, db_session):
        _import(api, ["备份项目甲,A,海洋经济,在建,,,,"])
        backup = api.get("/api/monitor/projects/backup")
        assert backup.status_code == 200
        body = backup.json()
        assert "region" in body
        names = {p["name"] for p in body["projects"]}
        assert "备份项目甲" in names
        # 备份必须带 id（恢复时对齐历史事件外键的唯一依据）
        assert all(p.get("id") for p in body["projects"])

    def test_restore_is_full_replace_and_deactivates(self, api, seed_org, db_session):
        """恢复 = 覆盖式：清单外的项目被停用（不删除）。"""
        _import(api, ["保留项目,A,海洋经济,,,,,"])
        _import(api, ["将被停用项目,B,文旅升级,,,,,"])

        backup = api.get("/api/monitor/projects/backup").json()
        keep = [p for p in backup["projects"] if p["name"] == "保留项目"]

        restored = api.post(
            "/api/monitor/projects/restore",
            json={"projects": keep, "region": backup["region"]},
        )
        assert restored.status_code == 200, restored.text
        body = restored.json()
        assert body["deactivated"] == 1

        db_session.expire_all()
        dropped = _find_project(db_session, "将被停用项目")
        assert dropped is not None, "停用而非删除"
        assert dropped.is_active is False

    def test_restore_reintroduces_data(self, api, seed_org, db_session):
        """备份原样回灌到空池 → 逐条恢复（含 stage / 锚点）。"""
        _import(api, ["恢复项目,A,海洋经济,运营,简述,别名甲,,主体甲"])
        backup = api.get("/api/monitor/projects/backup").json()

        result = api.post("/api/monitor/projects/restore", json=backup)
        assert result.status_code == 200, result.text
        assert result.json()["updated"] == 1

        db_session.expire_all()
        project = _find_project(db_session, "恢复项目")
        assert project.stage == "operation"
        assert project.aliases == ["别名甲"]
        assert project.entity_anchors == ["主体甲"]

    def test_import_and_restore_write_audit(self, api, seed_org, audit_reader):
        """CSV 导入与 JSON 恢复都是写操作，均须留审计。"""
        _import(api, ["审计项目,A,海洋经济,,,,,"])
        backup = api.get("/api/monitor/projects/backup").json()
        api.post("/api/monitor/projects/restore", json=backup)

        actions = [entry["action"] for entry in audit_reader()]
        assert "monitor_projects_import" in actions
        assert "monitor_projects_restore" in actions
