import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Edit3, Trophy, Users } from "lucide-react";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { scoreApi, type ScoreBoardRow } from "@/api/scores";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";
import { ScoreItemDetailTable } from "@/components/scores/ScoreEntryTable";
import {
  DerivedBadge,
  RankBadge,
  RankChangeBadge,
} from "@/components/scores/ScoreBadges";
import { ScoreViewTabs } from "@/components/scores/ScoreViewTabs";
import { PeriodNotice, WeekPicker, WeightWarningBar } from "@/components/scores/WeekPicker";
import { formatScore } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 积分总览页（`/scores`，m5 §3.2）。
 *
 * ## 一次取全整屏
 *
 * 两个榜单 + 子项明细 + 趋势缩略都在 `/scores/overview` 一个响应里 ——
 * 它们都以「当前周」为锚点，拆开请求会出现「个人榜已更新、小组榜还是旧的」。
 *
 * ## 小组榜必须标「成员汇总」
 *
 * §3.2 明确要求。原因：若用户以为小组分可以单独填，就会去问「在哪里填」，
 * 或者更糟 —— 自己拿 Excel 记一份，于是又回到"两套数字打架"的老问题。
 * 界面上还要支持展开看成员构成，让「这个分是怎么来的」一目了然。
 *
 * ## 子项明细按对象切换
 *
 * 9 行 × 6 人全摊开会是一张巨表。这里用「选一个对象看它的 9 行」，
 * 与录入页形成一致的阅读方式。
 */
