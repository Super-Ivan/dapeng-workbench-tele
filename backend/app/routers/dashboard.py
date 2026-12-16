"""首页驾驶舱接口（对应 PRD m2b §3.2）。

一次请求返回整屏所需数据，而不是拆成 4 个接口 —— 首页是首屏，
四个并发请求在局域网 NAS 上的收益远不如"一次拿全、一次渲染"来得稳。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.dashboard import DashboardBadge, DashboardOut
from app.security import Principal, require_user
from app.services import dashboard as dashboard_service

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


@router.get("", response_model=DashboardOut)
def get_dashboard(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> DashboardOut:
    return dashboard_service.build_dashboard(db)


@router.get("/badge", response_model=DashboardBadge)
def get_dashboard_badge(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> DashboardBadge:
    """侧边栏「今日待跟进」的超期数角标（system-overview §3.1）。

    ⚠️ 必须声明在 `""` **之后**没有冲突（路径不同），但要注意：本路由是
    `/api/dashboard/badge`，不会与任何 `/{id}` 路由相撞 —— dashboard 没有动态段。

    只返回计数而不复用 `/api/dashboard`：侧栏在**每个页面**都渲染，
    为显示一个数字把整屏（超期/今日/待走访的完整清单）拉一遍不值得。
    """
    return dashboard_service.build_badge(db)
