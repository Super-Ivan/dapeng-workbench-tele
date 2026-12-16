import { useQuery } from "@tanstack/react-query";

import { scoreApi } from "@/api/scores";
import { Select } from "@/components/ui/select";
import { formatWeekRange } from "@/lib/format";

/**
 * PK 赛周选择器。
 *
 * 选项来自 `/scores/weeks`，**一次带回两条周界**（标准 / N标品）——
 * 选中后要显示「本周期：其他业务 X~Y；N标品 Z~W」，两个区间必须同源，
 * 分两次请求会出现半新半旧（m5 §3.2 周界提示条）。
 *
 * 未来周不可选：后端也会拒（`upsert_individual` 校验），但前端先禁用是
 * 「把可预防的校验变成用户看不见的约束」，比让用户填完再报错好。
 */
export function WeekPicker({
  value,
  onChange,
  includeDefault = false,
  className,
}: {
  value: string;
  onChange: (weekLabel: string) => void;
  /** 目标值页需要「全局默认」这一项（`week_label = null`）。 */
  includeDefault?: boolean;
  className?: string;
}) {
  const weeksQuery = useQuery({
    queryKey: ["scores", "weeks"],
    queryFn: () => scoreApi.weeks(16),
    staleTime: 5 * 60 * 1000,
  });

  const weeks = weeksQuery.data ?? [];

  return (
    <Select
      className={className ?? "w-[240px]"}
      value={value}
      onChange={(event) => onChange(event.target.value)}
      aria-label="PK 赛周"
    >
      {includeDefault ? <option value="">全局默认（未单独设置的周次继承此值）</option> : null}
      {weeks.map((week) => (
        <option key={week.week_label} value={week.week_label}>
          {formatWeekRange(week.week_label, week.period_start, week.period_end)}
          {week.is_current ? " · 当前" : ""}
        </option>
      ))}
    </Select>
  );
}

/** 周界提示条（m5 §3.2）。显示两条区间 —— 它们相差一天，必须都可见。 */
export function PeriodNotice({
  weekLabel,
  periodStart,
  periodEnd,
  nStandardStart,
  nStandardEnd,
}: {
  weekLabel: string;
  periodStart: string;
  periodEnd: string;
  nStandardStart: string | null;
  nStandardEnd: string | null;
}) {
  return (
    <div className="rounded-md border border-border bg-muted/25 px-3 py-2 text-[12.5px]">
      <span className="font-medium text-foreground/90">{weekLabel}</span>
      <span className="ml-2 text-muted-foreground">
        本周期：其他业务{" "}
        <span className="tabular-nums text-foreground/80">
          {periodStart.slice(5)} ~ {periodEnd.slice(5)}
        </span>
      </span>
      {nStandardStart && nStandardEnd ? (
        <span className="ml-3 text-muted-foreground">
          N标品{" "}
          <span className="tabular-nums text-amber-700">
            {nStandardStart.slice(5)} ~ {nStandardEnd.slice(5)}
          </span>
          <span className="ml-1 text-muted-foreground">（比标准早一天，属正常）</span>
        </span>
      ) : null}
    </div>
  );
}

/** 权重合计偏离 100 的黄条。**只提示不阻止保存**（m5 §4.4 弱校验）。 */
export function WeightWarningBar({ warning }: { warning: string | null }) {
  if (!warning) return null;
  return (
    <div className="rounded-md border border-amber-300 bg-amber-50/70 px-3 py-2 text-[12.5px] text-amber-800">
      {warning}。偏离不影响保存 —— 赛制调整期间权重短暂不等于 100 是正常过程；
      但请注意总得分的理论区间会随之变化。
    </div>
  );
}
