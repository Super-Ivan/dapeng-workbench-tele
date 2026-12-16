import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, FileDown, FileUp, FolderTree, Loader2, Pencil, Plus, Power, Search, Target } from "lucide-react";
import { useState, useEffect, useMemo, useRef } from "react";
import { Link, useSearchParams } from "react-router-dom";

import {
  monitorApi,
  PROJECT_CSV_COLUMNS,
  PROJECT_CSV_MULTI_SEPARATOR,
  PROJECT_CSV_STAGE_LABELS,
  STAGE_LABELS,
  type ProjectImportResult,
  type ProjectListItem,
} from "@/api/monitor";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { ProjectPriorityBadge, ProjectStagnantBadge, SectorCell } from "@/components/common/badges";
import { MonitorViewTabs } from "@/components/monitor/MonitorViewTabs";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 项目池内的排序方式。
 *
 * - `default`：后端原始顺序（板块内按项目优先级/创建序），不做二次排序；
 * - `stagnant_desc`：按 `days_since_last_event` 降序 —— 「长期无动态」的项目浮到各板块最前，
 *   便于晨会时优先过一遍可能已经凉了的大项目。
 *
 * ⚠️ 无事件（`days_since_last_event === null`）的项目**恒排最后**：它们没有基准日，
 * 不参与「停滞最久」的排序，否则一堆从未有动态的项目会把真正停滞的挤出视线。
 */
type ProjectSort = "default" | "stagnant_desc";

function sortProjects(items: ProjectListItem[], sort: ProjectSort): ProjectListItem[] {
  if (sort === "default") return items;
  return [...items].sort((a, b) => {
    const av = a.days_since_last_event;
    const bv = b.days_since_last_event;
    if (av === null && bv === null) return 0;
    if (av === null) return 1;
    if (bv === null) return -1;
    return bv - av;
  });
}

/**
 * 列表行 —— 在 `ProjectListItem` 之上，把 `aliases` 声明为**可选**字段。
 *
 * 现状：`GET /api/monitor/projects`（列表端点）**不返回 `aliases`**，只有详情端点
 * `GET /api/monitor/projects/{id}` 才有。别名是采集层匹配用的核心数据，逻辑上
 * 属于列表该给的东西，所以这里先把字段预留出来：
 *
 * - 后端补上 `aliases` 后，「按别名搜索」**立即生效**，无需再改这一页；
 * - 后端没返回时，`aliases` 为 `undefined`，别名搜索静默不命中，**不影响按项目名搜索**。
 *
 * 用可选字段而不是断言，是为了让"缺失"变成类型层面可见的事实，而不是假装它存在。
 */
type ProjectRow = ProjectListItem & { aliases?: string[] | null };

/** 关键词是否命中项目名或任一别名（大小写不敏感，前后空白忽略）。 */
function matchesProjectKeyword(project: ProjectRow, keyword: string): boolean {
  const kw = keyword.trim().toLowerCase();
  if (!kw) return true;
  if (project.name.toLowerCase().includes(kw)) return true;
  const aliases = project.aliases;
  return Array.isArray(aliases) && aliases.some((alias) => String(alias).toLowerCase().includes(kw));
}

/**
 * 项目池页（/monitor/projects，m4c V0.3）。
 *
 * V0.3：板块战略地图 + 完整编辑器（D100）。界面可新增 / 编辑 / 停用 / CSV 导入。
 * 整池备份 / 恢复与区域设置属于低频、配置类动作，已统一收进「系统设置 → 项目池数据」，
 * 本页工具栏只留「下载模板 / 导入 CSV / 新增项目」三个日常动作。
 */
