import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, Save, Trash2, Users } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { orgApi } from "@/api/org";
import { scoreApi, type ScoreEntryForm } from "@/api/scores";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { useToast } from "@/components/ui/toast";
import { ScoreEntryTable, type EntryRow } from "@/components/scores/ScoreEntryTable";
import { ScoreViewTabs } from "@/components/scores/ScoreViewTabs";
import { PeriodNotice, WeekPicker, WeightWarningBar } from "@/components/scores/WeekPicker";
import { ApiError } from "@/lib/api";
import { formatScore } from "@/lib/format";

/**
 * 积分录入页（`/scores/entry`，m5 §3.2 / §4.1）。
 *
 * ## 只录个人
 *
 * V1.0 有「范围切换 Tab」（个人/小组），V1.1 取消 —— 小组榜是派生数据，
 * 没有独立录入。界面因此不提供任何范围选择，避免暗示"小组也能填"。
 *
 * ## 实时预览，但不算数
 *
 * 每输入一项就本地算周进度与得分，让用户立刻看到效果（§1.2 用户体验目标）。
 * 但**保存时只提交周完成量与取数区间**，得分由服务端重算（§4.1 关键约束）——
 * 前端提交计算结果等于把得分交给客户端决定。
 *
 * ## 提交即全量
 *
 * 表单一次提交是「该经理该周的完整状态」：未填的行按 0 计。
 * 因此界面必须让 9 行**全部可见**（而不是"只显示填过的"），
 * 否则用户无法把一个已经填过的数字改回 0。
 */
