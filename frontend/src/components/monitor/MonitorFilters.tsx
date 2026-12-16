import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Search, SlidersHorizontal } from "lucide-react";
import type { ReactNode } from "react";
import { useState } from "react";

import { monitorApi, type MonitorEventListParams } from "@/api/monitor";
import {
  ActiveFilterBar,
  DimensionChipGroup,
  toSidebarDimensions,
  type FilterSelection,
  type SidebarDimension,
} from "@/components/common/filter-shared";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { CONFIDENCE_LABEL, EVENT_TYPE_LABEL, formatDateRange, formatDateSmart } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 片区动态的筛选条件。
 *
 * 抽成一个共享对象而不是每页各存几个 `useState`：看板与事件列表的筛选语义完全相同，
 * 各写一遍必然出现"看板支持高价值开关、列表忘了加"这类不一致。
 */
export type MonitorFilterState = {
  /** 板块多选。**维度筛选**（`sector`）。 */
  sectorIds: number[];
  /** 筛选未映射板块（sector_id IS NULL）。与 sectorIds 可并存。 */
  sectorUnmapped: boolean;
  /** 事件类型多选。**维度筛选**（`event_type`）。 */
  eventTypes: string[];
  street: string;
  /** 仅看已关注（§4.7，V2.0 文案由「加星」改为「关注」，后端字段仍为 starred）。 */
  starred: boolean;
  /** 包含已归档（§4.7）。默认关闭 —— 归档的语义就是"默认不展示"。 */
  includeArchived: boolean;
  includeNoise: boolean;
  dateFrom: string;
  dateTo: string;
  collectedFrom: string;
  collectedTo: string;
  projectId: string;
  department: string;
  confidence: string;
  keyword: string;
};

export const EMPTY_MONITOR_FILTERS: MonitorFilterState = {
  sectorIds: [],
  sectorUnmapped: false,
  eventTypes: [],
  street: "",
  starred: false,
  includeArchived: false,
  includeNoise: false,
  dateFrom: "",
  dateTo: "",
  collectedFrom: "",
  collectedTo: "",
  projectId: "",
  department: "",
  confidence: "",
  keyword: "",
};

/**
 * 快捷视图的**意图标记**，随 `onChange` 上报给页面。
 *
 * 为什么需要它：默认视图（近三天）的区间要等 `/monitor/latest` 返回、拿到最近采集日
 * 才算得出来。若只凭日期字符串判断，就无法区分"用户主动清空了区间"与"默认区间还没注入"
 * —— 默认区间返回时会把用户的选择悄悄覆盖回去。用**意图**而不是**值**来区分这两者。
 *
 * - `true`  → 用户选了一个**非默认**视图（全部 / 已关注 / 自定义区间）；
 * - `false` → 用户回到**默认视图**（近三天），区间交还给默认值派生；
 * - 不传    → 与视图无关的改动（关键词、板块…），不影响默认区间的注入。
 */
export type ViewIntent = { viewIntent?: boolean };

/** 三个快捷项的 key。三选一，互斥。 */
export type QuickTabKey = "recent3" | "star" | "all";

/** 维度 → 筛选状态。两个维度与状态字段的对应关系只在这里写一次。 */
function mergeSelection(
  current: MonitorFilterState,
  key: string,
  values: string[],
): MonitorFilterState {
  if (key === "sector") {
    // 板块选项值是字符串（它要进 React key），接口要数字。
    // __missing__ 哨兵不在 sectorIds 里 —— 它走独立的 sectorUnmapped 开关。
    const sectorIds = values
      .filter((v) => v !== "__missing__")
      .map(Number)
      .filter((id) => Number.isFinite(id));
    const sectorUnmapped = values.includes("__missing__");
    return { ...current, sectorIds, sectorUnmapped };
  }
  if (key === "event_type") {
    return { ...current, eventTypes: values };
  }
  return current;
}

function selectionOf(value: MonitorFilterState): FilterSelection {
  const sectorValues = value.sectorIds.map(String);
  if (value.sectorUnmapped) sectorValues.push("__missing__");
  return {
    sector: sectorValues,
    event_type: value.eventTypes,
  };
}

const SIDEBAR_ALL_LABELS: Record<string, string> = {
  sector: "全部板块",
  event_type: "全部事件类型",
};

/**
 * 筛选状态 → 事件列表接口入参。
 *
 * 集中一处转换，避免两个页面各拼一遍导致"看板筛了街道、列表漏了"。
 * 空值一律转成 `undefined`（不发送）：`buildQuery` 会丢掉 undefined，
 * 而后端的 `Query(default=None)` 才表示"未筛选"——发一个空串会变成
 * 「关键词为空」这种永远匹配不到的条件。
 */
export function toEventListParams(
  value: MonitorFilterState,
  page: number,
  pageSize: number,
): MonitorEventListParams {
  return {
    page,
    page_size: pageSize,
    sector_ids: value.sectorIds.length ? value.sectorIds : undefined,
    sector_unmapped: value.sectorUnmapped || undefined,
    event_types: value.eventTypes.length ? value.eventTypes : undefined,
    street: value.street || undefined,
    starred: value.starred || undefined,
    include_archived: value.includeArchived || undefined,
    include_noise: value.includeNoise || undefined,
    date_from: value.dateFrom || undefined,
    date_to: value.dateTo || undefined,
    collected_from: value.collectedFrom || undefined,
    collected_to: value.collectedTo || undefined,
    project_id: value.projectId || undefined,
    department: value.department || undefined,
    confidence: value.confidence || undefined,
    keyword: value.keyword.trim() || undefined,
  };
}

