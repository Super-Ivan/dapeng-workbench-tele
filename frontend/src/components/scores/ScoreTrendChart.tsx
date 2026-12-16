import type { ScoreTrend } from "@/api/scores";

/**
 * 排名趋势折线图（m5 §4.5）。
 *
 * ## 手写 SVG 而不是引图表库
 *
 * 与 M4 的质量趋势图同样的取舍：全站只有两张图，形态都是简单的
 * 「几条折线/几根柱子」。引 recharts/echarts 会往单端口部署的 bundle 里塞几百 KB，
 * 换来的只是坐标轴刻度与 tooltip —— 而这里用原生 `title` 已经够用。
 *
 * ## Y 轴必须**倒置**
 *
 * 名次数字越小越靠上。若按常规「大值在上」绘制，第 1 名会画到最底部，
 * 一眼看去完全相反。所以 scale 里做 `1 -`（见 `yOf`）。
 *
 * ## 缺失周**断开**而不是连起来
 *
 * `ranks` 里的 null 表示该周无记录。若直接过滤掉，第 3 周和第 5 周会被连成一条线，
 * 看起来像「第 4 周也在榜上」—— 那是编造数据。这里把线段按 null 切成多段。
 */
const PALETTE = [
  "#185fa5",
  "#f59e0b",
  "#10b981",
  "#8b5cf6",
  "#ef4444",
  "#0ea5e9",
  "#d946ef",
  "#84cc16",
];

const WIDTH = 720;
const HEIGHT = 260;
const PADDING = { top: 16, right: 16, bottom: 30, left: 34 };

export function ScoreTrendChart({ data }: { data: ScoreTrend }) {
  const { week_labels: labels, series } = data;

  // 纵轴范围取全局名次的最大值（含并列），至少到 3 以免 1-2 名时线贴边
  const allRanks = series.flatMap((item) => item.ranks).filter((rank): rank is number => rank !== null);
  const maxRank = Math.max(3, ...allRanks);

  const innerWidth = WIDTH - PADDING.left - PADDING.right;
  const innerHeight = HEIGHT - PADDING.top - PADDING.bottom;

  const xOf = (index: number) =>
    labels.length <= 1
      ? PADDING.left + innerWidth / 2
      : PADDING.left + (index / (labels.length - 1)) * innerWidth;

  /** 名次 → 纵坐标。**倒置**：第 1 名在最上方。 */
  const yOf = (rank: number) =>
    PADDING.top + ((rank - 1) / Math.max(1, maxRank - 1)) * innerHeight;

  const gridRanks = Array.from({ length: maxRank }, (_, index) => index + 1);

  return (
    <div className="flex flex-col gap-2">
      {/* 图例 */}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
        {series.map((item, index) => (
          <span key={item.id} className="inline-flex items-center gap-1">
            <span
              aria-hidden
              className="size-2 shrink-0 rounded-full"
              style={{ backgroundColor: PALETTE[index % PALETTE.length] }}
            />
            {item.name}
          </span>
        ))}
      </div>

      <div className="overflow-x-auto rounded-md border border-border bg-muted/15 p-2">
        <svg
          viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
          className="h-[260px] w-full min-w-[560px]"
          role="img"
          aria-label="排名趋势折线图"
        >
          {/* 横向网格 + 名次刻度 */}
          {gridRanks.map((rank) => (
            <g key={rank}>
              <line
                x1={PADDING.left}
                y1={yOf(rank)}
                x2={WIDTH - PADDING.right}
                y2={yOf(rank)}
                stroke="var(--border)"
                strokeWidth={1}
                strokeDasharray={rank === 1 ? "0" : "3 3"}
              />
              <text
                x={PADDING.left - 6}
                y={yOf(rank) + 3.5}
                textAnchor="end"
                className="fill-muted-foreground"
                fontSize={10}
              >
                {rank}
              </text>
            </g>
          ))}

          {/* 横轴标签。标签是周次（2026-W36），只显示「W36」以省宽度 */}
          {labels.map((label, index) => (
            <text
              key={label}
              x={xOf(index)}
              y={HEIGHT - 10}
              textAnchor="middle"
              className="fill-muted-foreground"
              fontSize={10}
            >
              {label.includes("-W") ? label.split("-W")[1].padStart(2, "0") : label}
            </text>
          ))}

          {/* 折线：按 null 切成多段，缺口如实断开 */}
          {series.map((item, index) => {
            const color = PALETTE[index % PALETTE.length];
            const segments: number[][] = [];
            let current: number[] = [];
            item.ranks.forEach((rank, position) => {
              if (rank === null) {
                if (current.length) segments.push(current);
                current = [];
                return;
              }
              current.push(position);
            });
            if (current.length) segments.push(current);

            return (
              <g key={item.id}>
                {segments.map((segment, segmentIndex) => (
                  <polyline
                    key={segmentIndex}
                    fill="none"
                    stroke={color}
                    strokeWidth={1.8}
                    strokeLinejoin="round"
                    strokeLinecap="round"
                    points={segment
                      .map((position) => `${xOf(position)},${yOf(item.ranks[position] as number)}`)
                      .join(" ")}
                  />
                ))}
                {item.ranks.map((rank, position) =>
                  rank === null ? null : (
                    <circle
                      key={position}
                      cx={xOf(position)}
                      cy={yOf(rank)}
                      r={3}
                      fill={color}
                      stroke="var(--background)"
                      strokeWidth={1.5}
                    >
                      <title>{`${item.name} · ${labels[position]} · 第 ${rank} 名（得分 ${item.scores[position]?.toFixed(2)}）`}</title>
                    </circle>
                  ),
                )}
              </g>
            );
          })}
        </svg>
      </div>

      <p className="text-[12px] text-muted-foreground">
        纵轴为名次，<span className="text-foreground/80">数字越小越靠上</span>。折线断开处表示该周无记录 —— 缺口如实保留，不插值为 0。
      </p>
    </div>
  );
}
