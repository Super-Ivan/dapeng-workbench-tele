import { useState } from "react";
import { Outlet } from "react-router-dom";

import { HelpDrawer } from "@/components/help/HelpDrawer";
import { OnboardingWizard } from "@/components/onboarding/OnboardingWizard";

import { Sidebar } from "./Sidebar";
import { Topbar } from "./Topbar";

/**
 * 应用外壳：左侧固定导航 + 顶栏 + 可滚动内容区。
 *
 * 用 `h-full` + 内容区 `overflow-y-auto` 而非整页滚动 ——
 * 这样侧边栏与顶栏始终可见，长列表（客户清单）滚动时导航不会跟着滚走。
 *
 * 内容区一旦滚离顶部，就给顶栏叠一层投影（见 index.css 的 `--shadow-header`）：
 * `py-4` 是滚动内容的一部分，滚走之后首张卡片会正好顶住顶栏下沿，
 * 白底接白底看起来像"卡片被切了一刀"。投影让内容滑过顶栏时有明确的层次。
 * 置顶（scrollTop 归零）时投影消失，恢复成干净的平铺。
 */
export function AppLayout() {
  const [scrolled, setScrolled] = useState(false);
  /**
   * 帮助抽屉的开合状态放在这里（全局一处），由侧栏底部的「?」按钮触发。
   * 抽屉挂在全局外壳上，所以**任何页面**都能打开它，不必在每个页面里各挂一份。
   */
  const [helpOpen, setHelpOpen] = useState(false);

  return (
    <div className="flex h-full">
      <Sidebar onOpenHelp={() => setHelpOpen(true)} />
      <div className="flex min-w-0 flex-1 flex-col">
        <Topbar elevated={scrolled} />
        {/* 2px 阈值而非 0：触控板/滚轮回弹时的亚像素抖动不该反复触发阴影。
            同值 setState 会被 React 直接丢弃，所以不必额外做节流。 */}
        <main
          className="min-h-0 flex-1 overflow-y-auto px-4 py-4"
          onScroll={(event) => setScrolled(event.currentTarget.scrollTop > 2)}
        >
          <Outlet />
        </main>
      </div>
      {/*
        新手向导挂在**登录后的全局外壳**上，而不是某个页面里：
        首次进入的人可能先落在任何一个页面，而引导只该弹一次。
        它自己判断该不该显示（从没看过才显示），不需要时不渲染任何东西。
      */}
      <OnboardingWizard />

      {/* 帮助抽屉：受控开合。关闭时不渲染子树，因此不会白打「上手清单」的 6 个探测请求。 */}
      <HelpDrawer open={helpOpen} onOpenChange={setHelpOpen} />
    </div>
  );
}
