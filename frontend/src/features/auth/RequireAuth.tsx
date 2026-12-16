import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";

import { useAuth } from "./AuthProvider";

function SessionLoading() {
  return (
    <div className="flex h-full items-center justify-center">
      <div className="flex items-center gap-2 text-[13px] text-muted-foreground">
        <span className="size-3.5 animate-spin rounded-full border-2 border-border border-t-primary" />
        正在校验登录状态…
      </div>
    </div>
  );
}

/**
 * 路由守卫。
 *
 * 后端已经会对未认证的页面导航返回 303 跳转到 `/login`，这一层不是重复劳动：
 * 它负责**前端路由切换**这种不经过后端的场景 —— 例如 SPA 打开着、
 * 会话在别处失效后用户点了侧边栏，此时只有前端知道该把人送回去。
 *
 * 同时把当前路径塞进 `?next=`，登录后可以回到原来想去的页面。
 */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { isAuthenticated, isLoading } = useAuth();
  const location = useLocation();

  // 必须先等首屏会话查询结束，否则会先闪一下登录页再把已登录用户弹回来
  if (isLoading) return <SessionLoading />;

  if (!isAuthenticated) {
    const current = `${location.pathname}${location.search}`;
    const to = current && current !== "/" ? `/login?next=${encodeURIComponent(current)}` : "/login";
    return <Navigate to={to} replace />;
  }

  return <>{children}</>;
}
