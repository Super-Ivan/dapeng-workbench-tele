import { api } from "@/lib/api";
import { buildQuery } from "@/lib/query";
import type { Page } from "@/api/customers";
import type { OpportunityStage } from "@/api/opportunities";

/**
 * 片区动态（M4）API。对应后端 `app/schemas/monitor.py` 与 `routers/monitor.py`。
 *
 * 三条要遵守的约定：
 *
 * 1. **事件字段对工作台只读**，写入只有四处显式口子：补关联客户 / 关联项目 /
 *    标注板块 / 转商机（另加项目池自身的编辑、批量启停）。
 *    事件正文（标题、摘要、日期、来源…）由采集层写入，**不提供编辑入口** ——
 *    界面不要"顺手"加编辑按钮。
 * 2. **枚举值一律用后端给的字符串**，不在前端收敛成联合类型再校验。
 *    采集层新增事件类型时后端会降级为 `other`，但 `confidence` / `street_scope`
 *    等字段仍可能送来白名单外的值；前端若按联合类型渲染就会编译期报错，
 *    而那属于"正常降级"而非错误。
 * 3. **文案由后端给**（`convert_blocked_reason` / `message`）。
 *    前端自己拼就等于把业务规则抄了一份，早晚与后端漂移。
 */

// ============================================================
// 采集新鲜度与摘要
// ============================================================

/** 新鲜度横幅状态。`fresh` = 不显示横幅。 */
export type FreshnessStatus = "fresh" | "warning" | "stale" | "unknown" | string;

export type MonitorFreshness = {
  status: FreshnessStatus;
  last_success_at: string | null;
  last_run_status: string | null;
  last_run_error: string | null;
  last_run_failed_sources: Record<string, unknown>[];
  lag_hours: number | null;
  /** 横幅文案。`fresh` 时无意义，界面此时不渲染横幅。 */
  message: string;
};

export type MonitorStats = {
  today_events: number;
  strong_hits: number;
  candidate_hits: number;
  source_count: number;
  /**
   * **累计**来自 Agent 宽搜补充的条数。
   *
   * ⚠️ 与上面四项**口径不同**（那四项是"今天"，这一项是"累计"）。
   * 界面上必须用标签区分开 —— Agent 隔几天才跑一轮，用今日口径会长期显示 0，
   * 让人误以为它从没干过活。
   */
  agent_contributed_total: number;
};

export type MonitorSummary = {
  freshness: MonitorFreshness;
  stats: MonitorStats;
  latest_run_id: number | null;
  latest_run_status: string | null;
  latest_run_finished_at: string | null;
  source_counts: Record<string, number>;
  merged_count: number | null;
  noise_blocked: number | null;
  /**
   * 最近批次**实际写入**的事件数（批次口径）。
   *
   * ⚠️ 与 `stats.today_events` 是**两个口径**，不可互相顶替：
   * 前者按批次算，后者按事件日期算。补跑一次历史批次就会让两者明显不同。
   */
  latest_run_event_count: number | null;
  /** 可选 LLM 短摘要（≤300 字）。为空则不渲染摘要卡片。 */
  llm_summary: string | null;
  pipeline_running: boolean;
  pipeline_run_id: number | null;
  /**
   * 是否可以「通知外部采集器跑一轮」（ADR-008）。
   *
   * 取决于部署方是否配置了 `PIPELINE_TRIGGER_URL` 且指向真实存在的执行器。
   * **默认 false —— 此时不显示「手动采集」按钮**：工作台是纯展示框架，
   * 采集由采集器/Agent 自己调度。显示一个点了返回 503 的按钮是最糟的形态。
   */
  manual_trigger_available: boolean;
  latest_collected_date: string | null;
};

// ============================================================
// 事件
// ============================================================

export type EventProjectBrief = {
  id: string;
  name: string;
  priority: string;
  sector_id: number | null;
  /** 为空表示该项目尚未归入板块（未归类），界面须如实标注。 */
  sector_name: string | null;
};

export type EventCustomerBrief = {
  id: number;
  name: string;
};

export type RelatedOpportunity = {
  id: number;
  title: string;
  stage: string;
};

