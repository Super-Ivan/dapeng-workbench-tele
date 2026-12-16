"""片区动态读取侧服务（看板 / 事件 / 项目池 / 采集状态 / 转商机）。

对应 `m4-monitor.md` §3.2 / §4.3 / §4.4 / §4.5 / §4.6。

## 五处关键判断

1. **统计卡片与事件列表同源**。卡片（今日事件数 / 强命中 / 候选 / 覆盖来源）
   全部从 `monitor_events` 现算，与列表用同一口径（默认不含噪音）。
   若卡片改读批次上报的计数，就会出现"卡片说 50 条强命中、下面列表只有 45 条"
   —— 两个数字都来自系统，用户无从判断信哪个。批次口径的计数在采集状态页展示，
   那里明确标着「本次上报」。

2. **新鲜度里"最近一次批次失败"优先于时长**（§4.4 + 验收 2）。若只按时长判断，
   「5 小时前成功过、刚刚这一班全部来源失败」会显示绿灯 —— 而 PRD 明说
   「采集异常 24 小时内首屏可见」。失败是事实，必须立刻可见。

3. **V2.0 移除了 `is_high_value` 和 `is_confirmed`**。自动高价值判定不准，待核验区已移除；
   人工标记回归 star（值得重点看）和 archive（看过了/不关心）两种。

4. **转商机以"已转过则不重复创建"为准**（验收 10 / §6）。§4.3 的约束表另有一句
   「允许重复转」，与验收标准、流程图、异常表三处矛盾；按多数方与验收口径实现。
   同时把「已有 N 条关联商机」照实返回，界面仍可提示。

5. **事件的板块归属只由匹配项目继承**（ADR-010 R4）。项目池列表按**板块**折叠；
    没有匹配项目的事件 `sector_id` 为 NULL，界面标「未归类」。
    `chain` / `track` 已废弃（契约 1.7 遗留字段，受理但忽略）。
"""

from __future__ import annotations

import csv
import io
import logging
import re
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import settings
from app.enums import (
    AGENT_CONTRIBUTION_LIST_ID,
    EVENT_TYPE_LABELS,
    PROJECT_STAGNATION_DAYS,
    THRESHOLD_INGEST_LAG_WARNING_HOURS,
    THRESHOLD_INGEST_STALE_HOURS,
    Confidence,
    EventMarkKind,
    IngestStatus,
)
from app.errors import BusinessError, ConflictError, NotFoundError
from app.models.audit import AuditLog
from app.models.customer import Customer, Sector
from app.models.mixins import now as utcnow
from app.models.monitor import MonitorEvent, MonitorEventMark, MonitorIngestRun, Project, Region
from app.models.opportunity import Opportunity
from app.models.existing_contract import ExistingContract
from app.models.customer import Customer, Sector as CustomerSector
from app.schemas.common import FacetDimension, Page
from app.schemas.monitor import (
    EventCustomerBrief,
    EventFacetsOut,
    EventProjectBrief,
    EventToOpportunityOut,
    EventToOpportunityRequest,
    IngestRunOut,
    IngestStatusOut,
    MonitorEventDetail,
    MonitorEventListItem,
    MonitorFreshness,
    MonitorStats,
    MonitorSummary,
    ProjectCreateIn,
    ProjectDetailOut,
    ProjectEditIn,
    ProjectListItem,
    ProjectListOut,
    ProjectSectorGroup,
    QualityTrendPoint,
    RegionEditIn,
    RegionOut,
    RelatedOpportunity,
    SourceCoverageItem,
)
from app.schemas.opportunity import OpportunityCreate
from app.services import facets as facet_utils
from app.services import query
from app.services import ingest as ingest_service
from app.services import opportunity as opportunity_service
from app.services import tasks as task_service
from app.services.audit import record_audit
from app.services.batch import batch_apply

logger = logging.getLogger(__name__)

#: 质量趋势的展示窗口（§3.2 明确"近 14 天"）
TREND_DAYS = 14

#: 项目池页的「近 30 天动态数」口径（§3.2）
PROJECT_ACTIVITY_DAYS = 30

#: 商机标题上限（与 `OpportunityCreate.title` 一致）。事件标题最长 300 字，
#: 直接透传会被 M3 的 schema 拒掉，故在建商机时截断。
_OPPORTUNITY_TITLE_MAX = 100


# ============================================================
# 新鲜度与摘要（§4.4 / §2.6）
# ============================================================


def _latest_run(db: Session) -> MonitorIngestRun | None:
    """最近一次批次。按 id 倒序而非 finished_at：未结束的批次 finished_at 为空。"""
    return (
        db.execute(select(MonitorIngestRun).order_by(MonitorIngestRun.id.desc()))
        .scalars()
        .first()
    )


#: 视为「数据确实更新过」的批次状态。
#:
#: ⚠️ **`partial` 必须算在内**。新鲜度回答的问题是「数据还在更新吗」，
#: 而不是「这一班是否十全十美」——`partial` 的定义就是「部分来源失败但**产出了事件**」
#: （m4 §4.1），数据确实进来了。
#:
#: 这里踩过一个真实的坑：原先只认 `success`，于是只要有任何一路来源长期不可用
#: （典型的：某交易平台需要浏览器，而部署环境没装 Playwright），
#: 每一次采集都是 `partial` → 新鲜度永远找不到"最近成功"，
#: 看板持续显示「采集已中断」，而实际上数据每天都在正常更新。
#: 反向的误报会让人彻底不再信任这个指示器。
_FRESH_STATUSES = (IngestStatus.SUCCESS.value, IngestStatus.PARTIAL.value)


def _latest_success_run(db: Session) -> MonitorIngestRun | None:
    """最近一次**实际产出数据**的批次（`success` 或 `partial`）。"""
    return (
        db.execute(
            select(MonitorIngestRun)
            .where(MonitorIngestRun.status.in_(_FRESH_STATUSES))
            .order_by(MonitorIngestRun.id.desc())
        )
        .scalars()
        .first()
    )


def _latest_collected_date(db: Session) -> date | None:
    """最近一条事件的采集日期（V1.8）。

    供前端首屏默认筛选采集时间 —— 用户最常问"今天采了什么"，
    用这个日期做默认值。按 collected_at 倒序取第一条的日期部分。
    旧数据 collected_at 为 NULL 时降级为 created_at。
    """
    row = db.execute(
        select(
            func.max(
            func.coalesce(MonitorEvent.collected_at, MonitorEvent.created_at)
            )
        )
    ).scalar_one()
    if row is None:
        return None
    return row.date() if isinstance(row, datetime) else row


def compute_freshness(db: Session) -> MonitorFreshness:
    """首屏新鲜度横幅（§4.4）。

    判定顺序（每一步都有验收条目对应）：
    ① 最近一次批次全部失败 → 红（验收 2，且不受时长影响）
    ② 从未成功采集 → 红（`unknown`，文案不同）
    ③ 距最近成功 > 24h → 红（验收 15 上半）
    ④ 12h < 距最近成功 ≤ 24h → 黄（验收 15 下半）
    ⑤ 其余 → 绿（不显示横幅）
    """
    last_run = _latest_run(db)
    last_success = _latest_success_run(db)

    failed_sources = list(last_run.failed_sources or []) if last_run else []

    def _base(status: str, message: str, lag_hours: float | None) -> MonitorFreshness:
        return MonitorFreshness(
            status=status,
            last_success_at=last_success.finished_at if last_success else None,
            last_run_status=last_run.status if last_run else None,
            last_run_error=last_run.error_msg if last_run else None,
            last_run_failed_sources=failed_sources,
            lag_hours=lag_hours,
            message=message,
        )

    if last_run is not None and last_run.status == IngestStatus.FAILED.value:
        detail = last_run.error_msg or "未提供失败原因"
        return _base(
            "stale",
            f"最近一次采集全部来源失败：{detail}",
            None,
        )

    if last_success is None or last_success.finished_at is None:
        return _base("unknown", "尚无成功采集记录，请检查采集服务", None)

    lag = (datetime.now() - last_success.finished_at).total_seconds() / 3600
    stamp = last_success.finished_at.strftime("%Y-%m-%d %H:%M")

    if lag > THRESHOLD_INGEST_STALE_HOURS:
        return _base("stale", f"采集已中断 {lag:.1f} 小时，最近成功于 {stamp}", lag)
    if lag > THRESHOLD_INGEST_LAG_WARNING_HOURS:
        return _base("warning", f"采集延迟，最近成功于 {stamp}", lag)
    return _base("fresh", "采集正常", lag)


