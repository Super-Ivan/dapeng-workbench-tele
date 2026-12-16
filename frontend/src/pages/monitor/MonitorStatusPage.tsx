import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Activity } from "lucide-react";
import { useState } from "react";

import { monitorApi, type IngestRunOut } from "@/api/monitor";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { IngestStatusBadge } from "@/components/common/badges";
import { FreshnessBanner, FreshnessPill } from "@/components/monitor/FreshnessBanner";
import { ManualIngestButton } from "@/components/monitor/ManualIngestButton";
import { MonitorViewTabs } from "@/components/monitor/MonitorViewTabs";
import { QualityTrendChart } from "@/components/monitor/QualityTrendChart";
import { Button } from "@/components/ui/button";
import {
  formatDateTime,
  formatDuration,
  INGEST_SLOT_LABEL,
  INGEST_TRIGGER_LABEL,
  labelOf,
} from "@/lib/format";

/**
 * 采集状态页（`/monitor/status`，m4 §3.2）。
 *
 * ## 为什么四块内容一次取全
 *
 * 概览 / 来源覆盖 / 批次历史 / 质量趋势都以「最近批次」为锚点。拆成四个请求会出现
 * 「趋势图已更新、批次表还是旧的」这类半新半旧的画面，用户无从判断哪个是真的。
 * 后端因此把它们合并进 `GET /api/monitor/status` 一个响应。
 *
 * ## 「来源覆盖表」有一处必须如实说明的局限
 *
 * §7 要求「每个已配置来源在每次批次中必须有状态记录」。但当前契约里既没有
 * 「已配置来源清单」，也没有逐来源状态字段 —— **「某来源成功但产出 0 条」与
 * 「该来源被静默跳过」在数据上无法区分**，两者都不会出现在这张表里。
 * 界面照实说明这一点，而不是把表画满让人以为覆盖是完整的。
 */
const RUNS_PAGE_SIZE = 20;

/**
 * 批次历史里的四列「采集质量」计数（来自采集器上报）。
 *
 * 它们**不是常量都要显示** —— 实测绝大多数批次只上报了强命中，其余三项为 null，
 * 四列一起出会变成半张表的「—」。所以改由 `visibleQualityColumns()` 按当前这批
 * 数据逐列判断，全为 null 的列整列（表头 + 单元格）不渲染。
 */
const QUALITY_COLUMNS = [
  { key: "merged_count", label: "归一后" },
  { key: "strong_hits", label: "强命中" },
  { key: "candidate_hits", label: "待核验" },
  { key: "noise_blocked", label: "噪音拦截" },
] as const satisfies readonly { key: keyof IngestRunOut; label: string }[];

/** 当前这批批次里**至少有一条有值**的质量列。四列各自独立判断。 */
function visibleQualityColumns(runs: IngestRunOut[]) {
  return QUALITY_COLUMNS.filter((column) =>
    runs.some((run) => run[column.key] !== null && run[column.key] !== undefined),
  );
}

/**
 * `IngestRunOut` 的本地收窄：后端已新增 `is_timeout` 显式字段，但共享的
 * `@/api/monitor` 类型声明由另一条 lane 维护，本页不并发改动它（避免冲突），
 * 仅在此按交集声明使用。后端契约见 `schemas/monitor.py::IngestRunOut.is_timeout`。
 */
type IngestRunWithTimeout = IngestRunOut & { is_timeout?: boolean };

/**
 * 超时批次判定（**用后端显式字段，不再匹配 `error_msg` 文案**）。
 *
 * `sweep_timed_out_runs`（services/ingest.py）把挂起超过 30 分钟的批次标为 `failed`
 * 并置 `is_timeout=true`。这类批次的 `duration_seconds` 是「在被清理那一刻才落
 * finished_at」算出的挂起时长，不是真实耗时 —— 直接显示会出现「276 分 55 秒」与
 * 「超过 30 分钟未结束」并存的矛盾。
 *
 * 用 `is_timeout` 而非 `error_msg.includes("采集超时")`：后者是**文案耦合**，
 * 后端改一次措辞前端就静默失效；而且采集器上报的 `error_msg` 也可能提到某个来源
 * 请求超时，那类批次 `is_timeout=false`（耗时真实），不该被替换。
 */
function isTimeoutRun(run: IngestRunWithTimeout): boolean {
  return run.is_timeout === true;
}

/**
 * 失败原因文案。
 *
 * `error_msg`（批次级摘要）常为空，失败来源名在 `failed_sources` 里。两者皆空时
 * **不留纯「—」** —— 那会让失败批次看起来像"没有原因"，而事实是原因在服务端日志里。
 */
function failureReasonText(run: IngestRunOut): string {
  if (run.error_msg) return run.error_msg;
  const sourceText = failedSourceText(run.failed_sources);
  if (sourceText) return sourceText;
  if (run.status === "failed") return "未知原因（详见服务端日志）";
  return "—";
}

