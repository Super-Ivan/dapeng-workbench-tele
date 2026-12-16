"""走访记录接口（对应 PRD m2b §4.1 / §5.1）。

走访与其下的内联跟进事项**同一事务**写入；`last_visit_date` 的维护也在同一事务内，
不在此层做任何派生字段的二次计算（唯一来源是 `services/visits.py`）。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX_STANDARD
from app.schemas.common import MessageResponse, Page
from app.schemas.visit import (
    VisitCreate,
    VisitDeleteRequest,
    VisitDetail,
    VisitListItem,
    VisitUpdate,
)
from app.security import Principal, require_user
from app.services import visits as visit_service

router = APIRouter(prefix="/api/visits", tags=["visits"])


@router.get("", response_model=Page[VisitListItem])
def list_visits(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_STANDARD),
    customer_id: int | None = Query(default=None),
    owner_manager_id: int | None = Query(
        default=None, description="按走访归属快照筛选，非客户当前经理"
    ),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    keyword: str | None = Query(default=None, description="按摘要或关键结论模糊匹配"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> Page[VisitListItem]:
    return visit_service.list_visits(
        db,
        page=page,
        page_size=page_size,
        customer_id=customer_id,
        owner_manager_id=owner_manager_id,
        date_from=date_from,
        date_to=date_to,
        keyword=keyword,
    )


@router.post("", response_model=VisitDetail, status_code=201)
def create_visit(
    payload: VisitCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> VisitDetail:
    visit = visit_service.create_visit(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return visit_service.get_visit_detail(db, visit.id)


@router.get("/{visit_id}", response_model=VisitDetail)
def get_visit(
    visit_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> VisitDetail:
    return visit_service.get_visit_detail(db, visit_id)


@router.patch("/{visit_id}", response_model=VisitDetail)
def update_visit(
    visit_id: int,
    payload: VisitUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> VisitDetail:
    visit_service.update_visit(db, visit_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return visit_service.get_visit_detail(db, visit_id)


@router.post("/{visit_id}/delete", response_model=MessageResponse)
def delete_visit(
    visit_id: int,
    payload: VisitDeleteRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MessageResponse:
    """删除走访。

    用 POST 而非 DELETE 是因为需要携带 `delete_follow_ups` 这个语义开关 ——
    它决定了其下跟进事项**保留为独立事项**还是**一并删除**，是两种截然不同的后果，
    不适合塞进查询参数（会让「手滑删掉一堆待办」变得太容易）。
    """
    visit_service.delete_visit(
        db, visit_id, delete_follow_ups=payload.delete_follow_ups, actor=principal.name
    )
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return MessageResponse(detail="走访记录已删除")
