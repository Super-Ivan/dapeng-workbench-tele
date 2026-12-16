"""客户主数据服务。

职责最重的三块：
1. **四档权属**（m2a §2.3）—— 写入模型已在 schema 层分野，这里负责把
   「重点客户只增不减」与「来源含 crm 不可取消」两条规则钉死；
2. **板块归属不变式**（m2a §2.2）—— 加关联/设主归属/移出三条路径；
3. **派生口径** —— 联系状态、距今天数、走访超期统一由 `services/derivation.py` 计算。
"""

from __future__ import annotations

from datetime import date

from sqlalchemy import Integer, and_, case, func, literal, or_, select
from sqlalchemy.orm import Session, selectinload

from app.enums import (
    OPPORTUNITY_STAGE_GROUPS,
    KeyCustomerSource,
    THRESHOLD_CONTACT_ACTIVE_DAYS,
    THRESHOLD_CONTACT_LONG_ABSENT_DAYS,
    THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS,
)
from app.errors import BusinessError, ConflictError, NotFoundError
from app.models.customer import Customer, CustomerSector, Sector
from app.models.opportunity import Opportunity
from app.models.visit import FollowUp, Visit
from app.schemas.common import Page
from app.schemas.customer import (
    CustomerCreate,
    CustomerDetail,
    CustomerListItem,
    CustomerUpdate,
    SectorTagOut,
)
from app.services import query
from app.services.audit import record_audit
from app.services.derivation import days_since_last_visit, derive_contact_status, is_visit_overdue, today

# ============================================================
# 派生口径的 SQL 表达式（供筛选用）
# ============================================================

#: 在途商机阶段值。模块级常量而非在函数里现算 —— 商机分组口径来自 enums，
#: 这里只是取用，没必要每次组装列表。
_IN_PROGRESS_STAGE_VALUES = [s.value for s in OPPORTUNITY_STAGE_GROUPS["in_progress"]]


def anchor_expr():
    """最近走访日期的回落基准：无走访时用建档日期（m2a §5.3）。"""
    return func.coalesce(Customer.last_visit_date, func.date(Customer.created_at))


def days_since_expr(ref_date: date):
    """距最近走访天数（整数）。

    用 SQLite 的 `julianday` 做日期差：它按**绝对日数**计算，不受月份长度影响，
    比手工 `strftime` 拼算可靠。`ref_date` 由调用方传入而非用 `date('now')`，
    这样测试可以固定"今天"，结果可复现。

    公开（非下划线）是因为首页驾驶舱也要用它排序，两处口径必须完全一致 ——
    各写一份 SQL 表达式是"两处口径漂移"的标准开端。
    """
    return func.cast(
        func.julianday(literal(ref_date.isoformat())) - func.julianday(anchor_expr()),
        Integer,
    )


# ============================================================
# 查询
# ============================================================


def get_customer(db: Session, customer_id: int) -> Customer:
    customer = db.get(Customer, customer_id)
    if customer is None:
        raise NotFoundError("客户不存在")
    return customer


def _sector_links_map(db: Session, customer_ids: list[int]) -> dict[int, list[SectorTagOut]]:
    """批量取板块标签，含软删除板块（标签置灰展示，不隐藏 —— 隐藏会让用户以为数据丢了）。"""
    if not customer_ids:
        return {}
    rows = db.execute(
        select(CustomerSector.customer_id, CustomerSector.is_primary, Sector)
        .join(Sector, Sector.id == CustomerSector.sector_id)
        .where(CustomerSector.customer_id.in_(customer_ids))
        .order_by(CustomerSector.is_primary.desc(), Sector.sort_order, Sector.id)
    ).all()
    result: dict[int, list[SectorTagOut]] = {cid: [] for cid in customer_ids}
    for customer_id, is_primary, sector in rows:
        result[customer_id].append(
            SectorTagOut(
                sector_id=sector.id,
                name=sector.name,
                color=sector.color,
                is_primary=bool(is_primary),
                is_active=bool(sector.is_active),
            )
        )
    return result


