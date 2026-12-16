"""跟进事项接口（对应 PRD m2b §4.2 / §5.2）。

`PATCH /{id}` 刻意在 schema 层**不做**「截止日期不可早于今天」的校验（见 `schemas/visit.py`
的 `FollowUpUpdate` 说明）：那条规则只在用户主动改动截止日期时生效，校验落在服务层。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX_STANDARD
from app.schemas.common import MessageResponse, Page
from app.schemas.visit import (
    BatchCompleteRequest,
    BatchCompleteResult,
    FollowUpCreate,
    FollowUpOut,
    FollowUpStatusUpdate,
    FollowUpUpdate,
)
from app.security import Principal, require_user
from app.services import follow_ups as follow_up_service

router = APIRouter(prefix="/api/follow-ups", tags=["follow-ups"])


@router.get("", response_model=Page[FollowUpOut])
def list_follow_ups(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_STANDARD),
    statuses: list[str] | None = Query(default=None, description="多选，命中任一即匹配"),
    priorities: list[str] | None = Query(default=None, description="多选"),
    customer_id: int | None = Query(default=None),
    owner_manager_id: int | None = Query(default=None),
    due_from: date | None = Query(default=None),
    due_to: date | None = Query(default=None),
    keyword: str | None = Query(default=None, description="按事项内容模糊匹配"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> Page[FollowUpOut]:
    return follow_up_service.list_follow_ups(
        db,
        page=page,
        page_size=page_size,
        statuses=statuses,
        priorities=priorities,
        customer_id=customer_id,
        owner_manager_id=owner_manager_id,
        due_from=due_from,
        due_to=due_to,
        keyword=keyword,
    )


@router.post("", response_model=FollowUpOut, status_code=201)
def create_follow_up(
    payload: FollowUpCreate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> FollowUpOut:
    """独立创建跟进事项（不挂在走访下）。"""
    fu = follow_up_service.create_follow_up(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return follow_up_service.to_out(fu)


@router.post("/batch-complete", response_model=BatchCompleteResult)
def batch_complete(
    payload: BatchCompleteRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> BatchCompleteResult:
    """批量办结。结果里会报出被跳过的条数（已办结的不重复处理）。

    注册顺序说明：本路由需在 `/{follow_up_id}` 类路由之前注册 —— 目前段数不同不冲突，
    但新增单段路径参数路由时必须留意（FastAPI 按注册顺序匹配）。
    """
    result = follow_up_service.batch_complete(db, payload.ids, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return result


@router.patch("/{follow_up_id}", response_model=FollowUpOut)
def update_follow_up(
    follow_up_id: int,
    payload: FollowUpUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> FollowUpOut:
    fu = follow_up_service.update_follow_up(db, follow_up_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return follow_up_service.to_out(fu)


@router.put("/{follow_up_id}/status", response_model=FollowUpOut)
def change_status(
    follow_up_id: int,
    payload: FollowUpStatusUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> FollowUpOut:
    """变更状态（待跟进 → 进行中 → 已完成 / 已关闭）。

    用 PUT：状态是整体赋值、幂等，不是部分修改。进入终止态后该事项自动退出提醒范围。
    """
    fu = follow_up_service.change_status(db, follow_up_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return follow_up_service.to_out(fu)


@router.delete("/{follow_up_id}", response_model=MessageResponse)
def delete_follow_up(
    follow_up_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MessageResponse:
    follow_up_service.delete_follow_up(db, follow_up_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return MessageResponse(detail="跟进事项已删除")
