import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, History } from "lucide-react";
import { useState } from "react";

import { orgApi } from "@/api/org";
import { scoreApi, type ScoreScope } from "@/api/scores";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { RankBadge, DerivedBadge } from "@/components/scores/ScoreBadges";
import { ScoreViewTabs } from "@/components/scores/ScoreViewTabs";
import { WeekPicker } from "@/components/scores/WeekPicker";
import { formatDateTime, formatScore } from "@/lib/format";

/**
 * 历史积分查询页（`/scores/history`，m5 §5.1）。
 *
 * 与趋势页的分工：趋势看**变化**（同一对象跨周），历史看**记录**（跨对象、可筛选）。
 * 因此这一页用表格 + 分页，并且允许按周次 / 范围 / 对象三个维度筛。
 *
 * `calc_mode = derived` 的行带「成员汇总」标记 —— 历史记录里混着个人行与派生行，
 * 不标出来用户会以为小组分也是当年手工录的。
 */
export function ScoreHistoryPage() {
  const [week, setWeek] = useState("");
  const [scope, setScope] = useState<ScoreScope | "">("");
  const [managerId, setManagerId] = useState<string>("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  const historyQuery = useQuery({
    queryKey: ["scores", "history", week, scope, managerId, page, pageSize],
    queryFn: () =>
      scoreApi.history({
        week_label: week || undefined,
        scope_type: scope || undefined,
        manager_id: managerId ? Number(managerId) : undefined,
        page,
        page_size: pageSize,
      }),
  });

  const data = historyQuery.data;
  const hasFilter = Boolean(week) || Boolean(scope) || Boolean(managerId);

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="积分历史"
        subtitle="按周次、榜单范围与对象查询历史积分记录。积分数据永久保留，不自动清理。"
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Select
              className="w-[130px]"
              value={scope}
              onChange={(event) => {
                setScope(event.target.value as ScoreScope | "");
                setPage(1);
              }}
              aria-label="榜单范围"
            >
              <option value="">全部范围</option>
              <option value="individual">个人榜</option>
              <option value="group">小组榜</option>
            </Select>
            <Select
              className="w-[150px]"
              value={managerId}
              onChange={(event) => {
                setManagerId(event.target.value);
                setPage(1);
              }}
              aria-label="客户经理"
            >
              <option value="">全部经理</option>
              {(managersQuery.data ?? []).map((manager) => (
                <option key={manager.id} value={manager.id}>
                  {manager.name}
                </option>
              ))}
            </Select>
            <WeekPicker
              value={week}
              onChange={(value) => {
                setWeek(value);
                setPage(1);
              }}
              includeDefault
            />
          </div>
        }
      />

      <ScoreViewTabs />

      {historyQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : historyQuery.isError ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="历史记录加载失败"
          description="请稍后重试。"
          action={
            <Button variant="outline" size="sm" onClick={() => void historyQuery.refetch()}>
              重试
            </Button>
          }
        />
      ) : !data || data.items.length === 0 ? (
        <StateBlock
          icon={History}
          title={hasFilter ? "没有符合条件的记录" : "暂无积分记录"}
          description={
            hasFilter
              ? "试试放宽筛选条件（清空周次或范围）。"
              : "还没有任何积分记录。先到「录入积分」页录入第一周的完成量。"
          }
        />
      ) : (
        <>
          <div className="overflow-x-auto rounded-md border border-border bg-background">
            <table className="w-max min-w-full text-[12.5px]">
              <thead>
                <tr className="border-b border-border text-left text-muted-foreground">
                  <th className="px-3 py-2 font-normal whitespace-nowrap">周次</th>
                  <th className="min-w-[190px] px-3 py-2 font-normal">取数区间（榜单口径）</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">范围</th>
                  <th className="min-w-[130px] px-3 py-2 font-normal">对象</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">名次</th>
                  <th className="px-3 py-2 font-normal text-right whitespace-nowrap">总得分</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">录入时间</th>
                  <th className="px-3 py-2 font-normal whitespace-nowrap">最近更新</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((row) => (
                  <tr key={row.id} className="border-b border-border/60 last:border-0">
                    <td className="px-3 py-1.5 font-medium tabular-nums">{row.week_label}</td>
                    <td className="px-3 py-1.5 tabular-nums text-muted-foreground">
                      {row.period_start} ~ {row.period_end}
                    </td>
                    <td className="px-3 py-1.5">
                      {row.scope_type === "group" ? (
                        <span className="inline-flex items-center gap-1.5">
                          <span className="text-muted-foreground">小组榜</span>
                          <DerivedBadge />
                        </span>
                      ) : (
                        <span className="text-muted-foreground">个人榜</span>
                      )}
                    </td>
                    <td className="px-3 py-1.5">
                      {row.manager_name ?? row.group_name ?? "—"}
                    </td>
                    <td className="px-3 py-1.5">
                      <RankBadge rank={row.rank_no} />
                    </td>
                    <td className="px-3 py-1.5 text-right font-medium tabular-nums">
                      {formatScore(row.total_score)}
                    </td>
                    <td className="px-3 py-1.5 tabular-nums text-muted-foreground">
                      {formatDateTime(row.created_at)}
                    </td>
                    <td className="px-3 py-1.5 tabular-nums text-muted-foreground">
                      {formatDateTime(row.updated_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <Pagination
            page={page}
            pageSize={pageSize}
            total={data.total}
            onPageChange={setPage}
            onPageSizeChange={(size) => {
              setPageSize(size);
              setPage(1);
            }}
          />
          <p className="text-[12px] text-muted-foreground">
            小组行为派生记录（成员汇总），其「录入时间」是最近一次重算的时间 ——
            改动的可能是任意一名成员，也可能是成员归属调整触发的全量重算。
          </p>
        </>
      )}
    </div>
  );
}
