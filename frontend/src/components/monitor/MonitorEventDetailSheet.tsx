import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ExternalLink, FolderTree, Link2, Loader2, Target } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { monitorApi, type MonitorEventListItem } from "@/api/monitor";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import {
  ConfidenceBadge,
  EventTypeBadge,
  NoiseBadge,
} from "@/components/common/badges";
import { StateBlock } from "@/components/common/PageHeader";
import { EventLinkEditor } from "@/components/monitor/EventLinkEditor";
import { EventMarkButtons } from "@/components/monitor/EventMarkButtons";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { formatDate, formatDateTime, labelOf, SOURCE_GROUP_LABEL } from "@/lib/format";

/**
 * 事件详情抽屉。
 *
 * ## 为什么用抽屉而不是独立路由页
 *
 * m4 §3.1 的路由表**只有 4 条**（看板 / 事件列表 / 项目池 / 采集状态），没有事件详情路由；
 * 而 §4.3、§4.6 又反复引用「事件详情页」。这里按"详情是列表/看板的子视图"处理：
 * 用抽屉打开，返回时列表的筛选与滚动位置都还在 —— 这正是"看一条信号再决定要不要转商机"
 * 这个高频动作需要的体验。若做成路由页，来回一次就会丢掉筛选条件。
 *
 * ## 允许工作台写入的字段只在这里
 *
 * 事件的其余字段全部由采集层写入、工作台只读（m4 §2.1 数据权属）。本抽屉里有四处写入：
 * 补关联客户、关联项目、标注板块、转商机。**不要在这里加"编辑标题"之类的东西** ——
 * 那会破坏"事件是采集层产出的历史证据"这个前提：写错的关联可以改回来，
 * 但改过的正文就再也分不清哪句是采集来的、哪句是人写的了。
 */
