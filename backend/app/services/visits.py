"""走访记录服务。

核心约束（m2b §4.1）：走访与其下跟进事项**同一事务**写入，且
`customers.last_visit_date` 的更新也在同一事务内 —— 该字段是**派生字段**，
**唯一维护点就在本文件**，其它任何路径都不得写它。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import delete as sa_delete
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.errors import BusinessError, NotFoundError
from app.models.customer import Customer
from app.models.org import Manager
from app.models.visit import FollowUp, Visit
from app.schemas.common import Page
from app.schemas.visit import (
    FollowUpOut,
    VisitCreate,
    VisitDetail,
    VisitListItem,
    VisitUpdate,
)
from app.services import query
from app.services.audit import record_audit
from app.services.customers import get_customer
from app.services.derivation import today


def recompute_last_visit_date(db: Session, customer_id: int) -> None:
    """按该客户**剩余走访记录的最大日期**重算 `last_visit_date`；无记录则置空。

    走访被删除或日期被改后必须调用（m2b §5.1 / 验收 8）。不重算的话，
    删掉最新一条走访后客户的"最近走访日期"还停在过去，会凭空多出一个走访超期告警。
    """
    max_date = db.execute(
        select(func.max(Visit.visit_date)).where(Visit.customer_id == customer_id)
    ).scalar_one_or_none()
    customer = db.get(Customer, customer_id)
    if customer is not None:
        customer.last_visit_date = max_date
    db.flush()


def _resolve_owner(db: Session, customer: Customer, owner_manager_id: int | None) -> int | None:
    """确定负责人（写入时快照）。

    显式传了就用传的（录入人可能代他人记录）；没传则取客户当前客户经理。
    **快照之后不再随客户经理变更而变** —— 否则 M5 积分回溯会把历史数据整批搬走。
    """
    if owner_manager_id is not None:
        if db.get(Manager, owner_manager_id) is None:
            raise BusinessError("所选负责人不存在", field="owner_manager_id")
        return owner_manager_id
    return customer.manager_id


def _fu_out(fu: FollowUp, customer_name: str | None, manager_name: str | None) -> FollowUpOut:
    return FollowUpOut(
        id=fu.id,
        visit_id=fu.visit_id,
        customer_id=fu.customer_id,
        customer_name=customer_name,
        owner_manager_id=fu.owner_manager_id,
        owner_manager_name=manager_name,
        content=fu.content,
        due_date=fu.due_date,
        priority=fu.priority,
        status=fu.status,
        status_note=fu.status_note,
        days_remaining=(fu.due_date - today()).days,
        created_at=fu.created_at,
    )


def _visit_item(
    visit: Visit, customer_name: str | None, manager_name: str | None, fu_count: int
) -> VisitListItem:
    return VisitListItem(
        id=visit.id,
        customer_id=visit.customer_id,
        customer_name=customer_name,
        visit_date=visit.visit_date,
        our_participants=list(visit.our_participants or []),
        summary=visit.summary,
        owner_manager_id=visit.owner_manager_id,
        owner_manager_name=manager_name,
        follow_up_count=fu_count,
        created_at=visit.created_at,
    )


# ============================================================
# 查询
# ============================================================


def get_visit(db: Session, visit_id: int) -> Visit:
    visit = db.get(Visit, visit_id)
    if visit is None:
        raise NotFoundError("走访记录不存在")
    return visit


def list_visits(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    customer_id: int | None = None,
    owner_manager_id: int | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    keyword: str | None = None,
) -> Page[VisitListItem]:
    stmt = select(Visit).options(selectinload(Visit.customer).selectinload(Customer.manager))

    if customer_id is not None:
        stmt = stmt.where(Visit.customer_id == customer_id)
    if owner_manager_id is not None:
        # 按 owner_manager_id 而非客户当前经理筛选 —— 走访归因是快照，换人后仍算在原负责人名下
        stmt = stmt.where(Visit.owner_manager_id == owner_manager_id)
    if date_from is not None:
        stmt = stmt.where(Visit.visit_date >= date_from)
    if date_to is not None:
        stmt = stmt.where(Visit.visit_date <= date_to)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(
            or_(Visit.summary.like(like), Visit.key_conclusions.like(like))
        )

    visits, total = query.paginate(
        db,
        stmt,
        order_by=(Visit.visit_date.desc(), Visit.id.desc()),
        page=page,
        page_size=page_size,
    )

    # 批量取跟进事项数，避免逐行 count
    ids = [v.id for v in visits]
    counts: dict[int, int] = {}
    if ids:
        counts = {
            int(k): int(v)
            for k, v in db.execute(
                select(FollowUp.visit_id, func.count(FollowUp.id))
                .where(FollowUp.visit_id.in_(ids))
                .group_by(FollowUp.visit_id)
            ).all()
        }

    items = [
        _visit_item(
            v,
            v.customer.name if v.customer else None,
            v.customer.manager.name if v.customer and v.customer.manager else None,
            counts.get(v.id, 0),
        )
        for v in visits
    ]
    return Page[VisitListItem](items=items, total=int(total), page=page, page_size=page_size)


def get_visit_detail(db: Session, visit_id: int) -> VisitDetail:
    visit = get_visit(db, visit_id)
    customer_name = visit.customer.name if visit.customer else None
    manager_name = visit.customer.manager.name if visit.customer and visit.customer.manager else None

    follow_ups = (
        db.execute(
            select(FollowUp)
            .where(FollowUp.visit_id == visit_id)
            .order_by(FollowUp.due_date, FollowUp.id)
        )
        .scalars()
        .all()
    )

    owner = db.get(Manager, visit.owner_manager_id) if visit.owner_manager_id else None
    base = _visit_item(visit, customer_name, owner.name if owner else None, len(follow_ups))
    return VisitDetail(
        **base.model_dump(),
        their_participants=list(visit.their_participants) if visit.their_participants else None,
        key_conclusions=visit.key_conclusions,
        follow_ups=[_fu_out(fu, customer_name, owner.name if owner else None) for fu in follow_ups],
    )


# ============================================================
# 写入
# ============================================================


def create_visit(db: Session, payload: VisitCreate, *, actor: str = "user") -> Visit:
    """创建走访 + 内联跟进事项（同一事务）。"""
    customer = get_customer(db, payload.customer_id)
    owner_id = _resolve_owner(db, customer, payload.owner_manager_id)

    visit = Visit(
        customer_id=customer.id,
        visit_date=payload.visit_date,
        our_participants=payload.our_participants,
        their_participants=payload.their_participants,
        summary=payload.summary,
        key_conclusions=payload.key_conclusions,
        owner_manager_id=owner_id,
        created_by=actor,
    )
    db.add(visit)
    db.flush()

    for item in payload.follow_ups:
        # 内联事项的负责人默认跟随走访负责人：用户既然把这次走访记在某人名下，
        # 从这次走访产生的待办自然也是那个人的（仍是快照，之后不随客户经理变）
        db.add(
            FollowUp(
                visit_id=visit.id,
                customer_id=customer.id,
                owner_manager_id=owner_id,
                content=item.content,
                due_date=item.due_date,
                priority=item.priority.value,
                status="pending",
                status_note=item.status_note,
            )
        )

    # last_visit_date 唯一维护点：只在"本次日期更新"时才前进，不回退
    if customer.last_visit_date is None or payload.visit_date > customer.last_visit_date:
        customer.last_visit_date = payload.visit_date

    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="visit_create",
        entity_type="visit",
        entity_id=visit.id,
        after={
            "customer_id": customer.id,
            "visit_date": payload.visit_date.isoformat(),
            "follow_ups": len(payload.follow_ups),
        },
    )
    return visit


def update_visit(
    db: Session, visit_id: int, payload: VisitUpdate, *, actor: str = "user"
) -> Visit:
    visit = get_visit(db, visit_id)
    customer = get_customer(db, visit.customer_id)
    changes: dict[str, object] = {}

    if payload.visit_date is not None and payload.visit_date != visit.visit_date:
        changes["visit_date"] = [visit.visit_date.isoformat(), payload.visit_date.isoformat()]
        visit.visit_date = payload.visit_date

    if payload.our_participants is not None:
        cleaned = [p.strip() for p in payload.our_participants if p and p.strip()]
        if not cleaned:
            raise BusinessError("我方参与人员至少填写 1 人", field="our_participants")
        visit.our_participants = cleaned

    if payload.their_participants is not None:
        cleaned = [p.strip() for p in payload.their_participants if p and p.strip()]
        visit.their_participants = cleaned or None

    if payload.summary is not None:
        visit.summary = payload.summary
    if payload.key_conclusions is not None:
        visit.key_conclusions = payload.key_conclusions

    if payload.owner_manager_id is not None and payload.owner_manager_id != visit.owner_manager_id:
        if db.get(Manager, payload.owner_manager_id) is None:
            raise BusinessError("所选负责人不存在", field="owner_manager_id")
        # 显式改负责人是允许的（录入人可能记错了）；但默认绝不随客户经理自动变
        changes["owner_manager_id"] = [visit.owner_manager_id, payload.owner_manager_id]
        visit.owner_manager_id = payload.owner_manager_id

    db.flush()

    # 日期变了就必须重算 —— 否则删/改后客户可能凭空"走访超期"
    if "visit_date" in changes:
        recompute_last_visit_date(db, customer.id)

    if changes:
        record_audit(
            db=db,
            actor=actor,
            action="visit_update",
            entity_type="visit",
            entity_id=visit.id,
            before={k: v[0] for k, v in changes.items()},
            after={k: v[1] for k, v in changes.items()},
        )
    return visit


def delete_visit(
    db: Session, visit_id: int, *, delete_follow_ups: bool = False, actor: str = "user"
) -> None:
    """删除走访。

    其下跟进事项**默认保留**（转为独立事项）—— 走访是过程记录，待办是还没做完的事，
    删掉过程不代表事情不用做了。用户显式选择才一并删除（m2b §5.1）。

    ⚠️ **这里不能用 `db.delete(visit)`**：`Visit.follow_ups` 声明了
    `cascade="all, delete-orphan"`，ORM 级删除会把该走访下的子项**一并删掉**，
    包括刚刚被"解绑"的那些 —— 于是"保留跟进事项"这条规则会被静默违反
    （接口返回成功，事项却没了，最难查的那类偏差）。
    改用 Core DELETE 让**数据库的 `ON DELETE CASCADE`** 来收尾：
    已置空的 `visit_id` 不受影响，仍指向该走访的才被级联删除，语义正好对上。
    """
    visit = get_visit(db, visit_id)
    customer_id = visit.customer_id

    follow_ups = db.execute(select(FollowUp).where(FollowUp.visit_id == visit_id)).scalars().all()
    kept = 0
    if follow_ups and not delete_follow_ups:
        for fu in follow_ups:
            fu.visit_id = None
        kept = len(follow_ups)
        db.flush()

    db.execute(sa_delete(Visit).where(Visit.id == visit_id))
    db.flush()
    # Core DELETE 绕过了 ORM，会话里若还留着已删的 Visit 实例会继续被当成"存在"，
    # 后续 `recompute_last_visit_date` 之类的读取需要看到真实状态
    db.expire_all()

    recompute_last_visit_date(db, customer_id)
    record_audit(
        db=db,
        actor=actor,
        action="visit_delete",
        entity_type="visit",
        entity_id=visit_id,
        before={"customer_id": customer_id, "follow_ups_kept": kept},
    )
