import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  BellRing,
  CalendarClock,
  CalendarDays,
  CheckCheck,
  ChevronRight,
  Clock,
  Loader2,
  RefreshCw,
  Users,
} from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";

import { CHANNEL_LABEL, dashboardApi, taskApi, type Dashboard, type FollowUpCard } from "@/api/dashboard";
import { followUpApi } from "@/api/visits";
import { DaysSinceVisitCell, ContactStatusBadge, REMINDER_TONE, type ReminderTone } from "@/components/common/badges";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { OutreachViewTabs } from "@/components/outreach/OutreachViewTabs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { addDaysISO, dueOffsetText, formatDate, formatDateWithWeekday } from "@/lib/format";
import { cn } from "@/lib/utils";

export const DASHBOARD_QUERY_KEY = ["dashboard"] as const;

/**
 * 「今日待跟进」视图 —— 「走访跟进」合并模块的**当日切片**。
 *
 * 它原本是独立首页（`/today`）。ADR-010 / radar-restructure §4.1 之后并入走访跟进模块：
 * 「超期 / 今日到期 / 即将到期」是跟进事项的当日子集，「待走访」是走访面的当日子集。
 * 路由：`/follow-ups/today`（`/today` 重定向至此，旧书签不 404）。
 *
 * 一次请求拿全整屏（后端 `GET /api/dashboard` 就是这么设计的）——
 * 该视图是每日待办的首屏，拆成 4 个并发请求在局域网 NAS 上的收益远不如「一次拿全、一次渲染」稳。
 *
 * 页面上的每一处文案都避开了 M2 的用词红线：
 * - 「超期」只出现在跟进事项（30 天走访红线用「已超 N 天」标注在待走访区）；
 * - 联系状态一律用「活跃 / 待联系 / 长期未联系」这类中性标签，不写「超期」。
 */