def _event_stats(db: Session, *, ref_date: date) -> MonitorStats:
    """统计卡片口径：按**事件日期**等于今天统计，默认排除噪音（与列表同口径）。

    刻意不用"今天入库"：补跑历史批次会让卡片在补跑当天突然暴涨，
    而用户理解「今日动态」指的是事件发生在那一天。

    ⚠️ **一个刻意的口径例外**：`agent_contributed_total` 是**累计**而非今日。
    理由见该字段的 schema 说明 —— Agent 隔几天才被叫去跑一轮，用今日口径会长期为 0，
    让人以为它从没干过活。前端必须把这一项与其余四项在标签上区分开，
    否则同一条指标条里混着两种口径，用户会拿"今日事件 3"去和"Agent 补充 4"比。
    """

    def _count(*conditions) -> int:
        return int(
            db.execute(
                select(func.count(MonitorEvent.id)).where(
                    MonitorEvent.event_date == ref_date,
                    MonitorEvent.is_noise.is_(False),
                    *conditions,
                )
            ).scalar_one()
        )

    return MonitorStats(
        today_events=_count(),
        strong_hits=_count(MonitorEvent.confidence == Confidence.STRONG.value),
        candidate_hits=_count(MonitorEvent.confidence == Confidence.CANDIDATE.value),
        source_count=int(
            db.execute(
                select(func.count(func.distinct(MonitorEvent.source))).where(
                    MonitorEvent.event_date == ref_date,
                    MonitorEvent.is_noise.is_(False),
                )
            ).scalar_one()
        ),
        # ⚠️ Agent 贡献数**不能用 `_count`** —— 那个 helper 强制带
        # `event_date == ref_date`，是"今日"口径。这一项要的是**累计**：
        # Agent 通常隔几天才被叫去跑一轮，用今日口径会长期显示 0，
        # 让人误以为它从没干过活（这正是"Agent 的价值不可见"那个问题的形态）。
        # 判据走 JSON 字段，用 SQLite 的 json_extract 在数据库侧过滤；
        # `raw_data` 为 NULL 时返回 NULL、比较为假，天然不计入。
        agent_contributed_total=int(
            db.execute(
                select(func.count(MonitorEvent.id)).where(
                    MonitorEvent.is_noise.is_(False),
                    func.json_extract(MonitorEvent.raw_data, "$.list_id")
                    == AGENT_CONTRIBUTION_LIST_ID,
                )
            ).scalar_one()
        ),
    )


def get_summary(db: Session, *, ref_date: date | None = None) -> MonitorSummary:
    """看板主页的摘要（§2.6）：统计 + 最近批次口径 + 可选 LLM 短摘要 + 新鲜度。

    `stats` 与 `latest_run_*` 是两套口径并存，见模块文档第 1 条。
    """
    ref = ref_date or date.today()
    last_run = _latest_run(db)
    running = ingest_service.find_running_run(db)

    return MonitorSummary(
        freshness=compute_freshness(db),
        stats=_event_stats(db, ref_date=ref),
        latest_run_id=last_run.id if last_run else None,
        latest_run_status=last_run.status if last_run else None,
        latest_run_finished_at=last_run.finished_at if last_run else None,
        source_counts=dict(last_run.source_counts or {}) if last_run else {},
        merged_count=last_run.merged_count if last_run else None,
        noise_blocked=last_run.noise_blocked if last_run else None,
        latest_run_event_count=last_run.event_count if last_run else None,
        llm_summary=task_service.latest_daily_summary(db, ref.isoformat()),
        pipeline_running=running is not None,
        pipeline_run_id=running.id if running else None,
        # 「手动采集」按钮是否显示，取决于有没有配置一个**真实存在**的外部执行器
        # （ADR-008）。默认没有 → 不显示按钮，界面改走"引导你去指挥 Agent"那条路。
        manual_trigger_available=bool(settings.pipeline_trigger_url.strip()),
        latest_collected_date=_latest_collected_date(db),
    )


# ============================================================
# 事件读取
# ============================================================


def _sector_names(db: Session, sector_ids: set[int]) -> dict[int, str]:
    if not sector_ids:
        return {}
    return {
        sector_id: name
        for sector_id, name in db.execute(
            select(Sector.id, Sector.name).where(Sector.id.in_(sector_ids))
        ).all()
    }


def _build_items(db: Session, events: list[MonitorEvent]) -> list[MonitorEventListItem]:
    """把事件行组装成卡片。

    批量预取项目 / 板块 / 客户，避免逐行 N+1 —— 列表页一次 20 行、每行 3 次查询
    在 SQLite 上是明显的浪费，而这里的三张映射表都极小。
    """
    project_ids = {event.project_id for event in events if event.project_id}
    projects: dict[str, Project] = {}
    if project_ids:
        projects = {
            project.id: project
            for project in db.execute(select(Project).where(Project.id.in_(project_ids))).scalars()
        }

    customer_ids = {event.customer_id for event in events if event.customer_id}
    customers: dict[int, Customer] = {}
    if customer_ids:
        customers = {
            customer.id: customer
            for customer in db.execute(
                select(Customer).where(Customer.id.in_(customer_ids))
            ).scalars()
        }

    sector_ids = {event.sector_id for event in events if event.sector_id}
    sector_ids |= {project.sector_id for project in projects.values() if project.sector_id}
    sectors = _sector_names(db, sector_ids)

    # 标记同样批量预取。**不要改走 `event.marks` 关系**：那是惰性加载，
    # 一页 20 行就是 20 次额外查询。
    marks_by_event = _marks_by_event(db, [event.id for event in events])

    items: list[MonitorEventListItem] = []
    for event in events:
        project = projects.get(event.project_id) if event.project_id else None
        customer = customers.get(event.customer_id) if event.customer_id else None
        marks = marks_by_event.get(event.id, frozenset())
        brief = (
            EventProjectBrief(
                id=project.id,
                name=project.name,
                priority=project.priority,
                sector_id=project.sector_id,
                sector_name=sectors.get(project.sector_id) if project.sector_id else None,
            )
            if project is not None
            else None
        )
        items.append(
            MonitorEventListItem(
                id=event.id,
                run_id=event.run_id,
                event_date=event.event_date,
                collected_at=event.collected_at,
                title=event.title,
                summary=event.summary,
                source=event.source,
                source_group=event.source_group,
                url=event.url,
                event_type=event.event_type,
                confidence=event.confidence,
                is_noise=event.is_noise,
                street_scope=event.street_scope,
                department=event.department,
                winning_org=event.winning_org,
                sector_id=event.sector_id,
                sector_name=sectors.get(event.sector_id) if event.sector_id else None,
                project=brief,
                customer=(
                    EventCustomerBrief(id=customer.id, name=customer.name)
                    if customer is not None
                    else None
                ),
                is_starred=EventMarkKind.STAR.value in marks,
                is_archived=EventMarkKind.ARCHIVE.value in marks,
                is_agent_contributed=is_agent_contributed(event),
                created_at=event.created_at,
            )
        )
    return items


def is_agent_contributed(event: MonitorEvent) -> bool:
    """这条事件是否来自 Agent 宽搜补充（而不是脚本白名单来源）。

    判据是 `raw_data.list_id == "agent_contribution"` —— 采集层写入时的固定标识
    （`pipeline/src/fetch_agent.py`）。这是数据层**唯一**能区分"脚本抓的"与
    "Agent 找的"的凭据：两者的事件字段完全同构。

    为什么要暴露到响应里：见 `enums.AGENT_CONTRIBUTION_LIST_ID` 的说明 ——
    不标出来，Agent 的价值就是不可见的。
    """
    raw = event.raw_data
    if not isinstance(raw, dict):
        return False
    return raw.get("list_id") == AGENT_CONTRIBUTION_LIST_ID


def _marks_by_event(db: Session, event_ids: list[int]) -> dict[int, frozenset[str]]:
    """一次取回这批事件的标记集合 `{event_id: {kind, ...}}`。"""
    if not event_ids:
        return {}
    result: dict[int, set[str]] = {}
    for event_id, kind in db.execute(
        select(MonitorEventMark.event_id, MonitorEventMark.kind).where(
            MonitorEventMark.event_id.in_(event_ids)
        )
    ).all():
        result.setdefault(event_id, set()).add(kind)
    return {event_id: frozenset(kinds) for event_id, kinds in result.items()}


def _has_mark(kind: EventMarkKind):
    """「该事件带有某标记」的存在性子查询。

    用 `EXISTS` 而不是 join `monitor_event_marks`：join 在事件带多个标记时会把同一行
    放大成多行，与分页的 `LIMIT` 同时出现就会少给数据（而总数又对得上，极难发现）。
    """
    return (
        select(MonitorEventMark.id)
        .where(
            MonitorEventMark.event_id == MonitorEvent.id,
            MonitorEventMark.kind == kind.value,
        )
        .exists()
    )


def _event_conditions(
    *,
    sector_ids: list[int] | None = None,
    sector_unmapped: bool = False,
    customer_id: int | None = None,
    project_id: str | None = None,
    street: str | None = None,
    department: str | None = None,
    event_types: list[str] | None = None,
    exclude_event_types: list[str] | None = None,
    confidence: str | None = None,
    starred: bool | None = None,
    include_noise: bool = False,
    include_archived: bool = False,
    date_from: date | None = None,
    date_to: date | None = None,
    collected_from: date | None = None,
    collected_to: date | None = None,
    keyword: str | None = None,
) -> dict:
    """事件筛选条件，**按名字装进字典**。

    字典形态是为了让 facets 能准确地"去掉本维度自身"（见 `services/query.pick`）。
    列表和 facets 共用这一份实现 —— 各写一遍就是「侧栏说 12 条、点进去看到 9 条」
    的标准开端。

    `exclude_event_types` 的键名刻意不叫 `event_type`：它属于**另一个维度**
    （排除维），facets 统计事件类型自身计数时**不能**把它去掉 —— 否则被排除的类型
    会在侧栏重新出现条数、而列表里一条都没有，恰好是这套共用条件要防的那种不一致。
    """
    conditions: dict = {
        "sector": MonitorEvent.sector_id.in_(sector_ids) if sector_ids else None,
        "sector_unmapped": MonitorEvent.sector_id.is_(None) if sector_unmapped else None,
        "customer": MonitorEvent.customer_id == customer_id if customer_id is not None else None,
        "project": MonitorEvent.project_id == project_id if project_id else None,
        "street": MonitorEvent.street_scope == street if street else None,
        "department": MonitorEvent.department == department if department else None,
        "event_type": MonitorEvent.event_type.in_(event_types) if event_types else None,
        # 排除维：与 `event_type` 的「包含」是 AND 关系。两者同时给出即
        # 「在 event_types 结果里再排除 exclude_event_types」；排除集覆盖全部所选类型时
        # 自然得空集（`IN` 与 `NOT IN` 同时为真不可能），不报错。
        # 空列表等于没给（`if exclude_event_types` 为假 → 条件为 None），与既有过滤参数一致。
        "event_type_exclude": MonitorEvent.event_type.notin_(exclude_event_types)
        if exclude_event_types
        else None,
        "confidence": MonitorEvent.confidence == confidence if confidence else None,
        "starred": _has_mark(EventMarkKind.STAR) if starred else None,
        "date_from": MonitorEvent.event_date >= date_from if date_from is not None else None,
        "date_to": MonitorEvent.event_date <= date_to if date_to is not None else None,
        "collected_from": MonitorEvent.collected_at >= datetime.combine(collected_from, datetime.min.time()) if collected_from is not None else None,
        "collected_to": MonitorEvent.collected_at <= datetime.combine(collected_to, datetime.max.time()) if collected_to is not None else None,
        "keyword": MonitorEvent.title.contains(keyword.strip()) if keyword else None,
    }
    if not include_noise:
        conditions["noise"] = MonitorEvent.is_noise.is_(False)
    if not include_archived:
        # 归档 = 默认不展示（公共定义 §3.12）。**只影响展示，不影响采集统计口径**（D65）
        conditions["archived"] = ~_has_mark(EventMarkKind.ARCHIVE)
    return conditions


