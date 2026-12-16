"""商机接口（对应 PROJECT_SPEC §5 契约与 PRD m3 §4/§5）。

**路由声明顺序有实际后果**：`/board` 与 `/badge` 必须排在 `/{opportunity_id}` 之前。
否则 FastAPI 会先匹配上 `/{opportunity_id}`，再把 `"board"` 当整数解析而返回 422 ——
这类错误在本地起服务时表现为「接口莫名其妙 422」，很难一眼看出是顺序问题。

**一处刻意的重复**：`/api/opportunities/{id}` 同时提供 GET 与 PUT（PROJECT_SPEC §5 的写法），
而 `PUT` 只做字段编辑、**不含阶段**。阶段变更单独走 `/stage`：那里有回退备注校验、
留痕、签约金额提示一整套规则，允许在通用编辑里改阶段等于给这些规则开后门。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.enums import PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX_STANDARD
from app.schemas.common import FacetsOut, MessageResponse, Page
from app.schemas.opportunity import (
    BoardResponse,
    OpportunityBadge,
    OpportunityCreate,
    OpportunityDetail,
    OpportunityListItem,
    OpportunityUpdate,
    StageChangeRequest,
    StageLogOut,
)
from app.security import Principal, require_user
from app.services import opportunity as opportunity_service

router = APIRouter(prefix="/api/opportunities", tags=["opportunities"])


# ============================================================
# 列表 / 新增
# ============================================================


@router.get("", response_model=Page[OpportunityListItem])
def list_opportunities(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=PAGE_SIZE_DEFAULT, ge=1, le=PAGE_SIZE_MAX_STANDARD),
    customer_id: int | None = Query(default=None, description="客户详情页商机区用"),
    manager_ids: list[int] | None = Query(
        default=None, description="按负责客户经理筛选，**多选**，命中任一即匹配（OR）"
    ),
    sector_ids: list[int] | None = Query(default=None, description="多选，命中任一即匹配（OR）"),
    stages: list[str] | None = Query(default=None, description="多选，缺省只看在途（除非 scope=all）"),
    keyword: str | None = Query(default=None, description="按商机名或客户名模糊匹配"),
    source_kind: list[str] | None = Query(
        default=None,
        description=(
            "来源类型，多选，命中任一即匹配（OR）。取值 signal（片区动态）/ renewal（续约到期）"
            "/ visit（走访）/ project（项目）/ manual（手动）"
        ),
    ),
    scope: str | None = Query(
        default=None,
        description="范围：in_progress（仅 lead~requirement，默认）/ all（含签约录单/交付实施/丢单和归档）",
    ),
    overdue: bool = Query(default=False, description="只看超期：在途且 next_action_date < 今天"),
    stalled: bool = Query(default=False, description="只看停滞：在途且 stage_changed_at 距今 >90 天"),
    est_close_month: str | None = Query(
        default=None, description="预计签约月份 YYYY-MM，左闭右开"
    ),
    sort: str = Query(
        default="stage_changed",
        description="stage_changed / est_close_date / est_amount / next_action_date / created",
    ),
    order: str = Query(default="desc", description="asc / desc"),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> Page[OpportunityListItem]:
    return opportunity_service.list_opportunities(
        db,
        page=page,
        page_size=page_size,
        customer_id=customer_id,
        manager_ids=manager_ids,
        sector_ids=sector_ids,
        stages=stages,
        keyword=keyword,
        est_close_month=est_close_month,
        source_kind=source_kind,
        scope=scope,
        overdue=overdue,
        stalled=stalled,
        sort=sort,
        order=order,
    )


@router.post("", response_model=OpportunityDetail, status_code=201)
def create_opportunity(
    payload: OpportunityCreate,
    from_visit_id: int | None = Query(
        default=None,
        description="从走访详情页「由此走访创建商机」带入，等价于 body 里的 source_visit_id",
    ),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> OpportunityDetail:
    """新增商机。

    `from_visit_id` 与 body 里的 `source_visit_id` 是同一件事的两种传法：
    前者便于前端直接拼 URL 跳转，后者便于一次性提交表单。两者都给了取 URL 参数，
    因为 URL 参数是「用户点进来的入口」，比表单字段更接近事实来源。
    """
    if from_visit_id is not None:
        payload = payload.model_copy(update={"source_visit_id": from_visit_id})

    opp = opportunity_service.create_opportunity(db, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    detail = opportunity_service.get_opportunity_detail(db, opp.id)
    # 重名是「黄色警告且不阻断」（m3 §2.1），故走响应字段而非 409
    detail.duplicate_warning = opportunity_service.duplicate_warning(db, opp)
    return detail


# ============================================================
# 看板 / 角标（必须在 /{opportunity_id} 之前声明）
# ============================================================


@router.get("/board", response_model=BoardResponse)
def get_board(
    manager_ids: list[int] | None = Query(
        default=None, description="按负责客户经理筛选，**多选**，命中任一即匹配（OR）"
    ),
    sector_ids: list[int] | None = Query(default=None),
    stages: list[str] | None = Query(
        default=None, description="阶段多选，命中任一即匹配（OR）；显式指定后不再叠加默认在途"
    ),
    keyword: str | None = Query(default=None, description="按商机名或客户名模糊匹配"),
    source_kind: list[str] | None = Query(
        default=None,
        description=(
            "来源类型，多选（OR）：signal（片区动态）/ renewal（续约到期）/ visit（走访）"
            "/ project（项目）/ manual（手动）"
        ),
    ),
    scope: str | None = Query(
        default=None,
        description="范围：in_progress（默认）/ all。**以本参数为准**（设计稿 §3.8 B9）",
    ),
    overdue: bool = Query(default=False, description="只看超期：在途且 next_action_date < 今天"),
    stalled: bool = Query(default=False, description="只看停滞：在途且 stage_changed_at 距今 >90 天"),
    est_close_month: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> BoardResponse:
    """商机看板：统计条 + 恒定的全 6 阶段列，一次返回。

    6 列**结构恒在**，筛选只决定列里有没有卡片。统计条与各列用同一份筛选实现
    （`_opportunity_conditions`），避免「统计说 17 条、列里只有 12 条」。
    """
    return opportunity_service.get_board(
        db,
        manager_ids=manager_ids,
        sector_ids=sector_ids,
        stages=stages,
        keyword=keyword,
        source_kind=source_kind,
        est_close_month=est_close_month,
        scope=scope,
        overdue=overdue,
        stalled=stalled,
    )


@router.get("/facets", response_model=FacetsOut)
def get_board_facets(
    manager_ids: list[int] | None = Query(default=None),
    sector_ids: list[int] | None = Query(default=None),
    stages: list[str] | None = Query(default=None),
    keyword: str | None = Query(default=None),
    source_kind: list[str] | None = Query(default=None),
    est_close_month: str | None = Query(default=None),
    scope: str | None = Query(default=None, description="in_progress（默认）/ all"),
    overdue: bool = Query(default=False),
    stalled: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> FacetsOut:
    """筛选面板每个选项的命中条数（4 个维度：客户经理 / 板块 / 阶段 / 来源）。

    路径与片区动态的 `/api/monitor/events/facets` 同形，两侧共用同一份前端组件。

    ⚠️ 本路由必须排在 `/{opportunity_id}` **之前**：否则 `"facets"` 会被当成路径参数
    尝试解析成整数，表现为莫名其妙的 422。
    """
    return opportunity_service.get_board_facets(
        db,
        manager_ids=manager_ids,
        sector_ids=sector_ids,
        stages=stages,
        keyword=keyword,
        source_kind=source_kind,
        est_close_month=est_close_month,
        scope=scope,
        overdue=overdue,
        stalled=stalled,
    )


@router.get("/badge", response_model=OpportunityBadge)
def get_badge(
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> OpportunityBadge:
    """导航「商机」角标 = 行动超期数 + 停滞数（m3 §3.6）。商机不进首页、不进推送层。"""
    return opportunity_service.get_badge(db)


# ============================================================
# 详情 / 编辑 / 删除
# ============================================================


@router.get("/{opportunity_id}", response_model=OpportunityDetail)
def get_opportunity(
    opportunity_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> OpportunityDetail:
    return opportunity_service.get_opportunity_detail(db, opportunity_id)


@router.put("/{opportunity_id}", response_model=OpportunityDetail)
def update_opportunity(
    opportunity_id: int,
    payload: OpportunityUpdate,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> OpportunityDetail:
    """编辑商机字段。

    用 PUT 而非 PATCH 是沿用 PROJECT_SPEC §5 的写法（与 `/visits` 用 PATCH 不一致，
    但契约如此）。**只接受 `OpportunityUpdate` 声明的字段**，stage 与 source_visit_id
    不在其中，因此即使客户端传了也会被 Pydantic 丢弃。
    """
    opp = opportunity_service.update_opportunity(db, opportunity_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    detail = opportunity_service.get_opportunity_detail(db, opp.id)
    # 改名同样可能撞上同客户的在途商机，提示逻辑与创建共用
    detail.duplicate_warning = opportunity_service.duplicate_warning(db, opp)
    return detail


@router.delete("/{opportunity_id}", response_model=MessageResponse)
def delete_opportunity(
    opportunity_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> MessageResponse:
    """删除商机。**仅限误建**：24 小时内且无阶段变更记录，否则 403。

    正常的业务结局是「丢单和归档」或「交付实施」，不是删除 —— 删掉会连带丢掉时间线。
    """
    opportunity_service.delete_opportunity(db, opportunity_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return MessageResponse(detail="商机已删除")


# ============================================================
# 阶段流转（核心）
# ============================================================


@router.post("/{opportunity_id}/stage", response_model=OpportunityDetail)
def change_stage(
    opportunity_id: int,
    payload: StageChangeRequest,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> OpportunityDetail:
    """变更阶段（前进 / 回退 / 终态）。

    回退时 `note` 必填，否则 400 + `field="note"`（前端据此把确认按钮置灰）。
    """
    opp = opportunity_service.change_stage(db, opportunity_id, payload, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return opportunity_service.get_opportunity_detail(db, opp.id)


@router.get("/{opportunity_id}/stage-logs", response_model=list[StageLogOut])
def list_stage_logs(
    opportunity_id: int,
    db: Session = Depends(get_db),
    _: Principal = Depends(require_user),
) -> list[StageLogOut]:
    """阶段变更记录（详情页时间线数据源）。

    直接复用详情查询的 `stage_logs`，而不是再写一条 SQL —— 时间线在详情页已经
    随详情一起返回了，这个接口是给「单独刷新时间线」的场景兜底，两者必须同源。
    """
    return opportunity_service.get_opportunity_detail(db, opportunity_id).stage_logs


@router.post("/{opportunity_id}/next-action/done", response_model=OpportunityDetail)
def mark_next_action_done(
    opportunity_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(require_user),
) -> OpportunityDetail:
    """标记下一步行动完成：清空行动与日期，**不做阶段变更、不写阶段留痕**（m3 §4.4）。"""
    opp = opportunity_service.mark_next_action_done(db, opportunity_id, actor=principal.name)
    db.commit()  # 见 app/routers/__init__.py：成功响应必须等于已落盘
    return opportunity_service.get_opportunity_detail(db, opp.id)
