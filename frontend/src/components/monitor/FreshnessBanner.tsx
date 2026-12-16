import { AlertTriangle, CheckCircle2, HelpCircle } from "lucide-react";
import { Link } from "react-router-dom";

import type { MonitorFreshness } from "@/api/monitor";
import { FRESHNESS_TONE } from "@/lib/format";

/**
 * 采集新鲜度横幅（m4 §4.4）。
 *
 * 三条设计决定：
 *
 * 1. **`fresh` 时什么都不渲染** —— 不显示"一切正常"的绿条。一个每天都在的绿条
 *    会很快变成视觉噪声，用户不再看它；而异常横幅要的正是"平时不在、出现即异常"。
 * 2. **判定全在后端**（`status` 已经是 fresh/warning/stale/unknown 四档），
 *    前端只做分档着色。阈值改动因此只改后端一处，不会出现"后端说还行、前端说超了"。
 * 3. **失败来源清单要露出来**的关键信息（来源名）直接列在横幅里，
 *    而不是只给一个"查看详情" —— 定位问题的人第一眼就该看到是哪个来源挂了。
 */
export function FreshnessBanner({ freshness }: { freshness: MonitorFreshness }) {
  if (freshness.status === "fresh") return null;

  const tone = FRESHNESS_TONE[freshness.status] ?? FRESHNESS_TONE.unknown;
  const isUnknown = freshness.status === "unknown";
  const Icon = isUnknown ? HelpCircle : freshness.status === "warning" ? AlertTriangle : AlertTriangle;

  const failedSources = freshness.last_run_failed_sources
    .map((item) => String(item.source ?? item.name ?? "") || "未知来源")
    .filter(Boolean);

  return (
    <div className={`rounded-md border px-3 py-2.5 ${tone.container}`}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Icon className={`size-4 shrink-0 ${tone.title}`} />
        <span className={`text-[13px] font-medium ${tone.title}`}>{tone.label}</span>
        <span className="text-[13px] text-foreground/85">{freshness.message}</span>
        <Link
          to="/monitor/status"
          className="ml-auto shrink-0 text-[12.5px] text-primary underline-offset-2 hover:underline"
        >
          查看详情
        </Link>
      </div>

      {failedSources.length > 0 ? (
        <p className="mt-1.5 text-[12.5px] text-foreground/75">
          失败来源：{failedSources.join("、")}
        </p>
      ) : null}

      {/* 「尚未成功采集」时把「下一步做什么」写出来 —— 只说"没有记录"会让人不知道要动哪里 */}
      {isUnknown ? (
        <p className="mt-1.5 text-[12.5px] text-foreground/75">
          工作台尚未收到任何成功的采集批次。请确认采集服务已启动，并已按契约上报批次；
          若尚未接入，可先点右上角「手动采集」触发一次。
        </p>
      ) : null}
    </div>
  );
}

/**
 * 采集健康度小标签（首页/看板顶部的常驻指示）。
 *
 * 与 `FreshnessBanner` 的分工：横幅只在异常时出现；这个小标签**始终**显示当前档位，
 * 让"采集到底正常不正常"永远有一个答案，而不是"没有横幅"这种需要推断的状态。
 */
export function FreshnessPill({
  freshness,
  showLag = true,
}: {
  freshness: MonitorFreshness;
  /**
   * 是否在「采集正常」旁附带「（X 小时前）」。
   *
   * 默认 true（首页等只放这一处的场景）。采集状态页把它关掉：那里另有一张
   * 「最近成功采集」卡已经写了同一时间，两处重复反而让人怀疑哪个才是准的。
   */
  showLag?: boolean;
}) {
  const tone = FRESHNESS_TONE[freshness.status] ?? FRESHNESS_TONE.unknown;

  if (freshness.status === "fresh") {
    return (
      <span className="inline-flex items-center gap-1.5 text-[12.5px] text-muted-foreground">
        <CheckCircle2 className="size-3.5 text-primary" />
        采集正常
        {showLag && freshness.lag_hours !== null ? (
          <span className="text-muted-foreground">
            （{freshness.lag_hours.toFixed(1)} 小时前）
          </span>
        ) : null}
      </span>
    );
  }

  return (
    <span className={`inline-flex items-center gap-1.5 text-[12.5px] ${tone.title}`}>
      <AlertTriangle className="size-3.5" />
      {tone.label}
    </span>
  );
}
