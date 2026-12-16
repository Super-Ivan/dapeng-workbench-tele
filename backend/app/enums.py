"""全局枚举值。

**本文件是枚举的代码侧唯一来源**，与 `docs/PRD/shared-definitions.md` §3 一一对应。
改动枚举必须先改公共定义文档，再改这里，然后级联到前端。

存储策略：数据库以 VARCHAR 存**枚举值字符串**（如 `pending`），不用数据库 CHECK 约束。
理由：本项目处于快速迭代期，且 SQLite 修改 CHECK 约束代价高；枚举合法性由 Pydantic 层把关，
未知值在写入前就被拒绝，不会落库。对外契约（采集层）则相反 —— 采用宽松承接 + raw_data 保留。
"""

from __future__ import annotations

from enum import StrEnum

# ============================================================
# 公共定义 §3.1 跟进事项状态
# ============================================================


class FollowUpStatus(StrEnum):
    PENDING = "pending"  # 待跟进
    IN_PROGRESS = "in_progress"  # 进行中
    COMPLETED = "completed"  # 已完成
    CLOSED = "closed"  # 已关闭（主动废弃）


#: 已终止的跟进事项状态 —— 不再计入超期，不再提醒
FOLLOW_UP_TERMINAL_STATUSES: frozenset[FollowUpStatus] = frozenset(
    {FollowUpStatus.COMPLETED, FollowUpStatus.CLOSED}
)

#: 活跃状态 —— 计入「待跟进」与超期统计
FOLLOW_UP_ACTIVE_STATUSES: frozenset[FollowUpStatus] = frozenset(
    {FollowUpStatus.PENDING, FollowUpStatus.IN_PROGRESS}
)


# ============================================================
# 公共定义 §3.2 提醒级别
# ============================================================


class ReminderLevel(StrEnum):
    DUE_SOON = "due_soon"  # 即将到期（截止日前 1 天）
    DUE_TODAY = "due_today"  # 今日到期
    OVERDUE = "overdue"  # 已超期


#: 推送排序权重：超期 → 今日 → 即将到期（m2b §2.3.1 聚合规则）
REMINDER_LEVEL_ORDER: dict[ReminderLevel, int] = {
    ReminderLevel.OVERDUE: 0,
    ReminderLevel.DUE_TODAY: 1,
    ReminderLevel.DUE_SOON: 2,
}


# ============================================================
# 公共定义 §3.3 商机阶段（M3 使用，此处先定义以便共享）
# ============================================================


class OpportunityStage(StrEnum):
    """商机阶段（V2.3 由 9 阶段精简为 6 阶段）。

    合并关系（旧 → 新，值取自合并后的代表值）::

        requirement（需求确认）+ proposal（方案报价） → requirement（需求和报价）
        contract（合同评审）  + sign（签约）          → sign（签约录单）
        implement（实施中）   + done（已交付）        → implement（交付实施）

    其余一一对应：``lead``→``lead``、``contact``→``contact``、``lost``→``lost``。

    **枚举值沿用旧值**，只有三条需要数据迁移（``proposal``/``contract``/``done``），
    由 alembic 迁移改写存量行，见
    ``alembic/versions/20260922_1000_m3_merge_opportunity_stages.py``。
    三条映射互不构成链式改名，可安全地逐条 UPDATE。

    语义不变：``sign`` 仍是「已签约待交付」、``implement`` 仍是「交付中/已交付」、
    ``lost`` 涵盖原「已丢单」与「已关闭/归档」。
    """

    LEAD = "lead"  # 线索发现
    CONTACT = "contact"  # 初步接触
    REQUIREMENT = "requirement"  # 需求和报价
    SIGN = "sign"  # 签约录单
    IMPLEMENT = "implement"  # 交付实施
    LOST = "lost"  # 丢单和归档