export type MonitorEventListItem = {
  id: number;
  run_id: number;
  event_date: string;
  collected_at: string | null;
  title: string;
  summary: string | null;
  source: string;
  source_group: string;
  url: string | null;
  event_type: string;
  confidence: string;
  is_noise: boolean;
  /**
   * 这条来自 **Agent 宽搜补充**（而非脚本白名单来源）。
   *
   * 脚本只能抓固定的几个政府网站列表页；Agent 能覆盖白名单之外的来源
   * （实测补进过某政府采购网、某交易平台）。
   * 标出来是为了让 Agent 的价值可见 —— 不标的话，用的人看到的就是
   * 「和以前一样的一堆动态」，既不知道 Agent 干了活、也就没动力用它。
   */
  is_agent_contributed: boolean;
  /**
   * 已加星（「值得重点看」）。**派生自后端独立表**，不是事件表字段。
   */
  is_starred: boolean;
  /**
   * 已归档（「我看过了 / 不关心」）。
   *
   * ⚠️ 与 `is_noise` 严格区分：`is_noise` 是采集层的**客观**判定
   * （这条不是本片区的事，处置方向是去调匹配规则）；归档是**人**的**主观**批注，
   * **无需任何处置**。界面文案不得混用（公共定义 §3.12 有对照表）。
   */
  is_archived: boolean;
  street_scope: string | null;
  department: string | null;
  /**
   * 中标/成交/签约单位（V2.2，契约 1.5）。
   * 仅 result / signing 类型在界面展示 —— 中标签约卡片直接显示谁中标，不用点开详情。
   */
  winning_org: string | null;
  sector_id: number | null;
  sector_name: string | null;
  project: EventProjectBrief | null;
  customer: EventCustomerBrief | null;
  created_at: string | null;
};

export type MonitorEventDetail = MonitorEventListItem & {
  /**
   * 招标/采购单位（V2.2，契约 1.5）。
   * 详情重点区展示优先级：tendering_org > department（未提供新字段时回落历史数据）。
   */
  tendering_org: string | null;
  raw_data: Record<string, unknown> | null;
  content_hash: string;
  related_opportunities: RelatedOpportunity[];
  /** 是否允许转为商机。false 时看 `convert_blocked_reason`。 */
  can_convert: boolean;
  convert_blocked_reason: string | null;
  /**
   * 项目关联的来源。取值由后端给（`matched` = 采集匹配 / `manual` = 人工关联 /
   * `null` = 当前未关联项目）。按本模块约定**不收敛成联合类型**：
   * 后端将来细分来源（如区分脚本匹配与兜底匹配）时前端不该编译不过。
   */
  project_link_source: string | null;
  /**
   * 板块归属的来源。`inherited` = 由所属项目继承 / `manual` = 人工直接标注 /
   * `null` = 未归类。
   *
   * ⚠️ 事件关联了项目时板块必然继承而来（人工标注会被后端以 409 挡住），
   * 所以界面上「人工标注」只可能出现在没有项目的事件上。
   */
  sector_link_source: string | null;
};

/**
 * 工作台**兜底匹配**的留痕（`raw_data._workbench_auto_match`）。
 *
 * 采集侧没给出可用项目时，工作台会按项目锚点保守补一次匹配（只补空、不覆盖）。
 * 事后要能分清「采集侧匹配的」与「工作台兜底补的」，否则排查误匹配时
 * 会把工作台的锅算到采集头上。
 */
export type WorkbenchAutoMatch = {
  /** 兜底匹配判定的项目 id（**只是留痕**，不代表当前关联 —— 人工可能已改动它）。 */
  project_id: string | null;
  /** 匹配得分（整数，阈值默认为 10）。 */
  score: number | null;
  /** 命中的信号类别串，如 `alias+geography+title_alias`。原样透出，前端不做解释。 */
  matched_by: string | null;
};

/**
 * 兜底匹配留痕在 `raw_data` 里的键名。
 *
 * `_` 前缀是**工作台专属命名空间**（与后端 `services/event_match.AUTO_MATCH_RAW_KEY`
 * 同值）：采集层不会自带这个键，所以只可能是工作台写的，不存在被覆盖的歧义。
 */
const WORKBENCH_AUTO_MATCH_KEY = "_workbench_auto_match";

