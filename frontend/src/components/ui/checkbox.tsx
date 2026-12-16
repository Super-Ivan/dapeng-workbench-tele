import { Check } from "lucide-react";
import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/**
 * 复选框。
 *
 * 用原生 `<input type="checkbox">` + `appearance-none` 自绘，而不是 Radix Checkbox：
 * 原生控件天然支持表单关联、`indeterminate`、键盘空格切换，
 * 我们只需要把它画成项目的样子。少一个依赖，少一处状态不同步。
 */
function Checkbox({ className, ...props }: ComponentProps<"input">) {
  return (
    <span className="relative inline-flex size-4 shrink-0 items-center justify-center">
      <input
        type="checkbox"
        data-slot="checkbox"
        className={cn(
          "peer size-4 cursor-pointer appearance-none rounded-[4px] border border-input bg-background outline-none transition-colors",
          "checked:border-primary checked:bg-primary",
          "focus-visible:ring-[3px] focus-visible:ring-ring/25",
          "disabled:cursor-not-allowed disabled:opacity-50",
          className,
        )}
        {...props}
      />
      <Check className="pointer-events-none absolute size-3 text-primary-foreground opacity-0 transition-opacity peer-checked:opacity-100" />
    </span>
  );
}

export { Checkbox };