OPPORTUNITY_STAGE_GROUPS: dict[str, tuple[OpportunityStage, ...]] = {
    # 在途：尚未成交的推进段
    "in_progress": (
        OpportunityStage.LEAD,
        OpportunityStage.CONTACT,
        OpportunityStage.REQUIREMENT,
    ),
    # 成交（won）= 签约录单（已签约待交付）+ 交付实施（交付中/已交付）
    "won": (OpportunityStage.SIGN, OpportunityStage.IMPLEMENT),
    # 终态：丢单和归档
    "lost": (OpportunityStage.LOST,),
}


# ============================================================
# 公共定义 §3.4 优先级
# ============================================================


class Priority(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


# ============================================================
# 公共定义 §3.9 联系状态（派生字段，不入库，仅作取值约定）
# ============================================================


class ContactStatus(StrEnum):
    ACTIVE = "active"  # 距最近走访 ≤60 天
    TO_CONTACT = "to_contact"  # 61–180 天
    LONG_ABSENT = "long_absent"  # >180 天


# ============================================================
# 公共定义 §3.10 推送通道状态
# ============================================================


class PushStatus(StrEnum):
    SENT = "sent"
    FAILED = "failed"
    SKIPPED = "skipped"


# ============================================================
# 客户字段权属四档（m2a §2.3）
# ============================================================


class FieldOwnership(StrEnum):
    UPSTREAM = "upstream"  # 上游：导入时覆盖本地值
    LOCAL = "local"  # 本地：导入时保留
    DUAL = "dual"  # 双源：只增不减
    DERIVED = "derived"  # 派生：系统计算，不接受导入


class KeyCustomerSource(StrEnum):
    """重点客户标记的来源，决定能否在界面取消（m2a §2.3）。"""

    CRM = "crm"
    LOCAL = "local"
    BOTH = "both"


class ReminderChannel(StrEnum):
    """提醒推送渠道。M2 仅实现 STATION（站内）。"""

    STATION = "station"  # 站内首页（强制启用）
    WECOM_BOT = "wecom_bot"  # 企业微信群机器人（M7）
    PWA = "pwa"  # 浏览器推送（M7）
    EMAIL = "email"  # 邮件（M7）


# ============================================================
# 公共定义 §3.5 事件类型（M4）
# ============================================================


class EventType(StrEnum):
    """10 类片区动态事件类型。

    **值域必须与采集层输出一致**（m4 §2.2）。未知值一律降级为 `OTHER` 承接，
    不报错、不丢数据 —— 见 `app/services/ingest.py` 的降级逻辑。

    V2.0 新增 `RENEWAL`（存量到期提醒）：客户的存量项目即将到期续约/重新招标，
    不管是我方存量还是友商中标的都值得跟进。来源于合同到期数据、reminder_watchlist 等。
    """

    INTENT = "intent"  # 采购意向
    PROCUREMENT = "procurement"  # 采购公告
    RESULT = "result"  # 结果公告
    BUDGET = "budget"  # 预算资金
    SIGNING = "signing"  # 签约揭牌
    CONSTRUCTION = "construction"  # 开工建设
    RENEWAL = "renewal"  # 存量到期提醒（V2.0新增）
    POLICY = "policy"  # 政策发布
    ENTERPRISE = "enterprise"  # 企业动态
    OTHER = "other"  # 其他动态（也是未知枚举的降级去处）


#: 事件类型的中文标签。**后端侧唯一来源**，用于筛选维度（facets）的选项文案 ——
#: 侧栏要直接渲染这批选项，标签必须与条数出自同一处，否则会出现
#: 「文案换了、条数还是按旧分类算的」。前端 Badge 用的标签见 `lib/format.ts`，
#: 两者都以公共定义 §3.5 为准。
EVENT_TYPE_LABELS: dict[str, str] = {
    EventType.INTENT.value: "采购意向",
    EventType.PROCUREMENT.value: "采购公告",
    EventType.RESULT.value: "结果公告",
    EventType.BUDGET.value: "预算资金",
    EventType.SIGNING.value: "签约揭牌",
    EventType.CONSTRUCTION.value: "开工建设",
    EventType.RENEWAL.value: "存量到期提醒",
    EventType.POLICY.value: "政策发布",
    EventType.ENTERPRISE.value: "企业动态",
    EventType.OTHER.value: "其他动态",
}


#: 机会类事件类型 —— 高价值判定的**必要条件**之一（m4 §2.2）
OPPORTUNITY_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.INTENT,
        EventType.PROCUREMENT,
        EventType.RESULT,
        EventType.BUDGET,
        EventType.SIGNING,
        EventType.CONSTRUCTION,
        EventType.RENEWAL,
    }
)

