"""工作台级设置接口（`/api/settings/*`）。

访问控制：仅用户会话（`require_user`）。这是**工作台级**配置而不是某个业务实体，
服务令牌（采集器 / Agent）无权读写。写操作记审计。

路由顺序：本 router 只有单段静态子路径（`/public-url`、`/onboarding`），
不使用 `/{id}` 动态段，因此不存在"动态段吞掉静态段"的问题。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.settings import (
    OnboardingStateOut,
    OnboardingUpdateIn,
    PublicUrlOut,
    PublicUrlUpdate,
)
from app.security import Principal, require_user
from app.services import settings as settings_service

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("/public-url", response_model=PublicUrlOut)
def get_public_url(
    request: Request,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> PublicUrlOut:
    """读取对外地址状态：覆盖值、最终生效值、来源。"""
    return settings_service.public_url_state(db, request)


@router.put("/public-url", response_model=PublicUrlOut)
def put_public_url(
    payload: PublicUrlUpdate,
    request: Request,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> PublicUrlOut:
    """设置 / 清除对外地址覆盖。

    **传 `null` 或空串 = 清除覆盖**，回到自动推断。
    非空值要求以 `http://` 或 `https://` 开头（尾斜杠会被去掉），否则 400。
    """
    settings_service.update_public_url(db, payload.public_url, actor=principal.name)
    db.commit()
    return settings_service.public_url_state(db, request)


@router.get("/onboarding", response_model=OnboardingStateOut)
def get_onboarding(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> OnboardingStateOut:
    """读取新手引导「已看过」标记：`seen_at` 为 null 表示从没看过。"""
    return settings_service.onboarding_state(db)


@router.put("/onboarding", response_model=OnboardingStateOut)
def put_onboarding(
    payload: OnboardingUpdateIn,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> OnboardingStateOut:
    """设置 / 清除新手引导「已看过」标记。

    `{"seen": true}` = 标记为已看过（写入当前时间）；`{"seen": false}` = 清除标记
    （供「重新显示引导」）。返回**完整最新状态**，界面无需再 GET 一次。
    """
    settings_service.update_onboarding_seen(db, payload.seen, actor=principal.name)
    db.commit()
    return settings_service.onboarding_state(db)
