import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, RotateCcw, Save } from "lucide-react";
import { useEffect, useState } from "react";

import { scoreApi } from "@/api/scores";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useToast } from "@/components/ui/toast";
import { PeriodRuleBadge } from "@/components/scores/ScoreBadges";
import { ScoreViewTabs } from "@/components/scores/ScoreViewTabs";
import { WeekPicker, WeightWarningBar } from "@/components/scores/WeekPicker";
import { ApiError } from "@/lib/api";
import { dataPathText } from "@/lib/format";

/**
 * 目标值与权重维护页（`/scores/targets`，m5 §2.5 / §4.4）。
 *
 * ## 权重合计**只提示不阻止保存**
 *
 * 这是已确认的设计决策（§4.4）：强校验会在赛制中途调整、临时新增子项、
 * 或"先录数据后补目标值"时把用户卡死 —— 那时权重必然短暂不等于 100，
 * 禁止保存只会逼用户去凑数，反而制造错误数据。
 * 所以界面的做法是：顶部黄条**持续可见**，但保存按钮始终可用。
 *
 * ## 目标值留空与填 0 是同一件事
 *
 * 两者都表示「未设置」，该子项得 0 分。界面把空输入框直接提交为 `null`，
 * 不强行补 0 —— 因为 `target_value = 0` 在库里的语义就是"未设置"，
 * 给 0 和给 null 等价，但 null 更诚实地表达了"没填"。
 */
