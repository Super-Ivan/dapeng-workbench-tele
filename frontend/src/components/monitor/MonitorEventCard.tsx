import { ExternalLink, Star, Zap } from "lucide-react";
import { Link } from "react-router-dom";

import type { MonitorEventListItem } from "@/api/monitor";
import { EventTypeIcon } from "@/components/common/badges";
import { Button } from "@/components/ui/button";
import { EventMarkButtons } from "@/components/monitor/EventMarkButtons";
import { EVENT_TYPE_LABEL, formatDate, formatDateShort, isOpportunityEventType, labelOf } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 片区动态事件卡片（V2.3 双模式 / V2.7 单流行）。
 *
 * - `variant="card"`（默认）：独立卡片，有边框、hover 浮起。
 * - `variant="row"`：单流里的一行。左侧日期列 + 行首 3px 类型竖条 + 标题行 + 信息行。
 *   操作按钮窄屏常驻、宽屏 hover 才出现——页面不密密麻麻。
 *
 * 中标单位（V2.2）：result / signing 类事件且采集层提供了 winning_org 时，
 * 信息行直接显示「中标：XX」——谁中标是采购动作的终局信息，扫读时不点开详情也要能看到。
 */

/**
 * 是否在界面上展示中标单位 —— 严格限定中标签约类（用户拍板，数据有值但类型不符也不显示）。
 *
 * 导出给「值得关注」区用：那里也按同一条规则显示中标单位，规则只写一遍。
 */
export function showWinningOrg(event: MonitorEventListItem): boolean {
  return (
    (event.event_type === "result" || event.event_type === "signing") &&
    Boolean(event.winning_org)
  );
}

/** 信息行的中标单位片段：与来源/日期同级，但 font-medium 提一级强调。 */
function WinningOrgSpan({ event }: { event: MonitorEventListItem }) {
  if (!showWinningOrg(event) || !event.winning_org) return null;
  return (
    <>
      <span
        className="max-w-[55%] truncate font-medium text-foreground/85"
        title={`中标/成交/签约单位：${event.winning_org}`}
      >
        中标：{event.winning_org}
      </span>
      <span className="text-border">·</span>
    </>
  );
}
export function MonitorEventCard({
  event,
  onOpenDetail,
  onConvert,
  worthAttention = false,
  variant = "card",
}: {
  event: MonitorEventListItem;
  onOpenDetail: (event: MonitorEventListItem) => void;
  onConvert?: (event: MonitorEventListItem) => void;
  /**
   * 这条**是否在「值得关注」名单里** —— 为真时行首出现 ⚡。
   *
   * 由页面把名单的 id 集合传进来（见 `MonitorDashboardPage` 的 `focusIds`），
   * 行组件**不自己算判据**：名单是页面唯一算得出来的"特别值得关注"，以它为准，
   * "行上有 ⚡"与"出现在值得关注里"才是恒等的。名单最多 3 条，所以 ⚡ 仍然稀有。
   */
  worthAttention?: boolean;
  variant?: "card" | "row";
}) {
  if (variant === "row") {
    return (
      <EventRow
        event={event}
        worthAttention={worthAttention}
        onOpenDetail={onOpenDetail}
        onConvert={onConvert}
      />
    );
  }

  // TODO(死代码，改动前即不可达)：`variant="card"` 这条分支目前没有任何调用方 ——
  // 单流改造后调用方只传 `variant="row"`（全仓唯一调用点：MonitorDashboardPage 的单流）。
  // 保留是为了不扩大本轮改动范围；确认无回归后再连同 `variant` 参数一起删除。
  return (
    <article
      className={cn(
        "rounded-md border bg-background p-2.5 transition-all",
        event.is_noise
          ? "border-dashed border-border bg-muted/25"
          : "border-border hover:-translate-y-0.5 hover:border-primary/30 hover:shadow-md",
      )}
    >
      <div className="flex items-start gap-2">
        <EventTypeIcon
          eventType={event.event_type}
          className="mt-0.5 size-4 shrink-0 text-muted-foreground"
        />
        <h3 className="min-w-0 flex-1 text-[14px] font-medium leading-snug">
          <button
            type="button"
            onClick={() => onOpenDetail(event)}
            className="text-left hover:text-primary hover:underline underline-offset-2"
          >
            {event.title}
          </button>
        </h3>
      </div>

      <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-muted-foreground">
        <WinningOrgSpan event={event} />
        <span className="tabular-nums" title="事件发生/发布日期">
          {formatDate(event.event_date)}
        </span>
        <span className="text-border">·</span>
        <span>{event.source}</span>
        {event.customer ? (
          <>
            <span className="text-border">·</span>
            <Link
              to={`/customers/${event.customer.id}`}
              className="text-primary underline-offset-2 hover:underline"
            >
              {event.customer.name}
            </Link>
          </>
        ) : null}
      </div>

      <div className="mt-2 flex items-center gap-1.5">
        {onConvert && event.confidence !== "none" && !event.is_noise ? (
          <Button size="sm" onClick={() => onConvert(event)}>
            转为商机
          </Button>
        ) : null}

        <EventMarkButtons event={event} variant="icon" />

        {event.url ? (
          <a
            href={event.url}
            target="_blank"
            rel="noreferrer"
            className="ml-auto inline-flex items-center gap-1 rounded-md border border-primary/40 bg-primary/5 px-2 py-1 text-[11.5px] leading-none text-primary transition-colors hover:bg-primary/10"
            title={event.url}
          >
            <ExternalLink className="size-3" />
            原文
          </a>
        ) : null}
      </div>
    </article>
  );
}

