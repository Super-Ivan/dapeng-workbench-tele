import { SlidersHorizontal } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import type { ScoreItem } from "@/api/scores";
import { StateBlock } from "@/components/common/PageHeader";
import { PeriodRuleBadge, TargetMissingBadge } from "@/components/scores/ScoreBadges";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  dataPathText,
  formatProgress,
  formatScore,
} from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 9 个子项的录入表格（m5 §3.2 录入页）。
 *
 * ## 为什么每行都要显示「取数系统 + 口径」与「取数区间」
 *
 * 这是本模块替代 Excel 的核心价值之一（§1.2 需求目标）：
 * 双基发展积分取自 **CDAP 按划小**，其余 8 项取自 **DATADIY 按揽装**，
 * 且 N标品三项的周界比其他六项**早一天**。这些以前只存在于人的记忆和 Excel 批注里，
 * 换人就断档。把它们直接摊在每行上，用户不用再问、也不用再算周界。
 *
 * ## 得分是只读的
 *
 * 前端会实时预览得分（`previewScores`），但**只用于即时反馈**，
 * 最终得分一律以服务端返回为准（§4.1 关键约束）。所以这里得分的单元格永远是
 * 只读文本，不存在可编辑的得分输入框。
 */
export type EntryRow = {
  metric_key: string;
  category: string | null;
  sub_category: string | null;
  data_source: string | null;
  caliber: string | null;
  period_rule: string | null;
  weekly_complete: string;
  period_start: string;
  period_end: string;
  weight: number | null;
  target_value: number | null;
  /** 实时预览得分；未填时与 target 有关，由父组件算好传入。 */
  previewScore: number;
  previewProgress: number | null;
};

