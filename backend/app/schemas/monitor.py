"""片区动态（M4）请求/响应模型。

字段对齐 `m4-monitor.md` §2.1–§2.5 与 §3.2 的页面区域。

**三处刻意的取舍**：

1. **V2.0 移除了 `is_high_value` 和 `is_confirmed`**。自动高价值判定不准，
   待核验区已移除；人工标记回归 star 和 archive 两种。

2. **`confidence` / `event_type` 在响应里都是必填非空**。未知值在写入时已降级
   （→ `none` / → `other`），读取路径上不存在空档，前端因此不需要为"可能为空"写分支。

3. **`street_scope` 用 `str | None` 而非枚举**。契约允许采集层送白名单外的街道，
   强行校验会让整批事件被拒 —— 而这属于 §4.2 明确要求"降级承接、不报错"的场景，
   所以未知值原样保留（信息不丢），前端按原值展示。

**关于 `exclude_event_types`（读取侧过滤维度）**：`/monitor/events` 与其
`/monitor/events/facets` 新增「排除事件类型」参数（`event_types` 的反向维，入参签名
见 `routers/monitor.py`）。用途是把「合同到期提醒」（`renewal`，见
`enums.RENEWAL_SOURCE`）这类**非新闻型内部事件**从主事件流里拆出去：它的
`event_date` 是合同的未来到期日，在"按事件时间倒序"下永远排在最前，条数一多就会把
真正的片区动态整页挤出首屏。看板随之改为把该类事件单独请求、单独分区展示，
所以 **facets 必须与列表用同一参数** —— 否则侧栏数字与列表条数会对不上。
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from app.enums import PROJECT_STAGNATION_DAYS, OpportunityStage
from app.schemas.common import FacetsOut

# ============================================================
# 枚举的取值集合（供 Query 参数校验与前端联调参考）
# ============================================================

#: 事件类型取值（见 enums.EventType）—— 10 类，含 `renewal`（合同到期提醒）。
#: 前端默认把它从主事件流排除（`exclude_event_types=renewal`）并单独分区展示。
EVENT_TYPE_VALUES: tuple[str, ...] = (
    "intent",
    "procurement",
    "result",
    "budget",
    "signing",
    "construction",
    "renewal",
    "policy",
    "enterprise",
    "other",
)

#: 置信度取值（见 enums.Confidence）
CONFIDENCE_VALUES: tuple[str, ...] = ("strong", "candidate", "none")


# ============================================================
# 采集新鲜度与统计摘要（§4.4 / §3.2 顶部与统计卡片）
# ============================================================


class MonitorFreshness(BaseModel):
    """首屏新鲜度横幅（§4.4）。

    `status` 的取值即三种横幅：`fresh`（不显示）/ `warning`（黄）/ `stale`（红），
    外加 `unknown`（从未成功采集，也是红色横幅但文案不同）。
    前端只按 `status` 分支，不需要自己算小时数 —— 阈值改动只改后端一处。
    """

    status: str = Field(description="fresh / warning / stale / unknown")
    last_success_at: datetime | None = Field(
        default=None, description="最近一次 status=success 的批次完成时间"
    )
    last_run_status: str | None = Field(
        default=None, description="最近一次批次的终态，用于「全部来源失败」的文案"
    )
    last_run_error: str | None = Field(
        default=None, description="最近一次批次的失败原因摘要（红色横幅附带的说明）"
    )
    last_run_failed_sources: list[dict] = Field(
        default_factory=list, description="最近一次批次的失败来源清单"
    )
    lag_hours: float | None = Field(default=None, description="距最近成功采集的小时数")
    message: str = Field(description="横幅文案；status=fresh 时无意义")


class MonitorStats(BaseModel):
    """5 个统计卡片（§3.2）。

    「今日」= `event_date` 等于今天，不是"今天入库" —— 事件日期与入库时间可以相差很远
    （补跑历史批次），按入库时间统计会让卡片在补跑当天突然暴涨。
    """

    today_events: int = Field(description="今日事件数")
    strong_hits: int = Field(description="强命中数（confidence=strong）")
    candidate_hits: int = Field(description="候选数（confidence=candidate）")
    source_count: int = Field(description="覆盖来源数")
    agent_contributed_total: int = Field(
        default=0,
        description=(
            "**累计**来自 Agent 宽搜补充的条数（非今日口径）。"
            "刻意与相邻四项不同口径：那四项回答「今天数据多少」，这一项回答"
            "「Agent 到底帮了多少忙」。用今日口径的话，Agent 隔几天跑一次就会长期显示 0，"
            "反而让人以为它从没干过活。"
            "**长期不变的信号即「该叫 Agent 去搜一轮了」**"
        ),
    )


class MonitorSummary(BaseModel):
    """结构化统计摘要（§2.6，**不依赖 LLM**）。

    验收 16 的核心：即使分析任务队列里躺着未完成的日报任务，本结构与
    `stats` 也照常返回 —— 因为它是从 `monitor_ingest_runs` / `monitor_events`
    直接算出来的，与 `analysis_tasks` 无关。

    `stats` 与 `latest_run_*` 是**两套口径**，刻意都保留：
    前者按事件日期统计（与下方事件列表同源，卡片不会和列表打架），
    后者是采集层上报的批次口径（归一数 / 噪音拦截数只有采集层知道）。
    把它们合成一套，必然有一处说谎。
    """

    freshness: MonitorFreshness
    stats: MonitorStats
    latest_run_id: int | None = None
    latest_run_status: str | None = None
    latest_run_finished_at: datetime | None = None
    source_counts: dict[str, int] = Field(
        default_factory=dict, description="最近批次的各来源分组条数"
    )
    merged_count: int | None = None
    noise_blocked: int | None = None
    latest_run_event_count: int | None = Field(
        default=None,
        description=(
            "最近批次**实际写入**的事件数（批次口径）。与 `stats.today_events` 是两个口径，"
            "两者刻意都保留、都要标清：卡片按事件日期算，行内数字按批次算 —— "
            "合成一个数字必然在某一侧说谎（见本类文档）。"
        ),
    )
    llm_summary: str | None = Field(
        default=None,
        description="可选 LLM 短摘要（≤300 字），来自已完成日报任务的 result.summary；无则不显示卡片",
    )
    pipeline_running: bool = Field(
        default=False, description="是否有采集批次正在运行（前端据此禁用「手动采集」）"
    )
    pipeline_run_id: int | None = Field(default=None, description="正在运行的批次 id")
    manual_trigger_available: bool = Field(
        default=False,
        description=(
            "工作台是否可以「通知外部采集器跑一轮」（ADR-008）。"
            "取决于是否配置了 `PIPELINE_TRIGGER_URL` —— 它必须指向一个真实存在的执行器。"
            "**默认 false，此时界面不显示「手动采集」按钮**："
            "工作台的定位是纯展示框架，采集由采集器/Agent 自己调度；"
            "配了执行器的部署方才显示该按钮（可选集成点）。"
            "若显示按钮但点了返回 503，那是配置指向的执行器不可达 —— 不是功能坏了"
        ),
    )
    latest_collected_date: date | None = Field(
        default=None,
        description=(
            "最近一条事件的采集日期（V1.8）。供前端首屏默认筛选采集时间 —— "
            "用户最常问「今天采了什么」，用这个日期做默认值"
        ),
    )


# ============================================================
# 事件
# ============================================================


class EventProjectBrief(BaseModel):
    """事件卡片上的项目位。项目未命中时整个对象为 None。"""

    id: str
    name: str
    priority: str
    sector_id: int | None = None
    sector_name: str | None = Field(
        default=None, description="项目所属板块名；为空表示该项目尚未归入板块"
    )


class EventCustomerBrief(BaseModel):
    id: int
    name: str


class RelatedOpportunity(BaseModel):
    """事件已转出的商机（§4.3）。

    允许多条：同一采购机会可能对应多个客户（总包 + 分包）。界面须提示"已有 N 条"，
    而不是把第二条当成错误 —— 但**默认的「转为商机」入口在已有商机时只做提示与跳转**，
    不重复创建（验收 10 / §6）。
    """

    id: int
    title: str
    stage: str


class MonitorEventListItem(BaseModel):
    """事件卡片 / 列表行。"""

    id: int
    run_id: int
    event_date: date
    collected_at: datetime | None = Field(
        default=None,
        description="采集入库时间（V1.8）；与event_date不同，这是事件进入工作台的时刻",
    )
    title: str
    summary: str | None = None
    source: str
    source_group: str
    url: str | None = None
    event_type: str
    confidence: str
    is_noise: bool
    street_scope: str | None = None
    department: str | None = None
    winning_org: str | None = Field(
        default=None,
        description=(
            "中标/成交/签约单位（V2.2）。仅 result / signing 类型在界面展示 —— "
            "中标签约卡片直接显示谁中标，不用点开详情"
        ),
    )
    sector_id: int | None = Field(
        default=None, description="事件归属板块（继承自匹配到的项目）；没有匹配项目时为 NULL（未归类）"
    )
    sector_name: str | None = Field(
        default=None, description="板块名；`sector_id` 为 NULL 时为空，界面标「未归类」"
    )
    project: EventProjectBrief | None = None
    customer: EventCustomerBrief | None = None
    is_agent_contributed: bool = Field(
        default=False,
        description=(
            "这条事件来自 **Agent 宽搜补充**（而非脚本白名单来源）。"
            "脚本只能抓固定的 4 个政府网站列表页；Agent 能覆盖白名单之外的来源"
            "（如某政府采购网、某企业采购平台）。"
            "标出来是为了让 Agent 的价值可见 —— 不标的话，用的人看到的就是"
            "「和以前一样的一堆动态」，既不知道 Agent 干了活、也就没动力用它"
        ),
    )
    is_starred: bool = Field(
        default=False,
        description="是否已加星（**派生自 `monitor_event_marks`，不是事件表字段**）。加星表示「值得重点看」",
    )
    is_archived: bool = Field(
        default=False,
        description=(
            "是否已归档（派生自 `monitor_event_marks`）。归档 = 人主观判定「已处理 / 不关心」，"
            "默认不展示但可显式包含 —— **与 `is_noise` 的客观判定严格区分**（公共定义 §3.12）"
        ),
    )
    created_at: datetime | None = None


class MonitorEventDetail(MonitorEventListItem):
    """事件详情：多出原始数据、已转商机与“可转商机”的判定结果。"""

    tendering_org: str | None = Field(
        default=None,
        description=(
            "招标/采购单位（V2.2）。详情重点区展示；未提供时界面回落 department —— "
            "两者都可能存在，展示优先级：tendering_org > department"
        ),
    )
    raw_data: dict | None = Field(default=None, description="采集层原始记录，供溯源")
    content_hash: str
    related_opportunities: list[RelatedOpportunity] = Field(default_factory=list)
    can_convert: bool = Field(
        default=False,
        description=(
            "是否允许转为商机。false 的场景：事件的关联客户已不存在、或事件被标噪音/"
            "置信度为 none（§4.3 约束）"
        ),
    )
    convert_blocked_reason: str | None = Field(
        default=None, description="不可转商机的原因，前端直接展示，不自己拼文案"
    )
    project_link_source: str | None = Field(
        default=None,
        description=(
            "事件的项目来源：`matched`（采集匹配）/ `manual`（人工关联）/ null（未关联）。"
            "判据是审计里是否有 `monitor_event_link_project` 记录 —— 不新增列即可区分，"
            "代价是依赖审计表（见 services/monitor.py `_link_sources` 的取舍说明）"
        ),
    )
    sector_link_source: str | None = Field(
        default=None,
        description=(
            "事件的板块来源：`inherited`（由项目继承）/ `manual`（人工直接标注）/ null（未归类）"
        ),
    )


class LinkCustomerRequest(BaseModel):
    """事件补关联客户（§4.6，事件表上**允许工作台写入的三个字段之一**）。"""

    customer_id: int | None = Field(
        default=None, description="传 null 表示解除关联（误关联同样要能改回来）"
    )


# ============================================================
# 事件人工关联项目 / 板块（采集匹配结果的人工修正）
# ============================================================


class LinkProjectRequest(BaseModel):
    """事件关联项目（人工修正采集匹配结果）。

    设为某项目时，事件的 `sector_id` **由该项目继承**（ADR-010 R4）；
    传 `null` 解除项目关联并把 `sector_id` 一并置 `null`（回到「未归类」）。
    """

    project_id: str | None = Field(
        default=None, description="项目池项目 id；传 null 解除关联并清除继承来的板块"
    )


class LinkSectorRequest(BaseModel):
    """事件直接标注板块（供「无项目但想归板块」的动态）。

    与项目的关系是**项目优先**：事件已关联项目时，板块由项目继承，
    直接标注会被后端以 409 拒绝（前端也不应给出该入口）。
    """

    sector_id: int | None = Field(
        default=None, description="板块 id；传 null 清空（回到「未归类」）"
    )



# ============================================================
# 事件标记（§4.7，v1.3 新增）
# ============================================================


class MarkRequest(BaseModel):
    """加星 / 归档的入参（§4.7）。

    没有 `actor` 字段：标记人取自当前会话，不由前端填 ——
    可填的"操作人"等于可以伪造的审计。
    """

    kind: str = Field(description="star（加星）/ archive（归档）")
    note: str | None = Field(
        default=None,
        max_length=200,
        description="备注（可选），如「已转商机」「客户现场已确认」",
    )


class EventFacetsOut(FacetsOut):
    """侧栏筛选选项的条数（§3.3）。

    `starred` 与 `archived_matched` 不是为了好看才给的：

    - `starred` 让「仅已加星」这个开关在还没勾之前就知道有没有东西可看；
    - `archived_matched` 是**空状态判断的依据** —— §4.7 约束 4 明确
      「全部归档时不得显示『暂无动态』」（那会让人以为采集没出数据），
      前端必须知道"藏起来了几条"才能显示「当前筛选下的动态均已归档 + 快捷开关」。
    """

    starred: int = Field(default=0, description="当前筛选下已加星的条数（在 total 之内）")
    archived_matched: int = Field(
        default=0, description="其他条件相同、仅因归档被隐藏的条数（不含『包含已归档』开关本身）"
    )


# ============================================================
# 信号转商机（§4.3，M4 核心增量）
# ============================================================


class EventToOpportunityRequest(BaseModel):
    """转商机的入参。

    字段与 M3 的 `OpportunityCreate` **刻意同形**（复用同一套校验与写入逻辑），
    少一个 `source_event_id`（那是本接口从路径里带出来的，不该让前端填）、
    多一个 `force`（重名确认）。`title` 可留空，留空取事件标题。
    """

    customer_id: int = Field(description="关联客户；商机必须挂客户，签名与 M3 一致")
    title: str | None = Field(
        default=None, max_length=100, description="留空则取事件标题（超长会截断到 100 字）"
    )
    stage: OpportunityStage = Field(
        default=OpportunityStage.LEAD, description="默认「线索」，与 M3 新增商机一致"
    )
    est_amount: float | None = Field(default=None, ge=0, description="预计金额（万元）")
    actual_amount: float | None = Field(default=None, ge=0, description="实际金额（万元）")
    est_close_date: date | None = None
    next_action: str | None = Field(default=None, max_length=200)
    next_action_date: date | None = None
    owner_manager_id: int | None = Field(
        default=None, description="留空取关联客户当前经理（M3 的写入时快照规则）"
    )
    force: bool = Field(default=False, description="同名在途商机存在时的确认标志，语义同 M3")


class EventToOpportunityOut(BaseModel):
    """转商机结果。

    `created=False` 表示该事件**已有商机**（§4.3 / 验收 10：提示并跳转，不重复创建）。
    界面直接展示 `message` 并跳转 `opportunity_id`，不自己拼文案 ——
    文案里含商机名，前端拼就等于把标题的展示规则复制一份。
    """

    opportunity_id: int
    title: str
    stage: str
    created: bool = Field(description="true=本次新建；false=已转过，直接跳转既有商机")
    message: str
    duplicate_warning: str | None = Field(
        default=None, description="新建时的重名提示（不阻断），语义同 M3"
    )


# ============================================================
# 项目池
# ============================================================


class ProjectListItem(BaseModel):
    id: str
    name: str
    priority: str
    sector_id: int | None = None
    sector_name: str | None = None
    sector_unmapped: bool = Field(
        default=False,
        description="项目尚未归入任何板块（sector_id IS NULL）。界面须显式标注，不猜不填默认值",
    )
    is_active: bool = True
    aliases: list[str] | None = Field(
        default=None,
        description="项目别名列表，供前端按项目名/别名搜索（与 ProjectDetailOut 同义）",
    )
    stage: str | None = Field(default=None, description="项目阶段: planning/filing/construction/completed/operation（V0.3, D110）")
    description: str | None = Field(default=None, description="项目简述")
    event_count: int = Field(default=0, description="近 30 天动态数")
    last_event_date: date | None = Field(default=None, description="最近动态日期（全时段，非近 30 天窗口）")
    days_since_last_event: int | None = Field(
        default=None,
        description=(
            "距最近一条关联事件的**日历天数**（今天 − last_event_date，查询时派生、不落库）。"
            "从无任何关联事件时为 None —— 无基准日，不判停滞"
        ),
    )
    is_stagnant: bool = Field(
        default=False,
        description=(
            f"长期无动态：days_since_last_event >= {PROJECT_STAGNATION_DAYS}。"
            "无关联事件（days_since_last_event=None）恒为 false"
        ),
    )
    synced_at: datetime | None = None


class ProjectSectorGroup(BaseModel):
    """按板块折叠分组（ADR-010：板块为唯一分组轴）。

    `sector_id` 为 None 表示「未归类」分组（项目尚未归入板块）。
    """

    sector_id: int | None = None
    sector_name: str
    project_count: int


class ProjectListOut(BaseModel):
    """项目池列表：**扁平 `items` + 按板块分组 `sectors`**。

    不再返回片区链 / 赛道相关字段（ADR-010 R3）。前端据 `sectors` 分组展示，
    `items` 为完整项目列表。
    """

    total: int
    active_with_events: int = Field(description="近 30 天有动态的项目数")
    items: list[ProjectListItem]
    sectors: list[ProjectSectorGroup] = Field(
        default_factory=list,
        description="按板块折叠的项目数（顺序按板块 sort_order，未归类分组置于最后）",
    )


# ============================================================
# 项目详情（V0.3 新增，D108）
# ============================================================


class ProjectDetailOut(BaseModel):
    """项目详情聚合视图（§3.3）——一个大项目的全貌。"""

    id: str
    name: str
    priority: str
    sector_id: int | None = None
    sector_name: str | None = None
    sector_unmapped: bool = False
    stage: str | None = None
    description: str | None = None
    is_active: bool = True
    aliases: list[str] | None = None
    geography_anchors: list[str] | None = None
    entity_anchors: list[str] | None = None
    event_count: int = Field(default=0, description="近 30 天动态数")
    last_event_date: date | None = None
    days_since_last_event: int | None = Field(
        default=None,
        description="距最近一条关联事件的日历天数；从无关联事件时为 None（不判停滞）",
    )
    is_stagnant: bool = Field(
        default=False,
        description=f"长期无动态：days_since_last_event >= {PROJECT_STAGNATION_DAYS}",
    )
    recent_events: list[MonitorEventListItem] = Field(default_factory=list, description="最近动态（倒序，最多10条）")
    related_opportunities: list[dict] = Field(default_factory=list, description="关联商机列表")
    related_contracts: list[dict] = Field(default_factory=list, description="关联合同列表")


# ============================================================
# 项目池编辑（V0.3 D100 编辑器）
# ============================================================


class ProjectEditIn(BaseModel):
    """新增/编辑项目请求体。"""

    name: str = Field(min_length=1, max_length=200)
    priority: str = Field(min_length=1, max_length=10, description="A / B / C")
    sector: str | None = Field(default=None, max_length=100, description="板块名（可选，项目所属板块）")
    stage: str | None = Field(default=None, max_length=20, description="planning/filing/construction/completed/operation")
    description: str | None = Field(default=None, description="项目简述")
    aliases: list[str] | None = Field(default=None)
    geography_anchors: list[str] | None = Field(default=None)
    entity_anchors: list[str] | None = Field(default=None)


class ProjectCreateIn(ProjectEditIn):
    """新增项目，id 可选（不填则系统自动从项目名生成）。"""

    id: str | None = Field(default=None, max_length=50, description="项目 id，留空则系统自动生成")


class ProjectBatchActiveIn(BaseModel):
    """批量启用/停用项目（D100 编辑器的批量补充）。

    停用 ≠ 删除：历史事件的 `project_id` 外键仍指向它。批量入口的存在是为了消除
    「想一次性停用十几个项目、界面没有入口，于是直接改库」这条绕过审计的操作路径。
    """

    ids: list[str] = Field(min_length=1, description="项目 id 列表（如 wangmuxu）")
    is_active: bool = Field(description="true=批量启用；false=批量停用")


class ProjectBatchActiveOut(BaseModel):
    """批量启停结果。以 `id` 为单位计数，**不存在的 id 记入 `missing` 而非报错**。"""

    updated: int = Field(description="实际发生状态变更的条数")
    skipped: int = Field(description="已是目标状态、无需变更的条数")
    missing: list[str] = Field(default_factory=list, description="池内不存在的项目 id（去重保序）")


class RegionOut(BaseModel):
    """区域设置。"""

    name: str
    streets: list[str] | None = None


class RegionEditIn(BaseModel):
    """编辑区域设置。"""

    name: str = Field(min_length=1, max_length=100)
    streets: list[str] | None = Field(default=None)


# ============================================================
# 采集批次与质量趋势
# ============================================================


class IngestRunOut(BaseModel):
    """批次历史行（§3.2 采集状态页）。"""

    id: int
    slot: str
    trigger: str
    started_at: datetime
    finished_at: datetime | None = None
    duration_seconds: float | None = None
    status: str
    source_counts: dict[str, int] | None = None
    merged_count: int | None = None
    strong_hits: int | None = None
    candidate_hits: int | None = None
    noise_blocked: int | None = None
    source_count: int | None = None
    event_count: int | None = None
    failed_sources: list[dict] | None = None
    error_msg: str | None = None
    is_timeout: bool = Field(
        default=False,
        description=(
            "批次级超时被工作台自动标记失败（sweep_timed_out_runs，超过 30 分钟未结束）。"
            "此时 `duration_seconds` 是清理时刻才落 `finished_at` 算出的挂起时长、并非真实耗时，"
            "前端应把耗时列改显「超时」。与采集器上报的来源请求超时严格区分 —— "
            "后者 `is_timeout=false`（耗时真实）"
        ),
    )


class SourceCoverageItem(BaseModel):
    """来源覆盖表的行（§3.2 采集状态页）。

    **一处必须如实说明的局限**：契约里的 `source_counts` 是**按来源分组**的计数，
    `failed_sources` 才有来源名。因此"某来源本次成功但产出 0 条"与"该来源被静默跳过"
    在数据上无法区分 —— 两者都会落到 `no_data`。§7 要求"每个已配置来源在每次批次中
    必须有状态记录"，那需要采集层上报**逐来源状态**，当前契约没有这个字段（见 PRD 待补）。
    """

    source: str
    source_group: str | None = None
    last_collected_at: datetime | None = None
    event_count: int = Field(default=0, description="最近批次中该来源的事件数")
    status: str = Field(description="ok / failed / no_data")
    error_msg: str | None = None


class QualityTrendPoint(BaseModel):
    """质量趋势的一个数据点（§3.2）。

    三项分列而非只给总数：拦截数暴涨说明匹配规则过松或噪声源增多；恒为 0 则可能
    匹配规则已失效、噪声被放进来。**没有分项，采集质量就是黑盒**（§2.3）。
    """

    day: date
    strong_hits: int = 0
    candidate_hits: int = 0
    noise_blocked: int = 0


class IngestStatusOut(BaseModel):
    """采集状态页概览区（§3.2）。"""

    freshness: MonitorFreshness
    consecutive_failures: int = Field(description="自最近一次成功以来连续失败的批次数")
    running: IngestRunOut | None = Field(default=None, description="当前正在运行的批次")
    sources: list[SourceCoverageItem]
    runs: list[IngestRunOut]
    runs_total: int
    trend: list[QualityTrendPoint]


# ============================================================
# 手动采集
# ============================================================


class PipelineRunRequest(BaseModel):
    """手动采集请求（§4.1）。"""

    slot: str = Field(default="ad_hoc", description="时段，手动采集默认 ad_hoc")
    note: str | None = Field(default=None, max_length=200, description="备注，写入批次便于追溯")


class PipelineRunAccepted(BaseModel):
    """手动采集受理结果。

    刻意返回 `run_id` 而不是 `task_id`：采集任务与采集批次在这里是**同一个对象**
    （`monitor_ingest_runs` 的一行），前端轮询 `pipeline/status/{run_id}` 即可。
    造两个 id 会让"任务已受理但批次还没创建"成为一个必须处理却又无意义的中间态。

    **批次由工作台预先创建，再把 `run_id` 交给采集执行器**：否则前端拿不到可轮询的 id，
    而"等采集器回调时才发现批次不存在"又多一条失败路径。定时采集仍由采集层自行
    `POST /api/ingest/runs`（那条路径不经过本接口）。
    """

    run_id: int
    slot: str
    status: str
    message: str


class PipelineStatusOut(BaseModel):
    """采集进度（前端每 3 秒轮询，§4.1）。"""

    run_id: int
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    event_count: int | None = None
    error_msg: str | None = None
    is_terminal: bool
    message: str


# ============================================================
# 采集契约自描述（ADR-008）
# ============================================================


class IngestContractOut(BaseModel):
    """采集契约的完整规范（`GET /api/monitor/contract`）。

    **为什么要有这个接口**：工作台的定位是「契约定义者 + 纯展示框架」（ADR-008），
    于是它必须能说清"怎么把数据接进来"。看板空状态要展示的引导、
    以及给 Agent 的提示词，全部从这一个响应里取 —— 前端**不硬编码任何契约内容**。

    硬编码的问题不在于麻烦，而在于**过期是静默的**：契约加了个字段，
    引导文案没跟上，没人会报错，直到有人照着写采集器才发现对不上。

    嵌套结构用 `dict` / `list[dict]` 而非逐层建模：这份规范的形状会随契约演进
    （加枚举、加字段），逐层建模会让"加一个字段"变成"改四处模型"。
    需要严格类型的是**契约本身**（`schemas/ingest.py`），不是它的说明文档。
    """

    contract_version: str = Field(description="当前契约版本，如 1.1")
    supported_major: int = Field(description="工作台支持的契约主版本；主版本不匹配会被拒绝")
    summary: str = Field(description="一句话定位：工作台做什么、谁负责采集")
    endpoints: list[dict] = Field(description="需要调用的接口，按调用顺序排列")
    models: dict[str, list[dict]] = Field(
        description="字段表：`run_create` / `event` / `run_finish`。**从 Pydantic 模型生成**，不会与实现漂移"
    )
    enums: dict[str, dict] = Field(description="枚举取值与降级规则")
    computed_by_workbench: list[dict] = Field(
        description="由工作台计算的字段（采集侧**不需要**上报这些）"
    )
    matching: dict = Field(
        description=(
            "**匹配指引**：做匹配所需的一切。含 `projects_endpoint`（项目池地址 —— "
            "**做匹配前必须先取**）、`method`（参考实现的打分规则）、"
            "`confidence_levels`（三档的含义）、`method_caveats`（要点与陷阱）。"
            "契约要求采集侧自己做匹配，就必须同时给出匹配的基准 —— "
            "否则对方只能靠碰巧能访问到什么来做"
        )
    )
    flow: list[str] = Field(description="调用时序，按步骤给出")
    disciplines: list[dict] = Field(description="必须遵守的纪律（每条含原因）")
    example_events: dict = Field(description="可直接照抄的请求体示例")
    agent_prompt: str = Field(
        description=(
            "**可直接复制给 Agent 的提示词（一段通用）**。"
            "它只讲清交付契约，并把「采集什么」交还给对话 —— "
            "第一步就是「先跟用户确认」，且写明「不要自己假定」。"
            "工作台无权预设采集范围（采哪些片区、关注哪些信息是使用方与 Agent 的事）。"
            "它覆盖两种起点：从零实现采集器 / 已有采集器或现成数据按契约改造。"
            "工作台地址已按部署配置注入，复制出去即可用"
        )
    )
    docs: dict[str, str] = Field(
        description=(
            "完整规范的取用地址（**HTTP URL，不是文件路径**）："
            "`contract` 供采集方/Agent（用 INGEST 令牌，`/api/ingest/contract`）、"
            "`contract_human` 供登录用户（`/api/monitor/contract.md`）。"
            "刻意给 URL 而非仓库路径 —— 文件路径在容器部署（镜像不含 docs/）、"
            "采集器单独搬走、Agent 跨机时都不成立；"
            "而工作台自身的地址是唯一保证可达的（采集方必须能连上它才能提交数据）"
        )
    )