/**
 * 采集时间是否构成一个**活动筛选**。
 *
 * 规则（整对区间一起判，不逐端判）：
 * - 区间落在**默认视图值**（默认采集区间）上 → 不算筛选，它是"近三天"这个视图的默认值；
 * - 完全没有区间 → 不算筛选，它是「全部」视图；
 * - 其余（含只有一端、且另一端被清空的情形）→ 算一个筛选。
 *
 * 为什么整对判：逐端判会漏掉"一端被清空、另一端恰好等于默认值"——那时两端都不算
 * "偏离"，判定为"没有条件"，但请求其实还带着一个时间条件，摘要与结果就对不上了。
 */
function hasCollectedCondition(
  value: MonitorFilterState,
  baselineCollectedFrom = "",
  baselineCollectedTo = "",
): boolean {
  const hasAny = value.collectedFrom !== "" || value.collectedTo !== "";
  const isBaseline =
    value.collectedFrom === baselineCollectedFrom && value.collectedTo === baselineCollectedTo;
  return hasAny && !isBaseline;
}

/**
 * 判定"用户是否设过筛选"。`includeNoise` 与 `includeArchived` 默认关闭，不算筛选。
 *
 * `baselineCollectedFrom/To`：看板的**默认采集区间**（= 最近采集日往前 2 天 → 最近采集日，
 * 含头含尾 3 天）。它属于"视图默认值"而非用户动作，因此等于基线时不算筛选 ——
 * 否则默认态就会显示「筛选 · N」，与摘要里的「采集时间 …」自相矛盾。（口径详见 m4 §3.3）
 */
export function hasActiveFilter(
  value: MonitorFilterState,
  baselineCollectedFrom = "",
  baselineCollectedTo = "",
): boolean {
  return (
    value.sectorIds.length > 0 ||
    value.sectorUnmapped ||
    value.eventTypes.length > 0 ||
    value.street !== "" ||
    value.starred ||
    value.dateFrom !== "" ||
    value.dateTo !== "" ||
    hasCollectedCondition(value, baselineCollectedFrom, baselineCollectedTo) ||
    value.projectId !== "" ||
    value.department !== "" ||
    value.confidence !== "" ||
    value.keyword.trim() !== ""
  );
}

/**
 * 活动筛选条件的**个数**（「筛选 · N」徽标用）。多选维度整体算 1 个。
 *
 * 采集区间整体算 **1** 个（区间是一件事，与 ActiveFilterBar 里的一条 chip 一一对应）：
 * 默认态（默认视图 + 默认区间）必须为 0，与摘要文案保持一致。
 */
function activeFilterCount(
  value: MonitorFilterState,
  baselineCollectedFrom = "",
  baselineCollectedTo = "",
): number {
  let n = 0;
  if (value.sectorIds.length > 0) n += 1;
  if (value.sectorUnmapped) n += 1;
  if (value.eventTypes.length > 0) n += 1;
  if (value.street !== "") n += 1;
  if (value.starred) n += 1;
  if (value.dateFrom !== "") n += 1;
  if (value.dateTo !== "") n += 1;
  if (hasCollectedCondition(value, baselineCollectedFrom, baselineCollectedTo)) n += 1;
  if (value.projectId !== "") n += 1;
  if (value.department !== "") n += 1;
  if (value.confidence !== "") n += 1;
  if (value.keyword.trim() !== "") n += 1;
  return n;
}

/**
 * 由当前筛选状态**精确判定**高亮哪一个快捷项 —— 恰好一个，或**一个都不高亮**。
 *
 * 三条规则：
 * - 已关注：`starred` 且无采集区间；
 * - 近三天：无 `starred` 且区间恰为默认近三天；
 * - 全部  ：无 `starred` 且无采集区间。
 *
 * 其余情况（用户手选的自定义区间、或"关注 + 区间"的组合）**都不高亮** ——
 * 宁可零个高亮，也不把自定义区间硬塞给「全部」而说假话。
 *
 * `defaultViewPending`：默认区间还没算出来（页面仍在等最近采集日）时，也不高亮 ——
 * 在还不知道"近三天"是哪三天之前，谎称当前是「全部」正是要修的病。
 *
 * 抽成纯函数是因为它守着"界面是否说真话"这条线，独立出来才好单独验证，
 * 不必连带渲染整条筛选栏。
 */
export function resolveQuickTab(
  value: MonitorFilterState,
  {
    defaultCollectedFrom = "",
    defaultCollectedTo = "",
    defaultViewPending = false,
  }: {
    defaultCollectedFrom?: string;
    defaultCollectedTo?: string;
    defaultViewPending?: boolean;
  } = {},
): QuickTabKey | null {
  const collectedActive = value.collectedFrom !== "" || value.collectedTo !== "";
  if (value.starred) return collectedActive ? null : "star";
  const isRecent3 =
    defaultCollectedFrom !== "" &&
    value.collectedFrom === defaultCollectedFrom &&
    value.collectedTo === defaultCollectedTo;
  if (isRecent3) return "recent3";
  if (collectedActive) return null;
  return defaultViewPending ? null : "all";
}