def _count_map(db: Session, model, id_column, customer_ids: list[int], extra_where=None) -> dict[int, int]:
    if not customer_ids:
        return {}
    stmt = (
        select(id_column, func.count(model.id))
        .where(id_column.in_(customer_ids))
        .group_by(id_column)
    )
    if extra_where is not None:
        stmt = stmt.where(extra_where)
    return {int(k): int(v) for k, v in db.execute(stmt).all()}


def _build_items(db: Session, customers: list[Customer], ref_date: date) -> list[CustomerListItem]:
    """把 ORM 行组装成列表项，派生字段一次算好。

    全部用批量查询（板块/走访数/待办数各一条 SQL），而不是逐行触发查询 ——
    270 条数据下 N+1 会让首屏从 200ms 变成好几秒，直接违反"≤2 秒"的非功能要求。
    """
    if not customers:
        return []

    ids = [c.id for c in customers]
    links = _sector_links_map(db, ids)
    visit_counts = _count_map(db, Visit, Visit.customer_id, ids)
    open_counts = _count_map(
        db,
        FollowUp,
        FollowUp.customer_id,
        ids,
        extra_where=FollowUp.status.in_(["pending", "in_progress"]),
    )
    # 只数在途：客户详情页「商机」区默认展示在途，标题里的条数必须与默认视图一致
    opportunity_counts = _count_map(
        db,
        Opportunity,
        Opportunity.customer_id,
        ids,
        extra_where=Opportunity.stage.in_(_IN_PROGRESS_STAGE_VALUES),
    )

    items: list[CustomerListItem] = []
    for customer in customers:
        tags = links.get(customer.id, [])
        # 主归属只认**启用**板块：被软删的板块不该在界面上当主归属展示
        primary = next((t for t in tags if t.is_primary and t.is_active), None)
        days = days_since_last_visit(customer.last_visit_date, _created_date(customer))
        status = derive_contact_status(customer.last_visit_date, _created_date(customer))

        items.append(
            CustomerListItem(
                id=customer.id,
                direct_sales_code=customer.direct_sales_code,
                name=customer.name,
                district=customer.district,
                service_center=customer.service_center,
                direct_sales_person=customer.direct_sales_person,
                manager_id=customer.manager_id,
                manager_name=customer.manager.name if customer.manager else None,
                is_key_customer=bool(customer.is_key_customer),
                key_customer_source=customer.key_customer_source,
                sectors=tags,
                primary_sector_name=primary.name if primary else None,
                last_visit_date=customer.last_visit_date,
                days_since_visit=days,
                contact_status=status.value if status else None,
                visit_overdue=is_visit_overdue(bool(customer.is_key_customer), days),
                visit_count=visit_counts.get(customer.id, 0),
                open_follow_up_count=open_counts.get(customer.id, 0),
                opportunity_count=opportunity_counts.get(customer.id, 0),
            )
        )
    return items


def _created_date(customer: Customer) -> date | None:
    return customer.created_at.date() if customer.created_at else None


#: 客户列表排序方式。
#: - `recent_visit`：最近走访在前，从未走访的排最后（列表默认，看"谁最近联系过"）
#: - `visit_days`：待走访优先，重点客户超 30 天者置顶（首页「查看全部」用，看"该联系谁"）
CUSTOMER_SORT_RECENT_VISIT = "recent_visit"
CUSTOMER_SORT_VISIT_DAYS = "visit_days"
CUSTOMER_SORTS = (CUSTOMER_SORT_RECENT_VISIT, CUSTOMER_SORT_VISIT_DAYS)


def visit_days_order_by(ref_date: date) -> list:
    """首页「待走访」的排序表达式，抽出来供客户列表复用。

    两处用同一个函数而不是各写一份：首页只显示前 10 条，列表页显示全部；
    如果排序口径漂移，「查看全部」的第一屏就跟首页对不上，用户会以为列表丢了数据。

    顺序：① 重点客户超 30 天者置顶（超得多的在前）；② 其余按距最近走访天数倒序。
    """
    days = days_since_expr(ref_date)
    overdue_flag = case(
        (
            and_(
                Customer.is_key_customer.is_(True),
                days > THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS,
            ),
            1,
        ),
        else_=0,
    )
    return [overdue_flag.desc(), days.desc(), Customer.id.desc()]