/**
 * 从事件详情的 `raw_data` 里读兜底匹配留痕；没有则返回 `null`。
 *
 * 全程防御式解析：`raw_data` 是采集层原样透传的任意 JSON，形状不受本模块控制，
 * 断言成某个类型就等于把"数据一定合规"当成前提。
 */
export function readWorkbenchAutoMatch(
  rawData: Record<string, unknown> | null | undefined,
): WorkbenchAutoMatch | null {
  if (!rawData || typeof rawData !== "object") return null;
  const raw = (rawData as Record<string, unknown>)[WORKBENCH_AUTO_MATCH_KEY];
  if (!raw || typeof raw !== "object") return null;
  const note = raw as Record<string, unknown>;
  return {
    project_id: typeof note.project_id === "string" ? note.project_id : null,
    score: typeof note.score === "number" ? note.score : null,
    matched_by: typeof note.matched_by === "string" ? note.matched_by : null,
  };
}

export type MonitorEventListParams = {
  page?: number;
  page_size?: number;
  sector_ids?: number[];
  /** 筛选未映射板块的事件（sector_id IS NULL）。 */
  sector_unmapped?: boolean;
  customer_id?: number;
  project_id?: string;
  street?: string;
  department?: string;
  event_types?: string[];
  /**
   * 要**排除**的事件类型，多选（同级可重复 query list）。
   *
   * 与 `event_types` 是「包含」与「排除」两个维度，同时给出即在 `event_types` 结果里
   * 再去掉这些类型。看板用它把「合同到期提醒」（`renewal`）从主事件流拆出去 ——
   * 它的 `event_date` 是合同的未来到期日，按事件时间倒序会永远排在最前。
   * 后端接口签名见 `routers/monitor.py::list_events`。
   */
  exclude_event_types?: string[];
  confidence?: string;
  /** 仅看已加星事件（§4.7）。 */
  starred?: boolean;
  /** 默认 false（不展示噪音）。开启后才显示，用于排查误命中。 */
  include_noise?: boolean;
  /** 默认 false（不展示已归档）。归档是"我看过了"的主观批注，可显式包含。 */
  include_archived?: boolean;
  date_from?: string;
  date_to?: string;
  collected_from?: string;
  collected_to?: string;
  keyword?: string;
};

// ============================================================
// 事件标记（§4.7）
// ============================================================

/**
 * 事件标记类型。**人的主观批注**，与 `is_noise` 的客观判定严格区分：
 *
 * - `star` 加星：「这条值得重点看」→ 照常展示，可筛「仅已加星」
 * - `archive` 归档：「我看过了 / 不关心」→ 默认不展示，可显式包含
 */
export type EventMarkKind = "star" | "archive";

// ============================================================
// 筛选维度条数（facets，§3.3 侧栏）
// ============================================================

/** 一个筛选维度。`value` 为 null 表示**缺失桶**（未映射板块等）。 */
export type FacetDimension = {
  key: string;
  label: string;
  options: { value: string | null; label: string; count: number; is_missing?: boolean }[];
  max_count: number;
  /** 多值维度：各选项条数之和可能大于总数，界面须给出解释。 */
  multi_valued?: boolean;
  note?: string | null;
};

export type EventFacets = {
  /** 当前筛选下的命中总数（与列表 total 同口径）。 */
  total: number;
  dimensions: FacetDimension[];
  /** 已加星条数（当前筛选之内）。 */
  starred: number;
  /**
   * 仅因归档被隐藏的条数。
   *
   * ⚠️ 它是**空状态判断的依据**（§4.7 约束 4）：全部归档时不得显示「暂无动态」
   * （那会让人以为采集没出数据），而要显示「均已归档」+ 快捷开关。
   */
  archived_matched: number;
};

// ============================================================
// 项目池
// ============================================================