/**
 * 事件行（row 变体）—— 单流里的**一行**。
 *
 * 三件事让这一行读起来是"时间轴上的一条"，而不是"某个分类里的第 N 条"：
 *
 * 1. **左侧日期列**（`event_date`，`MM-DD`）—— 单流的时间锚点，完整日期在 `title` 里。
 * 2. **行首 3px 类型竖条** —— 天蓝 = 机会类 / 中性 = 背景类，沿用产品既有的
 *    `isOpportunityEventType` 分色。它与 ⚡ **并存，但说的是两件事**：
 *    色条说"这条是不是机会类"，⚡ 说"这条特别值得看"。
 * 3. **⚡ 只在 `worthAttention` 为真时出现** —— 它标记的是页面算出的「值得关注」名单
 *    （`pickFocusEvents`，最多 3 条），由调用方把名单 id 集合传进来。两者**恒等**：
 *    榜上有 ⚡，行上也一定有。稀有性来自"最多 3 条"这个名额上限。
 *    旧版 ⚡ 挂在 `confidence === "strong"` 上，实测占 60% 的行；标题也一并**不再**因强命中
 *    加粗（同一个理由：那是花纹，不是提醒）。
 *
 * ## ⚡ 占一个**固定宽度的槽位**（这一条是排版硬约束，不是风格）
 *
 * 槽位**恒在**：有 ⚡ 没 ⚡ 都占同一个宽度（`w-3.5` + `gap-1.5` = 20px），所以
 * ① 所有行的标题左缘落在同一条竖线上；② 同一行里标题与信息行也对齐到同一条竖线。
 *
 * 为什么要写死：早先只有 ⚡ 存在时才渲染图标，于是 ⚡ 行的标题被推右 20px
 * （实测 143 → 163），同屏里两条竖线，而 ⚡ 行自己还分成标题 163 / 信息行 143 两种缩进。
 * 槽位换来的代价是每行左侧多 20px 空档 —— 换来的是"整页只有一条文字竖线"。
 *
 * 操作：窄屏常驻可见（触屏没有 hover，藏起来等于不可用），sm 起回到 hover 才出。
 */