export function MonitorEventDetailSheet({
  eventId,
  fallback,
  onClose,
  onConvert,
}: {
  eventId: number | null;
  /** 列表里已有的行数据，用于在详情加载完成前先渲染标题（避免抽屉开出一片空白）。 */
  fallback?: MonitorEventListItem | null;
  onClose: () => void;
  onConvert: (eventId: number, customerId: number | null, canConvert: boolean) => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [customerId, setCustomerId] = useState<number | null>(null);

  const detailQuery = useQuery({
    queryKey: ["monitor", "event", eventId],
    queryFn: () => monitorApi.event(eventId as number),
    enabled: eventId !== null,
  });

  const detail = detailQuery.data;

  // 抽屉换事件时把选择器重置成该事件当前的关联客户，而不是沿用上一条的选择
  useEffect(() => {
    setCustomerId(detail?.customer?.id ?? null);
  }, [detail?.id, detail?.customer?.id]);

  const linkMutation = useMutation({
    mutationFn: (value: number | null) => monitorApi.linkCustomer(eventId as number, { customer_id: value }),
    onSuccess: (data) => {
      toast.success(data.customer ? `已关联客户：${data.customer.name}` : "已解除关联");
      queryClient.invalidateQueries({ queryKey: ["monitor", "event", eventId] });
      // 事件列表与看板的「关联客户」列也要跟着变，不能只刷新详情
      queryClient.invalidateQueries({ queryKey: ["monitor"] });
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "关联客户失败，请稍后重试");
    },
  });

  const open = eventId !== null;
  const changed = detail ? customerId !== (detail.customer?.id ?? null) : false;

  return (
    <Sheet open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
      <SheetContent side="right" className="w-full gap-0 overflow-y-auto sm:max-w-2xl">
        <SheetHeader className="border-b border-border px-4 py-3">
          <SheetTitle className="pr-6 text-[14.5px] leading-snug">
            {detail?.title ?? fallback?.title ?? "事件详情"}
          </SheetTitle>
        </SheetHeader>

        <div className="px-4 py-3">
          {detailQuery.isLoading ? (
            <div className="flex items-center gap-2 py-8 text-[13px] text-muted-foreground">
              <Loader2 className="size-4 animate-spin" />
              正在加载事件详情…
            </div>
          ) : detailQuery.isError ? (
            <StateBlock
              tone="danger"
              icon={AlertTriangle}
              title="事件详情加载失败"
              description={
                detailQuery.error instanceof ApiError ? detailQuery.error.detail : "请稍后重试。"
              }
              action={
                <Button variant="outline" size="sm" onClick={() => void detailQuery.refetch()}>
                  重试
                </Button>
              }
            />
          ) : detail ? (
            <div className="flex flex-col gap-3.5">
              <div className="flex flex-wrap items-center gap-1">
                <EventTypeBadge eventType={detail.event_type} />
                <ConfidenceBadge confidence={detail.confidence} />
                <NoiseBadge isNoise={detail.is_noise} />
                {detail.is_archived ? (
                  <span
                    className="rounded-sm border border-border bg-muted px-1.5 py-0.5 text-[11px] leading-none text-muted-foreground"
                    title="已归档：人的主观批注「我看过了 / 不关心」。默认不展示但不删除；与「噪音」的客观判定不同"
                  >
                    已归档
                  </span>
                ) : null}
              </div>

              {/*
                ---------- 两个首要动作 ----------
                看一条动态的人要做的事无非两件：**去读原文**、**标记一下**。
                原先「打开原文」被放在抽屉最底部（读完一屏才看到），
                而这恰恰是最该一眼可见的入口 —— 现上移到标题正下方。
              */}
              <div className="flex flex-wrap items-center gap-2">
                {/*
                  在详情抽屉里，无链接时的说明**保留**（与卡片不同）。
                  卡片受"不留空位"约束（验收 23，首屏信息密度优先）；
                  而抽屉是**排查场域** —— 排查"这条为什么打不开原文"时，
                  「采集层未提供」与「链接被源站删了」是两种完全不同的结论，
                  给一句明确的话比留白有用。
                */}
                {detail.url ? (
                  <a
                    href={detail.url}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1.5 rounded-md border border-primary/40 bg-primary/5 px-2.5 py-1.5 text-[12.5px] leading-none text-primary transition-colors hover:bg-primary/10"
                    title={detail.url}
                  >
                    <ExternalLink className="size-3.5" />
                    查看原文
                  </a>
                ) : (
                  <span
                    className="inline-flex items-center gap-1.5 rounded-md border border-dashed border-border px-2.5 py-1.5 text-[12.5px] leading-none text-muted-foreground"
                    title="该来源的解析规则可能没有取到链接字段"
                  >
                    <ExternalLink className="size-3.5" />
                    采集未提供原文链接
                  </span>
                )}

                <span className="text-border">|</span>
                <EventMarkButtons event={detail} />
                <span className="text-[12px] text-muted-foreground">
                  关注=值得重点看；归档=已处理/不关心（与「噪音」不同，无需去改采集规则）
                </span>
              </div>

              {/*
                ---------- 重点信息区（V2.2）----------
                看一条动态最先要弄清的四件事：说了什么（摘要）、什么时候（事件时间）、
                谁招的标（招标单位）、谁中的标（中标单位）。原先这些和 12 项元数据
                平铺在同一个网格里，重点被稀释 —— 现在单独成区、加粗提亮。

                展示规则（用户拍板）：
                - 招标单位：优先 tendering_org（契约1.5新字段）；未提供时回落
                  显示 department（历史数据兼容，悬停有说明）。
                - 中标单位：严格限定 result / signing 类事件 —— 谁中标是采购动作的
                  终局信息，其他类型即使误传了该值也不展示。
              */}
              <div className="rounded-md border border-primary/30 bg-primary/[0.04] px-3.5 py-3">
                {detail.summary ? (
                  <p className="text-[13px] font-medium leading-relaxed text-foreground">
                    {detail.summary}
                  </p>
                ) : null}

                {detail.summary ? (
                  <div className="mt-2.5 border-t border-primary/15 pt-2.5" />
                ) : null}

                <dl className="flex flex-col gap-1.5">
                  <div className="flex items-baseline gap-2">
                    <dt className="shrink-0 text-[11.5px] text-muted-foreground">事件时间</dt>
                    <dd className="min-w-0 flex-1 break-words text-[13px] font-semibold text-foreground">
                      {formatDate(detail.event_date)}
                    </dd>
                  </div>
                  {detail.tendering_org ?? detail.department ? (
                    <div
                      className="flex items-baseline gap-2"
                      title={
                        detail.tendering_org
                          ? undefined
                          : "采集层未提供招标单位字段，此处显示匹配到的所属部门（近似采购方）"
                      }
                    >
                      <dt className="shrink-0 text-[11.5px] text-muted-foreground">招标单位</dt>
                      <dd className="min-w-0 flex-1 break-words text-[13px] font-semibold text-foreground">
                        {detail.tendering_org ?? detail.department}
                      </dd>
                    </div>
                  ) : null}
                  {(detail.event_type === "result" || detail.event_type === "signing") &&
                  detail.winning_org ? (
                    <div className="flex items-baseline gap-2">
                      <dt className="shrink-0 text-[11.5px] text-muted-foreground">中标单位</dt>
                      <dd className="min-w-0 flex-1 break-words text-[13px] font-semibold text-foreground">
                        {detail.winning_org}
                      </dd>
                    </div>
                  ) : null}
                </dl>
              </div>

              <FieldGrid
                rows={[
                  ["来源", detail.source],
                  ["来源分组", labelOf(SOURCE_GROUP_LABEL, detail.source_group)],
                  ["事件日期", formatDate(detail.event_date)],
                  ["街道范围", detail.street_scope ?? "未限定"],
                  ["所属部门", detail.department ?? "—"],
                  ["采集批次", `#${detail.run_id}`],
                  ["入库时间", formatDateTime(detail.created_at)],
                  ["内容指纹", <code key="hash" className="text-[11.5px]">{detail.content_hash.slice(0, 16)}…</code>],
                ]}
              />

              {/*
                ---------- 项目与板块归属（人工修正采集匹配结果）----------
                原先这两项是 FieldGrid 里两行只读文字，看到"挂错项目"只能回采集侧改规则。
                现在就地可改：项目可选可清；板块在同一处标注来源（采集匹配 / 人工 / 随项目继承），
                已关联项目时板块入口置灰并说明原因（后端会 409）。
                事件正文（标题/摘要/日期/来源）仍然只读 —— 见本文件顶部注释。
              */}
              <section>
                <SectionTitle>
                  <span className="inline-flex items-center gap-1.5">
                    <FolderTree className="size-3.5" />
                    项目与板块归属
                  </span>
                </SectionTitle>
                <p className="mb-1.5 text-[12.5px] leading-snug text-muted-foreground">
                  采集匹配之外可人工修正，改动写入审计日志。板块随项目走：关联了项目，板块即由该项目继承。
                </p>
                <EventLinkEditor detail={detail} />
              </section>

              {/* ---------- 已转出的商机 ---------- */}
              {detail.related_opportunities.length > 0 ? (
                <section>
                  <SectionTitle>已转为商机（{detail.related_opportunities.length} 条）</SectionTitle>
                  <ul className="flex flex-col gap-1">
                    {detail.related_opportunities.map((opp) => (
                      <li key={opp.id}>
                        <Link
                          to={`/opportunities/${opp.id}`}
                          className="text-[13px] text-primary underline-offset-2 hover:underline"
                        >
                          {opp.title}
                        </Link>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {/* ---------- 转商机 ---------- */}
              <section>
                <SectionTitle>转为商机</SectionTitle>
                {detail.can_convert ? (
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      onClick={() => onConvert(detail.id, detail.customer?.id ?? null, detail.can_convert)}
                    >
                      <Target className="size-3.5" />
                      {detail.related_opportunities.length > 0 ? "再转一条商机" : "转为商机"}
                    </Button>
                    <span className="text-[12.5px] text-muted-foreground">
                      信号只是线索，是否真机会由人判断 —— 商机永远不会被自动创建。
                    </span>
                  </div>
                ) : (
                  // 不可转的原因由后端给，前端直接展示，不自己拼文案
                  <p className="flex items-start gap-1.5 text-[12.5px] text-amber-700">
                    <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
                    {detail.convert_blocked_reason ?? "该事件不可转为商机"}
                  </p>
                )}
              </section>

              {/* ---------- 补关联客户（§4.6）：与项目/板块同属「人工补关联」 ---------- */}
              <section>
                <SectionTitle>
                  <span className="inline-flex items-center gap-1.5">
                    <Link2 className="size-3.5" />
                    关联客户
                  </span>
                </SectionTitle>
                <p className="mb-1.5 text-[12.5px] text-muted-foreground">
                  采集层不认识工作台的客户清单，此处人工补关联；改动会写入审计日志。
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  <CustomerPicker
                    className="w-[300px]"
                    value={customerId}
                    onChange={setCustomerId}
                    placeholder="搜索客户名称或直销编码"
                  />
                  <Button
                    size="sm"
                    disabled={!changed || linkMutation.isPending}
                    onClick={() => linkMutation.mutate(customerId)}
                  >
                    {linkMutation.isPending ? "保存中…" : "保存关联"}
                  </Button>
                  {detail.customer && !changed ? (
                    <Link
                      to={`/customers/${detail.customer.id}`}
                      className="text-[12.5px] text-primary underline-offset-2 hover:underline"
                    >
                      查看客户
                    </Link>
                  ) : null}
                </div>
              </section>

              {/* ---------- 原始数据 ---------- */}
              {detail.raw_data ? (
                <section>
                  <SectionTitle>采集层原始记录</SectionTitle>
                  <pre className="max-h-56 overflow-auto rounded-md border border-border bg-muted/30 p-2 text-[11.5px] leading-relaxed">
                    {JSON.stringify(detail.raw_data, null, 2)}
                  </pre>
                  <p className="mt-1 text-[12px] text-muted-foreground">
                    用于溯源与未知枚举回填（工作台升级后按此回填被降级的事件类型）。
                  </p>
                </section>
              ) : null}

              {detail.url ? (
                <a
                  href={detail.url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 text-[12.5px] text-muted-foreground underline-offset-2 hover:text-primary hover:underline"
                >
                  <ExternalLink className="size-3.5" />
                  再打开一次原文（源站删除页面时链接会失效）
                </a>
              ) : null}
            </div>
          ) : null}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <h4 className="mb-1.5 text-[13px] font-medium text-foreground/90">{children}</h4>;
}

/** 两列信息网格。窄屏退化为单列（工作台主要跑在桌面，但抽屉在窄窗口下也要能读）。 */
function FieldGrid({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="grid grid-cols-1 gap-x-4 gap-y-1.5 sm:grid-cols-2">
      {rows.map(([label, value], index) => (
        <div key={`${label}-${index}`} className="flex min-w-0 items-baseline gap-2 text-[12.5px]">
          <dt className="shrink-0 text-muted-foreground">{label}</dt>
          <dd className="min-w-0 flex-1 break-words text-foreground/85">{value}</dd>
        </div>
      ))}
    </dl>
  );
}