export type ProjectListItem = {
  id: string;
  name: string;
  priority: string;
  sector_id: number | null;
  sector_name: string | null;
  sector_unmapped: boolean;
  is_active: boolean;
  stage: string | null;
  description: string | null;
  event_count: number;
  last_event_date: string | null;
  /**
   * 距最近一条关联事件的日历天数（后端查询时派生，不落库）。
   *
   * `null` = 该项目**从无任何关联事件** —— 没有基准日可算，因此**不判停滞**。
   * 界面不得把 null 显示成「停滞 0 天」或编一个日期出来。
   */
  days_since_last_event: number | null;
  /**
   * 长期无动态：`days_since_last_event >= 60`。这是**观察提示而非错误态**，
   * 视觉上须用中性色，别渲染成告警红。无事件（null）恒为 false。
   */
  is_stagnant: boolean;
  synced_at: string | null;
};

/** 按板块折叠的项目数（ADR-010：板块为唯一分组轴）。 */
export type ProjectSectorGroup = {
  /** `null` 表示「未归类」分组（项目尚未归入板块）。 */
  sector_id: number | null;
  sector_name: string;
  project_count: number;
};

export type ProjectListOut = {
  total: number;
  active_with_events: number;
  /** 扁平项目列表。 */
  items: ProjectListItem[];
  /** 按板块折叠的分组（未归类分组置于最后）。 */
  sectors: ProjectSectorGroup[];
};

/**
 * 批量启停项目的结果。以 `id` 为单位计数。
 *
 * `missing` 里的 id **池内不存在**（已被删除 / 从别处导入的旧 id），后端不报错、
 * 也不中断其余 id —— 界面必须把这条说明出来，否则"我勾了 10 个只改了 8 个"
 * 会像个静默失败。
 */
export type ProjectBatchActiveResult = {
  /** 实际发生了状态变更的条数。 */
  updated: number;
  /** 已是目标状态、无需变更的条数（幂等的一部分，不是错误）。 */
  skipped: number;
  /** 池内不存在的项目 id（去重保序）。 */
  missing: string[];
};

// V0.3 新增：项目详情聚合视图
export type ProjectDetailOut = {
  id: string;
  name: string;
  priority: string;
  sector_id: number | null;
  sector_name: string | null;
  sector_unmapped: boolean;
  stage: string | null;
  description: string | null;
  is_active: boolean;
  aliases: string[] | null;
  geography_anchors: string[] | null;
  entity_anchors: string[] | null;
  event_count: number;
  last_event_date: string | null;
  /** 距最近一条关联事件的日历天数；从无事件时为 null（不判停滞）。 */
  days_since_last_event: number | null;
  /** 长期无动态：`days_since_last_event >= 60`。观察提示，非错误态。 */
  is_stagnant: boolean;
  recent_events: MonitorEventListItem[];
  related_opportunities: {
    id: number;
    title: string;
    stage: string;
    est_amount: number | null;
    customer_name: string | null;
    est_close_date: string | null;
  }[];
  related_contracts: {
    id: number;
    contract_name: string;
    customer_name: string;
    expiry_date: string | null;
    ownership: string;
    amount: string | null;
  }[];
};

// 项目阶段枚举
export const STAGE_LABELS: Record<string, string> = {
  planning: "规划",
  filing: "报建",
  construction: "在建",
  completed: "竣工",
  operation: "运营",
};

// ============================================================
// 项目池 CSV 导入 / 备份（模板、导入两处同列同序）
// ============================================================

/**
 * CSV 列（固定顺序）。模板与导入**两处共用这一份口径** ——
 * 界面上的字段说明必须与它一字不差，否则用户照着填会被后端逐行拒绝。
 */
export const PROJECT_CSV_COLUMNS = [
  "项目名",
  "优先级",
  "板块",
  "阶段",
  "简述",
  "别名",
  "地理锚点",
  "主体锚点",
] as const;

/** 多值列（别名 / 地理锚点 / 主体锚点）在单元格内用 `|` 分隔。 */
export const PROJECT_CSV_MULTI_SEPARATOR = "|";

/** 阶段在 CSV 里用**中文标签**（值域与 `STAGE_LABELS` 一致）。 */
export const PROJECT_CSV_STAGE_LABELS = ["规划", "报建", "在建", "竣工", "运营"] as const;

/**
 * 导入的逐行错误。
 *
 * `row` 是**物理行号**，表头 = 第 1 行（与 Excel / 编辑器显示的行号一致），
 * 所以界面直接写「第 N 行」即可，不要再做偏移。
 */
export type ProjectImportError = {
  row: number;
  name: string;
  reason: string;
};

