import type { StageColumn } from "@/api/opportunities";
import { OPPORTUNITY_STAGE_LABEL, isWonStage, labelOf } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 窄屏专用短标签。
 *
 * 漏斗要「一屏放全 6 格」，手机上一格只有约 40px。`初步接触`/`交付实施` 这类
 * 4 字标签放不下，截断又会截出「初步…」这种没有信息量的残词。因此窄屏改走
 * **2 字短名**，完整阶段名由两处补齐：格子的 `title` 悬浮提示、以及下方分组列表的表头。
 *
 * 短名与完整标签的对应：线索发现→线索、初步接触→接触、需求和报价→需求、
 * 签约录单→签约、交付实施→交付、丢单和归档→丢单。
 */
const SHORT_STAGE_LABEL: Record<string, string> = {
  lead: "线索",
  contact: "接触",
  requirement: "需求",
  sign: "签约",
  implement: "交付",
  lost: "丢单",
};

/**
 * 漏斗总览条 —— 把 6 个阶段压成**一条横向总览**，一屏看全水位。
 *
 * ## 它解决什么问题
 *
 * 6 列并排仍可能超出屏宽（PRD §5 自认的风险）。总览条把「哪个阶段堆了多少、值多少钱」
 * 收进一个横向条里：**看水位不用拖动**；想深入某列时点一下格子，页面替你滚过去。
 *
 * ## 视觉编码（三层，从下到上）
 *
 * 1. **底色** —— 按阶段家族分三档：在途（主色淡）、已成交（更淡）、丢单和归档（中性灰 + 虚线边），
 *    与看板列的家族色一致，扫一眼就能分辨「还在推 / 已结束 / 丢单」。
 * 2. **水位填充** —— 每格自底部向上一道半透明填充，高度 ∝ 该阶段条数 / 6 列中的最大条数。
 *    这是本组件存在的核心：**纵向柱形**让「水位高低」成为几何直觉，不必比数字大小。
 * 3. **读数** —— 阶段名（窄屏短名）/ 条数 / 金额小计（万）。条数用粗号，是小字里最要紧的读数。
 *
 * 折叠态（`foldedStages`）用更深的底色标出，点它会先展开再定位。
 *
 * ## 为什么是「格子」而不是一条连续漏斗
 *
 * 连续漏斗的段宽 ∝ 条数，条数为 0 的阶段会退化成一条看不见的线 —— 而
 * **空阶段本身就是要看的信号**（「签约后面还没人」）。等宽格子保证 6 个阶段永远各占一格、
 * 永远可点、永远显示 0，水位高低交给格内填充表达。诚实优先于形状好看。
 */
export function OpportunityFunnelBar({
  columns,
  foldedStages,
  onStageClick,
}: {
  columns: StageColumn[];
  /** 处于折叠态的列（窄屏下传空集：分组列表没有「列折叠」这个概念）。 */
  foldedStages: ReadonlySet<string>;
  onStageClick: (stage: string) => void;
}) {
  // 最大条数作水位基准；全 0 时取 1，避免除零，且此时所有填充高度都是 0
  const maxCount = Math.max(1, ...columns.map((column) => column.count));

  return (
    <div
      aria-label="阶段水位总览"
      className="sticky top-0 z-10 shrink-0 rounded-md border border-border bg-background/95 px-1.5 py-1.5 backdrop-blur-sm"
    >
      <div className="mb-1 hidden items-baseline justify-between px-0.5 sm:flex">
        <span className="text-[11.5px] font-medium text-muted-foreground">阶段水位总览</span>
        <span className="text-[11px] text-muted-foreground">
          点阶段定位到对应列 · 折叠列会先展开
        </span>
      </div>

      <div className="flex items-stretch gap-0.5">
        {columns.map((column) => {
          const isLost = column.stage === "lost";
          const isFolded = foldedStages.has(column.stage);
          const fillPercent = Math.round((column.count / maxCount) * 100);
          const fullLabel = labelOf(OPPORTUNITY_STAGE_LABEL, column.stage);

          return (
            <button
              key={column.stage}
              type="button"
              onClick={() => onStageClick(column.stage)}
              title={
                `${fullLabel}：${column.count} 条，小计 ${column.amount_sum} 万` +
                (column.amount_missing > 0 ? `，${column.amount_missing} 条未填金额` : "") +
                (isFolded ? "（已折叠，点击展开并定位）" : "（点击定位到列）")
              }
              className={cn(
                "relative flex min-w-0 flex-1 flex-col items-center justify-center gap-0 overflow-hidden rounded-sm border px-0.5 py-2 text-center transition-colors",
                isLost ? "border-dashed border-border/70" : "border-border/60",
                // 折叠态底色更深，一眼看出「这一格被收起来了」
                isFolded ? "bg-muted/45" : "bg-muted/15",
                "hover:border-primary/40 hover:bg-accent focus-visible:border-primary/40",
              )}
            >
              {/* 水位填充：高度 ∝ 条数 / 最大条数。放在文字下层，不影响读数 */}
              <span
                aria-hidden
                className={cn(
                  "pointer-events-none absolute inset-x-0 bottom-0",
                  isLost
                    ? "bg-muted-foreground/10"
                    : isWonStage(column.stage)
                      ? "bg-primary/[0.07]"
                      : "bg-primary/[0.12]",
                )}
                style={{ height: `${fillPercent}%` }}
              />

              <span className="relative text-[10px] leading-tight text-muted-foreground">
                <span className="hidden sm:inline">{fullLabel}</span>
                <span className="sm:hidden">{labelOf(SHORT_STAGE_LABEL, column.stage)}</span>
              </span>
              <span
                className={cn(
                  "relative text-[13px] font-semibold leading-tight tabular-nums",
                  isLost && "text-muted-foreground",
                )}
              >
                {column.count}
              </span>
              {/* 窄屏不显示金额：一格约 40px，四位数的「1234万」会被裁成「123…」，
                  被裁掉的数字比不显示更糟。金额在下方分组列表的表头里是精确的。 */}
              <span className="relative hidden whitespace-nowrap text-[10px] leading-tight tabular-nums text-muted-foreground sm:inline">
                {column.amount_sum}万
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}