function EventRow({
  event,
  worthAttention,
  onOpenDetail,
  onConvert,
}: {
  event: MonitorEventListItem;
  worthAttention: boolean;
  onOpenDetail: (event: MonitorEventListItem) => void;
  onConvert?: (event: MonitorEventListItem) => void;
}) {
  const opportunity = isOpportunityEventType(event.event_type);

  return (
    <div className="group/event grid grid-cols-[42px_3px_minmax(0,1fr)] items-start gap-x-2 px-2.5 py-2 transition-colors hover:bg-accent/30">
      {/* 日期列：单流的时间锚点 */}
      <span
        className="pt-0.5 text-[12px] tabular-nums text-muted-foreground"
        title={`事件日期 ${formatDate(event.event_date)}`}
      >
        {formatDateShort(event.event_date)}
      </span>

      {/*
        行首 3px 类型竖条：天蓝（sky-700）= 机会类，中性灰（neutral-500）= 背景类。
        中性灰为什么是 neutral-500 而不是更浅的 slate-400：浅灰对白底只有 2.6:1，
        投影 / 强光 / 色觉障碍下这条基本看不见（机会类深蓝是 5.9:1）。neutral-500 在白底
        4.7:1，且**彩度为 0**——"灰 vs 蓝"的区分落在色相/彩度上，不依赖亮度差
        （白底 ≥4:1 的约束下，中性色的亮度已被锁在 L≈0.17，没法再和深蓝拉开亮度）。
      */}
      <span
        aria-hidden
        className={cn("mt-1 h-3 w-[3px] rounded-sm", opportunity ? "bg-sky-700" : "bg-neutral-500")}
      />

      {/* ⚡ 槽位 + 文本块：槽位恒在，文本块（标题 + 信息行）因此有一条共同的左缘 */}
      <div className="flex min-w-0 items-start gap-1.5">
        <span className="mt-0.5 w-3.5 shrink-0">
          {worthAttention ? (
            <>
              <Zap className="size-3.5 fill-amber-400 text-amber-500" aria-hidden />
              {/* ⚡ 是纯视觉符号，给它一句读得出来的说明，别让读屏用户漏掉这条信号 */}
              <span className="sr-only">值得关注：</span>
            </>
          ) : null}
        </span>

        <div className="min-w-0 flex-1">
          <div className="flex flex-col gap-1 sm:flex-row sm:items-center sm:gap-1.5">
            <div className="flex min-w-0 flex-1 items-center gap-1.5">
              <button
                type="button"
                onClick={() => onOpenDetail(event)}
                className="min-w-0 flex-1 truncate text-left text-[14px] font-medium leading-snug text-foreground/90 hover:text-primary"
                title={event.title}
              >
                {event.title}
              </button>

              {/* 已关注的星标常驻，其余操作 hover 出现 */}
              {event.is_starred ? (
                <Star className="size-3.5 shrink-0 fill-primary text-primary" />
              ) : null}
            </div>

            <div className="flex shrink-0 items-center gap-0.5 opacity-100 transition-opacity duration-150 sm:opacity-0 sm:group-hover/event:opacity-100">
              {onConvert && event.confidence !== "none" && !event.is_noise ? (
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-6 px-1.5 text-[11.5px] font-medium text-primary hover:bg-primary/10"
                  onClick={() => onConvert(event)}
                >
                  转商机
                </Button>
              ) : null}

              <EventMarkButtons event={event} variant="icon" />

              {event.url ? (
                <a
                  href={event.url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center justify-center rounded-sm p-1 text-muted-foreground transition-colors hover:bg-accent hover:text-primary"
                  title={event.url}
                >
                  <ExternalLink className="size-3" />
                </a>
              ) : null}
            </div>
          </div>

          {/* 信息行：中标单位（中标签约类）/ 类型 / 客户（次选部门、来源） */}
          <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[12px] text-muted-foreground">
            <WinningOrgSpan event={event} />
            <span className="shrink-0">{labelOf(EVENT_TYPE_LABEL, event.event_type)}</span>
            {event.customer ? (
              <>
                <span className="text-border">·</span>
                <Link
                  to={`/customers/${event.customer.id}`}
                  className="shrink-0 text-primary underline-offset-2 hover:underline"
                >
                  {event.customer.name}
                </Link>
              </>
            ) : event.department ? (
              <>
                <span className="text-border">·</span>
                <span className="shrink-0">{event.department}</span>
              </>
            ) : event.source ? (
              <>
                <span className="text-border">·</span>
                <span className="shrink-0">{event.source}</span>
              </>
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