def list_customers(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    keyword: str | None = None,
    sector_ids: list[int] | None = None,
    manager_id: int | None = None,
    is_key_customer: bool | None = None,
    contact_status: str | None = None,
    unclassified: bool = False,
    sort: str = CUSTOMER_SORT_RECENT_VISIT,
    ref_date: date | None = None,
) -> Page[CustomerListItem]:
    """客户列表（m2a §4.4）。

    条件间取交集（AND）；板块多选取并集（OR）—— 命中任一板块即匹配。
    """
    ref_date = ref_date or today()
    stmt = select(Customer).options(selectinload(Customer.manager))

    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(Customer.name.like(like), Customer.direct_sales_code.like(like)))

    if sector_ids:
        stmt = stmt.where(
            Customer.id.in_(
                select(CustomerSector.customer_id).where(CustomerSector.sector_id.in_(sector_ids))
            )
        )

    if unclassified:
        # 「未归类」= 没有任何**启用**板块的归属（m2a §4.4 与验收 8）。
        # 注意不能只看"有没有 customer_sectors 行"：软删除板块时关联被**保留**（为了不丢数据），
        # 于是"仅归属过一个已删板块"的客户会残留一行关联。只判断行数存在与否，
        # 这类客户就既不在任何板块里、也不出现在未归类视图 —— 变成谁也看不见的孤儿。
        stmt = stmt.where(
            ~select(CustomerSector.id)
            .join(Sector, Sector.id == CustomerSector.sector_id)
            .where(CustomerSector.customer_id == Customer.id, Sector.is_active.is_(True))
            .exists()
        )

    if manager_id is not None:
        stmt = stmt.where(Customer.manager_id == manager_id)

    if is_key_customer is not None:
        stmt = stmt.where(Customer.is_key_customer.is_(is_key_customer))

    if contact_status:
        days = days_since_expr(ref_date)
        if contact_status == "active":
            stmt = stmt.where(days <= THRESHOLD_CONTACT_ACTIVE_DAYS)
        elif contact_status == "to_contact":
            stmt = stmt.where(
                days > THRESHOLD_CONTACT_ACTIVE_DAYS, days <= THRESHOLD_CONTACT_LONG_ABSENT_DAYS
            )
        elif contact_status == "long_absent":
            stmt = stmt.where(days > THRESHOLD_CONTACT_LONG_ABSENT_DAYS)
        else:
            raise BusinessError(f"未知的联系状态：{contact_status}", field="contact_status")

    if sort not in CUSTOMER_SORTS:
        raise BusinessError(f"未知的排序方式：{sort}", field="sort")

    if sort == CUSTOMER_SORT_VISIT_DAYS:
        order_by = visit_days_order_by(ref_date)
    else:
        # 按最近走访日期倒序；从未走访的排最后（否则它们会挤占首屏，把"有记录但久未联系"的顶下去）。
        # 末位 id 是唯一 tiebreaker，保证翻页稳定。
        order_by = (
            Customer.last_visit_date.is_(None),
            Customer.last_visit_date.desc(),
            Customer.id.desc(),
        )

    customers, total = query.paginate(
        db, stmt, order_by=order_by, page=page, page_size=page_size
    )
    return Page[CustomerListItem](
        items=_build_items(db, customers, ref_date),
        total=int(total),
        page=page,
        page_size=page_size,
    )


def get_customer_detail(db: Session, customer_id: int, *, ref_date: date | None = None) -> CustomerDetail:
    customer = get_customer(db, customer_id)
    base = _build_items(db, [customer], ref_date or today())[0]
    return CustomerDetail(
        **base.model_dump(),
        contact_person=customer.contact_person,
        contact_phone=customer.contact_phone,
        address=customer.address,
        local_note=customer.local_note,
        data_source=customer.data_source,
        created_at=customer.created_at,
        updated_at=customer.updated_at,
        can_cancel_key=can_cancel_key_mark(customer),
    )


# ============================================================
# 写入
# ============================================================