export function MonitorProjectsPage() {
  const queryClient = useQueryClient();
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [searchParams, setSearchParams] = useSearchParams();
  /**
   * 详情抽屉的当前项目 —— **URL 是唯一来源**（`?project=`）。
   *
   * 这样商机详情页的「所属项目」链接能直接把某个项目深链开出来（D109 闭环），
   * 打开后的地址也可复制分享；关闭即把参数清掉，不会出现「抽屉关了、地址还指向它」。
   */
  const [detailId, setDetailId] = useState<string | null>(() => searchParams.get("project"));
  const [sort, setSort] = useState<ProjectSort>("default");
  /** 项目名 / 别名搜索。纯客户端过滤已取回的数据，不进 URL（与排序同一处理）。 */
  const [keyword, setKeyword] = useState("");
  /**
   * 是否显示已停用项目。**默认关** —— 池里有一批同名/近同名的「停用副本」，
   * 混在一起会把在用项目挤得看不见。状态放 URL（`?show_inactive=1`），
   * 打开这个视图的地址可原样分享给同事。
   */
  const showInactive = searchParams.get("show_inactive") === "1";
  const [editingProject, setEditingProject] = useState<{ id?: string; name?: string; priority?: string; sector?: string; stage?: string; description?: string; aliases?: string[]; geography_anchors?: string[]; entity_anchors?: string[] } | null>(null);
  /** CSV 导入对话框开关（上传 → 逐行结果，风格与存量合同页一致）。 */
  const [importOpen, setImportOpen] = useState(false);
  /**
   * 多选批量启停：已选中的项目 id。
   *
   * 选中集合**只会包含当前筛选结果内的项目**（切「在用 / 含已停用」或改关键词时自动收敛，
   * 见下方收敛逻辑）—— 否则会出现"看不见的项目被批量停用"这种按了才发现的错。
   */
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  /** 待二次确认的批量目标状态（`null` = 当前没有待确认的批量操作）。 */
  const [pendingBatchActive, setPendingBatchActive] = useState<boolean | null>(null);
  /** 表头全选框的「部分选中」中间态 —— 原生 input 的 `indeterminate` 只能经 ref 设置。 */
  const headerCheckboxRef = useRef<HTMLInputElement>(null);

  // 只读 URL：打开 / 关闭 / 前进后退都由它驱动，组件自身不再另存一份状态
  useEffect(() => {
    setDetailId(searchParams.get("project"));
  }, [searchParams]);

  /** 打开详情：把项目写进 URL。 */
  function openDetail(id: string) {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set("project", id);
        return next;
      },
      { replace: false },
    );
  }

  /** 关闭详情：连同 URL 参数一并清掉。 */
  function closeDetail() {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("project");
        return next;
      },
      { replace: true },
    );
  }

  /** 切换「在用 / 含已停用」：写进 URL，用 replace 避免在历史里留一串切换记录。 */
  function setShowInactive(next: boolean) {
    setSearchParams(
      (prev) => {
        const params = new URLSearchParams(prev);
        if (next) params.set("show_inactive", "1");
        else params.delete("show_inactive");
        return params;
      },
      { replace: true },
    );
  }

  const projectsQuery = useQuery({
    queryKey: ["monitor", "projects"],
    queryFn: () => monitorApi.projects(),
  });

  const detailQuery = useQuery({
    queryKey: ["monitor", "projectDetail", detailId],
    queryFn: () => monitorApi.projectDetail(detailId!),
    enabled: detailId !== null,
  });

  const toast = useToast();
  const invalidate = () => queryClient.invalidateQueries({ queryKey: ["monitor", "projects"] });

  const createMutation = useMutation({
    mutationFn: (input: Parameters<typeof monitorApi.createProject>[0]) => monitorApi.createProject(input),
    onSuccess: () => { invalidate(); toast.success("项目已创建"); setEditingProject(null); },
    onError: (e: Error) => toast.error(`创建失败：${e.message}`),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, ...input }: { id: string } & Parameters<typeof monitorApi.updateProject>[1]) => monitorApi.updateProject(id, input),
    onSuccess: () => { invalidate(); toast.success("项目已更新"); setEditingProject(null); },
    onError: (e: Error) => toast.error(`更新失败：${e.message}`),
  });

  const toggleMutation = useMutation({
    mutationFn: (id: string) => monitorApi.toggleProjectActive(id),
    onSuccess: (data) => { invalidate(); toast.success(data.is_active ? "已启用" : "已停用"); },
    onError: (e: Error) => toast.error(`操作失败：${e.message}`),
  });

  /**
   * 批量启用 / 停用。
   *
   * 幂等：已是目标状态的项目记进 `skipped`（不是错误）；池内不存在的 id 记进 `missing`
   * 且**不中断其余 id**。两者都要在结果里说清楚 —— 勾了 10 个只改了 8 个却没有交代，
   * 用的人下次就不敢用这个按钮了。
   */
  const batchActiveMutation = useMutation({
    mutationFn: ({ ids, isActive }: { ids: string[]; isActive: boolean }) =>
      monitorApi.batchSetProjectActive(ids, isActive),
    onSuccess: (result, variables) => {
      invalidate();
      setSelectedIds([]);
      setPendingBatchActive(null);
      const verb = variables.isActive ? "启用" : "停用";
      const parts = [`已${verb} ${result.updated} 个项目`];
      if (result.skipped > 0) parts.push(`${result.skipped} 个已是${verb}状态、无需改动`);
      toast.success(parts.join("；"));
      if (result.missing.length > 0) {
        // 单独一条提示（而不是拼进上面那句）：这是"另有几个没做"，与做成的部分是两件事
        const preview = result.missing.slice(0, 3).join("、");
        toast.info(
          `另有 ${result.missing.length} 个项目不在项目池中（可能已被删除或由别处迁移），已跳过：${preview}${result.missing.length > 3 ? " 等" : ""}`,
        );
      }
    },
    // 失败时不关确认框：选择与目标状态都还在，改完网络/权限问题再点一次即可
    onError: (e: Error) => toast.error(`批量操作失败：${e.message}`),
  });

  const templateMutation = useMutation({
    mutationFn: () => monitorApi.getProjectTemplate(),
    onSuccess: () => toast.success("模板已下载"),
    onError: (e: Error) => toast.error(`下载模板失败：${e.message}`),
  });

  const data = projectsQuery.data;
  const unmappedCount = data?.items.filter((project) => project.sector_unmapped).length ?? 0;
  const sectorCount = data?.sectors.filter((group) => group.sector_id !== null).length ?? 0;

  // ---- 可见集合：先按「在用 / 含已停用」，再按关键词 ----
  const allItems: ProjectRow[] = data?.items ?? [];
  const activeCount = allItems.filter((project) => project.is_active).length;
  const inactiveCount = allItems.length - activeCount;
  const visibleItems = allItems.filter(
    (project) => (showInactive || project.is_active) && matchesProjectKeyword(project, keyword),
  );
  const hiddenInactiveCount = showInactive ? 0 : inactiveCount;
  const stagnantCount = visibleItems.filter((project) => project.is_stagnant).length;
  /**
   * 「阶段」列是否渲染。
   *
   * 实测所有项目的 `stage` 均为 null，整列只剩「—」—— 一列全占位是在浪费横向空间，
   * 也让人以为"数据缺失"。所以改为：**当前可见项目里但凡有一个填了阶段**才出这一列；
   * 一个都没有就整列（表头 + 单元格）不渲染。
   */
  const showStageColumn = visibleItems.some((project) => Boolean(project.stage));
  // 分组按板块顺序，空组（筛选后无项目）直接不渲染
  const visibleGroups = (data?.sectors ?? [])
    .map((group) => ({
      group,
      projects: sortProjects(
        visibleItems.filter((project) => project.sector_id === group.sector_id),
        sort,
      ),
    }))
    .filter(({ projects }) => projects.length > 0);

  // ---- 多选：范围与「共 N 个项目」完全同一口径（当前筛选结果） ----
  const visibleIds = visibleItems.map((project) => project.id);
  /**
   * 可见集合的稳定指纹。
   *
   * 用指纹而不是数组本身做依赖：`visibleItems` 每次渲染都是新数组，
   * 直接当依赖会让下面的收敛逻辑每渲染都跑一次（虽然无害，但会让"何时该收敛"
   * 这件事变得看不清）。
   */
  const visibleIdsKey = visibleIds.join("|");
  const visibleIdSet = useMemo(
    () => new Set(visibleIdsKey === "" ? [] : visibleIdsKey.split("|")),
    [visibleIdsKey],
  );
  const selectedProjects = visibleItems.filter((project) => selectedIds.includes(project.id));
  const allVisibleSelected = visibleItems.length > 0 && selectedProjects.length === visibleItems.length;
  const selectedInactiveCount = selectedProjects.filter((project) => !project.is_active).length;
  /** 已选但当前收起的板块里的项目 —— 不提示的话，人不知道自己还选着一批看不见的行。 */
  const selectedCollapsedCount = selectedProjects.filter(
    (project) => collapsed[String(project.sector_id)] ?? false,
  ).length;

  /**
   * 筛选条件变化时把选中集合收敛到当前筛选结果内。
   *
   * 场景：在「含已停用」里勾了几个已停用项目 → 切回「在用」（它们从列表消失）→
   * 点「批量启用」→ 那几个看不见的项目被静默启用。收敛掉就没有这条路径。
   * 返回原引用时 React 会跳过更新，不会多一次重渲染。
   */
  useEffect(() => {
    setSelectedIds((current) => {
      const next = current.filter((id) => visibleIdSet.has(id));
      return next.length === current.length ? current : next;
    });
  }, [visibleIdSet]);

  // 表头复选框的中间态：部分选中时既不是全选也不是未选
  useEffect(() => {
    if (headerCheckboxRef.current) {
      headerCheckboxRef.current.indeterminate = selectedProjects.length > 0 && !allVisibleSelected;
    }
  }, [selectedProjects.length, allVisibleSelected]);

  /** 勾选 / 取消勾选单个项目。 */
  function toggleProjectSelection(id: string) {
    setSelectedIds((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  }

  /**
   * 表头「全选」：作用于**当前筛选结果**（含已收起板块里的行）。
   *
   * 为什么含收起的那部分：勾选状态本来就不会因为收起板块而丢失，
   * 若「全选」漏掉收起板块的行，同一屏上「先全选再收起」与「先收起再全选」
   * 会得到不同的选中集合 —— 那是更难解释的行为。所以两处口径统一成筛选结果，
   * 并把这件事写在按钮的悬停说明里。
   */
  function toggleSelectAllVisible() {
    setSelectedIds(allVisibleSelected ? [] : visibleIds);
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      {/*
        两段式页头（与看板 / 存量合同统一）：
        - 第 1 段：标题 + 短副标题 + Tab（视图切换）；
        - 第 2 段：本页的模块动作，独占一行、右对齐。

        工具栏**只留三个日常动作**：下载模板 / 导入 CSV / 新增项目。
        批量维护的主流程是「下载模板 → 填要改的行 → 导入 CSV（项目名相同即更新）」，
        不必先导出全量再改回，所以没有「导出 CSV」。
        区域设置、整池备份 / 恢复都是低频且带破坏性的配置类动作，已收进
        「系统设置 → 项目池数据」，不再挤在这里抢注意力。
      */}
      <PageHeader
        title="项目池"
        subtitle="各板块内大型项目进展"
        hint="维护批量数据：先「下载模板」拿到表头，只写要新增或修改的行，再「导入 CSV」——项目名相同即更新该项目的非空字段（逐行幂等，不会重复建行）。列表左侧可勾选多个项目做「批量启用 / 停用」（停用≠删除，历史事件仍指向它们）。区域设置与整池备份 / 恢复在「系统设置 → 项目池数据」。"
        actions={<MonitorViewTabs active="projects" />}
        toolbar={
          <>
            <Button size="sm" variant="outline" onClick={() => templateMutation.mutate()} disabled={templateMutation.isPending}>
              <FileDown className="size-3.5" /> 下载模板
            </Button>
            <Button size="sm" variant="outline" onClick={() => setImportOpen(true)}>
              <FileUp className="size-3.5" /> 导入 CSV
            </Button>
            <Button size="sm" onClick={() => setEditingProject({})}>
              <Plus className="size-3.5" /> 新增项目
            </Button>
          </>
        }
      />

      {projectsQuery.isLoading ? (
        <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
      ) : projectsQuery.isError ? (
        <StateBlock tone="danger" icon={AlertTriangle} title="项目池加载失败" description="请稍后重试。" />
      ) : !data || data.total === 0 ? (
        <StateBlock
          icon={FolderTree}
          title="项目池为空"
          description="点击「新增项目」手动添加，或「导入 CSV」批量导入（可先「下载模板」拿到表头与示例行）。"
          action={
            <Button size="sm" variant="outline" onClick={() => setImportOpen(true)}>
              <FileUp className="size-3.5" /> 导入 CSV
            </Button>
          }
        />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
            <StatCell label="项目数" value={data.total} hint="项目池总量" />
            <StatCell label="板块数" value={sectorCount} hint="项目已归入的板块数" />
            <StatCell label="近 30 天有动态" value={data.active_with_events} hint="命中过事件的项目数" tone="primary" />
            <StatCell label="未归类项目" value={unmappedCount} hint="尚未归入板块的项目数" />
          </div>

          {/* 工具区：搜索 + 在用/含已停用 + 排序 —— 三者共同决定"现在看到的是哪些项目" */}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
            {/*
              窄屏（< sm）搜索框**独占整行**，`sm` 起恢复「与分段控件/排序同排」——
              否则 `flex-1 min-w-0` 会被同排的分段控件、计数文案、排序一起挤压，
              实测 ~540px 视口下只剩「搜」字（一行里其它项把剩余宽度吃光）。
              这里靠「窄屏 `w-full` + 取消 `flex-1`」强制换行：`flex-1` 的 flex-basis 是 0%，
              宽度不会生效，所以必须连 `flex-1` 一起下沉到 `sm:`。
            */}
            <div className="relative w-full min-w-0 sm:w-auto sm:max-w-[260px] sm:flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
              <Input
                className="h-8 pl-8 text-[12.5px]"
                value={keyword}
                onChange={(event) => setKeyword(event.target.value)}
                placeholder="搜索项目名 / 别名…"
                aria-label="按项目名或别名搜索"
              />
            </div>

            {/*
              在用 / 含已停用 分段控件。
              默认「在用」——池里有一批同名/近同名的「停用副本」，混排会把在用项目挤没。
              选择进 URL（`?show_inactive=1`），分享地址时视图一致。
            */}
            <div
              className="inline-flex items-center gap-0.5 rounded-md border border-border p-0.5"
              role="group"
              aria-label="是否显示已停用项目"
            >
              <button
                type="button"
                aria-pressed={!showInactive}
                onClick={() => setShowInactive(false)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-[5px] px-2.5 py-1 text-[12.5px] transition-colors",
                  !showInactive
                    ? "bg-secondary font-medium text-secondary-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                在用
                <span className="tabular-nums text-[11.5px] opacity-80">{activeCount}</span>
              </button>
              <button
                type="button"
                aria-pressed={showInactive}
                onClick={() => setShowInactive(true)}
                title={`连同 ${inactiveCount} 个已停用项目一起显示`}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-[5px] px-2.5 py-1 text-[12.5px] transition-colors",
                  showInactive
                    ? "bg-secondary font-medium text-secondary-foreground"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                含已停用
                <span className="tabular-nums text-[11.5px] opacity-80">{inactiveCount}</span>
              </button>
            </div>

            <span className="text-[12.5px] text-muted-foreground">
              共 {visibleItems.length} 个项目
              {hiddenInactiveCount > 0 ? (
                <>
                  ，已隐藏 <span className="tabular-nums text-foreground/80">{hiddenInactiveCount}</span> 个已停用
                </>
              ) : null}
              {stagnantCount > 0 ? (
                <>
                  ，其中 <span className="tabular-nums text-foreground/80">{stagnantCount}</span> 个长期无动态（≥60 天）
                </>
              ) : null}
            </span>

            <div className="ml-auto flex items-center gap-1.5">
              <label htmlFor="project-sort" className="text-[12.5px] text-muted-foreground">
                排序
              </label>
              <Select
                id="project-sort"
                className="w-[160px]"
                value={sort}
                onChange={(event) => setSort(event.target.value as ProjectSort)}
                aria-label="项目排序方式"
              >
                <option value="default">默认（板块顺序）</option>
                <option value="stagnant_desc">停滞最久优先</option>
              </Select>
            </div>
          </div>

          {/*
            批量操作条：只在有选中时出现，紧跟在筛选工具行下方。

            刻意放在工具行之下、列表之上（而不是浮在页脚或粘在顶部）：
            它改的是"下面这份列表里的若干行"，贴着它出现，取消选择后立刻消失、不留痕迹。
          */}
          {selectedIds.length > 0 ? (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 rounded-md border border-primary/25 bg-secondary/60 px-3 py-2 text-[12.5px] text-secondary-foreground">
              <span>
                已选 <span className="font-medium tabular-nums">{selectedIds.length}</span> 个项目
              </span>
              {selectedInactiveCount > 0 ? (
                <span className="text-[11.5px] opacity-80">其中 {selectedInactiveCount} 个已停用</span>
              ) : null}
              {selectedCollapsedCount > 0 ? (
                // 选中的行可能正被收起的板块藏着 —— 让人知道"还有几个不在眼前"
                <span className="text-[11.5px] opacity-80">
                  另有 {selectedCollapsedCount} 个在已收起的板块内
                </span>
              ) : null}
              <div className="ml-auto flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  variant="outline"
                  className="border-destructive/30 text-destructive hover:bg-destructive/10 hover:text-destructive"
                  disabled={batchActiveMutation.isPending}
                  onClick={() => setPendingBatchActive(false)}
                >
                  <Power className="size-3.5" /> 批量停用
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={batchActiveMutation.isPending}
                  onClick={() => setPendingBatchActive(true)}
                >
                  <Power className="size-3.5" /> 批量启用
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setSelectedIds([])}>
                  取消选择
                </Button>
              </div>
            </div>
          ) : null}

          {visibleItems.length === 0 ? (
            <StateBlock
              icon={FolderTree}
              title="没有匹配的项目"
              description={
                keyword.trim()
                  ? `没有项目名或别名包含「${keyword.trim()}」的项目。换个关键词试试，或清空搜索。`
                  : "当前筛选下没有可展示的项目。"
              }
            />
          ) : (
            /*
              分组列表：每个板块一张卡片 + 一张表。表格的响应式与对齐规则集中在这里：

              - **横滚容器在卡片内部**（`overflow-x-auto`）—— 表格再宽也只滚这一张卡片，
                页面本身不再产生横向滚动，表格也不会再顶出卡片右边框；
              - **`table-fixed` + 显式列宽** —— 各卡片的同一列 x 坐标一致（不再逐卡阶梯错位），
                「项目名」吃掉剩余宽度，其余列宽固定；
              - **首列 `sticky left-0`** —— 卡内横滚时「项目名」钉在左缘，不会被推出屏幕；
              - **多选复选框与「项目名」同在第一格** —— 不另开一列，粘性左缘与列宽规则因此
                一行都不用改（代价是复选框跟着首列一起横滚，正是我们想要的）；
              - **窄屏（< md）降列** —— 只留 项目名 / 优先级 / 关联板块 / 操作，
                「阶段 / 近 30 天 / 最近动态」`hidden`、`md` 起恢复为 `table-cell`，
                避免四列被硬撑成横滚；`min-w` 保证列不至于被压到不可读（不足时卡内横滚 + 首列 sticky 兜底）。
            */
            <div className="mt-1 flex flex-col gap-2">
              {visibleGroups.map(({ group, projects: groupProjects }) => {
                const groupKey = String(group.sector_id);
                const isCollapsed = collapsed[groupKey] ?? false;
                const label = group.sector_id === null ? "未归类" : group.sector_name;
                return (
                  <section key={groupKey} className="overflow-hidden rounded-md border border-border bg-background">
                    <button type="button" onClick={() => setCollapsed((c) => ({ ...c, [groupKey]: !isCollapsed }))} className="flex w-full items-center gap-2 border-b border-border px-3 py-2 text-left">
                      <span className="text-[13px] font-medium">{label}</span>
                      <span className="text-[12px] text-muted-foreground">{groupProjects.length} 个项目</span>
                      <span className="ml-auto text-[12px] text-muted-foreground">{isCollapsed ? "展开" : "收起"}</span>
                    </button>
                    {!isCollapsed && (
                      <div className="overflow-x-auto">
                        <table className="w-full min-w-[340px] table-fixed text-[12.5px] md:min-w-[660px]">
                          <thead>
                            <tr className="border-b border-border/70 text-left text-muted-foreground">
                              {/*
                                复选框与「项目名」同在首列（首列是 `sticky left-0`）：
                                单独再开一列会让「项目名」变成第二列，粘性左缘、列宽与
                                横滚时的遮底都要跟着改；放在同一格里，粘性规则一行都不用动。
                              */}
                              <th className="sticky left-0 z-20 bg-background px-3 py-1.5 font-normal">
                                <div className="flex items-center gap-2">
                                  <Checkbox
                                    ref={headerCheckboxRef}
                                    checked={allVisibleSelected}
                                    onChange={toggleSelectAllVisible}
                                    aria-label="全选当前筛选后的项目"
                                    title={`全选当前筛选后的 ${visibleItems.length} 个项目（含已收起板块内的行）`}
                                  />
                                  <span>项目名</span>
                                </div>
                              </th>
                              <th className="w-[64px] px-3 py-1.5 font-normal sm:w-[68px]">优先级</th>
                              {/* 阶段列仅在可见项目里确有数据时渲染，避免整列「—」占位 */}
                              {showStageColumn ? <th className="hidden w-[68px] px-3 py-1.5 font-normal md:table-cell">阶段</th> : null}
                              <th className="w-[104px] px-3 py-1.5 font-normal sm:w-[124px]">关联板块</th>
                              <th className="hidden w-[88px] px-3 py-1.5 text-right font-normal md:table-cell">近 30 天</th>
                              <th className="hidden w-[100px] px-3 py-1.5 font-normal md:table-cell">最近动态</th>
                              <th className="w-[78px] px-3 py-1.5 font-normal">操作</th>
                            </tr>
                          </thead>
                          <tbody>
                            {groupProjects.map((project) => (
                              <tr
                                key={project.id}
                                className={cn(
                                  "border-b border-border/50 last:border-0",
                                  // 已停用行压暗：透明度落在**单元格内容**上而非整行 ——
                                  // 整行 opacity 会让 sticky 首列的底色一起变半透明，横滚时底下的字会透出来
                                  !project.is_active && "[&>td>*]:opacity-50",
                                )}
                              >
                                <td className="sticky left-0 z-10 bg-background px-3 py-1">
                                  <div className="flex items-start gap-2">
                                    <Checkbox
                                      className="mt-[3px]"
                                      checked={selectedIds.includes(project.id)}
                                      onChange={() => toggleProjectSelection(project.id)}
                                      aria-label={`选择 ${project.name}`}
                                    />
                                    <div className="min-w-0 flex-1">
                                      <div className="flex flex-wrap items-center gap-1.5">
                                        <button type="button" className="text-primary underline-offset-2 hover:underline" onClick={() => openDetail(project.id)}>{project.name}</button>
                                        {!project.is_active ? <span className="text-[11.5px] text-muted-foreground">（已停用）</span> : null}
                                        <ProjectStagnantBadge isStagnant={project.is_stagnant} days={project.days_since_last_event} />
                                      </div>
                                      {project.description ? <div className="text-[11px] text-muted-foreground">{project.description}</div> : null}
                                    </div>
                                  </div>
                                </td>
                                <td className="px-3 py-1"><ProjectPriorityBadge priority={project.priority} /></td>
                                {showStageColumn ? (
                                  <td className="hidden px-3 py-1 md:table-cell">
                                    {project.stage ? (
                                      <span className={`inline-flex items-center rounded-sm px-1.5 py-0.5 text-[11.5px] font-medium leading-none ${project.stage === "construction" ? "bg-blue-100 text-blue-700" : project.stage === "operation" ? "bg-green-100 text-green-700" : project.stage === "completed" ? "bg-slate-100 text-slate-600" : "bg-amber-100 text-amber-700"}`}>
                                        {STAGE_LABELS[project.stage] ?? project.stage}
                                      </span>
                                    ) : <span className="text-muted-foreground">—</span>}
                                  </td>
                                ) : null}
                                <td className="px-3 py-1">
                                  <SectorCell sectorName={project.sector_name} />
                                </td>
                                <td className="hidden px-3 py-1 text-right tabular-nums md:table-cell">{project.event_count > 0 ? <span className="font-medium text-primary">{project.event_count}</span> : <span className="text-muted-foreground">0</span>}</td>
                                <td className="hidden px-3 py-1 tabular-nums text-muted-foreground md:table-cell"><span>{formatDate(project.last_event_date)}</span></td>
                                {/* 操作：图标维持 3.5，但命中区放大到 size-7（28px）—— 14px 的图标太难点 */}
                                <td className="px-2 py-1">
                                  <div className="flex items-center gap-0.5">
                                    <button type="button" aria-label={`编辑 ${project.name}`} className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-primary" title="编辑" onClick={() => setEditingProject({ id: project.id, name: project.name, priority: project.priority, sector: project.sector_name ?? "", stage: project.stage ?? "", description: project.description ?? "", aliases: [], geography_anchors: [], entity_anchors: [] })}>
                                      <Pencil className="size-3.5" />
                                    </button>
                                    <button type="button" aria-label={project.is_active ? `停用 ${project.name}` : `启用 ${project.name}`} className="grid size-7 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-primary" title={project.is_active ? "停用" : "启用"} onClick={() => toggleMutation.mutate(project.id)}>
                                      <Power className="size-3.5" />
                                    </button>
                                  </div>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </section>
                );
              })}
            </div>
          )}
        </>
      )}

      {/* ---------- 项目详情抽屉 ---------- */}
      <Sheet open={detailId !== null} onOpenChange={(v) => { if (!v) closeDetail(); }}>
        <SheetContent className="w-[600px] max-w-full overflow-y-auto sm:max-w-[600px]">
          <SheetHeader className="flex-row items-center gap-2 pr-10">
            <SheetTitle className="min-w-0 flex-1 truncate">{detailQuery.data?.name ?? "加载中…"}</SheetTitle>
            {detailQuery.data ? (
              <ProjectStagnantBadge
                isStagnant={detailQuery.data.is_stagnant}
                days={detailQuery.data.days_since_last_event}
              />
            ) : null}
            {detailId ? (
              <Button size="sm" variant="outline" asChild className="shrink-0">
                <Link to={`/opportunities/create?project_id=${encodeURIComponent(detailId)}`}>
                  <Target className="size-3.5" />
                  新增商机
                </Link>
              </Button>
            ) : null}
          </SheetHeader>
          {detailQuery.isLoading ? (
            <p className="py-8 text-center text-[12.5px] text-muted-foreground">正在加载…</p>
          ) : detailQuery.isError || !detailQuery.data ? (
            <p className="py-8 text-center text-[12.5px] text-muted-foreground">加载失败</p>
          ) : (
            <div className="flex flex-col gap-3 px-1 pb-4">
              <div className="flex flex-wrap items-center gap-2">
                <ProjectPriorityBadge priority={detailQuery.data.priority} />
                {detailQuery.data.stage ? (
                  <span className={`inline-flex items-center rounded-sm px-1.5 py-0.5 text-[11.5px] font-medium leading-none ${detailQuery.data.stage === "construction" ? "bg-blue-100 text-blue-700" : detailQuery.data.stage === "operation" ? "bg-green-100 text-green-700" : "bg-amber-100 text-amber-700"}`}>
                    {STAGE_LABELS[detailQuery.data.stage] ?? detailQuery.data.stage}
                  </span>
                ) : null}
                <span className="text-[12px]">
                  <SectorCell sectorName={detailQuery.data.sector_name} />
                </span>
              </div>
              {detailQuery.data.description ? <p className="text-[13px] leading-relaxed text-foreground/90">{detailQuery.data.description}</p> : null}
              <div>
                <h4 className="mb-1.5 text-[13px] font-semibold text-foreground/90">最近动态（{detailQuery.data.event_count}）</h4>
                {detailQuery.data.recent_events.length === 0 ? <p className="text-[12.5px] text-muted-foreground">近 30 天无动态</p> : (
                  <div className="flex flex-col gap-1">
                    {detailQuery.data.recent_events.map((e) => (
                      <div key={e.id} className="flex items-baseline gap-2 text-[12.5px]">
                        <span className="tabular-nums text-muted-foreground">{formatDate(e.event_date)}</span>
                        <span className="text-foreground/85">{e.title}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
              {detailQuery.data.related_opportunities.length > 0 ? (
                <div>
                  <h4 className="mb-1.5 text-[13px] font-semibold text-foreground/90">关联商机（{detailQuery.data.related_opportunities.length}）</h4>
                  <div className="flex flex-col gap-1">
                    {detailQuery.data.related_opportunities.map((o) => (
                      <div key={o.id} className="flex items-baseline gap-2 text-[12.5px]">
                        <span className="text-primary">{o.title}</span>
                        <span className="text-muted-foreground">{o.stage}{o.customer_name ? ` · ${o.customer_name}` : ""}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
              {detailQuery.data.related_contracts.length > 0 ? (
                <div>
                  <h4 className="mb-1.5 text-[13px] font-semibold text-foreground/90">关联合同（{detailQuery.data.related_contracts.length}）</h4>
                  <div className="flex flex-col gap-1">
                    {detailQuery.data.related_contracts.map((c) => (
                      <div key={c.id} className="flex items-baseline gap-2 text-[12.5px]">
                        <span className="text-foreground/85">{c.contract_name}</span>
                        <span className="text-muted-foreground">· {c.customer_name}</span>
                        {c.expiry_date ? <span className="text-muted-foreground">· 到期 {formatDate(c.expiry_date)}</span> : null}
                        <span className={c.ownership === "ours" ? "text-green-700" : "text-orange-700"}>{c.ownership === "ours" ? "我方" : "竞对"}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
          )}
        </SheetContent>
      </Sheet>

      {/* ---------- 编辑器抽屉 ---------- */}
      {editingProject !== null && (
        <ProjectEditor
          initial={editingProject}
          isNew={!editingProject.id}
          onSave={(data) => {
            if (editingProject.id) {
              updateMutation.mutate({ id: editingProject.id, ...data });
            } else {
              createMutation.mutate(data as Parameters<typeof monitorApi.createProject>[0]);
            }
          }}
          onClose={() => setEditingProject(null)}
          saving={createMutation.isPending || updateMutation.isPending}
        />
      )}

      {/* ---------- CSV 导入（选文件 → 上传 → 逐行结果） ---------- */}
      <ProjectImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onImported={invalidate}
        onDownloadTemplate={() => templateMutation.mutate()}
      />

      {/*
        ---------- 批量启停的二次确认 ----------

        批量动作一次改十几个项目，误触的代价不是"再点一下改回来"那么轻：停用会
        改变采集匹配的范围，可能半天后才发现某个大项目的动态没了。
        所以：按钮 → 确认框（列出将改动的项目 + 说清停用≠删除）→ 才真正提交。
      */}
      <ConfirmDialog
        open={pendingBatchActive !== null}
        onOpenChange={(open) => (open ? undefined : setPendingBatchActive(null))}
        tone={pendingBatchActive === false ? "destructive" : "default"}
        title={pendingBatchActive ? "批量启用项目" : "批量停用项目"}
        confirmLabel={pendingBatchActive ? "启用这些项目" : "停用这些项目"}
        pending={batchActiveMutation.isPending}
        onConfirm={() => {
          if (pendingBatchActive === null) return;
          batchActiveMutation.mutate({ ids: selectedIds, isActive: pendingBatchActive });
        }}
        description={
          pendingBatchActive === null ? null : (
            <>
              <span className="block">
                将对 {selectedProjects.length} 个项目执行「{pendingBatchActive ? "启用" : "停用"}」：
                {selectedProjects
                  .slice(0, 5)
                  .map((project) => project.name)
                  .join("、")}
                {selectedProjects.length > 5 ? ` 等 ${selectedProjects.length} 个` : ""}。
              </span>
              <span className="mt-1.5 block">
                {pendingBatchActive
                  ? "启用后它们重新出现在「在用」视图里。"
                  : "停用 ≠ 删除：项目仍留在池中，历史事件的项目关联照旧指向它们，只是不再出现在「在用」视图里。随时可在「含已停用」中启用回来。"}
              </span>
              {pendingBatchActive === false && selectedInactiveCount > 0 ? (
                <span className="mt-1.5 block">
                  其中 {selectedInactiveCount} 个已处于停用状态，不会重复改动。
                </span>
              ) : null}
            </>
          )
        }
      />
    </div>
  );
}

// ============================================================
// 项目编辑器
// ============================================================

function ProjectEditor({ initial, isNew, onSave, onClose, saving }: {
  initial: { id?: string; name?: string; priority?: string; sector?: string; stage?: string; description?: string; aliases?: string[]; geography_anchors?: string[]; entity_anchors?: string[] };
  isNew: boolean;
  onSave: (data: { id?: string; name: string; priority: string; sector?: string; stage?: string; description?: string; aliases?: string[]; geography_anchors?: string[]; entity_anchors?: string[] }) => void;
  onClose: () => void;
  saving: boolean;
}) {
  const [name, setName] = useState(initial.name ?? "");
  const [priority, setPriority] = useState(initial.priority ?? "B");
  const [sector, setSector] = useState(initial.sector ?? "");
  const [stage, setStage] = useState(initial.stage ?? "");
  const [description, setDescription] = useState(initial.description ?? "");
  const [aliasesText, setAliasesText] = useState((initial.aliases ?? []).join("、"));
  const [geoText, setGeoText] = useState((initial.geography_anchors ?? []).join("、"));
  const [entityText, setEntityText] = useState((initial.entity_anchors ?? []).join("、"));
  const toast = useToast();

  const parseList = (text: string): string[] => text.split(/[、,，\n]/).map(s => s.trim()).filter(Boolean);

  const handleSave = () => {
    if (!name.trim()) {
      toast.error("项目名称为必填");
      return;
    }
    onSave({
      name: name.trim(),
      priority,
      sector: sector.trim() || undefined,
      stage: stage || undefined,
      description: description.trim() || undefined,
      aliases: parseList(aliasesText),
      geography_anchors: parseList(geoText),
      entity_anchors: parseList(entityText),
    });
  };

  return (
    <Sheet open onOpenChange={(v) => { if (!v) onClose(); }}>
      <SheetContent className="w-[500px] max-w-full overflow-y-auto sm:max-w-[500px]">
        <SheetHeader><SheetTitle>{isNew ? "新增项目" : "编辑项目"}</SheetTitle></SheetHeader>
        <div className="flex flex-col gap-3 px-1 pb-4">
          {isNew ? (
            <p className="rounded-md border border-border bg-muted/30 px-3 py-2 text-[12px] text-muted-foreground">
              项目 ID 将由系统从项目名自动生成，无需手动填写。
            </p>
          ) : null}
          <Field label="项目名称" required>
            <Input value={name} onChange={(e) => setName(e.target.value)} className="text-[13px]" />
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Field label="优先级">
              <select value={priority} onChange={(e) => setPriority(e.target.value)} className="w-full rounded-md border border-border bg-background px-2 py-1.5 text-[13px]">
                <option value="A">A</option><option value="B">B</option><option value="C">C</option>
              </select>
            </Field>
            <Field label="阶段">
              <select value={stage} onChange={(e) => setStage(e.target.value)} className="w-full rounded-md border border-border bg-background px-2 py-1.5 text-[13px]">
                <option value="">未设置</option>
                <option value="planning">规划</option><option value="filing">报建</option><option value="construction">在建</option><option value="completed">竣工</option><option value="operation">运营</option>
              </select>
            </Field>
          </div>
          <Field label="关联板块" hint="填板块名（可选）">
            <Input value={sector} onChange={(e) => setSector(e.target.value)} className="text-[13px]" />
          </Field>
          <Field label="项目简述">
            <Textarea value={description} onChange={(e) => setDescription(e.target.value)} rows={2} className="text-[13px]" />
          </Field>
          <Field label="别名" hint="用顿号/逗号分隔，供 Agent 匹配用">
            <Input value={aliasesText} onChange={(e) => setAliasesText(e.target.value)} placeholder="海洋大学、海洋博物馆" className="text-[13px]" />
          </Field>
          <Field label="地理锚点" hint="用顿号/逗号分隔">
            <Input value={geoText} onChange={(e) => setGeoText(e.target.value)} placeholder="如：XX街道、XX片区" className="text-[13px]" />
          </Field>
          <Field label="主体锚点" hint="用顿号/逗号分隔">
            <Input value={entityText} onChange={(e) => setEntityText(e.target.value)} placeholder="海洋大学、海洋博物馆" className="text-[13px]" />
          </Field>
          <div className="flex justify-end gap-2 pt-2">
            <Button size="sm" variant="outline" onClick={onClose}>取消</Button>
            <Button size="sm" onClick={handleSave} disabled={saving}>{saving ? "保存中…" : "保存"}</Button>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}

// ============================================================
// CSV 导入对话框
// ============================================================

/**
 * CSV 导入（与存量合同页同一形态）：选文件 → 上传 → 结果面板（四个计数 + 逐行错误）。
 *
 * 结果留在对话框里展示，**部分成功本来就是导入的合法结果**（某行失败不影响其余行，
 * 后端不整批回滚），所以四个计数分开展示，失败行逐条给出行号与原因。
 */
function ProjectImportDialog({ open, onOpenChange, onImported, onDownloadTemplate }: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onImported: () => void;
  /** 转调页头的「下载模板」，避免对话框里再持有一份 mutation。 */
  onDownloadTemplate: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<ProjectImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const importMutation = useMutation({
    mutationFn: (csv: File) => monitorApi.importProjects(csv),
    onSuccess: (data) => { setResult(data); setError(null); onImported(); },
    onError: (err) => setError(err instanceof ApiError ? err.detail : "导入失败，请稍后重试"),
  });

  function close() {
    onOpenChange(false);
    setFile(null);
    setResult(null);
    setError(null);
    importMutation.reset();
  }

  return (
    <Dialog open={open} onOpenChange={(next) => (next ? onOpenChange(true) : close())}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>导入项目 CSV</DialogTitle>
          <DialogDescription>
            幂等导入：项目名相同即更新该项目的非空字段，不重复建行；某一行出错只报该行，其余行照常入库。
          </DialogDescription>
        </DialogHeader>

        {result ? (
          <div className="flex flex-col gap-3">
            <div className="grid grid-cols-4 gap-2 text-center">
              <div className="rounded-md border border-emerald-200 bg-emerald-50/60 px-2 py-2">
                <p className="text-lg font-semibold tabular-nums text-emerald-700">{result.created}</p>
                <p className="text-[12px] text-muted-foreground">新建</p>
              </div>
              <div className="rounded-md border border-blue-200 bg-blue-50/60 px-2 py-2">
                <p className="text-lg font-semibold tabular-nums text-blue-700">{result.updated}</p>
                <p className="text-[12px] text-muted-foreground">更新</p>
              </div>
              <div className="rounded-md border bg-muted/40 px-2 py-2">
                <p className="text-lg font-semibold tabular-nums">{result.skipped}</p>
                <p className="text-[12px] text-muted-foreground">跳过</p>
              </div>
              <div
                className={cn(
                  "rounded-md border px-2 py-2",
                  result.failed > 0 ? "border-destructive/30 bg-destructive/5" : "bg-muted/40",
                )}
              >
                <p className={cn("text-lg font-semibold tabular-nums", result.failed > 0 ? "text-destructive" : "")}>
                  {result.failed}
                </p>
                <p className="text-[12px] text-muted-foreground">失败</p>
              </div>
            </div>

            {result.failed > 0 && result.errors.length > 0 ? (
              <div className="flex flex-col gap-1.5 rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2">
                <p className="text-[12.5px] font-medium text-destructive">
                  {result.failed} 行导入失败（其余行已正常入库，未整批回滚）：
                </p>
                <ul className="flex max-h-52 flex-col gap-1 overflow-y-auto text-[12.5px] leading-snug text-destructive/90">
                  {result.errors.map((item, index) => (
                    <li key={index}>
                      第 {item.row} 行{item.name ? `（${item.name}）` : ""}：{item.reason}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            {result.backfilled_events > 0 ? (
              <p className="text-[12.5px] leading-snug text-muted-foreground">
                已按新的项目归属，同步回填 {result.backfilled_events} 条历史事件的板块。
              </p>
            ) : null}
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <Input
              type="file"
              accept=".csv,text/csv"
              aria-label="选择项目 CSV 文件"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
            <p className="text-[12.5px] leading-relaxed text-muted-foreground">
              UTF-8 编码（模板自带 BOM，Excel 直开不乱码）。不确定格式时可先「下载模板」——
              模板与本页同列同序，<span className="text-foreground/85">无需导出全量</span>：只写要新增或修改的行即可，
              项目名相同即更新该项目的非空字段，未提及的项目不受影响。
            </p>
            <ProjectCsvFieldGuide onDownloadTemplate={onDownloadTemplate} />
            {error ? (
              <p role="alert" className="text-[12.5px] leading-snug text-destructive">
                {error}
              </p>
            ) : null}
          </div>
        )}

        <DialogFooter>
          {result ? (
            <Button size="sm" onClick={close}>
              完成
            </Button>
          ) : (
            <>
              <Button variant="outline" size="sm" disabled={importMutation.isPending} onClick={close}>
                取消
              </Button>
              <Button
                size="sm"
                disabled={!file || importMutation.isPending}
                onClick={() => file && importMutation.mutate(file)}
              >
                {importMutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <FileUp className="size-3.5" />}
                开始导入
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * CSV 字段说明（可折叠）。
 *
 * **这是「每列怎么填」的唯一去处** —— CSV 模板刻意保持纯 CSV（要能被 Excel 直接打开、
 * 被脚本直接读），说明文字塞进去会破坏它；而后端的模板接口也不再返回字段说明。
 * 所以这份说明只能挂在这里，改动它前先确认没有别处承载同样信息。
 *
 * 文案由 `@/api/monitor` 导出的列名 / 分隔符 / 阶段标签常量拼成，与后端口径同源。
 */
function ProjectCsvFieldGuide({ onDownloadTemplate }: { onDownloadTemplate: () => void }) {
  return (
    <details className="rounded-md border border-border bg-muted/25 px-3 py-2">
      <summary className="cursor-pointer select-none text-[12.5px] font-medium text-foreground/85">
        字段说明（每列怎么填）
      </summary>
      <div className="mt-2 flex flex-col gap-2 text-[12.5px] leading-relaxed text-muted-foreground">
        <p>
          表头必须包含这 8 列（顺序可不同，但缺列会整批拒绝）：
          <span className="text-foreground/85">{PROJECT_CSV_COLUMNS.join("、")}</span>。
        </p>
        <ul className="flex list-disc flex-col gap-1 pl-4">
          <li>
            <span className="text-foreground/85">项目名</span>：必填，也是更新的业务键 ——
            同名视为同一个项目（只更新其非空字段），不会新建。
          </li>
          <li>
            <span className="text-foreground/85">优先级</span>：A / B / C。
          </li>
          <li>
            <span className="text-foreground/85">板块</span>：必须是已存在的板块名，否则该行失败；留空表示不改动。
          </li>
          <li>
            <span className="text-foreground/85">阶段</span>：填中文 {PROJECT_CSV_STAGE_LABELS.join(" / ")}；留空表示不设置。
          </li>
          <li>
            <span className="text-foreground/85">简述</span>：一句话说明，直接进列表与详情。
          </li>
          <li>
            <span className="text-foreground/85">别名 / 地理锚点 / 主体锚点</span>：多值列，单元格内用
            <span className="text-foreground/85"> {PROJECT_CSV_MULTI_SEPARATOR} </span>
            分隔，如「示例别名甲{PROJECT_CSV_MULTI_SEPARATOR}示例别名乙」。
          </li>
          <li>留空的单元格 = 未提供，更新时不会把已有值清掉。</li>
        </ul>
        <div>
          <Button size="sm" variant="outline" onClick={onDownloadTemplate}>
            <FileDown className="size-3.5" /> 下载模板
          </Button>
        </div>
      </div>
    </details>
  );
}

// ============================================================
// 辅助组件
// ============================================================

function Field({ label, hint, required, children }: { label: string; hint?: string; required?: boolean; children: React.ReactNode }) {
  return (
    <div>
      <label className="mb-1 block text-[12.5px] font-medium text-foreground/85">
        {label}{required ? <span className="text-red-500"> *</span> : null}
      </label>
      {children}
      {hint ? <p className="mt-0.5 text-[11.5px] text-muted-foreground">{hint}</p> : null}
    </div>
  );
}

function StatCell({ label, value, hint, tone = "default" }: { label: string; value: number; hint: string; tone?: "default" | "primary" | "warning" }) {
  const valueTone = tone === "primary" ? "text-primary" : tone === "warning" ? "text-amber-700" : "text-foreground";
  return (
    <div className="rounded-md border border-border bg-background px-3 py-2">
      <div className="text-[12px] text-muted-foreground">{label}</div>
      <div className={`mt-0.5 text-[19px] font-medium leading-tight tabular-nums ${valueTone}`}>{value}</div>
      <div className="mt-0.5 text-[11.5px] leading-snug text-muted-foreground">{hint}</div>
    </div>
  );
}
