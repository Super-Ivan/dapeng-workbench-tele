import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, TrendingUp } from "lucide-react";
import { useState } from "react";

import { scoreApi, type ScoreScope } from "@/api/scores";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { ScoreTrendChart } from "@/components/scores/ScoreTrendChart";
import { ScoreViewTabs } from "@/components/scores/ScoreViewTabs";
import { cn } from "@/lib/utils";

/**
 * 排名趋势页（`/scores/trend`，m5 §3.1 / §4.5）。
 *
 * 三处遵守 §4.5 的规定：
 * - **Y 轴为名次且倒置**（数字越小越靠上）—— 这是最容易画错的地方，
 *   按常规「大值在上」会把第 1 名画到最底部；
 * - **缺失周留空断开，不插值为 0** —— 插 0 会被读成「第 0 名」，那是编造数据；
 * - **不足 2 周时给提示而不是画一条孤零零的线**。
 */
const WEEK_OPTIONS = [4, 8, 12, 26];

export function ScoreTrendPage() {
  const [scope, setScope] = useState<ScoreScope>("individual");
  const [weeks, setWeeks] = useState(8);

  const trendQuery = useQuery({
    queryKey: ["scores", "trend", scope, weeks],
    queryFn: () => scoreApi.trend(scope, weeks),
  });

  const data = trendQuery.data;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="排名趋势"
        subtitle="观察名次随 PK 赛周的变化。名次数字越小越好，纵轴已按此倒置。"
        actions={
          <div className="flex items-center gap-2">
            <Select
              className="w-[120px]"
              value={scope}
              onChange={(event) => setScope(event.target.value as ScoreScope)}
              aria-label="榜单范围"
            >
              <option value="individual">个人榜</option>
              <option value="group">小组榜</option>
            </Select>
            <Select
              className="w-[130px]"
              value={String(weeks)}
              onChange={(event) => setWeeks(Number(event.target.value))}
              aria-label="周次范围"
            >
              {WEEK_OPTIONS.map((option) => (
                <option key={option} value={option}>
                  近 {option} 周
                </option>
              ))}
            </Select>
          </div>
        }
      />

      <ScoreViewTabs />

      {trendQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : trendQuery.isError || !data ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="趋势数据加载失败"
          description="请稍后重试。"
          action={
            <Button variant="outline" size="sm" onClick={() => void trendQuery.refetch()}>
              重试
            </Button>
          }
        />
      ) : data.insufficient ? (
        <StateBlock
          icon={TrendingUp}
          title={data.message ?? "数据不足 2 周，暂无法展示趋势"}
          // 空态要给下一步：趋势是"看变化"，没有两周就必然看不到
          description="趋势需要至少 2 周的记录才能体现变化。可先在「录入积分」页补齐前几周的积分数据。"
        />
      ) : (
        <>
          <ScoreTrendChart data={data} />

          {/* 明细表：曲线看趋势，表格看具体名次与得分 */}
          <section className="flex flex-col gap-1.5">
            <h3 className="text-[13px] font-medium">名次明细</h3>
            <div className="overflow-x-auto rounded-md border border-border bg-background">
              <table className="w-max min-w-full text-[12.5px]">
                <thead>
                  <tr className="border-b border-border text-left text-muted-foreground">
                    <th className="sticky left-0 bg-background px-3 py-2 font-normal">对象</th>
                    {data.week_labels.map((label) => (
                      <th key={label} className="px-3 py-2 font-normal tabular-nums whitespace-nowrap">
                        {label.includes("-W") ? `W${label.split("-W")[1]}` : label}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.series.map((item) => (
                    <tr key={item.id} className="border-b border-border/60 last:border-0">
                      <td className="sticky left-0 bg-background px-3 py-1.5 font-medium">
                        {item.name}
                      </td>
                      {item.ranks.map((rank, index) => (
                        <td
                          key={data.week_labels[index]}
                          className={cn(
                            "px-3 py-1.5 tabular-nums",
                            rank === null ? "text-muted-foreground" : "text-foreground/85",
                          )}
                          title={
                            rank === null
                              ? `${data.week_labels[index]} 无记录`
                              : `第 ${rank} 名 · 得分 ${item.scores[index]?.toFixed(2)}`
                          }
                        >
                          {rank === null ? "—" : rank}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="text-[12px] text-muted-foreground">
              悬停单元格可看该周的具体得分。「—」表示该周无记录（顺带说明：
              小组榜在成员全未录入的那周不会建行，因此也会显示「—」）。
            </p>
          </section>
        </>
      )}
    </div>
  );
}