def list_events(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    sector_ids: list[int] | None = None,
    sector_unmapped: bool = False,
    customer_id: int | None = None,
    project_id: str | None = None,
    street: str | None = None,
    department: str | None = None,
    event_types: list[str] | None = None,
    exclude_event_types: list[str] | None = None,
    confidence: str | None = None,
    starred: bool | None = None,
    include_noise: bool = False,
    include_archived: bool = False,
    date_from: date | None = None,
    date_to: date | None = None,
    collected_from: date | None = None,
    collected_to: date | None = None,
    keyword: str | None = None,
) -> Page[MonitorEventListItem]:
    """事件列表（§3.2 的多维筛选）。

    两个默认关闭的开关，都是"别偷偷改变用户看到的东西"：

    - `include_noise=False`：§5.2 规定噪音事件**默认不展示**，开启后才显示。
      这是"不编造数据"的延伸 —— 误命中的外地公告不该混在片区动态里。
    - `include_archived=False`：归档是**人的主观批注**，默认不展示但可显式包含。
      与噪音不同，归档只是"我看过了"，所以它的开关就在筛选栏里，随手可切。

    `exclude_event_types`：把这类**非新闻型内部事件**从主事件流里拆出去。
    典型场景是 `renewal`（来源「合同到期提醒」，见 `enums.RENEWAL_SOURCE`）——
    它的 `event_date` 是合同的**未来到期日**，在"按事件时间倒序"下永远排在最前，
    条数一多就会把真正的片区动态整页挤出首屏。看板改为把它单独请求、单独分区展示。
    语义：在 `event_types`（若给出）之内再排除本参数所列类型；只给本参数则从全部类型中排除。
    排除集包含全部所选类型（或全部类型）→ 返回空结果，不报错。
    """
    conditions = _event_conditions(
        sector_ids=sector_ids,
        sector_unmapped=sector_unmapped,
        customer_id=customer_id,
        project_id=project_id,
        street=street,
        department=department,
        event_types=event_types,
        exclude_event_types=exclude_event_types,
        confidence=confidence,
        starred=starred,
        include_noise=include_noise,
        include_archived=include_archived,
        date_from=date_from,
        date_to=date_to,
        collected_from=collected_from,
        collected_to=collected_to,
        keyword=keyword,
    )
    where = query.pick(conditions)

    stmt = select(MonitorEvent).where(*where)
    # 默认按**事件时间**从新到旧（V2.1，m4 §3.2）：看板各分组内展示"最新的动态优先"。
    # 此前 collected_at 优先，补跑历史 / 混采时组内顺序会乱（采集时间 ≠ 事件发生时间）。
    # 同日按 id 倒序（新采集的补充信息靠前）；「合同到期」分组（renewal，event_date=未来到期日）
    # 由前端特排为到期日升序——到期雷达最先到期的最紧急。
    rows, total = query.paginate(
        db,
        stmt,
        order_by=(MonitorEvent.event_date.desc(), MonitorEvent.id.desc()),
        page=page,
        page_size=page_size,
    )
    return Page[MonitorEventListItem](
        items=_build_items(db, list(rows)),
        total=total,
        page=page,
        page_size=page_size,
    )


def get_event(db: Session, event_id: int) -> MonitorEvent:
    event = db.get(MonitorEvent, event_id)
    if event is None:
        raise NotFoundError("事件不存在")
    return event


# ============================================================
# 筛选维度条数（facets，供左侧竖排筛选栏，§3.3）
# ============================================================


def _sector_labels(db: Session) -> dict[int, str]:
    """全部启用中的板块 —— 含 0 条的板块，用户需要看到"有这个板块"。"""
    return {
        sector_id: name
        for sector_id, name in db.execute(
            select(Sector.id, Sector.name)
            .where(Sector.is_active.is_(True))
            .order_by(Sector.sort_order, Sector.id)
        ).all()
    }


def get_event_facets(
    db: Session,
    *,
    sector_ids: list[int] | None = None,
    sector_unmapped: bool = False,
    customer_id: int | None = None,
    project_id: str | None = None,
    street: str | None = None,
    department: str | None = None,
    event_types: list[str] | None = None,
    exclude_event_types: list[str] | None = None,
    confidence: str | None = None,
    starred: bool | None = None,
    include_noise: bool = False,
    include_archived: bool = False,
    date_from: date | None = None,
    date_to: date | None = None,
    collected_from: date | None = None,
    collected_to: date | None = None,
    keyword: str | None = None,
) -> EventFacetsOut:
    """侧栏每个选项的命中条数（§3.3）。

    **必须与 `/events` 用同一参数集**，包括 `exclude_event_types`：主事件流排除了
    `renewal`（合同到期提醒）之后，若侧栏的 `total` 与事件类型计数不跟着排除，
    就会出现「侧栏说 156 条、列表只显示 0 条」——两个数字都来自系统，用户无从判断信哪个。

    **两个维度：板块 + 事件类型**，都不是轮播。

    ## 为什么片区动态没有「客户经理」这一维（与商机看板的关键差异）

    商机必然挂在客户上（`opportunities.customer_id` 非空），所以"按经理切"天然成立。
    片区动态**不是**：事件与客户的关联是人工补的（m4 §4.6），实测库内 67 条事件
    **无一关联客户**。真要加这一维，除了极少数手工补过的，全部会落进「未关联客户」
    这一个桶里 —— 那不叫筛选，叫制造一个永远空着的选项。等到补关联真正用起来、
    这个维度开始有数据了再加，成本只是这里多一个分组。

    ## 计数口径

    每个维度都在「应用其他维度筛选、不应用本维度筛选」的条件下统计（标准 faceting）。
    否则勾中一个板块后，其余板块条数会全部变 0，侧栏看起来像坏了。
    """
    conditions = _event_conditions(
        sector_ids=sector_ids,
        sector_unmapped=sector_unmapped,
        customer_id=customer_id,
        project_id=project_id,
        street=street,
        department=department,
        event_types=event_types,
        exclude_event_types=exclude_event_types,
        confidence=confidence,
        starred=starred,
        include_noise=include_noise,
        include_archived=include_archived,
        date_from=date_from,
        date_to=date_to,
        collected_from=collected_from,
        collected_to=collected_to,
        keyword=keyword,
    )

    total = int(
        db.execute(
            select(func.count(MonitorEvent.id)).where(*query.pick(conditions))
        ).scalar_one()
    )

    # 数据保留声明：板块维度的计数条件里**保留**了「归档过滤」，
    # 因为归档默认隐藏是"当前视图事实"，条数必须与用户点下去会看到的结果一致。
    sector_counts = facet_utils.count_by(
        db,
        column=MonitorEvent.sector_id,
        conditions=query.pick(conditions, exclude="sector"),
    )
    type_counts = facet_utils.count_by(
        db,
        column=MonitorEvent.event_type,
        conditions=query.pick(conditions, exclude="event_type"),
    )

    dimensions: list[FacetDimension] = [
        facet_utils.build_dimension(
            key="sector",
            label="板块",
            counts=sector_counts,
            labels=_sector_labels(db),
            missing_label="未归类",
            note="「未归类」= 事件没有匹配到任何项目（`sector_id` 为 NULL），没有项目板块可继承",
        ),
        facet_utils.build_dimension(
            key="event_type",
            label="事件类型",
            counts=type_counts,
            labels=dict(EVENT_TYPE_LABELS),
        ),
    ]

    # 「已加星」「因归档被隐藏」两个数字直接由后端给：
    # 空状态判断要用它们 —— §4.7 约束 4 要求「全部归档时不得显示『暂无动态』」，
    # 前端拿不到被隐藏的条数就只能显示一个会误导人的空列表。
    starred_count = int(
        db.execute(
            select(func.count(MonitorEvent.id)).where(
                *query.pick(conditions), _has_mark(EventMarkKind.STAR)
            )
        ).scalar_one()
    )
    archived_matched = int(
        db.execute(
            select(func.count(MonitorEvent.id)).where(
                *query.pick(conditions, exclude="archived"),
                _has_mark(EventMarkKind.ARCHIVE),
            )
        ).scalar_one()
    )

    return EventFacetsOut(
        total=total,
        starred=starred_count,
        archived_matched=archived_matched,
        dimensions=dimensions,
    )


