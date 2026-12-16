"""生产导入通道：把 CRM 导出的真实客户清单灌进工作台。

对应 `m4`/`m2a` 之外的一条独立通道，设计依据见 PROJECT_SPEC D69 与
`docs/DEPLOY-GUIDE.md`「数据隔离」一节。**与 `seed_demo` 严格分开**：

| | `seed_demo` | 本模块 |
|---|---|---|
| 数据 | 仓库内的合成数据 | 仓库外的真实清单 |
| 用途 | 试用 / 验收 / 端到端自检 | 生产上线 |
| 缺省 | 直接写入 | **dry-run**（写库必须显式 `--apply`） |

字段权属遵循 `Customer` 模型的既有约定（那是文档规定，不是本模块自定）：
上游字段导入时覆盖、**双源字段只增不减**、派生字段不接受导入、本地字段导入时保留。

## 四处刻意的设计

1. **列映射靠「候选别名自动识别 + 显式覆盖」，不做配置文件。**
   真实导出（已知的 7 列：直销编码 / 直销客户名称 / 区县局 / 营服中心 /
   直销人员 / 是否重点客户 / 客户经理）在 `FIELD_ALIASES` 里能直接认出；
   列名变了用 `overrides` 一行指定。配置文件会多出一个"必须放进仓库外私有目录、
   必须随导出格式变化而维护"的东西，而它带来的价值用别名表加一个参数就够。

2. **`manager_name` 不是 `customers` 的字段**，要先查 `managers`。
   查不到时**不阻止导入**，置空并记警告 —— 新入职的客户经理还没进工作台组织表
   是完全正常的事，为此让整批 287 行全部失败是不可接受的。

3. **缺省 dry-run。** 生产导入是不可逆的批量写。默认安全意味着
   "忘了加参数"只会打印一份报告，而不是改坏生产库。

4. **审计只写一条汇总，不逐行写。** 逐行写 287 条会把审计表淹没，
   让真正需要追溯的界面操作找不出来。汇总里带文件路径与 SHA-256，
   足以回答"这份数据是哪来的、什么时候进的、动了多少"。
"""

from __future__ import annotations

from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.customer import Customer
from app.models.org import Manager
from app.services.audit import record_audit
from app.services.tabular_import import (
    ImportReport,
    RowIssue,
    cell,
    hash_file,
    is_blank_row,
    # `iter_issues_by_row` 是 CLI（`app/scripts/import_customers.py`）使用的名字；
    # 实体实现是 `tabular_import.issues_by_row`，这里做一次兼容性再导出。
    issues_by_row as iter_issues_by_row,  # noqa: F401 —— 供 CLI 导入
    read_rows,
    resolve_mapping,
    summarize_row,
)

# ============================================================
# 列映射
# ============================================================

#: 目标字段 → 可识别的列名候选（大小写与首尾空白会被归一）。
#:
#: 把已知的 CRM 导出列名放进来是为了「零配置跑通」；它只是**候选之一**，
#: 换了导出格式用 `overrides` 指定即可，不需要改这张表。
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    # --- 上游字段（导入时覆盖） ---
    "direct_sales_code": ("direct_sales_code", "directsalescode", "直销编码", "客户编码", "编码"),
    "name": ("name", "直销客户名称", "客户名称", "客户名", "名称"),
    "district": ("district", "区县局", "区县"),
    "service_center": ("service_center", "营服中心", "服务中心"),
    "direct_sales_person": ("direct_sales_person", "直销人员", "直销人"),
    # --- 双源字段（只增不减） ---
    "is_key_customer": ("is_key_customer", "是否重点客户", "重点客户"),
    # --- 需二次解析：姓名 → id ---
    "manager_name": ("manager_name", "客户经理", "负责经理"),
    # --- 本地字段（导入时保留，但清单里若带了就一起进来） ---
    "contact_person": ("contact_person", "联系人", "联系人姓名"),
    "contact_phone": ("contact_phone", "联系电话", "电话", "手机", "手机号"),
    "address": ("address", "地址", "客户地址"),
    "local_note": ("local_note", "备注", "说明"),
}

