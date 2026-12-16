"""板块接口（对应 PRD m2a §4）。

设计要点：**删除是软删除**，返回的是影响面（`SectorDeleteImpact`）而非空响应 ——
前端需要据此给出「有 N 个客户的主归属将被重算」的二次确认，静默删除会让用户
在客户列表里突然发现主归属变了却不知何故。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.common import MessageResponse
from app.schemas.sector import (
    SectorCreate,
    SectorDeleteImpact,
    SectorOut,
    SectorReorderRequest,
    SectorUpdate,
)
from app.security import Principal, require_user
from app.services import sectors as sector_service

router = APIRouter(prefix="/api/sectors", tags=["sectors"])


@router.get("", response_model=list[SectorOut])
def list_sectors(
    include_inactive: bool = Query(
        default=False, description="true 时连同已删除板块一起返回（板块管理页的「回收站」视图）"
    ),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> list[SectorOut]:
    return sector_service.list_sectors(db, include_inactive=include_inactive)


@router.post("", response_model=SectorOut, status_code=201)
def create_sector(
    payload: SectorCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> SectorOut:
    result = sector_service.create_sector(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.get("/{sector_id}/delete-impact", response_model=SectorDeleteImpact)
def get_delete_impact(
    sector_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> SectorDeleteImpact:
    """删除前预览影响面。

    单独一个 GET 而非把影响面塞进 DELETE 的响应里：前端要在**用户点确认之前**展示，
    放在 DELETE 里就晚了（那时已经删了）。
    """
    return sector_service.delete_impact(db, sector_id)


@router.patch("/{sector_id}", response_model=SectorOut)
def update_sector(
    sector_id: int,
    payload: SectorUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> SectorOut:
    result = sector_service.update_sector(db, sector_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.delete("/{sector_id}", response_model=SectorDeleteImpact)
def delete_sector(
    sector_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> SectorDeleteImpact:
    """软删除板块。返回影响面供前端提示「已重算 N 位客户的主归属」。"""
    result = sector_service.soft_delete_sector(db, sector_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/{sector_id}/restore", response_model=SectorOut)
def restore_sector(
    sector_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> SectorOut:
    """恢复板块。**不自动恢复原主归属**（m2a §4.3）。"""
    result = sector_service.restore_sector(db, sector_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.post("/reorder", response_model=MessageResponse)
def reorder_sectors(
    payload: SectorReorderRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MessageResponse:
    """批量调整排序。

    注册顺序说明：`/reorder` 与 `/{sector_id}/restore` 段数不同，当前不会冲突；
    但若日后新增单段的 `POST /api/sectors/{sector_id}`，必须把本路由注册在它之前 ——
    FastAPI 按注册顺序匹配，否则 `reorder` 会被当作 sector_id 吞掉。
    """
    sector_service.reorder_sectors(db, payload.items, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return MessageResponse(detail=f"已更新 {len(payload.items)} 个板块的排序")