/**
 * CSV 导入结果。
 *
 * **部分成功是合法结果**（某行失败不影响其余行、不整批回滚），所以四个计数
 * 必须分开展示，不能只给一个「成功 / 失败」。
 */
export type ProjectImportResult = {
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  errors: ProjectImportError[];
  /** 新建 / 更新后同步回填了板块归属的历史事件条数。 */
  backfilled_events: number;
};

/**
 * JSON 备份里的单个项目。
 *
 * 与 CSV 不同，这里**保留项目 `id`** —— 备份要能原样恢复，`id` 是恢复时
 * 对齐历史事件 `project_id` 外键的唯一依据。
 */
export type ProjectBackupItem = {
  id: string;
  name: string;
  priority: string;
  sector: string | null;
  stage: string | null;
  description: string | null;
  aliases: string[];
  geography_anchors: string[];
  entity_anchors: string[];
};

/** JSON 备份体：项目池 + 区域设置。恢复时**整体覆盖**当前池子。 */
export type ProjectBackup = {
  region: { name: string; streets: string[] | null };
  projects: ProjectBackupItem[];
};

/** 恢复结果。备份清单中**没有**的项目被停用（不删除，历史事件外键仍指向它们）。 */
export type ProjectRestoreResult = {
  created: number;
  updated: number;
  deactivated: number;
  backfilled_events: number;
};

// ============================================================
// 采集状态
// ============================================================

export type IngestRunOut = {
  id: number;
  slot: string;
  trigger: string;
  started_at: string;
  finished_at: string | null;
  duration_seconds: number | null;
  status: string;
  /** 批次级超时（由后端巡检标记）。用于区分"批次超时挂起"与"来源请求超时"，
   *  前者耗时失真不可信（见 m4-monitor §3.5 B10）。 */
  is_timeout: boolean;
  source_counts: Record<string, number> | null;
  merged_count: number | null;
  strong_hits: number | null;
  candidate_hits: number | null;
  noise_blocked: number | null;
  source_count: number | null;
  event_count: number | null;
  failed_sources: Record<string, unknown>[] | null;
  error_msg: string | null;
};

export type SourceCoverageItem = {
  source: string;
  source_group: string | null;
  last_collected_at: string | null;
  event_count: number;
  /** ok / failed / no_data。`no_data` 含「成功但 0 条」与「被静默跳过」两种，
   *  当前契约无法区分（见后端 `SourceCoverageItem` 文档）。 */
  status: string;
  error_msg: string | null;
};

export type QualityTrendPoint = {
  day: string;
  strong_hits: number;
  candidate_hits: number;
  noise_blocked: number;
};

export type IngestStatusOut = {
  freshness: MonitorFreshness;
  consecutive_failures: number;
  running: IngestRunOut | null;
  sources: SourceCoverageItem[];
  runs: IngestRunOut[];
  runs_total: number;
  trend: QualityTrendPoint[];
};

// ============================================================
// 手动采集
// ============================================================

export type PipelineRunAccepted = {
  /** 预创建的批次 id。前端拿它轮询 `pipeline/status/{run_id}`。 */
  run_id: number;
  slot: string;
  status: string;
  message: string;
};

export type PipelineStatusOut = {
  run_id: number;
  status: string;
  started_at: string;
  finished_at: string | null;
  event_count: number | null;
  error_msg: string | null;
  is_terminal: boolean;
  message: string;
};

// ============================================================
// 写操作（本模块的写入：事件关联修正 + 转商机 + 项目池自身编辑）
//
// 事件侧的三个写入字段是 **客户 / 项目 / 板块** 的关联修正；靠 `null` 表示"解除"。
// 事件正文（标题、摘要、日期、来源…）永远不在这里 —— 那是采集层的产出。
// ============================================================

export type LinkCustomerInput = {
  /** 传 null 表示解除关联（误关联要能改回来）。 */
  customer_id: number | null;
};

export type ToOpportunityInput = {
  customer_id: number;
  /** 留空取事件标题；超长由后端截断到 100 字。 */
  title?: string;
  stage?: OpportunityStage;
  est_amount?: number | null;
  actual_amount?: number | null;
  est_close_date?: string | null;
  next_action?: string | null;
  next_action_date?: string | null;
  owner_manager_id?: number | null;
  force?: boolean;
};