export function DashboardPage() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [batchMessage, setBatchMessage] = useState<string | null>(null);

  const { data, isLoading, isError, error, refetch, isFetching } = useQuery({
    queryKey: DASHBOARD_QUERY_KEY,
    queryFn: dashboardApi.get,
  });

  const completeMutation = useMutation({
    mutationFn: (followUpId: number) => followUpApi.changeStatus(followUpId, "completed"),
    onSuccess: (item) => {
      toast.success(`已办结：${item.content}`);
      // 同时失效首页与事项列表：办结后该事项会退出提醒范围，两处都要重取
      void queryClient.invalidateQueries({ queryKey: DASHBOARD_QUERY_KEY });
      void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "办结失败，请重试"),
  });

  const batchMutation = useMutation({
    mutationFn: taskApi.runReminders,
    onSuccess: (result) => {
      // 渠道逐条展开而不是只报渠道代号：站内 6 条里若 failed 不为 0，
      // 只看「渠道：station」是看不出来的
      const channelText =
        result.channels
          .map((item) => {
            const name = CHANNEL_LABEL[item.channel] ?? item.channel;
            const parts = [`送达 ${item.sent}`];
            if (item.failed) parts.push(`失败 ${item.failed}`);
            if (item.skipped) parts.push(`跳过 ${item.skipped}`);
            return `${name}（${parts.join(" · ")}）`;
          })
          .join("、") || "无渠道";

      const summary =
        `候选 ${result.candidates} 条 · 新记录 ${result.recorded} 条 · 已有记录跳过 ${result.already_logged} 条\n` +
        `按负责人聚合为 ${result.owners} 条消息 —— ${channelText}`;
      setBatchMessage(summary);
      toast.success("提醒批次执行完成");
      void queryClient.invalidateQueries({ queryKey: DASHBOARD_QUERY_KEY });
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "执行失败，请重试"),
  });

  if (isLoading) return <DashboardSkeleton />;

  if (isError || !data) {
    return (
      <StateBlock
        tone="danger"
        icon={AlertTriangle}
        title="首页数据加载失败"
        description={error instanceof ApiError ? error.detail : "请检查服务是否正常，然后重试。"}
        action={
          <Button variant="outline" size="sm" onClick={() => void refetch()}>
            <RefreshCw className="size-3.5" />
            重试
          </Button>
        }
      />
    );
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-2">
        <PageHeader
          className="mb-0"
          title="走访跟进"
          subtitle={`今日待跟进视图 · ${formatDateWithWeekday(data.today)}`}
          actions={
            <>
              <Button
                variant="outline"
                size="sm"
                disabled={isFetching}
                onClick={() => void refetch()}
              >
                <RefreshCw className={cn("size-3.5", isFetching ? "animate-spin" : "")} />
                刷新
              </Button>
              <Button
                variant="secondary"
                size="sm"
                disabled={batchMutation.isPending}
                onClick={() => batchMutation.mutate()}
                title="手动执行一次提醒扫描。同日重复执行不会重复推送（幂等）。"
              >
                {batchMutation.isPending ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <BellRing className="size-3.5" />
                )}
                运行提醒批次
              </Button>
            </>
          }
        />

        <OutreachViewTabs active="today" />
      </div>

      <StatCards data={data} />

      {batchMessage ? (
        <div className="flex items-start gap-2 rounded-md border border-primary/25 bg-secondary/60 px-3 py-2 text-[12.5px] leading-relaxed text-secondary-foreground">
          <CheckCheck className="mt-0.5 size-3.5 shrink-0" />
          <pre className="min-w-0 flex-1 whitespace-pre-wrap font-sans">{batchMessage}</pre>
          <button
            type="button"
            className="shrink-0 text-[12px] underline-offset-2 hover:underline"
            onClick={() => setBatchMessage(null)}
          >
            收起
          </button>
        </div>
      ) : null}

      <ReminderSection
        level="overdue"
        title="已超期"
        description="截止日期已过，需尽快处理"
        items={data.overdue}
        onComplete={(id) => completeMutation.mutate(id)}
        pendingId={completeMutation.isPending ? completeMutation.variables : undefined}
        emptyText="没有超期事项"
      />

      <ReminderSection
        level="due_today"
        title="今日到期"
        description="今天需办结"
        items={data.due_today}
        onComplete={(id) => completeMutation.mutate(id)}
        pendingId={completeMutation.isPending ? completeMutation.variables : undefined}
        emptyText="今天没有到期事项"
      />

      <ReminderSection
        level="due_soon"
        title="即将到期"
        description="明日到期"
        items={data.due_soon}
        onComplete={(id) => completeMutation.mutate(id)}
        pendingId={completeMutation.isPending ? completeMutation.variables : undefined}
        emptyText="明天没有到期事项"
      />

      <ToVisitSection data={data} />

      <IngestStatusBar data={data} />
    </div>
  );
}

// ============================================================
// 统计卡
// ============================================================

function StatCards({ data }: { data: Dashboard }) {
  /*
   * 「本周待跟进」是 7 天窗口的计数，而页面上的提醒区只列到「明天到期」为止 ——
   * 也就是说 +2..+7 天的事项统计里算了、首页却看不到。
   * 所以这张卡必须能点进事项列表，否则用户看到数字却找不到对应条目。
   * 链接带上与后端一致的口径：today ≤ due_date ≤ today+7。
   */
  const weekEnd = addDaysISO(data.today, 7);
  const cards = [
    {
      label: "今日到期",
      value: data.stats.due_today,
      icon: CalendarClock,
      tone: "text-orange-600",
      to: `/follow-ups?due_from=${data.today}&due_to=${data.today}`,
    },
    {
      label: "已超期",
      value: data.stats.overdue,
      icon: AlertTriangle,
      tone: "text-destructive",
      to: "/follow-ups?due_to=" + addDaysISO(data.today, -1),
    },
    {
      label: "本周待跟进",
      value: data.stats.due_this_week,
      icon: CalendarDays,
      tone: "text-primary",
      to: `/follow-ups?due_from=${data.today}&due_to=${weekEnd}`,
    },
    {
      label: "超 30 天未走访重点客户",
      value: data.stats.overdue_key_customers,
      icon: Users,
      tone: data.stats.overdue_key_customers > 0 ? "text-destructive" : "text-muted-foreground",
      // 「待走访优先」排序会把这批客户顶到最前面，正是这张卡统计的那批人
      to: "/customers?sort=visit_days",
    },
  ];

  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {cards.map((card) => (
        <Link key={card.label} to={card.to} className="rounded-xl focus-visible:outline-none">
          <Card className="group gap-1 py-3 transition-colors hover:border-primary/40 hover:bg-accent/40">
            <div className="flex items-center gap-1.5 px-4 text-[12.5px] text-muted-foreground">
              <card.icon className={cn("size-3.5", card.tone)} />
              {card.label}
              <ChevronRight className="ml-auto size-3.5 opacity-0 transition-opacity group-hover:opacity-60" />
            </div>
            <div className={cn("px-4 text-xl font-semibold leading-none tabular-nums", card.tone)}>
              {card.value}
            </div>
          </Card>
        </Link>
      ))}
    </div>
  );
}

