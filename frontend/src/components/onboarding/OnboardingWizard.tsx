import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  BookOpen,
  Check,
  Compass,
  Database,
  ListChecks,
  Radar,
  Sparkles,
  Target,
} from "lucide-react";
import { useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import { settingsApi } from "@/api/settings";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  ONBOARDING_STEPS,
  useOnboardingStatus,
  type OnboardingStep,
} from "@/content/onboarding";
import { cn } from "@/lib/utils";

/** react-query key：与 `settingsApi.getOnboarding` 成对，供全局读写同一份缓存。 */
const ONBOARDING_QUERY_KEY = ["settings", "onboarding"] as const;

/**
 * 「本次会话别再弹」的兜底标记。仅在 **PUT 失败** 时写入（见 `markSeen`）。
 * 放进 sessionStorage 而不是 localStorage：它要的语义是"这一次先放过，
 * 下个会话再试一次"，而 localStorage 会把它变成"永久不再弹"—— 那是数据丢失。
 */
const SESSION_DISMISS_KEY = "dapeng.onboarding.dismissed.v1";

function readSessionDismissed(): boolean {
  try {
    return window.sessionStorage.getItem(SESSION_DISMISS_KEY) === "1";
  } catch {
    // 隐私模式 / 禁用存储会抛。降级为"不抑制"，也就是照常弹 —— 只是多弹一次。
    return false;
  }
}

function writeSessionDismissed(): void {
  try {
    window.sessionStorage.setItem(SESSION_DISMISS_KEY, "1");
  } catch {
    // 同上，静默降级。
  }
}

/**
 * 新手引导 · 首次进入的多步向导弹窗。
 *
 * ## 它替代了什么
 *
 * 之前看板顶部挂着一张常驻的「快速上手」清单卡（`OnboardingCard`）。常驻的问题是
 * **它把一次性的事挂成了永久占位**：配好之后每次进看板都在，却已经没用了。
 * 现在改成：**登录后全局挂载、只有从没看过才弹一次**，内容抽到 `@/content/onboarding`
 * 与「设置→帮助」「[?] 抽屉」共享。
 *
 * ## 门禁（什么时候弹）
 *
 * 挂载时 `GET /api/settings/onboarding`：
 * - `seen_at === null` → 弹；
 * - 非 null / **加载中 / 请求失败** → 什么都不渲染（`return null`）。
 *
 * 加载中返回 null 是刻意的 —— 这样不会"先弹一下再收回去"地闪屏。
 * 请求失败也不弹同理：引导不是关键路径，后端没就绪时不该挡着人用系统。
 *
 * ## 看过即不再弹
 *
 * 关闭（右上角 ✕）/ Esc / 点遮罩 / 跳过 / 走完，**任何一条退出路径**都算看过，
 * 统一走 `markSeen()`：立刻收起弹窗（本地 state），并 fire-and-forget 地
 * `PUT {seen:true}`。请求失败**不阻塞界面**，而是写一个 sessionStorage 兜底标记，
 * 让本次会话不再弹、下次会话重新尝试。
 *
 * ## 四个屏
 *
 * 1. 这是什么系统（定位 + 主链路）
 * 2. 上线顺序（用 `ONBOARDING_STEPS` 渲染，带实时完成状态与「前往」）
 * 3. 接采集（说明唯一入口，并跳到看板底部采集指南）
 * 4. 之后怎么回顾（[?] 与 设置→帮助；这两处由另外的迭代实现，这里只说、不实现）
 */
export function OnboardingWizard() {
  const queryClient = useQueryClient();
  const stateQuery = useQuery({
    queryKey: ONBOARDING_QUERY_KEY,
    queryFn: settingsApi.getOnboarding,
    staleTime: 5 * 60_000,
  });
  const [dismissed, setDismissed] = useState<boolean>(() => readSessionDismissed());

  /**
   * 收下"看过了"这件事。先关 UI 再发请求 —— 用户点关闭的那一刻弹窗就该消失，
   * 不该等网络往返。
   */
  function markSeen() {
    setDismissed(true);
    void settingsApi
      .updateOnboarding(true)
      .then((next) => queryClient.setQueryData(ONBOARDING_QUERY_KEY, next))
      .catch(() => writeSessionDismissed());
  }

  const seenAt = stateQuery.data?.seen_at ?? null;

  if (stateQuery.isPending || stateQuery.isError) return null;
  if (seenAt !== null || dismissed) return null;

  return <OnboardingDialog onClose={markSeen} />;
}

