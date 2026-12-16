import { HelpCircle, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/**
 * 页面标题条（两段式）：标题 + 副标题 + 右侧视图切换（第 1 段）；模块动作（第 2 段）。
 *
 * 两段各自回答一个问题：
 * - 第 1 段「这是什么页」——大标题、一句短副标题、以及视图切换（Tab 分段控件）；
 * - 第 2 段「在这一页能做什么」——导入 / 导出 / 模板 / 新增等模块动作按钮。
 *
 * 为什么动作按钮要单独一行、不再和 Tab 同排：
 * 分段控件的容器自带边框与内边距（上下各约 6px），和普通按钮同排时两者高度对不上，
 * 整条动作区看起来"错落"。拆成两段后，Tab 只与标题行对齐，动作按钮自己一行、
 * 行高一致；同时动作行是普通流式容器（宽 = 内容宽度），不再需要按视口宽度算
 * `max-w` 去防溢出，窄屏下也就不会出现「右侧贴边、左侧留白」的不对称。
 */
export function PageHeader({
  title,
  subtitle,
  hint,
  actions,
  toolbar,
  className,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  /** 标题旁「?」气泡的内容：把不便长驻在副标题里的解释收进提示，避免把标题行撑长。 */
  hint?: ReactNode;
  /** 第 1 段右侧：视图切换（Tab 分段控件）等。 */
  actions?: ReactNode;
  /** 第 2 段：本页的模块动作按钮，独占一行、右对齐。 */
  toolbar?: ReactNode;
  className?: string;
}) {
  return (
    <div className={cn("mb-3 flex flex-col gap-2", className)}>
      <div className="flex flex-wrap items-end gap-x-3 gap-y-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <h2 className="text-base font-semibold leading-tight">{title}</h2>
            {hint ? <TitleHint content={hint} /> : null}
          </div>
          {subtitle ? (
            <p className="mt-0.5 text-[12.5px] leading-snug text-muted-foreground">{subtitle}</p>
          ) : null}
        </div>
        {actions ? <div className="ml-auto flex shrink-0 items-center gap-2">{actions}</div> : null}
      </div>
      {toolbar ? (
        <div className="flex flex-wrap items-center justify-end gap-2">{toolbar}</div>
      ) : null}
    </div>
  );
}

/**
 * 标题旁的「?」提示气泡。
 *
 * 副标题只承载一句话的定位说明；更长的口径解释（例如存量合同的防守 / 进攻语义）
 * 收进这里 —— 信息不丢，但不再把标题行撑成一行千余像素的长文。
 *
 * 悬停与键盘聚焦（`:focus-within`）都会展开，触屏点按也能聚焦到它。
 */
export function TitleHint({ content }: { content: ReactNode }) {
  return (
    <span
      tabIndex={0}
      aria-label={typeof content === "string" ? content : "查看说明"}
      className="group relative inline-flex shrink-0 cursor-help items-center rounded-full text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring/50"
    >
      <HelpCircle className="size-3.5" />
      <span
        role="tooltip"
        className="pointer-events-none invisible absolute left-0 top-full z-30 mt-1.5 w-72 max-w-[80vw] rounded-md border border-border bg-popover px-2.5 py-2 text-[12px] font-normal leading-relaxed text-popover-foreground opacity-0 shadow-md transition-opacity duration-150 group-hover:visible group-hover:opacity-100 group-focus-within:visible group-focus-within:opacity-100"
      >
        {content}
      </span>
    </span>
  );
}

/**
 * 空状态 / 错误状态 / 加载状态的统一样式。
 *
 * 空状态必须给出「下一步做什么」，而不只是「暂无数据」——
 * 后者会让第一次使用的同事以为页面坏了。
 */
export function StateBlock({
  icon: Icon,
  title,
  description,
  action,
  tone = "muted",
  className,
}: {
  icon?: LucideIcon;
  title: string;
  description?: ReactNode;
  action?: ReactNode;
  tone?: "muted" | "danger";
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-1.5 rounded-lg border border-dashed px-4 py-8 text-center",
        tone === "danger" ? "border-destructive/30 bg-destructive/5" : "border-border bg-muted/25",
        className,
      )}
    >
      {Icon ? (
        <Icon
          className={cn("size-5", tone === "danger" ? "text-destructive" : "text-muted-foreground")}
        />
      ) : null}
      <p className={cn("text-[13px] font-medium", tone === "danger" ? "text-destructive" : "")}>
        {title}
      </p>
      {description ? (
        <p className="max-w-md text-[12.5px] leading-relaxed text-muted-foreground">{description}</p>
      ) : null}
      {action ? <div className="mt-2">{action}</div> : null}
    </div>
  );
}