export type ToOpportunityResult = {
  opportunity_id: number;
  title: string;
  stage: string;
  /** true = 本次新建；false = 该信号已转过，直接跳转既有商机（不重复创建）。 */
  created: boolean;
  message: string;
  duplicate_warning: string | null;
};

// ============================================================
// API
// ============================================================

export const monitorApi = {
  /** 看板主页一次取全：新鲜度 + 统计卡片 + 最近批次口径 + 可选 LLM 短摘要。 */
  latest: () => api.get<MonitorSummary>("/monitor/latest"),

  events: (params: MonitorEventListParams = {}) =>
    api.get<Page<MonitorEventListItem>>(`/monitor/events${buildQuery({ ...params })}`),

  /**
   * 侧栏筛选选项的条数（§3.3）。入参与 `events` **保持一致** ——
   * 侧栏显示的数字必须就是点下去会得到的条数，两处参数集不同就会出现
   * 「侧栏说 12 条、列表只有 9 条」。
   */
  eventFacets: (params: MonitorEventListParams = {}) =>
    api.get<EventFacets>(`/monitor/events/facets${buildQuery({ ...params })}`),

  event: (id: number) => api.get<MonitorEventDetail>(`/monitor/events/${id}`),

  projects: () => api.get<ProjectListOut>("/monitor/projects"),

  status: (params: { page?: number; page_size?: number } = {}) =>
    api.get<IngestStatusOut>(`/monitor/status${buildQuery({ ...params })}`),

  /** 补关联客户（§4.6）—— 事件表上允许工作台写入的三个字段之一（客户 / 项目 / 板块）。 */
  linkCustomer: (id: number, input: LinkCustomerInput) =>
    api.post<MonitorEventDetail>(`/monitor/events/${id}/link-customer`, input),

  /**
   * 人工关联项目（对采集匹配结果的人工修正）。返回**更新后的**事件详情。
   *
   * 传 `projectId: null` = 解除项目关联，并**连同继承来的板块一起清掉**（回到「未归类」）；
   * 设为某项目 = 事件板块由该项目继承。项目不存在 → 404。
   */
  linkProject: (id: number, projectId: string | null) =>
    api.post<MonitorEventDetail>(`/monitor/events/${id}/link-project`, { project_id: projectId }),

  /**
   * 人工直接标注板块（给「没有项目、但要归板块」的事件）。返回更新后的事件详情。
   *
   * ⚠️ **事件已关联项目时后端返回 409**（板块由项目继承，直接标注会被项目板块回填覆盖）。
   * 界面必须在入口处就置灰并说明，不能靠点了再看报错。
   */
  linkSector: (id: number, sectorId: number | null) =>
    api.post<MonitorEventDetail>(`/monitor/events/${id}/link-sector`, { sector_id: sectorId }),

  /** 信号转商机（§4.3）。已转过时返回既有商机，`created=false`。 */
  toOpportunity: (id: number, input: ToOpportunityInput) =>
    api.post<ToOpportunityResult>(`/monitor/events/${id}/to-opportunity`, input),

  /** 手动采集（异步）。返回预创建的 `run_id`，用 `pipelineStatus` 轮询。 */
  runPipeline: (input: { slot?: string; note?: string } = {}) =>
    api.post<PipelineRunAccepted>("/monitor/pipeline/run", input),

  /** 加星 / 归档（§4.7）。幂等：重复标记不产生第二条记录。 */
  addMark: (id: number, input: { kind: EventMarkKind; note?: string }) =>
    api.post<MonitorEventDetail>(`/monitor/events/${id}/mark`, input),

  /** 取消标记（§4.7）。取消 = 删掉标记行，历史由审计日志留存。 */
  removeMark: (id: number, kind: EventMarkKind) =>
    api.delete<MonitorEventDetail>(`/monitor/events/${id}/mark/${kind}`),

  pipelineStatus: (runId: number) =>
    api.get<PipelineStatusOut>(`/monitor/pipeline/status/${runId}`),

  /**
   * 采集契约的完整规范（ADR-008）。
   *
   * 看板空状态的全部引导内容都从这里取，**前端不硬编码任何契约内容** ——
   * 硬编码的契约说明会静默过期（加了个字段、文案没跟上，没人会报错，
   * 直到有人照着写采集器才发现对不上）。
   */
  contract: () => api.get<IngestContract>("/monitor/contract"),

  // ---------- V0.3 项目池编辑器 ----------

  projectDetail: (id: string) => api.get<ProjectDetailOut>(`/monitor/projects/${encodeURIComponent(id)}`),

  createProject: (input: { id?: string; name: string; priority: string; sector?: string; stage?: string; description?: string; aliases?: string[]; geography_anchors?: string[]; entity_anchors?: string[] }) =>
    api.post<ProjectDetailOut>("/monitor/projects", input),

  updateProject: (id: string, input: { name: string; priority: string; sector?: string; stage?: string; description?: string; aliases?: string[]; geography_anchors?: string[]; entity_anchors?: string[] }) =>
    api.put<ProjectDetailOut>(`/monitor/projects/${encodeURIComponent(id)}`, input),

  toggleProjectActive: (id: string) =>
    api.post<{ id: string; is_active: boolean }>(`/monitor/projects/${encodeURIComponent(id)}/toggle-active`),

  /**
   * 批量启用 / 停用项目（幂等，一次操作写一条审计）。
   *
   * 这是「批量停用只能改库」那条绕过路径的正式入口。**停用 ≠ 删除**：
   * 历史事件的 `project_id` 外键仍指向它们，只是默认不再列在「在用」里。
   * `ids` 为空会被后端以 422 拒绝（批量接口的前置条件，不是可选项）。
   */
  batchSetProjectActive: (ids: string[], isActive: boolean) =>
    api.post<ProjectBatchActiveResult>("/monitor/projects/batch-active", {
      ids,
      is_active: isActive,
    }),

  /**
   * CSV 导入项目池（multipart，字段名 `file` 以后端 `File(...)` 为准）。
   * 逐行幂等 upsert，业务键 = 项目名；`errors` 里的行号是**物理行号**（表头=1）。
   */
  importProjects: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return api.upload<ProjectImportResult>("/monitor/projects/import", form);
  },

  getRegion: () => api.get<{ name: string; streets: string[] | null }>("/monitor/region"),

  updateRegion: (input: { name: string; streets?: string[] }) =>
    api.put<{ name: string; streets: string[] | null }>("/monitor/region", input),

  // ---------- 备份 / 迁移（JSON，次级通道） ----------

  /** JSON 备份（项目池 + 区域设置）。文件名带日期，便于留档。 */
  backupProjects: () =>
    api.download("/monitor/projects/backup", `projects-backup-${new Date().toISOString().slice(0, 10)}.json`),

  /** 从 JSON 备份**全量恢复**（覆盖式替换；清单外的项目被停用）。界面必须二次确认。 */
  restoreProjects: (payload: ProjectBackup) =>
    api.post<ProjectRestoreResult>("/monitor/projects/restore", payload),

  /** 下载导入模板（CSV，UTF-8 BOM，表头 + 1 行示例）。直接触发浏览器下载。 */
  getProjectTemplate: () => api.download("/monitor/projects/template", "projects-template.csv"),
};

