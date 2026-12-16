import type { ReactNode } from "react";

import { Label } from "@/components/ui/label";
import { cn } from "@/lib/utils";

/**
 * 表单字段容器：标签 + 控件 + 错误提示。
 *
 * `error` 与 `hint` 分开：前者是**校验失败**（红），后者是**填写说明**（灰）。
 * 混用一个槽位会逼着调用方在文案里自己加「错误：」前缀，早晚有人忘了加。
 *
 * 错误文案优先于提示展示 —— 出错时用户需要先解决问题，不是读说明。
 */
export function FormField({
  label,
  htmlFor,
  required,
  hint,
  error,
  children,
  className,
  labelExtra,
}: {
  label: string;
  htmlFor?: string;
  required?: boolean;
  hint?: ReactNode;
  error?: string | null;
  children: ReactNode;
  className?: string;
  /** 标签右侧的附加内容，例如「该客户重点标记来自 CRM」的说明链接。 */
  labelExtra?: ReactNode;
}) {
  return (
    <div className={cn("flex flex-col gap-1.5", className)}>
      <div className="flex items-center gap-2">
        <Label htmlFor={htmlFor} className="text-[13px]">
          {label}
          {required ? <span className="text-destructive">*</span> : null}
        </Label>
        {labelExtra ? <div className="ml-auto text-[12px] text-muted-foreground">{labelExtra}</div> : null}
      </div>

      {children}

      {error ? (
        <p role="alert" className="text-[12px] leading-snug text-destructive">
          {error}
        </p>
      ) : hint ? (
        <p className="text-[12px] leading-snug text-muted-foreground">{hint}</p>
      ) : null}
    </div>
  );
}