def create_customer(db: Session, payload: CustomerCreate, *, actor: str = "user") -> Customer:
    exists = db.execute(
        select(Customer.id).where(Customer.direct_sales_code == payload.direct_sales_code)
    ).scalar_one_or_none()
    if exists is not None:
        raise ConflictError("该直销编码已存在", field="direct_sales_code")

    if payload.manager_id is not None:
        from app.models.org import Manager

        if db.get(Manager, payload.manager_id) is None:
            raise BusinessError("所选客户经理不存在", field="manager_id")

    customer = Customer(
        direct_sales_code=payload.direct_sales_code,
        name=payload.name,
        district=payload.district,
        service_center=payload.service_center,
        direct_sales_person=payload.direct_sales_person,
        manager_id=payload.manager_id,
        contact_person=payload.contact_person,
        contact_phone=payload.contact_phone,
        address=payload.address,
        local_note=payload.local_note,
        data_source="manual",
        is_key_customer=False,
        key_customer_source=None,
    )
    db.add(customer)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="customer_create",
        entity_type="customer",
        entity_id=customer.id,
        after={"name": customer.name, "code": customer.direct_sales_code},
    )
    return customer


def update_customer(
    db: Session, customer_id: int, payload: CustomerUpdate, *, actor: str = "user"
) -> Customer:
    customer = get_customer(db, customer_id)
    changes: dict[str, object] = {}

    if payload.direct_sales_code is not None and payload.direct_sales_code != customer.direct_sales_code:
        clash = db.execute(
            select(Customer.id).where(
                Customer.direct_sales_code == payload.direct_sales_code, Customer.id != customer_id
            )
        ).scalar_one_or_none()
        if clash is not None:
            raise ConflictError("该直销编码已存在", field="direct_sales_code")
        changes["direct_sales_code"] = [customer.direct_sales_code, payload.direct_sales_code]
        customer.direct_sales_code = payload.direct_sales_code

    for field in (
        "name",
        "district",
        "service_center",
        "direct_sales_person",
        "contact_person",
        "contact_phone",
        "address",
        "local_note",
    ):
        value = getattr(payload, field)
        if value is None:
            continue  # PATCH 语义：未提供就不动（注意这意味着无法清空字段，符合当前 UI 需求）
        if getattr(customer, field) != value:
            changes[field] = [getattr(customer, field), value]
            setattr(customer, field, value)

    if payload.manager_id is not None and payload.manager_id != customer.manager_id:
        from app.models.org import Manager

        if db.get(Manager, payload.manager_id) is None:
            raise BusinessError("所选客户经理不存在", field="manager_id")
        changes["manager_id"] = [customer.manager_id, payload.manager_id]
        # 注意：改客户经理**只影响之后新建的走访/跟进**（写入时快照，m2b §2.4），
        # 历史记录归因不变 —— 这是 M5 积分能算对的前提
        customer.manager_id = payload.manager_id

    db.flush()
    if changes:
        record_audit(
            db=db,
            actor=actor,
            action="customer_update",
            entity_type="customer",
            entity_id=customer.id,
            before={k: v[0] for k, v in changes.items()},
            after={k: v[1] for k, v in changes.items()},
        )
    return customer


