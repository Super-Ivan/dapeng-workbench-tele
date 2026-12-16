import { APP_NAME, APP_VERSION } from "@/config";
import { cn } from "@/lib/utils";

/**
 * 品牌标识。桌面侧边栏与窄屏抽屉顶部共用 —— 独立成文件是为了避免
 * Topbar 反向 import Sidebar 这种别扭的依赖方向。
 */
export function BrandMark({ className }: { className?: string }) {
  return (
    <div className={cn("flex min-w-0 items-center gap-2", className)}>
      <span className="flex size-7 shrink-0 items-center justify-center rounded-md bg-primary text-[13px] font-semibold text-primary-foreground">
        政
      </span>
      <span className="min-w-0">
        <span className="block truncate text-[13px] font-semibold leading-tight">{APP_NAME}</span>
        <span className="block truncate text-[11px] leading-tight text-muted-foreground">
          v{APP_VERSION}
        </span>
      </span>
    </div>
  );
}
