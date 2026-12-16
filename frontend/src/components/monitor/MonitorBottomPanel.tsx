import { useState } from "react";
import { ChevronDown, Sparkles, Copy } from "lucide-react";

import type { IngestContract, MonitorSummary } from "@/api/monitor";
import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/toast";
import { FreshnessPill } from "@/components/monitor/FreshnessBanner";
import { IngestStatusBadge } from "@/components/common/badges";
import { cn } from "@/lib/utils";
import { formatDateTime, labelOf, SOURCE_GROUP_LABEL } from "@/lib/format";

/**
 * 看板底部折叠面板：采集状态 + 采集指南。
 *
 * ## 为什么放到底部
 * 采集状态（采集正常 / 今日事件 / 高价值 / 采集摘要）是**运维类指标**，
 * 属于"被盯着的、不是被读的"，与分析型内容（片区发生了什么事）不该同屏争抢注意力。
 * 底部折叠默认收起，一行摘要 + 点击展开。
 *
 * ## 两个折叠区
 * 1. 采集状态：FreshnessPill + StatStrip + IngestSummaryRow（原来在顶部的那三块）
 * 2. 采集指南：Agent 提示词 + 契约规范（与空状态引导共用同一份 `contractQuery.data`）
 */
export function MonitorBottomPanel({
  summary,
  contract,
}: {
  summary: MonitorSummary | undefined;
  contract: IngestContract | undefined;
}) {
  const [statusOpen, setStatusOpen] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);

  return (
    <div className="flex flex-col gap-2 border-t border-border pt-2">
      {/* ---------- 采集状态（折叠） ---------- */}
      <div className="rounded-md border border-border bg-background">
        <button
          type="button"
          onClick={() => setStatusOpen((v) => !v)}
          aria-expanded={statusOpen}
          className="flex w-full flex-wrap items-center gap-x-2 gap-y-1 px-3 py-1.5 text-left text-[12px] text-muted-foreground transition-colors hover:bg-accent/40"
        >
          <ChevronDown className={cn("size-3.5 shrink-0 transition-transform", !statusOpen && "-rotate-90")} />
          {summary ? <FreshnessPill freshness={summary.freshness} /> : null}
          <span className="text-border">|</span>
          <span>
            今日 <span className="tabular-nums text-foreground/80">{summary?.stats.today_events ?? 0}</span>
          </span>
          {summary?.pipeline_running ? (
            <span className="text-primary">正在采集（批次 #{summary.pipeline_run_id}）…</span>
          ) : null}
          <span className="ml-auto text-[11px]">{statusOpen ? "收起" : "展开"}</span>
        </button>

        {statusOpen && summary ? (
          <div className="border-t border-border/70 px-3 py-2.5">
            {/* 最近成功时间 */}
            <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
              <span>
                最近成功采集
                <span className="ml-1 tabular-nums text-foreground/80">
                  {formatDateTime(summary.freshness.last_success_at)}
                </span>
              </span>
            </div>

            {/* 指标条 */}
            <StatStrip summary={summary} />

            {/* 采集摘要 */}
            <IngestSummaryRow summary={summary} />
          </div>
        ) : null}
      </div>

      {/* ---------- 采集指南（折叠） ---------- */}
      <div className="rounded-md border border-border bg-background">
        <button
          type="button"
          onClick={() => setGuideOpen((v) => !v)}
          aria-expanded={guideOpen}
          className="flex w-full items-center gap-2 px-3 py-1.5 text-left transition-colors hover:bg-accent/40"
        >
          <Sparkles className="size-3.5 shrink-0 text-primary" />
          <span className="min-w-0 flex-1">
            <span className="block text-[12.5px] font-medium">采集指南与契约</span>
            <span className="mt-0.5 block text-[11.5px] text-muted-foreground">
              把提示词发给 AI 助手，让它实现采集并按契约提交
            </span>
          </span>
          <span className="shrink-0 text-[11.5px] text-muted-foreground">
            {guideOpen ? "收起" : "展开"}
          </span>
        </button>

        {guideOpen ? (
          <div className="border-t border-border/70 px-3 py-3">
            <AgentPromptSection contract={contract} />
          </div>
        ) : null}
      </div>
    </div>
  );
}

