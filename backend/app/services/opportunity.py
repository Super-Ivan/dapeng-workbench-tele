"""商机服务。

`m3-opportunity.md` 的全部业务规则在此落地。三处最容易被写错、也最值得先读的地方：

## 0. 阶段已由 9 个精简为 6 个（V2.3）

`requirement`（需求确认）+ `proposal`（方案报价）合并为 `requirement`（需求和报价）；
`contract`（合同评审）+ `sign`（签约）合并为 `sign`（签约录单）；
`implement`（实施中）+ `done`（已交付）合并为 `implement`（交付实施）。
`lead`/`contact`/`lost` 不变。**枚举值沿用旧值**，存量数据的改写见
`alembic/versions/20260922_1000_m3_merge_opportunity_stages.py`。

## 1. 「前进 / 回退」用一个统一序号判定，终态不是特例

`STAGE_INDEX` 把 6 个阶段线性编号，**`lost` 排在最后**（= 5）。于是：

| 变更 | 判定 | 是否要求备注 |
|------|------|------------|
| `lead` → `requirement` | 前进（2>0） | 否（允许跨级，m3 §2.3） |
| `requirement` → `lost` | 前进（5>2） | 否（标丢单只需选填原因） |
| `sign` → `implement` | 前进（4>3） | 否（已成交内部正常推进） |
| `lost` → `lead` | **回退**（0<5） | **是**（误标丢单需恢复，m3 §2.3） |
| `sign` → `requirement` | **回退**（2<3） | **是** |

把 `lost` 排到最后而不是单开一个「终态」分支，是因为 PRD 的三类分组
（在途 / 已成交 / 已结束未成交）里，「已成交」内部本身是有顺序的
（`sign` → `implement`）。若把终态统一当特例，「签约录单→交付实施」这种正常推进
就会被误判成回退、逼用户写备注。一个序号同时覆盖了三种情形。

## 2. 回退必须带备注，且这个校验在服务层而不是 schema

因为「是否需要备注」取决于**目标阶段与当前阶段的相对位置**，而 schema 层看不到
当前阶段。写成 `StageChangeRequest.note` 的条件必填是做不到的，只能在这里判。
返回 400 + `field="note"`，前端据此把确认按钮置灰（m3 §4.2：备注未填时确认按钮禁用）。

## 3. 删除只允许「误建」，判定看的是**有没有真正变更过阶段**

「无任何阶段变更记录」不是「`opportunity_stage_logs` 没有行」—— 创建时就会写入
一条 `from_stage=NULL` 的首条记录。真正的判据是 `from_stage IS NOT NULL` 的行数为 0。
按前者实现的话，任何商机都删不掉（永远有那条首记录），闸门形同虚设。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.enums import (
    OPPORTUNITY_STAGE_GROUPS,
    THRESHOLD_OPPORTUNITY_STALE_DAYS,
    EventType,
    OpportunityStage,
)
from app.errors import BusinessError, NotFoundError
from app.models.customer import Customer, CustomerSector, Sector
from app.models.monitor import MonitorEvent, Project
from app.models.opportunity import Opportunity, OpportunityStageLog
from app.models.org import Manager
from app.models.visit import Visit
from app.schemas.common import FacetsOut, Page
from app.schemas.opportunity import (
    BoardResponse,
    OpportunityBadge,
    OpportunityCreate,
    OpportunityDetail,
    OpportunityListItem,
    OpportunityStats,
    OpportunityUpdate,
    StageChangeRequest,
    StageColumn,
    StageLogOut,
)
from app.services import facets as facet_utils
from app.services import query
from app.services.audit import record_audit
from app.services.derivation import today
from app.models.mixins import now

# ============================================================
# 阶段常量
# ============================================================

#: 阶段线性序号。**`lost` 排在最后** —— 见模块 docstring 第 1 条。
#: 6 阶段（V2.3）：lead 0 / contact 1 / requirement 2 / sign 3 / implement 4 / lost 5。
STAGE_INDEX: dict[OpportunityStage, int] = {
    OpportunityStage.LEAD: 0,
    OpportunityStage.CONTACT: 1,
    OpportunityStage.REQUIREMENT: 2,
    OpportunityStage.SIGN: 3,
    OpportunityStage.IMPLEMENT: 4,
    OpportunityStage.LOST: 5,
}

IN_PROGRESS_STAGES: tuple[OpportunityStage, ...] = OPPORTUNITY_STAGE_GROUPS["in_progress"]
WON_STAGES: tuple[OpportunityStage, ...] = OPPORTUNITY_STAGE_GROUPS["won"]
LOST_STAGES: tuple[OpportunityStage, ...] = OPPORTUNITY_STAGE_GROUPS["lost"]

#: 全 6 阶段，顺序即看板列顺序（`lost` 最后，与 STAGE_INDEX 同序）。
ALL_STAGES_ORDER: tuple[OpportunityStage, ...] = tuple(
    sorted(OpportunityStage, key=lambda stage: STAGE_INDEX[stage])
)

#: 「范围」取值：在途 / 全部。看板默认在途（设计稿 §9 第 1 条）。
SCOPE_IN_PROGRESS = "in_progress"
SCOPE_ALL = "all"
_SCOPE_VALUES = (SCOPE_IN_PROGRESS, SCOPE_ALL)

#: 来源类别（**读取时派生，不落库、不加列**，设计稿 §2.4 / §9）。
#: 徽章文案由后端给出（与 facets 选项同源），前端零推导：
#: `signal` →「片区动态」而非「招采信号」（§9 第 2 条）。
SOURCE_KIND_SIGNAL = "signal"
SOURCE_KIND_RENEWAL = "renewal"
SOURCE_KIND_VISIT = "visit"
SOURCE_KIND_PROJECT = "project"
SOURCE_KIND_MANUAL = "manual"

SOURCE_KIND_LABELS: dict[str, str] = {
    SOURCE_KIND_SIGNAL: "片区动态",
    SOURCE_KIND_RENEWAL: "续约到期",
    SOURCE_KIND_VISIT: "走访",
    SOURCE_KIND_PROJECT: "项目",
    SOURCE_KIND_MANUAL: "手动",
}
SOURCE_KIND_VALUES = frozenset(SOURCE_KIND_LABELS)

#: 允许删除的窗口（m3 §4.6：仅限误建）
DELETABLE_WINDOW_HOURS = 24

_IN_PROGRESS_VALUES = [s.value for s in IN_PROGRESS_STAGES]
_WON_VALUES = {s.value for s in WON_STAGES}
_LOST_VALUES = {s.value for s in LOST_STAGES}
_IN_PROGRESS_SET = set(_IN_PROGRESS_VALUES)
_ALL_STAGE_VALUES = {s.value for s in OpportunityStage}

#: 列表可排序字段（m3 §3.2：表头可点击切换）
SORTABLE_FIELDS = {
    "stage_changed": Opportunity.stage_changed_at,
    "est_close_date": Opportunity.est_close_date,
    "est_amount": Opportunity.est_amount,
    "next_action_date": Opportunity.next_action_date,
    "created": Opportunity.created_at,
}


def _stage_label(value: str) -> str:
    """阶段值 → 中文名。仅用于后端自己拼审计/错误文案，前端另有映射。

    标签与前端 `OPPORTUNITY_STAGE_LABEL` 同步（V2.3 精简为 6 阶段）：
    `requirement`→「需求和报价」、`sign`→「签约录单」、`implement`→「交付实施」、
    `lost`→「丢单和归档」。**枚举值沿用旧值**（proposal/contract/done 已合并迁移）。
    """
    return {
        OpportunityStage.LEAD.value: "线索发现",
        OpportunityStage.CONTACT.value: "初步接触",
        OpportunityStage.REQUIREMENT.value: "需求和报价",
        OpportunityStage.SIGN.value: "签约录单",
        OpportunityStage.IMPLEMENT.value: "交付实施",
        OpportunityStage.LOST.value: "丢单和归档",
    }.get(value, value)


def is_rollback(from_stage: str, to_stage: str) -> bool:
    """目标阶段是否相对当前阶段**回退**。回退要求必填备注（m3 §2.3）。"""
    if from_stage == to_stage:
        return False
    return STAGE_INDEX[OpportunityStage(to_stage)] < STAGE_INDEX[OpportunityStage(from_stage)]


def is_in_progress(stage: str) -> bool:
    return stage in _IN_PROGRESS_SET


# ============================================================
# 派生
# ============================================================


def _derive_source(
    *,
    source_event_id: int | None,
    source_event_type: str | None,
    source_visit_id: int | None,
    source_visit_exists: bool,
    project_id: str | None,
    project_exists: bool,
) -> tuple[str, str, str | None, bool]:
    """按「事件 > 走访 > 项目 > 手动」优先级派生来源（设计稿 §2.4 / §9）。

    返回 `(kind, label, link, available)`。

    两处刻意的边界：
    - **事件被清理**（join 不到 `event_type`）时无法再读 `event_type`，此时仍归入
      `signal`（片区动态）并 `available=False`、`link=None` —— 保留「它确实来自事件」
      这个事实，**不静默降级为「手动」**（§9 第 4 条）。是 renewal 还是 signal 已不可知。
    - `project_id` 优先于 manual 但**不覆盖**事件/走访来源；它是可编辑字段，类别会随编辑出现/消失。
    """
    if source_event_id is not None:
        if source_event_type == EventType.RENEWAL.value:
            kind = SOURCE_KIND_RENEWAL
        else:
            # 其它任意可转事件（procurement/budget/intent/... ）统一归「片区动态」；
            # 事件不存在时 source_event_type 为 None，同样落在这里（见上）
            kind = SOURCE_KIND_SIGNAL
        available = source_event_type is not None
        link = f"/monitor?event={source_event_id}" if available else None
    elif source_visit_id is not None:
        kind = SOURCE_KIND_VISIT
        available = source_visit_exists
        link = f"/visits/{source_visit_id}" if available else None
    elif project_id is not None:
        kind = SOURCE_KIND_PROJECT
        available = project_exists
        link = f"/monitor/projects?project={project_id}" if available else None
    else:
        kind = SOURCE_KIND_MANUAL
        available = True  # 手动没有来源实体，「不存在」这个判断不适用
        link = None
    return kind, SOURCE_KIND_LABELS[kind], link, available


def _derive(
    opp: Opportunity,
    *,
    customer_name: str | None,
    manager_name: str | None,
    project_name: str | None,
    source_event_type: str | None,
    source_visit_exists: bool,
    ref_date: date,
) -> OpportunityListItem:
    """算好派生字段再返回 —— 前端各页不重复实现（与 M2 客户列表同一思路）。"""
    stage = opp.stage
    stalled_days = max(0, (ref_date - opp.stage_changed_at.date()).days)
    in_progress = is_in_progress(stage)

    overdue: int | None = None
    is_today = False
    if opp.next_action_date is not None:
        delta = (ref_date - opp.next_action_date).days
        if delta > 0:
            overdue = delta
        elif delta == 0:
            is_today = True

    source_kind, source_kind_label, source_link, source_available = _derive_source(
        source_event_id=opp.source_event_id,
        source_event_type=source_event_type,
        source_visit_id=opp.source_visit_id,
        source_visit_exists=source_visit_exists,
        project_id=opp.project_id,
        # 项目弱引用：项目被删（ondelete=SET NULL）时 FK 已置空，故这里 join 不到即不存在
        project_exists=project_name is not None,
    )

    return OpportunityListItem(
        id=opp.id,
        title=opp.title,
        customer_id=opp.customer_id,
        customer_name=customer_name,
        customer_deleted=customer_name is None,
        stage=stage,
        est_amount=opp.est_amount,
        actual_amount=opp.actual_amount,
        est_close_date=opp.est_close_date,
        next_action=opp.next_action,
        next_action_date=opp.next_action_date,
        owner_manager_id=opp.owner_manager_id,
        owner_manager_name=manager_name,
        stage_changed_at=opp.stage_changed_at,
        source_visit_id=opp.source_visit_id,
        source_event_id=opp.source_event_id,
        project_id=opp.project_id,
        # 未关联时为 None；关联了但项目被删（ondelete=SET NULL）时 FK 已置空，
        # 这里同样回落为 None，不显示悬空的 id
        project_name=project_name,
        source_kind=source_kind,
        source_kind_label=source_kind_label,
        source_link=source_link,
        source_available=source_available,
        stalled_days=stalled_days,
        # 停滞只对在途成立：已成交/已丢单的商机"停滞"没有意义，不该报红
        is_stalled=in_progress and stalled_days > THRESHOLD_OPPORTUNITY_STALE_DAYS,
        action_overdue_days=overdue,
        action_is_today=is_today,
        is_won=stage in _WON_VALUES,
        is_lost=stage in _LOST_VALUES,
        amount_pending=(
            stage == OpportunityStage.SIGN.value and opp.actual_amount is None
        ),
    )


def _name_maps(
    db: Session, opps: list[Opportunity]
) -> tuple[
    dict[int, str],
    dict[int, str],
    dict[str, str],
    dict[int, str],
    set[int],
]:
    """批量取客户名、经理名、项目名、**来源事件类型与来源走访存在性**，避免 N+1。

    来源是弱引用（`source_visit_id` / `source_event_id` 无 FK），派生 `source_kind`
    需要知道「来源事件是什么类型、是否还在」。这里一次性 join 完，禁止逐条查
    （设计稿 §2.4「为什么由后端推导」）。
    """
    customer_ids = {o.customer_id for o in opps}
    manager_ids = {o.owner_manager_id for o in opps if o.owner_manager_id is not None}
    project_ids = {o.project_id for o in opps if o.project_id is not None}
    event_ids = {o.source_event_id for o in opps if o.source_event_id is not None}
    visit_ids = {o.source_visit_id for o in opps if o.source_visit_id is not None}

    customer_names: dict[int, str] = {}
    if customer_ids:
        customer_names = {
            cid: name
            for cid, name in db.execute(
                select(Customer.id, Customer.name).where(Customer.id.in_(customer_ids))
            ).all()
        }

    manager_names: dict[int, str] = {}
    if manager_ids:
        manager_names = {
            mid: name
            for mid, name in db.execute(
                select(Manager.id, Manager.name).where(Manager.id.in_(manager_ids))
            ).all()
        }

    # 项目 id 是字符串业务键（projects.id），故字典键为 str
    project_names: dict[str, str] = {}
    if project_ids:
        project_names = {
            pid: name
            for pid, name in db.execute(
                select(Project.id, Project.name).where(Project.id.in_(project_ids))
            ).all()
        }

    # 来源事件：只需 id → event_type。join 不到即事件已被清理（源已归档）
    event_types: dict[int, str] = {}
    if event_ids:
        event_types = {
            eid: event_type
            for eid, event_type in db.execute(
                select(MonitorEvent.id, MonitorEvent.event_type).where(
                    MonitorEvent.id.in_(event_ids)
                )
            ).all()
        }

    # 来源走访存在性：弱引用，join 不到即走访已被删除
    existing_visits: set[int] = set()
    if visit_ids:
        existing_visits = {
            vid
            for (vid,) in db.execute(
                select(Visit.id).where(Visit.id.in_(visit_ids))
            ).all()
        }

    return customer_names, manager_names, project_names, event_types, existing_visits


def _to_items(db: Session, opps: list[Opportunity], ref_date: date) -> list[OpportunityListItem]:
    (
        customer_names,
        manager_names,
        project_names,
        event_types,
        existing_visits,
    ) = _name_maps(db, opps)
    return [
        _derive(
            o,
            customer_name=customer_names.get(o.customer_id),
            manager_name=manager_names.get(o.owner_manager_id) if o.owner_manager_id else None,
            project_name=project_names.get(o.project_id) if o.project_id else None,
            source_event_type=event_types.get(o.source_event_id) if o.source_event_id else None,
            source_visit_exists=o.source_visit_id in existing_visits if o.source_visit_id else True,
            ref_date=ref_date,
        )
        for o in opps
    ]


# ============================================================
# 取单个
# ============================================================


def get_opportunity(db: Session, opportunity_id: int) -> Opportunity:
    opp = db.get(Opportunity, opportunity_id)
    if opp is None:
        raise NotFoundError("商机不存在")
    return opp


def get_opportunity_detail(db: Session, opportunity_id: int) -> OpportunityDetail:
    opp = db.execute(
        select(Opportunity)
        .where(Opportunity.id == opportunity_id)
        .options(selectinload(Opportunity.stage_logs))
    ).scalar_one_or_none()
    if opp is None:
        raise NotFoundError("商机不存在")

    ref_date = today()
    item = _to_items(db, [opp], ref_date)[0]

    # 来源走访：弱引用，join 不到即表示已被删除（m3 §6）
    visit_date: date | None = None
    visit_exists = True
    if opp.source_visit_id is not None:
        visit_date = db.execute(
            select(Visit.visit_date).where(Visit.id == opp.source_visit_id)
        ).scalar_one_or_none()
        visit_exists = visit_date is not None

    # 来源信号：同样是弱引用（M4 §4.3「反向可追溯」）。事件被清理后商机仍要能打开，
    # 此时标题为空、exists=False，界面显示「来源信号已归档」。
    event_title: str | None = None
    event_exists = True
    if opp.source_event_id is not None:
        from app.models.monitor import MonitorEvent

        event_title = db.execute(
            select(MonitorEvent.title).where(MonitorEvent.id == opp.source_event_id)
        ).scalar_one_or_none()
        event_exists = event_title is not None

    logs = [
        StageLogOut(
            id=log.id,
            from_stage=log.from_stage,
            to_stage=log.to_stage,
            note=log.note,
            actor=log.actor,
            changed_at=log.changed_at,
        )
        for log in opp.stage_logs
    ]

    return OpportunityDetail(
        **item.model_dump(),
        source_visit_date=visit_date,
        source_visit_exists=visit_exists,
        source_event_title=event_title,
        source_event_exists=event_exists,
        stage_logs=logs,
        created_at=opp.created_at,
        updated_at=opp.updated_at,
    )


# ============================================================
# 重名检测（软约束）
# ============================================================


def find_duplicate_in_progress(
    db: Session, *, customer_id: int, title: str, exclude_id: int | None = None
) -> Opportunity | None:
    """同一客户下是否已有同名**在途**商机（m3 §2.1）。

    只查在途：已成交/已丢单的同名商机是历史记录，不该拦住新一轮跟单 ——
    「续签」「二期」这类场景天然会重名。
    """
    stmt = select(Opportunity).where(
        Opportunity.customer_id == customer_id,
        Opportunity.title == title,
        Opportunity.stage.in_(_IN_PROGRESS_VALUES),
    )
    if exclude_id is not None:
        stmt = stmt.where(Opportunity.id != exclude_id)
    return db.execute(stmt).scalars().first()


# ============================================================
# 创建
# ============================================================


def _validate_project_id(db: Session, project_id: str | None) -> None:
    """校验关联项目存在。`project_id` 是字符串业务键，非自增整数。

    不存在则 404 + `field="project_id"`（不是静默置空）—— 前端据此把
    「所属项目」标红，而不是让用户以为关联成功、事后才发现关联丢掉。
    """
    if project_id is None:
        return
    exists = db.execute(
        select(Project.id).where(Project.id == project_id)
    ).scalar_one_or_none()
    if exists is None:
        raise NotFoundError("关联项目不存在", field="project_id")


def create_opportunity(
    db: Session, payload: OpportunityCreate, *, actor: str
) -> Opportunity:
    customer = db.get(Customer, payload.customer_id)
    if customer is None:
        raise NotFoundError("关联客户不存在", field="customer_id")

    _validate_project_id(db, payload.project_id)

    if payload.source_visit_id is not None:
        exists = db.execute(
            select(Visit.id).where(Visit.id == payload.source_visit_id)
        ).scalar_one_or_none()
        if exists is None:
            raise NotFoundError("来源走访不存在", field="source_visit_id")

    # 负责客户经理：留空则取客户当前经理（写入时快照，此后不随客户换人而变）
    owner_manager_id = payload.owner_manager_id
    if owner_manager_id is None:
        owner_manager_id = customer.manager_id
    if owner_manager_id is not None:
        if db.get(Manager, owner_manager_id) is None:
            raise NotFoundError("负责客户经理不存在", field="owner_manager_id")

    duplicate = find_duplicate_in_progress(
        db, customer_id=payload.customer_id, title=payload.title
    )

    ts = now()
    opp = Opportunity(
        customer_id=payload.customer_id,
        title=payload.title,
        stage=payload.stage.value,
        est_amount=payload.est_amount,
        actual_amount=payload.actual_amount,
        est_close_date=payload.est_close_date,
        next_action=payload.next_action,
        next_action_date=payload.next_action_date,
        owner_manager_id=owner_manager_id,
        source_visit_id=payload.source_visit_id,
        # M4 信号转商机：由 /api/monitor/events/{id}/to-opportunity 带出。
        # 刻意不在这里校验事件是否存在 —— M4 服务已加载过该事件并把真实 id 传进来，
        # 这里再查一次会让 M3 反向依赖 M4 的模型。
        source_event_id=payload.source_event_id,
        # D109 轻量关联项目池；从项目详情新增时带入，未传则 NULL（保持既有行为）
        project_id=payload.project_id,
        # 创建即「最近一次阶段变更」，两者必须相等，否则新建商机立刻显示「停滞 N 天」
        stage_changed_at=ts,
        created_at=ts,
        updated_at=ts,
    )
    db.add(opp)
    db.flush()

    # 首条留痕（from_stage=NULL 表示创建）。它同时是「没有真正变更过」判定的基准。
    db.add(
        OpportunityStageLog(
            opportunity_id=opp.id,
            from_stage=None,
            to_stage=opp.stage,
            note="由片区动态信号创建" if payload.source_event_id else "创建商机",
            actor=actor,
            changed_at=ts,
        )
    )
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="opportunity_create",
        entity_type="opportunity",
        entity_id=opp.id,
        after={
            "title": opp.title,
            "customer_id": opp.customer_id,
            "stage": opp.stage,
            "source_event_id": opp.source_event_id,
            "project_id": opp.project_id,
            "duplicate_confirmed": payload.force and duplicate is not None,
        },
    )
    return opp


# ============================================================
# 编辑
# ============================================================


def duplicate_warning(db: Session, opp: Opportunity) -> str | None:
    """重名提示文案，无重复则返回 None。

    创建与编辑共用：PRD §6 的异常表写的是「**保存时**检测到重名 → 黄色警告（不阻断）」，
    编辑改名同样可能撞上同客户的在途商机，只在创建时检测会让改名这条路绕过提示。
    """
    dup = find_duplicate_in_progress(
        db, customer_id=opp.customer_id, title=opp.title, exclude_id=opp.id
    )
    if dup is None:
        return None
    return (
        f"该客户已有同名在途商机（当前阶段：{_stage_label(dup.stage)}），确认继续？"
    )


def update_opportunity(
    db: Session, opportunity_id: int, payload: OpportunityUpdate, *, actor: str
) -> Opportunity:
    opp = get_opportunity(db, opportunity_id)
    changes = payload.model_dump(exclude_unset=True)

    if "owner_manager_id" in changes and changes["owner_manager_id"] is not None:
        if db.get(Manager, changes["owner_manager_id"]) is None:
            raise NotFoundError("负责客户经理不存在", field="owner_manager_id")

    # 显式传 null = 解除关联（允许）；传了 id 则必须存在
    if "project_id" in changes:
        _validate_project_id(db, changes["project_id"])

    before = {k: getattr(opp, k) for k in changes}
    for key, value in changes.items():
        setattr(opp, key, value)
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="opportunity_update",
        entity_type="opportunity",
        entity_id=opp.id,
        before=before,
        after=changes,
    )
    return opp


# ============================================================
# 阶段流转（核心）
# ============================================================


def change_stage(
    db: Session, opportunity_id: int, payload: StageChangeRequest, *, actor: str
) -> Opportunity:
    opp = get_opportunity(db, opportunity_id)
    from_stage = opp.stage
    to_stage = payload.to_stage.value

    if from_stage == to_stage:
        # 无操作，直接返回 —— 不写留痕。看板拖到原地不该产生一条"变更记录"。
        return opp

    rollback = is_rollback(from_stage, to_stage)
    if rollback and not (payload.note or "").strip():
        raise BusinessError(
            "回退必须说明原因：请填写阶段备注后再确认",
            field="note",
        )

    if payload.actual_amount is not None:
        opp.actual_amount = payload.actual_amount

    opp.stage = to_stage
    opp.stage_changed_at = now()
    db.flush()

    db.add(
        OpportunityStageLog(
            opportunity_id=opp.id,
            from_stage=from_stage,
            to_stage=to_stage,
            note=(payload.note or "").strip() or None,
            actor=actor,
            changed_at=opp.stage_changed_at,
        )
    )
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="opportunity_stage_change",
        entity_type="opportunity",
        entity_id=opp.id,
        before={"stage": from_stage},
        after={
            "stage": to_stage,
            "note": payload.note,
            "rollback": rollback,
            # 「签约但实际金额为空」的提示由前端依据 amount_pending 展示，
            # 此处留痕是为了事后复盘时能看出当时确实提示过
            "amount_pending": to_stage == OpportunityStage.SIGN.value
            and opp.actual_amount is None,
        },
    )
    return opp


def mark_next_action_done(db: Session, opportunity_id: int, *, actor: str) -> Opportunity:
    """标记下一步行动完成：清空行动与日期，**不做阶段变更、不写留痕**（m3 §4.4）。"""
    opp = get_opportunity(db, opportunity_id)
    if opp.next_action is None and opp.next_action_date is None:
        raise BusinessError("该商机没有待完成的下一步行动")

    before = {"next_action": opp.next_action, "next_action_date": opp.next_action_date}
    opp.next_action = None
    opp.next_action_date = None
    db.flush()

    record_audit(
        db=db,
        actor=actor,
        action="opportunity_next_action_done",
        entity_type="opportunity",
        entity_id=opp.id,
        before=before,
        after=None,
    )
    return opp


# ============================================================
# 删除（仅限误建）
# ============================================================


def count_real_stage_changes(db: Session, opportunity_id: int) -> int:
    """真正的阶段变更条数 —— **排除创建时的首条**（`from_stage IS NULL`）。

    见模块 docstring 第 3 条：若按「表里有没有行」判定，任何商机都删不掉。
    """
    return db.execute(
        select(func.count())
        .select_from(OpportunityStageLog)
        .where(
            OpportunityStageLog.opportunity_id == opportunity_id,
            OpportunityStageLog.from_stage.is_not(None),
        )
    ).scalar_one()


def delete_opportunity(db: Session, opportunity_id: int, *, actor: str) -> None:
    opp = get_opportunity(db, opportunity_id)

    if count_real_stage_changes(db, opportunity_id) > 0:
        raise BusinessError(
            "该商机已有阶段变更记录，不能删除。正常结束的商机请变更为「丢单和归档」或「交付实施」",
            status_code=403,
        )

    age = now() - opp.created_at
    if age > timedelta(hours=DELETABLE_WINDOW_HOURS):
        raise BusinessError(
            "仅创建 24 小时内的商机可删除。正常结束的商机请变更为「丢单和归档」或「交付实施」",
            status_code=403,
        )

    record_audit(
        db=db,
        actor=actor,
        action="opportunity_delete",
        entity_type="opportunity",
        entity_id=opp.id,
        before={
            "title": opp.title,
            "customer_id": opp.customer_id,
            "stage": opp.stage,
        },
    )
    db.delete(opp)  # stage_logs 走 cascade="all, delete-orphan"
    db.flush()


# ============================================================
# 列表
# ============================================================


def _source_kind_expr():
    """来源类别的 SQL 派生表达式（CASE），与 `_derive_source` 的 Python 口径一致。

    CASE 自上而下取第一个命中项，顺序即优先级：续约 > 其它事件（signal）> 走访 > 项目 > 手动。
    事件表 join 不到时 `source_event_id` 非空仍落入 signal —— 与读侧「保留类别、禁跳转」一致。
    """
    renewal_event_ids = select(MonitorEvent.id).where(
        MonitorEvent.event_type == EventType.RENEWAL.value
    )
    return case(
        (
            Opportunity.source_event_id.in_(renewal_event_ids),
            SOURCE_KIND_RENEWAL,
        ),
        (Opportunity.source_event_id.is_not(None), SOURCE_KIND_SIGNAL),
        (Opportunity.source_visit_id.is_not(None), SOURCE_KIND_VISIT),
        (Opportunity.project_id.is_not(None), SOURCE_KIND_PROJECT),
        else_=SOURCE_KIND_MANUAL,
    )


def _opportunity_conditions(
    *,
    customer_id: int | None,
    manager_ids: list[int] | None,
    sector_ids: list[int] | None,
    stages: list[str] | None,
    keyword: str | None,
    est_close_month: str | None,
    source_kind: list[str] | None = None,
    scope: str | None = None,
    overdue: bool = False,
    stalled: bool = False,
) -> dict:
    """把筛选条件整理成**按名字索引的字典**。

    字典而不是列表，是为了让筛选维度条数（facets）能准确地"去掉本维度自身"——
    见 `services/query.pick`。看板、列表、统计条、facets 共用这一份实现：
    三处各写一遍是「统计数字与列表对不上」的标准开端
    （首页统计说 17 条、点进去看到 12 条，用户就再也不信统计了）。

    `scope`（在途 / 全部）决定默认范围：`all` 时不叠加在途过滤，
    其余（含缺省）一律只看在途；显式选阶段（`stages`）时不叠加在途默认，沿用既有口径。
    """
    if scope is not None and scope not in _SCOPE_VALUES:
        raise BusinessError(
            f"未知的范围取值：{scope}（应为 {'/'.join(_SCOPE_VALUES)}）", field="scope"
        )

    ref_date = today()

    conditions: dict = {
        "customer": Opportunity.customer_id == customer_id if customer_id is not None else None,
        # 多选：命中任一即匹配（OR）。原先只支持单个经理，侧栏要支持多选
        # （m4 §3.3 的筛选组件两个看板共用），故改为列表。
        "manager": (
            Opportunity.owner_manager_id.in_(manager_ids) if manager_ids else None
        ),
        "sector": (
            # 任一命中（OR），与 M2 客户列表 sector_ids 的语义一致
            select(CustomerSector.id)
            .where(
                CustomerSector.customer_id == Opportunity.customer_id,
                CustomerSector.sector_id.in_(sector_ids),
            )
            .exists()
            if sector_ids
            else None
        ),
        "keyword": (
            or_(
                Opportunity.title.like(f"%{keyword.strip()}%"),
                Opportunity.customer_id.in_(
                    select(Customer.id).where(Customer.name.like(f"%{keyword.strip()}%"))
                ),
            )
            if keyword
            else None
        ),
    }

    if stages:
        invalid = sorted(set(stages) - _ALL_STAGE_VALUES)
        if invalid:
            raise BusinessError(f"未知的商机阶段：{'、'.join(invalid)}", field="stages")
        conditions["stage"] = Opportunity.stage.in_(stages)
    else:
        # scope=all 时不做范围过滤；缺省 / in_progress 一律只看在途。
        # PRD §3.2 原写「在途 + 本月内已结束」，但那种隐式追加会让用户困惑
        # （明明没筛选，为什么有些已结束的看不到、有些看得到）。改用一个显式开关，
        # 语义可预期。
        if scope != SCOPE_ALL:
            conditions["stage"] = Opportunity.stage.in_(_IN_PROGRESS_VALUES)

    if source_kind:
        invalid = sorted(set(source_kind) - SOURCE_KIND_VALUES)
        if invalid:
            raise BusinessError(
                f"未知的来源类型：{'、'.join(invalid)}", field="source_kind"
            )
        # 用 CASE 派生表达式做 IN，与 facets 的 source 维度同源，避免两处口径漂移
        conditions["source"] = _source_kind_expr().in_(source_kind)

    if overdue:
        # 「只看超期」= 在途 且 next_action_date < 今天（设计稿 §3.3 / §3.8 B3）
        conditions["overdue"] = and_(
            Opportunity.stage.in_(_IN_PROGRESS_VALUES),
            Opportunity.next_action_date.is_not(None),
            Opportunity.next_action_date < ref_date,
        )

    if stalled:
        # 「只看停滞」= 在途 且 stage_changed_at 距今 > 90 天。阈值引公共定义 §3.11，
        # 与 `_derive.is_stalled` / `get_badge` 同一口径（严格大于，不是 ≥）。
        stalled_cutoff = datetime.combine(
            ref_date - timedelta(days=THRESHOLD_OPPORTUNITY_STALE_DAYS),
            datetime.min.time(),
        )
        conditions["stalled"] = and_(
            Opportunity.stage.in_(_IN_PROGRESS_VALUES),
            Opportunity.stage_changed_at < stalled_cutoff,
        )

    if est_close_month:
        start, end = _month_bounds(est_close_month)
        conditions["est_close_month"] = and_(
            Opportunity.est_close_date.is_not(None),
            Opportunity.est_close_date >= start,
            Opportunity.est_close_date < end,
        )

    return conditions


def _apply_filters(stmt, conditions: dict):
    """把条件字典挂到语句上。"""
    return stmt.where(*query.pick(conditions))


def _month_bounds(month: str) -> tuple[date, date]:
    """`YYYY-MM` → (本月首日, 下月首日)。用左闭右开区间，避免月底天数差异的坑。"""
    try:
        year_str, month_str = month.split("-")
        year, mon = int(year_str), int(month_str)
        if not 1 <= mon <= 12:
            raise ValueError
    except (ValueError, AttributeError) as exc:
        raise BusinessError(f"月份格式应为 YYYY-MM，收到：{month}", field="est_close_month") from exc
    start = date(year, mon, 1)
    end = date(year + 1, 1, 1) if mon == 12 else date(year, mon + 1, 1)
    return start, end


def list_opportunities(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    customer_id: int | None = None,
    manager_ids: list[int] | None = None,
    sector_ids: list[int] | None = None,
    stages: list[str] | None = None,
    keyword: str | None = None,
    est_close_month: str | None = None,
    source_kind: list[str] | None = None,
    scope: str | None = None,
    overdue: bool = False,
    stalled: bool = False,
    sort: str = "stage_changed",
    order: str = "desc",
) -> Page[OpportunityListItem]:
    ref_date = today()

    if sort not in SORTABLE_FIELDS:
        raise BusinessError(f"未知的排序字段：{sort}", field="sort")
    if order not in ("asc", "desc"):
        raise BusinessError(f"排序方向只能是 asc 或 desc，收到：{order}", field="order")

    conditions = _opportunity_conditions(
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
    )

    base = _apply_filters(select(Opportunity), conditions)

    column = SORTABLE_FIELDS[sort]
    # 次级排序用 id 保证分页稳定：主键排序相同的行（如同日创建）顺序不确定，
    # 翻页时会出现同一行出现两次或漏掉，是很难复现的那类 bug。
    primary = column.desc() if order == "desc" else column.asc()
    opps, total = query.paginate(
        db,
        base,
        order_by=(primary, Opportunity.id.desc()),
        page=page,
        page_size=page_size,
    )

    items = _to_items(db, opps, ref_date)
    return Page[OpportunityListItem](items=items, total=total, page=page, page_size=page_size)


# ============================================================
# 看板与统计
# ============================================================


def compute_stats(
    db: Session, *, manager_ids: list[int] | None = None, sector_ids: list[int] | None = None
) -> OpportunityStats:
    """统计条四项口径（m3 §3.4）。"""
    ref_date = today()

    stmt = select(Opportunity).where(Opportunity.stage.in_(_IN_PROGRESS_VALUES))
    stmt = _apply_filters(
        stmt,
        _opportunity_conditions(
            customer_id=None,
            manager_ids=manager_ids,
            sector_ids=sector_ids,
            stages=None,
            keyword=None,
            est_close_month=None,
            source_kind=None,
            scope=None,
            overdue=False,
            stalled=False,
        ),
    )
    rows = list(db.execute(stmt).scalars().all())

    overdue = sum(
        1 for o in rows if o.next_action_date is not None and o.next_action_date < ref_date
    )
    amount_sum = sum(o.est_amount for o in rows if o.est_amount is not None)
    amount_missing = sum(1 for o in rows if o.est_amount is None)

    month_start, month_end = _month_bounds(ref_date.strftime("%Y-%m"))
    due_this_month = sum(
        1
        for o in rows
        if o.est_close_date is not None and month_start <= o.est_close_date < month_end
    )

    # 本月签约：按阶段留痕算，而不是看当前 stage —— 本月签完又推进到「实施」的商机
    # 也应当计入本月签约数，只看当前 stage 会漏掉它们。
    signed_this_month = db.execute(
        select(func.count(func.distinct(OpportunityStageLog.opportunity_id))).where(
            OpportunityStageLog.to_stage == OpportunityStage.SIGN.value,
            OpportunityStageLog.changed_at >= datetime.combine(month_start, datetime.min.time()),
            OpportunityStageLog.changed_at < datetime.combine(month_end, datetime.min.time()),
        )
    ).scalar_one()

    return OpportunityStats(
        in_progress_count=len(rows),
        action_overdue_count=overdue,
        in_progress_amount=round(amount_sum, 1),
        amount_missing_count=amount_missing,
        due_this_month_count=due_this_month,
        signed_this_month_count=signed_this_month,
    )


def get_board(
    db: Session,
    *,
    manager_ids: list[int] | None = None,
    sector_ids: list[int] | None = None,
    stages: list[str] | None = None,
    keyword: str | None = None,
    source_kind: list[str] | None = None,
    est_close_month: str | None = None,
    scope: str | None = None,
    overdue: bool = False,
    stalled: bool = False,
) -> BoardResponse:
    """看板：统计条 + **恒定的全 6 阶段列**（线索发现 → 丢单和归档，设计稿 §2.3 / R3）。

    一次请求返回全部列，而不是每列一个接口 —— 6 列各自请求会有 6 次往返，
    且列内条数/金额小计与统计条可能出现"不同瞬间"的不一致。

    **筛选只决定列里有没有卡片，不决定列在不在**：`scope=in_progress`（默认）下
    签约录单/交付实施/丢单和归档 3 列为空但**仍然渲染**，这是「阶段水位完整可见」的落地。

    `scope=all` 时终态列才有卡片，缺省 / `in_progress` 时终态列为空但仍渲染。
    `stages`/`keyword`/`source_kind`/`overdue`/`stalled` 与列表端点共用
    `_opportunity_conditions`。
    """
    ref_date = today()

    conditions = _opportunity_conditions(
        customer_id=None,
        manager_ids=manager_ids,
        sector_ids=sector_ids,
        stages=stages,
        keyword=keyword,
        est_close_month=est_close_month,
        source_kind=source_kind,
        scope=scope,
        overdue=overdue,
        stalled=stalled,
    )
    stmt = _apply_filters(select(Opportunity), conditions)
    # 卡片排序：下一步行动日期升序，未填的排最后（m3 §3.5）
    rows = list(
        db.execute(
            stmt.order_by(
                Opportunity.next_action_date.is_(None),
                Opportunity.next_action_date.asc(),
                Opportunity.id.desc(),
            )
        )
        .scalars()
        .all()
    )
    items = _to_items(db, rows, ref_date)
    by_stage: dict[str, list[OpportunityListItem]] = {}
    for item in items:
        by_stage.setdefault(item.stage, []).append(item)

    def build_column(stage_key: str) -> StageColumn:
        bucket = by_stage.get(stage_key, [])
        amounts = [i.est_amount for i in bucket if i.est_amount is not None]
        return StageColumn(
            stage=stage_key,
            count=len(bucket),
            amount_sum=round(sum(amounts), 1),
            amount_missing=sum(1 for i in bucket if i.est_amount is None),
            items=bucket,
        )

    columns = [build_column(stage.value) for stage in ALL_STAGES_ORDER]

    return BoardResponse(
        stats=compute_stats(db, manager_ids=manager_ids, sector_ids=sector_ids),
        columns=columns,
    )


# ============================================================
# 筛选维度条数（facets，供商机统一筛选面板；与片区动态同形，m4 §3.3）
# ============================================================


def _manager_labels(db: Session) -> dict[int, str]:
    """全部启用中的客户经理 —— 含 0 条的，用户需要看到"有这个人"。"""
    return {
        manager_id: name
        for manager_id, name in db.execute(
            select(Manager.id, Manager.name)
            .where(Manager.is_active.is_(True))
            .order_by(Manager.sort_order, Manager.id)
        ).all()
    }


def get_board_facets(
    db: Session,
    *,
    manager_ids: list[int] | None = None,
    sector_ids: list[int] | None = None,
    stages: list[str] | None = None,
    keyword: str | None = None,
    source_kind: list[str] | None = None,
    est_close_month: str | None = None,
    scope: str | None = None,
    overdue: bool = False,
    stalled: bool = False,
) -> FacetsOut:
    """商机筛选面板每个选项的命中条数（4 个维度：客户经理 / 板块 / 阶段 / 来源）。

    ## 四个维度的计数性质**不同**，这是刻意的

    - **客户经理**：单值维度（一条商机只有一个负责经理），故「各经理条数之和 + 未指定
      条数 = 总数」，缺失桶就是「未指定经理」。
    - **板块**：**多值维度** —— 商机的板块来自客户的板块归属，而客户可以归属多个板块
      （`customer_sectors` 多对多，`is_primary` 只标记主归属，不排除其他）。
      因此**各板块条数之和可以大于总数**，这不是算错。维度上用 `multi_valued=True`
      标注，前端须据此调整提示文案。
    - **阶段**：单值维度。计数**排除 `stage`/`scope` 自身** —— 用户下一步就是要挑阶段，
      若按当前 scope 计数，「已丢单」会显示 0、点不下去（设计稿 §3.3：显式指定阶段后
      不再叠加默认在途）。
    - **来源**：派生单值维度（读取时 CASE 推导，不落库），各来源条数之和 = 总数。

    为什么不按「主板块」只算一个以求数字好看：板栏筛选用的是**任一命中**语义
    （`_apply_filters` 的 `sector` 条件是 EXISTS），按主板块计数会让
    「侧栏说 3 条、点下去出来 5 条」—— 那个数字是承诺，不能为了整齐而失真。

    计数口径与片区动态一致：每个维度在「应用其他维度、不应用本维度」的条件下统计。
    """
    conditions = _opportunity_conditions(
        customer_id=None,
        manager_ids=manager_ids,
        sector_ids=sector_ids,
        stages=stages,
        keyword=keyword,
        est_close_month=est_close_month,
        source_kind=source_kind,
        scope=scope,
        overdue=overdue,
        stalled=stalled,
    )

    total = int(
        db.execute(
            select(func.count()).select_from(
                _apply_filters(select(Opportunity), conditions).subquery()
            )
        ).scalar_one()
    )

    # --- 客户经理（单值）---
    manager_counts = {
        manager_id: int(count)
        for manager_id, count in db.execute(
            select(Opportunity.owner_manager_id, func.count(Opportunity.id))
            .where(*query.pick(conditions, exclude="manager"))
            .group_by(Opportunity.owner_manager_id)
        ).all()
    }

    # --- 阶段（单值；排除 stage 自身，使「已丢单」在默认在途下仍显示真实条数）---
    stage_counts = {
        stage: int(count)
        for stage, count in db.execute(
            select(Opportunity.stage, func.count(Opportunity.id))
            .where(*query.pick(conditions, exclude="stage"))
            .group_by(Opportunity.stage)
        ).all()
    }

    # --- 来源（派生单值：CASE 表达式与筛选/facets 同源）---
    source_expr = _source_kind_expr()
    source_counts = {
        kind: int(count)
        for kind, count in db.execute(
            select(source_expr.label("source_kind"), func.count(Opportunity.id))
            .where(*query.pick(conditions, exclude="source"))
            .group_by("source_kind")
        ).all()
    }

    # --- 板块（多值，走客户的板块归属）---
    sector_where = query.pick(conditions, exclude="sector")
    sector_counts = {
        sector_id: int(count)
        for sector_id, count in db.execute(
            select(CustomerSector.sector_id, func.count(func.distinct(Opportunity.id)))
            .select_from(Opportunity)
            .join(CustomerSector, CustomerSector.customer_id == Opportunity.customer_id)
            .where(*sector_where)
            .group_by(CustomerSector.sector_id)
        ).all()
    }
    # 缺失桶：客户一个板块都没归属的商机。单独算，不能靠"总数减去各板块之和"倒推 ——
    # 多值维度下那个减法会算出负数。
    none_sector = int(
        db.execute(
            select(func.count(Opportunity.id)).where(
                *sector_where,
                ~select(CustomerSector.id)
                .where(CustomerSector.customer_id == Opportunity.customer_id)
                .exists(),
            )
        ).scalar_one()
    )

    sector_labels = {
        sector_id: name
        for sector_id, name in db.execute(
            select(Sector.id, Sector.name)
            .where(Sector.is_active.is_(True))
            .order_by(Sector.sort_order, Sector.id)
        ).all()
    }
    sector_counts_with_missing = dict(sector_counts)
    if none_sector:
        # `build_dimension` 用 None 这个键取缺失桶（与 monitor 侧同一约定）
        sector_counts_with_missing[None] = none_sector

    dimensions = [
        facet_utils.build_dimension(
            key="manager",
            label="客户经理",
            counts=manager_counts,
            labels=_manager_labels(db),
            missing_label="未指定经理",
        ),
        facet_utils.build_dimension(
            key="sector",
            label="板块",
            counts=sector_counts_with_missing,
            labels=sector_labels,
            missing_label="未归属板块",
            multi_valued=True,
            note="商机的板块来自客户归属，一个客户可属多个板块，故各板块条数之和可能大于总数",
        ),
        facet_utils.build_dimension(
            key="stage",
            label="阶段",
            counts=stage_counts,
            # 6 个阶段全部保留（含 0 条）：列结构恒在，筛选项也应恒在
            labels={stage.value: _stage_label(stage.value) for stage in ALL_STAGES_ORDER},
        ),
        facet_utils.build_dimension(
            key="source",
            label="来源",
            counts=source_counts,
            labels=dict(SOURCE_KIND_LABELS),
        ),
    ]

    return FacetsOut(total=total, dimensions=dimensions)


def get_badge(db: Session) -> OpportunityBadge:
    """导航角标 = 在途商机中「行动超期数 + 停滞数」（m3 §3.6）。

    两个集合可能重叠（既超期又停滞的同一条），所以分别计数后取并集去重 ——
    直接相加会把同一条算两次，角标数字偏大。
    """
    ref_date = today()
    rows = list(
        db.execute(
            select(Opportunity).where(Opportunity.stage.in_(_IN_PROGRESS_VALUES))
        )
        .scalars()
        .all()
    )

    overdue_ids = {
        o.id
        for o in rows
        if o.next_action_date is not None and o.next_action_date < ref_date
    }
    stalled_ids = {
        o.id
        for o in rows
        if (ref_date - o.stage_changed_at.date()).days > THRESHOLD_OPPORTUNITY_STALE_DAYS
    }

    return OpportunityBadge(
        count=len(overdue_ids | stalled_ids),
        action_overdue=len(overdue_ids),
        stalled=len(stalled_ids),
    )