// ============================================================
// 取全：把「翻页拉完」收敛到一处
// ============================================================

/**
 * 单次请求的页大小上限。
 *
 * 后端 `GET /api/monitor/events` 的 `page_size` 上限就是 100（`routers/monitor.py`），
 * 传更大的值不会多取，所以「取全」直接按 100 一页地取。
 */
export const MONITOR_PAGE_MAX = 100;

/**
 * 一次「取全」的条数上限。
 *
 * 取全是为了让**单流**在本地翻页（部署在 Cloudflare 隧道后，一次请求 1.3–2s，
 * 「翻页即请求」代价太大）。但取全不能没有止境 —— 上限保证最坏情况下也就
 * `MONITOR_FETCH_CAP / MONITOR_PAGE_MAX` 次请求。触达上限时调用方**必须如实提示**，
 * 不得静默截断（见 `fetchAllEvents` 的 `truncated`）。
 */
export const MONITOR_FETCH_CAP = 1000;

export type AllEventsResult = {
  /**
   * 按接口顺序拼好的条目。触达上限时是**前 cap 条**（不是全部），
   * 顺序与单次请求一致（页 1 → 页 2 → …），**不重排**。
   */
  items: MonitorEventListItem[];
  /**
   * 服务端报的**真实**命中总数，不受 `cap` 影响。
   * 提示里要用它同时说清「只加载了多少」与「共多少」。
   */
  total: number;
  /** 触达上限：`items.length < total`。调用方据此提示，不能假装拿全了。 */
  truncated: boolean;
};

