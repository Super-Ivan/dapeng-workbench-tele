/**
 * 展示层格式化。**唯一来源** —— 日期、状态标签、天数文案都从这里取。
 *
 * 为什么强调唯一：同一件事（比如"超期 3 天"）在不同页面写法不一致，
 * 是内部工具最常见的观感问题，也是用户最先察觉的"不像一个产品"。
 */

const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/**
 * 今天（本地时区）。
 *
 * **不要**用 `new Date().toISOString().slice(0, 10)` —— 那是 UTC 日期，
 * 在东八区的傍晚到午夜之间会比本地日期早一天，导致日期选择器的 `max`
 * 把"今天"误判成未来，用户选不了当天。
 */
export function todayISO(): string {
  const now = new Date();
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function parseISODate(value: string): Date {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(year, (month ?? 1) - 1, day ?? 1);
}

/**
 * 在某个本地日期上加/减天数，返回 `YYYY-MM-DD`。
 *
 * 只接受 ISO 日期串而不是 `Date`，是为了让调用方不可能把 UTC 时间混进来 ——
 * 这个函数唯一的用途就是构造「本周待跟进」这类窗口的边界。
 */
export function addDaysISO(value: string, days: number): string {
  const date = parseISODate(value.slice(0, 10));
  date.setDate(date.getDate() + days);
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** `2026-09-13` → `2026-09-13`；空值返回占位符。 */
export function formatDate(value: string | null | undefined, placeholder = "—"): string {
  if (!value) return placeholder;
  return value.slice(0, 10);
}

/** `2026-09-13` → `09-13`。用在空间紧张的列表列里。 */
export function formatDateShort(value: string | null | undefined, placeholder = "—"): string {
  if (!value) return placeholder;
  return value.slice(5, 10);
}

/**
 * 单日期的**统一写法**：与今天同年只写 `MM-DD`，跨年才写全 `YYYY-MM-DD`。
 *
 * 两边的理由都是实的：
 * - 处处写全年，在这一页只是噪声 —— 这里的动态几乎都是最近发生的事；
 * - 但**年份该出现时必须出现**：一个 12 月的日期在次年 1 月读，不写年份就是歧义。
 *
 * 判据是"与今天同年"，不是"与某个固定年份同年"，所以它自己会随时间走：
 * 十月里显示 `10-12`，次年一月里同一行会显示 `2025-12-30`。
 */
export function formatDateSmart(value: string | null | undefined, placeholder = "—"): string {
  if (!value) return placeholder;
  const iso = value.slice(0, 10);
  return iso.slice(0, 4) === todayISO().slice(0, 4) ? iso.slice(5, 10) : iso;
}

/**
 * 日期区间的统一写法：同年（且是今年）→ `10-11–10-13`，其余 → 两端都写全 `2025-12-30–2026-01-02`。
 *
 * **半写年份是最要避免的形态**（`2025-12-30–01-02`）：读者无法判断右端是同年还是次年。
 * 所以要么两端都不写、要么两端都写 —— 这是一条硬规则，不是风格偏好。
 * 连接符固定用短横 `–`（与列表里日期的连接符视觉一致，不用波浪号）。
 */
export function formatDateRange(from: string | null | undefined, to: string | null | undefined): string {
  const start = (from ?? "").slice(0, 10);
  const end = (to ?? "").slice(0, 10);
  if (!start && !end) return "—";
  if (!start) return formatDateSmart(end);
  if (!end) return formatDateSmart(start);
  if (start === end) return formatDateSmart(start);
  const sameYear = start.slice(0, 4) === end.slice(0, 4);
  return sameYear ? `${formatDateSmart(start)}–${formatDateSmart(end)}` : `${start}–${end}`;
}

/** `2026-09-13` → `2026-09-13 周五`。首页标题用。 */
export function formatDateWithWeekday(value: string | null | undefined): string {
  if (!value) return "";
  const date = parseISODate(value.slice(0, 10));
  return `${value.slice(0, 10)} 周${WEEKDAYS[date.getDay()]}`;
}

export function formatDateTime(value: string | null | undefined, placeholder = "—"): string {
  if (!value) return placeholder;
  return value.slice(0, 16).replace("T", " ");
}

// ============================================================
// 枚举标签（与公共定义 §3 一一对应）
// ============================================================

/** 联系状态 —— **观察口径**，中性标签。界面上不得用「超期」描述它。 */
export const CONTACT_STATUS_LABEL: Record<string, string> = {
  active: "活跃",
  to_contact: "待联系",
  long_absent: "长期未联系",
};

export const PRIORITY_LABEL: Record<string, string> = {
  high: "高",
  medium: "中",
  low: "低",
};

export const FOLLOW_UP_STATUS_LABEL: Record<string, string> = {
  pending: "待跟进",
  in_progress: "进行中",
  completed: "已完成",
  closed: "已关闭",
};

export const KEY_CUSTOMER_SOURCE_LABEL: Record<string, string> = {
  crm: "CRM 认定",
  local: "本地标记",
  both: "CRM + 本地",
};

export function labelOf(map: Record<string, string>, value: string | null | undefined): string {
  if (!value) return "—";
  return map[value] ?? value;
}

// ============================================================
// 商机阶段
// ============================================================

/**
 * 阶段标签（6 个）。
 *
 * 相比旧版 9 阶段，合并关系为：**proposal + requirement → requirement（需求和报价）**、
 * **contract + sign → sign（签约录单）**、**done + implement → implement（交付实施）**；
 * `lost` 文案改为「丢单和归档」，仍是终态。
 */
export const OPPORTUNITY_STAGE_LABEL: Record<string, string> = {
  lead: "线索发现",
  contact: "初步接触",
  requirement: "需求和报价",
  sign: "签约录单",
  implement: "交付实施",
  lost: "丢单和归档",
};

/**
 * 阶段线性序号 —— **必须与后端 `services/opportunity.py::STAGE_INDEX` 保持一致**。
 *
 * `lost` 排在最后（= 5），这样一个序号就同时覆盖四种情形：
 * 允许跨级（lead→requirement 是前进）、标丢单（sign→lost 是前进，只需选填原因）、
 * 已成交内部正常推进（sign→implement 是前进）、误标丢单恢复（lost→lead 是回退）。
 * 若把终态统一当特例，「签约→交付」会被误判成回退、逼用户写备注。
 *
 * 前端需要这份序号只为一件事：**在提交前把「回退」判断出来**，
 * 从而提前把确认按钮置灰（PRD §4.2），而不是等后端返回 400 再报错 ——
 * 那会把一个可预防的校验变成一次用户挫败。真正的裁决权仍在后端。
 */
const STAGE_INDEX: Record<string, number> = {
  lead: 0,
  contact: 1,
  requirement: 2,
  sign: 3,
  implement: 4,
  lost: 5,
};

/**
 * 在途阶段（线索发现 ~ 需求和报价，即「签约录单」之前的三个阶段）。
 *
 * 注意：看板**恒渲染全 6 阶段列**，本常量只表达「默认 `scope=in_progress`
 * 时哪些阶段里会有卡片」，不再等于列的数量。成交（sign / implement）与
 * 终态 lost 都不属于在途。
 */
export const IN_PROGRESS_STAGES = [
  "lead",
  "contact",
  "requirement",
] as const satisfies readonly string[];

/** 「推进 →」的链路。**不含 `lost`** —— 「下一步」不是丢单。 */
const FORWARD_FLOW = [
  "lead",
  "contact",
  "requirement",
  "sign",
  "implement",
] as const;

/** 详情页阶段进度条的 6 格顺序：先走完全流程，最后才是「丢单和归档」这一终态。 */
export const STAGE_PROGRESS_ORDER = [...FORWARD_FLOW, "lost"] as const;

/**
 * 目标阶段是否相对当前阶段**回退**。回退要求必填备注（PRD §2.3）。
 *
 * 与后端同判定：先排除「原地不动」，再比序号。
 */
export function isStageRollback(fromStage: string, toStage: string): boolean {
  if (fromStage === toStage) return false;
  const from = STAGE_INDEX[fromStage];
  const to = STAGE_INDEX[toStage];
  if (from === undefined || to === undefined) return false;
  return to < from;
}

/**
 * 「推进 →」的目标阶段。`implement` 已到链路终点，返回 null（此时不渲染推进按钮）。
 */
export function nextStageOf(stage: string): string | null {
  const index = FORWARD_FLOW.indexOf(stage as (typeof FORWARD_FLOW)[number]);
  if (index < 0 || index === FORWARD_FLOW.length - 1) return null;
  return FORWARD_FLOW[index + 1];
}

/** 是否属于「已成交」（签约录单 / 交付实施）。阶段徽章用它把「成交 / 在途 / 已丢单」分成三档色。 */
export function isWonStage(stage: string): boolean {
  return stage === "sign" || stage === "implement";
}


// ============================================================
// 片区动态（M4）
// ============================================================

/** 事件类型 10 类（m4 §2.2，V2.0 新增 renewal）。**类别只有两档，不可界面修改。** */
export const EVENT_TYPE_LABEL: Record<string, string> = {
  intent: "采购意向",
  procurement: "采购公告",
  result: "结果公告",
  budget: "预算资金",
  signing: "签约揭牌",
  construction: "开工建设",
  renewal: "合同到期提醒",
  policy: "政策发布",
  enterprise: "企业动态",
  other: "其他动态",
};

/**
 * 机会类事件类型（与后端 `enums.OPPORTUNITY_EVENT_TYPES` 一致）。
 *
 * 前端需要这份名单只为一件事：**给卡片上色**（机会类用醒目色、背景类用中性色）。
 * `other` 同时出现在这里（用于分色）与后端降级目标（未知类型的归宿）两处，
 * 语义不同，不要合并。
 */
const OPPORTUNITY_EVENT_TYPES = new Set([
  "intent",
  "procurement",
  "result",
  "budget",
  "signing",
  "construction",
  "renewal",
]);

export function isOpportunityEventType(eventType: string): boolean {
  return OPPORTUNITY_EVENT_TYPES.has(eventType);
}

export const CONFIDENCE_LABEL: Record<string, string> = {
  strong: "强命中",
  candidate: "待核验",
  none: "未匹配",
};

export const INGEST_STATUS_LABEL: Record<string, string> = {
  running: "采集中",
  success: "成功",
  partial: "部分成功",
  failed: "失败",
};

/**
 * 采集**时段**（`slot`）标签 —— 注意是 slot 语义，不是 trigger 语义。
 *
 * 取值来源（后端 `enums.IngestSlot` + 工作台内部写入）：
 * - `morning` / `noon` / `evening` / `ad_hoc`：契约里采集器上报的时段枚举；
 * - `renewal`：**工作台内部**的合同到期扫描批次（`services/renewal_scan.py`
 *   的 `RENEWAL_SCAN_SLOT`），不走采集器校验，但确实会出现在批次历史里 ——
 *   缺了它就会露出英文原文，所以必须在这里补上中文标签。
 *
 * `ad_hoc` 译作「手动」是 slot 的原义（枚举注释即「手动采集」）；批次触发方式另由
 * `trigger` 列表达，两列取同一批手动批次时出现相同的「手动」是**概念本身的重叠**，
 * 不是显示 bug —— 如实呈现，不臆造区别。
 */
export const INGEST_SLOT_LABEL: Record<string, string> = {
  morning: "早报",
  noon: "午报",
  evening: "晚报",
  ad_hoc: "手动",
  renewal: "续约扫描",
};

export const INGEST_TRIGGER_LABEL: Record<string, string> = {
  scheduled: "定时",
  manual: "手动",
  agent: "Agent",
};

export const SOURCE_GROUP_LABEL: Record<string, string> = {
  official: "官方动态",
  procurement: "采购动态",
  intent: "采购意向",
  exchange: "某交易平台",
  search: "搜索补充",
  // 契约 1.4 保留值（ADR-009）：仅工作台 scheduler 自产事件（M6 到期提醒等）使用，
  // 采集器提交被拒；用于区分「内部推导」与「外部情报」
  internal: "工作台内部",
};

/**
 * 来源覆盖表的状态。
 *
 * `no_data` 的文案刻意写得含糊一点（「无数据」而非「未采集」）：当前契约里
 * 「成功但产出 0 条」与「被静默跳过」在数据上无法区分，界面不该替采集层下结论。
 */
export const SOURCE_STATUS_LABEL: Record<string, string> = {
  ok: "有产出",
  failed: "失败",
  no_data: "无数据",
};

/** 新鲜度横幅状态 → 视觉分档。`fresh` 不渲染横幅，故不在此表内。 */
export const FRESHNESS_TONE: Record<
  string,
  { container: string; title: string; label: string }
> = {
  stale: {
    container: "border-destructive/30 bg-destructive/5",
    title: "text-destructive",
    label: "采集异常",
  },
  warning: {
    container: "border-amber-300 bg-amber-50/60",
    title: "text-amber-700",
    label: "采集延迟",
  },
  unknown: {
    container: "border-destructive/30 bg-destructive/5",
    title: "text-destructive",
    label: "尚无采集记录",
  },
};

/** 耗时秒数 → 人读文案。null（批次未结束）显式区分于 0 秒。 */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${seconds.toFixed(1)} 秒`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.round(seconds % 60);
  return `${minutes} 分 ${rest} 秒`;
}


// ============================================================
// 积分跟进（M5）
// ============================================================

/** 周界规则说明。取值与后端 `enums.PeriodRule` 一致。 */
export const PERIOD_RULE_LABEL: Record<string, string> = {
  standard: "上周五 ~ 本周四",
  n_standard: "上周四 ~ 本周三",
};

export const DATA_SOURCE_LABEL: Record<string, string> = {
  CDAP: "CDAP-政企百团大战积分看板",
  DATADIY: "DATADIY 清单",
};

export const CALIBER_LABEL: Record<string, string> = {
  huaxiao: "按划小",
  lanzhuang: "按揽装",
};

/**
 * 取数路径提示（m5 §2.1）。
 *
 * **口径不同不可混算**，所以双基发展积分必须显示为 CDAP（按划小），
 * 其余 8 项显示 DATADIY（按揽装）。这条提示必须常驻录入页，
 * 否则用户会拿错系统的数字来填。
 */
export function dataPathText(dataSource?: string | null, caliber?: string | null): string {
  if (!dataSource) return "—";
  const source = labelOf(DATA_SOURCE_LABEL, dataSource);
  const caliberLabel = caliber ? labelOf(CALIBER_LABEL, caliber) : "";
  return caliberLabel ? `${source}（${caliberLabel}）` : source;
}

/** 得分展示：固定 2 位小数。积分是要跟人对账的数字，精度不一致会引发质疑。 */
export function formatScore(value: number | null | undefined, placeholder = "—"): string {
  if (value === null || value === undefined) return placeholder;
  return value.toFixed(2);
}

/** 周进度 → 百分比文案。null（目标值未设置）显式区分于 0%。 */
export function formatProgress(progress: number | null | undefined): string {
  if (progress === null || progress === undefined) return "—";
  return `${(progress * 100).toFixed(1)}%`;
}

/**
 * 排名变化文案与方向。
 *
 * 名次数字**越小越好**，所以：
 * - `rank_change > 0`（数字变大）→ 退步；
 * - `rank_change < 0`（数字变小）→ 进步。
 * 这个方向很容易写反，改这里前先确认 §2.7 的定义。
 */
export function rankChangeInfo(trend: {
  rank_change: number | null;
  is_new: boolean;
  current_rank: number | null;
  last_week_rank: number | null;
}): { text: string; tone: "up" | "down" | "flat" | "new" } {
  if (trend.is_new) return { text: "新增", tone: "new" };
  if (trend.rank_change === null) return { text: "—", tone: "flat" };
  if (trend.rank_change === 0) return { text: "持平", tone: "flat" };
  if (trend.rank_change < 0) return { text: `↑ ${Math.abs(trend.rank_change)}`, tone: "up" };
  return { text: `↓ ${trend.rank_change}`, tone: "down" };
}

/** PK 赛周标签 → 展示文案：`2026-W36（08-28 ~ 09-03）`。 */
export function formatWeekRange(
  weekLabel: string,
  periodStart: string | null | undefined,
  periodEnd: string | null | undefined,
): string {
  if (!periodStart || !periodEnd) return weekLabel;
  return `${weekLabel}（${periodStart.slice(5)} ~ ${periodEnd.slice(5)}）`;
}


// ============================================================
// 天数文案
// ============================================================

/**
 * 提醒卡片的天数文案。`days_offset` 负数 = 超期天数，0 = 今天，正数 = 还剩几天。
 */
export function dueOffsetText(daysOffset: number): string {
  if (daysOffset < 0) return `已超期 ${Math.abs(daysOffset)} 天`;
  if (daysOffset === 0) return "今天到期";
  if (daysOffset === 1) return "明天到期";
  return `还剩 ${daysOffset} 天`;
}

/**
 * 距最近走访天数。
 *
 * 两个刻意的区分（m2b §2.5 文案红线）：
 * - 「未曾走访」用于没有任何走访记录、天数由建档日期推得的客户；
 * - 「超期」只由调用方在 `visitOverdue` 为真时使用，本函数不产生这两个字。
 */
export function daysSinceVisitText(days: number | null, visitCount = 1): string {
  if (days === null) return "—";
  if (visitCount === 0) return `建档 ${days} 天`;
  return `${days} 天`;
}
