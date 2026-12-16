import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";

import { monitorApi } from "@/api/monitor";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";

/**
 * 手动采集按钮（m4 §4.1）。
 *
 * ## 三个必须做对的点
 *
 * 1. **轮询的是预创建的 `run_id`**。工作台先在库里建好批次再把 id 交给采集执行器，
 *    所以受理响应里就有可轮询的 id —— 不需要再造一个 `task_id`，
 *    也就不会出现"任务已受理但批次还没建"这个无意义的中间态。
 *    间隔 3 秒取自 PRD §4.1 的明文规定。
 *
 * 2. **先判互斥再检查入口**。后端已按此顺序实现：已有批次在跑 → 409；
 *    未配置采集执行入口 → 503。这里把两种失败都原样展示后端文案，
 *    不改成"采集失败，请重试"——503 的原文说明了是**本机没接执行器**，
 *    而那是运维该处理的事，与"稍后重试"完全是两回事。
 *
 * 3. **终态后刷新所有片区动态的查询**。批次完成意味着事件、统计、状态页全都变了；
 *    只刷新当前页会让用户切到采集状态页时看到旧的批次表。
 */
const POLL_INTERVAL_MS = 3000;

export function ManualIngestButton({
  disabled,
  runningRunId,
  onFinished,
}: {
  /** 外部已知有批次在跑时置灰（来自 `/monitor/latest` 的 `pipeline_running`）。 */
  disabled?: boolean;
  runningRunId?: number | null;
  onFinished?: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [runId, setRunId] = useState<number | null>(null);

  useEffect(() => {
    setRunId(runningRunId ?? null);
  }, [runningRunId]);

  const startMutation = useMutation({
    mutationFn: () => monitorApi.runPipeline({ slot: "ad_hoc" }),
    onSuccess: (data) => {
      setRunId(data.run_id);
      toast.info(data.message);
      queryClient.invalidateQueries({ queryKey: ["monitor"] });
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "触发采集失败，请稍后重试");
    },
  });

  const statusQuery = useQuery({
    queryKey: ["monitor", "pipeline", runId],
    queryFn: () => monitorApi.pipelineStatus(runId as number),
    enabled: runId !== null,
    refetchInterval: (query) => (query.state.data?.is_terminal ? false : POLL_INTERVAL_MS),
  });

  const status = statusQuery.data;

  // 轮询到终态：提示结果并整体刷新。用 status 作为依赖，同一批次只处理一次。
  useEffect(() => {
    if (!status || !status.is_terminal) return;
    if (status.status === "failed") toast.error(status.message);
    else toast.success(status.message);
    setRunId(null);
    queryClient.invalidateQueries({ queryKey: ["monitor"] });
    onFinished?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [status?.run_id, status?.status]);

  const busy = startMutation.isPending || (runId !== null && !status?.is_terminal);

  return (
    <div className="flex items-center gap-2">
      <Button
        size="sm"
        variant="outline"
        disabled={disabled || busy}
        onClick={() => startMutation.mutate()}
      >
        {busy ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
        {busy ? "采集中…" : "手动采集"}
      </Button>
      {busy && status ? (
        <span className="text-[12px] text-muted-foreground">{status.message}</span>
      ) : null}
    </div>
  );
}
