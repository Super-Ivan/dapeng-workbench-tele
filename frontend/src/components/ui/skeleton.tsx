import type { ComponentProps } from "react";

import { cn } from "@/lib/utils";

/** 加载占位块。首页/列表页拉取数据时的骨架屏统一用它拼。 */
function Skeleton({ className, ...props }: ComponentProps<"div">) {
  return (
    <div
      data-slot="skeleton"
      className={cn("animate-pulse rounded-md bg-muted", className)}
      {...props}
    />
  );
}

export { Skeleton };
