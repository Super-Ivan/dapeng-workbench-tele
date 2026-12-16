"""组织维度接口：小组与客户经理。

**读写**。组织可由界面维护（建组 / 改名 / 调序 / 停用、经理建号 / 改名 / 调组 / 调序 / 停用），
同时仍支持上游导入覆盖（`services/org_import.py`，导入不删除缺席者）。

## 两条纪律

1. **不做物理删除，一律软停用**（`toggle-active`）。客户 / 走访 / 跟进事项都按
   `manager_id` 归因，物理删除会让历史记录指向不存在的行。
2. **停用小组不级联改成员**。停用只表示「该组不再出现在启用列表」，成员的
   `group_id` 保持原样 —— 强改归属会扰动按 `managers.group_id` 汇总的积分榜。

需要看已停用的组织时，两个 `GET` 都支持 `include_inactive=true`。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.org import GroupCreate, GroupUpdate, ManagerCreate, ManagerUpdate
from app.schemas.sector import GroupOut, ManagerOut
from app.security import Principal, require_user
from app.services import org as org_service

router = APIRouter(prefix="/api/org", tags=["org"])


# ============================================================
# 读取（下拉选项 / 筛选器 / 组织维护列表）
# ============================================================


@router.get("/groups", response_model=list[GroupOut])
def list_groups(
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> list[GroupOut]:
    return org_service.list_groups(db, include_inactive=include_inactive)


@router.get("/managers", response_model=list[ManagerOut])
def list_managers(
    include_inactive: bool = Query(default=False),
    group_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> list[ManagerOut]:
    return org_service.list_managers(db, include_inactive=include_inactive, group_id=group_id)


# ============================================================
# 小组写入
# ============================================================


@router.post("/groups", response_model=GroupOut, status_code=201)
def create_group(
    payload: GroupCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> GroupOut:
    """新建小组。重名（**含已停用的**）返回 409。"""
    result = org_service.create_group(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.put("/groups/{group_id}", response_model=GroupOut)
def update_group(
    group_id: int,
    payload: GroupUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> GroupOut:
    """改名 / 调整排序（局部更新，只改显式传入的字段）。"""
    result = org_service.update_group(db, group_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/groups/{group_id}/toggle-active", response_model=GroupOut)
def toggle_group_active(
    group_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> GroupOut:
    """启用 / 停用小组。

    **停用不级联改成员**：成员的小组归属保留，只是该组不再出现在启用列表。
    """
    result = org_service.toggle_group_active(db, group_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


# ============================================================
# 客户经理写入
# ============================================================


@router.post("/managers", response_model=ManagerOut, status_code=201)
def create_manager(
    payload: ManagerCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ManagerOut:
    """新建客户经理。`group_id` 可空（未分组），给了就必须存在（否则 404）。"""
    result = org_service.create_manager(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.put("/managers/{manager_id}", response_model=ManagerOut)
def update_manager(
    manager_id: int,
    payload: ManagerUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ManagerOut:
    """改名 / 调组 / 调序（局部更新）。

    `group_id` 不传=不改组；显式传 `null`=移出小组；传 id=改到该组（必须存在）。
    """
    result = org_service.update_manager(db, manager_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/managers/{manager_id}/toggle-active", response_model=ManagerOut)
def toggle_manager_active(
    manager_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> ManagerOut:
    """启用 / 停用客户经理。停用后不再出现在启用下拉列表，历史归因不受影响。"""
    result = org_service.toggle_manager_active(db, manager_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result