#: 背景类事件类型 —— 政策/企业/其他，**永远不是高价值**
BACKGROUND_EVENT_TYPES: frozenset[EventType] = frozenset(
    {EventType.POLICY, EventType.ENTERPRISE, EventType.OTHER}
)

#: 事件类型展示分组（V2.0 新增，用于前端按类型分区块展示）。
#:
#: 每组内的类型在界面同一区块下展示，区块顺序按商业关注度从高到低：
#: 1. 意向（最高优先级——还没招标，最早介入时机）
#: 2. 采购/招标（合并展示——本质是同一个采购动作的不同阶段）
#: 3. 中标/签约（结果类——谁中了标、什么时候签约）
#: 4. 存量到期提醒（续约窗口——跟客户已有项目即将到期）
#: 5. 开工/政策/企业动态/其他（背景类——值得关注但非直接商机）
EVENT_TYPE_GROUPS: list[tuple[str, list[EventType]]] = [
    ("意向", [EventType.INTENT]),
    ("采购/招标", [EventType.PROCUREMENT, EventType.BUDGET]),
    ("中标/签约", [EventType.RESULT, EventType.SIGNING]),
    ("存量到期", [EventType.RENEWAL]),
    ("其他动态", [EventType.CONSTRUCTION, EventType.POLICY, EventType.ENTERPRISE, EventType.OTHER]),
]

#: 事件类型 → 所属分组标签（从 EVENT_TYPE_GROUPS 反向索引）
EVENT_TYPE_GROUP_LABEL: dict[str, str] = {
    et.value: group_label for group_label, types in EVENT_TYPE_GROUPS for et in types
}


class SourceGroup(StrEnum):
    """来源分组（m4 §2.1）。"""

    OFFICIAL = "official"  # 官方动态
    PROCUREMENT = "procurement"  # 采购动态
    INTENT = "intent"  # 采购意向
    EXCHANGE = "exchange"  # 交易平台
    SEARCH = "search"  # 搜索补充


class Confidence(StrEnum):
    """匹配置信度（m4 §2.4）。"""

    STRONG = "strong"  # 强命中：地理锚点 + 主体锚点都命中
    CANDIDATE = "candidate"  # 候选：仅部分命中，需人工核验
    NONE = "none"  # 未匹配


#: 采集层对「未命中项目池的本片区政府采购」使用的内部兜底标记（m4 §2.4）。
#: 这类条目会被标为 `candidate`，是**潜在线索**，正常展示在各视图中，需人工判断，
#: 并在转为商机时保留该标记来源。
GOV_UNMATCHED_PROCUREMENT_MARKER = "__gov_unmatched_procurement__"

#: 采集层写入 Agent 宽搜贡献时使用的 `list_id`（`pipeline/src/fetch_agent.py`）。
#:
#: ## 为什么要把它提成一个工作台侧的常量
#:
#: Agent 补充的条目与脚本抓的在数据层**完全同构**（同样的标题/来源/日期字段），
#: 唯一的区别就是这个 `list_id`。而"这条是 Agent 找到的"是一件**值得让人看见**的事：
#:
#: - 脚本白名单只有 4 个政府网站列表页，Agent 能拿到白名单之外的来源
#:   （实测补进过白名单之外的采购平台）；
#: - 不标出来的后果是**Agent 的价值不可见** —— 用的人看到的是"和以前一样的一堆动态"，
#:   既不知道 Agent 干了活，也就没有动力去用它。
#:
#: 所以这个标识不只是一个内部字段，它是「Agent 参与」这件事在界面上的**唯一凭据**。
AGENT_CONTRIBUTION_LIST_ID = "agent_contribution"


