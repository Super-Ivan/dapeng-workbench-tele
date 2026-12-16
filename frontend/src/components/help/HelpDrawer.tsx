import { ArrowRight, Check } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { APP_VERSION } from "@/config";
import { ONBOARDING_STEPS, useOnboardingStatus, type OnboardingStep } from "@/content/onboarding";
import { resolvePageHelp, type PageHelp } from "@/content/pageHelp";
import { cn } from "@/lib/utils";

/**
 * 帮助抽屉 —— 从任意页面打开（入口在侧栏底部版本号旁的「?」）。
 *
 * ## 内容三段
 *
 * 1. **本页帮助**：`resolvePageHelp(location.pathname)` 的结果。跟着路由走，
 *    切页面后再打开就换成新页面的说明；命中不到时给一句通用引导，不留白。
 * 2. **上手清单（只读回顾）**：复用 `@/content/onboarding`，与首次向导同一份内容。
 * 3. **底部**：版本号 + 去系统设置的跳转。
 *
 * ## 「可见才取数」怎么落的
 *
 * `useOnboardingStatus()` 一挂载就并发 6 个探测请求（见 `content/onboarding.ts`）。
 * 老用户不该为一次没打开的抽屉白打这 6 个请求 —— 所以把消费它的
 * `OnboardingReview` 单独拆出，并且**只在 `open` 为真时才挂载**：
 *
 * - 抽屉关闭时：Radix 本就不渲染 `SheetContent` 的子树；这里再用 `open && …`
 *   显式兜一层，双重保险，也让「为什么没发请求」在读代码时一眼可见。
 * - 抽屉打开时：`OnboardingReview` 挂载 → 6 个探测请求才发出去。
 *
 * `open` 由 `AppLayout` 持有（全局一处状态），本组件只受控渲染，不引状态库。
 */