export function ScoreEntryTable({
  rows,
  onChange,
  disabled = false,
}: {
  rows: EntryRow[];
  onChange: (index: number, patch: Partial<EntryRow>) => void;
  disabled?: boolean;
}) {
  return (
    <div className="overflow-x-auto rounded-md border border-border bg-background">
      {/* w-max min-w-full：按内容撑开、由外层滚动，避免窄列被压成一字一行 */}
      <table className="w-max min-w-full text-[12.5px]">
        <thead>
          <tr className="border-b border-border text-left text-muted-foreground">
            <th className="min-w-[190px] px-3 py-2 font-normal">维度</th>
            <th className="px-3 py-2 font-normal whitespace-nowrap">权重</th>
            <th className="px-3 py-2 font-normal whitespace-nowrap">目标值</th>
            <th className="min-w-[210px] px-3 py-2 font-normal">取数系统（口径）</th>
            <th className="min-w-[178px] px-3 py-2 font-normal">取数区间</th>
            <th className="min-w-[130px] px-3 py-2 font-normal">周完成量</th>
            <th className="px-3 py-2 font-normal whitespace-nowrap">周进度</th>
            <th className="px-3 py-2 font-normal whitespace-nowrap">得分</th>
          </tr>
        </thead>
        <tbody>
          {/* 指标为空时不能只剩一个空表体：那样页面有表头和保存按钮、却没有一行可填控件，
              用户点了保存才撞后端错误。这里就地说明「没有维度」并给出配置入口。 */}
          {rows.length === 0 ? (
            <tr>
              <td colSpan={8} className="px-4 py-6">
                <StateBlock
                  icon={SlidersHorizontal}
                  title="积分维度尚未配置"
                  description="还没有可录入的积分维度。积分维度由系统预置，需要先在后台导入一次；导入后可在「目标值与权重」调整各维度的权重与目标值。"
                  action={
                    <Button variant="outline" size="sm" asChild>
                      <Link to="/scores/targets">前往目标值与权重</Link>
                    </Button>
                  }
                  className="border-none bg-transparent"
                />
              </td>
            </tr>
          ) : null}
          {rows.map((row, index) => {
            const targetMissing = row.target_value === null || row.target_value === 0;
            const isNegative = Number(row.weekly_complete) < 0;
            return (
              <tr key={row.metric_key} className="border-b border-border/60 last:border-0">
                <td className="px-3 py-2">
                  <div className="font-medium text-foreground/90">{row.sub_category}</div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-1">
                    <span className="text-[11.5px] text-muted-foreground">{row.category}</span>
                    <PeriodRuleBadge periodRule={row.period_rule} highlight />
                    <TargetMissingBadge show={targetMissing} />
                  </div>
                </td>
                <td className="px-3 py-2 tabular-nums text-muted-foreground">{row.weight ?? "—"}</td>
                <td className="px-3 py-2 tabular-nums text-muted-foreground">
                  {targetMissing ? <span className="text-amber-700">未设置</span> : row.target_value}
                </td>
                <td className="px-3 py-2 text-muted-foreground">
                  {dataPathText(row.data_source, row.caliber)}
                </td>
                <td className="px-3 py-2">
                  <div className="flex items-center gap-1">
                    <Input
                      type="date"
                      className="h-7 w-[124px] text-[11.5px]"
                      value={row.period_start}
                      disabled={disabled}
                      onChange={(event) => onChange(index, { period_start: event.target.value })}
                      aria-label={`${row.sub_category} 取数起始日期`}
                    />
                    <span className="text-muted-foreground">~</span>
                    <Input
                      type="date"
                      className="h-7 w-[124px] text-[11.5px]"
                      value={row.period_end}
                      disabled={disabled}
                      min={row.period_start || undefined}
                      onChange={(event) => onChange(index, { period_end: event.target.value })}
                      aria-label={`${row.sub_category} 取数结束日期`}
                    />
                  </div>
                  {row.period_rule === "n_standard" ? (
                    <p className="mt-0.5 text-[11px] text-amber-700">
                      本子项周界与其他业务不同
                    </p>
                  ) : null}
                </td>
                <td className="px-3 py-2">
                  <Input
                    type="number"
                    step="0.01"
                    className={cn("h-7 w-[110px] text-right tabular-nums", isNegative && "text-destructive")}
                    value={row.weekly_complete}
                    disabled={disabled}
                    onChange={(event) => onChange(index, { weekly_complete: event.target.value })}
                    aria-label={`${row.sub_category} 周完成量`}
                  />
                  {/*
                    负值提示分两档（§6 异常表）：
                    · 双线发展积分填负值是常态（含存量降值）→ 中性说明；
                    · 其他子项填负值是异常信号 → 黄色软提示，但不阻止保存。
                  */}
                  {isNegative ? (
                    <p
                      className={cn(
                        "mt-0.5 text-[11px]",
                        row.metric_key === "shuangxian" ? "text-muted-foreground" : "text-amber-700",
                      )}
                    >
                      {row.metric_key === "shuangxian"
                        ? "含存量降值，可为负"
                        : "本子项通常不为负，请确认数据来源"}
                    </p>
                  ) : null}
                </td>
                <td className="px-3 py-2 tabular-nums text-muted-foreground">
                  {formatProgress(row.previewProgress)}
                </td>
                <td className="px-3 py-2">
                  <span
                    className={cn(
                      "font-medium tabular-nums",
                      row.previewScore > 0 ? "text-foreground" : "text-muted-foreground",
                    )}
                    title={
                      targetMissing
                        ? "目标值未设置，该子项按 0 分计"
                        : `权重 ${row.weight} · 目标值 ${row.target_value}`
                    }
                  >
                    {formatScore(row.previewScore)}
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** 「只读明细」用的紧凑表格（总览页的子项明细区）。 */
export function ScoreItemDetailTable({
  items,
  emptyText = "暂无明细",
}: {
  items: ScoreItem[];
  emptyText?: string;
}) {
  if (items.length === 0) {
    return <p className="py-4 text-center text-[12.5px] text-muted-foreground">{emptyText}</p>;
  }
  return (
    <div className="overflow-x-auto rounded-md border border-border bg-background">
      <table className="w-max min-w-full text-[12.5px]">
        <thead>
          <tr className="border-b border-border text-left text-muted-foreground">
            <th className="min-w-[170px] px-3 py-2 font-normal">维度</th>
            <th className="min-w-[150px] px-3 py-2 font-normal">取数系统</th>
            <th className="min-w-[172px] px-3 py-2 font-normal">取数区间</th>
            <th className="px-3 py-2 font-normal text-right whitespace-nowrap">权重</th>
            <th className="px-3 py-2 font-normal text-right whitespace-nowrap">目标值</th>
            <th className="px-3 py-2 font-normal text-right whitespace-nowrap">周完成</th>
            <th className="px-3 py-2 font-normal text-right whitespace-nowrap">周进度</th>
            <th className="px-3 py-2 font-normal text-right whitespace-nowrap">得分</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const targetMissing = item.target_value === null || item.target_value === 0;
            return (
              <tr key={item.metric_key} className="border-b border-border/60 last:border-0">
                <td className="px-3 py-1.5">
                  <span className="text-foreground/90">{item.sub_category ?? item.metric_key}</span>
                  {item.period_rule === "n_standard" ? (
                    <span className="ml-1.5" title="周界与其他业务不同">
                      <PeriodRuleBadge periodRule={item.period_rule} highlight />
                    </span>
                  ) : null}
                </td>
                <td className="px-3 py-1.5 text-muted-foreground">
                  {dataPathText(item.data_source, item.caliber)}
                </td>
                <td className="px-3 py-1.5 tabular-nums text-muted-foreground">
                  {item.period_start && item.period_end
                    ? `${item.period_start.slice(5)} ~ ${item.period_end.slice(5)}`
                    : "—"}
                </td>
                <td className="px-3 py-1.5 text-right tabular-nums text-muted-foreground">
                  {item.weight ?? "—"}
                </td>
                <td className="px-3 py-1.5 text-right tabular-nums">
                  {targetMissing ? (
                    <span className="text-amber-700">未设置</span>
                  ) : (
                    <span className="text-muted-foreground">{item.target_value}</span>
                  )}
                </td>
                <td
                  className={cn(
                    "px-3 py-1.5 text-right tabular-nums",
                    item.weekly_complete < 0 && "text-destructive",
                  )}
                >
                  {item.weekly_complete}
                </td>
                <td className="px-3 py-1.5 text-right tabular-nums text-muted-foreground">
                  {formatProgress(item.weekly_progress)}
                </td>
                <td className="px-3 py-1.5 text-right font-medium tabular-nums">
                  {formatScore(item.score)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** 表单字段包装（复用现有 FormField 的视觉，但此处只做行内标签用）。 */
export function FieldLabel({ children }: { children: ReactNode }) {
  return <span className="text-[12.5px] text-muted-foreground">{children}</span>;
}