def delete_customer(db: Session, customer_id: int, *, actor: str = "user") -> None:
    """删除客户。

    **有走访、跟进事项或商机时禁止删除**（m2a §5.2 / 验收 9）。这几类数据是团队的
    一手资产，级联删掉代价太大且不可恢复 —— 宁可拦住，让用户先显式处理。
    跟进事项一并拦截属**保守扩展**：PRD 只写了"走访或商机"，但 `follow_ups` 也是
    `ON DELETE CASCADE`，不拦会静默丢数据。

    **商机纳入拦截（M3 落地）**：M2a PRD 原文即写「走访或商机」，但 M2 阶段商机表尚不存在，
    当时无从实现。M3 建表后补上，否则删客户会连带删掉商机 —— 连带丢掉整条阶段时间线。
    这也意味着 m3 §6「关联客户已删除 → 商机保留并标注（已删除）」在正常操作路径下不可达：
    前置拦截比事后展示更保护数据。响应体里的 `customer_deleted` 字段保留作防御性展示
    （应对绕过应用直接改库的情况）。
    """
    customer = get_customer(db, customer_id)
    visit_count = db.execute(
        select(func.count(Visit.id)).where(Visit.customer_id == customer_id)
    ).scalar_one()
    fu_count = db.execute(
        select(func.count(FollowUp.id)).where(FollowUp.customer_id == customer_id)
    ).scalar_one()
    opportunity_count = db.execute(
        select(func.count(Opportunity.id)).where(Opportunity.customer_id == customer_id)
    ).scalar_one()

    if visit_count or fu_count or opportunity_count:
        parts = []
        if visit_count:
            parts.append(f"{visit_count} 条走访")
        if fu_count:
            parts.append(f"{fu_count} 条跟进事项")
        if opportunity_count:
            parts.append(f"{opportunity_count} 条商机")
        raise ConflictError(f"该客户有 {'、'.join(parts)}，请先处理关联数据")

    record_audit(
        db=db,
        actor=actor,
        action="customer_delete",
        entity_type="customer",
        entity_id=customer.id,
        before={"name": customer.name, "code": customer.direct_sales_code},
    )
    db.delete(customer)
    db.flush()


# ============================================================
# 重点客户（双源字段，只增不减）
# ============================================================


def can_cancel_key_mark(customer: Customer) -> bool:
    """来源含 crm 则不可在界面取消（m2a §2.3）。"""
    source = customer.key_customer_source or ""
    return KeyCustomerSource.CRM.value not in source


def _compose_source(*, from_crm: bool, from_local: bool) -> str | None:
    if from_crm and from_local:
        return KeyCustomerSource.BOTH.value
    if from_crm:
        return KeyCustomerSource.CRM.value
    if from_local:
        return KeyCustomerSource.LOCAL.value
    return None


def set_key_customer(
    db: Session, customer_id: int, value: bool, *, actor: str = "user"
) -> Customer:
    customer = get_customer(db, customer_id)
    source = customer.key_customer_source or ""
    has_crm = KeyCustomerSource.CRM.value in source
    has_local = KeyCustomerSource.LOCAL.value in source

    if value:
        if not customer.is_key_customer:
            customer.is_key_customer = True
        customer.key_customer_source = _compose_source(from_crm=has_crm, from_local=True)
    else:
        if has_crm:
            raise ConflictError("该客户重点标记来自 CRM，无法在此取消", field="is_key_customer")
        customer.is_key_customer = False
        customer.key_customer_source = None

    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="customer_key_mark",
        entity_type="customer",
        entity_id=customer.id,
        after={"is_key_customer": bool(customer.is_key_customer), "source": customer.key_customer_source},
    )
    return customer


# ============================================================
# 板块归属（不变式守护点）
# ============================================================


def _link_or_404(db: Session, customer_id: int, sector_id: int) -> CustomerSector:
    link = db.execute(
        select(CustomerSector).where(
            CustomerSector.customer_id == customer_id, CustomerSector.sector_id == sector_id
        )
    ).scalar_one_or_none()
    if link is None:
        raise NotFoundError("该客户未归属此板块")
    return link