/** 抽屉外壳：受控开关，内容跟随当前路由。 */
export function HelpDrawer({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const help = resolvePageHelp(pathname);

  /** 收起抽屉再跳转 —— 否则新页面被抽屉盖着，看起来像「没反应」。 */
  function goTo(to: string) {
    onOpenChange(false);
    navigate(to);
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-[88vw] gap-0 p-0 sm:max-w-[400px]">
        <SheetHeader>
          <SheetTitle>帮助</SheetTitle>
          <SheetDescription>看这一页能做什么，以及第一次上手该按什么顺序把系统配起来。</SheetDescription>
        </SheetHeader>

        <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-4 py-4">
          {/* ---------- 1. 本页帮助 ---------- */}
          <section>
            <SectionLabel>本页帮助</SectionLabel>
            {help ? (
              <PageHelpBlock help={help} onGoTo={goTo} />
            ) : (
              <p className="text-[12.5px] leading-relaxed text-muted-foreground">
                这一页没有单独的说明。从左侧导航选一个模块即可；不确定从哪开始，就回到「片区动态看板」。
              </p>
            )}
          </section>

          {/* ---------- 2. 上手清单（可见才取数） ---------- */}
          <section>
            <SectionLabel>上手清单</SectionLabel>
            {open ? <OnboardingReview onNavigate={() => onOpenChange(false)} /> : null}
          </section>
        </div>

        {/* ---------- 3. 底部：版本 + 去设置 ---------- */}
        <div className="flex shrink-0 items-center gap-2 border-t border-border px-4 py-3">
          <span className="text-[11.5px] tabular-nums text-muted-foreground">
            版本 v{APP_VERSION}
          </span>
          <button
            type="button"
            onClick={() => goTo("/settings")}
            className="ml-auto text-[12px] text-primary underline-offset-4 hover:underline"
          >
            去系统设置 → 帮助
          </button>
        </div>
      </SheetContent>
    </Sheet>
  );
}

/** 小标题：三段之间的分隔标签。 */
function SectionLabel({ children }: { children: ReactNode }) {
  return (
    <div className="mb-2 flex items-center gap-1.5 text-[11px] font-medium tracking-wide text-muted-foreground">
      {children}
    </div>
  );
}

/** 本页帮助的正文：标题 / 这页干什么 / 该干什么 / 可选跳转。 */
function PageHelpBlock({ help, onGoTo }: { help: PageHelp; onGoTo: (to: string) => void }) {
  const link = help.link;

  return (
    <div>
      <h3 className="text-[13.5px] font-semibold leading-tight">{help.title}</h3>
      <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">{help.what}</p>

      <ul className="mt-2.5 flex flex-col gap-1.5">
        {help.how.map((line) => (
          <li key={line} className="flex gap-2 text-[12.5px] leading-relaxed text-muted-foreground">
            <span className="mt-[6px] size-1 shrink-0 rounded-full bg-border" />
            <span className="min-w-0">{line}</span>
          </li>
        ))}
      </ul>

      {link ? (
        <Button variant="outline" size="sm" className="mt-2.5" onClick={() => onGoTo(link.to)}>
          {link.label}
          <ArrowRight className="size-3.5" />
        </Button>
      ) : null}
    </div>
  );
}

/**
 * 上手清单（只读回顾）。**首次向导、[?] 抽屉、设置→帮助 三处共用**，
 * 由 `content/onboarding.ts` 提供内容与实时完成状态。
 *
 * ⚠️ 本组件一挂载就会发 6 个探测请求。所以它**只在真正要展示时**才被挂载：
 * 抽屉打开时（`HelpDrawer` 里 `open && …`）、设置页帮助区块展开时。
 *
 * 从导出位置说一句：它放在 `components/help/` 而不是 `components/onboarding/`
 * （首次向导所在目录）—— 因为后者本轮不允许改动。与向导的 `ScreenOrder`
 * 渲染的是同一份 `ONBOARDING_STEPS`，只是「回顾」场景不需要向导那套翻屏框架。
 */
export function OnboardingReview({ onNavigate }: { onNavigate?: () => void }) {
  const navigate = useNavigate();
  const { results, completedCount, totalCount } = useOnboardingStatus();
  const allComplete = totalCount > 0 && completedCount === totalCount;

  /** 「前往」：接采集回到看板底部采集指南并高亮，其余跳到对应页面。 */
  function goToStep(step: OnboardingStep) {
    onNavigate?.();
    if (step.key === "collection") {
      navigate("/monitor", { state: { focusCollectionGuide: true } });
      return;
    }
    if (step.to) navigate(step.to);
  }

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[12px] text-muted-foreground">当前进度（只算必需步骤）</span>
        <Badge
          variant="outline"
          className={cn(
            "tabular-nums",
            allComplete
              ? "border-primary/25 bg-secondary text-secondary-foreground"
              : "border-border bg-muted/60 text-muted-foreground",
          )}
        >
          {completedCount}/{totalCount}
        </Badge>
        {allComplete ? (
          <span className="text-[11.5px] font-medium text-primary">全部就绪</span>
        ) : null}
      </div>

      <ol className="flex flex-col gap-1">
        {ONBOARDING_STEPS.map((step, index) => {
          const done = results[index]?.data === true;
          const pending = results[index]?.isPending ?? true;
          const actionLabel = step.key === "collection" ? "去接采集" : done ? "查看" : "前往";

          return (
            <li
              key={step.key}
              className={cn(
                "flex items-start gap-2.5 rounded-md border px-2.5 py-2",
                done ? "border-border/60 bg-muted/20" : "border-border bg-card",
              )}
            >
              <StepDot index={index + 1} done={done} pending={pending} />

              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
                  <span
                    className={cn(
                      "text-[13px] font-medium leading-tight",
                      done ? "text-muted-foreground" : "text-foreground",
                    )}
                  >
                    {step.title}
                  </span>
                  {step.optional ? (
                    <Badge variant="outline" className="border-border bg-muted/50 text-muted-foreground">
                      可选
                    </Badge>
                  ) : null}
                  {done ? <span className="text-[11px] font-medium text-primary">已完成</span> : null}
                </div>
                <p className="mt-0.5 text-[12px] leading-snug text-muted-foreground">
                  {step.description}
                </p>
              </div>

              <Button
                variant={done ? "ghost" : "outline"}
                size="sm"
                className="mt-0.5 h-7 shrink-0"
                onClick={() => goToStep(step)}
              >
                {actionLabel}
                <ArrowRight className="size-3.5" />
              </Button>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

/**
 * 步骤序号 / 完成状态标记（与首次向导同款视觉）。
 *
 * 完成 → 主色实心圆 + 对勾；未完成 → 空心数字圆；取数中 → 虚线圆轻微呼吸，
 * 表示「还没判定出来」而非「未完成」。
 */
function StepDot({ index, done, pending }: { index: number; done: boolean; pending: boolean }) {
  if (done) {
    return (
      <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-primary text-primary-foreground">
        <Check className="size-3" />
      </span>
    );
  }
  return (
    <span
      className={cn(
        "mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full border text-[11px] tabular-nums",
        pending
          ? "animate-pulse border-dashed border-border text-muted-foreground/60"
          : "border-border text-muted-foreground",
      )}
    >
      {index}
    </span>
  );
}