export function ScoreOverviewPage() {
  const navigate = useNavigate();
  const [week, setWeek] = useState("");
  const [detailFor, setDetailFor] = useState<ScoreBoardRow | null>(null);

  const overviewQuery = useQuery({
    queryKey: ["scores", "overview", week],
    queryFn: () => scoreApi.overview(week || undefined),
  });

  const data = overviewQuery.data;
  const individuals = data?.individuals ?? [];
  const groups = data?.groups ?? [];
  const activeDetail = detailFor ?? individuals[0] ?? null;

  const hasAnyData = individuals.length > 0 || groups.length > 0;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="PK赛积分"
        subtitle="个人榜 + 小组榜（派生）+ 子项明细。得分与排名由服务端计算，录入后即时可见。"
        actions={
          <div className="flex items-center gap-2">
            <WeekPicker value={week} onChange={setWeek} />
            <Button size="sm" asChild>
              <Link to={`/scores/entry${data ? `?week_label=${data.week_label}` : ""}`}>
                <Edit3 className="size-3.5" />
                录入本周积分
              </Link>
            </Button>
          </div>
        }
      />

      <ScoreViewTabs />

      {overviewQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : overviewQuery.isError || !data ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="积分数据加载失败"
          description="请稍后重试；若持续失败请确认积分维度是否已导入（需要执行种子脚本）。"
          action={
            <Button variant="outline" size="sm" onClick={() => void overviewQuery.refetch()}>
              重试
            </Button>
          }
        />
      ) : (
        <>
          <PeriodNotice
            weekLabel={data.week_label}
            periodStart={data.period_start}
            periodEnd={data.period_end}
            nStandardStart={data.n_standard_period_start}
            nStandardEnd={data.n_standard_period_end}
          />

          <WeightWarningBar warning={data.weight_warning} />

          {!hasAnyData ? (
            <StateBlock
              icon={Trophy}
              title="本周暂无积分数据"
              // 空态必须给下一步动作，只说"暂无数据"会让人以为页面坏了
              description={`${data.week_label} 还没有任何个人的积分记录。点「录入本周积分」开始填写；小组榜会在成员录入后自动汇总生成。`}
              action={
                <Button size="sm" asChild>
                  <Link to={`/scores/entry?week_label=${data.week_label}`}>
                    <Edit3 className="size-3.5" />
                    录入本周积分
                  </Link>
                </Button>
              }
            />
          ) : (
            <>
              {/* ---------- 两个榜单 ---------- */}
              <div className="grid grid-cols-1 gap-3 xl:grid-cols-[1.6fr_1fr]">
                <BoardCard
                  title="个人榜"
                  icon={Trophy}
                  subtitle={`${individuals.length} 人有记录 · 理论满分区 ${data.total_weight} 分`}
                >
                  {individuals.length === 0 ? (
                    <p className="py-4 text-center text-[12.5px] text-muted-foreground">
                      本周暂无个人积分数据
                    </p>
                  ) : (
                    <ul className="flex flex-col gap-1.5">
                      {individuals.map((row) => (
                        <li key={row.id}>
                          <button
                            type="button"
                            onClick={() => setDetailFor(row)}
                            className={cn(
                              "flex w-full items-center gap-2 rounded-md border px-2.5 py-2 text-left transition-colors",
                              activeDetail?.id === row.id
                                ? "border-primary/40 bg-secondary/40"
                                : "border-border hover:border-primary/25 hover:bg-muted/30",
                            )}
                          >
                            <RankBadge rank={row.rank_no} />
                            <span className="min-w-0 flex-1 truncate text-[13px] font-medium">
                              {row.manager_name}
                            </span>
                            <RankChangeBadge trend={row.trend} />
                            <span className="w-[68px] shrink-0 text-right text-[14px] font-semibold tabular-nums">
                              {formatScore(row.total_score)}
                            </span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </BoardCard>

                <BoardCard
                  title="小组榜"
                  icon={Users}
                  subtitle="由成员个人积分汇总派生，不可独立录入"
                  badge={<DerivedBadge />}
                >
                  {groups.length === 0 ? (
                    <p className="py-4 text-center text-[12.5px] text-muted-foreground">
                      本周暂无小组数据（成员录入后自动生成）
                    </p>
                  ) : (
                    <ul className="flex flex-col gap-1.5">
                      {groups.map((row) => (
                        <li key={row.id}>
                          <button
                            type="button"
                            onClick={() => setDetailFor(row)}
                            className={cn(
                              "flex w-full items-center gap-2 rounded-md border px-2.5 py-2 text-left transition-colors",
                              activeDetail?.id === row.id
                                ? "border-primary/40 bg-secondary/40"
                                : "border-border hover:border-primary/25 hover:bg-muted/30",
                            )}
                          >
                            <RankBadge rank={row.rank_no} />
                            <span className="min-w-0 flex-1">
                              <span className="block truncate text-[13px] font-medium">
                                {row.group_name}
                              </span>
                              <span className="text-[11.5px] text-muted-foreground">
                                {row.member_count} 名成员
                                {row.missing_members > 0 ? (
                                  // 未录入按 0 计 —— 必须说明，否则用户会以为汇总漏了人
                                  <span className="ml-1 text-amber-700">
                                    · {row.missing_members} 名成员未录入（按 0 分计）
                                  </span>
                                ) : null}
                              </span>
                            </span>
                            <RankChangeBadge trend={row.trend} />
                            <span className="w-[68px] shrink-0 text-right text-[14px] font-semibold tabular-nums">
                              {formatScore(row.total_score)}
                            </span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                  <p className="mt-2 text-[11.5px] leading-relaxed text-muted-foreground">
                    小组总得分 = Σ 该组全部成员的本周个人总得分；成员归属变更后历史周会按
                    **当前**归属重算。
                  </p>
                </BoardCard>
              </div>

              {/* ---------- 子项明细 ---------- */}
              <section className="flex flex-col gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-[13px] font-medium">子项明细</h3>
                  {activeDetail ? (
                    <span className="text-[12.5px] text-muted-foreground">
                      {activeDetail.manager_name ?? activeDetail.group_name} · 总得分{" "}
                      <span className="font-medium tabular-nums text-foreground">
                        {formatScore(activeDetail.total_score)}
                      </span>
                      {activeDetail.calc_mode === "derived" ? " · 成员汇总" : ""}
                    </span>
                  ) : null}
                  <span className="ml-auto text-[12.5px] text-muted-foreground">
                    在左侧榜单点任一对象可切换
                  </span>
                </div>
                {activeDetail ? (
                  <ScoreItemDetailTable
                    items={activeDetail.items}
                    emptyText={
                      activeDetail.calc_mode === "derived"
                        ? "小组为派生数据，明细由成员子项得分汇总"
                        : "暂无明细"
                    }
                  />
                ) : null}
                {activeDetail?.calc_mode === "derived" ? (
                  <p className="text-[12px] text-muted-foreground">
                    小组的「周完成量」不单独记录 —— 只有得分汇总。要调整小组分，
                    请调整对应成员的个人积分。
                  </p>
                ) : null}
              </section>

              {/* ---------- 趋势缩略 ---------- */}
              <TrendThumbnail
                weeks={data.trend_thumbnail}
                onOpenFull={() =>
                  navigate(`/scores/trend?scope=individual`)
                }
              />
            </>
          )}
        </>
      )}
    </div>
  );
}

function BoardCard({
  title,
  icon: Icon,
  subtitle,
  badge,
  children,
}: {
  title: string;
  icon: typeof Trophy;
  subtitle: string;
  badge?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-md border border-border bg-background p-2.5">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <Icon className="size-4 text-primary" />
        <h3 className="text-[13px] font-medium">{title}</h3>
        {badge}
        <span className="ml-auto text-[11.5px] text-muted-foreground">{subtitle}</span>
      </div>
      {children}
    </section>
  );
}

/**
 * 趋势缩略图（近 4 周名次）。
 *
 * 刻意做成**表格而不是折线**：近 4 周时折线的可读性不如直接看数字，
 * 而且缩略图的职责是「提示有趋势可看」，不是承载全部信息。
 * 想看曲线请点「查看完整趋势」。
 */
function TrendThumbnail({
  weeks,
  onOpenFull,
}: {
  weeks: { week_label: string; ranks: Record<string, number> }[];
  onOpenFull: () => void;
}) {
  if (weeks.length < 2) return null;

  const names = Array.from(new Set(weeks.flatMap((week) => Object.keys(week.ranks))));

  return (
    <section className="rounded-md border border-border bg-background p-2.5">
      <div className="mb-2 flex items-center gap-2">
        <h3 className="text-[13px] font-medium">近 {weeks.length} 周名次缩略</h3>
        <Button variant="ghost" size="sm" className="ml-auto" onClick={onOpenFull}>
          查看完整趋势
        </Button>
      </div>
      <div className="overflow-x-auto">
        <table className="w-max min-w-full text-[12.5px]">
          <thead>
            <tr className="text-left text-muted-foreground">
              <th className="px-2 py-1 font-normal">姓名</th>
              {weeks.map((week) => (
                <th key={week.week_label} className="px-2 py-1 font-normal tabular-nums">
                  {week.week_label.split("-W")[1]
                    ? `W${week.week_label.split("-W")[1]}`
                    : week.week_label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {names.map((name) => (
              <tr key={name} className="border-t border-border/60">
                <td className="px-2 py-1">{name}</td>
                {weeks.map((week) => {
                  const rank = week.ranks[name];
                  return (
                    <td
                      key={week.week_label}
                      className={cn(
                        "px-2 py-1 tabular-nums",
                        rank === undefined ? "text-muted-foreground" : "text-foreground/85",
                      )}
                    >
                      {/* 无记录留「—」，不填 0（0 会被读成"第 0 名"） */}
                      {rank === undefined ? "—" : rank}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="mt-1.5 text-[11.5px] text-muted-foreground">
        名次数字越小越好；「—」表示该周无记录。
      </p>
    </section>
  );
}
