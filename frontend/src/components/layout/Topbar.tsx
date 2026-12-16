import { ChevronDown, LogOut, Menu } from "lucide-react";
import { useState } from "react";
import { useLocation } from "react-router-dom";

import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { cn } from "@/lib/utils";
import { findNavItem } from "@/navigation";

import { useAuth } from "@/features/auth/AuthProvider";
import { principalInitial, principalLabel } from "@/features/auth/identity";

import { BrandMark } from "./Brand";
import { NavList } from "./NavList";

/**
 * 顶栏：窄屏抽屉入口 + 当前页面标题 + 用户菜单。
 *
 * 页面标题由当前路径反查 `navigation.ts` 得到，不在每个页面里重复声明 ——
 * 否则改一次标题要动两处，早晚不一致。
 *
 * `elevated` 由 AppLayout 按内容区滚动位置传入：滚动时补一层向下投影，
 * 让"内容滑到顶栏下面"这件事看得出层次（桌面与移动端同一套外壳，行为一致）。
 */
export function Topbar({ elevated = false }: { elevated?: boolean }) {
  const [navOpen, setNavOpen] = useState(false);
  const { pathname } = useLocation();
  const { identity, logout } = useAuth();

  const current = findNavItem(pathname);

  return (
    <header
      className={cn(
        // 底边线常驻 —— 置顶时也得有个稳定的分界，不然顶栏和内容会糊成一片白。
        "relative z-10 flex h-12 shrink-0 items-center gap-2 border-b border-border bg-background px-3",
        // 投影只在滚动时出现；transition 让出现/消失不突兀。
        "transition-shadow duration-200",
        elevated && "shadow-header",
      )}
    >
      {/* 窄屏：抽屉式导航（system-overview §5 响应式要求） */}
      <Sheet open={navOpen} onOpenChange={setNavOpen}>
        <SheetTrigger asChild>
          <Button variant="ghost" size="icon" className="md:hidden" aria-label="打开导航">
            <Menu className="size-4" />
          </Button>
        </SheetTrigger>
        <SheetContent side="left" className="w-60 gap-0 p-0">
          <SheetHeader>
            <SheetTitle className="sr-only">导航菜单</SheetTitle>
            <BrandMark />
          </SheetHeader>
          <NavList expanded onNavigate={() => setNavOpen(false)} />
        </SheetContent>
      </Sheet>

      <h1 className="truncate text-sm font-semibold">{current?.label ?? "工作台"}</h1>
      {current?.plannedIn ? (
        <Badge variant="muted" className="hidden shrink-0 sm:inline-flex">
          建设中
        </Badge>
      ) : null}

      <div className="ml-auto flex items-center gap-1">
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="ghost" size="sm" className="gap-1.5 pl-1 pr-1.5">
              <Avatar>
                <AvatarFallback>{principalInitial(identity)}</AvatarFallback>
              </Avatar>
              <span className="hidden text-[13px] sm:inline">{principalLabel(identity)}</span>
              <ChevronDown className="size-3.5 text-muted-foreground" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="min-w-[11rem]">
            <DropdownMenuLabel>当前身份：{principalLabel(identity)}</DropdownMenuLabel>
            <DropdownMenuSeparator />
            <DropdownMenuItem variant="destructive" onSelect={() => void logout()}>
              <LogOut className="size-3.5" />
              退出登录
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  );
}
