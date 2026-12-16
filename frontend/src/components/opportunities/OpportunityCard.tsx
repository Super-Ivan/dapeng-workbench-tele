import { CornerDownRight } from "lucide-react";
import type { DragEvent } from "react";
import { Link } from "react-router-dom";

import type { OpportunityListItem } from "@/api/opportunities";
import { AmountCell, OpportunityAlertBadges } from "@/components/common/badges";
import { Button } from "@/components/ui/button";
import { OPPORTUNITY_STAGE_LABEL, formatDate, labelOf, nextStageOf } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 商机看板卡片（精简版）。
 *
 * ## 只留三项，其余收进悬浮提示
 *
 * 卡片的职责是**在阶段列里被扫读并推进**，不是承载全部字段。因此常驻信息压到最小集：
 *
 * 1. **是哪条商机** —— `客户名 · 商机标题`（一整行，`truncate`；完整文本见 `title` 悬浮提示）；
 * 2. **预计金额** —— 金额非必填，`null` 显示 `—`；阶段为「签约录单」却为空时补一个琥珀色「待补」，
 *    避免把缺口渲染成 0 而让人误以为合计完整；
 * 3. **超期 / 今日 / 停滞标记** —— 判定与口径完全不变（沿用 `OpportunityAlertBadges`）。
 *
 * 下一步行动与日期、来源徽章、负责人、阶段标签都从卡片上移走（详情页已有）。
 * 但**移走不等于删掉**：它们的值全部拼进外层的 `title`，鼠标悬停即可看到；
 * 触屏没有悬停，这些信息在详情页完整呈现。
 *
 * ## 怎么保证「仍能识别是哪个商机」
 *
 * 同一客户可能有多条商机，只显示客户名会分不清。所以识别行始终是
 * **客户名 + 标题**：客户名作锚点（字重正常），标题紧随其后（次色、同排）。
 * 单行放不下时整行截断，完整「客户名 · 标题」在 `title` 里，点击整行走进详情页。
 *
 * ## 两条不能动的行为
 *
 * - 整条识别行是 `Link`；「推进 →」按钮**必须 `preventDefault` + `stopPropagation`**，
 *   否则点推进就跳详情，用户会以为按钮坏了。
 * - `draggable` 与拖拽回调保留 —— 桌面端拖拽流转不能丢；窄屏列表以 `draggable=false` 复用，
 *   触屏靠「推进 →」兜底（原生 HTML5 拖放在移动端没有事件）。
 */
export function OpportunityCard({
  item,
  draggable = false,
  onAdvance,
  onDragStart,
  onDragEnd,
}: {
  item: OpportunityListItem;
  draggable?: boolean;
  onAdvance?: (item: OpportunityListItem) => void;
  onDragStart?: (event: DragEvent<HTMLDivElement>, item: OpportunityListItem) => void;
  onDragEnd?: () => void;
}) {
  const nextStage = nextStageOf(item.stage);
  const hasAlert = item.action_overdue_days !== null || item.action_is_today || item.is_stalled;
  const customerLabel = item.customer_deleted
    ? (item.customer_name ?? "关联客户已删除")
    : (item.customer_name ?? "—");

  // 从卡片上移走的信息在这里合流：桌面端悬停仍可读到，触屏以详情页为准
  const hoverDetail = [
    item.title,
    `客户：${customerLabel}`,
    item.owner_manager_name ? `负责人：${item.owner_manager_name}` : null,
    item.next_action_date
      ? `下一步：${formatDate(item.next_action_date)}${item.next_action ? ` · ${item.next_action}` : ""}`
      : item.next_action
        ? `下一步：${item.next_action}`
        : null,
    item.est_close_date ? `预计签约：${formatDate(item.est_close_date)}` : null,
    `来源：${item.source_kind_label}`,
  ]
    .filter(Boolean)
    .join("\n");

  return (
    <div
      draggable={draggable}
      onDragStart={(event) => {
        if (!draggable) return;
        event.dataTransfer.setData("text/plain", String(item.id));
        event.dataTransfer.effectAllowed = "move";
        onDragStart?.(event, item);
      }}
      onDragEnd={onDragEnd}
      title={hoverDetail}
      className={cn(
        "group rounded-md border border-border bg-background p-2 transition-shadow",
        draggable && "cursor-grab active:cursor-grabbing hover:shadow-sm",
      )}
    >
      {/* 识别行：客户名 · 标题 —— 保证同客户多商机也能分辨 */}
      <Link to={`/opportunities/${item.id}`} className="block">
        <div className="truncate text-[12.5px] leading-snug">
          <span className={cn("font-medium text-foreground", item.customer_deleted && "text-muted-foreground")}>
            {customerLabel}
          </span>
          {item.title ? <span className="text-muted-foreground"> · {item.title}</span> : null}
        </div>
      </Link>

      <div className="mt-1.5 flex items-center justify-between gap-2">
        <span className="text-[12.5px] font-medium text-foreground/85">
          <AmountCell value={item.est_amount} />
          {item.amount_pending ? (
            <span className="ml-1 text-[11px] text-amber-700" title="阶段为「签约录单」但实际金额为空">
              待补
            </span>
          ) : null}
        </span>

        {nextStage && onAdvance ? (
          <Button
            variant="ghost"
            size="sm"
            className="h-6 gap-0.5 px-1.5 text-[12px] text-primary hover:bg-secondary"
            title={`推进至「${labelOf(OPPORTUNITY_STAGE_LABEL, nextStage)}」`}
            onClick={(event) => {
              // 必须阻止冒泡：不拦就可能触发外层的拖拽/导航语义
              event.preventDefault();
              event.stopPropagation();
              onAdvance(item);
            }}
          >
            推进
            <CornerDownRight className="size-3" />
          </Button>
        ) : null}
      </div>

      {hasAlert ? (
        <div className="mt-1 flex flex-wrap items-center gap-1">
          <OpportunityAlertBadges
            actionOverdueDays={item.action_overdue_days}
            actionIsToday={item.action_is_today}
            isStalled={item.is_stalled}
            stalledDays={item.stalled_days}
          />
        </div>
      ) : null}
    </div>
  );
}