// ============================================================
// 日期工具（本地时区，不能用 toISOString —— 它是 UTC，东八区会差一天）
// ============================================================

function localIso(date: Date): string {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function daysAgoIso(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return localIso(d);
}

function firstOfMonthIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-01`;
}

/**
 * ISO 日期串（`YYYY-MM-DD`）减去 N 天，返回同格式的**本地**日期。
 *
 * 为什么先拆再组装：`new Date("2026-09-20")` 按 UTC 解析，东八区会退到前一天，
 * 与 `localIso` 的本地口径冲突。`new Date(y, m-1, d)` 走本地日历，`setDate`
 * 的跨月/跨年进位交给 Date 处理，所以「最近采集日 - 2 天」在月初 / 年初同样正确。
 */
export function subtractDaysIso(iso: string, days: number): string {
  const [y, m, d] = iso.split("-").map(Number);
  if (!y || !m || !d) return iso;
  const date = new Date(y, m - 1, d);
  date.setDate(date.getDate() - days);
  return localIso(date);
}

// 日期文案统一走 `lib/format` 的格式化器（`formatDateSmart` / `formatDateRange`）：
// 年月只在该出现时出现，区间要么两端都不写年份、要么两端都写 —— 页面各处一份口径。

// 顶部展开面板里的维度 chips（多选，带条数）从 `common/filter-shared` 复用，
// 与商机统一筛选条保持同一份实现 —— 形态一致不该靠两处手抄保持。

/** 事件时间快捷段（作用于**事件日期**）：近7天 / 近30天 / 本月。采集时间的快捷项在顶部 Tab 上。 */
const TIME_SHORTCUTS = [
  { key: "7d", label: "近7天" },
  { key: "30d", label: "近30天" },
  { key: "month", label: "本月" },
] as const;

// ============================================================
// 主组件
// ============================================================

/**
 * 片区动态的筛选区 —— V2.0 **顶部筛选条**形态（替代 V1.x 的左侧竖排选项栏）。
 *
 * ## 与 V1.x 的区别
 *
 * 旧版左侧 FilterSidebar 常驻占 176px 横向空间，且视觉重量大。
 * V2.0 改为「顶部智能筛选条 + 点击展开的筛选面板」（m4 §3.3 的迭代）：
 *
 * 1. **工具条**：搜索框 + 「筛选 · N」按钮 —— 活动条件数直接可见；
 * 2. **快捷 Tab**：近三天（默认）/ ⭐已关注 / 全部，一键切换常用视图；
 * 3. **活动条件 chips**：常驻显示当前筛了什么，每个可单独移除（ActiveFilterBar）；
 * 4. **展开面板**：点击「筛选」从顶部向下展开，下方列表自然下推，
 *    不遮挡内容 —— 板块/事件类型做成带条数的多选 chips，条数来自 facets
 *    （入参与列表一致，「点下去就是那个数」的承诺保持不变）。
 *
 * ## 快捷项的语义与计数口径
 *
 * 三个快捷项各自代表**一个完整、无歧义的视图**，点任一个都不残留时间条件：
 *
 * - 「近三天」（默认）——采集时间 = 最近采集日往前 3 天（与首屏默认**同源**）；
 * - 「已关注」——`starred`，并清空采集时间（= 全部已关注）；
 * - 「全部」——清空采集时间与 `starred`（= 真·全部）。
 *
 * 高亮是**精确匹配**：恰好一个被选中；用户在展开面板手选了自定义区间时，
 * 三个都不高亮，由 ActiveFilterBar 的摘要如实显示区间。
 *
 * ## 快捷项的计数口径
 *
 * 三个徽标**同一基准**：都回答同一个问题——「**那个视图自己有多少**」。
 * 因此三者都是**全库口径**的轻量计数（page_size=1 只取 total，60 秒缓存），
 * 都**不随当前筛选跳动** —— 改板块 / 关键词时，三个数字都不变。
 *
 * 代价是：当用户**还叠加了其它筛选**（板块 / 关键词…）时，徽标数会与下方列表条数
 * 不一致 —— 这是**刻意**的：徽标的语义是"切过去会看到多少"，不是"当前列表有多少"。
 * 列表条数由面板底部的「当前命中 N 条」如实呈现，两者各说各的话，不再互相冒充。
 *
 * 三者**相同**的一点是**都排除 renewal**（`source_group=internal` 的「合同到期提醒」）：
 * 内部生成的到期提醒不是采集来的片区动态，主事件流本就把它拆到单独分区，计数跟着排除，
 * 否则徽标会与主事件流对不上。排除规则与主事件流（`excludeRenewalFromMain`）**同一条**：
 * 只有用户**显式筛了 renewal** 时才不排除。
 */
export function MonitorFilterPanel({
  value,
  onChange,
  mode = "dashboard",
  total,
  defaultCollectedFrom = "",
  defaultCollectedTo = "",
  defaultViewPending = false,
  children,
}: {
  value: MonitorFilterState;
  /**
   * 筛选状态变更。
   *
   * 第二个参数是**快捷视图的意图标记**（见 `ViewIntent`）—— 页面据此决定要不要继续
   * 注入默认采集区间。只有"选视图"这类改动才需要带上它，其余改动不传即可。
   */
  onChange: (next: MonitorFilterState, intent?: ViewIntent) => void;
  mode?: "dashboard" | "full";
  /** 列表当前命中总数。由调用方传，与列表 `total` 同源。 */
  total: number;
  /**
   * 看板默认采集区间（= 最近采集日往前 2 天 → 最近采集日，含头含尾 3 天）。
   * 它同时是「近三天」快捷项的区间来源与**基线**：
   * 与基线一致的采集时间是"视图默认值"，不计入「筛选 · N」，也不显示为可移除 chip；
   * 摘要则据此写出「采集时间 09-18–09-20」这类与视图一致的描述。
   */
  defaultCollectedFrom?: string;
  defaultCollectedTo?: string;
  /**
   * 默认视图（近三天）是否**尚未落定**（页面还在等最近采集日，且用户也没选过视图）。
   * 为 true 时不高亮任何一个快捷项 —— 在还不知道"近三天"是哪三天之前，
   * 谎称当前是「全部」正是这次要修的病。
   */
  defaultViewPending?: boolean;
  /** 面板下方的内容（列表 / 卡片区）。 */
  children?: ReactNode;
}) {
  const [panelOpen, setPanelOpen] = useState(false);

  const full = mode === "full";
  const params = toEventListParams(value, 1, 1);

  const facetsQuery = useQuery({
    queryKey: ["monitor", "event-facets", params],
    queryFn: () => monitorApi.eventFacets(params),
  });

  const projectsQuery = useQuery({
    queryKey: ["monitor", "projects"],
    queryFn: () => monitorApi.projects(),
  });

  /**
   * 快捷项计数的**排除口径**：默认排除「合同到期提醒」（`renewal`）。内部生成的到期提醒
   * 不是"采集来的片区动态"，看板主流本就把它拆到单独分区，计数跟着排除，Tab 上的数字
   * 才与列表对得上 —— 那正是这次要修的病。
   *
   * 排除规则必须与主事件流（`MonitorDashboardPage` 的 `excludeRenewalFromMain`）**同一条**：
   * 只有用户**显式筛了 renewal** 时才不排除（显式筛选优先）。
   *
   * 后端目前只提供按 `event_type` 排除的 `exclude_event_types`；更贴切的口径是
   * `source_group=internal`（若日后后端补齐该入参，这里换成它即可，不必写死类型）。
   */
  const excludeRenewalFromCounts = !value.eventTypes.includes("renewal");

  // ---- 快捷项的计数（轻量请求，page_size=1 只取 total，60 秒缓存） ----
  const starCountQuery = useQuery({
    queryKey: ["monitor", "tab-count", "starred", excludeRenewalFromCounts],
    queryFn: () =>
      monitorApi.events({
        starred: true,
        page: 1,
        page_size: 1,
        exclude_event_types: excludeRenewalFromCounts ? ["renewal"] : undefined,
      }),
    staleTime: 60_000,
  });

  /**
   * 「近三天」的计数 —— 口径 = **默认采集区间**（最近采集日往前 2 天 → 最近采集日）
   * 且排除 renewal。**不用自然日今天**：那与"近三天"这个视图的区间对不上。
   * 默认区间未知时不发请求（否则空区间会取到"全部"的条数，又是一个对不上的数字）。
   */
  const recent3CountQuery = useQuery({
    queryKey: [
      "monitor",
      "tab-count",
      "recent3",
      defaultCollectedFrom,
      defaultCollectedTo,
      excludeRenewalFromCounts,
    ],
    enabled: defaultCollectedFrom !== "",
    queryFn: () =>
      monitorApi.events({
        collected_from: defaultCollectedFrom,
        collected_to: defaultCollectedTo,
        page: 1,
        page_size: 1,
        exclude_event_types: excludeRenewalFromCounts ? ["renewal"] : undefined,
      }),
    staleTime: 60_000,
  });

  /**
   * 「全部」的计数 —— 口径 = **真·全部**（不带采集区间、不带 `starred`）且排除 renewal。
   * 与另两个徽标**同形**：轻量全库计数，不随当前筛选跳动，语义是"切到全部会看到多少"。
   * 不能用面板收到的 `total`（那是**当前筛选**下的列表条数）—— 默认态落在近三天视图，
   * 用 `total` 会让「全部」徽标显示近三天的条数，标签说全部、数字不是全部。
   */
  const allCountQuery = useQuery({
    queryKey: ["monitor", "tab-count", "all", excludeRenewalFromCounts],
    queryFn: () =>
      monitorApi.events({
        page: 1,
        page_size: 1,
        exclude_event_types: excludeRenewalFromCounts ? ["renewal"] : undefined,
      }),
    staleTime: 60_000,
  });

  const dimensions: SidebarDimension[] = toSidebarDimensions(
    facetsQuery.data?.dimensions ?? [],
    SIDEBAR_ALL_LABELS,
  );
  const selection = selectionOf(value);
  const projects = projectsQuery.data?.items ?? [];

  function patch(partial: Partial<MonitorFilterState>, viewIntent?: boolean) {
    onChange(
      { ...value, ...partial },
      viewIntent === undefined ? undefined : { viewIntent },
    );
  }

  // ---- 快捷项的激活态判定与切换 ----
  const activeTab = resolveQuickTab(value, {
    defaultCollectedFrom,
    defaultCollectedTo,
    defaultViewPending,
  });

  function applyTab(tab: QuickTabKey) {
    // 三个快捷项互斥，且都**不留时间条件**；区别只在于各自要什么：
    // - 近三天：无 starred，区间交给"默认值"派生（viewIntent=false）；
    // - 已关注：starred=true，清空区间（= 全部已关注）；
    // - 全部  ：无 starred、清空区间（= 真·全部）。
    // 不写死日期而交给默认值派生，是为了让区间在"最近采集日"刷新时也能跟上。
    if (tab === "recent3") {
      patch({ starred: false, collectedFrom: "", collectedTo: "" }, false);
    } else if (tab === "star") {
      patch({ starred: true, collectedFrom: "", collectedTo: "" }, true);
    } else {
      patch({ starred: false, collectedFrom: "", collectedTo: "" }, true);
    }
  }

  /**
   * 快捷项。**默认项（近三天）放最前**：它是最常用、也是首屏默认的视图，
   * 放最左意味着"打开就看到的那一个"读起来最顺；「全部」是最放宽的一个，压到最后，
   * 免得它看起来像默认。三项选中态样式一致，不额外强调某一项（避免误导默认项只有一个）。
   */
  const quickTabs: { key: QuickTabKey; label: string; count: number | null }[] = [
    { key: "recent3", label: "近三天", count: recent3CountQuery.data?.total ?? null },
    { key: "star", label: "已关注", count: starCountQuery.data?.total ?? null },
    { key: "all", label: "全部", count: allCountQuery.data?.total ?? null },
  ];

  /** 快捷项的悬停说明：把该项到底筛什么讲清楚，别让用户靠猜。 */
  function quickTabTitle(key: QuickTabKey): string {
    if (key === "recent3") {
      if (defaultCollectedFrom === "") {
        return defaultViewPending ? "近三天：正在读取最近采集日…" : "近三天：暂无采集记录";
      }
      return `最近 3 天采集到的动态（采集时间 ${formatDateRange(defaultCollectedFrom, defaultCollectedTo)}）`;
    }
    if (key === "star") {
      return "已关注（原「加星」）：你标记过「值得重点看」的动态，不限采集时间";
    }
    return "全部动态，不限采集时间";
  }

  // ---- 时间快捷段（事件日期）----
  const activeShortcut =
    value.dateTo === "" && value.dateFrom === daysAgoIso(7)
      ? "7d"
      : value.dateTo === "" && value.dateFrom === daysAgoIso(30)
        ? "30d"
        : value.dateTo === "" && value.dateFrom === firstOfMonthIso()
          ? "month"
          : null;

  function applyTimeShortcut(key: "7d" | "30d" | "month" | "all") {
    if (key === "all") patch({ dateFrom: "", dateTo: "" });
    else if (key === "7d") patch({ dateFrom: daysAgoIso(7), dateTo: "" });
    else if (key === "30d") patch({ dateFrom: daysAgoIso(30), dateTo: "" });
    else patch({ dateFrom: firstOfMonthIso(), dateTo: "" });
  }

  const activeCount = activeFilterCount(value, defaultCollectedFrom, defaultCollectedTo);

  // 采集起/止是否仍是"默认视图值"（= 默认的最近 3 天采集区间，由页面按最近采集日派生）。
  const collectedIsDefault =
    value.collectedFrom === defaultCollectedFrom && value.collectedTo === defaultCollectedTo;

  /**
   * 默认视图摘要 —— 与「筛选 · N」徽标同口径，绝不再出现「显示全部动态」与徽标打架。
   * - 默认区间（近三天）→ 「采集时间 09-28–09-30」；
   * - 完全没有任何条件（全部）→ 「显示全部动态」。
   * 「已关注」与自定义区间各自生成可移除 chip，摘要位置由 chip 呈现，不落在这里。
   */
  const defaultViewLabel =
    collectedIsDefault && value.collectedFrom !== ""
      ? `采集时间 ${formatDateRange(value.collectedFrom, value.collectedTo)}`
      : "显示全部动态";

  /**
   * 采集时间的活动条件 chip —— 只在**偏离默认区间**时露出（默认区间属于"视图默认值"，不是筛选）。
   *
   * 判定按**整对区间**比对，而不是逐端比对：逐端比对会漏掉"一端被清空、另一端恰好等于
   * 默认值"这种情形 —— 那时两端都不算"偏离"，chip 不出现，摘要就会谎称「显示全部动态」，
   * 而请求其实还带着一个时间条件。区间是一件事，就该整对地判、整对地显示。
   */
  const collectedChips: { key: string; label: string; onRemove: () => void }[] = (() => {
    if (collectedIsDefault) return [];
    const { collectedFrom: from, collectedTo: to } = value;
    // 两端都在 → 合成一个区间（一个区间一次移除，文案与默认视图摘要一致）
    if (from !== "" && to !== "") {
      return [
        {
          key: "collected-range",
          label: `采集时间 ${formatDateRange(from, to)}`,
          onRemove: () => patch({ collectedFrom: "", collectedTo: "" }, true),
        },
      ];
    }
    // 只留下一端 → 如实说明是"自某日起"还是"截至某日"（日期写法与摘要同一份）
    if (from !== "") {
      return [
        {
          key: "cfrom",
          label: `采集起：${formatDateSmart(from)}`,
          onRemove: () => patch({ collectedFrom: "" }, true),
        },
      ];
    }
    if (to !== "") {
      return [
        {
          key: "cto",
          label: `采集止：${formatDateSmart(to)}`,
          onRemove: () => patch({ collectedTo: "" }, true),
        },
      ];
    }
    // 两端都空（且默认区间非空）= 用户清空了区间，即「全部」视图：没有条件，不留 chip
    return [];
  })();

  const extraChips = [
    value.street ? { key: "street", label: `街道：${value.street}`, onRemove: () => patch({ street: "" }) } : null,
    value.department
      ? { key: "department", label: `部门：${value.department}`, onRemove: () => patch({ department: "" }) }
      : null,
    value.confidence
      ? {
          key: "confidence",
          label: `置信度：${CONFIDENCE_LABEL[value.confidence] ?? value.confidence}`,
          onRemove: () => patch({ confidence: "" }),
        }
      : null,
    value.dateFrom
      ? { key: "from", label: `起：${formatDateSmart(value.dateFrom)}`, onRemove: () => patch({ dateFrom: "" }) }
      : null,
    value.dateTo
      ? { key: "to", label: `止：${formatDateSmart(value.dateTo)}`, onRemove: () => patch({ dateTo: "" }) }
      : null,
    ...collectedChips,
    value.keyword.trim()
      ? { key: "kw", label: `关键词：${value.keyword.trim()}`, onRemove: () => patch({ keyword: "" }) }
      : null,
  ].filter((chip): chip is { key: string; label: string; onRemove: () => void } => chip !== null);

  return (
    /*
      布局：顶部工具条 → 快捷 Tab → 活动条件 chips → 展开面板 → 内容。
      全部纵向堆叠，不再有左侧常驻筛选栏 —— 横向空间 100% 让给卡片。
      区块间距统一 gap-3（与页面级一致），避免"上部堆得密、下部空一大块"。
    */
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/* ---------- 工具条：搜索 + 筛选按钮 ---------- */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 sm:max-w-[280px]">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            className="h-8 pl-8 text-[12.5px]"
            value={value.keyword}
            onChange={(event) => patch({ keyword: event.target.value })}
            placeholder="搜索动态标题…"
            aria-label="搜索动态标题"
          />
        </div>

        <Button
          variant={panelOpen ? "secondary" : "outline"}
          size="sm"
          onClick={() => setPanelOpen((open) => !open)}
          aria-expanded={panelOpen}
          className="h-8"
        >
          <SlidersHorizontal className="size-3.5" />
          筛选{activeCount > 0 ? ` · ${activeCount}` : ""}
          <ChevronDown
            className={cn("size-3 transition-transform duration-150", panelOpen ? "" : "-rotate-90")}
          />
        </Button>
      </div>

      {/*
        ---------- 快捷 Tab + 活动条件（同一行） ----------
        两者回答的是同一个问题——"现在看到的是哪一批"：左边是视图（近三天 / 已关注 / 全部），
        右边是这次筛选命中多少、范围是什么。合到一行是为把纵向高度还给列表：首屏实测
        第一行数据原本落在视口 54% 处（9 条只看得到 7 条），省下一行说明，数据就多一行。
        窄屏放不下时照旧各占一行（`flex-wrap`）—— 宽度够时自动并排，不需要额外的断点开关。
      */}
      <div className="flex flex-wrap items-center gap-3">
        {/* ---------- 快捷 Tab ---------- */}
        <div className="flex flex-wrap items-center gap-1.5">
          {quickTabs.map((tab) => {
            const on = activeTab === tab.key;
            return (
              <button
                key={tab.key}
                type="button"
                onClick={() => applyTab(tab.key)}
                aria-pressed={on}
                title={quickTabTitle(tab.key)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[12.5px] transition-colors",
                  on
                    ? "bg-secondary font-medium text-secondary-foreground"
                    : "text-muted-foreground hover:bg-accent hover:text-foreground",
                )}
              >
                {tab.key === "star" ? "⭐" : null}
                {tab.label}
                {/*
                  数字带量词「条」：三个徽标都是**条数**，裸数字（尤其 `近三天 0`）
                  挨着「全部 65」一起读，容易被当成"这个看板 0 条"。
                */}
                <span
                  className={cn(
                    "tabular-nums text-[11.5px]",
                    on ? "text-secondary-foreground" : "text-muted-foreground",
                  )}
                >
                  {tab.count === null ? "…" : `${tab.count} 条`}
                </span>
              </button>
            );
          })}
        </div>

        {/* ---------- 活动条件 chips（常驻、可逐个移除） ---------- */}
        <ActiveFilterBar
          dimensions={dimensions}
          selection={selection}
          onChange={(key, values) => onChange(mergeSelection(value, key, values))}
          total={total}
          emptyLabel={<span className="text-[12px] text-muted-foreground">{defaultViewLabel}</span>}
          extraChips={[
            ...extraChips,
            value.projectId
              ? {
                  key: "project",
                  label: `项目：${projects.find((p) => p.id === value.projectId)?.name ?? value.projectId}`,
                  onRemove: () => patch({ projectId: "" }),
                }
              : null,
            value.starred
              ? { key: "starred", label: "仅关注", onRemove: () => patch({ starred: false }) }
              : null,
            value.sectorUnmapped
              ? { key: "sunmapped", label: "未映射板块", onRemove: () => patch({ sectorUnmapped: false }) }
              : null,
            value.includeArchived
              ? {
                  key: "arch",
                  label: "含已归档",
                  onRemove: () => patch({ includeArchived: false }),
                }
              : null,
          ].filter((chip): chip is { key: string; label: string; onRemove: () => void } => chip !== null)}
        />
      </div>

      {/* ---------- 顶部展开筛选面板 ---------- */}
      {panelOpen ? (
        <div className="flex flex-col gap-3 rounded-md border border-border bg-background p-3 shadow-sm">
          {/* 时间 */}
          <div className="flex flex-col gap-1.5 sm:flex-row sm:flex-wrap sm:items-center sm:gap-2">
            <span className="shrink-0 text-[12px] font-medium text-muted-foreground sm:w-16">
              事件时间
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                onClick={() => applyTimeShortcut("all")}
                aria-pressed={value.dateFrom === "" && value.dateTo === ""}
                className={cn(
                  "rounded-md border px-2 py-1 text-[12px] transition-colors",
                  value.dateFrom === "" && value.dateTo === ""
                    ? "border-primary/40 bg-primary/10 font-medium text-primary"
                    : "border-border text-foreground/75 hover:border-primary/30",
                )}
              >
                全部时间
              </button>
              {TIME_SHORTCUTS.map((shortcut) => {
                const on = activeShortcut === shortcut.key;
                return (
                  <button
                    key={shortcut.key}
                    type="button"
                    onClick={() => applyTimeShortcut(shortcut.key)}
                    aria-pressed={on}
                    className={cn(
                      "rounded-md border px-2 py-1 text-[12px] transition-colors",
                      on
                        ? "border-primary/40 bg-primary/10 font-medium text-primary"
                        : "border-border text-foreground/75 hover:border-primary/30",
                    )}
                  >
                    {shortcut.label}
                  </button>
                );
              })}
            </div>
            {/*
              窄屏：起/止各占一行、左对齐（起在上、止在下），读序与对齐都正常；
              sm 起恢复为「input 至 input」同排。`至` 只在同排时出现。
            */}
            <div className="grid grid-cols-[auto_1fr] items-center gap-x-2 gap-y-1.5 text-[11.5px] text-muted-foreground sm:flex sm:items-center sm:gap-1.5">
              <span className="sm:hidden">起</span>
              <Input
                type="date"
                className="h-7 w-full text-[11.5px] sm:w-[130px]"
                value={value.dateFrom}
                max={value.dateTo || undefined}
                onChange={(event) => patch({ dateFrom: event.target.value })}
                aria-label="事件起始日期"
              />
              <span className="hidden sm:inline">至</span>
              <span className="sm:hidden">止</span>
              <Input
                type="date"
                className="h-7 w-full text-[11.5px] sm:w-[130px]"
                value={value.dateTo}
                min={value.dateFrom || undefined}
                onChange={(event) => patch({ dateTo: event.target.value })}
                aria-label="事件结束日期"
              />
            </div>
          </div>

          {/* 采集时间（V1.8） */}
          <div className="flex flex-col gap-1.5 sm:flex-row sm:flex-wrap sm:items-center sm:gap-2">
            <span className="shrink-0 text-[12px] font-medium text-muted-foreground sm:w-16">
              采集时间
            </span>
            <div className="grid grid-cols-[auto_1fr] items-center gap-x-2 gap-y-1.5 text-[11.5px] text-muted-foreground sm:flex sm:items-center sm:gap-1.5">
              <span className="sm:hidden">起</span>
              <Input
                type="date"
                className="h-7 w-full text-[11.5px] sm:w-[130px]"
                value={value.collectedFrom}
                max={value.collectedTo || undefined}
                onChange={(event) => patch({ collectedFrom: event.target.value }, true)}
                aria-label="采集起始日期"
              />
              <span className="hidden sm:inline">至</span>
              <span className="sm:hidden">止</span>
              <Input
                type="date"
                className="h-7 w-full text-[11.5px] sm:w-[130px]"
                value={value.collectedTo}
                min={value.collectedFrom || undefined}
                onChange={(event) => patch({ collectedTo: event.target.value }, true)}
                aria-label="采集结束日期"
              />
            </div>
          </div>

          {/* 事件类型 */}
          {dimensions
            .filter((d) => d.key === "event_type")
            .map((dimension) => (
              <div key={dimension.key} className="flex flex-wrap items-center gap-2">
                <span className="w-16 shrink-0 text-[12px] font-medium text-muted-foreground">
                  动态类型
                </span>
                <DimensionChipGroup
                  dimension={dimension}
                  selected={selection[dimension.key] ?? []}
                  onToggle={(val) => {
                    const current = selection[dimension.key] ?? [];
                    onChange(
                      mergeSelection(
                        value,
                        dimension.key,
                        current.includes(val)
                          ? current.filter((v) => v !== val)
                          : [...current, val],
                      ),
                    );
                  }}
                />
              </div>
            ))}

          {/* 板块 */}
          {dimensions
            .filter((d) => d.key === "sector")
            .map((dimension) => (
              <div key={dimension.key} className="flex flex-wrap items-center gap-2">
                <span className="w-16 shrink-0 text-[12px] font-medium text-muted-foreground">
                  板块
                </span>
                <DimensionChipGroup
                  dimension={dimension}
                  selected={selection[dimension.key] ?? []}
                  onToggle={(val) => {
                    const current = selection[dimension.key] ?? [];
                    onChange(
                      mergeSelection(
                        value,
                        dimension.key,
                        current.includes(val)
                          ? current.filter((v) => v !== val)
                          : [...current, val],
                      ),
                    );
                  }}
                />
              </div>
            ))}

          {/* 开关行：仅关注 / 包含已归档 / 包含噪音 */}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-border/70 pt-2.5">
            <label
              className="flex cursor-pointer items-center gap-1.5 text-[12px] text-foreground/85"
              title={`只看已关注事件（当前筛选下 ${facetsQuery.data?.starred ?? 0} 条）`}
            >
              <input
                type="checkbox"
                className="size-3.5 accent-[var(--primary)]"
                checked={value.starred}
                onChange={(event) => patch({ starred: event.target.checked })}
              />
              仅关注
              {facetsQuery.data ? (
                <span className="tabular-nums text-[11.5px] text-muted-foreground">
                  {facetsQuery.data.starred}
                </span>
              ) : null}
            </label>
            <label
              className="flex cursor-pointer items-center gap-1.5 text-[12px] text-foreground/85"
              title="归档是「我看过了」的主观批注，默认不展示；开启后可找回"
            >
              <input
                type="checkbox"
                className="size-3.5 accent-[var(--primary)]"
                checked={value.includeArchived}
                onChange={(event) => patch({ includeArchived: event.target.checked })}
              />
              包含已归档
              {facetsQuery.data && facetsQuery.data.archived_matched > 0 ? (
                <span className="tabular-nums text-[11.5px] text-muted-foreground">
                  {facetsQuery.data.archived_matched}
                </span>
              ) : null}
            </label>
            {full ? (
              <label
                className="flex cursor-pointer items-center gap-1.5 text-[12px] text-foreground/85"
                title="噪音是采集层拦下的疑似误命中（如外地主体），默认不展示"
              >
                <input
                  type="checkbox"
                  className="size-3.5 accent-[var(--primary)]"
                  checked={value.includeNoise}
                  onChange={(event) => patch({ includeNoise: event.target.checked })}
                />
                包含噪音
              </label>
            ) : null}
          </div>

          {/* 更多条件：街道 / 部门 / 置信度 / 项目 */}
          <div className="grid grid-cols-1 gap-2 border-t border-border/70 pt-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {/*
              街道范围是**自由文本**（`street_scope`）：取值由采集侧决定，
              工作台不预设、不校验。这里与「所属部门」一样用输入框，
              而不是写死几个街道名的下拉 —— 那既绑定了区域，也会过滤掉
              工作台未曾预设的合法街道值。
            */}
            <Input
              className="h-7 text-[12px]"
              value={value.street}
              onChange={(event) => patch({ street: event.target.value })}
              placeholder="街道范围"
              aria-label="街道范围"
            />

            <Input
              className="h-7 text-[12px]"
              value={value.department}
              onChange={(event) => patch({ department: event.target.value })}
              placeholder="所属部门"
              aria-label="所属部门"
            />

            <Select
              className="h-7 text-[12px]"
              value={value.confidence}
              onChange={(event) => patch({ confidence: event.target.value })}
              aria-label="匹配置信度"
            >
              <option value="">全部置信度</option>
              {Object.entries(CONFIDENCE_LABEL).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </Select>

            {full ? (
              <Select
                className="h-7 text-[12px]"
                value={value.projectId}
                onChange={(event) => patch({ projectId: event.target.value })}
                aria-label="关联项目"
              >
                <option value="">全部项目</option>
                {projects.map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.name}
                  </option>
                ))}
              </Select>
            ) : null}
          </div>

          {/* 面板底部：清空 + 收起 */}
          <div className="flex items-center justify-between border-t border-border/70 pt-2.5">
            <Button
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              onClick={() =>
                // 「包含噪音 / 包含已归档」是**视图开关**而非筛选条件，清空筛选不该顺手关掉它们。
                // 带上 viewIntent：清空后采集区间也被清掉，属于**用户显式选了「全部」视图** ——
                // 明确标记，免得默认区间又把它填回去。
                onChange(
                  {
                    ...EMPTY_MONITOR_FILTERS,
                    includeNoise: value.includeNoise,
                    includeArchived: value.includeArchived,
                  },
                  { viewIntent: true },
                )
              }
            >
              清空筛选
            </Button>
            <span className="text-[11.5px] text-muted-foreground">
              当前命中 <span className="font-medium tabular-nums text-foreground">{total}</span> 条
            </span>
          </div>
        </div>
      ) : null}

      {children}
    </div>
  );
}

/** 事件类型选项（9 类）。保留导出：其他地方仍需静态列出全部类型。 */
export const EVENT_TYPE_OPTIONS = Object.entries(EVENT_TYPE_LABEL).map(([value, label]) => ({
  value,
  label,
}));
