"""组织维度服务：小组与客户经理。

用途主要是**下拉选项**与**筛选器**，因此返回的是扁平的、带展示名的结构，
而不是把 ORM 关系图整个丢给前端。客户数一并带出，使前端能显示
「张三（23）」这类提示，避免选错同名的人。

## 写入（界面维护）

组织可由界面维护（建组 / 改名 / 调序 / 停用），同时**保留上游导入覆盖**这条通道
（见 `services/org_import.py`）。两条路径共用本文件的模型，但纪律一致：

- **不做物理删除**：停用一律置 `is_active=false`。历史客户 / 走访 / 跟进事项都按
  `manager_id` 归因，物理删除会让历史记录指向不存在的行。
- **小组名唯一跨停用**：数据库 `groups.name` 有唯一约束，仅停用（不删）意味着
  停用的组仍占用名字 —— 与板块服务同一取舍，重名创建直接 409 而不是静默复用。
- **停用小组不级联改成员**：成员的 `group_id` 保持原样。停用的语义只是「该组不再
  出现在启用列表」，成员归属仍在；强改归属会在积分榜（按 `managers.group_id` 汇总）
  上凭空制造分差，属于破坏性副作用。
- 每次写入记审计（操作者 / 动作 / 前后值）。
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import ConflictError, NotFoundError
from app.models.customer import Customer
from app.models.org import Group, Manager
from app.schemas.org import GroupCreate, GroupUpdate, ManagerCreate, ManagerUpdate
from app.schemas.sector import GroupOut, ManagerOut
from app.services.audit import record_audit


def _to_group_out(group: Group) -> GroupOut:
    return GroupOut(id=group.id, name=group.name, is_active=bool(group.is_active))


def _customer_count_map(db: Session) -> dict[int, int]:
    """一次查出每位客户经理名下的客户数，避免逐个经理查询。"""
    rows = db.execute(
        select(Customer.manager_id, func.count(Customer.id))
        .where(Customer.manager_id.is_not(None))
        .group_by(Customer.manager_id)
    ).all()
    return {int(mid): int(cnt) for mid, cnt in rows if mid is not None}


def list_groups(db: Session, *, include_inactive: bool = False) -> list[GroupOut]:
    stmt = select(Group).order_by(Group.sort_order, Group.id)
    if not include_inactive:
        stmt = stmt.where(Group.is_active.is_(True))
    return [_to_group_out(g) for g in db.execute(stmt).scalars().all()]


def list_managers(
    db: Session,
    *,
    include_inactive: bool = False,
    group_id: int | None = None,
) -> list[ManagerOut]:
    stmt = select(Manager, Group).outerjoin(Group, Group.id == Manager.group_id)
    if not include_inactive:
        stmt = stmt.where(Manager.is_active.is_(True))
    if group_id is not None:
        stmt = stmt.where(Manager.group_id == group_id)
    stmt = stmt.order_by(Manager.sort_order, Manager.id)

    counts = _customer_count_map(db)
    result: list[ManagerOut] = []
    for manager, group in db.execute(stmt).all():
        result.append(
            ManagerOut(
                id=manager.id,
                name=manager.name,
                group_id=manager.group_id,
                group_name=group.name if group else None,
                is_active=bool(manager.is_active),
                customer_count=counts.get(manager.id, 0),
            )
        )
    return result


def get_manager(db: Session, manager_id: int) -> Manager | None:
    return db.get(Manager, manager_id)


def get_group(db: Session, group_id: int) -> Group:
    group = db.get(Group, group_id)
    if group is None:
        raise NotFoundError("小组不存在")
    return group


def _get_manager_or_404(db: Session, manager_id: int) -> Manager:
    manager = get_manager(db, manager_id)
    if manager is None:
        raise NotFoundError("客户经理不存在")
    return manager


def _next_sort_order(db: Session, column) -> int:
    """留空排序时的默认值：取当前最大值 + 10，留间隙便于后续插入。"""
    max_order = db.execute(select(func.max(column))).scalar_one_or_none()
    return (max_order or 0) + 10


def _ensure_group_exists(db: Session, group_id: int) -> None:
    if db.get(Group, group_id) is None:
        raise NotFoundError("指定的小组不存在", field="group_id")


# ------------------------------------------------------------
# 小组写入
# ------------------------------------------------------------


def create_group(db: Session, payload: GroupCreate, *, actor: str = "user") -> GroupOut:
    # 唯一性跨停用（与数据库 UNIQUE 约束一致）：停用的组仍占名，避免恢复时撞名
    exists = db.execute(select(Group).where(Group.name == payload.name)).scalar_one_or_none()
    if exists is not None:
        hint = "（该小组已停用，可在组织维护中重新启用）" if not exists.is_active else ""
        raise ConflictError(f"该小组名已存在{hint}", field="name")

    sort_order = payload.sort_order
    if sort_order is None:
        sort_order = _next_sort_order(db, Group.sort_order)

    group = Group(name=payload.name, sort_order=sort_order, is_active=True)
    db.add(group)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="group_create",
        entity_type="group",
        entity_id=group.id,
        after={"name": group.name, "sort_order": group.sort_order, "is_active": True},
    )
    return _to_group_out(group)


def update_group(
    db: Session, group_id: int, payload: GroupUpdate, *, actor: str = "user"
) -> GroupOut:
    group = get_group(db, group_id)
    data = payload.model_dump(exclude_unset=True)
    before = {"name": group.name, "sort_order": group.sort_order}

    new_name = data.get("name")
    if new_name is not None and new_name != group.name:
        clash = db.execute(
            select(Group).where(Group.name == new_name, Group.id != group_id)
        ).scalar_one_or_none()
        if clash is not None:
            raise ConflictError("该小组名已存在", field="name")
        group.name = new_name

    if data.get("sort_order") is not None:
        group.sort_order = data["sort_order"]

    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="group_update",
        entity_type="group",
        entity_id=group.id,
        before=before,
        after={"name": group.name, "sort_order": group.sort_order},
    )
    return _to_group_out(group)


def toggle_group_active(db: Session, group_id: int, *, actor: str = "user") -> GroupOut:
    """启用 / 停用小组。

    **停用不级联改成员**：成员的 `group_id` 保持原样 —— 停用只意味着该组不再出现在
    启用列表，成员归属仍在（改归属会扰动按组汇总的积分榜）。
    """
    group = get_group(db, group_id)
    before = bool(group.is_active)
    group.is_active = not before
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="group_toggle_active",
        entity_type="group",
        entity_id=group.id,
        before={"is_active": before},
        after={"is_active": bool(group.is_active)},
    )
    return _to_group_out(group)


# ------------------------------------------------------------
# 客户经理写入
# ------------------------------------------------------------


def create_manager(db: Session, payload: ManagerCreate, *, actor: str = "user") -> ManagerOut:
    if payload.group_id is not None:
        _ensure_group_exists(db, payload.group_id)

    sort_order = payload.sort_order
    if sort_order is None:
        sort_order = _next_sort_order(db, Manager.sort_order)

    manager = Manager(
        name=payload.name,
        group_id=payload.group_id,
        sort_order=sort_order,
        is_active=True,
    )
    db.add(manager)
    db.flush()

    group = db.get(Group, manager.group_id) if manager.group_id else None
    record_audit(
        db=db,
        actor=actor,
        action="manager_create",
        entity_type="manager",
        entity_id=manager.id,
        after={
            "name": manager.name,
            "group_id": manager.group_id,
            "sort_order": manager.sort_order,
            "is_active": True,
        },
    )
    return ManagerOut(
        id=manager.id,
        name=manager.name,
        group_id=manager.group_id,
        group_name=group.name if group else None,
        is_active=True,
        customer_count=0,
    )


def update_manager(
    db: Session, manager_id: int, payload: ManagerUpdate, *, actor: str = "user"
) -> ManagerOut:
    manager = _get_manager_or_404(db, manager_id)
    data = payload.model_dump(exclude_unset=True)
    before = {"name": manager.name, "group_id": manager.group_id, "sort_order": manager.sort_order}

    new_name = data.get("name")
    if new_name is not None:
        manager.name = new_name

    # 关键：区分「没传」与「传 null」。exclude_unset 保证只有显式出现的键才在 data 里。
    if "group_id" in data:
        new_group_id = data["group_id"]
        if new_group_id is not None:
            _ensure_group_exists(db, new_group_id)
        manager.group_id = new_group_id

    if data.get("sort_order") is not None:
        manager.sort_order = data["sort_order"]

    db.flush()
    group = db.get(Group, manager.group_id) if manager.group_id else None
    record_audit(
        db=db,
        actor=actor,
        action="manager_update",
        entity_type="manager",
        entity_id=manager.id,
        before=before,
        after={
            "name": manager.name,
            "group_id": manager.group_id,
            "sort_order": manager.sort_order,
        },
    )
    return ManagerOut(
        id=manager.id,
        name=manager.name,
        group_id=manager.group_id,
        group_name=group.name if group else None,
        is_active=bool(manager.is_active),
        customer_count=_customer_count_map(db).get(manager.id, 0),
    )


def toggle_manager_active(db: Session, manager_id: int, *, actor: str = "user") -> ManagerOut:
    manager = _get_manager_or_404(db, manager_id)
    before = bool(manager.is_active)
    manager.is_active = not before
    db.flush()
    group = db.get(Group, manager.group_id) if manager.group_id else None
    record_audit(
        db=db,
        actor=actor,
        action="manager_toggle_active",
        entity_type="manager",
        entity_id=manager.id,
        before={"is_active": before},
        after={"is_active": bool(manager.is_active)},
    )
    return ManagerOut(
        id=manager.id,
        name=manager.name,
        group_id=manager.group_id,
        group_name=group.name if group else None,
        is_active=bool(manager.is_active),
        customer_count=_customer_count_map(db).get(manager.id, 0),
    )