def assign_sector(db: Session, customer_id: int, sector_id: int, *, actor: str = "user") -> CustomerSector:
    """加关联。

    拖拽与「加板块」都走这里：**只加关联，不隐含改主归属**（m2a §4.1）。
    唯一的例外是"首个归属自动为主" —— 这不算改主归属，而是不变式要求的初始化。
    """
    get_customer(db, customer_id)
    sector = db.get(Sector, sector_id)
    if sector is None:
        raise NotFoundError("板块不存在")
    if not sector.is_active:
        raise BusinessError(f"板块「{sector.name}」已删除，请先恢复再归类")

    existing = db.execute(
        select(CustomerSector).where(
            CustomerSector.customer_id == customer_id, CustomerSector.sector_id == sector_id
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError(f"该客户已归属「{sector.name}」")

    is_first = (
        db.execute(
            select(func.count(CustomerSector.id)).where(CustomerSector.customer_id == customer_id)
        ).scalar_one()
        == 0
    )

    link = CustomerSector(customer_id=customer_id, sector_id=sector_id, is_primary=is_first)
    db.add(link)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="customer_sector_assign",
        entity_type="customer",
        entity_id=customer_id,
        after={"sector": sector.name, "is_primary": is_first},
    )
    return link


def set_primary_sector(
    db: Session, customer_id: int, sector_id: int, *, actor: str = "user"
) -> None:
    """设为主归属：同事务内先摘掉原主归属，再置新的。

    顺序不能反 —— 部分唯一索引 (`WHERE is_primary = 1`) 会在"两条都是 true"的
    瞬间直接报错，这是数据库在帮我们守不变式，不是障碍。
    """
    link = _link_or_404(db, customer_id, sector_id)
    if link.is_primary:
        return

    db.execute(
        CustomerSector.__table__.update()
        .where(CustomerSector.customer_id == customer_id, CustomerSector.is_primary.is_(True))
        .values(is_primary=False)
    )
    db.flush()
    link.is_primary = True  # type: ignore[assignment]  # 见 models/customer.py 的 is_primary 类型
    db.flush()

    sector = db.get(Sector, sector_id)
    record_audit(
        db=db,
        actor=actor,
        action="customer_sector_set_primary",
        entity_type="customer",
        entity_id=customer_id,
        after={"sector": sector.name if sector else sector_id},
    )


def remove_sector(
    db: Session,
    customer_id: int,
    sector_id: int,
    *,
    new_primary_sector_id: int | None = None,
    actor: str = "user",
) -> None:
    """移出板块（m2a §4.1 / 验收 6、7）。

    三种情形：
    - 移除非主归属 → 直接删；
    - 移除主归属且仍有其它**启用**板块 → 必须指定新主归属，否则拒绝且不做任何变更；
    - 移除主归属且无其它板块 → 允许，客户回到存量底座。
    """
    link = _link_or_404(db, customer_id, sector_id)
    sector = db.get(Sector, sector_id)

    remaining = (
        db.execute(
            select(CustomerSector)
            .join(Sector, Sector.id == CustomerSector.sector_id)
            .where(
                CustomerSector.customer_id == customer_id,
                CustomerSector.sector_id != sector_id,
                Sector.is_active.is_(True),
            )
            .order_by(Sector.sort_order, Sector.id)
        )
        .scalars()
        .all()
    )

    if link.is_primary and remaining:
        candidate_ids = {r.sector_id for r in remaining}
        if new_primary_sector_id is None:
            raise BusinessError(
                "移除主归属前请先指定新的主归属板块", field="new_primary_sector_id"
            )
        if new_primary_sector_id not in candidate_ids:
            raise BusinessError("新主归属必须是该客户当前归属的其它板块", field="new_primary_sector_id")

        # 顺序：先删旧主归属，再设新的 —— 避免瞬间出现两条 is_primary
        db.delete(link)
        db.flush()
        for item in remaining:
            item.is_primary = item.sector_id == new_primary_sector_id
        db.flush()
    else:
        db.delete(link)
        db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="customer_sector_remove",
        entity_type="customer",
        entity_id=customer_id,
        before={"sector": sector.name if sector else sector_id, "was_primary": bool(link.is_primary)},
        after={"new_primary_sector_id": new_primary_sector_id},
    )


def ensure_primary_invariant(db: Session, customer_id: int) -> None:
    """防御性修复：把客户的主归属拉回合法状态。

    正常流程不会走到（四条路径都守住了）。留着它是因为**不变式一旦破了，
    后续所有依赖 "主归属唯一" 的展示都会错**，而修复成本极低 —— 属"便宜的自检"。
    """
    links = (
        db.execute(
            select(CustomerSector)
            .join(Sector, Sector.id == CustomerSector.sector_id)
            .where(CustomerSector.customer_id == customer_id, Sector.is_active.is_(True))
            .order_by(Sector.sort_order, Sector.id)
        )
        .scalars()
        .all()
    )
    if not links:
        return
    primaries = [link for link in links if link.is_primary]
    if len(primaries) == 1:
        return
    for link in links:
        link.is_primary = link.id == links[0].id
    db.flush()
