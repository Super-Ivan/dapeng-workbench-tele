import { Columns3, List } from "lucide-react";
import { Link, useLocation } from "react-router-dom";

import { cn } from "@/lib/utils";

/**
 * 看板 / 列表视图切换。
 *
 * 做成两个 `Link` 而不是内部 state：两种视图是**两个路由**（PRD §3.1），
 * 用户可以直接把列表视图的地址发给同事 —— 用 state 切的话这个链接会落到看板。
 *
 * **透传当前 query**：筛选状态住在 URL 里（§3.6），切换视图时不带过去就等于
 * 切换即丢筛选。这正是「两视图共用同一份筛选状态」在路由层的落点。
 */
export function OpportunityViewTabs({ active }: { active: "board" | "list" }) {
  const location = useLocation();
  const items = [
    { key: "board" as const, to: "/opportunities", label: "看板", icon: Columns3 },
    { key: "list" as const, to: "/opportunities/list", label: "列表", icon: List },
  ];

  return (
    <div className="inline-flex items-center gap-0.5 rounded-md border border-border bg-muted/40 p-0.5">
      {items.map((item) => (
        <Link
          key={item.key}
          to={`${item.to}${location.search}`}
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