# ============================================================
# 公共定义 §3.6 采集批次（M4）
# ============================================================


class IngestStatus(StrEnum):
    """采集批次状态（m4 §2.3）。"""

    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"  # 部分来源失败但产出了事件
    FAILED = "failed"


#: 已结束的状态 —— 用于「当前是否有任务在跑」的判定
INGEST_TERMINAL_STATUSES: frozenset[IngestStatus] = frozenset(
    {IngestStatus.SUCCESS, IngestStatus.PARTIAL, IngestStatus.FAILED}
)


class IngestSlot(StrEnum):
    """采集时段（m4 §2.3）。"""

    MORNING = "morning"
    NOON = "noon"
    EVENING = "evening"
    AD_HOC = "ad_hoc"  # 手动采集


class IngestTrigger(StrEnum):
    """批次触发方式。"""

    SCHEDULED = "scheduled"  # 工作台内置调度器触发
    MANUAL = "manual"       # 人工手动触发
    AGENT = "agent"          # Agent 驱动采集（V0.3，D105，契约 1.6）


# ============================================================
# 公共定义 §3.7 分析任务（M4 起：日报短摘要 / BEIK）
# ============================================================


class AnalysisTaskType(StrEnum):
    DAILY_REPORT = "daily_report"
    BEIK = "beik"


class AnalysisTaskStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


#: 未完成的分析任务状态 —— 队列里还躺着的（m4 验收 16 的判定口径）
ANALYSIS_TASK_OPEN_STATUSES: frozenset[AnalysisTaskStatus] = frozenset(
    {AnalysisTaskStatus.PENDING, AnalysisTaskStatus.RUNNING}
)


# ============================================================
# 核心阈值（公共定义 §3.11）—— 集中定义，禁止散落各处的魔数
# ============================================================

THRESHOLD_KEY_CUSTOMER_VISIT_OVERDUE_DAYS = 30  # 重点客户走访超期红线（考核）
THRESHOLD_CONTACT_ACTIVE_DAYS = 60  # 联系状态：活跃边界（观察）
THRESHOLD_CONTACT_LONG_ABSENT_DAYS = 180  # 联系状态：长期未联系边界（观察）

#: 项目「长期无动态」阈值（天）。
#:
#: 全局唯一来源将落在 `docs/PRD/shared-definitions.md` §3.11；**仅用于项目池慢变量视图**，
#: 表示「距今 ≥N 天没有任何关联事件」的项目需要被看见。
#: **不参与事件流** —— 它不是事件级判定，不改事件状态、不产生提醒。
#: 从无关联事件的新项目没有基准日，不判停滞（见 `services/monitor.py` 的注释）。
PROJECT_STAGNATION_DAYS = 60

#: 合同到期扫描的**提醒窗口**（shared-definitions §3.11 / m6 §1.2）。
#: 30 = 临期提前天数（到期前 N 天内提醒）；90 = 空窗→失守边界（到期后 N 天内仍提醒）。
#:
#: ⚠️ 改这两个数只影响「扫描器是否生成/归档 renewal 提醒」，**不影响**台账列表筛选
#: （后者是下面那对 `CONTRACT_FILTER_DUE_*`，刻意分开定义）。但改完要一并更新
#: **用户可见文案**：`frontend/src/pages/contracts/ContractsPage.tsx` 的表单提示里
#: 写死了这两个数。
RENEWAL_WINDOW_DAYS_BEFORE = 30
RENEWAL_WINDOW_DAYS_AFTER = 90

#: 台账列表的**筛选窗口**（m6 §3.2 的 `due30` / `due90`）。
#: 这是「用户便捷过滤」——只决定列表看到哪些行，与上面的到期提醒窗口**语义无关**。
#: 数值碰巧同样是 30/90，但**刻意分成两个常量**：提醒窗口调参（如 30→21）不应悄悄
#: 改掉筛选语义，否则界面标签「30 天内到期」会与实际口径不符。
#: 界面标签是第三处（前端），见 `frontend/src/pages/contracts/ContractsPage.tsx` 的窗口选项。
CONTRACT_FILTER_DUE_SOON_DAYS = 30
CONTRACT_FILTER_DUE_LATER_DAYS = 90