# ============================================================
# 事件标记（加星 / 归档 / 确认，§4.7）
# ============================================================


def _parse_mark_kind(kind: str) -> str:
    """校验标记类型。写成函数是为了让"非法值"的报错文案只有一份。"""
    allowed = {member.value for member in EventMarkKind}
    if kind not in allowed:
        raise BusinessError(
            f"未知的事件标记类型：{kind}（可选 {'、'.join(sorted(allowed))}）", field="kind"
        )
    return kind


def add_mark(
    db: Session,
    event_id: int,
    kind: str,
    *,
    note: str | None = None,
    actor: str,
) -> MonitorEventDetail:
    """加星 / 归档 / 确认（§4.7）。

    **幂等**：同一事件同一标记已存在时直接返回当前详情，不重复插入、也不重复写审计 ——
    与 `link_customer` 的无变化分支同一原则：审计是"发生过的写操作"的证据，
    双击一次按钮不该留下两条记录。

    **不碰事件表任何字段**。这是刻意的：事件字段全部由采集层写入、工作台只读
    （m4 §2.1），标记落在独立表 `monitor_event_marks`（D63）。
    """
    kind = _parse_mark_kind(kind)
    event = get_event(db, event_id)

    existing = (
        db.execute(
            select(MonitorEventMark).where(
                MonitorEventMark.event_id == event.id, MonitorEventMark.kind == kind
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return get_event_detail(db, event_id)

    mark = MonitorEventMark(event_id=event.id, kind=kind, actor=actor, note=note)
    db.add(mark)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="monitor_event_mark",
        entity_type="monitor_event",
        entity_id=event.id,
        after={"kind": kind, "note": note},
    )
    return get_event_detail(db, event_id)


def remove_mark(db: Session, event_id: int, kind: str, *, actor: str) -> MonitorEventDetail:
    """取消标记（§4.7）。

    取消 = **删掉那行标记**，不是置位软删除：审计日志里会留下「谁在什么时候取消过」，
    所以历史可追溯，不需要额外字段。事件本身永不删除（M4 §7），
    归档只是"默认不展示"，可随时撤销。
    """
    kind = _parse_mark_kind(kind)
    event = get_event(db, event_id)

    mark = (
        db.execute(
            select(MonitorEventMark).where(
                MonitorEventMark.event_id == event.id, MonitorEventMark.kind == kind
            )
        )
        .scalars()
        .first()
    )
    if mark is None:
        # 本来就没有该标记 —— 与"已存在时重复加"对称，同样不写审计
        return get_event_detail(db, event_id)

    db.delete(mark)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="monitor_event_unmark",
        entity_type="monitor_event",
        entity_id=event.id,
        before={"kind": kind, "actor": mark.actor, "marked_at": mark.marked_at},
    )
    return get_event_detail(db, event_id)


def _convert_check(event: MonitorEvent) -> tuple[bool, str | None]:
    """能否转商机（§4.3 约束 + 验收 11）。

    只允许非噪音且置信度非 none 的事件转商机，避免污染商机库。
    返回 (可否, 不可的原因) —— 原因由后端给，前端直接展示，
    不自己拼文案。
    """
    if event.is_noise:
        return False, "该事件被标记为噪音（疑似误命中），不提供转为商机入口"
    if event.confidence == Confidence.NONE.value:
        return False, "置信度为 none 的事件不提供转为商机入口"
    return True, None


def get_event_detail(db: Session, event_id: int) -> MonitorEventDetail:
    """事件详情：列表字段 + 原始数据 + 已转商机 + 可转商机判定。

    `related_opportunities` 允许为空数组；有值时界面提示「已有 N 条」，
    但**默认入口不重复创建**（验收 10）。
    """
    event = get_event(db, event_id)
    item = _build_items(db, [event])[0]

    opportunities = (
        db.execute(
            select(Opportunity)
            .where(Opportunity.source_event_id == event.id)
            .order_by(Opportunity.id)
        )
        .scalars()
        .all()
    )
    can_convert, blocked_reason = _convert_check(event)
    project_source, sector_source = _link_sources(db, event)

    return MonitorEventDetail(
        **item.model_dump(),
        tendering_org=event.tendering_org,
        raw_data=event.raw_data,
        content_hash=event.content_hash,
        related_opportunities=[
            RelatedOpportunity(id=opp.id, title=opp.title, stage=opp.stage) for opp in opportunities
        ],
        can_convert=can_convert,
        convert_blocked_reason=blocked_reason,
        project_link_source=project_source,
        sector_link_source=sector_source,
    )


#: 会改变事件「项目 / 板块」关联的审计动作。用于在详情里区分采集匹配与人工关联。
_LINK_ACTIONS = ("monitor_event_link_project", "monitor_event_link_sector")


def _link_sources(db: Session, event: MonitorEvent) -> tuple[str | None, str | None]:
    """判断事件的「项目 / 板块」是采集匹配的还是人工关联的。

    ## 取舍：为什么查审计而不是加列

    加列（如 `project_linked_manually`）需要一次迁移，而本次改造的硬约束是
    「不新增列」。审计表里已有 `monitor_event_link_project` / `link_sector` 的
    完整记录 —— 只要存在过人工关联动作，来源就是人工；不存在则是采集匹配。
    代价有两个，都已知且可接受：

    1. 每次**详情**查询多一次小查询（列表不查、不进 `_build_items`）；
    2. 「先人工关联、后又改回与采集一致的值」在数据上无法区分，会仍显示 `manual`。
       这在语义上其实是对的 —— 人确实动过它，显示 manual 比显示 matched 更诚实。

    `None` 表示该字段当前为空：未关联项目 / 未归类。
    """
    if not event.project_id and not event.sector_id:
        return None, None

    actions = set(
        db.execute(
            select(AuditLog.action).where(
                AuditLog.entity_type == "monitor_event",
                AuditLog.entity_id == str(event.id),
                AuditLog.action.in_(_LINK_ACTIONS),
            )
        ).scalars()
    )

    if event.project_id:
        project_source = (
            "manual" if "monitor_event_link_project" in actions else "matched"
        )
    else:
        project_source = None

    if event.sector_id:
        if event.project_id:
            # 有项目时板块必然是继承来的（直接标板块在 link_sector 里被 409 挡住）
            sector_source = "inherited"
        else:
            sector_source = (
                "manual" if "monitor_event_link_sector" in actions else "inherited"
            )
    else:
        sector_source = None
    return project_source, sector_source


def link_customer(
    db: Session, event_id: int, customer_id: int | None, *, actor: str
) -> MonitorEventDetail:
    """补关联客户（§4.6）—— **事件表上允许工作台写入的三个字段之一**。

    为什么开这一个口子：采集层不认识工作台的客户清单，不允许人工补关联，
    「按客户看动态」这个视图就会永远大面积为空。代价用审计日志对冲。
    传 `None` 表示解除关联（误关联同样要能改回来）。
    """
    event = get_event(db, event_id)
    customer_name: str | None = None
    if customer_id is not None:
        customer = db.get(Customer, customer_id)
        if customer is None:
            raise NotFoundError("客户不存在", field="customer_id")
        customer_name = customer.name

    before = event.customer_id
    if before == customer_id:
        # 无变化不写审计：审计是"发生过的写操作"的证据，重复点同一选择不算写操作
        return get_event_detail(db, event_id)

    event.customer_id = customer_id
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="monitor_event_link_customer",
        entity_type="monitor_event",
        entity_id=event.id,
        before={"customer_id": before},
        after={"customer_id": customer_id, "customer_name": customer_name},
    )
    return get_event_detail(db, event_id)


def link_project(
    db: Session, event_id: int, project_id: str | None, *, actor: str
) -> MonitorEventDetail:
    """人工关联项目（采集匹配结果的人工修正）。

    设为某项目 → 写 `project_id`，并由该项目**继承** `sector_id`（ADR-010 R4）；
    传 `None` → 解除项目，`sector_id` 一并置 `None`（回到「未归类」）。
    项目不存在 → 404（`field=project_id`）。写审计、返回更新后的事件详情。

    **为什么板块要跟着项目一起改**：`sector_id` 是"从项目继承的冗余副本"，唯一真源是
    `project.sector_id`。人工改项目而不跟着改板块，会让事件停在一个既不属于旧项目、
    也不属于新项目的板块里 —— 筛选与看板会立刻对不上。这里不做静默修复，
    而是在同一次写操作里把不变式维持住。
    """
    event = get_event(db, event_id)

    project: Project | None = None
    if project_id is not None:
        project = (
            db.execute(select(Project).where(Project.id == project_id)).scalars().first()
        )
        if project is None:
            raise NotFoundError("项目不存在", field="project_id")

    target_sector_id = project.sector_id if project is not None else None
    before = {"project_id": event.project_id, "sector_id": event.sector_id}
    if before["project_id"] == project_id and before["sector_id"] == target_sector_id:
        return get_event_detail(db, event_id)

    event.project_id = project_id
    event.sector_id = target_sector_id
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="monitor_event_link_project",
        entity_type="monitor_event",
        entity_id=event.id,
        before=before,
        after={
            "project_id": project_id,
            "project_name": project.name if project is not None else None,
            "sector_id": target_sector_id,
        },
    )
    # 审计先落库：`_link_sources` 要读它来判断来源；会话是 autoflush=False，
    # 不显式 flush 的话紧接着的 SELECT 看不到这条刚 add 的记录。
    db.flush()
    return get_event_detail(db, event_id)