export function MonitorStatusPage() {
  const [page, setPage] = useState(1);

  const statusQuery = useQuery({
    queryKey: ["monitor", "status", page],
    queryFn: () => monitorApi.status({ page, page_size: RUNS_PAGE_SIZE }),
  });

  const data = statusQuery.data;
  const runs = data?.runs ?? [];
  /**
   * 实际渲染的质量列。**按当前这一页的批次逐列判断**：某列全为 null 就整列不渲染，
   * 某列只要有一条有值就保留（例如 renewal 批次只有 `strong_hits` 有值，
   * 那一列就该留着，其余三项才隐藏）。
   */
  const qualityColumns = visibleQualityColumns(runs);
  /** 空表的 colSpan：固定 8 列 + 质量列数（时段/触发/失败原因等都在固定 8 列内）。 */
  const columnCount = 8 + qualityColumns.length;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/*
        两段式页头：第 1 段标题 + Tab，第 2 段模块动作。
        手动采集放在第 2 段 —— 它不是视图切换，和 Tab 同排会让两种高度错落。
      */}
      <PageHeader
        title="采集状态"
        subtitle="Agent 提交质量验收台：批次历史、新鲜度与近 14 天质量趋势（V0.3 D104）。"
        actions={<MonitorViewTabs active="status" />}
        toolbar={
          <ManualIngestButton
            disabled={data?.running !== null && data?.running !== undefined}
            runningRunId={data?.running?.id ?? null}
            onFinished={() => void statusQuery.refetch()}
          />
        }
      />

      {statusQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : statusQuery.isError || !data ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="采集状态加载失败"
          description="请稍后重试；若持续失败请检查后端服务。"
          action={
            <Button variant="outline" size="sm" onClick={() => void statusQuery.refetch()}>
              重试
            </Button>
          }
        />
      ) : (
        <>
          <FreshnessBanner freshness={data.freshness} />

          {/* ---------- 概览区 ---------- */}
          <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
            <StatCell
              label="最近成功采集"
              value={formatDateTime(data.freshness.last_success_at)}
              hint={
                data.freshness.lag_hours !== null
                  ? `距今 ${data.freshness.lag_hours.toFixed(1)} 小时`
                  : "尚无成功记录"
              }
              tone={data.freshness.status === "fresh" ? "default" : "warning"}
            />
            <StatCell
              label="连续失败批次"
              value={String(data.consecutive_failures)}
              hint="自最近一次成功以来"
              tone={data.consecutive_failures > 0 ? "warning" : "default"}
            />
            <StatCell
              label="当前状态"
              /* 只讲状态：时间归上面「最近成功采集」卡（showLag={false} 即去掉重复的「（X 小时前）」） */
              valueNode={<FreshnessPill freshness={data.freshness} showLag={false} />}
              hint={data.running ? `批次 #${data.running.id} 运行中` : "无运行中的批次"}
            />
            <StatCell
              label="批次总数"
              value={String(data.runs_total)}
              hint="不自动清理，用于异常追溯"
            />
          </div>

          {/* ---------- 来源覆盖表已移除（V0.3 D104）----------
              契约无逐来源状态字段，Agent 模式下来源清单不固定。
              如需查看来源分组计数，见批次历史中的 source_counts。 */}

          {/* ---------- 质量趋势 ---------- */}
          <section className="flex flex-col gap-1.5">
            <h3 className="text-[13px] font-medium">质量趋势（近 14 天）</h3>
            <QualityTrendChart points={data.trend} />
            <p className="text-[12px] leading-relaxed text-muted-foreground">
              拦截数暴涨说明匹配规则过松或噪声源增多；长期恒为 0 则要警惕规则已失效、噪声被放进来。
              只看总条数这两种异常都看不出来，所以三项必须分列。
            </p>
          </section>

          {/* ---------- 批次历史 ---------- */}
          <section className="flex flex-col gap-1.5">
            <h3 className="text-[13px] font-medium">批次历史</h3>
            <div className="overflow-x-auto rounded-md border border-border bg-background">
              {/* `w-max min-w-full`：让表格按内容撑开并由外层滚动，而非被容器压扁（见事件列表页注释） */}
              <table className="w-max min-w-full text-[12.5px]">
                <thead>
                  <tr className="border-b border-border text-left text-muted-foreground">
                    <th className="px-3 py-2 font-normal whitespace-nowrap">批次</th>
                    <th className="px-3 py-2 font-normal whitespace-nowrap">开始时间</th>
                    <th className="px-3 py-2 font-normal whitespace-nowrap">时段</th>
                    <th className="px-3 py-2 font-normal whitespace-nowrap">触发</th>
                    <th className="px-3 py-2 font-normal whitespace-nowrap">耗时</th>
                    <th className="px-3 py-2 font-normal whitespace-nowrap">状态</th>
                    {/* 质量 4 列：全为 null 的列整列不渲染，避免半张表的「—」 */}
                    {qualityColumns.map((column) => (
                      <th key={column.key} className="px-3 py-2 font-normal whitespace-nowrap text-right">
                        {column.label}
                      </th>
                    ))}
                    <th className="px-3 py-2 font-normal whitespace-nowrap text-right">事件数</th>
                    <th className="min-w-[240px] px-3 py-2 font-normal">失败原因</th>
                  </tr>
                </thead>
                <tbody>
                  {data.runs.length === 0 ? (
                    <tr>
                      <td colSpan={columnCount} className="px-3 py-6 text-center text-muted-foreground">
                        <Activity className="mx-auto mb-1 size-4" />
                        还没有任何采集批次。可点右上角「手动采集」触发一次。
                      </td>
                    </tr>
                  ) : (
                    data.runs.map((run) => (
                      <tr key={run.id} className="border-b border-border/60 last:border-0">
                        <td className="px-3 py-1.5 tabular-nums text-muted-foreground whitespace-nowrap">
                          #{run.id}
                        </td>
                        <td className="px-3 py-1.5 tabular-nums whitespace-nowrap">
                          {formatDateTime(run.started_at)}
                        </td>
                        <td className="px-3 py-1.5 text-muted-foreground whitespace-nowrap">
                          {labelOf(INGEST_SLOT_LABEL, run.slot)}
                        </td>
                        <td className="px-3 py-1.5 text-muted-foreground whitespace-nowrap">
                          {labelOf(INGEST_TRIGGER_LABEL, run.trigger)}
                        </td>
                        <td className="px-3 py-1.5 tabular-nums text-muted-foreground whitespace-nowrap">
                          {/*
                            超时批次不显示失真的挂起时长（见 isTimeoutRun）。显示「超时」，
                            把真实原因留在失败原因列与 title 里。
                          */}
                          {isTimeoutRun(run) ? (
                            <span className="text-amber-700" title={run.error_msg ?? "超过 30 分钟未结束"}>
                              超时
                            </span>
                          ) : (
                            formatDuration(run.duration_seconds)
                          )}
                        </td>
                        <td className="px-3 py-1.5 whitespace-nowrap">
                          <IngestStatusBadge status={run.status} />
                        </td>
                        {qualityColumns.map((column) => {
                          const value = run[column.key];
                          return (
                            <td key={column.key} className="px-3 py-1.5 text-right tabular-nums">
                              {value ?? "—"}
                            </td>
                          );
                        })}
                        <td className="px-3 py-1.5 text-right tabular-nums">{run.event_count ?? "—"}</td>
                        <td className="max-w-[240px] px-3 py-1.5 text-muted-foreground">
                          {/*
                            「部分成功」的批次必须能看出是**哪个来源**失败了。
                            `error_msg` 是批次级摘要（常常为空），失败来源名在
                            `failed_sources` 里 —— 不渲染它就等于批次表只告诉人"出过问题"
                            却不说是哪儿，排查还得去翻日志。两者皆空时也不留「—」。
                          */}
                          {failureReasonText(run)}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <Pagination
              page={page}
              pageSize={RUNS_PAGE_SIZE}
              total={data.runs_total}
              onPageChange={setPage}
            />
          </section>
        </>
      )}
    </div>
  );
}

function StatCell({
  label,
  value,
  valueNode,
  hint,
  tone = "default",
}: {  label: string;
  value?: string;
  valueNode?: React.ReactNode;
  hint: string;
  tone?: "default" | "primary" | "warning";
}) {
  const valueTone =
    tone === "primary" ? "text-primary" : tone === "warning" ? "text-amber-700" : "text-foreground";
  return (
    <div className="rounded-md border border-border bg-background px-3 py-2">
      <div className="text-[12px] text-muted-foreground">{label}</div>
      <div className={`mt-0.5 text-[15px] font-medium leading-tight tabular-nums ${valueTone}`}>
        {valueNode ?? value}
      </div>
      <div className="mt-0.5 text-[11.5px] leading-snug text-muted-foreground">{hint}</div>
    </div>
  );
}

/**
 * 批次失败的来源名 → 一句话文案。
 *
 * 当前契约里 `failed_sources` 是「来源名 + 错误摘要」的对象数组（键名并未严格约定），
 * 所以这里对 `source` / `name` 两种键都做兼容 —— 宁可多兼容一个键，
 * 也不要在采集层换个键名时让整列静默变成「—」而无人察觉。
 */
function failedSourceText(
  failedSources: Record<string, unknown>[] | null | undefined,
): string | null {
  if (!failedSources || failedSources.length === 0) return null;
  const names = failedSources
    .map((item) => String(item.source ?? item.name ?? "") || "未知来源")
    .filter(Boolean);
  return names.length ? `失败来源：${names.join("、")}` : null;
}
