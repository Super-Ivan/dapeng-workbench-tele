import { AlertTriangle, ArrowRight, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";

import type { StageChangeInput, OpportunityStage } from "@/api/opportunities";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { OPPORTUNITY_STAGE_LABEL, isStageRollback, labelOf } from "@/lib/format";

/**
 * 阶段变更确认框 —— 三条等价操作路径（拖拽 / 「推进 →」/ 进度条）共用同一个对话框。
 *
 * 三处规则在此收口，缺一个都会让别的路径出现不一致：
 *
 * 1. **回退必须填备注**：`note` 未填时确认按钮**禁用**（PRD §4.2）。
 *    前端先判一次是为了不让用户点进一个注定 400 的操作；后端仍是最终裁决方。
 * 2. **推进至「签约录单」时的两个软提示**：实际金额为空 → 「建议填写实际签约金额」；
 *    预计金额也为空 → 「建议补充预计金额」。**都不阻止流转** ——
 *    不填则详情页标记「金额待补」，而不是把用户卡在这里填一个还不存在的数据。
 * 3. **标记丢单**：`note` 即丢单原因，**选填**。这里不逼用户写，
 *    因为丢单时人往往正忙着收尾，强制填写只会让备注栏出现"无""已知"这类废话。
 */
export function StageChangeDialog({
  open,
  onOpenChange,
  currentStage,
  targetStage,
  estAmount,
  actualAmount,
  pending,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  currentStage: string;
  targetStage: string | null;
  estAmount: number | null;
  actualAmount: number | null;
  pending: boolean;
  onConfirm: (payload: StageChangeInput) => void;
}) {
  const [note, setNote] = useState("");
  const [actualDraft, setActualDraft] = useState("");

  const rollback = targetStage !== null && isStageRollback(currentStage, targetStage);
  const toSign = targetStage === "sign";
  const toLost = targetStage === "lost";

  // 每次重新打开或换了目标阶段都清空 —— 否则上一次回退写的原因会跟着带到下一次，
  // 那种"备注莫名其妙已经填好了"的体验比让用户多打几个字糟糕得多。
  useEffect(() => {
    if (!open) return;
    setNote("");
    setActualDraft("");
  }, [open, targetStage]);

  const noteMissing = rollback && note.trim() === "";

  function handleConfirm() {
    if (targetStage === null || noteMissing) return;
    const payload: StageChangeInput = {
      to_stage: targetStage as OpportunityStage,
      note: note.trim() || null,
    };
    // 只在「推进至签约录单」时接受补录实际金额 —— 其它阶段带这个字段没有意义
    if (toSign && actualDraft.trim() !== "") {
      payload.actual_amount = Number(actualDraft);
    }
    onConfirm(payload);
  }

  const title = rollback
    ? `回退至「${labelOf(OPPORTUNITY_STAGE_LABEL, targetStage)}」`
    : toLost
      ? `标记为「${labelOf(OPPORTUNITY_STAGE_LABEL, targetStage)}」`
      : `推进至「${labelOf(OPPORTUNITY_STAGE_LABEL, targetStage)}」`;

  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      tone={rollback || toLost ? "destructive" : "default"}
      title={title}
      description={
        rollback
          ? `确认将商机从「${labelOf(OPPORTUNITY_STAGE_LABEL, currentStage)}」回退至「${labelOf(OPPORTUNITY_STAGE_LABEL, targetStage)}」？回退属于反常操作，需要一句话说明原因。`
          : toLost
            ? "标记丢单后该商机不再出现在看板在途列，可在「含已结束」中查看。丢单原因选填。"
            : undefined
      }
      confirmLabel={rollback ? "确认回退" : toLost ? "确认丢单" : "确认推进"}
      confirmDisabled={noteMissing}
      pending={pending}
      onConfirm={handleConfirm}
    >
      <div className="flex flex-col gap-3">
        <div className="flex items-center gap-2 rounded-md border border-border bg-muted/35 px-2.5 py-1.5 text-[12.5px]">
          {rollback ? (
            <RotateCcw className="size-3.5 shrink-0 text-destructive" />
          ) : (
            <ArrowRight className="size-3.5 shrink-0 text-muted-foreground" />
          )}
          <span className="text-muted-foreground">
            {labelOf(OPPORTUNITY_STAGE_LABEL, currentStage)}
          </span>
          <ArrowRight className="size-3 text-muted-foreground" />
          <span className="font-medium">{labelOf(OPPORTUNITY_STAGE_LABEL, targetStage)}</span>
        </div>

        <div className="flex flex-col gap-1.5">
          <label htmlFor="stage-note" className="flex items-center gap-1.5 text-[13px] font-medium">
            阶段备注
            {rollback ? (
              <span className="text-destructive">必填</span>
            ) : (
              <span className="text-muted-foreground">选填</span>
            )}
          </label>
          <Textarea
            id="stage-note"
            rows={2}
            value={note}
            placeholder={
              rollback ? "为什么回退？（时间线会记录这句话）" : toLost ? "丢单原因（选填）" : "补充说明（选填）"
            }
            onChange={(event) => setNote(event.target.value)}
          />
          {rollback && note.trim() === "" ? (
            <p className="flex items-center gap-1 text-[12px] text-destructive">
              <AlertTriangle className="size-3" />
              回退必须说明原因
            </p>
          ) : null}
        </div>

        {toSign ? (
          <div className="flex flex-col gap-2 rounded-md border border-amber-200 bg-amber-50/60 px-3 py-2">
            <p className="flex items-center gap-1.5 text-[12.5px] text-amber-800">
              <AlertTriangle className="size-3.5 shrink-0" />
              {estAmount === null
                ? "该商机还没填预计金额，建议补充预计金额"
                : "建议填写实际签约金额"}
            </p>
            {actualAmount === null ? (
              <div className="flex flex-col gap-1.5">
                <label htmlFor="stage-actual" className="text-[12.5px] text-amber-900">
                  实际签约金额（万元）
                </label>
                <Input
                  id="stage-actual"
                  type="number"
                  min={0}
                  step="0.1"
                  className="w-[160px] bg-background"
                  value={actualDraft}
                  placeholder="留空则标记「金额待补」"
                  onChange={(event) => setActualDraft(event.target.value)}
                />
              </div>
            ) : (
              <p className="text-[12px] text-amber-900/80">已填实际金额 {actualAmount} 万元，可稍后在编辑页调整。</p>
            )}
          </div>
        ) : null}
      </div>
    </ConfirmDialog>
  );
}
