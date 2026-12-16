import { ChevronDown } from "lucide-react";

import type { OpportunityListItem, StageColumn } from "@/api/opportunities";
import { OpportunityCard } from "@/components/opportunities/OpportunityCard";
import { OPPORTUNITY_STAGE_LABEL, labelOf } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 分组锚点 id —— 漏斗总览条点击后据此滚动定位（与看板列共用一个 id 规则）。 */
export const stageAnchorId = (stage: string) => `opp-stage-${stage}`;

/** 末端列：窄屏默认折叠，与桌面端一致（它是成交率复盘的分母，折叠 ≠ 隐藏）。 */
const TERMINAL_STAGES = new Set(["lost"]);

/**
 * 窄屏默认展开哪些阶段。
 *
 * 规则：**有卡片的在途阶段，最多展开两个**。
 * 「全展开」等于把「一屏放不下」从横向原样挪到纵向，问题没解决；展开 1–2 个能装下
 * 当前真正有活的阶段，其余收成一行「阶段名 + 条数」等用户点开。
 * 末端（丢单和归档）即使有卡片也默认收起 —— 它在复盘时才看，不在日常推进路径上。
 * 成交（签约录单 / 交付实施）不算末端：签约录单是刚成交、交付实施是正在履约，都在推进路径上。
 */
export function defaultMobileExpanded(columns: StageColumn[]): Set<string> {
  return new Set(
    columns
      .filter((column) => !TERMINAL_STAGES.has(column.stage) && column.items.length > 0)
      .slice(0, 2)
      .map((column) => column.stage),
  );
}

/**
 * 窄屏「按阶段纵向分组列表」。
 *
 * ## 为什么不是把横向看板缩小
 *
 * 手机上一列 240px、6 列要横向拖 2 屏多，拖到「交付实施」时已经想不起「签约录单」有几个 ——
 * 横向拖动在窄屏上是**逐列丢失上下文**的操作。纵向分组把 6 个阶段变成 6 行可折叠段，
 * 每个表头都带**阶段名 + 条数 + 金额小计 +「N 条未填」**（与看板列头同口径，不变量 #3），
 * 收起来也看得见水位；展开哪一组、屏上有几组，完全由内容决定，不靠手势记忆。
 *
 * ## 与桌面端的共同点（刻意保持一致）
 *
 * - 恒定 6 组、顺序 `lead → … → lost`，空组也保留、可展开（不变量 #1）；
 * - 丢单和归档组同样的虚线弱化（不变量 #2）；
 * - 空组文案仍区分「在途 / 全部」两种范围；
 * - 卡片复用同一个 `OpportunityCard`，只是不带拖拽（触屏无原生拖放，靠「推进 →」兜底）。
 */
export function OpportunityMobileStageList({
  columns,
  scope,
  expanded,
  onToggle,
  onAdvance,
}: {
  columns: StageColumn[];
  scope: "in_progress" | "all";
  /** 当前展开的阶段集合（受控 —— 展开态由页面持有，好让漏斗点击也能展开）。 */
  expanded: ReadonlySet<string>;
  onToggle: (stage: string) => void;
  onAdvance: (item: OpportunityListItem) => void;
}) {
  return (
    <div className="flex flex-col gap-2">
      {columns.map((column) => {
        const isLost = column.stage === "lost";
        const isOpen = expanded.has(column.stage);
        const fullLabel = labelOf(OPPORTUNITY_STAGE_LABEL, column.stage);

        return (
          <section
            key={column.stage}
            id={stageAnchorId(column.stage)}
            // 漏斗点击后 `scrollIntoView`：给顶部吸顶的漏斗条留出空间，避免刚滚到就被挡住
            className={cn(
              "scroll-mt-16 overflow-hidden rounded-md border",
              isLost ? "border-dashed border-border/70 bg-muted/10" : "border-border bg-muted/25",
            )}
          >
            <button
              type="button"
              onClick={() => onToggle(column.stage)}
              aria-expanded={isOpen}
              className="flex w-full items-center gap-2 px-3 py-2.5 text-left transition-colors hover:bg-accent"
            >
              <ChevronDown
                className={cn(
                  "size-4 shrink-0 text-muted-foreground transition-transform",
                  isOpen ? "" : "-rotate-90",
                )}
              />
              <span className={cn("text-[13.5px] font-medium", isLost && "text-muted-foreground")}>
                {fullLabel}
              </span>
              {/* 收起时也完整给出四项水位信息（与看板列头同口径） */}
              <span className="ml-auto flex flex-wrap items-baseline justify-end gap-x-2 text-[12px] text-muted-foreground">
                <span className="font-medium tabular-nums text-foreground/80">{column.count} 条</span>
                <span className="tabular-nums">小计 {column.amount_sum}万</span>
                {column.amount_missing > 0 ? (
                  <span className="text-amber-700">{column.amount_missing} 条未填</span>
                ) : null}
              </span>
            </button>

            {isOpen ? (
              <div className="flex flex-col gap-2 border-t border-border/70 p-2.5">
                {column.items.length === 0 ? (
                  <p className="py-3 text-center text-[12px] text-muted-foreground">
                    {scope === "in_progress" ? "暂无商机（切换『全部』查看）" : "暂无商机"}
                  </p>
                ) : (
                  column.items.map((item) => (
                    <OpportunityCard key={item.id} item={item} onAdvance={onAdvance} />
                  ))
                )}
              </div>
            ) : null}
          </section>
        );
      })}
    </div>
  );
}
