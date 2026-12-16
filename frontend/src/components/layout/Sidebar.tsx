import { HelpCircle } from "lucide-react";

import { APP_NAME, APP_VERSION } from "@/config";
import { cn } from "@/lib/utils";

import { NavList } from "./NavList";

/**
 * 桌面侧边栏（V3 单层宽度过渡）。
 *
 * ## 形态：w-14 ↔ w-60 宽度动画，图标始终固定在左侧
 *
 * ### 历史演进
 *
 * - **V2.0**：56px 图标列 + 悬浮层 `left-full` 并排展开 → 双图标并排，冗余。
 * - **V2.1**：56px 图标列 + 覆盖式滑出层（`absolute` 盖住图标列）→ 图标位置
 *   在两层之间不一致（常驻层居中、覆盖层左对齐），hover 时图标"跳位"。
 * - **V3（当前）**：**单层宽度过渡**。`w-14` → `w-60` 动画，图标始终在 `px-3`
 *   左对齐位置不变，文字/角标用 `opacity` 淡入淡出。同一条导航项就是同一个 DOM
 *   元素——不存在"两层"——图标自然不会跳位。
 *
 * ### 为什么从覆盖式改回宽度过渡
 *
 * V2.1 选择覆盖式的理由是"宽度动画会导致文字截断闪动 + 主内容区回流"。
 * 但实际效果是图标跳位更刺眼——用户感知到的是"两个侧边栏"而非"一个侧边栏在生长"。
 * V3 的解法：
 * 1. **文字不用截断，用 opacity**——收起时 `opacity-0`，展开时 `opacity-100`，
 *    文字始终在 DOM 中，只是不可见，不存在截断闪动。
 * 2. **主内容区回流是期望行为**——用户要的是"侧边栏长出来、主内容区让位"，
 *    而不是"浮层盖住主内容"。宽度动画的回流恰好是正确的视觉语义。
 * 3. **`overflow-hidden` 裁切溢出**——收起时 56px 宽度内的文字和数字角标
 *    被 `overflow-hidden` 自然裁掉，不需要 `display:none` 或 `w-0`。
 *
 * ### 动画参数
 *
 * - 宽度：`transition-[width] duration-250 ease-in-out`
 * - 文字/角标：`opacity` 过渡 `duration-200 delay-100`（延迟 100ms 等 width 先走）
 *
 * 键盘可达性：`focus-within:w-60` 让 Tab 聚焦到任一导航项时同样展开。
 *
 * md 断点以下隐藏，由 Topbar 的抽屉入口接管（抽屉内 NavList 传 `expanded` 始终展开）。
 *
 * ## 底部帮助入口
 *
 * 侧栏底部固定一个「?」按钮，紧邻版本号，用于打开全局帮助抽屉。它**不是导航一级项**
 * —— 两档「经营雷达 / 经营支撑」的顺序即优先级（ADR-010，2026-09-22 两档取代原三档），不被稀释。
 * 因此这里只占底栏一行，不进入 NavList。
 *
 * 文字与版本号沿用与 NavList 相同的 `opacity` 显隐：收起态只露出「?」图标，
 * hover / focus 展开时连版本号一起淡入。`?` 图标与导航图标同处 `px-3` 左对齐位置，
 * 收起/展开两种状态位置一致，不会跳位。
 */
export function Sidebar({ onOpenHelp }: { onOpenHelp: () => void }) {
  /** 展开态才可见（收起态 `opacity-0`，被父级 `overflow-hidden` 裁切）。 */
  const textClass =
    "min-w-0 truncate opacity-0 transition-opacity duration-200 delay-100 group-hover:opacity-100 group-focus-within:opacity-100";

  return (
    <aside className="group hidden w-14 shrink-0 overflow-hidden transition-[width] duration-250 ease-in-out hover:w-60 focus-within:w-60 md:flex">
      <div className="flex h-full w-full flex-col border-r border-border bg-muted/60">
        {/* ---------- 品牌头 ---------- */}
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-border px-3">
          <span className="flex size-7 shrink-0 items-center justify-center rounded-md bg-primary text-[13px] font-semibold text-primary-foreground">
            政
          </span>
          <span className="min-w-0 opacity-0 transition-opacity duration-200 delay-100 group-hover:opacity-100 group-focus-within:opacity-100">
            <span className="block truncate text-[13px] font-semibold leading-tight">
              {APP_NAME}
            </span>
            <span className="block truncate text-[11px] leading-tight text-muted-foreground">
              v{APP_VERSION}
            </span>
          </span>
        </div>
        {/* ---------- 导航 ---------- */}
        {/* flex-1 + min-h-0：让导航占满中间、把底部帮助栏顶到最下；内容过长时由本层滚动。 */}
        <div className="min-h-0 flex-1 overflow-y-auto">
          <NavList />
        </div>
        {/* ---------- 底部：帮助入口（紧邻版本号） ---------- */}
        <div className="shrink-0 border-t border-border px-2 py-2">
          <button
            type="button"
            onClick={onOpenHelp}
            aria-label="帮助"
            title="帮助"
            className="flex h-9 w-full items-center gap-2.5 rounded-md px-3 text-[13px] text-foreground/80 transition-colors hover:bg-accent hover:text-accent-foreground"
          >
            <HelpCircle className="size-4 shrink-0 text-muted-foreground" />
            <span className={textClass}>帮助</span>
            <span className={cn("ml-auto text-[11px] tabular-nums text-muted-foreground", textClass)}>
              v{APP_VERSION}
            </span>
          </button>
        </div>
      </div>
    </aside>
  );
}
