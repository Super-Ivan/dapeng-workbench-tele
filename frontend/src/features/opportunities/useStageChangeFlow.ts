import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";

import { opportunityApi, type OpportunityListItem, type StageChangeInput, type OpportunityStage } from "@/api/opportunities";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { OPPORTUNITY_STAGE_LABEL, isStageRollback, labelOf } from "@/lib/format";

/**
 * 阶段流转的统一入口 —— 看板（拖拽 / 「推进 →」）、列表、详情页进度条**共用**这一份判定。
 *
 * ## 为什么必须共用
 *
 * PRD §4.2 有三条等价操作路径。如果每条路径各写一遍"什么时候弹确认框"，
 * 早晚会出现「拖拽能直接回退、进度条却要求填备注」这类不一致 ——
 * 用户无法建立稳定预期，而这类不一致极难在自测时发现。
 *
 * ## 判定规则
 *
 * | 目标 | 处理 |
 * |------|------|
 * | 前进（非签约） | **直接流转**，不弹框（PRD：正向操作不需要解释） |
 * | 前进至「签约」 | 弹框，为了给出「建议填写实际签约金额」的提示与补录位 |
 * | 回退 | 弹框，备注**必填**，未填时确认按钮禁用 |
 * | 标记丢单 | 弹框，备注选填（即丢单原因） |
 *
 * 原地不动直接忽略 —— 拖到当前列不该产生一条"变更记录"。
 */
export function useStageChangeFlow() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const [pending, setPending] = useState<{
    id: number;
    currentStage: string;
    targetStage: string;
    estAmount: number | null;
    actualAmount: number | null;
  } | null>(null);

  function invalidate() {
    // 阶段变更会同时影响：看板、列表、角标、该商机详情、客户详情页的商机区
    void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    void queryClient.invalidateQueries({ queryKey: ["opportunity"] });
    void queryClient.invalidateQueries({ queryKey: ["opportunity-badge"] });
    void queryClient.invalidateQueries({ queryKey: ["customer"] });
  }

  const mutation = useMutation({
    mutationFn: ({ id, payload }: { id: number; payload: StageChangeInput }) =>
      opportunityApi.changeStage(id, payload),
    onSuccess: (data, variables) => {
      const label = labelOf(OPPORTUNITY_STAGE_LABEL, variables.payload.to_stage);
      // 「金额待补」不是错误，是一句提醒 —— 用 info 而非 error
      if (data.amount_pending) {
        toast.info(`已变更为「${label}」，实际金额待补`);
      } else {
        toast.success(`已变更为「${label}」`);
      }
      setPending(null);
      invalidate();
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "阶段变更失败，请重试");
      // 不关闭弹框：后端拒绝的原因（如备注不合规）需要用户就地修正后重试
    },
  });

  const run = useCallback(
    (id: number, targetStage: string, payload: StageChangeInput) => {
      mutation.mutate({ id, payload: { ...payload, to_stage: targetStage as OpportunityStage } });
    },
    [mutation],
  );

  /** 请求把商机流转到 `targetStage`。按上表决定"直接改"还是"先弹框"。 */
  const requestStageChange = useCallback(
    (item: Pick<OpportunityListItem, "id" | "stage" | "est_amount" | "actual_amount">, targetStage: string) => {
      if (targetStage === item.stage) return; // 原地不动

      const needsDialog =
        isStageRollback(item.stage, targetStage) || targetStage === "sign" || targetStage === "lost";

      if (!needsDialog) {
        run(item.id, targetStage, { to_stage: targetStage as OpportunityStage, note: null });
        return;
      }

      setPending({
        id: item.id,
        currentStage: item.stage,
        targetStage,
        estAmount: item.est_amount,
        actualAmount: item.actual_amount,
      });
    },
    [run],
  );

  return {
    requestStageChange,
    isChanging: mutation.isPending,
    /** 展开到 `<StageChangeDialog {...} />` 上。`open` 由内部状态决定，无需调用方传。 */
    dialogProps: {
      open: pending !== null,
      onOpenChange: (open: boolean) => {
        if (!open) setPending(null);
      },
      currentStage: pending?.currentStage ?? "lead",
      targetStage: pending?.targetStage ?? null,
      estAmount: pending?.estAmount ?? null,
      actualAmount: pending?.actualAmount ?? null,
      pending: mutation.isPending,
      onConfirm: (payload: StageChangeInput) => {
        if (!pending) return;
        run(pending.id, pending.targetStage, payload);
      },
    },
  };
}
