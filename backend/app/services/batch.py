"""批量操作的公共引擎：把「同构的批量端点」的五条正确性属性收进**一处实现**。

四个批量端点（存量合同批量归档 / 批量恢复、项目池批量启停、跟进事项批量办结）
此前各写一遍同一套骨架，属性一旦在某处漏掉就很难发现。本模块集中实现：

① id **去重且保序**（`dict.fromkeys`）；
② **单条 `IN` 查询**取回全部目标行（不做 N+1）；
③ 库内不存在的 id 记入 `missing`（**不报 500、不中断其余 id**）；
④ 已是目标状态的记入 `skipped`；
⑤ **整批一条审计**，且**无改动不写审计**。

端点差异（目标状态 / 动作名 / 副作用 / 响应形状）全部做成**参数**，不塞进 if-else 森林：

- `is_target(row)`：该行是否已是目标状态（是 → skipped）；
- `change(row, ctx)`：真正改动的动作（含端点副作用）；
- `prepare()`：循环前跑一次的准备工作，返回值作为 `ctx` 传进 `change` / `audit_after`；
- `audit_action` / `entity_type` / `audit_after(...)`：审计的固定字段与 `after` 构造。

⚠️ **两处例外参数，只为保住既有契约，不是"统一"**：

- `missing_error(missing)`：给了就抛它（跟进事项批量办结对 missing 报 404，不是记入
  `missing` 后继续 —— 这是既有契约，`test_batch_complete_rejects_unknown_ids` 锁着）；
- `audit_when_empty=True`：无改动也写审计（跟进事项批量办结的既有行为）。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.audit import record_audit


@dataclass
class BatchOutcome:
    """批量操作的公共结果。

    - `changed_ids`：真正发生改动的 id（**去重保序**）；
    - `skipped`：已是目标状态、无需改动的条数；
    - `missing`：库内不存在的 id（去重保序）；
    - `ctx`：`prepare()` 的返回值，供端点读取副作用累计（如归档的提醒条数）。
    """

    changed_ids: list = field(default_factory=list)
    skipped: int = 0
    missing: list = field(default_factory=list)
    ctx: Any = None

    @property
    def changed(self) -> int:
        return len(self.changed_ids)


def batch_apply(
    db: Session,
    ids: Sequence,
    *,
    model,
    is_target: Callable[[Any], bool],
    change: Callable[[Any, Any], None],
    audit_action: str,
    entity_type: str,
    actor: str,
    audit_after: Callable[[list, int, list, Any], dict],
    prepare: Callable[[], Any] | None = None,
    missing_error: Callable[[list], Exception] | None = None,
    audit_when_empty: bool = False,
) -> BatchOutcome:
    """对 `ids` 批量施加同一变更，返回 `BatchOutcome`。

    单条 `IN` 查询取回全部目标行；`missing_error` 为空时缺失 id 只记入结果不抛错，
    给了则缺失即抛（保持"全有或全无"端点的既有 404 契约）。

    `audit_after(changed_ids, skipped, missing, ctx)` 由端点提供，构造审计 `after`；
    `changed_ids` 非空（或 `audit_when_empty`）时才写这一条审计。
    """
    unique_ids = list(dict.fromkeys(ids))
    rows = db.execute(select(model).where(model.id.in_(unique_ids))).scalars().all()
    found = {row.id: row for row in rows}
    missing = [item_id for item_id in unique_ids if item_id not in found]

    if missing and missing_error is not None:
        raise missing_error(missing)

    ctx = prepare() if prepare is not None else None

    changed_ids: list = []
    skipped = 0
    for item_id in unique_ids:
        row = found.get(item_id)
        if row is None:
            continue
        if is_target(row):
            skipped += 1
            continue
        change(row, ctx)
        changed_ids.append(item_id)

    db.flush()
    if changed_ids or audit_when_empty:
        record_audit(
            db=db,
            actor=actor,
            action=audit_action,
            entity_type=entity_type,
            after=audit_after(changed_ids, skipped, missing, ctx),
        )
    return BatchOutcome(changed_ids=changed_ids, skipped=skipped, missing=missing, ctx=ctx)