def link_sector(
    db: Session, event_id: int, sector_id: int | None, *, actor: str
) -> MonitorEventDetail:
    """人工直接标注板块（供「无项目但想归板块」的动态）。

    **项目优先**：事件已关联项目时，板块由项目继承，直接标注会让两处真源打架。
    本接口选择**返回 409 并说明理由**，而不是允许写入再在响应里解释 ——
    后者会让库里出现一个"项目板块为空、事件板块却有值"的状态，之后任何一次
    按项目回填（`backfill_event_sectors`）都会把它悄悄抹掉，用户的操作等于无效。
    前端在事件已关联项目时也不应给出该入口。
    """
    event = get_event(db, event_id)
    if event.project_id:
        raise ConflictError(
            "该事件已关联项目，板块由项目继承；如需直接标注板块，请先解除项目关联",
            field="sector_id",
        )

    if sector_id is not None:
        sector = db.get(Sector, sector_id)
        if sector is None or not sector.is_active:
            raise NotFoundError("板块不存在", field="sector_id")

    before = event.sector_id
    if before == sector_id:
        return get_event_detail(db, event_id)

    event.sector_id = sector_id
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="monitor_event_link_sector",
        entity_type="monitor_event",
        entity_id=event.id,
        before={"sector_id": before},
        after={"sector_id": sector_id},
    )
    # 同 link_project：让刚写入的审计对本请求内的来源判断立即可见
    db.flush()
    return get_event_detail(db, event_id)


def _derive_opportunity_title(requested: str | None, event: MonitorEvent) -> str:
    """商机名称：留空取事件标题，并适配 M3 的 5~100 字约束。

    事件标题最长 300 字，直接透传会被 M3 的 schema 以 422 拒掉 —— 那不是用户能理解的错误。
    截断是这里唯一可行的处理，故显式加上省略号，让人看得出被截过。
    """
    raw = (requested or event.title or "").strip()
    if len(raw) < 5:
        # M3 要求 ≥5 字。极短标题（如"比价公告"）加后缀补足，而不是拒绝用户操作
        raw = f"{raw}（片区动态信号）".strip()
    if len(raw) > _OPPORTUNITY_TITLE_MAX:
        raw = raw[: _OPPORTUNITY_TITLE_MAX - 1] + "…"
    return raw


def convert_to_opportunity(
    db: Session, event_id: int, payload: EventToOpportunityRequest, *, actor: str
) -> EventToOpportunityOut:
    """信号转商机（§4.3，M4 核心增量）。

    **已转过则直接返回既有商机，不重复创建**（验收 10 / §6）。复用 M3 的
    `create_opportunity` 而不是自己写 INSERT：阶段留痕、重名检测、审计三件事
    必须与 M3 完全一致，复制一份就等于给它们开了个会漂移的第二实现。
    """
    event = get_event(db, event_id)
    can_convert, blocked_reason = _convert_check(event)
    if not can_convert:
        raise BusinessError(blocked_reason or "该事件不可转为商机", field="event_id")

    existing = (
        db.execute(
            select(Opportunity)
            .where(Opportunity.source_event_id == event.id)
            .order_by(Opportunity.id)
        )
        .scalars()
        .first()
    )
    if existing is not None:
        return EventToOpportunityOut(
            opportunity_id=existing.id,
            title=existing.title,
            stage=existing.stage,
            created=False,
            message=f"该信号已转为商机：{existing.title}",
        )

    create_payload = OpportunityCreate(
        customer_id=payload.customer_id,
        title=_derive_opportunity_title(payload.title, event),
        stage=payload.stage,
        est_amount=payload.est_amount,
        actual_amount=payload.actual_amount,
        est_close_date=payload.est_close_date,
        next_action=payload.next_action,
        next_action_date=payload.next_action_date,
        owner_manager_id=payload.owner_manager_id,
        source_event_id=event.id,
        force=payload.force,
    )
    opportunity = opportunity_service.create_opportunity(db, create_payload, actor=actor)
    db.flush()

    return EventToOpportunityOut(
        opportunity_id=opportunity.id,
        title=opportunity.title,
        stage=opportunity.stage,
        created=True,
        message="已由片区动态信号创建商机",
        duplicate_warning=opportunity_service.duplicate_warning(db, opportunity),
    )


# ============================================================
# 项目池（只读）
# ============================================================


def _stagnation(last_event_date: date | None, ref: date) -> tuple[int | None, bool]:
    """算「距最近动态的日历天数」并判定是否长期无动态。

    **取舍**：从无任何关联事件的项目返回 `(None, False)`。新项目可能刚建立、
    还没来得及产生动态，没有基准日就判停滞会制造噪音，也会让项目池全是红点、
    指标随即失去意义。

    该计算是**查询时派生**（不落库、不建调度任务），符合 ADR-010 S6。
    """
    if last_event_date is None:
        return None, False
    days = (ref - last_event_date).days
    return days, days >= PROJECT_STAGNATION_DAYS


def list_projects(db: Session, *, ref_date: date | None = None) -> ProjectListOut:
    """项目池（§3.2，ADR-010：板块为唯一分组轴）。

    返回**扁平 `items`**（完整项目列表）+ **按板块折叠的 `sectors`**（项目数）。
    「近 30 天动态数」按 `project_id` 聚合事件 —— 这也是项目池与事件之间
    唯一的实际联系，界面上「点项目名看该项目的动态」就靠它。

    `last_event_date` / `days_since_last_event` / `is_stagnant` 走**全时段**聚合：
    停滞阈值（60 天）落在 30 天活动窗口之外，若复用窗口内的 max，
    「很久没动态」的项目会因窗口内无记录而被误判成「无基准日」。
    """
    ref = ref_date or date.today()
    cutoff = ref - timedelta(days=PROJECT_ACTIVITY_DAYS)

    # 近 30 天动态数（与 active_with_events 同口径）
    activity: dict[str, int] = {}
    for project_id, count in db.execute(
        select(MonitorEvent.project_id, func.count(MonitorEvent.id))
        .where(MonitorEvent.project_id.is_not(None), MonitorEvent.event_date >= cutoff)
        .group_by(MonitorEvent.project_id)
    ).all():
        if project_id:
            activity[project_id] = int(count)

    # 最近动态日期（全时段）—— 停滞判定的基准
    last_event_dates: dict[str, date] = {}
    for project_id, last_date in db.execute(
        select(MonitorEvent.project_id, func.max(MonitorEvent.event_date))
        .where(MonitorEvent.project_id.is_not(None))
        .group_by(MonitorEvent.project_id)
    ).all():
        if project_id and last_date is not None:
            last_event_dates[project_id] = last_date

    projects = db.execute(select(Project)).scalars().all()

    # 板块顺序：sort_order → id（未归类分组置于最后）
    sector_rows = db.execute(
        select(Sector.id, Sector.name, Sector.sort_order).order_by(Sector.sort_order, Sector.id)
    ).all()
    sector_order = {sector_id: rank for rank, (sector_id, _, _) in enumerate(sector_rows)}
    sector_names = {sector_id: name for sector_id, name, _ in sector_rows}

    def _sort_key(project: Project) -> tuple[int, str, str]:
        rank = sector_order.get(project.sector_id, len(sector_rows)) if project.sector_id else len(sector_rows)
        return (rank, project.priority, project.name)

    active_with_events = 0
    items: list[ProjectListItem] = []
    groups: dict[int | None, int] = {}
    for project in sorted(projects, key=_sort_key):
        count = activity.get(project.id, 0)
        if count > 0:
            active_with_events += 1
        last_date = last_event_dates.get(project.id)
        days_since_last_event, is_stagnant = _stagnation(last_date, ref)
        items.append(
            ProjectListItem(
                id=project.id,
                name=project.name,
                priority=project.priority,
                sector_id=project.sector_id,
                sector_name=sector_names.get(project.sector_id) if project.sector_id else None,
                sector_unmapped=project.sector_id is None,
                is_active=project.is_active,
                aliases=project.aliases,
                stage=project.stage,
                description=project.description,
                event_count=count,
                last_event_date=last_date,
                days_since_last_event=days_since_last_event,
                is_stagnant=is_stagnant,
                synced_at=project.synced_at,
            )
        )
        groups[project.sector_id] = groups.get(project.sector_id, 0) + 1

    # 分组顺序与板块顺序一致；未归类（sector_id=None）最后
    ordered_keys: list[int | None] = [sid for sid, _, _ in sector_rows if sid in groups]
    if None in groups:
        ordered_keys.append(None)
    sectors_out = [
        ProjectSectorGroup(
            sector_id=sid,
            sector_name=sector_names.get(sid, "未归类") if sid is not None else "未归类",
            project_count=groups[sid],
        )
        for sid in ordered_keys
    ]

    return ProjectListOut(
        total=len(projects),
        active_with_events=active_with_events,
        items=items,
        sectors=sectors_out,
    )


# ============================================================
# 项目详情（V0.3 §3.3）
# ============================================================


