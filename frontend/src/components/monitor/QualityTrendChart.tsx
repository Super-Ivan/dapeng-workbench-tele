import type { QualityTrendPoint } from "@/api/monitor";
import { formatDateShort } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 近 14 天采集质量趋势（堆叠柱）。
 *
 * ## 为什么不引图表库
 *
 * 本项目的图表需求只有这一张，且是"3 个分项的每日堆叠"这种最简单的形态 ——
 * 用一排 div 的高度百分比就能表达。引入 recharts/echarts 会往单端口部署的
 * bundle 里塞进数百 KB，换来的只是轴刻度与 tooltip（而 tooltip 这里用
 * 原生 `title` 已经够用）。
 *
 * ## 为什么必须分三项而不是只画总数
 *
 * m4 §2.3 写得很直白：**拦截数暴涨说明匹配规则过松或噪声源增多；恒为 0 则说明
 * 规则可能已失效、噪声被放进来**。只看总数这两种异常都看不出来。
 * 所以三项分色 + 图例是必需的，不是装饰。
 *
 * ## 三处刻意的"少画"（都是为了避免一张自我矛盾的空图）
 *
 * 1. **有 y 轴刻度**（上限 / 半数 / 0）：没有刻度的柱子只能看相对高低，
 *    "22 条"这种上限没人能换算成具体高度。
 * 2. **完全没有可比数据时给空态**，而不是一张几乎空白、看不出所以然的图。
 * 3. **图例与图一致** —— 某系列近 14 天恒为 0 时，它在图上画不出柱子，
 *    图例就把它**压暗并标出「0」**，而不是让"三色图例 + 一色柱子"打架。
 *    这里刻意**不删**空系列：本页的观察口径正是"长期恒为 0 要警惕规则失效"，
 *    删掉图例等于把这个信号一起删了。
 */
const SERIES = [
  { key: "strong_hits", label: "强命中", color: "#185fa5" },
  { key: "candidate_hits", label: "待核验", color: "#f59e0b" },
  { key: "noise_blocked", label: "噪音拦截", color: "#94a3b8" },
] as const;

/** 纵轴上限取整到一个"好读"的数（22 → 25、7 → 8），便于目测换算。 */
function niceMax(value: number): number {
  const v = Math.max(1, Math.ceil(value));
  const steps = [1, 2, 4, 5, 8, 10, 20, 25, 40, 50, 100, 200, 250, 400, 500, 1000];
  for (const step of steps) {
    if (v <= step) return step;
  }
  return Math.ceil(v / 1000) * 1000;
}

export function QualityTrendChart({ points }: { points: QualityTrendPoint[] }) {
  // 三项全为 0（或压根没有点）都算"无可比数据" —— 此时画出来只有底边，读不出任何信息。
  const hasData = points.some((point) => sumOf(point) > 0);

  if (points.length === 0 || !hasData) {
    return (
      <div className="rounded-md border border-dashed border-border bg-muted/20 px-4 py-6 text-center">
        <p className="text-[12.5px] font-medium text-foreground/80">近 14 天无可比数据</p>
        <p className="mt-0.5 text-[12px] text-muted-foreground">
          采集层尚未上报强命中 / 待核验 / 噪音拦截的分项计数，暂无可视化的质量趋势。
        </p>
      </div>
    );
  }

  // 以三项之和的最大值为基准，再取整到好读的上限。
  const max = niceMax(Math.max(...points.map((point) => sumOf(point))));
  // 刻度：上限 / 上限的一半（偶数时）/ 0。奇数上限去掉半数刻度，避免出现 12.5 这种读数。
  const ticks = max % 2 === 0 ? [max, max / 2, 0] : [max, 0];

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
        {SERIES.map((serie) => {
          // 近 14 天该系列一笔都没有 → 图上没有它的柱子，图例压暗并标 0。
          const isEmpty = !points.some((point) => point[serie.key] > 0);
          return (
            <span
              key={serie.key}
              className={cn("inline-flex items-center gap-1", isEmpty ? "opacity-45" : "")}
              title={
                isEmpty
                  ? `${serie.label}：近 14 天为 0。若长期恒为 0，需警惕匹配规则已失效`
                  : undefined
              }
            >
              <span
                aria-hidden
                className="size-2 shrink-0 rounded-sm"
                style={{ backgroundColor: serie.color }}
              />
              {serie.label}
              {isEmpty ? <span className="tabular-nums text-[11px]">（0）</span> : null}
            </span>
          );
        })}
        <span className="ml-auto">纵轴上限 {max} 条</span>
      </div>

      <div className="flex items-start gap-2">
        {/* Y 轴刻度：py-2 与绘图区的 p-2 对齐，使 0 刻度正落在底边、上限落在顶边 */}
        <div className="flex h-36 shrink-0 flex-col justify-between py-2 text-right text-[11px] tabular-nums text-muted-foreground">
          {ticks.map((tick) => (
            <span key={tick} className="leading-none">
              {tick}
            </span>
          ))}
        </div>

        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="relative h-36 rounded-md border border-border bg-muted/20 p-2">
            {/* 网格线：与刻度同一组位置，嵌在 p-2 内边距里与柱子的可用高度一致 */}
            <div aria-hidden className="pointer-events-none absolute inset-x-2 inset-y-2">
              {ticks.map((tick, index) => (
                <span
                  key={tick}
                  className="absolute inset-x-0 border-t border-border/60"
                  style={{ top: `${(index / (ticks.length - 1)) * 100}%` }}
                />
              ))}
            </div>

            <div className="relative flex h-full items-end gap-1">
              {points.map((point) => {
                const total = sumOf(point);
                return (
                  <div
                    key={point.day}
                    className="group flex h-full min-w-0 flex-1 flex-col justify-end"
                    title={`${point.day}\n强命中 ${point.strong_hits} · 待核验 ${point.candidate_hits} · 噪音拦截 ${point.noise_blocked}`}
                  >
                    {/* 柱子从下往上堆：强命中 → 待核验 → 噪音拦截，顺序与图例一致 */}
                    {SERIES.map((serie) => {
                      const value = point[serie.key];
                      if (value <= 0) return null;
                      return (
                        <div
                          key={serie.key}
                          style={{ height: `${(value / max) * 100}%`, backgroundColor: serie.color }}
                          className="w-full first:rounded-t-sm"
                        />
                      );
                    })}
                    {/* 三项全为 0 的画一条极细的底边，避免那一天看起来"缺了一根柱子" */}
                    {total === 0 ? (
                      <div className="h-0.5 w-full rounded-sm bg-border" aria-label="当日无数据" />
                    ) : null}
                  </div>
                );
              })}
            </div>
          </div>

          {/* X 轴日期：px-2 与绘图区的 p-2 对齐，让标签落在对应柱子正下方 */}
          <div className="flex gap-1 px-2 text-[11px] text-muted-foreground">
            {points.map((point, index) => (
              <span key={point.day} className="min-w-0 flex-1 text-center tabular-nums">
                {/* 14 个标签全写会挤成一团，隔一个显示 */}
                {index % 2 === 0 ? formatDateShort(point.day) : ""}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

function sumOf(point: QualityTrendPoint): number {
  return point.strong_hits + point.candidate_hits + point.noise_blocked;
}
