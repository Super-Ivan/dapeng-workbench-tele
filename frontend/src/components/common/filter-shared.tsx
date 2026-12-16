import { X } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * 筛选体系的**共享件**：顶部整合式筛选条（片区动态 `MonitorFilters` 与商机
 * `OpportunityFilters`）共用的类型、chips 与「活动条件条」。
 *
 * ## 为什么这个文件存在（而不是继续留在 `FilterSidebar.tsx`）
 *
 * 这三样东西原先都住在 `FilterSidebar.tsx` 里，而那个文件同时实现了一套**左侧竖排**
 * 筛选形态（`FilterSidebar` + 私有 `DimensionGroup` / `DimensionList` / `useStableOrder`）。
 * 片区动态早已改用顶部整合式，商机本轮也收敛到同一形态 —— 左侧竖排的**最后一个使用方**
 * 随之消失（设计稿 §0.2 P7 / §3.9 R10）。
 *
 * 但「左侧竖排退役」不等于「文件里所有导出都退役」：`ActiveFilterBar`、
 * `toSidebarDimensions`、`FilterSelection`、`SidebarDimension`、`MISSING_VALUE`
 * 仍被顶部整合式复用。因此先把这些共享件抽到这里，再删掉左侧竖排本体 ——
 * 顺序颠倒会直接编译失败（设计稿 §3.9 F1/F8 的硬约束）。
 *
 * ## 命名里的 `Sidebar` 是历史包袱
 *
 * `SidebarDimension` / `toSidebarDimensions` 的名字来自它们最初的归宿（侧栏）。
 * 顶部整合式用的是同一份数据结构（后端 facets 的形状没变），所以保留旧名以避免
 * 一次纯改名的大范围 diff —— 它们现在的含义就是「一个筛选维度及其带条数的选项」。
 */

/** 缺失桶在前后端之间的哨兵值。后端契约里它是 `value: null`。 */
export const MISSING_VALUE = "__missing__";

export type SidebarOption = {
  /** 选项值；后端返回 `null` 时前端一律转成 `MISSING_VALUE`。 */
  value: string;
  label: string;
  count: number;
  isMissing?: boolean;
};

export type SidebarDimension = {
  key: string;
  label: string;
  /** 「全部」项的文案，如「全部板块」。语义是**复位**，不是"全选"。 */
  allLabel: string;
  options: SidebarOption[];
  maxCount: number;
  /** 多值维度（如商机按客户归属统计板块）：各选项条数之和可能大于总数，需给出解释。 */
  multiValued?: boolean;
  note?: string | null;
};

export type FilterSelection = Record<string, string[]>;

/**
 * 已选项 → chips。同维度超过 3 枚折叠为「已选 N 项」，避免 chips 占掉整行。
 *
 * 折叠只在**同一维度**内做计数；跨维度逐枚列出（用户需要看到"我筛了哪几个维度"）。
 */
function Chips({
  dimensions,
  selection,
  onChange,
  empty,
}: {
  dimensions: SidebarDimension[];
  selection: FilterSelection;
  onChange: (key: string, values: string[]) => void;
  /**
   * 无任何已选维度时的占位内容。
   * - 不传（默认）：沿用中性文案「未筛选，显示全部」；
   * - 传 `null`：什么都不渲染（调用方自己会画摘要）；
   * - 传节点：渲染该节点（各页可以写**与本页视图一致**的摘要，
   *   避免「筛选 · 2」徽标旁却写「未筛选」这种自相矛盾）。
   */
  empty?: ReactNode;
}) {
  const chips: { key: string; value: string; label: string }[] = [];
  dimensions.forEach((dimension) => {
    const picked = selection[dimension.key] ?? [];
    picked.forEach((value) => {
      const option = dimension.options.find((item) => item.value === value);
      chips.push({ key: dimension.key, value, label: option?.label ?? value });
    });
  });

  if (chips.length === 0) {
    if (empty === undefined) {
      return (
        <span className="text-[12px] text-muted-foreground">未筛选，显示全部</span>
      );
    }
    return <>{empty}</>;
  }

  const perDimension = new Map<string, number>();
  chips.forEach((chip) =>
    perDimension.set(chip.key, (perDimension.get(chip.key) ?? 0) + 1),
  );

  return (
    <>
      {[...perDimension.entries()].map(([key, count]) => {
        const dimension = dimensions.find((item) => item.key === key);
        if (!dimension) return null;

        if (count > 3) {
          return (
            <button
              key={`fold-${key}`}
              type="button"
              onClick={() => onChange(key, [])}
              title={`清除「${dimension.label}」的 ${count} 个筛选`}
              className="inline-flex items-center gap-1 rounded-sm border border-primary/30 bg-secondary px-1.5 py-0.5 text-[11.5px] text-secondary-foreground transition-colors hover:bg-secondary/70"
            >
              {dimension.label}：已选 {count} 项
              <X className="size-3" />
            </button>
          );
        }

        return chips
          .filter((chip) => chip.key === key)
          .map((chip) => (
            <button
              key={`${chip.key}:${chip.value}`}
              type="button"
              onClick={() =>
                onChange(
                  chip.key,
                  (selection[chip.key] ?? []).filter((value) => value !== chip.value),
                )
              }
              title={`移除筛选「${chip.label}」`}
              className="inline-flex items-center gap-1 rounded-sm border border-border bg-background px-1.5 py-0.5 text-[11.5px] text-foreground/80 transition-colors hover:border-destructive/40 hover:text-destructive"
            >
              {chip.label}
              <X className="size-3" />
            </button>
          ));
      })}
    </>
  );
}