// ============================================================
// 子组件（从 MonitorDashboardPage 和 MonitorEmptyGuide 提取）
// ============================================================

function StatStrip({ summary }: { summary: MonitorSummary }) {
  const items: { label: string; value: number; tone?: "primary" | "warning" | "agent"; hint: string }[] = [
    { label: "今日事件", value: summary.stats.today_events, hint: "事件日期为今天" },
    { label: "强命中", value: summary.stats.strong_hits, tone: "primary", hint: "地理 + 主体锚点均命中" },
    { label: "待核验", value: summary.stats.candidate_hits, tone: "warning", hint: "需人工判断（仅今日）" },
    { label: "覆盖来源", value: summary.stats.source_count, hint: "今日有产出的来源数" },
    {
      label: "Agent 补充（累计）",
      value: summary.stats.agent_contributed_total,
      tone: "agent",
      hint: "累计由 Agent 宽搜补充的条数",
    },
  ];

  return (
    <div className="flex flex-wrap items-center gap-x-5 gap-y-1 px-0 py-1.5">
      {items.map((item) => (
        <div key={item.label} className="flex items-baseline gap-1.5" title={item.hint}>
          <span className="text-[12px] text-muted-foreground">{item.label}</span>
          <span
            className={`text-[15px] font-medium leading-none tabular-nums ${
              item.tone === "primary"
                ? "text-primary"
                : item.tone === "warning"
                  ? "text-amber-700"
                  : item.tone === "agent"
                    ? "text-cyan-700"
                    : "text-foreground"
            }`}
          >
            {item.value}
          </span>
        </div>
      ))}
    </div>
  );
}

