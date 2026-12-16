import { Edit3, History, Target, TrendingUp, Trophy } from "lucide-react";
import { Link, useLocation } from "react-router-dom";

import { cn } from "@/lib/utils";

/**
 * 「PK赛积分」模块的子页导航。
 *
 * ## 为什么需要它
 *
 * `/scores` 原本只有「录入积分」一个入口，`/scores/trend`（排名趋势）、
 * `/scores/targets`（目标值与权重）、`/scores/history`（积分历史）三条路由
 * 全站没有任何链接可达，只能手输 URL —— 等于没做。这排导航把四张子页
 * 一起摆到模块顶上。
 *
 * ## 与 `OutreachViewTabs` 的关系
 *
 * 它就是本模块内复刻「同一模块多视图」的既有形态（走访跟进模块的做法）：
 * 同样的 `nav` 外壳、同样的分段样式、同样的 `Link` + `aria-current`。
 * 没有直接复用那个组件，是因为它的视图清单与路由都写死在走访模块里；
 * 引入新的设计语言或新依赖更没必要，所以按同一套样式在本模块内实现。
 *
 * ## 当前项高亮按路由判断，而不是靠调用方传 active
 *
 * 导航会出现在积分模块的每一页（总览 / 录入 / 趋势 / 目标值 / 历史），
 * 让「我现在在哪张子页」一眼可辨，也保证任意一张子页都能横向切换。
 */
const VIEWS = [
  { to: "/scores", label: "积分总览", icon: Trophy },
  { to: "/scores/entry", label: "录入积分", icon: Edit3 },
  { to: "/scores/trend", label: "排名趋势", icon: TrendingUp },
  { to: "/scores/targets", label: "目标值与权重", icon: Target },
  { to: "/scores/history", label: "积分历史", icon: History },
] as const;

export function ScoreViewTabs() {
  const { pathname } = useLocation();
  // 去掉尾部斜杠再比较，避免 `/scores/` 不匹配 `/scores`
  const current = pathname.replace(/\/+$/, "") || "/";

  return (
    // 与 OutreachViewTabs 一致：用 nav + aria-current，而不是 role="tablist" ——
    // 这些是路由链接，不是控制同页面板的 tab。
    <nav
      aria-label="积分视图"
      className="flex w-fit max-w-full self-start flex-wrap items-center gap-1 rounded-lg border border-border bg-muted/40 p-1"
    >
      {VIEWS.map((view) => {
        const isActive = current === view.to;
        return (
          <Link
            key={view.to}
            to={view.to}
            aria-current={isActive ? "page" : undefined}
            className={cn(
              "inline-flex h-8 items-center gap-1.5 rounded-md px-3 text-[13px] transition-colors",
              isActive
                ? "bg-background font-medium text-foreground shadow-xs"
                : "text-muted-foreground hover:bg-accent hover:text-foreground",
            )}
          >
            <view.icon className={cn("size-3.5", isActive ? "text-primary" : "")} />
            {view.label}
          </Link>
        );
      })}
    </nav>
  );
}
