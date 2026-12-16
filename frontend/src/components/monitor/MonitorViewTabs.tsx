import { Activity, FolderTree, Radar, ScrollText } from "lucide-react";
import { Link } from "react-router-dom";

import { cn } from "@/lib/utils";

/**
 * 片区动态页面切换（m4 §3.1）。
 *
 * V1.8 合并：事件列表已并入看板，不再单独成页。
 * 存量合同（原一级入口 `/contracts`）也并进来 —— 它本质是同一个雷达的一部分
 * （合同到期提醒续约 / 抢单），于是从导航降为这里的第 3 个 Tab。
 * 「采集状态」是健康页，与三个业务视图性质不同，固定靠后。
 */
const ITEMS = [
  { key: "dashboard", to: "/monitor", label: "看板", icon: Radar },
  { key: "projects", to: "/monitor/projects", label: "项目池", icon: FolderTree },
  { key: "contracts", to: "/monitor/contracts", label: "存量合同", icon: ScrollText },
  { key: "status", to: "/monitor/status", label: "采集状态", icon: Activity },
] as const;

export type MonitorTabKey = (typeof ITEMS)[number]["key"];

export function MonitorViewTabs({ active }: { active: MonitorTabKey }) {
  return (
    <div className="inline-flex items-center gap-0.5 rounded-md border border-border bg-muted/40 p-0.5">
      {ITEMS.map((item) => (
        <Link
          key={item.key}
          to={item.to}
          className={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-sm px-2.5 text-[12.5px] transition-colors",
            active === item.key
              ? "bg-background font-medium text-foreground shadow-xs"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <item.icon className="size-3.5" />
          {item.label}
        </Link>
      ))}
    </div>
  );
}
