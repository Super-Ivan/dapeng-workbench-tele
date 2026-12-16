"""板块服务。

两个不变式在此守护（m2a §2.2 / §4.3）：
1. **有归属则有唯一主归属** —— 加关联、设主归属、移出、软删除四条路径全部收口；
2. **软删除板块不丢数据** —— 只置 `is_active=false`，关联保留，主归属重算。
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError
from app.models.customer import Customer, CustomerSector, Sector
from app.schemas.sector import (
    SectorCreate,
    SectorDeleteImpact,
    SectorOut,
    SectorReorderItem,
    SectorUpdate,
)
from app.services.audit import record_audit


def _stats_map(db: Session) -> dict[int, tuple[int, int]]:
    """一次查出全部板块的（客户数, 重点客户数），避免逐个板块查（N+1）。"""
    rows = db.execute(
        select(
            CustomerSector.sector_id,
            func.count(CustomerSector.id),
            func.coalesce(func.sum(Customer.is_key_customer), 0),
        )
        .join(Customer, Customer.id == CustomerSector.customer_id)
        .group_by(CustomerSector.sector_id)
    ).all()
    return {int(sid): (int(total), int(key_cnt)) for sid, total, key_cnt in rows}


def _to_out(sector: Sector, stats: dict[int, tuple[int, int]]) -> SectorOut:
    total, key_count = stats.get(sector.id, (0, 0))
    return SectorOut(
        id=sector.id,
        name=sector.name,
        description=sector.description,
        color=sector.color,
        sort_order=sector.sort_order,
        is_active=sector.is_active,
        customer_count=total,
        key_customer_count=key_count,
    )


def list_sectors(db: Session, *, include_inactive: bool = False) -> list[SectorOut]:
    stmt = select(Sector).order_by(Sector.sort_order, Sector.id)
    if not include_inactive:
        stmt = stmt.where(Sector.is_active.is_(True))
    sectors = db.execute(stmt).scalars().all()
    stats = _stats_map(db)
    return [_to_out(s, stats) for s in sectors]


def get_sector(db: Session, sector_id: int) -> Sector:
    sector = db.get(Sector, sector_id)
    if sector is None:
        raise NotFoundError("板块不存在")
    return sector


def create_sector(db: Session, payload: SectorCreate, *, actor: str = "user") -> SectorOut:
    # 板块名唯一是**跨软删除**的（m2a §6）：软删的板块占着名字，避免恢复时撞名
    exists = db.execute(select(Sector).where(Sector.name == payload.name)).scalar_one_or_none()
    if exists is not None:
        hint = "（该板块已被删除，可在板块管理中恢复）" if not exists.is_active else ""
        raise ConflictError(f"该板块名已存在{hint}", field="name")

    sort_order = payload.sort_order
    if sort_order is None:
        max_order = db.execute(select(func.max(Sector.sort_order))).scalar_one_or_none()
        sort_order = (max_order or 0) + 10  # 留间隙，便于后续插入排序

    sector = Sector(
        name=payload.name,
        description=payload.description,
        color=payload.color,
        sort_order=sort_order,
        is_active=True,
    )
    db.add(sector)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="sector_create",
        entity_type="sector",
        entity_id=sector.id,
        after={"name": sector.name},
    )
    return _to_out(sector, {})


def update_sector(
    db: Session, sector_id: int, payload: SectorUpdate, *, actor: str = "user"
) -> SectorOut:
    sector = get_sector(db, sector_id)

    if payload.name is not None and payload.name != sector.name:
        clash = db.execute(
            select(Sector).where(Sector.name == payload.name, Sector.id != sector_id)
        ).scalar_one_or_none()
        if clash is not None:
            raise ConflictError("该板块名已存在", field="name")
        sector.name = payload.name

    if payload.description is not None:
        sector.description = payload.description
    if payload.color is not None:
        sector.color = payload.color
    if payload.sort_order is not None:
        sector.sort_order = payload.sort_order

    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="sector_update",
        entity_type="sector",
        entity_id=sector.id,
        after={"name": sector.name},
    )
    return _to_out(sector, _stats_map(db))


def delete_impact(db: Session, sector_id: int) -> SectorDeleteImpact:
    """软删除前的影响面 —— 供二次确认弹窗展示（m2a §4.3）。"""
    sector = get_sector(db, sector_id)
    total = db.execute(
        select(func.count(CustomerSector.id)).where(CustomerSector.sector_id == sector_id)
    ).scalar_one()
    primary = db.execute(
        select(func.count(CustomerSector.id)).where(
            CustomerSector.sector_id == sector_id, CustomerSector.is_primary.is_(True)
        )
    ).scalar_one()
    return SectorDeleteImpact(
        sector_id=sector.id,
        sector_name=sector.name,
        customer_count=int(total),
        primary_customer_count=int(primary),
    )


def _recompute_primary_for_customers(db: Session, customer_ids: list[int]) -> None:
    """为受影响的客户重算主归属：取剩余**启用**板块中 sort_order 最小者。

    没有剩余板块则留空（客户回到存量底座）。这是软删除板块后的收尾动作。
    """
    for customer_id in customer_ids:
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
            continue  # 无可用板块 → 保持无主归属，符合不变式
        for link in links:
            link.is_primary = link.id == links[0].id


def soft_delete_sector(db: Session, sector_id: int, *, actor: str = "user") -> SectorDeleteImpact:
    """软删除板块（m2a §4.3）。

    顺序很关键：**先摘掉本板块的主归属标记，再置 is_active=false，最后重算**。
    若先置 inactive 再重算，重算时本板块已被排除，同样正确；
    但若漏掉"先摘标记"这一步，部分唯一索引会拦下"新主归属"的写入（同客户已有 true）。
    """
    sector = get_sector(db, sector_id)
    impact = delete_impact(db, sector_id)

    affected = (
        db.execute(
            select(CustomerSector.customer_id).where(
                CustomerSector.sector_id == sector_id, CustomerSector.is_primary.is_(True)
            )
        )
        .scalars()
        .all()
    )

    # 1) 摘掉本板块的主归属标记
    db.execute(
        CustomerSector.__table__.update()
        .where(CustomerSector.sector_id == sector_id, CustomerSector.is_primary.is_(True))
        .values(is_primary=False)
    )
    db.flush()

    # 2) 软删除
    sector.is_active = False
    db.flush()

    # 3) 为受影响客户重算主归属
    _recompute_primary_for_customers(db, list(affected))
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="sector_delete",
        entity_type="sector",
        entity_id=sector.id,
        before={"name": sector.name},
        after={"is_active": False, "primary_reassigned": len(affected)},
    )
    return impact


def restore_sector(db: Session, sector_id: int, *, actor: str = "user") -> SectorOut:
    """恢复板块。

    **不自动恢复原主归属**（m2a §4.3）：原关联已被降级为普通关联，
    静默改回会让用户不明所以。需要的话由用户显式「设为主归属」。
    """
    sector = get_sector(db, sector_id)
    sector.is_active = True
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="sector_restore",
        entity_type="sector",
        entity_id=sector.id,
        after={"name": sector.name},
    )
    return _to_out(sector, _stats_map(db))


def reorder_sectors(db: Session, items: list[SectorReorderItem], *, actor: str = "user") -> None:
    for item in items:
        sector = db.get(Sector, item.id)
        if sector is None:
            raise NotFoundError(f"板块 {item.id} 不存在")
        sector.sort_order = item.sort_order
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="sector_reorder",
        entity_type="sector",
        after={"count": len(items)},
    )