export function ScoreTargetsPage() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [week, setWeek] = useState("");

  const targetsQuery = useQuery({
    queryKey: ["scores", "targets", week],
    queryFn: () => scoreApi.targets(week || null),
  });

  type Draft = { weight: string; target_value: string; bonus_cap_pct: string };
  const [draft, setDraft] = useState<Record<string, Draft>>({});

  useEffect(() => {
    const data = targetsQuery.data;
    if (!data) return;
    setDraft(
      Object.fromEntries(
        data.metrics.map((row) => [
          row.metric_key,
          {
            weight: String(row.weight ?? ""),
            target_value: row.target_value === null ? "" : String(row.target_value),
            bonus_cap_pct: String(row.bonus_cap_pct ?? ""),
          },
        ]),
      ),
    );
  }, [targetsQuery.data]);

  const saveMutation = useMutation({
    mutationFn: () =>
      scoreApi.saveTargets({
        week_label: week || null,
        items: Object.entries(draft).map(([metric_key, value]) => ({
          metric_key,
          weight: value.weight === "" ? null : Number(value.weight),
          target_value: value.target_value === "" ? null : Number(value.target_value),
          bonus_cap_pct: value.bonus_cap_pct === "" ? null : Number(value.bonus_cap_pct),
        })),
      }),
    onSuccess: (data) => {
      toast.success(
        data.week_label
          ? "已保存该周配置，并重算该周得分与榜单"
          : "已保存全局默认配置，并重算所有受影响周次",
      );
      queryClient.invalidateQueries({ queryKey: ["scores"] });
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "保存失败，请稍后重试");
    },
  });

  const data = targetsQuery.data;

  // 实时算合计，让黄条在用户打字时就更新（而不是等保存后才出现）
  const liveTotal = Object.values(draft).reduce(
    (sum, item) => sum + (item.weight === "" ? 0 : Number(item.weight)),
    0,
  );
  const liveWarning =
    Math.abs(liveTotal - 100) < 0.01 ? null : `权重合计为 ${liveTotal} 分，建议保持 100 分`;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="目标值与权重"
        subtitle="未单独设置的周次使用全局默认值。权重合计偏离 100 只提示、不阻止保存。"
        actions={
          <div className="flex items-center gap-2">
            <WeekPicker value={week} onChange={setWeek} includeDefault />
            <Button
              variant="outline"
              size="sm"
              onClick={() => void targetsQuery.refetch()}
              disabled={targetsQuery.isFetching}
            >
              <RotateCcw className="size-3.5" />
              重新加载
            </Button>
          </div>
        }
      />

      <ScoreViewTabs />

      {targetsQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : targetsQuery.isError || !data ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="配置加载失败"
          description="请稍后重试。"
        />
      ) : (
        <>
          <div className="rounded-md border border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
            {week ? (
              <>
                正在编辑 <span className="font-medium text-foreground/90">{week}</span> 的周级覆盖。
                {data.has_week_config
                  ? " 该周已有独立配置。"
                  : " 该周尚无独立配置，下表继承自全局默认；保存后将创建该周的覆盖值。"}
              </>
            ) : (
              <>正在编辑 <span className="font-medium text-foreground/90">全局默认</span> 配置。所有未单独设置目标值的周次都会使用这里的数值。</>
            )}
            {data.affected_entries > 0 ? (
              <span className="ml-1 text-amber-700">
                该周已有 {data.affected_entries} 条积分记录，保存将触发重新算分。
              </span>
            ) : null}
          </div>

          <WeightWarningBar warning={liveWarning} />

          <div className="overflow-x-auto rounded-md border border-border bg-background">
            <table className="w-max min-w-full text-[12.5px]">
              <thead>
                <tr className="border-b border-border text-left text-muted-foreground">
                  <th className="min-w-[110px] px-3 py-2 font-normal">一级分类</th>
                  <th className="min-w-[150px] px-3 py-2 font-normal">二级分类</th>
                  <th className="min-w-[140px] px-3 py-2 font-normal">周界规则</th>
                  <th className="min-w-[200px] px-3 py-2 font-normal">取数系统（口径）</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">权重</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">目标值</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">加成上限 %</th>
                </tr>
              </thead>
              <tbody>
                {data.metrics.map((row) => {
                  const value = draft[row.metric_key] ?? {
                    weight: "",
                    target_value: "",
                    bonus_cap_pct: "",
                  };
                  const targetEmpty = value.target_value === "";
                  return (
                    <tr key={row.metric_key} className="border-b border-border/60 last:border-0">
                      <td className="px-3 py-2 text-muted-foreground">{row.category}</td>
                      <td className="px-3 py-2">
                        <span className="text-foreground/90">{row.sub_category}</span>
                        {row.is_inherited ? (
                          <span className="ml-1.5 text-[11px] text-muted-foreground">
                            （继承全局默认）
                          </span>
                        ) : null}
                      </td>
                      <td className="px-3 py-2">
                        <PeriodRuleBadge periodRule={row.period_rule} highlight />
                      </td>
                      <td className="px-3 py-2 text-muted-foreground">
                        {dataPathText(row.data_source, row.caliber)}
                      </td>
                      <td className="px-3 py-2">
                        <Input
                          type="number"
                          step="0.01"
                          min={0}
                          className="h-7 w-[88px] text-right tabular-nums"
                          value={value.weight}
                          onChange={(event) =>
                            setDraft((current) => ({
                              ...current,
                              [row.metric_key]: { ...value, weight: event.target.value },
                            }))
                          }
                          aria-label={`${row.sub_category} 权重`}
                        />
                      </td>
                      <td className="px-3 py-2">
                        <Input
                          type="number"
                          step="0.01"
                          min={0}
                          placeholder="未设置"
                          className={
                            targetEmpty
                              ? "h-7 w-[100px] text-right tabular-nums text-amber-700"
                              : "h-7 w-[100px] text-right tabular-nums"
                          }
                          value={value.target_value}
                          onChange={(event) =>
                            setDraft((current) => ({
                              ...current,
                              [row.metric_key]: { ...value, target_value: event.target.value },
                            }))
                          }
                          aria-label={`${row.sub_category} 目标值`}
                        />
                      </td>
                      <td className="px-3 py-2">
                        <Input
                          type="number"
                          step="0.01"
                          min={0}
                          className="h-7 w-[88px] text-right tabular-nums"
                          value={value.bonus_cap_pct}
                          onChange={(event) =>
                            setDraft((current) => ({
                              ...current,
                              [row.metric_key]: { ...value, bonus_cap_pct: event.target.value },
                            }))
                          }
                          aria-label={`${row.sub_category} 加成上限`}
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
              <tfoot>
                <tr className="border-t border-border bg-muted/25">
                  <td colSpan={4} className="px-3 py-2 text-right text-muted-foreground">
                    权重合计
                  </td>
                  <td className="px-3 py-2 text-right font-medium tabular-nums">{liveTotal}</td>
                  <td colSpan={2} className="px-3 py-2 text-[11.5px] text-muted-foreground">
                    {liveWarning ? `偏离 ${(liveTotal - 100).toFixed(2)} 分` : "符合预期"}
                  </td>
                </tr>
              </tfoot>
            </table>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <p className="text-[12px] leading-relaxed text-muted-foreground">
              目标值留空表示「未设置」，该子项本周按 0 分计 —— 与填 0 语义相同，但留空更准确。
              加成上限默认为 20%（即单项最高得 1.2 倍权重分）。
            </p>
            <Button
              size="sm"
              className="ml-auto"
              disabled={saveMutation.isPending}
              onClick={() => saveMutation.mutate()}
            >
              {saveMutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <Save className="size-3.5" />
              )}
              {saveMutation.isPending ? "保存中…" : "保存"}
            </Button>
          </div>
        </>
      )}
    </div>
  );
}