def get_project_detail(db: Session, project_id: str) -> ProjectDetailOut:
    """项目详情聚合视图——一个大项目的全貌。

    展示项目基本信息 + 最近动态 + 关联商机 + 关联合同。
    """
    project = db.execute(select(Project).where(Project.id == project_id)).scalars().first()
    if project is None:
        raise NotFoundError("项目不存在")

    sectors = _sector_names(db, {project.sector_id} if project.sector_id else set())
    sector_name = sectors.get(project.sector_id) if project.sector_id else None

    # 最近动态（倒序，最多 10 条）
    ref = date.today()
    cutoff = ref - timedelta(days=PROJECT_ACTIVITY_DAYS)
    event_count = int(
        db.execute(
            select(func.count(MonitorEvent.id)).where(
                MonitorEvent.project_id == project_id,
                MonitorEvent.event_date >= cutoff,
            )
        ).scalar()
        or 0
    )
    last_event_date = db.execute(
        select(func.max(MonitorEvent.event_date)).where(MonitorEvent.project_id == project_id)
    ).scalar()

    recent_event_rows = (
        db.execute(
            select(MonitorEvent)
            .where(MonitorEvent.project_id == project_id)
            .order_by(MonitorEvent.event_date.desc(), MonitorEvent.id.desc())
            .limit(10)
        )
        .scalars()
        .all()
    )
    recent_events = _build_items(db, recent_event_rows)

    days_since_last_event, is_stagnant = _stagnation(last_event_date, ref)

    # 关联商机
    related_opps = (
        db.execute(
            select(Opportunity)
            .where(Opportunity.project_id == project_id)
            .order_by(Opportunity.stage_changed_at.desc())
        )
        .scalars()
        .all()
    )
    related_opportunities = [
        {
            "id": opp.id,
            "title": opp.title,
            "stage": opp.stage,
            "est_amount": opp.est_amount,
            "customer_name": _customer_name(db, opp.customer_id) if opp.customer_id else None,
            "est_close_date": opp.est_close_date.isoformat() if opp.est_close_date else None,
        }
        for opp in related_opps
    ]

    # 关联合同
    related_contracts_rows = (
        db.execute(
            select(ExistingContract)
            .where(ExistingContract.project_id == project_id, ExistingContract.status == "active")
            .order_by(ExistingContract.expiry_date)
        )
        .scalars()
        .all()
    )
    related_contracts = [
        {
            "id": c.id,
            "contract_name": c.contract_name,
            "customer_name": c.customer_name,
            "expiry_date": c.expiry_date.isoformat() if c.expiry_date else None,
            "ownership": c.ownership,
            "amount": c.amount,
        }
        for c in related_contracts_rows
    ]

    return ProjectDetailOut(
        id=project.id,
        name=project.name,
        priority=project.priority,
        sector_id=project.sector_id,
        sector_name=sector_name,
        sector_unmapped=project.sector_id is None,
        stage=project.stage,
        description=project.description,
        is_active=project.is_active,
        aliases=project.aliases,
        geography_anchors=project.geography_anchors,
        entity_anchors=project.entity_anchors,
        event_count=event_count,
        last_event_date=last_event_date,
        days_since_last_event=days_since_last_event,
        is_stagnant=is_stagnant,
        recent_events=recent_events,
        related_opportunities=related_opportunities,
        related_contracts=related_contracts,
    )


def _customer_name(db: Session, customer_id: int) -> str | None:
    from app.models.customer import Customer
    row = db.execute(select(Customer.name).where(Customer.id == customer_id)).scalar()
    return row


# ============================================================
# 项目池 CRUD（D100 编辑器）
# ============================================================


def _resolve_sector_id(db: Session, sector_name: str | None) -> int | None:
    if not sector_name or not sector_name.strip():
        return None
    return db.execute(
        select(CustomerSector.id).where(CustomerSector.name == sector_name.strip())
    ).scalar()


def _generate_project_id(db: Session, name: str) -> str:
    """从项目名自动生成 id：取拼音首字母+序号，确保唯一。"""
    import re
    import unicodedata
    # 简单方案：中文取拼音首字母（如无 pypinyin 则降级为 hash 短码）
    try:
        from pypinyin import lazy_pinyin, Style
        pinyin = lazy_pinyin(name, style=Style.FIRST_LETTER)
        base = "".join(pinyin).replace(" ", "").lower()
        base = re.sub(r"[^a-z0-9_]", "", base)
    except ImportError:
        # 无 pypinyin 时用 hash 短码
        import hashlib
        base = hashlib.md5(name.encode("utf-8")).hexdigest()[:8]
    if not base:
        base = "proj"
    # 确保唯一：如有冲突加序号
    candidate = base
    n = 2
    while db.execute(select(Project).where(Project.id == candidate)).scalars().first():
        candidate = f"{base}_{n}"
        n += 1
    return candidate


def create_project(db: Session, payload: ProjectCreateIn) -> Project:
    """新增项目（D100）。id 由系统自动生成，不接受人工指定。"""
    if not payload.id:
        payload.id = _generate_project_id(db, payload.name)
    existing = db.execute(select(Project).where(Project.id == payload.id)).scalars().first()
    if existing is not None:
        raise BusinessError(f"项目 id '{payload.id}' 已存在", field="id")
    sector_id = _resolve_sector_id(db, payload.sector)
    project = Project(
        id=payload.id,
        name=payload.name,
        priority=payload.priority,
        sector_id=sector_id,
        stage=payload.stage,
        description=payload.description,
        aliases=payload.aliases,
        geography_anchors=payload.geography_anchors,
        entity_anchors=payload.entity_anchors,
        is_active=True,
        synced_at=utcnow(),
    )
    db.add(project)
    db.flush()
    ingest_service.backfill_event_sectors(db)
    return project


def update_project(db: Session, project_id: str, payload: ProjectEditIn) -> Project:
    """编辑项目（D100）。"""
    project = db.execute(select(Project).where(Project.id == project_id)).scalars().first()
    if project is None:
        raise NotFoundError("项目不存在")
    sector_id = _resolve_sector_id(db, payload.sector)
    project.name = payload.name
    project.priority = payload.priority
    project.sector_id = sector_id
    project.stage = payload.stage
    project.description = payload.description
    project.aliases = payload.aliases
    project.geography_anchors = payload.geography_anchors
    project.entity_anchors = payload.entity_anchors
    project.synced_at = utcnow()
    db.flush()
    ingest_service.backfill_event_sectors(db)
    return project


def toggle_project_active(db: Session, project_id: str) -> dict:
    """停用/启用项目。"""
    project = db.execute(select(Project).where(Project.id == project_id)).scalars().first()
    if project is None:
        raise NotFoundError("项目不存在")
    project.is_active = not project.is_active
    project.synced_at = utcnow()
    db.flush()
    return {"id": project_id, "is_active": project.is_active}


def batch_set_project_active(
    db: Session, ids: list[str], is_active: bool, *, actor: str
) -> dict:
    """批量启用/停用项目（幂等）。

    存在的 id 里，已是目标状态的记入 `skipped`、真正改动的记入 `updated`；
    池内不存在的 id 记入 `missing`（**不报 500，也不中断其余 id**）—— 批量操作
    天然会碰到"列表页面拿到的 id 已被别处清掉"的情况，让整批失败代价太大。

    审计**一次操作记一条**：批量停用 18 个项目写 18 条审计会把审计表淹没，
    真正需要追溯的单条界面操作就找不出来了。记录目标状态、改动条数与 id 列表。
    无任何改动时不写审计（与 `link_customer` 同一原则：审计是"发生过的写操作"的证据）。

    骨架走 `batch.batch_apply`；差异（目标状态由 `is_active` 决定、同步 `synced_at`）
    做成参数。
    """
    def _prepare():
        # `synced_at` 整批只取一次时间戳，避免逐行 now() 出现毫秒级差异。
        return utcnow()

    def _change(project, stamp) -> None:
        project.is_active = is_active
        project.synced_at = stamp

    outcome = batch_apply(
        db,
        ids,
        model=Project,
        is_target=lambda project: project.is_active == is_active,
        change=_change,
        prepare=_prepare,
        audit_action="monitor_projects_batch_active",
        entity_type="project",
        actor=actor,
        audit_after=lambda changed_ids, skipped, missing, stamp: {
            "is_active": is_active,
            "updated": len(changed_ids),
            "skipped": skipped,
            "missing": missing,
            "ids": changed_ids,
        },
    )
    return {"updated": outcome.changed, "skipped": outcome.skipped, "missing": outcome.missing}


# ============================================================
# 项目池导入/导出（CSV 主线 + JSON 备份/迁移次级通道）
# ============================================================
#
# 口径统一：界面上的「模板 / 导出 / 导入」走 **CSV**，逐行幂等 upsert（与到期合同
# 台账同一风格）。JSON 的 export/import 保留为**备份/迁移**通道，语义仍是覆盖式
# 全量替换 —— 它恢复的是整个池子（含项目 `id` 与区域设置），而 CSV 是给人编辑的
# 表格，两者回答的问题不同，不能合并成一条路径。

#: CSV 列顺序 —— template / export / import 三处必须完全一致。
PROJECT_CSV_COLUMNS: tuple[str, ...] = (
    "项目名",
    "优先级",
    "板块",
    "阶段",
    "简述",
    "别名",
    "地理锚点",
    "主体锚点",
)

#: 多值列（别名 / 地理锚点 / 主体锚点）在单元格内的**规范**分隔符（导出用）。
PROJECT_CSV_MULTI_SEP = "|"

#: 导入时承认的分隔符集（宽容兼容）：`|` 是规范写法，其余是人在 Excel / 表单里
#: 更顺手的写法（前端手动编辑表单就用「、/，」）。任一字符都当分隔符。
PROJECT_CSV_MULTI_SEPS = ("|", "、", "，", ",")
_PROJECT_CSV_MULTI_SEP_RE = re.compile(
    "[" + re.escape("".join(PROJECT_CSV_MULTI_SEPS)) + "]"
)