# ------------------------------------------------------------
# 分页策略（shared-definitions §7「通用交互约定 · 分页」）
# ------------------------------------------------------------
#
# 每页条数的**上限是「每端点策略」，不是全局常量**：单页负载大的端点（片区动态事件 /
# 采集批次历史 / 积分历史）上限 100，其余标准列表端点上限 200。收成具名常量只是让数值
# 有名字，**不得**并成同一个全局值 —— 那会与这 8 个端点的既有契约冲突。
#
# 默认值同理：标准端点 20，存量合同列表行更密、默认 50。
#
# ⚠️ 前端 `frontend/src/api/monitor.ts` 的 `MONITOR_PAGE_MAX` 手抄了 `PAGE_SIZE_MAX_HEAVY`
# （看板「取全」按它一页一页地取），两者一致由
# `tests/test_pagination_frontend_consistency.py` 钉住 —— 改这里必须同时改前端。

#: 大响应端点每页上限（片区动态事件 / 采集批次历史 / 积分历史）
PAGE_SIZE_MAX_HEAVY = 100
#: 标准列表端点每页上限（商机 / 客户 / 走访 / 跟进 / 存量合同）
PAGE_SIZE_MAX_STANDARD = 200
#: 默认每页条数
PAGE_SIZE_DEFAULT = 20
#: 存量合同列表默认每页条数（列表较长，默认取更大值）
PAGE_SIZE_DEFAULT_CONTRACTS = 50


# ============================================================
# 公共定义 §3.12 事件标记（M4，v0.7 新增）
# ============================================================
#
# ⚠️ 与 `MonitorEvent.is_noise` 严格区分，**不得混用**（公共定义 §3.12 有对照表）：
#   is_noise —— 采集层的**客观**判定（「这条不是本片区的事」），处置方向 = 去调匹配规则
#   star/archive —— **人**的**主观**批注（「这条我关心 / 我不关心」），无需任何处置
# 两者合并会污染「采集质量」这个指标的口径。


class EventMarkKind(StrEnum):
    """事件标记类型（公共定义 §3.12）。

    存在独立表 `monitor_event_marks` 而非事件表字段 —— 加星/归档是「人的批注」，
    不是「采集层产出的字段」，独立成表才能保住 M4 §2.1「事件表只读」这条不变式。

    V2.0 移除了 `CONFIRMED`：待核验区已移除，confirmed 的「从待核验区移出」语义
    不再存在。人工标记回归 star（值得重点看）和 archive（看过了/不关心）两种。
    """

    STAR = "star"  # 加星：值得重点看；照常展示，可筛「仅已加星」
    ARCHIVE = "archive"  # 归档：已处理 / 不关心；**默认不展示**，可显式包含


#: 标记不影响事件本身的采集统计口径（D65）——
#: 批次的 event_count、质量趋势的强命中/候选/噪音计数一律不因标记而变。
#: 否则「把看不顺眼的归档掉」就能把质量数字改好看，指标随即失去意义。
THRESHOLD_FOLLOW_UP_DUE_SOON_DAYS = 1  # 跟进事项：即将到期
THRESHOLD_OPPORTUNITY_STALE_DAYS = 90  # 商机停滞（M3）
THRESHOLD_INGEST_LAG_WARNING_HOURS = 12  # 采集延迟（黄）
THRESHOLD_INGEST_STALE_HOURS = 24  # 采集中断（红）
#: 采集批次超时上限（m4 §6 / §7）。超过即标记失败 ——
#: 没有这一步，一次崩溃的采集会让批次永远停在 running，从而挡住后续所有采集。
THRESHOLD_INGEST_TIMEOUT_MINUTES = 30


# ============================================================
# 积分跟进（M5，公共定义 §5 / m5-score §2）
# ============================================================


