"""商机的请求/响应模型。

对应 `m3-opportunity.md` §2.1（字段）与 §3.4（统计口径）。

**三处刻意的分野**：

1. **阶段用 `OpportunityStage` 枚举类型而非 `str`**：未知阶段在进服务层之前就被
   Pydantic 拒绝（非法值 → 422）。这与 M2 的 `contact_status`（服务层校验 → 400）
   不同，是因为阶段是本模块的**核心状态机**，值域封闭且不可扩展 ——
   越早挡住越好。而 `contact_status` 是派生筛选口径，多一层宽松度更合适。

2. **金额允许为负的校验放在 schema（`ge=0`）**：PRD §6 要求负数报「字段红框」，
   Pydantic 的约束错误天然带 `loc`，前端可直接定位到字段。

3. **`force` 标志显式承载「同名在途商机」的确认**：PRD §2.1 规定重名是**黄色警告
   且不阻断**，所以不能靠 409 拒绝。做法是首次提交返回告警与 `duplicate_warning`，
   前端确认后带 `force=True` 重提；服务层用同一个标志决定是否记审计。
   这样「不阻断」与「留下用户确实确认过的痕迹」两个要求同时满足。
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.enums import OpportunityStage


# ============================================================
# 请求
# ============================================================


class OpportunityCreate(BaseModel):
    """新增商机。`customer_id` 与 `title` 必填，其余可后补。"""

    customer_id: int = Field(description="关联客户，必须已存在")
    title: str = Field(min_length=5, max_length=100, description="商机名称 5~100 字")
    stage: OpportunityStage = Field(
        default=OpportunityStage.LEAD, description="默认「线索发现」，见公共定义 §3.3"
    )
    est_amount: float | None = Field(default=None, ge=0, description="预计金额（万元）")
    actual_amount: float | None = Field(default=None, ge=0, description="实际金额（万元）")
    est_close_date: date | None = Field(
        default=None, description="预计签约日期；无硬校验，早于今天仅前端软提示（m3 §4.5）"
    )
    next_action: str | None = Field(default=None, max_length=200)
    next_action_date: date | None = Field(default=None)
    owner_manager_id: int | None = Field(
        default=None, description="留空则取关联客户当前的客户经理（写入时快照）"
    )
    source_visit_id: int | None = Field(
        default=None, description="从走访详情页创建时带入；传入后不可通过编辑修改"
    )
    source_event_id: int | None = Field(
        default=None,
        description=(
            "来源信号（M4 信号转商机专用）。前端**不填** —— 它由 "
            "`POST /api/monitor/events/{id}/to-opportunity` 从路径带出。"
            "放在这里而不是另写一条 INSERT，是为了让阶段留痕、重名检测与审计"
            "继续走同一段代码（见 services/opportunity.py）。"
        ),
    )
    project_id: str | None = Field(
        default=None,
        description=(
            "关联项目池（D109 轻量关联，projects.id 为字符串业务键）。"
            "从项目详情页「新增商机」时带入；不传则为 None（不关联）。"
            "若提供必须存在于 projects 表，否则 404 + field=project_id。"
        ),
    )
    force: bool = Field(
        default=False,
        description="同名在途商机存在时，前端确认后带 true 重提。不影响数据，仅用于识别「已确认」",
    )


class OpportunityUpdate(BaseModel):
    """编辑商机。

    **不含 `stage`**：阶段变更必须走 `POST /{id}/stage`，那里有留痕、回退备注、
    签约提示等一整套规则。允许在通用编辑里改阶段，等于给这些规则开了后门。
    **不含 `source_visit_id`**：来源是既成事实，不可改写。
    """

    title: str | None = Field(default=None, min_length=5, max_length=100)
    est_amount: float | None = Field(default=None, ge=0)
    actual_amount: float | None = Field(default=None, ge=0)
    est_close_date: date | None = None
    next_action: str | None = Field(default=None, max_length=200)
    next_action_date: date | None = None
    owner_manager_id: int | None = None
    project_id: str | None = Field(
        default=None,
        description=(
            "关联项目池（D109）。传字符串表示关联（必须在 projects 表中），"
            "显式传 null 表示解除关联。"
        ),
    )


class StageChangeRequest(BaseModel):
    """变更阶段（前进 / 回退 / 终态）。"""

    to_stage: OpportunityStage
    note: str | None = Field(
        default=None,
        max_length=300,
        description="阶段备注：**回退时必填**；推进至「签约录单」时选填；标记丢单时选填（丢单原因）",
    )
    actual_amount: float | None = Field(
        default=None,
        ge=0,
        description="推进至「签约录单」时可一并补录实际金额（PRD §4.2 的提示项）",
    )


# ============================================================
# 响应
# ============================================================


class StageLogOut(BaseModel):
    """阶段变更记录（详情页时间线的一行）。"""

    id: int
    from_stage: str | None = None
    to_stage: str
    note: str | None = None
    actor: str
    changed_at: datetime


class OpportunityListItem(BaseModel):
    """列表/看板卡片共用的行模型。

    派生字段（停滞天数、行动超期天数）在后端算好返回，避免前端各页各算一遍 ——
    与 M2 客户列表返回 `days_since_visit` / `contact_status` 同一思路。
    """

    id: int
    title: str
    customer_id: int
    customer_name: str | None = None
    customer_deleted: bool = Field(
        default=False, description="关联客户已不存在（m3 §6：商机保留并标注「已删除」）"
    )
    stage: str
    est_amount: float | None = None
    actual_amount: float | None = None
    est_close_date: date | None = None
    next_action: str | None = None
    next_action_date: date | None = None
    owner_manager_id: int | None = None
    owner_manager_name: str | None = None
    stage_changed_at: datetime
    source_visit_id: int | None = None
    source_event_id: int | None = None
    project_id: str | None = Field(
        default=None, description="关联项目池 id（D109）；未关联为 None"
    )
    project_name: str | None = Field(
        default=None, description="关联项目名称（读取时联查 projects）；未关联为 None"
    )

    # ---------- 来源派生（读取时推导，不落库；设计稿 §2.4 / §9）----------
    # 取值与标签的唯一来源是 `services/opportunity.py` 的 SOURCE_KIND_*；这里只做响应形状。
    source_kind: str = Field(
        default="manual",
        description=(
            "来源类别：signal（片区动态）/ renewal（续约到期）/ visit（走访）/ "
            "project（项目）/ manual（手动）。按「事件 > 走访 > 项目 > 手动」优先级派生"
        ),
    )
    source_kind_label: str = Field(
        default="手动",
        description="来源类别中文徽章文案；由后端给出，前端不自行拼接（避免筛选选项与卡片用词不一致）",
    )
    source_link: str | None = Field(
        default=None,
        description="来源可跳转的前端路径；手动来源或来源实体已归档时为 None",
    )
    source_available: bool = Field(
        default=True,
        description=(
            "来源实体是否仍存在（弱引用 join 不到时为 false）。"
            "false 时**保留类别**、仅禁跳转，不静默降级为「手动」"
        ),
    )

    # ---------- 派生 ----------
    stalled_days: int = Field(default=0, description="距上次阶段变更的天数")
    is_stalled: bool = Field(default=False, description="在途且停滞 >90 天（公共定义 §3.11）")
    action_overdue_days: int | None = Field(
        default=None, description="下一步行动已超期天数；未超期或未填为 None"
    )
    action_is_today: bool = Field(default=False, description="下一步行动日期就是今天")
    is_won: bool = Field(default=False, description="阶段属「已成交」分组")
    is_lost: bool = Field(default=False, description="阶段为「丢单和归档」")
    amount_pending: bool = Field(
        default=False, description="阶段为「签约录单」但实际金额为空 → 详情页标记「金额待补」"
    )


class OpportunityDetail(OpportunityListItem):
    """详情页：多出来源走访的可跳转信息与阶段记录。"""

    source_visit_date: date | None = Field(default=None, description="来源走访的日期，用于展示")
    source_visit_exists: bool = Field(
        default=True, description="来源走访是否仍存在；false 时前端显示「走访记录已删除」"
    )
    source_event_title: str | None = Field(
        default=None, description="来源信号标题（M4 回填后可显示）"
    )
    source_event_exists: bool = Field(
        default=True,
        description="来源信号是否仍存在；false 时前端显示「来源信号已归档」（§4.3 反向可追溯）",
    )
    stage_logs: list[StageLogOut] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    duplicate_warning: str | None = Field(
        default=None,
        description=(
            "同客户同名在途商机提示。m3 §2.1 规定重名**不阻断提交**，"
            "故走响应字段而非 409；仅创建/编辑的返回体里会带上"
        ),
    )


class StageColumn(BaseModel):
    """看板的一列（一个阶段；全 6 阶段恒在，不再有「已结束」合并列）。"""

    stage: str
    count: int
    amount_sum: float = Field(default=0.0, description="该列预计金额小计（万元）")
    amount_missing: int = Field(default=0, description="该列未填预计金额的条数")
    items: list[OpportunityListItem] = Field(default_factory=list)


class OpportunityStats(BaseModel):
    """统计条四项口径（m3 §3.4）。

    刻意**不显示丢单数**：丢单是复盘项、不是日报项，要看就去列表按阶段筛。
    """

    in_progress_count: int = 0
    action_overdue_count: int = Field(default=0, description="在途商机中行动已超期的条数")
    in_progress_amount: float = Field(default=0.0, description="在途预计金额合计（万元）")
    amount_missing_count: int = Field(
        default=0, description="在途未填预计金额的条数；必须显式展示，否则合计显得可疑"
    )
    due_this_month_count: int = Field(default=0, description="预计签约落本月且仍在途")
    signed_this_month_count: int = Field(default=0, description="本月变更至「签约录单」的条数")


class BoardResponse(BaseModel):
    """商机看板整体响应。一次请求返回统计条 + 各列，避免前端发多次。

    列结构恒为全 6 阶段（`lead`→`lost`），筛选只决定列里有没有卡片。
    """

    stats: OpportunityStats
    columns: list[StageColumn] = Field(default_factory=list)


class OpportunityBadge(BaseModel):
    """导航角标：行动超期数 + 停滞数（m3 §3.6）。

    商机不进首页、不进推送层，角标是零成本的「余光可见」方案。
    """

    count: int = Field(default=0, description="行动超期数 + 停滞数")
    action_overdue: int = 0
    stalled: int = 0

    model_config = ConfigDict(from_attributes=True)
