import { ChevronRight } from "lucide-react";

import { STAGE_PROGRESS_ORDER, OPPORTUNITY_STAGE_LABEL, labelOf } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 6 阶段横向进度条（详情页）。点击任意阶段即请求流转 ——
 * 回退与丢单的二次确认由调用方通过同一个 `StageChangeDialog` 完成，
 * 这里只负责"选哪个阶段"。
 *
 * **「丢单和归档」要特殊处理**：它在序号上排最后（这样"标记丢单"才不算回退），
 * 但业务上它是条**旁路终态**、不是流程的终点。若照序号把前几格标成"已完成"，
 * 会让人误以为这个商机一路走完了全流程 —— 与事实相反。
 */
export function StageProgressBar({
  currentStage,
  disabled = false,
  onSelect,
}: {
  currentStage: string;
  disabled?: boolean;
  onSelect: (stage: string) => void;
}) {
  const currentIndex = STAGE_PROGRESS_ORDER.indexOf(
    currentStage as (typeof STAGE_PROGRESS_ORDER)[number],
  );
  const isLost = currentStage === "lost";

  return (
    <div className="flex flex-wrap items-stretch gap-1">
      {STAGE_PROGRESS_ORDER.map((stage, index) => {
        const isCurrent = stage === currentStage;
        // 丢单时不回标"已完成"：见组件说明
        const isPassed = !isLost && currentIndex >= 0 && index < currentIndex;
        const isLostCell = stage === "lost";

        return (
          <button
            key={stage}
            type="button"
            disabled={disabled || isCurrent}
            title={isCurrent ? "当前阶段" : `变更为「${labelOf(OPPORTUNITY_STAGE_LABEL, stage)}」`}
            onClick={() => onSelect(stage)}
            className={cn(
              "flex flex-1 items-center justify-center gap-1 rounded-md border px-2 py-1.5 text-[12.5px] transition-colors",
              // 丢单格与流程格之间留一道缝，视觉上表明它是另一条路
              isLostCell && "ml-1.5 border-dashed",
              isCurrent
                ? isLostCell
                  ? "border-destructive/40 bg-destructive/10 font-medium text-destructive"
                  : "border-primary/40 bg-secondary font-medium text-secondary-foreground"
                : isPassed
                  ? "border-primary/20 bg-secondary/50 text-foreground/70 hover:bg-secondary"
                  : "border-border bg-background text-muted-foreground hover:bg-accent hover:text-accent-foreground",
              disabled && "cursor-not-allowed opacity-60",
            )}
          >
            <span className="truncate">{labelOf(OPPORTUNITY_STAGE_LABEL, stage)}</span>
            {index < STAGE_PROGRESS_ORDER.length - 1 && !isLostCell ? (
              <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
            ) : null}
          </button>
        );
      })}
    </div>
  );
}