export function ScoreEntryPage() {
  const navigate = useNavigate();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const [week, setWeek] = useState(searchParams.get("week_label") ?? "");
  const [managerId, setManagerId] = useState<number | null>(null);
  const [rows, setRows] = useState<EntryRow[]>([]);
  // 表单数据到达时的原始快照（JSON），用于判断「用户有没有动过」——
  // 没有任何改动时保存没有意义，按钮应当禁用。
  const [baseline, setBaseline] = useState("[]");
  const [confirmDelete, setConfirmDelete] = useState(false);

  const weeksQuery = useQuery({
    queryKey: ["scores", "weeks"],
    queryFn: () => scoreApi.weeks(16),
    staleTime: 5 * 60 * 1000,
  });
  // 客户经理下拉复用 M2 的组织接口，不在 M5 另立一份
  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  // 「请求成功但列表为空」必须与「请求进行中」区分开：后者保持加载态，
  // 前者给空状态。否则经理为空时 managerId 恒为 null、录入请求根本不发，
  // 页面会永久停在「正在加载…」。
  const managersEmpty =
    managersQuery.isSuccess && (managersQuery.data?.length ?? 0) === 0;

  // week 留空时用当前周；拿到 weeks 后回填，保证录入页永远有明确周次
  useEffect(() => {
    if (!week && weeksQuery.data?.length) setWeek(weeksQuery.data[0].week_label);
  }, [week, weeksQuery.data]);

  // 默认选中第一位经理，避免页面打开就是空表
  useEffect(() => {
    if (managerId === null && managersQuery.data?.length) {
      setManagerId(managersQuery.data[0].id);
    }
  }, [managerId, managersQuery.data]);

  const formQuery = useQuery({
    queryKey: ["scores", "entry-form", week, managerId],
    queryFn: () => scoreApi.entryForm(week, managerId as number),
    enabled: Boolean(week) && managerId !== null,
  });

  useEffect(() => {
    if (searchParams.get("week_label") !== week && week) {
      setSearchParams({ week_label: week }, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [week]);

  // 表单数据到达后转成可编辑行
  useEffect(() => {
    const form = formQuery.data;
    if (!form) return;
    const nextRows = form.metrics.map((item) => {
        const preview = previewOf(
          Number(item.weekly_complete),
          item.target_value,
          item.weight,
        );
        return {
          metric_key: item.metric_key,
          category: item.category,
          sub_category: item.sub_category,
          data_source: item.data_source,
          caliber: item.caliber,
          period_rule: item.period_rule,
          weekly_complete: String(item.weekly_complete ?? 0),
          period_start: item.period_start ?? form.period_start,
          period_end: item.period_end ?? form.period_end,
          weight: item.weight,
          target_value: item.target_value,
          previewScore: preview.score,
          previewProgress: preview.progress,
        };
    });
    setRows(nextRows);
    setBaseline(JSON.stringify(nextRows));
    // 已有记录时提示「已进入编辑模式」（§6 异常表）
    if (form.exists) toast.info("该周已有记录，已进入编辑模式");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [formQuery.data?.week_label, formQuery.data?.manager_id, formQuery.data?.exists]);

  const totalPreview = useMemo(
    () => rows.reduce((sum, row) => sum + row.previewScore, 0),
    [rows],
  );

  function patchRow(index: number, patch: Partial<EntryRow>) {
    setRows((current) =>
      current.map((row, position) => {
        if (position !== index) return row;
        const merged = { ...row, ...patch };
        const preview = previewOf(
          Number(merged.weekly_complete || 0),
          merged.target_value,
          merged.weight,
        );
        return { ...merged, previewScore: preview.score, previewProgress: preview.progress };
      }),
    );
  }

  const saveMutation = useMutation({
    mutationFn: () =>
      scoreApi.saveEntry({
        week_label: week,
        manager_id: managerId as number,
        items: rows.map((row) => ({
          metric_key: row.metric_key,
          weekly_complete: Number(row.weekly_complete || 0),
          period_start: row.period_start || null,
          period_end: row.period_end || null,
        })),
      }),
    onSuccess: (data) => {
      toast.success(data.message);
      queryClient.invalidateQueries({ queryKey: ["scores"] });
      navigate("/scores");
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "保存失败，请稍后重试");
    },
  });

  // 保存的前置条件：有可录入的维度（rows 非空），且用户确实改动过。
  // 两者缺一都禁用，避免「无维度也点保存」撞后端、或「没改也保存」白跑一趟。
  const isDirty = useMemo(() => JSON.stringify(rows) !== baseline, [rows, baseline]);
  const canSave = rows.length > 0 && isDirty && !saveMutation.isPending;

  const deleteMutation = useMutation({
    mutationFn: () => scoreApi.deleteEntry(formQuery.data?.score_id as number),
    onSuccess: () => {
      toast.success("已删除该条积分，该周榜单已重算");
      queryClient.invalidateQueries({ queryKey: ["scores"] });
      setConfirmDelete(false);
      navigate("/scores");
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "删除失败，请稍后重试");
    },
  });

  const form: ScoreEntryForm | undefined = formQuery.data;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="录入积分"
        subtitle="仅录入客户经理个人积分；小组榜由成员汇总派生，无需也不会在此录入。周完成量允许为负。"
        actions={
          <div className="flex items-center gap-2">
            <Select
              className="w-[160px]"
              value={managerId === null ? "" : String(managerId)}
              onChange={(event) => setManagerId(Number(event.target.value))}
              aria-label="客户经理"
            >
              {(managersQuery.data ?? []).map((manager) => (
                <option key={manager.id} value={manager.id}>
                  {manager.name}
                </option>
              ))}
            </Select>
            <WeekPicker value={week} onChange={setWeek} />
          </div>
        }
      />

      <ScoreViewTabs />

      {managersQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : managersQuery.isError ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="客户经理加载失败"
          description="客户经理列表没能加载出来，请稍后重试。"
        />
      ) : managersEmpty ? (
        // 经理为空时录入请求不会发出（managerId 恒 null），必须在这里给空状态，
        // 否则页面会永久停在「正在加载…」。
        <StateBlock
          icon={Users}
          title="还没有客户经理"
          description="积分录入以客户经理为维度，当前系统里没有任何客户经理。请先到「系统设置 → 组织维护」添加客户经理，再回来录入积分。"
          action={
            <Button size="sm" asChild>
              <Link to="/settings">前往系统设置</Link>
            </Button>
          }
        />
      ) : form ? (
        <>
          <PeriodNotice
            weekLabel={form.week_label}
            periodStart={form.period_start}
            periodEnd={form.period_end}
            nStandardStart={form.n_standard_period_start}
            nStandardEnd={form.n_standard_period_end}
          />

          <WeightWarningBar warning={form.weight_warning} />

          {form.exists ? (
            <div className="rounded-md border border-primary/25 bg-secondary/40 px-3 py-2 text-[12.5px]">
              该周已有 <span className="font-medium">{form.manager_name}</span> 的记录
              （总得分{" "}
              <span className="font-medium tabular-nums">{formatScore(form.total_score)}</span>
              ，当前排名第 {form.rank_no} 名）。保存将覆盖原记录。
            </div>
          ) : null}

          <ScoreEntryTable rows={rows} onChange={patchRow} />

          {/* ---------- 合计与操作 ---------- */}
          <div className="flex flex-wrap items-center gap-3 rounded-md border border-border bg-background px-3 py-2.5">
            <span className="text-[12.5px] text-muted-foreground">总得分（实时预览）</span>
            <span className="text-[19px] font-semibold leading-none tabular-nums">
              {formatScore(totalPreview)}
            </span>
            <span className="text-[12px] text-muted-foreground">
              权重合计 {form.total_weight} 分 · 理论上限 {form.total_weight * 1.2} 分
            </span>

            <div className="ml-auto flex items-center gap-2">
              {form.exists && form.score_id ? (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setConfirmDelete(true)}
                  disabled={deleteMutation.isPending}
                >
                  <Trash2 className="size-3.5" />
                  删除记录
                </Button>
              ) : null}
              <Button variant="ghost" size="sm" onClick={() => navigate("/scores")}>
                取消
              </Button>
              <Button size="sm" disabled={!canSave} onClick={() => saveMutation.mutate()}>
                {saveMutation.isPending ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <Save className="size-3.5" />
                )}
                {saveMutation.isPending ? "保存中…" : "保存"}
              </Button>
            </div>
          </div>

          <p className="text-[12px] leading-relaxed text-muted-foreground">
            预览得分仅供参考，保存后由服务端重算并以服务端结果为准。
            未填写的子项按 0 计 —— 表单提交的是该周该对象的完整状态。
          </p>
        </>
      ) : formQuery.isError ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="加载录入表单失败"
          description={
            formQuery.error instanceof ApiError ? formQuery.error.detail : "请稍后重试。"
          }
        />
      ) : (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      )}

      <ConfirmDialog
        open={confirmDelete}
        onOpenChange={setConfirmDelete}
        title="删除该条积分记录？"
        description="删除后会重算该周的个人榜与所属小组的小组榜。小组分由成员汇总派生，因此删除会直接影响小组排名。"
        confirmLabel="删除并重算"
        tone="destructive"
        pending={deleteMutation.isPending}
        onConfirm={() => deleteMutation.mutate()}
      />
    </div>
  );
}

/**
 * 前端预览算分（与后端 `services/score.py::compute_item_score` 同式）。
 *
 * **同一份公式在前后端各有一份是刻意的**，不是疏忽：
 * - 前端这份只为"输入时的即时反馈"（§3.2 要求实时显示周进度与得分），
 *   网络往返做不到即时；
 * - 服务端那份是**唯一裁决者**，保存时一律重算（§4.1）。
 *
 * 风险是两份公式漂移。对冲手段：后端有 §2.6 算例表的逐行测试；
 * 前端若与之不符，用户在保存后会立刻看到数字变化并反馈 —— 比没有任何即时反馈好。
 */
function previewOf(
  complete: number,
  target: number | null | undefined,
  weight: number | null | undefined,
): { score: number; progress: number | null } {
  if (!target || target <= 0 || weight === null || weight === undefined) {
    return { score: 0, progress: null };
  }
  const progress = complete / target;
  const baseRatio = Math.min(Math.max(progress, 0), 1);
  const bonusRatio = Math.min(Math.max(progress - 1, 0), 0.2);
  const score = weight * baseRatio + weight * bonusRatio;
  return { score: Math.round(score * 100) / 100, progress };
}