class MetricKey(StrEnum):
    """9 个积分子项（公共定义 §5）。

    **值域即 `score_metrics.metric_key`**，由种子数据驱动。新增子项时改种子文件即可，
    不需要改这里 —— 本枚举只是给代码侧提供常量与遍历顺序，不是校验白名单
    （服务层对未知 key 一律以「未配置」处理，不报错）。
    """

    GAOTAO = "gaotao"  # 政企高套 - 增存高套（权重 15）
    SHUANGXIAN = "shuangxian"  # 一根线 - 双线发展积分（权重 20，**可为负**）
    JISUZHUANXIAN = "jisuzhuanxian"  # 一根线 - 极速专线（权重 5）
    SHUANGJI = "shuangji"  # 一根线 - 双基发展积分（权重 15，**唯一取 CDAP**）
    SHANGQIFENXIANG = "shangqifenxiang"  # 一根线 - 商企分享（权重 10）
    QUANGUANG = "quanguang"  # 一张网 - 政企全光组网（权重 20）
    YUNBIAOPIN = "yunbiaopin"  # N标品 - 云标品积分（权重 5）
    SHILIANWANG = "shilianwang"  # N标品 - 视联网（权重 5）
    ANQUANDANAO = "anquandanao"  # N标品 - 安全大脑（权重 5）


class PeriodRule(StrEnum):
    """周界规则（m5 §2.3）。**PK 赛周不是自然周**，两类周界相差一天。

    - `STANDARD`：上周五 ~ 本周四（政企高套 / 一根线 4 项 / 一张网）
    - `N_STANDARD`：上周四 ~ 本周三（N标品 3 项，数据出数比语音类晚一天）

    这不是笔误而是业务事实，任何模块都不得按 ISO 自然周推算积分区间。
    """

    STANDARD = "standard"
    N_STANDARD = "n_standard"


class ScoreScope(StrEnum):
    """榜单范围（m5 §2.2）。"""

    INDIVIDUAL = "individual"  # 个人榜：人工录入
    GROUP = "group"  # 小组榜：派生（成员汇总）


class ScoreCalcMode(StrEnum):
    """积分行的计算方式（m5 §5.1）。`derived` 行在界面为**只读**，不提供任何编辑入口。"""

    MANUAL = "manual"  # 个人行：人工录入
    DERIVED = "derived"  # 小组行：由成员个人分汇总


class ScoreDataSource(StrEnum):
    """取数系统（m5 §2.1）。口径不同不可混算，录入页必须直接展示。"""

    CDAP = "CDAP"  # CDAP-政企百团大战积分看板
    DATADIY = "DATADIY"  # DATADIY 清单


class ScoreCaliber(StrEnum):
    """取数口径（m5 §2.1）。"""

    HUAXIAO = "huaxiao"  # 按划小（仅双基发展积分）
    LANZHUANG = "lanzhuang"  # 按揽装（其余 8 项）


#: 榜单周口径固定用「标准」规则（m5 §2.3）：`scores_weekly.period_start/period_end`
#: 是**榜单展示**口径，子项各自的真实取数区间落在 `score_items` 上。
SCORE_BOARD_PERIOD_RULE = PeriodRule.STANDARD

#: 超额加成上限默认值（百分比，m5 §2.5）。可在目标值页按周覆盖。
DEFAULT_BONUS_CAP_PCT = 20.0

#: 权重合计的期望值（m5 §4.4）。**只提示不阻止** —— 强校验会在赛制调整中途把用户卡死。
EXPECTED_TOTAL_WEIGHT = 100.0

#: 总得分的理论区间（m5 §2.6）：下限恒为 0（负进度归零），上限 = 100 × 1.2 封顶。
#: 这两个常量用于界面提示与测试断言，**不作为存储约束** —— 权重可被改成不等于 100，
#: 那时区间会相应偏离，属用户可自担的配置结果。
SCORE_TOTAL_MIN = 0.0
SCORE_TOTAL_MAX = EXPECTED_TOTAL_WEIGHT * (1 + DEFAULT_BONUS_CAP_PCT / 100)