function IngestSummaryRow({ summary }: { summary: MonitorSummary }) {
  const [open, setOpen] = useState(false);
  const runLabel = summary.latest_run_id ? `#${summary.latest_run_id}` : "—";
  const finished = formatDateTime(summary.latest_run_finished_at);

  return (
    <div className="mt-2 rounded-md border border-border/70">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-x-2 gap-y-1 px-3 py-1.5 text-left text-[12px] text-muted-foreground transition-colors hover:bg-accent/40"
      >
        <ChevronDown className={cn("size-3.5 shrink-0 transition-transform", !open && "-rotate-90")} />
        <span className="font-medium text-foreground/70">本次采集摘要</span>
        <span className="text-border">|</span>
        <span>
          批次 <span className="tabular-nums text-foreground/80">{runLabel}</span>
        </span>
        <span className="text-border">·</span>
        <IngestStatusBadge status={summary.latest_run_status ?? ""} />
        <span className="text-border">·</span>
        <span>
          归一 <span className="tabular-nums text-foreground/80">{summary.merged_count ?? "—"}</span>
        </span>
        <span className="text-border">·</span>
        <span className="tabular-nums">{finished}</span>
      </button>

      {open ? (
        <div className="border-t border-border/70 px-3 py-2">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-[12.5px] sm:grid-cols-3">
            <div className="flex items-baseline gap-1.5">
              <dt className="shrink-0 text-muted-foreground">批次事件数</dt>
              <dd className="min-w-0 flex-1 truncate font-medium tabular-nums text-foreground/90">
                {summary.latest_run_event_count ?? "—"}
              </dd>
            </div>
            <div className="flex items-baseline gap-1.5">
              <dt className="shrink-0 text-muted-foreground">噪音拦截</dt>
              <dd className="min-w-0 flex-1 truncate font-medium tabular-nums text-foreground/90">
                {summary.noise_blocked ?? "—"}
              </dd>
            </div>
          </dl>
          {Object.keys(summary.source_counts).length > 0 ? (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {Object.entries(summary.source_counts).map(([group, count]) => (
                <span
                  key={group}
                  className="rounded-sm border border-border px-1.5 py-0.5 text-[11.5px] leading-none text-muted-foreground"
                >
                  {labelOf(SOURCE_GROUP_LABEL, group)} {count}
                </span>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function AgentPromptSection({ contract }: { contract: IngestContract | undefined }) {
  const toast = useToast();
  const [showContract, setShowContract] = useState(false);

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      toast.success(`${label}已复制到剪贴板`);
    } catch {
      toast.info("浏览器拒绝了剪贴板访问，请手动选中下方文本复制");
    }
  }

  if (!contract) {
    return <p className="text-[12.5px] text-muted-foreground">正在载入提示词…</p>;
  }

  return (
    <div className="flex flex-col gap-3">
      <p className="text-[12.5px] leading-relaxed text-muted-foreground">
        复制下方提示词发给你的 AI 助手（TeleAgent、WorkBuddy 等），它会先跟你确认要采集什么，再按契约提交。
      </p>

      <div className="rounded-md border border-border">
        <div className="flex flex-wrap items-center gap-2 border-b border-border/70 px-2.5 py-1.5">
          <span className="text-[12.5px] font-medium">交给 Agent 的提示词</span>
          <span className="text-[11.5px] text-muted-foreground">已带上本工作台地址，直接发即可</span>
          <Button
            variant="outline"
            size="sm"
            className="ml-auto h-7"
            onClick={() => copyText(contract.agent_prompt, "提示词")}
          >
            <Copy className="size-3.5" />
            复制
          </Button>
        </div>
        <pre className="max-h-[340px] overflow-auto px-2.5 py-2 text-[11.5px] leading-relaxed text-foreground/85">
          {contract.agent_prompt}
        </pre>
      </div>

      <div className="rounded-md border border-border">
        <button
          type="button"
          onClick={() => setShowContract((v) => !v)}
          aria-expanded={showContract}
          className="flex w-full items-center gap-2 px-2.5 py-2 text-left transition-colors hover:bg-accent/40"
        >
          <span className="min-w-0 flex-1">
            <span className="block text-[12.5px] font-medium">契约规范（接口 / 字段 / 枚举 / 纪律）</span>
            <span className="mt-0.5 block text-[11.5px] text-muted-foreground">
              由代码生成，不会与实现不一致
            </span>
          </span>
          <span className="shrink-0 text-[11.5px] text-muted-foreground">
            {showContract ? "收起" : "展开"}
          </span>
        </button>
        {showContract ? (
          <div className="border-t border-border/70 px-3 py-3">
            <ContractDetails contract={contract} onCopy={copyText} />
          </div>
        ) : null}
      </div>
    </div>
  );
}

/** 渲染 **强调** 文本 */
function RichText({ text }: { text: string }) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return (
    <>
      {parts.map((part, index) =>
        index % 2 === 1 ? (
          <span key={index} className="font-medium text-foreground/90">
            {part}
          </span>
        ) : (
          <span key={index}>{part}</span>
        ),
      )}
    </>
  );
}

function ContractDetails({
  contract,
  onCopy,
}: {
  contract: IngestContract;
  onCopy: (text: string, label: string) => void;
}) {
  const eventFields = contract.models.event ?? [];
  const requiredCount = eventFields.filter((f) => f.required).length;

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
        <span>
          契约版本 <span className="font-medium text-foreground">{contract.contract_version}</span>
        </span>
        <span className="text-border">|</span>
        <span>
          事件字段 {eventFields.length} 个（{requiredCount} 必填）
        </span>
      </div>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">调用时序</h4>
        <ol className="flex flex-col gap-1">
          {contract.flow.map((step, index) => (
            <li key={step} className="flex gap-2 text-[11.5px] leading-relaxed">
              <span className="shrink-0 text-muted-foreground">{index + 1}.</span>
              <span className="min-w-0 text-foreground/85">
                <RichText text={step} />
              </span>
            </li>
          ))}
        </ol>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">接口</h4>
        <div className="overflow-x-auto">
          <table className="w-max min-w-full text-[11.5px]">
            <thead>
              <tr className="border-b border-border text-left text-muted-foreground">
                <th className="px-2 py-1 font-normal">方法</th>
                <th className="px-2 py-1 font-normal">路径</th>
                <th className="px-2 py-1 font-normal">作用</th>
              </tr>
            </thead>
            <tbody>
              {contract.endpoints.map((ep) => (
                <tr key={ep.path} className="border-b border-border/50 last:border-0">
                  <td className="whitespace-nowrap px-2 py-1 font-medium">{ep.method}</td>
                  <td className="whitespace-nowrap px-2 py-1 font-mono">{ep.path}</td>
                  <td className="min-w-[220px] px-2 py-1 text-muted-foreground">
                    <RichText text={ep.purpose} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">
          事件字段<span className="ml-1.5 font-normal text-muted-foreground">（从代码生成）</span>
        </h4>
        <div className="max-h-72 overflow-auto rounded-sm border border-border">
          <table className="w-max min-w-full text-[11.5px]">
            <thead className="sticky top-0 bg-background">
              <tr className="border-b border-border text-left text-muted-foreground">
                <th className="px-2 py-1 font-normal">字段</th>
                <th className="px-2 py-1 font-normal">必填</th>
                <th className="px-2 py-1 font-normal">谁负责</th>
                <th className="px-2 py-1 font-normal">说明</th>
              </tr>
            </thead>
            <tbody>
              {eventFields.map((f) => (
                <tr key={f.name} className="border-b border-border/50 align-top last:border-0">
                  <td className="whitespace-nowrap px-2 py-1 font-mono">{f.name}</td>
                  <td className="whitespace-nowrap px-2 py-1">
                    {f.required ? <span className="text-primary">必填</span> : <span className="text-muted-foreground">可选</span>}
                  </td>
                  <td className="whitespace-nowrap px-2 py-1 text-muted-foreground">{f.owner}</td>
                  <td className="min-w-[260px] px-2 py-1 text-muted-foreground">
                    <RichText text={f.note ?? f.description ?? "—"} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">枚举取值</h4>
        <dl className="flex flex-col gap-2">
          {Object.entries(contract.enums).map(([key, item]) => (
            <div key={key} className="flex flex-wrap items-baseline gap-x-2 text-[11.5px]">
              <dt className="shrink-0 font-mono text-foreground/85">{key}</dt>
              <dd className="min-w-0 flex-1 text-muted-foreground">
                {item.values ? (
                  <>
                    <span className="font-mono">{item.values.join(" / ")}</span>
                    {item.degrade_to ? (
                      <span className="ml-1.5">（未知值 → <span className="font-mono">{item.degrade_to}</span>）</span>
                    ) : (
                      <span className="ml-1.5">（未知值原样保留）</span>
                    )}
                  </>
                ) : (
                  <span className="text-foreground/70">
                    <RichText text={item.note} />
                  </span>
                )}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">必须遵守的纪律</h4>
        <ul className="flex flex-col gap-1.5">
          {contract.disciplines.map((d) => (
            <li key={d.title} className="text-[11.5px] leading-relaxed">
              <span className="font-medium text-foreground/90">{d.title}</span>
              <span className="text-muted-foreground">{" — "}<RichText text={d.detail} /></span>
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h4 className="mb-1.5 text-[12.5px] font-medium">
          由工作台计算的字段<span className="ml-1.5 font-normal text-muted-foreground">（这些不用你上报）</span>
        </h4>
        <ul className="flex flex-col gap-1">
          {contract.computed_by_workbench.map((c) => (
            <li key={c.field} className="text-[11.5px] leading-relaxed text-muted-foreground">
              <span className="font-mono text-foreground/85">{c.field}</span>
              {" — "}
              <RichText text={c.note} />
            </li>
          ))}
        </ul>
      </section>

      <div className="rounded-md border border-border">
        <div className="flex items-center gap-2 border-b border-border/70 px-2.5 py-1.5">
          <span className="text-[12px] font-medium">可直接照抄的请求体</span>
          <Button
            variant="outline"
            size="sm"
            className="ml-auto h-7"
            onClick={() => onCopy(JSON.stringify(contract.example_events, null, 2), "请求体")}
          >
            <Copy className="size-3.5" />
            复制
          </Button>
        </div>
        <pre className="max-h-64 overflow-auto px-2.5 py-2 text-[11.5px] leading-relaxed">
          {JSON.stringify(contract.example_events, null, 2)}
        </pre>
      </div>

      {contract.docs?.contract_human ? (
        <p className="text-[11.5px] leading-relaxed text-muted-foreground">
          完整规范：
          <a
            href={contract.docs.contract_human}
            target="_blank"
            rel="noopener noreferrer"
            className="ml-1 text-primary underline underline-offset-2 hover:no-underline"
          >
            在浏览器中打开
          </a>
        </p>
      ) : null}
    </div>
  );
}
