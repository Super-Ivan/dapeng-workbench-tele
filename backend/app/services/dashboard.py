"""首页驾驶舱装配（对应 PRD m2b §3.2）。

**降级要点**：本模块只读 `follow_ups` / `customers` / `monitor_ingest_runs`，
**完全不读 `reminder_log`**。提醒批次一次都没跑成功，首页照样完整 ——
推送是增强，首页是底线。

采集状态条（M4 起）改读 `monitor_ingest_runs` 表。此前它读一个中间文件，
那是 M4 落地前的过渡契约；现在采集状态已是库内事实，再留一条文件通道
就会出现"两个来源、两种说法"。
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.enums import (
    FOLLOW_UP_ACTIVE_STATUSES,
    THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS,
)
from app.models.customer import Customer
from app.models.org import Manager
from app.models.visit import FollowUp
from app.schemas.dashboard import (
    DashboardBadge,
    DashboardOut,
    DashboardStats,
    FollowUpCard,
    IngestStatus,
    ToVisitItem,
)
from app.services import monitor as monitor_service
from app.services.customers import days_since_expr, visit_days_order_by
from app.services.derivation import derive_contact_status, today

logger = logging.getLogger(__name__)

#: 首页「本周待跟进」的窗口：今天起 7 天内（含今天）。超过一周的不算"本周"。
DUE_THIS_WEEK_DAYS = 7

#: 待走访区默认展示条数（m2b §3.2 明确要求截断，其余走「查看全部」）
TO_VISIT_LIMIT = 10


def _cards(db: Session, ref_date: date, *, due_before: date | None = None,
           due_from: date | None = None, due_to: date | None = None) -> list[FollowUpCard]:
    """按截止日期区间取提醒卡片（升序：最紧急的最上面）。

    刻意**不截断**：提醒区的内容是"今天必须做的事"，个人手工维护的待办量级在几十条内，
    截断带来的静默丢失比响应体大一点危险得多。真正的长列表在 `/follow-ups` 页，
    那里有分页。统计卡片的数字始终是全量真实值。
    """
    stmt = (
        select(FollowUp)
        .options(selectinload(FollowUp.customer))
        .where(FollowUp.status.in_([s.value for s in FOLLOW_UP_ACTIVE_STATUSES]))
    )
    if due_before is not None:
        stmt = stmt.where(FollowUp.due_date < due_before)
    if due_from is not None:
        stmt = stmt.where(FollowUp.due_date >= due_from)
    if due_to is not None:
        stmt = stmt.where(FollowUp.due_date <= due_to)

    rows = db.execute(stmt.order_by(FollowUp.due_date, FollowUp.id)).scalars().all()

    owner_ids = {r.owner_manager_id for r in rows if r.owner_manager_id}
    names: dict[int, str] = {}
    if owner_ids:
        names = {
            int(mid): str(name)
            for mid, name in db.execute(
                select(Manager.id, Manager.name).where(Manager.id.in_(owner_ids))
            ).all()
        }

    return [
        FollowUpCard(
            follow_up_id=fu.id,
            customer_id=fu.customer_id,
            customer_name=fu.customer.name if fu.customer else "（客户已删除）",
            content=fu.content,
            due_date=fu.due_date,
            days_offset=(fu.due_date - ref_date).days,
            priority=fu.priority,
            status=fu.status,
            owner_manager_id=fu.owner_manager_id,
            owner_manager_name=names.get(fu.owner_manager_id or -1),
        )
        for fu in rows
    ]


def _to_visit(db: Session, ref_date: date) -> tuple[list[ToVisitItem], int]:
    """待走访区（m2b §3.2 口径）。

    排序：① 重点客户超 30 天者红色置顶（超得多的在前）；② 其余按距最近走访天数倒序。
    这个顺序就是 PRD 里"重点置顶 + 其余倒序"的直译，用 SQL 排而不是取回内存再排 ——
    截断发生在 SQL 层，内存排序会导致"只看前 10 条"时漏掉本该置顶的重点客户。

    排序表达式来自 `customers.visit_days_order_by`，与客户列表的 `sort=visit_days`
    共用同一份实现 —— 否则「查看全部」的第一屏会和首页对不上。
    """
    base = select(Customer).options(selectinload(Customer.manager))
    total = db.execute(select(func.count()).select_from(base.order_by(None).subquery())).scalar_one()

    rows = (
        db.execute(base.order_by(*visit_days_order_by(ref_date)).limit(TO_VISIT_LIMIT))
        .scalars()
        .all()
    )

    items: list[ToVisitItem] = []
    for customer in rows:
        anchor = customer.last_visit_date or (
            customer.created_at.date() if customer.created_at else None
        )
        days_since = max(0, (ref_date - anchor).days) if anchor else None
        status = derive_contact_status(customer.last_visit_date, anchor)
        items.append(
            ToVisitItem(
                customer_id=customer.id,
                name=customer.name,
                is_key_customer=bool(customer.is_key_customer),
                last_visit_date=customer.last_visit_date,
                days_since_visit=days_since,
                contact_status=status.value if status else None,
                # 仅重点客户可能为真（derivation.is_visit_overdue 的门槛在此等价表达，
                # 与 SQL 里的 overdue_flag 用的是同一个阈值常量）
                visit_overdue=bool(
                    customer.is_key_customer
                    and days_since is not None
                    and days_since > THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS
                ),
                manager_name=customer.manager.name if customer.manager else None,
            )
        )
    return items, int(total)


def _read_ingest_status(db: Session) -> IngestStatus:
    """采集状态条（M4 起读 `monitor_ingest_runs` 表）。

    复用 `monitor.compute_freshness` 的判定，**不在这里重写一套阈值比较** ——
    首页与片区动态页对"采集是否正常"必须给出同一个答案，否则用户会看到
    首页绿灯、看板红灯这种自相矛盾的画面。

    从未采集过时如实显示 `unknown` 与原因，**不编造"正常"**：
    采集静默中断是这套系统最需要防的事故，用一个默认绿灯把它盖住等于自毁告警。
    """
    freshness = monitor_service.compute_freshness(db)
    return IngestStatus(
        status=freshness.status,
        last_success_at=freshness.last_success_at,
        message=freshness.message,
    )


def _stats(db: Session, ref: date) -> DashboardStats:
    """四项计数。抽出来是为了让整屏接口与角标接口**共用同一份口径** ——
    两处各算一遍，迟早在某个边界（今天到期算不算超期）上分叉。"""
    active = [s.value for s in FOLLOW_UP_ACTIVE_STATUSES]
    week_end = ref + timedelta(days=DUE_THIS_WEEK_DAYS)

    def _count(*conditions) -> int:
        return int(
            db.execute(
                select(func.count(FollowUp.id)).where(FollowUp.status.in_(active), *conditions)
            ).scalar_one()
        )

    return DashboardStats(
        due_today=_count(FollowUp.due_date == ref),
        overdue=_count(FollowUp.due_date < ref),
        due_this_week=_count(FollowUp.due_date >= ref, FollowUp.due_date <= week_end),
        overdue_key_customers=int(
            db.execute(
                select(func.count(Customer.id)).where(
                    Customer.is_key_customer.is_(True),
                    days_since_expr(ref) > THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS,
                )
            ).scalar_one()
        ),
    )


def build_badge(db: Session, *, ref_date: date | None = None) -> DashboardBadge:
    """侧边栏「今日待跟进」角标（system-overview §3.1）。

    角标数字取**超期的跟进事项数**（不是"今天到期"）—— 角标的作用是提示
    「有事没做」，而今天到期的还没到期。
    """
    ref = ref_date or today()
    stats = _stats(db, ref)
    return DashboardBadge(
        count=stats.overdue,
        overdue_follow_ups=stats.overdue,
        due_today=stats.due_today,
        overdue_key_customers=stats.overdue_key_customers,
    )


def build_dashboard(db: Session, *, ref_date: date | None = None) -> DashboardOut:
    ref = ref_date or today()

    stats = _stats(db, ref)

    to_visit, to_visit_total = _to_visit(db, ref)

    return DashboardOut(
        today=ref,
        stats=stats,
        overdue=_cards(db, ref, due_before=ref),
        due_today=_cards(db, ref, due_from=ref, due_to=ref),
        due_soon=_cards(db, ref, due_from=ref + timedelta(days=1), due_to=ref + timedelta(days=1)),
        to_visit=to_visit,
        to_visit_total=to_visit_total,
        to_visit_truncated=to_visit_total > len(to_visit),
        ingest=_read_ingest_status(db),
    )


__all__ = ["DUE_THIS_WEEK_DAYS", "TO_VISIT_LIMIT", "build_dashboard"]