// ============================================================
// 提醒区（三档共用）
// ============================================================

function ReminderSection({
  level,
  title,
  description,
  items,
  onComplete,
  pendingId,
  emptyText,
}: {
  level: ReminderTone;
  title: string;
  description: string;
  items: FollowUpCard[];
  onComplete: (followUpId: number) => void;
  pendingId?: number;
  emptyText: string;
}) {
  const tone = REMINDER_TONE[level];

  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <h3 className={cn("text-[13px] font-semibold", tone.accent)}>{title}</h3>
        <Badge variant="outline" className={tone.chip}>
          {items.length}
        </Badge>
        <span className="text-[12px] text-muted-foreground">{description}</span>
      </div>

      {items.length === 0 ? (
        // 无超期事项时整区不显示空框，其余两档显示一行轻量空态
        level === "overdue" ? null : (
          <p className="rounded-md border border-dashed border-border px-3 py-2 text-[12.5px] text-muted-foreground">
            {emptyText}
          </p>
        )
      ) : (
        <div className="flex flex-col gap-1.5">
          {items.map((item) => (
            <div
              key={item.follow_up_id}
              className={cn(
                "flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-md border px-3 py-2",
                tone.card,
              )}
            >
              <span className={cn("shrink-0 text-[12px] font-medium tabular-nums", tone.accent)}>
                {dueOffsetText(item.days_offset)}
              </span>

              <Link
                to={`/customers/${item.customer_id}`}
                className="shrink-0 text-[13px] font-medium text-foreground underline-offset-2 hover:underline"
              >
                {item.customer_name}
              </Link>

              <span className="min-w-0 flex-1 truncate text-[13px] text-foreground/85" title={item.content}>
                {item.content}
              </span>

              <span className="shrink-0 text-[12px] text-muted-foreground">
                截止 {formatDate(item.due_date)}
              </span>

              <span className="shrink-0 text-[12px] text-muted-foreground">
                {item.owner_manager_name ?? "未分配"}
              </span>

              <Button
                variant="outline"
                size="sm"
                className="shrink-0 bg-background/70"
                disabled={pendingId === item.follow_up_id}
                onClick={() => onComplete(item.follow_up_id)}
              >
                {pendingId === item.follow_up_id ? (
                  <Loader2 className="size-3.5 animate-spin" />
                ) : (
                  <CheckCheck className="size-3.5" />
                )}
                办结
              </Button>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ============================================================
// 待走访区
// ============================================================

/**
 * 待走访区。
 *
 * 口径（m2b §3.2 V1.1）不是「只列重点客户」—— 那会漏掉非重点却长期未联系的客户：
 * 重点是**置顶**，不是唯一。后端已按「重点且超 30 天优先、其余按天数倒序」排好，
 * 前端只负责渲染与截断提示。
 */
function ToVisitSection({ data }: { data: Dashboard }) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center gap-2">
        <h3 className="text-[13px] font-semibold">待走访</h3>
        <Badge variant="outline" className="border-border bg-muted text-muted-foreground">
          {data.to_visit_total}
        </Badge>
        <span className="text-[12px] text-muted-foreground">重点客户置顶，其余按距最近走访天数倒序</span>
        {data.to_visit_truncated ? (
          <Link
            to="/customers?sort=visit_days"
            className="ml-auto inline-flex items-center gap-0.5 text-[12px] text-primary underline-offset-2 hover:underline"
          >
            查看全部
            <ChevronRight className="size-3" />
          </Link>
        ) : null}
      </div>

      {data.to_visit.length === 0 ? (
        <p className="rounded-md border border-dashed border-border px-3 py-2 text-[12.5px] text-muted-foreground">
          近期均有走访记录
        </p>
      ) : (
        <div className="overflow-hidden rounded-lg border border-border bg-card">
          {data.to_visit.map((item, index) => (
            <Link
              key={item.customer_id}
              to={`/customers/${item.customer_id}`}
              className={cn(
                "flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-[13px] transition-colors hover:bg-accent/60",
                index > 0 ? "border-t border-border" : "",
                // 红色置顶行：重点客户且超 30 天 —— 后端给的 visit_overdue 是唯一判据
                item.visit_overdue ? "bg-destructive/4" : "",
              )}
            >
              <span className="min-w-0 flex-1 truncate font-medium">{item.name}</span>

              {item.is_key_customer ? (
                <Badge
                  variant="outline"
                  className="border-amber-300 bg-amber-50 text-[11px] text-amber-800"
                >
                  重点
                </Badge>
              ) : null}

              <span className="shrink-0 text-[12px] text-muted-foreground">
                {item.manager_name ?? "未分配"}
              </span>

              <span className="shrink-0 text-[12px] text-muted-foreground">
                最近走访 {formatDate(item.last_visit_date, "无记录")}
              </span>

              <span className="w-[92px] shrink-0 text-right">
                <DaysSinceVisitCell
                  days={item.days_since_visit}
                  visitCount={item.last_visit_date ? 1 : 0}
                  visitOverdue={item.visit_overdue}
                />
              </span>

              <span className="w-[74px] shrink-0 text-right">
                <ContactStatusBadge status={item.contact_status} />
              </span>
            </Link>
          ))}
        </div>
      )}
    </section>
  );
}

// ============================================================
// 采集状态条
// ============================================================

/**
 * 采集状态条（M4 落地前的过渡形态）。
 *
 * 后端读一个状态文件；**文件不存在时如实显示「尚无采集记录」，不编造绿灯**（m2b §3.2）。
 * 防静默中断是全局要求，不该等到 M4 才有地方体现。
 */
function IngestStatusBar({ data }: { data: Dashboard }) {
  const { status, last_success_at, message } = data.ingest;

  const tone =
    status === "fresh"
      ? "border-primary/25 bg-secondary/60 text-secondary-foreground"
      : status === "warning"
        ? "border-amber-200 bg-amber-50 text-amber-800"
        : status === "stale"
          ? "border-destructive/30 bg-destructive/8 text-destructive"
          : "border-border bg-muted/50 text-muted-foreground";

  const Icon = status === "fresh" ? CheckCheck : status === "unknown" ? Clock : AlertTriangle;
  const label =
    status === "fresh"
      ? "采集中"
      : status === "warning"
        ? "采集延迟"
        : status === "stale"
          ? "采集中断"
          : "尚未接入";

  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-x-2 gap-y-1 rounded-md border px-3 py-2 text-[12.5px]",
        tone,
      )}
    >
      <Icon className="size-3.5 shrink-0" />
      <span className="font-medium">{label}</span>
      <span className="min-w-0 flex-1 truncate">{message}</span>
      {last_success_at ? (
        <span className="shrink-0 opacity-80">最近成功：{formatDate(last_success_at.slice(0, 10))}</span>
      ) : null}
    </div>
  );
}

// ============================================================
// 骨架屏
// ============================================================

function DashboardSkeleton() {
  return (
    <div className="flex flex-col gap-4">
      <Skeleton className="h-9 w-48" />
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {[0, 1, 2, 3].map((index) => (
          <Skeleton key={index} className="h-[62px]" />
        ))}
      </div>
      {[0, 1, 2].map((index) => (
        <div key={index} className="flex flex-col gap-2">
          <Skeleton className="h-4 w-24" />
          <Skeleton className="h-[38px]" />
          <Skeleton className="h-[38px]" />
        </div>
      ))}
    </div>
  );
}
