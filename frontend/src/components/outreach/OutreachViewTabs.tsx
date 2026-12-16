import { CalendarClock, ClipboardList, ListChecks } from "lucide-react";
import { Link } from "react-router-dom";

import { cn } from "@/lib/utils";

export type OutreachView = "today" | "follow-ups" | "visits";

/**
 * 「走访跟进」合并模块的视图切换。
 *
 * ## 为什么是一个模块三个视图，而不是三个导航入口
 *
 * 业务上跟进事项多由走访产生（radar-restructure §2.2）：走访是**来源**，
 * 跟进是**产物**，而「今日待跟进」是这两者的**当日切片**。三者拆成并列入口时，
 * 用户要在脑子里拼接「这次走访到底跟出了什么」；合成一个模块后，切换即是换个角度看同一批事。
 *
 * ## 为什么做成三个 `Link` 而不是内部 state
 *
 * 与商机看板/列表一致（`OpportunityViewTabs`）：三个视图是**三条路由**，
 * 地址可以直接发给同事 —— 用 state 切的话，发出去只会落到默认视图。
 * 顺带让浏览器前进/后退与收藏夹都按预期工作。
 *
 * ## 为什么做得比商机那组更显眼
 *
 * 合并把原本两个一级入口收成一个，用户第一次会以为「走访记录没了」。
 * 因此这组切换单独占一行、字号与点击区都更大，标题旁还有一句视图说明，
 * 让「现在看的是哪个视图」一眼可辨（radar-restructure §4.1）。
 */
export function OutreachViewTabs({ active }: { active: OutreachView }) {
  const views = [
    { key: "today" as const, to: "/follow-ups/today", label: "今日待跟进", icon: CalendarClock },
    { key: "follow-ups" as const, to: "/follow-ups", label: "跟进事项", icon: ListChecks },
    { key: "visits" as const, to: "/visits", label: "走访记录", icon: ClipboardList },
  ];

  return (
    // 用 nav + aria-current 而不是 role="tablist"：这三项是**路由链接**，
    // 不是控制同页面板的 tab；语义标成 tab 会让读屏器预期一套并不存在的 tabpanel 与方向键交互。
    <nav
      aria-label="走访跟进视图"
      className="flex w-fit self-start flex-wrap items-center gap-1 rounded-lg border border-border bg-muted/40 p-1"
    >
      {views.map((view) => {
        const isActive = active === view.key;
        return (
          <Link
            key={view.key}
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
