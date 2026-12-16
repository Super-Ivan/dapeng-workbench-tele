import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, ChevronsLeft, ChevronsRight, Plus, RefreshCw, Target } from "lucide-react";
import { useEffect, useState, type DragEvent } from "react";
import { Link } from "react-router-dom";

import { opportunityApi, type OpportunityListItem } from "@/api/opportunities";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { OpportunityCard } from "@/components/opportunities/OpportunityCard";
import {
  OpportunityFilters,
  useOpportunityFilters,
} from "@/components/opportunities/OpportunityFilters";
import { OpportunityFunnelBar } from "@/components/opportunities/OpportunityFunnelBar";
import {
  OpportunityMobileStageList,
  defaultMobileExpanded,
  stageAnchorId,
} from "@/components/opportunities/OpportunityMobileStageList";
import { OpportunityViewTabs } from "@/components/opportunities/OpportunityViewTabs";
import { StageChangeDialog } from "@/components/opportunities/StageChangeDialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useIsNarrow } from "@/components/opportunities/useIsNarrow";
import { useStageChangeFlow } from "@/features/opportunities/useStageChangeFlow";
import { ApiError } from "@/lib/api";
import { OPPORTUNITY_STAGE_LABEL, labelOf, nextStageOf } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 末端列默认折叠（丢单和归档）——它是成交率复盘的分母，折叠 ≠ 隐藏。
 *
 * 只折 `lost`：6 阶段下 `sign`（签约录单）与 `implement`（交付实施）都属于成交且仍在
 * 推进 / 履约路径上，默认折起来会把最该盯的两列藏掉；`lost` 才是唯一的旁路终态。
 */
const DEFAULT_FOLDED_STAGES = ["lost"];

/** 窄屏没有「列折叠」概念，给漏斗传一个固定的空集。 */
const NO_FOLDED_STAGES: ReadonlySet<string> = new Set<string>();

/**
 * 商机看板（`/opportunities`，默认视图）。
 *
 * ## 解决「6 个阶段一屏放不下」的三层结构
 *
 * 列结构必须恒定 6 列（不变量 #1），而 6 列在偏窄的桌面屏上仍可能超屏。这不是靠
 * 「合并/隐藏列」解决的 ——PRD §5 明确「用交互承载信息密度，比合并隐藏更诚实」。落点是三条互补的手段：
 *
 * 1. **顶部漏斗总览条**（`OpportunityFunnelBar`）：把 6 个阶段的条数 + 金额小计压成
 *    一条横向总览，**一屏看全水位**，点某阶段即定位到对应列（折叠的先展开）；
 * 2. **列可折叠成窄条**：默认只折叠末端列（丢单和归档），但**每一列都能手动折叠** —— 这正是 PRD
 *    §5 预留的「压缩列宽 / 阶段聚焦」增强位。折起来的列仍以窄条常显（带条数），
 *    不是消失，成交率复盘的分母照旧在场；
 * 3. **窄屏改纵向分组列表**（`OpportunityMobileStageList`）：手机上不做横向 6 列，
 *    改按阶段纵向分组、默认只展开有卡片的一两个阶段。
 *
 * 下面**仍然保留**原来的横向 6 列看板 —— 总览条是补充，不是替换。
 *
 * ## 三条等价操作路径中这里承担两条
 *
 * - **拖拽**：列可接收拖放。拖到**前进**的阶段直接生效，拖到**回退/丢单/签约**则弹确认框
 *   —— 判定集中在 `useStageChangeFlow`，与卡片按钮、详情页进度条共用同一份规则。
 * - **卡片「推进 →」**：一步进下一阶段。PRD §4.2 说明它才是**最高频**操作，
 *   因为拖拽在触屏上不可用（原生 HTML5 拖放在移动端没有事件），按钮是触屏的兜底。
 *
 * ## 一次请求拿全部列
 *
 * 6 列各自请求会有 6 次往返，而且列内小计与统计条可能来自"不同瞬间"，
 * 出现"统计说 17 条、列里只有 12 条"的观感问题。
 */