#: 可直接写入 `Customer` 的字段（`manager_name` 与 `is_key_customer` 单独处理）。
_DIRECT_FIELDS = (
    "name",
    "district",
    "service_center",
    "direct_sales_person",
    "contact_person",
    "contact_phone",
    "address",
    "local_note",
)

#: 视为「是」的取值。刻意收得很紧：不确定的一律当"否"，而不是猜。
_TRUTHY = frozenset({"1", "y", "yes", "true", "t", "是", "√", "✓", "重点", "重点客户"})

#: 视为「否」的取值。
_FALSY = frozenset({"0", "n", "no", "false", "f", "否", "×", "", "-", "—", "非重点"})

#: 演示种子写入的客户编码前缀（用于检测"生产库混进了演示数据"）。
#: 种子编码形如 `DPC001`（见 `backend/seeds/demo_customers.csv`）。
_DEMO_CODE_PREFIX = "DPC"


# ============================================================
# 报告（客户特有的两段）
# ============================================================


@dataclass
class CustomerImportReport(ImportReport):
    """客户导入报告 = 通用报告 + 两段客户特有的提示。

    通用部分（列映射、问题行、读写计数）在 `tabular_import.ImportReport`；
    这里只加客户侧才有的东西：经理未匹配、演示数据混入检测。
    文本通过父类的 `extra_sections` 渲染，父类的 render 不需要知道客户是什么。
    """

    unknown_managers: dict[str, int] = dataclass_field(default_factory=dict)
    demo_rows_present: int = 0

    def refresh_sections(self) -> None:
        """把两段提示渲染进 `extra_sections`。数据齐了之后调用。"""
        self.extra_sections = []
        managers = self._manager_section()
        if managers:
            self.extra_sections.append(managers)
        if self.demo_rows_present:
            self.extra_sections.append(
                (
                    "提示",
                    [
                        f"⚠️ 库内检测到 {self.demo_rows_present} 条演示客户"
                        f"（编码以 {_DEMO_CODE_PREFIX} 开头）。",
                        "   生产库不应混入演示数据 —— 建议换一个空的 DATABASE_URL 重新初始化。",
                    ],
                )
            )

    def _manager_section(self) -> tuple[str, list[str]] | None:
        """客户经理未匹配的提示。

        ⚠️ 这里有一个**真实且不易察觉的陷阱**：如果直接在空库上跑导入，
        组织表里一个经理都没有，于是**全部**客户的经理都会被置空 ——
        而报告若只是平静地列一串名字，用户很可能直接 `--apply`，
        结果拿到一份"客户都在、但经理全是空"的数据，且不知道哪里错了。
        故未匹配比例过高时升级为显著警告。
        """
        if not self.unknown_managers:
            return None

        total = sum(self.unknown_managers.values())
        body = [
            f"  「{name}」出现 {count} 次"
            for name, count in sorted(self.unknown_managers.items(), key=lambda i: -i[1])
        ]
        if total >= max(3, self.total_rows // 2):
            body += [
                "",
                "⚠️ 未匹配比例很高。请先确认工作台的组织表（小组 / 客户经理）已建立 ——",
                "   在空库上直接导入会让所有客户的经理字段都为空。",
                "   若组织表已建好，则多半是姓名写法不一致（多余空格、全角/半角、别名）。",
                "   可先用 import_org 导入成员名单，再重跑本命令（导入是幂等的）。",
            ]
        else:
            body.append(
                "  → 用 import_org 补齐缺失的经理后重跑本命令即可补上（导入是幂等的）"
            )
        return (f"客户经理未匹配（{len(self.unknown_managers)} 位，共 {total} 条客户）", body)


# ============================================================
# 计划与应用
# ============================================================


def _pending_changes(current: Customer | None, item: dict[str, Any]) -> dict[str, Any]:
    """这一行**实际会改动**的字段。

    `build_report` 用它统计「更新 / 无变化」，`apply_report` 用它写库 —— **必须是同一个函数**。
    两处各写一遍的后果不是"数字不准"这么轻：报告说「无变化」而实际上写了库，
    用户就没法用报告判断这次导入到底动了什么，而"先看报告再决定"正是这个通道的安全阀。

    ⚠️ 两个容易写错的地方：
    - `is_key_customer` **只在从 False 变 True 时**算变化。若写成"只要清单标了是就算变化"，
      第二次导入同一份文件会报「更新 N 条」—— 幂等看起来失效了。
    - `manager_id` 会变也必须算进来，否则"只有经理换人"的那一行在报告里是「无变化」。
    """
    if current is None:
        return {}

    changes: dict[str, Any] = {
        key: value
        for key, value in item["values"].items()
        if getattr(current, key, None) != value
    }
    # 只增不减（字段权属约定）：只有当前为 False 才需要写
    if item["is_key_customer"] and not current.is_key_customer:
        changes["is_key_customer"] = True
    # 解析出的经理才覆盖；解析不出时保持原值不动（清空经理不该是"导入"的副作用）
    if item["manager_id"] is not None and current.manager_id != item["manager_id"]:
        changes["manager_id"] = item["manager_id"]
    return changes


def build_report(
    db: Session,
    path: Path,
    *,
    overrides: dict[str, str] | None = None,
) -> tuple[ImportReport, list[dict[str, Any]]]:
    """解析文件并生成报告（**不写库**）。

    返回 `(报告, 待写入行)`。待写入行是中间结构，`apply_report` 消费它 ——
    解析与写入分开，dry-run 才可能与实跑完全一致（而不是两段各写一遍逻辑）。
    """
    if not path.exists():
        raise FileNotFoundError(f"找不到文件：{path}")

    header, rows = read_rows(path)
    if not header:
        raise ValueError("文件是空的（未读到表头）")

    mapping, unrecognized = resolve_mapping(header, FIELD_ALIASES, overrides)

    for required in ("direct_sales_code", "name"):
        if required not in mapping:
            raise ValueError(
                f"未能识别必需的列「{'直销编码' if required == 'direct_sales_code' else '客户名称'}」。"
                f"请用 --map 指定，例如：--map 你的列名={required}"
            )

    report = CustomerImportReport(
        subject="客户清单",
        file_path=str(path),
        file_sha256=hash_file(path),
        total_rows=len(rows),
        mapping=mapping,
        column_names={target: header[index] for target, index in mapping.items()},
        unrecognized_columns=unrecognized,
    )

    # 经理姓名 → id（一次取全，避免逐行查库）
    manager_ids = {
        name: manager_id
        for manager_id, name in db.execute(select(Manager.id, Manager.name)).all()
    }
    existing = {
        customer.direct_sales_code: customer
        for customer in db.execute(select(Customer)).scalars()
    }
    report.demo_rows_present = sum(
        1 for code in existing if code.upper().startswith(_DEMO_CODE_PREFIX)
    )

    prepared: list[dict[str, Any]] = []
    seen_codes: dict[str, int] = {}

    for row_number, row in rows:
        # 整行空白静默跳过：Excel 末尾的空行是常态，报"缺少编码"只会制造噪声。
        # xlsx 读取层已过滤一次（那是不把空行读进内存），这里是 CSV 路径的兜底 ——
        # CSV 没有"空行"概念，读出来就是一行空字段。
        if is_blank_row(row):
            continue

        code = cell(row, mapping, "direct_sales_code")
        name = cell(row, mapping, "name")

        if not code:
            report.issues.append(
                RowIssue(
                    row_number=row_number,
                    message="缺少直销编码，无法作为客户唯一标识",
                    field="direct_sales_code",
                    skipped=True,
                    raw=summarize_row(row, header),
                )
            )
            report.skipped += 1
            continue
        if not name:
            report.issues.append(
                RowIssue(
                    row_number=row_number,
                    message="缺少客户名称",
                    field="name",
                    skipped=True,
                    raw=summarize_row(row, header),
                )
            )
            report.skipped += 1
            continue
        if code in seen_codes:
            report.issues.append(
                RowIssue(
                    row_number=row_number,
                    message=f"编码 {code} 在本文件中重复（已在第 {seen_codes[code]} 行出现）",
                    field="direct_sales_code",
                    skipped=True,
                    raw=summarize_row(row, header),
                )
            )
            report.skipped += 1
            continue
        seen_codes[code] = row_number

        # ---- 经理：查不到不阻止导入 ----
        manager_name = cell(row, mapping, "manager_name")
        manager_id: int | None = None
        if manager_name:
            manager_id = manager_ids.get(manager_name)
            if manager_id is None:
                report.unknown_managers[manager_name] = (
                    report.unknown_managers.get(manager_name, 0) + 1
                )

        # ---- 是否重点客户：只增不减（字段权属约定） ----
        raw_key = cell(row, mapping, "is_key_customer").lower()
        if not raw_key:
            key_flag: bool | None = None  # 清单没给这一列 → 不动现有值
        elif raw_key in _TRUTHY:
            key_flag = True
        elif raw_key in _FALSY:
            key_flag = False
        else:
            report.issues.append(
                RowIssue(
                    row_number=row_number,
                    message=(
                        f"「是否重点客户」取值无法识别：{raw_key!r}。"
                        f"请统一为「是/否」（或 Y/N、1/0）"
                    ),
                    field="is_key_customer",
                    raw=summarize_row(row, header),
                )
            )
            # 不跳过整行：一个字段看不懂，不该丢掉这个客户的名称与经理
            key_flag = None

        values: dict[str, Any] = {
            # ⚠️ **只处理映射里真实存在的列**。若把 `_DIRECT_FIELDS` 全量展开，
            # 清单里没有的列会得到 None，`_pending_changes` 便判定为"有变化"，
            # 于是把用户在工作台上手工补的联系人 / 电话 / 地址**抹成空**
            # —— 而真实 CRM 导出本来就没有这几列。文档说"本地字段导入时保留"，
            # 保留的正确实现是"不碰"，不是"写回原值"。
            target: (cell(row, mapping, target) or None)
            for target in _DIRECT_FIELDS
            if target in mapping
        }
        # ⚠️ `direct_sales_code` **不进 values**：它是 upsert 的键，由 apply 阶段
        # 单独传给 `Customer(...)`。放进 values 会导致
        # `Customer(direct_sales_code=..., **values)` 重复传参而 TypeError。

        item: dict[str, Any] = {
            "row_number": row_number,
            "code": code,
            "values": values,
            "manager_id": manager_id,
            "is_key_customer": key_flag,
        }

        current = existing.get(code)
        if current is None:
            report.created += 1
        elif _pending_changes(current, item):
            report.updated += 1
        else:
            report.unchanged += 1

        prepared.append(item)

    report.refresh_sections()
    return report, prepared


def apply_report(
    db: Session,
    report: ImportReport,
    prepared: list[dict[str, Any]],
    *,
    actor: str,
    write_audit: bool = True,
) -> ImportReport:
    """把解析结果写入库。**幂等**：按 `direct_sales_code` upsert。

    只增不减的落实点在这里：`is_key_customer` 只在解析为「是」时置 True，
    清单写了「否」也不取消已有标记 —— 工作台上人工标的重点，不该被上游
    一次"这列没写"抹掉（`Customer` 模型的字段权属注释有依据）。
    """
    existing = {
        customer.direct_sales_code: customer
        for customer in db.execute(select(Customer)).scalars()
    }

    for item in prepared:
        current = existing.get(item["code"])
        if current is None:
            current = Customer(direct_sales_code=item["code"], data_source="crm_import")
            db.add(current)
            existing[item["code"]] = current

        # 与报告的「更新 / 无变化」统计共用同一个变化集 —— 见 `_pending_changes` 的说明
        for key, value in _pending_changes(current, item).items():
            setattr(current, key, value)

        if item["is_key_customer"] and not current.key_customer_source:
            current.key_customer_source = "crm"

    db.flush()
    report.applied = True

    if write_audit:
        # 一条汇总而不是逐行 —— 逐行 287 条会把审计表淹没。
        # actor 前缀 `cli:` 表明它来自命令行而不是界面操作，便于区分。
        record_audit(
            db=db,
            actor=actor,
            action="customer_import",
            entity_type="customer_import",
            entity_id=report.file_sha256[:16],
            after={
                "file": report.file_path,
                "sha256": report.file_sha256,
                "total_rows": report.total_rows,
                "created": report.created,
                "updated": report.updated,
                "unchanged": report.unchanged,
                "skipped": report.skipped,
                "unknown_managers": sorted(report.unknown_managers),
            },
        )
    return report