/** 结果区上方的活动条件条。**常驻**且每个值可单独移除（m4 §3.3 硬要求）。 */
export function ActiveFilterBar({
  dimensions,
  selection,
  onChange,
  total,
  extraChips,
  emptyLabel,
}: {
  dimensions: SidebarDimension[];
  selection: FilterSelection;
  onChange: (key: string, values: string[]) => void;
  total: number;
  /** 非维度筛选的可移除标签（由调用方拼装，因为它们各自形态不同）。 */
  extraChips?: { key: string; label: string; onRemove: () => void }[];
  /**
   * 无任何活动条件时，摘要位置显示的文案（调用方按自己的视图写，如「采集时间 09-28–09-30」）。
   * 不传则沿用默认的「未筛选，显示全部」，其它页面行为不变。
   * 只要还有 extraChips，就不显示这段文案 —— 否则会出现「未筛选」与筛选标签并存的矛盾。
   */
  emptyLabel?: ReactNode;
}) {
  const hasExtraChips = (extraChips?.length ?? 0) > 0;
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="text-[12px] text-muted-foreground">
        命中 <span className="font-medium tabular-nums text-foreground">{total}</span> 条
      </span>
      <span className="text-border">|</span>
      <Chips
        dimensions={dimensions}
        selection={selection}
        onChange={onChange}
        empty={
          emptyLabel === undefined ? undefined : hasExtraChips ? null : emptyLabel
        }
      />
      {extraChips?.map((chip) => (
        <button
          key={chip.key}
          type="button"
          onClick={chip.onRemove}
          title={`移除筛选「${chip.label}」`}
          className="inline-flex items-center gap-1 rounded-sm border border-border bg-background px-1.5 py-0.5 text-[11.5px] text-foreground/80 transition-colors hover:border-destructive/40 hover:text-destructive"
        >
          {chip.label}
          <X className="size-3" />
        </button>
      ))}
    </div>
  );
}

/**
 * 顶部展开面板里的**维度 chips**（多选，带条数）—— 横向排列、点一下切换。
 *
 * 与左侧竖排的差别是空间换法：竖排有整列宽度，可以画占比填充条；
 * 顶部 chips 只有一行高度，因此条数写成行内数字，放弃填充条。
 * 但「条数来自 facets、点下去就是那个数」这个承诺两边一致。
 *
 * 缺失桶（`isMissing`）用斜体 + 虚线小方块区分 —— 它不是正常值，
 * 而是「该维度上没取到值」的那一批（是否可点由调用方决定）。
 */
export function DimensionChipGroup({
  dimension,
  selected,
  onToggle,
}: {
  dimension: SidebarDimension;
  selected: string[];
  onToggle: (value: string) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {dimension.options.map((option) => {
        const on = selected.includes(option.value);
        return (
          <button
            key={option.value}
            type="button"
            role="option"
            aria-selected={on}
            onClick={() => onToggle(option.value)}
            title={`${option.label}：${option.count} 条`}
            className={cn(
              "inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[12px] transition-colors",
              option.isMissing ? "italic" : "",
              on
                ? "border-primary/40 bg-primary/10 font-medium text-primary"
                : "border-border text-foreground/75 hover:border-primary/30 hover:text-foreground",
            )}
          >
            {option.isMissing ? (
              <span className="grid size-3 shrink-0 place-items-center rounded-[3px] border border-dashed border-current" />
            ) : null}
            <span className="truncate">{option.label}</span>
            <span
              className={cn(
                "shrink-0 tabular-nums text-[11px]",
                on ? "text-primary/80" : "text-muted-foreground",
              )}
            >
              {option.count}
            </span>
          </button>
        );
      })}
      {selected.length > 0 ? (
        <button
          type="button"
          onClick={() => selected.forEach((v) => onToggle(v))}
          className="inline-flex items-center gap-0.5 rounded-md px-1.5 py-1 text-[11.5px] text-muted-foreground transition-colors hover:text-destructive"
          title="清空该维度"
        >
          <X className="size-3" />
          清空
        </button>
      ) : null}
    </div>
  );
}

/**
 * 把后端的 facets 响应转成筛选维度。
 *
 * `value: null`（缺失桶）在这里换成 `MISSING_VALUE` 哨兵 —— 它要当 React key，
 * 不能是 null。转换只做一次、集中在这里，避免各页面各写一遍而漏掉其中一处。
 */
export function toSidebarDimensions(
  dimensions: {
    key: string;
    label: string;
    options: { value: string | null; label: string; count: number; is_missing?: boolean }[];
    max_count: number;
    multi_valued?: boolean;
    note?: string | null;
  }[],
  allLabels: Record<string, string>,
): SidebarDimension[] {
  return dimensions.map((dimension) => ({
    key: dimension.key,
    label: dimension.label,
    allLabel: allLabels[dimension.key] ?? `全部${dimension.label}`,
    options: dimension.options.map((option) => ({
      value: option.value ?? MISSING_VALUE,
      label: option.label,
      count: option.count,
      isMissing: option.is_missing,
    })),
    maxCount: dimension.max_count,
    multiValued: dimension.multi_valued,
    note: dimension.note,
  }));
}