#: 项目阶段：枚举值 ↔ 中文标签（与界面展示一致）。
#:
#: 库里存枚举值、CSV 用中文标签 —— 表格是给人看的。导入时标签对不上即该行报错，
#: **不静默丢弃**（静默丢弃会让人以为数据已经进去了）。
PROJECT_STAGE_LABELS: dict[str, str] = {
    "planning": "规划",
    "filing": "报建",
    "construction": "在建",
    "completed": "竣工",
    "operation": "运营",
}
PROJECT_STAGE_VALUES: dict[str, str] = {
    label: value for value, label in PROJECT_STAGE_LABELS.items()
}

#: 优先级取值（模型列宽 String(1)，只认 A/B/C）。
PROJECT_PRIORITIES: tuple[str, ...] = ("A", "B", "C")

#: Excel 直开 CSV 必须带 BOM（UTF-8-SIG），否则中文列名乱码。
_CSV_BOM = "\ufeff"


def _split_multi_cell(value: str | None) -> list[str] | None:
    """把多值单元格拆成列表；全空返回 None（= 未提供，不覆盖旧值）。

    宽容规则（导入侧，团队可直接在 Excel 里写中文顿号）：

    - 分隔符认 `|`、`、`、`，`、`,` 中**任一**（可混用）；
    - 各项去掉首尾空白，丢弃空项，**保持书写顺序**；
    - **不去重** —— 保留用户原样，语义更可预期。
    """
    raw = (value or "").strip()
    if not raw:
        return None
    parts = _PROJECT_CSV_MULTI_SEP_RE.split(raw)
    return [part.strip() for part in parts if part.strip()] or None


def _join_multi_cell(values: list | None) -> str:
    """把多值列表拼成单元格；空列表 / None 输出空串。"""
    if not values:
        return ""
    return PROJECT_CSV_MULTI_SEP.join(str(item) for item in values)


def _sector_id_by_name(db: Session, name: str) -> int | None:
    return db.execute(
        select(CustomerSector.id).where(CustomerSector.name == name)
    ).scalar()


def _sector_name_by_id(db: Session) -> dict[int, str]:
    return {
        sector_id: name
        for sector_id, name in db.execute(
            select(CustomerSector.id, CustomerSector.name)
        ).all()
    }


def _project_csv_row(project: Project, sector_names: dict[int, str]) -> list[str]:
    """一个项目 → 一行 CSV（列顺序见 `PROJECT_CSV_COLUMNS`）。"""
    stage = project.stage or ""
    return [
        project.name,
        project.priority,
        sector_names.get(project.sector_id, "") if project.sector_id else "",
        PROJECT_STAGE_LABELS.get(stage, stage),
        project.description or "",
        _join_multi_cell(project.aliases),
        _join_multi_cell(project.geography_anchors),
        _join_multi_cell(project.entity_anchors),
    ]