#: 得分的展示精度。子项得分四舍五入到 2 位，**总得分取「已四舍五入的子项得分之和」**，
#: 这样界面上逐项相加必然等于合计 —— 否则用户按行相加会差 0.01，进而怀疑算错了。
SCORE_DECIMALS = 2

#: 周完成量的下界（m5 §2.4 允许负数但不接受荒谬值）。
SCORE_WEEKLY_COMPLETE_MIN = -99999.0

#: 趋势默认展示周数（m5 §4.5「默认近 8 周」）
SCORE_TREND_DEFAULT_WEEKS = 8


class ExistingContractStatus(StrEnum):
    """合同台账状态（M6，m6-existing-renewal.md §2.1）。

    无 `renewed` —— 续约 = 更新 `expiry_date`（新周期仍是 active），
    历史由审计日志承载。本表是"当前有效合同台账"，不是合同全生命周期库。

    `lost` 的语义按归属解释（D98）：我方行 = 已丢单；竞对行 = 竞对已续约、
    机会关闭。枚举值不新增 —— lost 的抽象是"该行对我方不再有活跃经营意义"，
    界面标签按归属翻译。
    """

    ACTIVE = "active"  # 在册，参与到期扫描
    LOST = "lost"  # 失去经营意义（人工确认）：我方行=已丢单 / 竞对行=竞对已续约机会关闭
    ARCHIVED = "archived"  # 停用（人工判断不再跟踪），不再提醒


class ExistingContractOwnership(StrEnum):
    """合同归属（M6 V1.1，D96）——同一个到期倒计时的攻防视角标签。

    两类合同共用同一套窗口机制 / 扫描调度 / 导入路径，仅视角与措辞分化：
    - `ours`：我方合同（防守）——到期提醒续约；
    - `competitor`：竞对合同（进攻）——客户与对手签约，到期提醒我方接触客户评估抢回。

    存量数据与旧 CSV 模板默认 `ours`，兼容不破。
    """

    OURS = "ours"  # 我方合同：防守视角，到期提醒续约
    COMPETITOR = "competitor"  # 竞对合同：进攻视角，到期提醒抢单


#: CSV 导入时「归属」列的中文写法 → 枚举值（导入表头友好，m6 §3.3）。
#: 未知/空值 → ours（旧模板兼容：缺列即视为我方）。
OWNERSHIP_HEADER_MAP = {
    "我方": ExistingContractOwnership.OURS.value,
    "竞对": ExistingContractOwnership.COMPETITOR.value,
    "竞争对手": ExistingContractOwnership.COMPETITOR.value,
    "ours": ExistingContractOwnership.OURS.value,
    "competitor": ExistingContractOwnership.COMPETITOR.value,
}


#: renewal 自产事件的来源标识（M6 §2.3，ADR-009）。V2.2 改名「合同到期提醒」：
#: 台账已含竞对合同（进攻视角），「存量到期」不再准确。source 是展示字段，
#: 不参与幂等键（hash 只用 title + event_date），改名不触发事件迁移。
RENEWAL_SOURCE = "合同到期提醒"
RENEWAL_SOURCE_GROUP_INTERNAL = "internal"

#: renewal 扫描的系统操作者标识（写入 monitor_event_marks.actor 与审计日志）。
#: 单口令体系下人工操作的 actor 是登录标识；"system" 一眼可区分非人工。
RENEWAL_ACTOR = "system"


# ============================================================
# 采集契约版本（PROJECT_SPEC §3.6 契约纪律）
# ============================================================

#: 当前采集契约版本。**唯一来源**：`services/ingest_contract.py` 的
#: `CONTRACT_VERSION` 与 `schemas/ingest.py` 两个默认值均引用此常量 ——
#: 否则升版本时改了服务层忘了 schema 默认值，采集侧版本协商会静默漂移。
#: 改动需向后兼容并记录 ADR；逐版本变更史见 `services/ingest_contract.py` 顶部注释。
#: ⚠️ 这是采集侧的版本协商字段，改默认值等于改接口行为。
CONTRACT_VERSION = "1.7"