export function OpportunitiesBoardPage() {
  const { value, params, setField, clearAll } = useOpportunityFilters();
  const [dragOverStage, setDragOverStage] = useState<string | null>(null);
  const isNarrow = useIsNarrow();

  /**
   * 折叠的列（桌面端）。默认折叠末端列（丢单和归档）；用户可折叠任意列做「阶段聚焦」。
   * 这是纯前端展示态，不触及后端列结构契约。
   */
  const [foldedStages, setFoldedStages] = useState<Set<string>>(
    () => new Set<string>(DEFAULT_FOLDED_STAGES),
  );

  /**
   * 窄屏分组展开态。`null` 表示「用户还没手动调过」，此时用按数据算出的默认值
   * （有卡片的在途阶段，最多两个）；一旦用户点过，就以用户的集合为准。
   */
  const [mobileExpanded, setMobileExpanded] = useState<Set<string> | null>(null);

  /** 展开折叠列之后要滚动到的阶段 —— 展开是异步渲染，需等 DOM 就位再滚动。 */
  const [pendingScrollStage, setPendingScrollStage] = useState<string | null>(null);

  const boardQuery = useQuery({
    queryKey: ["opportunities", "board", params],
    queryFn: () => opportunityApi.board(params),
  });

  const flow = useStageChangeFlow();

  const hasFilter =
    value.managerIds.length > 0 ||
    value.sectorIds.length > 0 ||
    value.stages.length > 0 ||
    value.sourceKinds.length > 0 ||
    Boolean(value.estCloseMonth) ||
    value.scope === "all" ||
    value.overdue ||
    value.stalled ||
    Boolean(value.keyword.trim());

  const stats = boardQuery.data?.stats;
  const columns = boardQuery.data?.columns ?? [];
  const effectiveMobileExpanded = mobileExpanded ?? defaultMobileExpanded(columns);

  /**
   * 整板是否真的一条商机都没有。
   *
   * **不能拿 `columns.length` 当判据**：后端为保证列结构稳定，恒返回 6 列
   * （哪怕条数为 0）。于是 `columns.length > 0` 永远成立，下面那个空态就成了
   * **永不可达的死代码** —— 一条数据都没有时，用户看到的是 6 个空列，
   * 观感就是「页面坏了/空白」，而唯一能告诉他"新建一条就会出现"的提示永远不显示。
   *
   * 两条判据分工：
   * - 整板为空 → 走整板空态，给出「新增商机」入口；
   * - 板上已有商机、只是某列没有 → 该列内显示「暂无商机」占位。
   */
  const hasAnyItem = columns.some((column) => column.items.length > 0);

  // 折叠列展开后：滚动到它的锚点（`block:'nearest'` 防止顺带纵向拽动页面）
  useEffect(() => {
    if (!pendingScrollStage) return;
    scrollToStage(pendingScrollStage);
    setPendingScrollStage(null);
  }, [pendingScrollStage]);

  function handleDrop(event: DragEvent<HTMLDivElement>, stageKey: string) {
    event.preventDefault();
    setDragOverStage(null);
    const id = Number(event.dataTransfer.getData("text/plain"));
    if (!Number.isFinite(id) || id <= 0) return;

    // 从当前数据里找到这条卡片 —— 需要它的当前阶段与金额来判定走哪条路径
    const item = columns.flatMap((column) => column.items).find((candidate) => candidate.id === id);
    if (!item) return;

    flow.requestStageChange(item, stageKey);
  }

  function advance(item: OpportunityListItem) {
    const next = nextStageOf(item.stage);
    if (next) flow.requestStageChange(item, next);
  }

  /** 滚动到某个阶段（看板列 / 窄屏分组共用同一套锚点 id）。 */
  function scrollToStage(stage: string) {
    document.getElementById(stageAnchorId(stage))?.scrollIntoView({
      behavior: "smooth",
      // 横向看板滚到该列开头；纵向对齐取「最近」，不把页面整体拽走
      inline: "start",
      block: "nearest",
    });
  }

  function unfoldStage(stage: string) {
    setFoldedStages((current) => {
      const next = new Set(current);
      next.delete(stage);
      return next;
    });
  }

  function toggleFold(stage: string) {
    setFoldedStages((current) => {
      const next = new Set(current);
      if (next.has(stage)) next.delete(stage);
      else next.add(stage);
      return next;
    });
  }

  function toggleMobileStage(stage: string) {
    setMobileExpanded((current) => {
      const next = new Set(current ?? defaultMobileExpanded(columns));
      if (next.has(stage)) next.delete(stage);
      else next.add(stage);
      return next;
    });
  }

  /**
   * 漏斗总览条点击：无论桌面还是窄屏，都是「展开（若收起）→ 定位到该阶段」。
   * 两种视图各自的「收起」封装在下面两个分支里，外部只需表达意图。
   */
  function handleStageSelect(stage: string) {
    if (isNarrow) {
      setMobileExpanded((current) => new Set(current ?? defaultMobileExpanded(columns)).add(stage));
      // 展开与滚动在同一帧提交，等渲染完成后 DOM 里才有那一组，下一帧再滚
      window.requestAnimationFrame(() => scrollToStage(stage));
      return;
    }
    if (foldedStages.has(stage)) {
      unfoldStage(stage);
      setPendingScrollStage(stage);
    } else {
      scrollToStage(stage);
    }
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="商机看板"
        subtitle="顶部总览看全 6 个阶段水位；下面按列推进，超期与停滞一眼可见。"
        actions={
          <div className="flex items-center gap-2">
            <OpportunityViewTabs active="board" />
            <Button size="sm" asChild>
              <Link to="/opportunities/create">
                <Plus className="size-3.5" />
                新增商机
              </Link>
            </Button>
          </div>
        }
      />

      {/* ---------- 统计条 ---------- */}
      {stats ? (
        <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
          <StatCell
            label="在途商机"
            value={`${stats.in_progress_count} 条`}
            hint={
              stats.action_overdue_count > 0 ? (
                <span className="text-destructive">其中 {stats.action_overdue_count} 条行动超期</span>
              ) : (
                "无行动超期"
              )
            }
          />
          <StatCell
            label="在途金额"
            value={
              <>
                {stats.in_progress_amount}
                <span className="ml-0.5 text-[12px] font-normal text-muted-foreground">万</span>
              </>
            }
            hint={
              // 金额非必填 → 合计天然不完整。必须把缺口写出来，数字才自带可信度说明
              stats.amount_missing_count > 0 ? (
                <span className="text-amber-700">{stats.amount_missing_count} 条未填金额</span>
              ) : (
                "金额已填齐"
              )
            }
          />
          <StatCell label="本月预计签约" value={`${stats.due_this_month_count} 条`} hint="预计签约日期落在本月且仍在途" />
          <StatCell label="本月已签约" value={`${stats.signed_this_month_count} 条`} hint="本月变更至「签约」的条数" />
        </div>
      ) : null}

      {/*
        ---------- 统一筛选条（顶部整合式） ----------
        状态住在 URL 里（`useOpportunityFilters`），与列表视图共用同一份语义与同一个组件。
        维度 chips 的条数来自 `GET /api/opportunities/facets`，计数口径是「排除本维度自身」，
        因此面板上的数字就是点下去会得到的条数。
      */}
      <OpportunityFilters value={value} params={params} onChange={setField} clearAll={clearAll}>
        {boardQuery.isLoading ? (
          <>
            <Skeleton className="h-14 w-full shrink-0" />
            <div className="flex min-h-0 flex-1 gap-2.5 overflow-x-auto pb-1">
              {[0, 1, 2, 3, 4, 5].map((index) => (
                <Skeleton key={index} className="h-40 w-[240px] shrink-0" />
              ))}
            </div>
          </>
        ) : boardQuery.isError ? (
          <StateBlock
            tone="danger"
            icon={AlertTriangle}
            title="商机看板加载失败"
            description={boardQuery.error instanceof ApiError ? boardQuery.error.detail : "请稍后重试。"}
            action={
              <Button variant="outline" size="sm" onClick={() => void boardQuery.refetch()}>
                <RefreshCw className="size-3.5" />
                重试
              </Button>
            }
          />
        ) : hasAnyItem ? (
          <>
            {/* 漏斗总览：一屏看全 6 阶段水位，点击定位/展开对应列 */}
            <OpportunityFunnelBar
              columns={columns}
              // 窄屏的「收起」是分组折叠，与列折叠无关，故传空集免得标错
              foldedStages={isNarrow ? NO_FOLDED_STAGES : foldedStages}
              onStageClick={handleStageSelect}
            />

            {isNarrow ? (
              <OpportunityMobileStageList
                columns={columns}
                scope={value.scope}
                expanded={effectiveMobileExpanded}
                onToggle={toggleMobileStage}
                onAdvance={advance}
              />
            ) : (
              <div className="flex min-h-0 flex-1 gap-2.5 overflow-x-auto pb-1">
                {columns.map((column) => {
                  const isLost = column.stage === "lost";
                  const isFolded = foldedStages.has(column.stage);
                  const isDropTarget = dragOverStage === column.stage;
                  const stageLabel = labelOf(OPPORTUNITY_STAGE_LABEL, column.stage);

                  // ---------- 折叠态：一列窄条（带阶段名 + 条数 + 小计），点开恢复 ----------
                  if (isFolded) {
                    return (
                      <div
                        key={column.stage}
                        id={stageAnchorId(column.stage)}
                        className={cn(
                          "flex w-[42px] shrink-0 flex-col rounded-md border",
                          isDropTarget
                            ? "border-primary/45 bg-secondary/40"
                            : isLost
                              ? "border-dashed border-border/70 bg-muted/10"
                              : "border-border bg-muted/25",
                        )}
                        onDragOver={(event) => {
                          event.preventDefault();
                          event.dataTransfer.dropEffect = "move";
                          setDragOverStage(column.stage);
                        }}
                        onDragLeave={(event) => {
                          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                            setDragOverStage((current) => (current === column.stage ? null : current));
                          }
                        }}
                        onDrop={(event) => handleDrop(event, column.stage)}
                      >
                        <button
                          type="button"
                          onClick={() => unfoldStage(column.stage)}
                          title={`展开「${stageLabel}」列 —— ${column.count} 条，小计 ${column.amount_sum} 万${column.amount_missing > 0 ? `，${column.amount_missing} 条未填金额` : ""}`}
                          className="flex w-full flex-1 flex-col items-center gap-2 rounded-md py-2.5 transition-colors hover:bg-accent"
                        >
                          <ChevronsRight className="size-3.5 shrink-0 text-muted-foreground" />
                          {/* 竖排阶段名：42px 宽只能竖着放，但保证「折叠 ≠ 隐藏」 */}
                          <span
                            className={cn(
                              "text-[12px] tracking-wide [writing-mode:vertical-rl]",
                              isLost && "text-muted-foreground",
                            )}
                          >
                            {stageLabel}
                          </span>
                          <span className="rounded-sm bg-secondary px-1 text-[11px] font-medium tabular-nums text-secondary-foreground">
                            {column.count}
                          </span>
                          <span className="text-[10px] tabular-nums text-muted-foreground">
                            {column.amount_sum}万
                          </span>
                        </button>
                      </div>
                    );
                  }

                  // ---------- 展开态：正常 240px 列 ----------
                  return (
                    <div
                      key={column.stage}
                      id={stageAnchorId(column.stage)}
                      className={cn(
                        "flex w-[240px] shrink-0 flex-col rounded-md border",
                        // 丢单和归档列：虚线边框 + 更淡的底色 + 列头降对比 —— 与在途列一眼可分，
                        // 但**始终渲染**（它是成交率复盘的分母），且列内卡片保持正常可读。
                        isDropTarget
                          ? "border-primary/45 bg-secondary/40"
                          : isLost
                            ? "border-dashed border-border/70 bg-muted/10"
                            : "border-border bg-muted/25",
                      )}
                    >
                      {/* 列头固定：列内独立滚动时表头不跟着滚（PRD §6 边界场景） */}
                      <div className="shrink-0 border-b border-border/70 px-2.5 py-2">
                        <div className="flex items-center justify-between gap-2">
                          <span className={cn("text-[13px] font-medium", isLost && "text-muted-foreground")}>
                            {stageLabel}
                          </span>
                          <span className="flex items-center gap-1">
                            <span className="text-[12px] tabular-nums text-muted-foreground">{column.count}</span>
                            <button
                              type="button"
                              onClick={() => toggleFold(column.stage)}
                              title="折叠成一条窄列（仍可见，可随时展开）"
                              aria-label={`折叠「${stageLabel}」列`}
                              className="inline-flex size-5 items-center justify-center rounded-sm text-muted-foreground transition-colors hover:bg-accent hover:text-foreground"
                            >
                              <ChevronsLeft className="size-3.5" />
                            </button>
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
                          <span className="tabular-nums">
                            小计 {column.amount_sum}
                            <span className="ml-0.5">万</span>
                          </span>
                          {column.amount_missing > 0 ? (
                            <span className="text-amber-700">{column.amount_missing} 条未填</span>
                          ) : null}
                        </div>
                      </div>

                      <div
                        className="flex min-h-[96px] flex-1 flex-col gap-2 overflow-y-auto p-2"
                        onDragOver={(event) => {
                          // 必须阻止默认行为，否则 onDrop 不会触发（浏览器默认禁止放置）
                          event.preventDefault();
                          event.dataTransfer.dropEffect = "move";
                          setDragOverStage(column.stage);
                        }}
                        onDragLeave={(event) => {
                          // 只在真正离开这一列时清高亮：进出子元素也会触发 dragleave
                          if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
                            setDragOverStage((current) => (current === column.stage ? null : current));
                          }
                        }}
                        onDrop={(event) => handleDrop(event, column.stage)}
                      >
                        {column.items.length === 0 ? (
                          <p className="flex flex-1 items-center justify-center px-2 text-center text-[12px] text-muted-foreground">
                            {isDropTarget
                              ? "放到这里"
                              : value.scope === "in_progress"
                                ? "暂无商机（切换『全部』查看）"
                                : "暂无商机"}
                          </p>
                        ) : (
                          column.items.map((item) => (
                            <OpportunityCard
                              key={item.id}
                              item={item}
                              draggable
                              onAdvance={advance}
                              onDragEnd={() => setDragOverStage(null)}
                            />
                          ))
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </>
        ) : (
          <StateBlock
            icon={Target}
            title={hasFilter ? "没有符合条件的商机" : "暂无商机"}
            description={
              hasFilter
                ? "试试放宽或清空筛选条件；若找的是已成交 / 丢单和归档的历史商机，把范围切到「全部」。"
                : "新增一条商机后，它会出现在对应阶段列里。"
            }
            action={
              <>
                <Button size="sm" asChild>
                  <Link to="/opportunities/create">
                    <Plus className="size-3.5" />
                    新增商机
                  </Link>
                </Button>
                {hasFilter ? (
                  <Button variant="outline" size="sm" onClick={clearAll}>
                    清空筛选
                  </Button>
                ) : null}
              </>
            }
          />
        )}
      </OpportunityFilters>

      <StageChangeDialog {...flow.dialogProps} />
    </div>
  );
}

function StatCell({
  label,
  value,
  hint,
}: {
  label: string;
  value: React.ReactNode;
  hint: React.ReactNode;
}) {
  return (
    <div className="rounded-md border border-border bg-background px-3 py-2">
      <div className="text-[12px] text-muted-foreground">{label}</div>
      <div className="mt-0.5 text-[19px] font-medium leading-tight tabular-nums">{value}</div>
      <div className="mt-0.5 text-[11.5px] text-muted-foreground">{hint}</div>
    </div>
  );
}