def export_projects_csv(db: Session) -> str:
    """导出当前项目池为 CSV（**UTF-8 with BOM**，Excel 直开不乱码）。

    列顺序与模板、导入完全一致；多值列用 `|` 分隔，阶段用中文标签。
    往返判据：把本文件原样导入，应当 **0 新建、N 跳过**。

    导出固定用 `|`（规范、无歧义）；导入侧则宽容兼容 `|`、`、`、`，`、`,`。
    """
    sector_names = _sector_name_by_id(db)
    projects = (
        db.execute(select(Project).order_by(Project.priority, Project.name))
        .scalars()
        .all()
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(PROJECT_CSV_COLUMNS)
    for project in projects:
        writer.writerow(_project_csv_row(project, sector_names))
    return _CSV_BOM + buffer.getvalue()


def _project_import_result(*, error: str | None = None) -> dict:
    """表头级失败时的空结果（唯一会「整批拒绝」的情况）。"""
    result = {
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "backfilled_events": 0,
    }
    if error is not None:
        result["failed"] = 1
        result["errors"] = [{"row": 1, "name": "", "reason": error}]
    return result


def import_projects_csv(db: Session, content: str, *, actor: str) -> dict:
    """CSV 导入项目池（**逐行幂等 upsert**，业务键 = 项目名）。

    ## 语义（与到期合同导入同一风格）

    - 按项目名匹配：存在 → 只更新**非空**字段；不存在 → 新建（id 由系统生成）。
    - 空行 / 无变化的行 → 计入 `skipped`；某行校验失败 → **只报该行**，其余照常入库。
    - 返回 `created / updated / skipped / failed / errors[{row, name, reason}] /
      backfilled_events`，**不整批回滚**。

    ## 兼容性

    解析用标准库 `csv`，兼容有无 BOM（调用方按 `utf-8-sig` 解码即可）。
    表头按**列名**对齐（列顺序可不同，但缺列即整体拒绝）；某行列数与表头不一致时
    该行报错而非 500。

    多值列（别名 / 地理锚点 / 主体锚点）宽容兼容中文分隔符：`|`、`、`、`，`、`,`
    任一（可混用）都当分隔符，见 `_split_multi_cell`。
    """
    if not content.strip():
        return _project_import_result(error="空文件或缺少表头")

    parsed = list(csv.reader(io.StringIO(content)))
    if not parsed:
        return _project_import_result(error="空文件或缺少表头")

    header = [cell.strip() for cell in parsed[0]]
    positions: dict[str, int] = {}
    for index, name in enumerate(header):
        if name in PROJECT_CSV_COLUMNS and name not in positions:
            positions[name] = index
    missing = [column for column in PROJECT_CSV_COLUMNS if column not in positions]
    if missing:
        return _project_import_result(
            error=f"表头不符合要求，缺少列：{'、'.join(missing)}"
        )

    created = updated = skipped = failed = 0
    errors: list[dict] = []

    # 业务键 = 项目名。名字可能历史重复，取首个（按 id 稳定排序）作为更新目标。
    existing_by_name: dict[str, Project] = {}
    for project in db.execute(select(Project).order_by(Project.id)).scalars():
        existing_by_name.setdefault(project.name, project)

    for offset, cells in enumerate(parsed[1:]):
        row_no = offset + 2  # 表头是第 1 行，数据从第 2 行起
        row = {
            column: (cells[positions[column]] if positions[column] < len(cells) else "")
            for column in PROJECT_CSV_COLUMNS
        }

        if all((row[column] or "").strip() == "" for column in PROJECT_CSV_COLUMNS):
            skipped += 1
            continue

        if len(cells) != len(header):
            failed += 1
            errors.append(
                {
                    "row": row_no,
                    "name": (row["项目名"] or "").strip(),
                    "reason": (
                        f"列数与表头不一致（表头 {len(header)} 列，本行 {len(cells)} 列）"
                    ),
                }
            )
            continue

        name = (row["项目名"] or "").strip()
        if not name:
            failed += 1
            errors.append({"row": row_no, "name": "", "reason": "项目名必填"})
            continue

        priority = (row["优先级"] or "").strip().upper()
        if priority not in PROJECT_PRIORITIES:
            failed += 1
            errors.append(
                {
                    "row": row_no,
                    "name": name,
                    "reason": f"优先级非法：{(row['优先级'] or '').strip()!r}（可选 A/B/C）",
                }
            )
            continue

        stage_raw = (row["阶段"] or "").strip()
        stage = None
        if stage_raw:
            stage = PROJECT_STAGE_VALUES.get(stage_raw)
            if stage is None:
                failed += 1
                errors.append(
                    {
                        "row": row_no,
                        "name": name,
                        "reason": (
                            f"阶段非法：{stage_raw!r}"
                            f"（可选 {'/'.join(PROJECT_STAGE_LABELS.values())}）"
                        ),
                    }
                )
                continue

        sector_raw = (row["板块"] or "").strip()
        sector_id = None
        if sector_raw:
            sector_id = _sector_id_by_name(db, sector_raw)
            if sector_id is None:
                failed += 1
                errors.append(
                    {
                        "row": row_no,
                        "name": name,
                        "reason": f"板块不存在：{sector_raw}（请先在板块设置中创建）",
                    }
                )
                continue

        description = (row["简述"] or "").strip() or None
        aliases = _split_multi_cell(row["别名"])
        geography = _split_multi_cell(row["地理锚点"])
        entity = _split_multi_cell(row["主体锚点"])

        project = existing_by_name.get(name)
        if project is None:
            project = Project(
                id=_generate_project_id(db, name),
                name=name,
                priority=priority,
                sector_id=sector_id,
                stage=stage,
                description=description,
                aliases=aliases,
                geography_anchors=geography,
                entity_anchors=entity,
                is_active=True,
                synced_at=utcnow(),
            )
            db.add(project)
            db.flush()  # 让同名重复行 / 下一个新建 id 生成都能看到它
            existing_by_name[name] = project
            created += 1
            continue

        changed = False
        if project.priority != priority:
            project.priority = priority
            changed = True
        # 非空字段才覆盖（空单元格 = 未提供，不把已有值洗掉）
        if sector_raw and project.sector_id != sector_id:
            project.sector_id = sector_id
            changed = True
        if stage is not None and project.stage != stage:
            project.stage = stage
            changed = True
        if description is not None and project.description != description:
            project.description = description
            changed = True
        if aliases is not None and project.aliases != aliases:
            project.aliases = aliases
            changed = True
        if geography is not None and project.geography_anchors != geography:
            project.geography_anchors = geography
            changed = True
        if entity is not None and project.entity_anchors != entity:
            project.entity_anchors = entity
            changed = True

        if changed:
            project.synced_at = utcnow()
            updated += 1
        else:
            skipped += 1

    backfilled = 0
    if created or updated:
        backfilled = ingest_service.backfill_event_sectors(db)
    db.flush()
    record_audit(
        db=db,
        actor=actor,
        action="monitor_projects_import",
        entity_type="project",
        after={
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
        },
    )
    return {
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "backfilled_events": backfilled,
    }


def backup_projects(db: Session) -> dict:
    """导出项目池 + 区域设置为 JSON（**备份 / 迁移**次级通道）。

    与 CSV 主线不同，这里保留项目 `id` —— 备份要能原样恢复，`id` 是恢复时
    对齐外键（历史事件的 `project_id`）的唯一依据。
    """
    region = db.execute(select(Region).where(Region.id == 1)).scalars().first()
    projects = db.execute(select(Project).order_by(Project.priority, Project.name)).scalars().all()
    sectors = {
        sid: name for sid, name in db.execute(select(CustomerSector.id, CustomerSector.name)).all()
    }
    return {
        "region": {
            "name": region.name if region else "",
            "streets": region.streets if region else [],
        },
        "projects": [
            {
                "id": p.id,
                "name": p.name,
                "priority": p.priority,
                "sector": sectors.get(p.sector_id) if p.sector_id else None,
                "stage": p.stage,
                "description": p.description,
                "aliases": p.aliases or [],
                "geography_anchors": p.geography_anchors or [],
                "entity_anchors": p.entity_anchors or [],
            }
            for p in projects
        ],
    }


def restore_projects(db: Session, payload: dict, *, actor: str) -> dict:
    """从 JSON 备份**全量恢复**项目池（覆盖式替换，即原 `import` 语义）。

    清单里没有的项目被**停用**而非删除（历史事件外键仍指向它们）。
    与 CSV 的逐行 upsert 相对：这是一个整体快照，语义是「这份 JSON 就是当前池子」。
    """
    from app.schemas.ingest import IngestProjectIn
    items_data = payload.get("projects") or []
    items = [IngestProjectIn.model_validate(item) for item in items_data]
    result = ingest_service.sync_projects(db, items)
    # 同步 region
    region_data = payload.get("region") or {}
    region = db.execute(select(Region).where(Region.id == 1)).scalars().first()
    if region and region_data.get("name"):
        region.name = region_data["name"]
        region.streets = region_data.get("streets")
    record_audit(
        db=db,
        actor=actor,
        action="monitor_projects_restore",
        entity_type="project",
        after={
            "created": result.created,
            "updated": result.updated,
            "deactivated": result.deactivated,
        },
    )
    return {
        "created": result.created,
        "updated": result.updated,
        "deactivated": result.deactivated,
        "backfilled_events": result.backfilled_events,
    }


def get_region(db: Session) -> RegionOut:
    """区域设置。"""
    region = db.execute(select(Region).where(Region.id == 1)).scalars().first()
    if region is None:
        return RegionOut(name="未命名区域", streets=[])
    return RegionOut(name=region.name, streets=region.streets)


def get_project_csv_template() -> str:
    """项目池导入模板（CSV，UTF-8 with BOM，表头 + 1 行示例）。

    **不要求池内已有任何项目** —— 模板是静态的，用途是让人知道该填哪些列、
    用什么格式（阶段用中文标签；**多值列可用 `|` 或顿号 `、` 分隔**，导入两者都认）。
    示例行不引用真实地名 / 机构名。
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(PROJECT_CSV_COLUMNS)
    writer.writerow(
        [
            "示例项目",
            "A",
            "海洋经济",
            "在建",
            "示例新区重点引进的示范项目",
            "示例别名甲|示例别名乙",
            "中心街道|示范街道",
            "示例建设单位|示例运营方",
        ]
    )
    return _CSV_BOM + buffer.getvalue()


def update_region(db: Session, payload: RegionEditIn) -> None:
    """编辑区域设置。"""
    region = db.execute(select(Region).where(Region.id == 1)).scalars().first()
    if region is None:
        region = Region(id=1, name=payload.name, streets=payload.streets)
        db.add(region)
    else:
        region.name = payload.name
        region.streets = payload.streets
    db.flush()


# ============================================================
# 采集状态页（§3.2）
# ============================================================


def _consecutive_failures(db: Session) -> int:
    """自最近一次**实际产出数据**以来，连续失败的批次数（§3.2 概览区）。

    基准与新鲜度一致（`success` 或 `partial`，见 `_FRESH_STATUSES`）：
    两处若用不同基准，会出现「新鲜度说正常、连续失败数却一直在涨」的矛盾读数。
    从未产出过数据时统计全部失败批次 —— 那正是最需要看到的数字。
    """
    last_success = _latest_success_run(db)
    threshold_id = last_success.id if last_success else 0
    return int(
        db.execute(
            select(func.count(MonitorIngestRun.id)).where(
                MonitorIngestRun.id > threshold_id,
                MonitorIngestRun.status == IngestStatus.FAILED.value,
            )
        ).scalar_one()
    )


def _source_coverage(db: Session, run: MonitorIngestRun | None) -> list[SourceCoverageItem]:
    """来源覆盖表。

    「成功来源」从该批次实际写入的事件里按来源聚合（这样才能给出真实的来源名与条数）；
    「失败来源」取自批次上报的 `failed_sources`。

    **一处必须如实说明的局限**（§7 要求"每个已配置来源在每次批次中必须有状态记录"）：
    当前契约里既没有"已配置来源清单"，也没有逐来源状态字段，因此
    「某来源本次成功但产出 0 条」与「该来源被静默跳过」在数据上无法区分 ——
    两者都不会出现在这张表里。要做到 §7 的要求，需要采集层上报逐来源状态（PRD 待补）。
    """
    if run is None:
        return []

    rows = db.execute(
        select(MonitorEvent.source, MonitorEvent.source_group, func.count(MonitorEvent.id))
        .where(MonitorEvent.run_id == run.id)
        .group_by(MonitorEvent.source, MonitorEvent.source_group)
        .order_by(func.count(MonitorEvent.id).desc())
    ).all()

    items = [
        SourceCoverageItem(
            source=source,
            source_group=source_group,
            last_collected_at=run.finished_at or run.started_at,
            event_count=int(count),
            status="ok",
        )
        for source, source_group, count in rows
    ]

    for failure in run.failed_sources or []:
        if not isinstance(failure, dict):
            continue
        items.append(
            SourceCoverageItem(
                source=str(failure.get("source") or failure.get("name") or "未知来源"),
                source_group=failure.get("source_group"),
                last_collected_at=run.finished_at or run.started_at,
                event_count=0,
                status="failed",
                error_msg=str(failure.get("error") or failure.get("detail") or "") or None,
            )
        )
    return items


def _quality_trend(db: Session, *, ref_date: date) -> list[QualityTrendPoint]:
    """近 14 天质量趋势（§3.2）：强命中 / 候选 / 噪音拦截。

    数据源是**批次记录**（采集层上报的分项计数），不是事件表 ——
    噪音拦截数在事件表里根本没有（被拦下的没有入库）。
    「当日」按批次 `started_at` 归日：一个批次属于它开始的那一天。
    """
    start = ref_date - timedelta(days=TREND_DAYS - 1)
    day_expr = func.date(MonitorIngestRun.started_at)
    rows = db.execute(
        select(
            day_expr,
            func.sum(MonitorIngestRun.strong_hits),
            func.sum(MonitorIngestRun.candidate_hits),
            func.sum(MonitorIngestRun.noise_blocked),
        )
        .where(MonitorIngestRun.started_at >= datetime.combine(start, datetime.min.time()))
        .group_by(day_expr)
    ).all()

    buckets: dict[str, tuple[int, int, int]] = {}
    for day, strong, candidate, noise in rows:
        buckets[str(day)] = (int(strong or 0), int(candidate or 0), int(noise or 0))

    points: list[QualityTrendPoint] = []
    for offset in range(TREND_DAYS):
        day = start + timedelta(days=offset)
        strong, candidate, noise = buckets.get(day.isoformat(), (0, 0, 0))
        points.append(
            QualityTrendPoint(
                day=day, strong_hits=strong, candidate_hits=candidate, noise_blocked=noise
            )
        )
    return points


def run_to_out(run: MonitorIngestRun) -> IngestRunOut:
    return IngestRunOut(
        id=run.id,
        slot=run.slot,
        trigger=run.trigger,
        started_at=run.started_at,
        finished_at=run.finished_at,
        duration_seconds=run.duration_seconds,
        status=run.status,
        source_counts=run.source_counts,
        merged_count=run.merged_count,
        strong_hits=run.strong_hits,
        candidate_hits=run.candidate_hits,
        noise_blocked=run.noise_blocked,
        source_count=run.source_count,
        event_count=run.event_count,
        failed_sources=run.failed_sources,
        error_msg=run.error_msg,
        is_timeout=run.is_timeout,
    )


def get_ingest_status(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 20,
    ref_date: date | None = None,
) -> IngestStatusOut:
    """采集状态页一次取全（§3.2）。

    刻意把概览 / 来源覆盖 / 批次历史 / 质量趋势合并成一个响应：
    这几块在同一屏上、且都以"最近批次"为锚点，拆成三次请求既要多传同一个上下文，
    又会出现「趋势图已更新、批次表还是旧的」这类半新半旧的画面。
    """
    ref = ref_date or date.today()
    running = ingest_service.find_running_run(db)
    latest = _latest_run(db)

    runs, total_runs = query.paginate(
        db,
        select(MonitorIngestRun),
        order_by=(MonitorIngestRun.id.desc(),),
        page=page,
        page_size=page_size,
    )

    return IngestStatusOut(
        freshness=compute_freshness(db),
        consecutive_failures=_consecutive_failures(db),
        running=run_to_out(running) if running else None,
        sources=_source_coverage(db, latest),
        runs=[run_to_out(run) for run in runs],
        runs_total=total_runs,
        trend=_quality_trend(db, ref_date=ref),
    )
