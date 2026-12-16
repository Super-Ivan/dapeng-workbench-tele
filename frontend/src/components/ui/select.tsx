import { ChevronDown } from "lucide-react";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/**
 * 下拉选择。
 *
 * 刻意用**原生 `<select>`** 而不是 Radix Select：原生控件在 Windows/移动端上
 * 自带键盘选择、输入首字跳转、长列表滚动这些行为，且零 JS 依赖。
 * 本项目下拉项最多是「客户经理 6 人」「板块 7 个」，没有搜索分页的诉求，
 * 上 headless 组件只是徒增一份需要维护的状态机。
 * 客户选择这种需要搜索的场景另有 `CustomerPicker`。
 */
function Select({ className, children, ...props }: ComponentProps<"select">) {
  return (
    <div className="relative">
      <select
        data-slot="select"
        className={cn(
          "h-8 w-full appearance-none rounded-md border border-input bg-background pl-2.5 pr-7 text-sm shadow-xs outline-none transition-[color,box-shadow]",
          "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/25",
          "disabled:cursor-not-allowed disabled:opacity-50",
          "aria-invalid:border-destructive aria-invalid:ring-destructive/20",
          className,
        )}
        {...props}
      >
        {children}
      </select>
      <ChevronDown className="pointer-events-none absolute right-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
    </div>
  );
}

export { Select };
