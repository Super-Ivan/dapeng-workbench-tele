"""跟进事项服务。

一条容易写错的规则在这里落地（m2b §2.2 修正）：**截止日期只在用户主动改动时才校验
「不可早于今天」**。若无条件校验，编辑一条已过期事项（哪怕只是改优先级）会被无故拦下，
而那些事项恰恰是最需要被处理的。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.enums import (
    FOLLOW_UP_ACTIVE_STATUSES,
    FOLLOW_UP_TERMINAL_STATUSES,
    FollowUpStatus,
)
from app.errors import BusinessError, NotFoundError
from app.models.customer import Customer
from app.models.org import Manager
from app.models.visit import FollowUp
from app.schemas.common import Page
from app.schemas.visit import (
    BatchCompleteResult,
    FollowUpCreate,
    FollowUpOut,
    FollowUpStatusUpdate,
    FollowUpUpdate,
)
from app.services import query
from app.services.audit import record_audit
from app.services.batch import batch_apply
from app.services.customers import get_customer
from app.services.derivation import today


def parse_status(value: str) -> FollowUpStatus:
    try:
        return FollowUpStatus(value)
    except ValueError as exc:
        allowed = "/".join(s.value for s in FollowUpStatus)
        raise BusinessError(f"未知的状态值「{value}」，允许：{allowed}", field="status") from exc


def get_follow_up(db: Session, follow_up_id: int) -> FollowUp:
    fu = db.get(FollowUp, follow_up_id)
    if fu is None:
        raise NotFoundError("跟进事项不存在")
    return fu


def to_out(fu: FollowUp, *, ref_date: date | None = None) -> FollowUpOut:
    ref = ref_date or today()
    return FollowUpOut(
        id=fu.id,
        visit_id=fu.visit_id,
        customer_id=fu.customer_id,
        customer_name=fu.customer.name if fu.customer else None,
        owner_manager_id=fu.owner_manager_id,
        owner_manager_name=fu.owner.name if getattr(fu, "owner", None) else None,
        content=fu.content,
        due_date=fu.due_date,
        priority=fu.priority,
        status=fu.status,
        status_note=fu.status_note,
        days_remaining=(fu.due_date - ref).days,
        created_at=fu.created_at,
    )


# ============================================================
# 查询
# ============================================================


def list_follow_ups(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    statuses: list[str] | None = None,
    priorities: list[str] | None = None,
    customer_id: int | None = None,
    owner_manager_id: int | None = None,
    due_from: date | None = None,
    due_to: date | None = None,
    keyword: str | None = None,
    ref_date: date | None = None,
) -> Page[FollowUpOut]:
    ref = ref_date or today()
    stmt = select(FollowUp).options(selectinload(FollowUp.customer))

    if statuses:
        for value in statuses:
            parse_status(value)  # 提前校验，未知状态给明确报错而不是静默返回空
        stmt = stmt.where(FollowUp.status.in_(statuses))
    if priorities:
        stmt = stmt.where(FollowUp.priority.in_(priorities))
    if customer_id is not None:
        stmt = stmt.where(FollowUp.customer_id == customer_id)
    if owner_manager_id is not None:
        stmt = stmt.where(FollowUp.owner_manager_id == owner_manager_id)
    if due_from is not None:
        stmt = stmt.where(FollowUp.due_date >= due_from)
    if due_to is not None:
        stmt = stmt.where(FollowUp.due_date <= due_to)
    if keyword:
        stmt = stmt.where(FollowUp.content.like(f"%{keyword.strip()}%"))

    # 默认按截止日期升序：最紧急的在最上面（列表页的主要用途就是"挑下一件事做什么"）；
    # 末位用 id 保证翻页稳定（同截止日的行顺序确定，不重复不漏行）。
    rows, total = query.paginate(
        db,
        stmt,
        order_by=(FollowUp.due_date, FollowUp.id),
        page=page,
        page_size=page_size,
    )

    # 批量补负责人姓名，避免逐行查
    owner_ids = {r.owner_manager_id for r in rows if r.owner_manager_id}
    names: dict[int, str] = {}
    if owner_ids:
        names = {
            int(mid): str(name)
            for mid, name in db.execute(
                select(Manager.id, Manager.name).where(Manager.id.in_(owner_ids))
            ).all()
        }

    items = []
    for row in rows:
        out = to_out(row, ref_date=ref)
        out.owner_manager_name = names.get(row.owner_manager_id or -1)
        items.append(out)

    return Page[FollowUpOut](items=items, total=int(total), page=page, page_size=page_size)


# ============================================================
# 写入
# ============================================================


def create_follow_up(db: Session, payload: FollowUpCreate, *, actor: str = "user") -> FollowUp:
    customer = get_customer(db, payload.customer_id)

    owner_id = payload.owner_manager_id
    if owner_id is not None:
        if db.get(Manager, owner_id) is None:
            raise BusinessError("所选负责人不存在", field="owner_manager_id")
    else:
        owner_id = customer.manager_id

    fu = FollowUp(
        visit_id=None,
        customer_id=customer.id,
        owner_manager_id=owner_id,
        content=payload.content,
        due_date=payload.due_date,
        priority=payload.priority.value,
        status=FollowUpStatus.PENDING.value,
        status_note=payload.status_note,
    )
    db.add(fu)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="follow_up_create",
        entity_type="follow_up",
        entity_id=fu.id,
        after={"customer_id": customer.id, "due_date": payload.due_date.isoformat()},
    )
    return fu


def update_follow_up(
    db: Session, follow_up_id: int, payload: FollowUpUpdate, *, actor: str = "user"
) -> FollowUp:
    fu = get_follow_up(db, follow_up_id)
    changes: dict[str, object] = {}

    # 关键：只有"用户确实改了截止日期"才校验，否则编辑过期事项会被无故拦住
    if payload.due_date is not None and payload.due_date != fu.due_date:
        if payload.due_date < today():
            raise BusinessError("截止日期不可早于今天", field="due_date")
        changes["due_date"] = [fu.due_date.isoformat(), payload.due_date.isoformat()]
        fu.due_date = payload.due_date

    if payload.content is not None and payload.content != fu.content:
        changes["content"] = [fu.content, payload.content]
        fu.content = payload.content

    if payload.priority is not None and payload.priority.value != fu.priority:
        changes["priority"] = [fu.priority, payload.priority.value]
        fu.priority = payload.priority.value

    if payload.owner_manager_id is not None and payload.owner_manager_id != fu.owner_manager_id:
        if db.get(Manager, payload.owner_manager_id) is None:
            raise BusinessError("所选负责人不存在", field="owner_manager_id")
        changes["owner_manager_id"] = [fu.owner_manager_id, payload.owner_manager_id]
        fu.owner_manager_id = payload.owner_manager_id

    db.flush()
    if changes:
        record_audit(
            db=db,
            actor=actor,
            action="follow_up_update",
            entity_type="follow_up",
            entity_id=fu.id,
            before={k: v[0] for k, v in changes.items()},
            after={k: v[1] for k, v in changes.items()},
        )
    return fu


def change_status(
    db: Session, follow_up_id: int, payload: FollowUpStatusUpdate, *, actor: str = "user"
) -> FollowUp:
    """变更状态。

    终止态（已完成/已关闭）会让该事项**自动退出提醒范围** —— 不需要额外清理，
    因为提醒批次的查询条件本身就排除了它们（`FOLLOW_UP_ACTIVE_STATUSES`）。
    """
    fu = get_follow_up(db, follow_up_id)
    target = parse_status(payload.status)
    before = fu.status
    if before == target.value and payload.status_note is None:
        return fu

    fu.status = target.value
    if payload.status_note is not None:
        fu.status_note = payload.status_note

    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="follow_up_status",
        entity_type="follow_up",
        entity_id=fu.id,
        before={"status": before},
        after={"status": target.value, "note": payload.status_note},
    )
    return fu


def batch_complete(db: Session, ids: list[int], *, actor: str = "user") -> BatchCompleteResult:
    """批量办结。

    已是终止态的直接跳过并在结果里报出条数 —— 静默吞掉会让用户以为"全成功了"，
    下次看到同样的条目还在会觉得系统坏了。

    ⚠️ 与其余三个批量端点**不同构**的两处（既有契约，本次重构原样保留）：

    - 缺失 id **报 404**（不是记入 `missing` 后继续）—— 办结是"全有或全无"的操作；
    - **无改动也写审计**（其余三者无改动不写）。

    骨架走 `batch.batch_apply`，上述两处差异由 `missing_error` / `audit_when_empty` 参数表达。
    """
    outcome = batch_apply(
        db,
        ids,
        model=FollowUp,
        is_target=lambda row: FollowUpStatus(row.status) in FOLLOW_UP_TERMINAL_STATUSES,
        change=lambda row, ctx: setattr(row, "status", FollowUpStatus.COMPLETED.value),
        audit_action="follow_up_batch_complete",
        entity_type="follow_up",
        actor=actor,
        audit_after=lambda changed_ids, skipped, missing, ctx: {
            "completed": len(changed_ids),
            "skipped": skipped,
        },
        missing_error=lambda missing: NotFoundError(
            f"有 {len(missing)} 条事项不存在，请刷新后重试"
        ),
        audit_when_empty=True,
    )
    detail = f"成功 {outcome.changed} 条" + (
        f"，跳过 {outcome.skipped} 条（已办结）" if outcome.skipped else ""
    )
    return BatchCompleteResult(completed=outcome.changed, skipped=outcome.skipped, detail=detail)


def delete_follow_up(db: Session, follow_up_id: int, *, actor: str = "user") -> None:
    fu = get_follow_up(db, follow_up_id)
    record_audit(
        db=db,
        actor=actor,
        action="follow_up_delete",
        entity_type="follow_up",
        entity_id=fu.id,
        before={"content": fu.content, "status": fu.status},
    )
    db.delete(fu)
    db.flush()


def is_active(fu: FollowUp) -> bool:
    """是否计入提醒范围。"""
    return FollowUpStatus(fu.status) in FOLLOW_UP_ACTIVE_STATUSES