/**
 * 把一个筛选条件下的结果**取全**（自己翻页，调用方不必手写循环）。
 *
 * 为什么要这么干：看板部署在 Cloudflare 隧道后面，每次请求 1.3–2s。若沿用
 * 「翻页即请求」，用户点一次翻页都要等两秒。这里一次取全，**单流在本地切片翻页**
 * —— 翻页零请求、零等待，且**筛选条计数与列表天然同源**，
 * 不再是「本页 N / 共 M」两个口径拼一句。
 *
 * 两段式请求：先取第 1 页拿到 `total`，其余页（2…n）**并行**取 —— 比串行少几轮
 * 往返，又不在还不知道总数时盲目多发请求。`items` 按页序拼接，与单次请求的顺序一致。
 */
export async function fetchAllEvents(
  params: MonitorEventListParams = {},
  cap: number = MONITOR_FETCH_CAP,
): Promise<AllEventsResult> {
  const pageSize = MONITOR_PAGE_MAX;
  const limit = Math.max(1, Math.floor(cap));
  const first = await monitorApi.events({ ...params, page: 1, page_size: pageSize });
  const total = first.total;
  // 要取多少条：不超过总数、也不超过上限
  const target = Math.min(total, limit);
  if (first.items.length >= target) {
    return { items: first.items.slice(0, target), total, truncated: total > target };
  }
  const pageCount = Math.ceil(target / pageSize);
  const restPages = Array.from({ length: pageCount - 1 }, (_, index) => index + 2);
  const rest = await Promise.all(
    restPages.map((page) => monitorApi.events({ ...params, page, page_size: pageSize })),
  );
  const items = [first.items, ...rest.map((page) => page.items)].flat().slice(0, target);
  return { items, total, truncated: total > items.length };
}

// ============================================================
// 采集契约自描述（ADR-008）
// ============================================================

/** 一个字段的规范。**由后端从 Pydantic 模型生成**，不会与实现漂移。 */
export type ContractField = {
  name: string;
  required: boolean;
  type: string;
  max_length: number | null;
  min_length: number | null;
  description: string | null;
  /** 谁负责算这个字段（`采集侧` / `采集侧（匹配的产物）`）。 */
  owner: string;
  /** 业务注解：坑在哪、为什么这么设计。 */
  note: string | null;
};

export type ContractEnum = {
  /**
   * 取值列表。**`null` 表示工作台不预设** —— 取值由采集侧决定
   * （如 `street_scope` 按哪种街道划分，取决于那片区域怎么划）。
   */
  values: string[] | null;
  /** `values` 为 null 时置 true，表示这是自由文本字段。 */
  free_text?: boolean;
  /** 未知值降级到哪个取值；`null` 表示不降级（原样保留）。 */
  degrade_to: string | null;
  note: string;
};

export type IngestContract = {
  contract_version: string;
  supported_major: number;
  summary: string;
  endpoints: { step: string; method: string; path: string; purpose: string; returns: string }[];
  models: Record<string, ContractField[]>;
  enums: Record<string, ContractEnum>;
  computed_by_workbench: { field: string; note: string }[];
  flow: string[];
  disciplines: { title: string; detail: string }[];
  example_events: Record<string, unknown>;
  /**
   * **可直接复制给 Agent 的提示词（一段通用）**。地址已由后端按部署配置注入。
   *
   * 它只讲清交付契约，并把「采集什么」交还给对话 —— 第一步就是「先跟用户确认」。
   * 工作台无权预设采集范围。覆盖两种起点：从零实现 / 已有数据按契约改造。
   */
  agent_prompt: string;
  docs: Record<string, string>;
};