const SCREEN_COUNT = 4;

/**
 * 弹窗本体。**只有真正要弹时才挂载** —— `useOnboardingStatus()` 一挂载就会发 6 个探测请求，
 * 所以把"要不要弹"的判断留在外层 `OnboardingWizard`，老用户永远不打这 6 个请求。
 */
function OnboardingDialog({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [screen, setScreen] = useState(0);
  const { results, completedCount, totalCount } = useOnboardingStatus();

  /** 从清单里点「前往」：接采集回到本弹窗第 3 屏，其余跳到对应页面并收起弹窗。 */
  function goToStep(step: OnboardingStep) {
    if (step.key === "collection") {
      setScreen(2);
      return;
    }
    if (step.to) {
      onClose();
      navigate(step.to);
    }
  }

  /** 第 3 屏的动作：收起弹窗 → 回看板 → 由看板滚动到底部采集指南并短暂高亮。 */
  function goToCollectionGuide() {
    onClose();
    navigate("/monitor", { state: { focusCollectionGuide: true } });
  }

  /** 第 4 屏的主按钮：关闭并跳到看板（落地页）。 */
  function finish() {
    onClose();
    navigate("/monitor");
  }

  return (
    <Dialog open onOpenChange={(open) => (!open ? onClose() : undefined)}>
      <DialogContent className="max-w-[560px]">
        {/* ---------- 头部：标题 + 进度指示 ---------- */}
        <div className="flex items-start gap-2.5 pr-6">
          <span className="mt-0.5 flex size-7 shrink-0 items-center justify-center rounded-md bg-secondary text-secondary-foreground">
            <ScreenIcon screen={screen} />
          </span>
          <div className="min-w-0 flex-1">
            <DialogTitle className="text-[14px]">{SCREEN_TITLES[screen]}</DialogTitle>
            <DialogDescription className="mt-0.5">{SCREEN_SUBTITLES[screen]}</DialogDescription>
          </div>
        </div>

        {/* 进度：点状 + 数字。数字对读屏更友好，点状对一眼扫更快，两者都给。 */}
        <div className="flex items-center gap-2">
          <div className="flex items-center gap-1" aria-hidden>
            {Array.from({ length: SCREEN_COUNT }).map((_, index) => (
              <span
                key={index}
                className={cn(
                  "h-1.5 rounded-full transition-all duration-300",
                  index === screen
                    ? "w-5 bg-primary"
                    : index < screen
                      ? "w-1.5 bg-primary/45"
                      : "w-1.5 bg-muted",
                )}
              />
            ))}
          </div>
          <span className="tabular-nums text-[11.5px] text-muted-foreground">
            {screen + 1}/{SCREEN_COUNT}
          </span>
        </div>

        {/* ---------- 正文（每屏一换，带轻微入场动画） ---------- */}
        <div
          key={screen}
          className="min-h-[236px] animate-in fade-in-0 slide-in-from-bottom-1 duration-200"
        >
          {screen === 0 ? <ScreenWhatIsIt /> : null}
          {screen === 1 ? (
            <ScreenOrder
              results={results}
              completedCount={completedCount}
              totalCount={totalCount}
              onGoToStep={goToStep}
            />
          ) : null}
          {screen === 2 ? <ScreenCollection onGoToGuide={goToCollectionGuide} /> : null}
          {screen === 3 ? <ScreenAfter onGoToSettings={() => { onClose(); navigate("/settings"); }} /> : null}
        </div>

        {/* ---------- 导航 ---------- */}
        <div className="mt-1 flex items-center gap-2 border-t border-border/70 pt-3">
          <Button variant="ghost" size="sm" onClick={onClose} className="text-muted-foreground">
            跳过
          </Button>

          <div className="ml-auto flex items-center gap-2">
            {screen > 0 ? (
              <Button variant="outline" size="sm" onClick={() => setScreen((s) => s - 1)}>
                上一步
              </Button>
            ) : null}

            {screen < SCREEN_COUNT - 1 ? (
              <Button size="sm" onClick={() => setScreen((s) => s + 1)}>
                下一步
                <ArrowRight className="size-3.5" />
              </Button>
            ) : (
              <Button size="sm" onClick={finish}>
                去配置
                <ArrowRight className="size-3.5" />
              </Button>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

const SCREEN_TITLES = [
  "先花一分钟，看懂它是什么",
  "上线顺序",
  "接采集",
  "之后怎么回顾",
] as const;

const SCREEN_SUBTITLES = [
  "这是一套把「片区里发生的事」变成「可以跟进的商机」的工作台",
  "按顺序把系统配起来，采集与跟进才有东西可关联",
  "工作台自己不采集，数据由你的 AI 助手送进来",
  "这套引导随时能再看，不用刻意记",
] as const;

function ScreenIcon({ screen }: { screen: number }) {
  if (screen === 0) return <Compass className="size-4" />;
  if (screen === 1) return <ListChecks className="size-4" />;
  if (screen === 2) return <Sparkles className="size-4" />;
  return <BookOpen className="size-4" />;
}

/** 第 1 屏：一句话定位 + 主链路（配数据 → 采集动态 → 转商机跟进）。 */
function ScreenWhatIsIt() {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-[13px] leading-relaxed text-muted-foreground">
        它的主线只有三步 ——{" "}
        <span className="text-foreground/85">配好底子，把外面的动态收进来，再把有价值的那条转成商机盯下去</span>。
      </p>

      <ol className="flex flex-col gap-2">
        <ChainRow
          icon={<Database className="size-3.5" />}
          step="1"
          title="配数据"
          detail="先建板块、项目池、客户管理，把归属定下来；有余力再录存量合同。"
        />
        <ChainRow
          icon={<Radar className="size-3.5" />}
          step="2"
          title="采集动态"
          detail="数据不由工作台抓取 —— 把一段提示词交给你的 AI 助手，它按契约把动态提交进来。"
        />
        <ChainRow
          icon={<Target className="size-3.5" />}
          step="3"
          title="转商机跟进"
          detail="看板上有信号就转成商机，之后在走访跟进里推进、闭环。"
        />
      </ol>

      <p className="rounded-md border border-dashed border-border bg-muted/20 px-3 py-2 text-[12px] leading-relaxed text-muted-foreground">
        接下来的三屏会讲清：<span className="text-foreground/80">先配什么、怎么接入数据、以后去哪儿回看</span>。
        每步页面的空状态也都留了就地指引。
      </p>
    </div>
  );
}

function ChainRow({
  icon,
  step,
  title,
  detail,
}: {
  icon: ReactNode;
  step: string;
  title: string;
  detail: string;
}) {
  return (
    <li className="flex items-start gap-2.5 rounded-md border border-border bg-card px-3 py-2">
      <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full bg-secondary text-[11px] font-medium tabular-nums text-secondary-foreground">
        {step}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5">
          <span className="text-muted-foreground">{icon}</span>
          <span className="text-[13px] font-medium leading-tight">{title}</span>
        </div>
        <p className="mt-0.5 text-[12px] leading-snug text-muted-foreground">{detail}</p>
      </div>
    </li>
  );
}

/** 第 2 屏：六步清单，带实时完成状态与「前往」。 */
function ScreenOrder({
  results,
  completedCount,
  totalCount,
  onGoToStep,
}: {
  results: ReturnType<typeof useOnboardingStatus>["results"];
  completedCount: number;
  totalCount: number;
  onGoToStep: (step: OnboardingStep) => void;
}) {
  const allComplete = completedCount === totalCount && totalCount > 0;

  return (
    <div className="flex flex-col gap-2.5">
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
                "flex items-start gap-2.5 rounded-md border px-2.5 py-2 transition-colors",
                done ? "border-border/60 bg-muted/20" : "border-border bg-card",
              )}
            >
              <StepMark index={index + 1} done={done} pending={pending} />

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
                  {done ? (
                    <span className="text-[11px] font-medium text-primary">已完成</span>
                  ) : null}
                </div>
                <p className="mt-0.5 text-[12px] leading-snug text-muted-foreground">
                  {step.description}
                </p>
              </div>

              <Button
                variant={done ? "ghost" : "outline"}
                size="sm"
                className={cn("mt-0.5 h-7 shrink-0", done ? "text-muted-foreground" : "")}
                onClick={() => onGoToStep(step)}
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

/** 第 3 屏：接采集 —— 说清"工作台不采集"，并给出唯一动作。 */
function ScreenCollection({ onGoToGuide }: { onGoToGuide: () => void }) {
  return (
    <div className="flex flex-col gap-3">
      <div className="rounded-md border border-dashed border-border bg-muted/20 px-3.5 py-3">
        <p className="text-[13px] font-medium">工作台自己不采集任何数据</p>
        <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">
          它只做三件事：<span className="text-foreground/80">定义契约、接收数据、展示结果</span>。
          数据由外部的采集器或 AI 助手负责采集并提交 —— 所以看板一开始是空的，
          <span className="text-foreground/80">这不是故障</span>。
        </p>
      </div>

      <div className="rounded-md border border-primary/30 bg-background px-3.5 py-3">
        <div className="flex items-center gap-1.5">
          <Sparkles className="size-4 shrink-0 text-primary" />
          <span className="text-[13px] font-medium">唯一入口：把采集提示词发给你的 AI 助手</span>
        </div>
        <p className="mt-1 text-[12.5px] leading-relaxed text-muted-foreground">
          看板底部有一段现成的提示词 —— 它已带上本工作台的地址，直接复制发出去即可。
          助手会先跟你确认「采集哪些片区、关注什么信息」，再动手实现或改造采集器。
        </p>
        <Button variant="outline" size="sm" className="mt-2.5" onClick={onGoToGuide}>
          去看采集指南
          <ArrowRight className="size-3.5" />
        </Button>
      </div>

      <p className="text-[12px] leading-relaxed text-muted-foreground">
        小提示：这项工作可以先做（后面也能补）。它排在这里，是因为只有动态进来了，
        下一步「转商机」才有东西可转。
      </p>
    </div>
  );
}

/** 第 4 屏：以后去哪儿回顾。只说入口，不实现那两个入口本身。 */
function ScreenAfter({ onGoToSettings }: { onGoToSettings: () => void }) {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-[13px] leading-relaxed text-muted-foreground">
        这一套不会只在第一次出现 —— 随时都能再打开看一眼：
      </p>

      <ul className="flex flex-col gap-2">
        <li className="flex items-start gap-2.5 rounded-md border border-border bg-card px-3 py-2.5">
          <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full border border-border text-[12px] font-medium text-muted-foreground">
            ?
          </span>
          <div className="min-w-0">
            <p className="text-[13px] font-medium leading-tight">侧栏的「?」</p>
            <p className="mt-0.5 text-[12px] leading-snug text-muted-foreground">
              任何页面点它，就能拉出这套引导与常见问题。
            </p>
          </div>
        </li>
        <li className="flex items-start gap-2.5 rounded-md border border-border bg-card px-3 py-2.5">
          <span className="mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full border border-border text-[11px] font-medium text-muted-foreground">
            设
          </span>
          <div className="min-w-0">
            <p className="text-[13px] font-medium leading-tight">系统设置 → 帮助</p>
            <p className="mt-0.5 text-[12px] leading-snug text-muted-foreground">
              同样的内容，适合安静地逐条读一遍。
            </p>
          </div>
        </li>
      </ul>

      <p className="rounded-md border border-dashed border-border bg-muted/20 px-3 py-2 text-[12px] leading-relaxed text-muted-foreground">
        各页面的空状态也都保留了就地指引 —— 例如看板为空时会直接给出采集指南。
      </p>

      <div>
        <Button variant="outline" size="sm" onClick={onGoToSettings}>
          去系统设置
        </Button>
      </div>
    </div>
  );
}

/**
 * 步骤序号 / 完成状态标记。
 *
 * 完成 → 主色实心圆 + 对勾（正向，不用绿色也不回退成告警红）；
 * 未完成 → 空心数字圆；取数中 → 虚线圆轻微呼吸，表示「还没判定出来」而非「未完成」。
 */
function StepMark({ index, done, pending }: { index: number; done: boolean; pending: boolean }) {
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
