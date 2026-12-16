import { useMutation } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { useEffect, useState } from "react";

import { monitorApi, type ToOpportunityResult } from "@/api/monitor";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import { FormField } from "@/components/common/FormField";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { IN_PROGRESS_STAGES, OPPORTUNITY_STAGE_LABEL } from "@/lib/format";

/**
 * 信号转商机对话框（m4 §4.3）。
 *
 * ## 为什么不是"跳到 M3 的新增商机页并预填"
 *
 * §4.3 流程图写的是「打开商机创建表单（复用 M3 的新增商机页）」，但§4.3 的约束与验收 9
 * 都要求商机带上 `source_event_id` —— 而 M3 的 `POST /api/opportunities` 入参里
 * 这个字段**明确不让前端填**（它是 M4 接口从路径带出来的，见 `OpportunityCreate` 注释）。
 * 若走 M3 那个接口创建，商机就不会挂来源信号，「已转为商机」的回链会直接断掉。
 *
 * 因此这里用 M4 的 `POST /api/monitor/events/{id}/to-opportunity`：
 * 它内部复用 `services.opportunity.create_opportunity`（阶段留痕、重名检测、审计
 * 三件事与 M3 完全一致），只是把 `source_event_id` 补上。这也是后端设计该接口的意图。
 * → 与 §4.3 流程图的字面表述有出入，已记入待同步文档清单。
 *
 * ## 「已转过」不是错误
 *
 * 后端在事件已转过商机时返回 `created=false` + 既有商机 id + 一句含商机名的文案。
 * 这里直接展示后端给的文案并允许跳转，**不报错**（§6 异常表：提示 + 跳转，无需操作）。
 */
export function ConvertToOpportunityDialog({
  open,
  eventId,
  eventTitle,
  defaultCustomerId,
  onClose,
  onCreated,
}: {
  open: boolean;
  eventId: number | null;
  eventTitle: string;
  defaultCustomerId: number | null;
  onClose: () => void;
  /** 创建成功或已存在时回调，由调用方决定跳转。 */
  onCreated: (result: ToOpportunityResult) => void;
}) {
  const toast = useToast();
  const [customerId, setCustomerId] = useState<number | null>(defaultCustomerId);
  const [title, setTitle] = useState(eventTitle);
  const [stage, setStage] = useState("lead");
  const [estAmount, setEstAmount] = useState("");
  const [result, setResult] = useState<ToOpportunityResult | null>(null);

  useEffect(() => {
    if (!open) return;
    setCustomerId(defaultCustomerId);
    setTitle(eventTitle);
    setStage("lead");
    setEstAmount("");
    setResult(null);
  }, [open, defaultCustomerId, eventTitle]);

  const mutation = useMutation({
    mutationFn: () =>
      monitorApi.toOpportunity(eventId as number, {
        customer_id: customerId as number,
        // 空字符串要转成 undefined，否则后端会把空标题当作"留空取事件标题"的反面
        title: title.trim() === eventTitle.trim() ? undefined : title.trim() || undefined,
        stage: stage as never,
        est_amount: estAmount === "" ? null : Number(estAmount),
      }),
    onSuccess: (data) => {
      if (data.created) {
        toast.success("已由片区动态信号创建商机");
        onCreated(data);
        return;
      }
      // 已转过：不是错误，展示后端文案并提供跳转
      setResult(data);
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "转为商机失败，请稍后重试");
    },
  });

  const canSubmit = customerId !== null && !mutation.isPending;

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>转为商机</DialogTitle>
        </DialogHeader>

        {result ? (
          <div className="flex flex-col gap-3">
            <p className="text-[13px] text-foreground/85">{result.message}</p>
            <DialogFooter>
              <Button variant="outline" size="sm" onClick={onClose}>
                知道了
              </Button>
              <Button size="sm" onClick={() => onCreated(result)}>
                前往商机详情
              </Button>
            </DialogFooter>
          </div>
        ) : (
          <>
            <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-[12.5px] leading-relaxed text-foreground/80">
              来源信号：
              <span className="font-medium text-foreground"> {eventTitle}</span>
            </p>

            <div className="flex flex-col gap-3">
              <FormField label="关联客户" required htmlFor="convert-customer">
                <CustomerPicker
                  id="convert-customer"
                  value={customerId}
                  onChange={setCustomerId}
                  placeholder="搜索客户名称或直销编码"
                />
              </FormField>

              <FormField
                label="商机名称"
                htmlFor="convert-title"
                hint="默认取事件标题，可改；留空或与标题相同即用事件标题（超长由后端截断到 100 字）"
              >
                <Input
                  id="convert-title"
                  value={title}
                  onChange={(event) => setTitle(event.target.value)}
                  maxLength={100}
                />
              </FormField>

              <div className="grid grid-cols-2 gap-3">
                <FormField label="初始阶段" htmlFor="convert-stage">
                  <Select
                    id="convert-stage"
                    value={stage}
                    onChange={(event) => setStage(event.target.value)}
                  >
                    {/* 阶段精简（2026-09-22）后不能再硬编码：proposal / contract / done 已废弃，
                        写死会让选项显示空白、选中还会把废弃值发给后端（422）。改为引用唯一来源。 */}
                    {[...IN_PROGRESS_STAGES].map((value) => (
                      <option key={value} value={value}>
                        {OPPORTUNITY_STAGE_LABEL[value]}
                      </option>
                    ))}
                  </Select>
                </FormField>

                <FormField label="预计金额（万元）" htmlFor="convert-amount">
                  <Input
                    id="convert-amount"
                    type="number"
                    min={0}
                    step="0.1"
                    value={estAmount}
                    onChange={(event) => setEstAmount(event.target.value)}
                    placeholder="可留空"
                  />
                </FormField>
              </div>

              <p className="text-[12px] text-muted-foreground">
                签约日期、下一步行动等可在商机详情页继续补充。金额非必填，留空会在看板上计入「未填金额」。
              </p>
            </div>

            <DialogFooter>
              <Button variant="outline" size="sm" onClick={onClose}>
                取消
              </Button>
              <Button size="sm" disabled={!canSubmit} onClick={() => mutation.mutate()}>
                {mutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
                {mutation.isPending ? "创建中…" : "创建商机"}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
