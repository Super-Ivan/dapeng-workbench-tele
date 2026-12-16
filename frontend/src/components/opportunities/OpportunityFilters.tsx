import { useQuery } from "@tanstack/react-query";
import { ChevronDown, Search, SlidersHorizontal } from "lucide-react";
import { useMemo, useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";

import {
  opportunityApi,
  type OpportunityFilterParams,
  type OpportunityStage,
  type SourceKind,
} from "@/api/opportunities";
import {
  ActiveFilterBar,
  DimensionChipGroup,
  toSidebarDimensions,
  type FilterSelection,
  type SidebarDimension,
} from "@/components/common/filter-shared";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { OPPORTUNITY_STAGE_LABEL } from "@/lib/format";
import { useDebounced } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/**
 * 商机的**统一筛选条**（设计稿 §3.3 R5/R6）。
 *
 * ## 为什么两视图共用一份实现、且状态只住在 URL 里
 *
 * 「看板看水位、列表查历史」是同一批数据的两种排法，用户切换时会默认
 * 「我筛的东西还在」。若两个视图各存一份 `useState`，切换即丢；若只把
 * 「经理/客户」放进 URL，其余留在本地，刷新又会丢一半 —— 这种"半持久"最糟，
 * 因为用户无法建立稳定的预期（设计稿 §0.2 P2/P3）。
 *
 * 因此这里的规则只有一条：**URL 是筛选状态的唯一来源**。
 * - `useOpportunityFilters()` 读 URL 得到筛选值，并给出可直接拼进接口的参数；
 * - 写入一律 `replace: true`（输入关键词时不该把每一步都塞进浏览历史，
 *   否则「返回」会退成"关键字少一个字"，而不是回到上一个页面）；
 * - 切换视图 Tab 时由 `OpportunityViewTabs` 透传 `location.search`。
 *
 * ## 参数命名与「空值即缺省」
 *
 * `scope=in_progress` 是**默认值**，因此不写进 URL（写出来只会让分享链接变长）；
 * 只有切到「全部」时才带 `scope=all`。`overdue` / `stalled` 同理：为真才写 `=1`。
 * 这样「清空筛选」的判据就只有一个 —— URL 里没有任何本模块的筛选键。
 */

// ============================================================
// 状态模型与 URL 编解码
// ============================================================

export type OpportunityFilterState = {
  managerIds: number[];
  sectorIds: number[];
  stages: OpportunityStage[];
  sourceKinds: SourceKind[];
  /** 预计签约月份 `YYYY-MM`。 */
  estCloseMonth: string;
  /** 默认 `in_progress`（仅在途）。 */
  scope: "in_progress" | "all";
  overdue: boolean;
  stalled: boolean;
  keyword: string;
};

export const EMPTY_OPPORTUNITY_FILTERS: OpportunityFilterState = {
  managerIds: [],
  sectorIds: [],
  stages: [],
  sourceKinds: [],
  estCloseMonth: "",
  scope: "in_progress",
  overdue: false,
  stalled: false,
  keyword: "",
};

/** 本模块占用的 URL 键。`clearAll` 只删这些，不动页面上下文参数（如 `customer_id`）。 */
const FILTER_KEYS = [
  "manager_ids",
  "sector_ids",
  "stages",
  "source_kind",
  "est_close_month",
  "scope",
  "overdue",
  "stalled",
  "keyword",
] as const;

const SOURCE_KIND_VALUES: SourceKind[] = ["signal", "renewal", "visit", "project", "manual"];
const STAGE_VALUES = Object.keys(OPPORTUNITY_STAGE_LABEL);

function isSourceKind(value: string): value is SourceKind {
  return (SOURCE_KIND_VALUES as string[]).includes(value);
}

function isStage(value: string): value is OpportunityStage {
  return STAGE_VALUES.includes(value);
}

function numbersOf(searchParams: URLSearchParams, key: string): number[] {
  return searchParams
    .getAll(key)
    .map(Number)
    .filter((value) => Number.isFinite(value));
}

function parseState(searchParams: URLSearchParams): OpportunityFilterState {
  return {
    managerIds: numbersOf(searchParams, "manager_ids"),
    sectorIds: numbersOf(searchParams, "sector_ids"),
    stages: searchParams.getAll("stages").filter(isStage),
    sourceKinds: searchParams.getAll("source_kind").filter(isSourceKind),
    estCloseMonth: searchParams.get("est_close_month") ?? "",
    // 未写 scope / 写了未知值，一律回落到默认「在途」——越界的 URL 不该产生怪状态
    scope: searchParams.get("scope") === "all" ? "all" : "in_progress",
    overdue: searchParams.get("overdue") === "1",
    stalled: searchParams.get("stalled") === "1",
    keyword: searchParams.get("keyword") ?? "",
  };
}

/** 一个键的多值写入：先清空再逐个追加，保证「取消某一项」也能即时生效。 */
function writeList(next: URLSearchParams, key: string, values: (string | number)[]): void {
  next.delete(key);
  values.forEach((value) => next.append(key, String(value)));
}

/**
 * 读写 URL 中的商机筛选状态。
 *
 * 页面拿到 `params` 去查接口，把 `value` / `onChange` 交给 `<OpportunityFilters>`；
 * 两个视图因此共用同一份语义，不会有任何一处"少接了一个维度"。
 */
export function useOpportunityFilters() {
  const [searchParams, setSearchParams] = useSearchParams();
  const value = useMemo(() => parseState(searchParams), [searchParams]);

  function setField(patch: Partial<OpportunityFilterState>) {
    const next = new URLSearchParams(searchParams);

    if (patch.managerIds !== undefined) writeList(next, "manager_ids", patch.managerIds);
    if (patch.sectorIds !== undefined) writeList(next, "sector_ids", patch.sectorIds);
    if (patch.stages !== undefined) writeList(next, "stages", patch.stages);
    if (patch.sourceKinds !== undefined) writeList(next, "source_kind", patch.sourceKinds);
    if (patch.estCloseMonth !== undefined) {
      if (patch.estCloseMonth) next.set("est_close_month", patch.estCloseMonth);
      else next.delete("est_close_month");
    }
    if (patch.scope !== undefined) {
      if (patch.scope === "all") next.set("scope", "all");
      else next.delete("scope");
    }
    if (patch.overdue !== undefined) {
      if (patch.overdue) next.set("overdue", "1");
      else next.delete("overdue");
    }
    if (patch.stalled !== undefined) {
      if (patch.stalled) next.set("stalled", "1");
      else next.delete("stalled");
    }
    if (patch.keyword !== undefined) {
      const trimmed = patch.keyword;
      if (trimmed) next.set("keyword", trimmed);
      else next.delete("keyword");
    }

    setSearchParams(next, { replace: true });
  }

  /** 清空本模块的筛选键；保留页面上下文（`customer_id` 等）。 */
  function clearAll() {
    const next = new URLSearchParams(searchParams);
    FILTER_KEYS.forEach((key) => next.delete(key));
    setSearchParams(next, { replace: true });
  }

  // 关键词：输入框即时回显，但**接口参数防抖**，避免每敲一个字打一次请求。
  const debouncedKeyword = useDebounced(value.keyword, 300);

  const params: OpportunityFilterParams = {
    manager_ids: value.managerIds.length ? value.managerIds : undefined,
    sector_ids: value.sectorIds.length ? value.sectorIds : undefined,
    stages: value.stages.length ? value.stages : undefined,
    source_kind: value.sourceKinds.length ? value.sourceKinds : undefined,
    est_close_month: value.estCloseMonth || undefined,
    scope: value.scope === "all" ? "all" : undefined,
    overdue: value.overdue || undefined,
    stalled: value.stalled || undefined,
    keyword: debouncedKeyword.trim() || undefined,
  };

  return { value, params, setField, clearAll };
}

// ============================================================
// 视图
// ============================================================

const ALL_LABELS: Record<string, string> = {
  manager: "全部经理",
  sector: "全部板块",
  stage: "全部阶段",
  source: "全部来源",
};

/** 展开面板里的维度顺序（与设计稿 §3.3 的示意图一致，不由 facets 返回顺序决定）。 */
const DIMENSION_ORDER = ["sector", "manager", "stage", "source"] as const;

/** 快捷项之间的活动条件数（「筛选 · N」徽标用）。多选维度整体算 1 个。 */
function activeFilterCount(value: OpportunityFilterState): number {
  let n = 0;
  if (value.managerIds.length) n += 1;
  if (value.sectorIds.length) n += 1;
  if (value.stages.length) n += 1;
  if (value.sourceKinds.length) n += 1;
  if (value.estCloseMonth) n += 1;
  if (value.scope === "all") n += 1;
  if (value.overdue) n += 1;
  if (value.stalled) n += 1;
  if (value.keyword.trim()) n += 1;
  return n;
}

/**
 * 商机统一筛选条（看板 / 列表共用）。
 *
 * 形态对齐片区动态的 `MonitorFilterPanel`：搜索框 + 「筛选 · N」+ 快捷项 +
 * 活动条件 chips + 点击下推（不遮挡内容）的展开面板。差别只在维度与快捷项 ——
 * 商机的快捷项是「在途 / 全部」「只看超期」「只看停滞」，维度是
 * 板块 / 客户经理 / 阶段 / 来源（条数来自 `GET /api/opportunities/facets`）。
 *
 * 「命中 N 条」默认取 facets 的 `total`，而不是看板统计条：统计条只按经理/板块过滤，
 * 其余维度（阶段、关键词、来源、超期…）它并不感知，拿它在筛了阶段之后会显示一个错数。
 * 列表页另有权威 `total`（且含 `customer_id`），通过 `hitCount` 传入覆盖。
 */
export function OpportunityFilters({
  value,
  params,
  onChange,
  clearAll,
  hitCount,
  children,
}: {
  value: OpportunityFilterState;
  /** 拼好的接口参数（由 `useOpportunityFilters` 给出，keyword 已防抖）。 */
  params: OpportunityFilterParams;
  onChange: (patch: Partial<OpportunityFilterState>) => void;
  /** 面板里的「清空筛选」。 */
  clearAll: () => void;
  /**
   * 命中数覆盖值。列表页有权威的 `total`，且它还把 `customer_id` 也算进去 ——
   * 而 `customer_id` 不是筛选维度、facets 端点也不接受它，所以列表页必须自己传，
   * 否则从客户详情跳来的列表会显示一个「全库口径」的错数。看板没有单一 total，不传。
   */
  hitCount?: number;
  children?: ReactNode;
}) {
  const [panelOpen, setPanelOpen] = useState(false);

  const facetsQuery = useQuery({
    queryKey: ["opportunities", "facets", params],
    queryFn: () => opportunityApi.facets(params),
  });

  const total = hitCount ?? facetsQuery.data?.total ?? 0;

  const dimensions: SidebarDimension[] = useMemo(
    () => toSidebarDimensions(facetsQuery.data?.dimensions ?? [], ALL_LABELS),
    [facetsQuery.data],
  );

  const selection: FilterSelection = useMemo(
    () => ({
      manager: value.managerIds.map(String),
      sector: value.sectorIds.map(String),
      stage: value.stages,
      source: value.sourceKinds,
    }),
    [value.managerIds, value.sectorIds, value.stages, value.sourceKinds],
  );

  /**
   * 维度 chips 的切换 —— 只处理**本模块可表达的维度**。
   *
   * `manager` / `sector` 的缺失桶（未指定经理 / 未归属板块）在这一层被忽略：
   * 接口没有对应的筛选参数（片区动态有 `sector_unmapped`，商机没有），
   * 让它们可点会得到一个「点了没反应」的死交互。缺失桶因此在面板里不渲染。
   */
  function mergeSelection(key: string, values: string[]) {
    if (key === "manager") {
      onChange({ managerIds: values.map(Number).filter((id) => Number.isFinite(id)) });
    } else if (key === "sector") {
      onChange({ sectorIds: values.map(Number).filter((id) => Number.isFinite(id)) });
    } else if (key === "stage") {
      onChange({ stages: values.filter(isStage) });
    } else if (key === "source") {
      onChange({ sourceKinds: values.filter(isSourceKind) });
    }
  }

  function toggleDimensionValue(key: string, current: string[], target: string) {
    mergeSelection(
      key,
      current.includes(target) ? current.filter((item) => item !== target) : [...current, target],
    );
  }

  const orderedDimensions = DIMENSION_ORDER.map((key) =>
    dimensions.find((dimension) => dimension.key === key),
  ).filter((dimension): dimension is SidebarDimension => dimension !== undefined);

  const activeCount = activeFilterCount(value);

  const extraChips = [
    value.scope === "all"
      ? { key: "scope", label: "范围：全部（含已结束）", onRemove: () => onChange({ scope: "in_progress" }) }
      : null,
    value.overdue
      ? { key: "overdue", label: "只看超期", onRemove: () => onChange({ overdue: false }) }
      : null,
    value.stalled
      ? { key: "stalled", label: "只看停滞", onRemove: () => onChange({ stalled: false }) }
      : null,
    value.estCloseMonth
      ? {
          key: "month",
          label: `签约月份：${value.estCloseMonth}`,
          onRemove: () => onChange({ estCloseMonth: "" }),
        }
      : null,
    value.keyword.trim()
      ? {
          key: "keyword",
          label: `关键词：${value.keyword.trim()}`,
          onRemove: () => onChange({ keyword: "" }),
        }
      : null,
  ].filter((chip): chip is { key: string; label: string; onRemove: () => void } => chip !== null);

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/* ---------- 工具条：搜索 + 筛选按钮 ---------- */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 sm:max-w-[280px]">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            className="h-8 pl-8 text-[12.5px]"
            value={value.keyword}
            onChange={(event) => onChange({ keyword: event.target.value })}
            placeholder="搜索商机名或客户名…"
            aria-label="搜索商机名或客户名"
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

        {activeCount > 0 ? (
          <Button variant="ghost" size="sm" className="h-8 text-muted-foreground" onClick={clearAll}>
            清空筛选
          </Button>
        ) : null}
      </div>

      {/* ---------- 快捷项 ---------- */}
      <div className="flex flex-wrap items-center gap-1.5">
        {/* 范围：互斥二选一，语义是"列里有没有卡片"，不决定列在不在 */}
        <div className="inline-flex items-center gap-0.5 rounded-md border border-border bg-muted/40 p-0.5">
          {(
            [
              { key: "in_progress" as const, label: "在途", hint: "只看线索发现 ~ 需求和报价（默认）" },
              { key: "all" as const, label: "全部", hint: "含签约录单 / 交付实施 / 丢单和归档" },
            ]
          ).map((item) => {
            const on = value.scope === item.key;
            return (
              <button
                key={item.key}
                type="button"
                onClick={() => onChange({ scope: item.key })}
                aria-pressed={on}
                title={item.hint}
                className={cn(
                  "inline-flex h-6 items-center rounded-sm px-2.5 text-[12.5px] transition-colors",
                  on
                    ? "bg-background font-medium text-foreground shadow-xs"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {item.label}
              </button>
            );
          })}
        </div>

        <QuickToggle
          label="只看超期"
          title="在途且下一步行动日期已过（next_action_date < 今天）"
          active={value.overdue}
          onClick={() => onChange({ overdue: !value.overdue })}
        />
        <QuickToggle
          label="只看停滞"
          title="在途且距上次阶段变更已超过 90 天"
          active={value.stalled}
          onClick={() => onChange({ stalled: !value.stalled })}
        />
      </div>

      {/* ---------- 活动条件 chips（常驻、可逐个移除） ---------- */}
      <ActiveFilterBar
        dimensions={dimensions}
        selection={selection}
        onChange={mergeSelection}
        total={total}
        emptyLabel={
          <span className="text-[12px] text-muted-foreground">默认只看在途商机</span>
        }
        extraChips={extraChips}
      />

      {/* ---------- 顶部展开筛选面板 ---------- */}
      {panelOpen ? (
        <div className="flex flex-col gap-3 rounded-md border border-border bg-background p-3 shadow-sm">
          {orderedDimensions.map((dimension) => {
            /*
              缺失桶（未指定经理 / 未归属板块）在此**不渲染**：商机接口没有
              对应的筛选参数，做成一枚点不动的 chip 只会让人以为界面坏了。
              它的条数仍体现在 facets 的 total 与各维度计数里，不丢信息。
            */
            const selectable = {
              ...dimension,
              options: dimension.options.filter((option) => !option.isMissing),
            };
            return (
              <div key={dimension.key} className="flex flex-wrap items-center gap-2">
                <span className="w-16 shrink-0 text-[12px] font-medium text-muted-foreground">
                  {dimension.label}
                </span>
                <DimensionChipGroup
                  dimension={selectable}
                  selected={selection[dimension.key] ?? []}
                  onToggle={(target) =>
                    toggleDimensionValue(dimension.key, selection[dimension.key] ?? [], target)
                  }
                />
              </div>
            );
          })}

          {/* 预计签约月份：连续区间，不是"从选项里挑"，所以不做成 chips */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="w-16 shrink-0 text-[12px] font-medium text-muted-foreground">
              签约月份
            </span>
            <Input
              type="month"
              className="h-7 w-[150px] text-[12px]"
              value={value.estCloseMonth}
              onChange={(event) => onChange({ estCloseMonth: event.target.value })}
              aria-label="预计签约月份"
            />
            {value.estCloseMonth ? (
              <span className="text-[11.5px] text-muted-foreground">左闭右开，如 2026-09 含整月</span>
            ) : null}
          </div>

          {/* 面板底部：清空 + 当前命中 */}
          <div className="flex items-center justify-between border-t border-border/70 pt-2.5">
            <Button
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              onClick={clearAll}
              disabled={activeCount === 0}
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

/** 快捷项按钮。与维度 chips 的"方框多选"在观感上分开：它是**视图开关**，不是筛选值。 */
function QuickToggle({
  label,
  title,
  active,
  onClick,
}: {
  label: string;
  title: string;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={active}
      title={title}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-[12.5px] transition-colors",
        active
          ? "bg-secondary font-medium text-secondary-foreground"
          : "text-muted-foreground hover:bg-accent hover:text-foreground",
      )}
    >
      {label}
    </button>
  );
}
