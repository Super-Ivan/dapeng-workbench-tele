import { useQuery } from "@tanstack/react-query";
import { Link, useLocation } from "react-router-dom";

import { dashboardApi } from "@/api/dashboard";
import { opportunityApi } from "@/api/opportunities";
import { NAV_GROUPS, type NavItem } from "@/navigation";
import { cn } from "@/lib/utils";

/**
 * 侧边栏导航列表。桌面侧边栏与窄屏抽屉共用同一份渲染逻辑。
 *
 * ## V3 单一形态（不再区分 icon / full 变体）
 *
 * V2 有两个变体（`icon` 图标居中 / `full` 图标左对齐 + 文字），V3 合并为单一形态：
 * 图标始终在 `px-3` 左对齐位置，文字/角标用 `opacity` 控制可见性。
 *
 * - **桌面侧边栏**（`expanded=false`）：文字 `opacity-0`，hover/focus 时 `opacity-100`。
 *   侧边栏的 `group` class 提供 `group-hover` / `group-focus-within` 上下文。
 * - **移动端抽屉**（`expanded=true`）：文字始终 `opacity-100`，不依赖 hover。
 *
 * ## 图标位置不变式
 *
 * 收起态 `w-14`（56px）与展开态 `w-60`（240px）下，图标始终在 `px-3`（12px）
 * 左对齐位置——图标中心距左边缘 20px，两种状态完全一致。`shrink-0` 确保图标
 * 不被压缩，`min-w-0` 让文字可缩至 0 宽，`overflow-hidden` 在侧边栏上裁切溢出。
 *
 * ## 数字角标
 *
 * | 项 | 取数 | 口径 |
 * |----|------|------|
 * | 商机管理 | `/api/opportunities/badge` | 行动超期数 + 停滞数（去重后取并集） |
 * | 走访跟进 | `/api/dashboard/badge` | 超期的跟进事项数 |
 *
 * 收起态：小圆点（absolute 定位，不占 flex 空间）。
 * 展开态：数字角标（`ml-auto` 推到右边缘，`overflow-hidden` 裁切溢出）。
 * 两者用 opacity 交叉淡入淡出，不会同时出现。
 *
 * ## 当前项判定
 *
 * 不用 `NavLink` 自带的 `isActive`，而是按路径自行判定：合并模块（走访跟进）
 * 的三个视图分散在 `/follow-ups*` 与 `/visits*` 两条路径上，`NavItem.activeFor`
 * 声明了后者 —— 自定义判定才能让「走访记录」视图下侧边栏仍高亮在同一入口。
 */
export function NavList({
  onNavigate,
  expanded = false,
}: {
  onNavigate?: () => void;
  expanded?: boolean;
}) {
  const { pathname } = useLocation();

  /** 按段边界匹配，避免 `/visits` 误命中 `/visits-x` 这类前缀。 */
  function isItemActive(item: NavItem): boolean {
    const hit = (base: string) =>
      item.exact ? pathname === base : pathname === base || pathname.startsWith(`${base}/`);
    return hit(item.to) || (item.activeFor ?? []).some(hit);
  }

  const badgeQuery = useQuery({
    queryKey: ["opportunity-badge"],
    queryFn: () => opportunityApi.badge(),
    staleTime: 60_000,
  });

  const dashboardBadgeQuery = useQuery({
    queryKey: ["dashboard-badge"],
    queryFn: () => dashboardApi.badge(),
    staleTime: 60_000,
  });

  function badgeFor(item: NavItem): { count: number; title: string } | null {
    if (item.badgeKey === "opportunities") {
      const count = badgeQuery.data?.count ?? 0;
      if (count <= 0) return null;
      return {
        count,
        title: `${count} 条商机需要关注（行动超期 ${
          badgeQuery.data?.action_overdue ?? 0
        } 条、停滞 ${badgeQuery.data?.stalled ?? 0} 条，去重后合计）`,
      };
    }
    if (item.badgeKey === "overdue_follow_ups") {
      const count = dashboardBadgeQuery.data?.count ?? 0;
      if (count <= 0) return null;
      const data = dashboardBadgeQuery.data;
      return {
        count,
        title: `${count} 条跟进事项已超期（今日到期 ${data?.due_today ?? 0} 条、走访超期的重点客户 ${
          data?.overdue_key_customers ?? 0
        } 家）`,
      };
    }
    return null;
  }

  // expanded 时的文字/角标可见性 class
  const textClass = expanded
    ? "opacity-100"
    : "opacity-0 transition-opacity duration-200 delay-100 group-hover:opacity-100 group-focus-within:opacity-100";

  const groupLabelClass = expanded
    ? "opacity-100"
    : "opacity-0 transition-opacity duration-200 delay-100 group-hover:opacity-100 group-focus-within:opacity-100";

  return (
    <nav className="flex flex-col gap-2 overflow-y-auto overflow-x-hidden px-2 py-3">
      {NAV_GROUPS.map((group, index) => (
        <div key={group.label ?? `group-${index}`} className="flex flex-col gap-1">
          {group.label ? (
            <div
              className={cn(
                "flex h-4 items-center overflow-hidden whitespace-nowrap px-2 text-[11px] font-medium tracking-wide text-muted-foreground",
                groupLabelClass,
              )}
            >
              {group.label}
            </div>
          ) : null}

          {group.items.map((item) => {
            const badge = badgeFor(item);
            const active = isItemActive(item);
            return (
              <Link
                key={item.to}
                to={item.to}
                onClick={onNavigate}
                aria-current={active ? "page" : undefined}
                title={item.label + (badge ? `（${badge.title}）` : "")}
                className={cn(
                  "relative flex h-9 items-center gap-2.5 rounded-md px-3 text-[13px] transition-colors",
                  active
                    ? "bg-secondary font-medium text-secondary-foreground"
                    : "text-foreground/80 hover:bg-accent hover:text-accent-foreground",
                )}
              >
                <item.icon
                  className={cn(
                    "size-4 shrink-0",
                    active ? "text-primary" : "text-muted-foreground",
                  )}
                />

                <span className={cn("min-w-0 truncate", textClass)}>{item.label}</span>

                {item.plannedIn ? (
                  <span
                    className={cn(
                      "absolute right-2 top-1/2 size-1.5 shrink-0 -translate-y-1/2 rounded-full bg-border",
                      textClass,
                    )}
                    title={`计划在「${item.plannedIn}」实现`}
                    aria-label={`计划在${item.plannedIn}实现`}
                  />
                ) : null}

                {badge ? (
                  <>
                    {/* 收起态：小圆点（absolute，不占 flex 空间） */}
                    <span
                      className={cn(
                        "absolute right-2 top-1.5 size-1.5 rounded-full bg-destructive",
                        expanded
                          ? "opacity-0"
                          : "opacity-100 transition-opacity duration-200 group-hover:opacity-0 group-focus-within:opacity-0",
                      )}
                      title={badge.title}
                    />
                    {/* 展开态：数字角标（ml-auto，overflow-hidden 裁切溢出） */}
                    <span
                      className={cn(
                        "ml-auto inline-flex h-4 min-w-4 shrink-0 items-center justify-center rounded-full bg-destructive/10 px-1 text-[11px] font-medium tabular-nums text-destructive",
                        textClass,
                      )}
                      title={badge.title}
                    >
                      {badge.count > 99 ? "99+" : badge.count}
                    </span>
                  </>
                ) : null}
              </Link>
            );
          })}
        </div>
      ))}
    </nav>
  );
}
