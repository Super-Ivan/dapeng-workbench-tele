"""成员名单导入：把真实的小组与客户经理灌进工作台。

## 为什么这条通道是**必需**的（不是锦上添花）

客户的「客户经理」是**按姓名匹配 `managers` 表**得来的。
组织维度目前只有只读接口（`GET /api/org/managers`），界面上没有维护入口 ——
于是只有合成种子一条路能建组织表。结果就是：生产上导入真实客户清单时，
所有客户的经理字段都会是空的，而且**无处可补**。

这条通道补上这一环，让生产上线的顺序成为可能：

```
建库 → 导入成员名单 → 导入客户清单 → 同步项目池
```

## 三条语义

1. **小组不存在就建**。名单就是权威：名单里写了哪个小组，工作台就该有哪个小组。
   这与「客户导入不自动建经理」刻意不同 —— 客户清单里出现的经理姓名可能是
   历史遗留或笔误，凭一个名字就建一个经理太冒险；而成员名单本身就是
   「有哪些人、在哪个组」的定义。
2. **幂等**：按姓名 upsert 经理、按名称 upsert 小组。重跑只更新归属，不产生重复行。
3. **不做删除**。名单里没有的人不会被停用 —— 名单可能是"部分导出"，
   而误停用会让客户的归属凭空消失，风险远大于收益。需要停用请在界面上手工处理。

## 一个计量上的选择

「新建小组数」与「新增成员数」**分开报**，不合并成一个"新增 N 条"：
小组与成员是两个实体，混在一个数字里，用户没法判断"是不是多建了组"。
"""

from __future__ import annotations

from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.org import Group, Manager
from app.services.audit import record_audit
from app.services.tabular_import import (
    ImportReport,
    RowIssue,
    cell,
    hash_file,
    is_blank_row,
    read_rows,
    resolve_mapping,
    summarize_row,
)

#: 目标字段 → 可识别的列名候选。真实成员名单通常是「姓名 + 所属小组」两列。
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "name": ("name", "姓名", "客户经理", "客户经理姓名", "经理", "成员姓名"),
    "group_name": ("group_name", "小组", "所属小组", "班组", "团队", "组别"),
}

#: 姓名是唯一必需的列。小组缺失时该成员会落到"未分组"，而不是报错。
_REQUIRED = ("name",)


@dataclass
class OrgImportReport(ImportReport):
    """成员导入报告 = 通用报告 + 两段「小组」提示。

    把「将新建的小组」显式列出来很重要：它解释了"为什么这次导入会多出几个组"，
    否则用户看到小组数变多会以为导错了。小组成员数分开报，理由见模块 docstring。
    """

    groups_to_create: list[str] = dataclass_field(default_factory=list)
    groups_matched: list[str] = dataclass_field(default_factory=list)

    def refresh_sections(self) -> None:
        self.extra_sections = []
        if self.groups_to_create:
            self.extra_sections.append(
                (
                    "将新建的小组（名单里出现、工作台还没有）",
                    [f"  {name}" for name in self.groups_to_create],
                )
            )
        if self.groups_matched:
            self.extra_sections.append(
                ("归属到已有小组", [f"  {name}" for name in self.groups_matched])
            )


def build_report(
    db: Session,
    path: Path,
    *,
    overrides: dict[str, str] | None = None,
) -> tuple[OrgImportReport, list[dict[str, Any]]]:
    """解析名单并生成报告（**不写库**）。返回 `(报告, 待写入行)`。"""
    header, rows = read_rows(path)
    if not header:
        raise ValueError("文件是空的（未读到表头）")

    mapping, unrecognized = resolve_mapping(header, FIELD_ALIASES, overrides)
    for required in _REQUIRED:
        if required not in mapping:
            raise ValueError(
                "未能识别必需的列「姓名」。请用 --map 指定，例如：--map 你的列名=name"
            )

    report = OrgImportReport(
        subject="成员名单",
        file_path=str(path),
        file_sha256=hash_file(path),
        total_rows=len(rows),
        mapping=mapping,
        column_names={target: header[index] for target, index in mapping.items()},
        unrecognized_columns=unrecognized,
    )

    known_groups = set(db.execute(select(Group.name)).scalars().all())
    # 现有成员的「姓名 → 当前小组名」。用来判断"这一行是否真的会改变什么"，
    # 否则重跑同一份名单会被报成"更新 N 条"（幂等看起来失效）
    current_groups = {
        name: group_name
        for name, group_name in db.execute(
            select(Manager.name, Group.name).outerjoin(Group, Group.id == Manager.group_id)
        ).all()
    }

    prepared: list[dict[str, Any]] = []
    seen: dict[str, int] = {}

    for row_number, row in rows:
        if is_blank_row(row):
            continue

        name = cell(row, mapping, "name")
        if not name:
            report.issues.append(
                RowIssue(
                    row_number=row_number,
                    message="缺少姓名，无法作为成员的唯一标识",
                    field="name",
                    skipped=True,
                    raw=summarize_row(row, header),
                )
            )
            report.skipped += 1
            continue

        if name in seen:
            report.issues.append(
                RowIssue(
                    row_number=row_number,
                    message=f"姓名 {name} 在本文件中重复（已在第 {seen[name]} 行出现）",
                    field="name",
                    skipped=True,
                    raw=summarize_row(row, header),
                )
            )
            report.skipped += 1
            continue
        seen[name] = row_number

        group_name = cell(row, mapping, "group_name") or None
        if group_name:
            bucket = (
                report.groups_to_create
                if group_name not in known_groups
                else report.groups_matched
            )
            if group_name not in bucket:
                bucket.append(group_name)

        is_new = name not in current_groups
        moved = not is_new and group_name is not None and current_groups.get(name) != group_name
        if is_new:
            report.created += 1
        elif moved:
            report.updated += 1
        else:
            report.unchanged += 1

        prepared.append(
            {"row_number": row_number, "name": name, "group_name": group_name}
        )

    report.refresh_sections()
    return report, prepared


def apply_report(
    db: Session,
    report: OrgImportReport,
    prepared: list[dict[str, Any]],
    *,
    actor: str,
    write_audit: bool = True,
) -> OrgImportReport:
    """写入库。小组不存在则创建；经理按姓名 upsert（已存在则更新归属）。"""
    groups = {
        name: group_id for group_id, name in db.execute(select(Group.id, Group.name)).all()
    }

    # 先建缺的小组 —— 后面经理的归属要引用它们的 id
    created_groups: list[str] = []
    for name in report.groups_to_create:
        group = Group(name=name)
        db.add(group)
        db.flush()
        groups[name] = group.id
        created_groups.append(name)

    managers = {
        name: manager
        for name, manager in db.execute(select(Manager.name, Manager)).all()
    }

    for item in prepared:
        group_id = groups.get(item["group_name"]) if item["group_name"] else None
        current = managers.get(item["name"])
        if current is None:
            current = Manager(name=item["name"], group_id=group_id)
            db.add(current)
            managers[item["name"]] = current
        elif group_id is not None:
            current.group_id = group_id

    db.flush()
    report.applied = True

    if write_audit:
        record_audit(
            db=db,
            actor=actor,
            action="org_import",
            entity_type="org_import",
            entity_id=report.file_sha256[:16],
            after={
                "file": report.file_path,
                "sha256": report.file_sha256,
                "total_rows": report.total_rows,
                "created": report.created,
                "updated": report.updated,
                "unchanged": report.unchanged,
                "skipped": report.skipped,
                "groups_created": created_groups,
            },
        )
    return report
