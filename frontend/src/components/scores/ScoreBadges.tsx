import { Badge } from "@/components/ui/badge";
import { labelOf, PERIOD_RULE_LABEL, rankChangeInfo } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 排名变化标记（m5 §2.7）。
 *
 * 名次数字越小越好，所以 `rank_change < 0` 是**进步**（↑，绿色），
 * `> 0` 是**退步**（↓，红色）。方向极易写反，故文案与配色统一在本组件收口，
 * 各页面只管传 trend。
 *
 * 配色按中国习惯：进步用绿、退步用红。这与股票涨跌的红绿相反 ——
 * 那个约定针对价格，这里的语义是「好/坏」，混用会让人看错。
 */
export function RankChangeBadge({
  trend,
  className,
}: {
  trend: {
    rank_change: number | null;
    is_new: boolean;
    current_rank: number | null;
    last_week_rank: number | null;
  };
  className?: string;
}) {
  const info = rankChangeInfo(trend);
  const tone =
    info.tone === "up"
      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
      : info.tone === "down"
        ? "border-destructive/25 bg-destructive/8 text-destructive"
        : info.tone === "new"
          ? "border-primary/25 bg-secondary text-secondary-foreground"
          : "border-border bg-muted/60 text-muted-foreground";

  const title =
    info.tone === "new"
      ? "上周无记录，无法比较排名变化"
      : info.tone === "flat"
        ? "排名与上周相同"
        : `上周第 ${trend.last_week_rank} 名 → 本周第 ${trend.current_rank} 名`;

  return (
    <Badge variant="outline" className={cn(tone, className)} title={title}>
      {info.text}
    </Badge>
  );
}

/** 名次圆标。第 1 名用金色区分，其余中性色。 */
export function RankBadge({ rank }: { rank: number }) {
  const tone =
    rank === 1
      ? "border-amber-300 bg-amber-50 text-amber-800"
      : rank === 2
        ? "border-slate-300 bg-slate-50 text-slate-700"
        : rank === 3
          ? "border-orange-200 bg-orange-50 text-orange-700"
          : "border-border bg-muted/60 text-muted-foreground";
  return (
    <Badge variant="outline" className={cn("min-w-[26px] justify-center", tone)}>
      {rank}
    </Badge>
  );
}

/** 「成员汇总」标记 —— 小组榜**必须**带它，否则用户会以为小组分可以单独填。 */
export function DerivedBadge() {
  return (
    <Badge
      variant="outline"
      className="border-primary/25 bg-secondary text-secondary-foreground"
      title="小组榜由成员个人积分汇总派生，不可独立录入或编辑"
    >
      成员汇总
    </Badge>
  );
}

/**
 * 周界标签。N标品三项的区间与其他六项**不同**（早一天），必须可见。
 *
 * `highlight` 为真时用琥珀色 —— 用于录入页把「本子项周界与主周界不同」
 * 显式标出来（§5.2）。
 */
export function PeriodRuleBadge({
  periodRule,
  highlight = false,
}: {
  periodRule: string | null | undefined;
  highlight?: boolean;
}) {
  if (!periodRule) return <span className="text-muted-foreground">—</span>;
  const isNStandard = periodRule === "n_standard";
  return (
    <Badge
      variant="outline"
      className={
        isNStandard && highlight
          ? "border-amber-300 bg-amber-50 text-amber-800"
          : "border-border bg-muted/50 text-muted-foreground"
      }
      title={`周界规则：${labelOf(PERIOD_RULE_LABEL, periodRule)}${isNStandard ? "（比标准早一天）" : ""}`}
    >
      {labelOf(PERIOD_RULE_LABEL, periodRule)}
    </Badge>
  );
}

/** 「目标值未设置」标记。目标值为 0 或空时该子项得 0 分，必须显式说明。 */
export function TargetMissingBadge({ show }: { show: boolean }) {
  if (!show) return null;
  return (
    <Badge
      variant="outline"
      className="border-amber-300 bg-amber-50 text-amber-800"
      title="目标值未设置（0 或空），该子项按 0 分计；请前往「目标值与权重」页设置"
    >
      目标值未设置
    </Badge>
  );
}
