import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, CornerDownRight, Route, UserRound } from "lucide-react";
import type { LucideIcon } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import {
  monitorApi,
  readWorkbenchAutoMatch,
  type MonitorEventDetail,
} from "@/api/monitor";
import { sectorApi } from "@/api/sectors";
import { ProjectPriorityBadge } from "@/components/common/badges";
import { Button } from "@/components/ui/button";
import { Select } from "@/components/ui/select";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

/**
 * 事件详情里的「关联项目 / 关联板块」编辑器（人工修正采集匹配结果）。
 *
 * ## 两条来源线索，缺一不可
 *
 * 1. `project_link_source` / `sector_link_source`（后端给）：这条关联是**采集匹配**的
 *    还是**人工动过**的。人改过的必须以主色标出 —— 它和采集结果不一致，
 *    是排查"为什么这条挂在这个项目上"时最该先看到的信息。
 * 2. `raw_data._workbench_auto_match`（入库留痕）：采集侧没给出可用项目时，
 *    工作台自己兜底匹配了一次。没有这条线索，兜底结果会被误当成采集匹配，
 *    排查时锅会算到采集头上（见 `services/event_match.py`）。
 *
 * ## 板块入口为什么会被置灰
 *
 * 板块的真源是**所属项目的板块**（ADR-010 R4），人工直接标注会被后端以 409 拒绝。
 * 所以这里不是"点了才知道不行"，而是在事件已关联项目时直接禁用选择器并说明原因
 * （要直接标注板块，先清除项目关联）。409 仍保留一条兜底处理：本地详情可能是旧的
 * （别人刚给这条事件关联了项目），此时展示后端原话并立即刷新。
 *
 * ## 只动关联，不动正文
 *
 * 事件正文（标题 / 摘要 / 日期 / 来源 / 原始数据）始终只读 —— 事件是采集层产出的
 * 历史证据，工作台这边只开「补关联」这一个口子（m4 §4.6 的数据权属）。
 */
export function EventLinkEditor({ detail }: { detail: MonitorEventDetail }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  /** 选择器的**草稿值**：改完要按「保存」才提交（与上面的关联客户同一手感）。 */
  const [projectDraft, setProjectDraft] = useState("");
  const [sectorDraft, setSectorDraft] = useState("");

  // 与项目池页 / 筛选面板共用同一份缓存，切换视图时不会重复请求
  const projectsQuery = useQuery({
    queryKey: ["monitor", "projects"],
    queryFn: () => monitorApi.projects(),
  });
  const sectorsQuery = useQuery({ queryKey: ["sectors"], queryFn: () => sectorApi.list() });

  // 换事件、或保存后重新取回详情，都把草稿重置成服务端的当前值（不沿用上一条的选择）
  useEffect(() => {
    setProjectDraft(detail.project?.id ?? "");
    setSectorDraft(detail.sector_id === null ? "" : String(detail.sector_id));
  }, [detail.id, detail.project?.id, detail.sector_id]);

  /**
   * 关联变了要不只刷新详情：看板与事件列表的板块/项目筛选口径都跟着变，
   * 只刷详情会出现"详情说归 A 板块、列表还按未归类算"。
   */
  function refresh() {
    queryClient.invalidateQueries({ queryKey: ["monitor", "event", detail.id] });
    queryClient.invalidateQueries({ queryKey: ["monitor"] });
  }

  const projectMutation = useMutation({
    mutationFn: (projectId: string | null) => monitorApi.linkProject(detail.id, projectId),
    onSuccess: (data, projectId) => {
      toast.success(
        projectId === null
          ? "已清除项目关联（随项目继承的板块一并回到未归类）"
          : `已关联项目：${data.project?.name ?? projectId}`,
      );
      refresh();
    },
    onError: (error: unknown) => {
      toast.error(error instanceof ApiError ? error.detail : "关联项目失败，请稍后重试");
    },
  });

  const sectorMutation = useMutation({
    mutationFn: (sectorId: number | null) => monitorApi.linkSector(detail.id, sectorId),
    onSuccess: (data, sectorId) => {
      toast.success(
        sectorId === null ? "已清除板块归属（回到未归类）" : `已标注板块：${data.sector_name ?? sectorId}`,
      );
      refresh();
    },
    onError: (error: unknown) => {
      // 409：事件已关联项目，板块由项目继承。正常路径上入口已置灰，
      // 走到这里说明本地的详情是旧的 —— 展示后端原话并立即重新拉一次。
      if (error instanceof ApiError && error.status === 409) {
        toast.info(error.detail);
        refresh();
        return;
      }
      toast.error(error instanceof ApiError ? error.detail : "标注板块失败，请稍后重试");
    },
  });

  const projectItems = projectsQuery.data?.items ?? [];
  const sectorItems = sectorsQuery.data ?? [];
  const linkedProject = detail.project;
  const linkedProjectId = linkedProject?.id ?? null;

  const projectDraftValue = projectDraft === "" ? null : projectDraft;
  const projectChanged = projectDraftValue !== linkedProjectId;

  /** 板块的真源是项目：有关联项目时板块只能继承，不给人工入口。 */
  const sectorEditable = linkedProjectId === null;
  const linkedSectorId = detail.sector_id;
  const sectorDraftValue = sectorDraft === "" ? null : Number(sectorDraft);
  const sectorChanged = sectorDraftValue !== linkedSectorId;
  /** 关联的项目若不在池内（如被整池恢复替换掉），同样补一条，否则选择器会显示成空。 */
  const linkedProjectMissing =
    linkedProject !== null && !projectItems.some((project) => project.id === linkedProject.id);

  const autoMatch = readWorkbenchAutoMatch(detail.raw_data);
  const autoMatchProjectId = autoMatch?.project_id ?? null;
  const autoMatchIsCurrent = autoMatchProjectId !== null && autoMatchProjectId === linkedProjectId;

  return (
    <div className="flex flex-col gap-2">
      {/* ---------- 关联项目 ---------- */}
      <div className="rounded-md border border-border px-3 py-2">
        <div className="mb-1.5 flex flex-wrap items-center gap-2">
          <span className="text-[12.5px] font-medium text-foreground/85">关联项目</span>
          {/* 优先级原先在 FieldGrid 里跟着项目名一起显示，改成就地编辑后搬到这里 */}
          {linkedProject ? <ProjectPriorityBadge priority={linkedProject.priority} /> : null}
          {linkedProjectId === null ? null : detail.project_link_source === "manual" ? (
            <SourceChip tone="human" icon={UserRound} title="人工关联的（不是采集匹配的结果），改动已写入审计日志">
              人工关联
            </SourceChip>
          ) : autoMatchIsCurrent ? (
            <SourceChip
              tone="system"
              icon={Bot}
              title="采集侧未给出项目，由工作台入库时按项目锚点兜底匹配（只补空，不覆盖采集侧结果）"
            >
              工作台兜底匹配
            </SourceChip>
          ) : (
            <SourceChip tone="system" icon={Route} title="采集侧匹配到的项目">
              采集匹配
            </SourceChip>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* 宽度落在包装层上：`Select` 自身是 `w-full`，直接给它加宽度类会让外层
              （无确定宽度的 flex 子项）按最长选项撑开，窄屏下容易顶出抽屉。 */}
          <div className="w-full sm:w-[260px]">
            <Select
              className="w-full"
              aria-label="关联项目"
              value={projectDraft}
              onChange={(event) => setProjectDraft(event.target.value)}
            >
              <option value="">未关联（清除）</option>
              {linkedProjectMissing && linkedProject ? (
                // 关联的项目不在池内（整池恢复替换、或池子尚未加载完）：补一条选项，
                // 否则选择器会显示成「未关联」—— 与事实不符比缺选项更糟。
                <option value={linkedProject.id}>
                  {linkedProject.name}
                  {projectsQuery.isLoading ? "" : "（不在当前项目池清单里）"}
                </option>
              ) : null}
              {/* 按板块分组，与项目池页的板块顺序一致（未归类在最后） */}
              {(projectsQuery.data?.sectors ?? []).map((group) => {
                const groupProjects = projectItems.filter(
                  (project) => project.sector_id === group.sector_id,
                );
                if (groupProjects.length === 0) return null;
                return (
                  <optgroup
                    key={String(group.sector_id)}
                    label={group.sector_id === null ? "未归类" : group.sector_name}
                  >
                    {groupProjects.map((project) => (
                      <option key={project.id} value={project.id}>
                        {project.name}
                        {project.is_active ? "" : "（已停用）"}
                      </option>
                    ))}
                  </optgroup>
                );
              })}
            </Select>
          </div>
          <Button
            size="sm"
            disabled={!projectChanged || projectMutation.isPending}
            onClick={() => projectMutation.mutate(projectDraftValue)}
          >
            {projectMutation.isPending ? "保存中…" : "保存项目"}
          </Button>
          {linkedProject ? (
            <Link
              to={`/monitor?project_id=${encodeURIComponent(linkedProject.id)}`}
              className="text-[12.5px] text-primary underline-offset-2 hover:underline"
            >
              按该项目筛事件
            </Link>
          ) : null}
        </div>

        {/* 兜底匹配留痕：说明这条不是采集侧匹配的（且人工可能已经改过它） */}
        {autoMatch ? (
          <p
            className="mt-1.5 flex items-start gap-1.5 text-[12px] leading-snug text-muted-foreground"
            title={autoMatch.matched_by ? `命中依据：${autoMatch.matched_by}` : undefined}
          >
            <Bot className="mt-0.5 size-3.5 shrink-0" />
            <span>
              采集侧没给出可用项目，这条由工作台入库时自动兜底匹配
              {autoMatch.score !== null ? `（得分 ${autoMatch.score}）` : ""}
              {autoMatchIsCurrent ? null : "；当前关联与那次兜底结果不同，此处只记录入库时的情况"}
              。
            </span>
          </p>
        ) : linkedProjectId !== null ? (
          <p className="mt-1.5 text-[12px] text-muted-foreground">
            清除项目关联（选「未关联」再保存）会连板块一起清掉：板块由项目继承，项目没了就回到「未归类」。
          </p>
        ) : (
          <p className="mt-1.5 text-[12px] text-muted-foreground">
            未命中项目池 —— 采集侧没有匹配到，也没有兜底匹配的留痕。人工关联后，板块随之继承。
          </p>
        )}
      </div>

      {/* ---------- 关联板块 ---------- */}
      <div className="rounded-md border border-border px-3 py-2">
        <div className="mb-1.5 flex flex-wrap items-center gap-2">
          <span className="text-[12.5px] font-medium text-foreground/85">关联板块</span>
          {detail.sector_id === null ? null : detail.sector_link_source === "manual" ? (
            <SourceChip tone="human" icon={UserRound} title="人工直接标注的板块，改动已写入审计日志">
              人工标注
            </SourceChip>
          ) : linkedProjectId !== null ? (
            <SourceChip
              tone="system"
              icon={CornerDownRight}
              title="板块随所属项目继承（ADR-010）—— 改项目的板块，这里会跟着变"
            >
              随项目继承
            </SourceChip>
          ) : (
            // 既没有项目、又不是人工标注：只可能是历史数据里由采集侧直接带入的板块
            <SourceChip
              tone="system"
              icon={Route}
              title="既不是人工标注，当前也没有可供继承的项目 —— 采集侧写入时带入的历史值"
            >
              采集带入
            </SourceChip>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="w-full sm:w-[220px]">
            <Select
              className="w-full"
              aria-label="关联板块"
              value={sectorDraft}
              disabled={!sectorEditable || sectorsQuery.isLoading}
              onChange={(event) => setSectorDraft(event.target.value)}
            >
              <option value="">未归类（清除）</option>
              {/* 事件当前指向的板块可能已停用、已不在启用清单里 —— 补一条选项，
                  否则选择器会显示成另一个板块（显示与事实不符比缺选项更糟）。 */}
              {linkedSectorId !== null && !sectorItems.some((s) => s.id === linkedSectorId) ? (
                <option value={String(linkedSectorId)}>
                  {detail.sector_name ?? `板块 #${linkedSectorId}`}
                  {sectorsQuery.isLoading ? "" : "（不在启用清单里）"}
                </option>
              ) : null}
              {sectorItems.map((sector) => (
                <option key={sector.id} value={String(sector.id)}>
                  {sector.name}
                </option>
              ))}
            </Select>
          </div>
          <Button
            size="sm"
            disabled={!sectorEditable || !sectorChanged || sectorMutation.isPending}
            onClick={() => sectorMutation.mutate(sectorDraftValue)}
          >
            {sectorMutation.isPending ? "保存中…" : "保存板块"}
          </Button>
        </div>

        {sectorEditable ? (
          <p className="mt-1.5 text-[12px] text-muted-foreground">
            人工标注只影响这条事件（不会改动项目池）。事件一旦关联项目，板块就改由项目继承。
          </p>
        ) : (
          <p className="mt-1.5 text-[12px] leading-snug text-muted-foreground">
            板块由所属项目「{linkedProject?.name}」继承，此处不可直接标注 ——
            要单独给这条事件指定板块，请先在上方清除项目关联。
          </p>
        )}
      </div>
    </div>
  );
}

/**
 * 「这个关联是谁定的」的轻量标注。
 *
 * 两种色调：**人工动过的**用主色（它与采集结果不一致，是排查时最该先看到的信息）；
 * **机器定的**（采集匹配 / 工作台兜底 / 随项目继承）用中性色 —— 它们不需要人做任何事，
 * 抢注意力反而是噪声。
 */
function SourceChip({
  tone,
  icon: Icon,
  title,
  children,
}: {
  tone: "system" | "human";
  icon: LucideIcon;
  title?: string;
  children: React.ReactNode;
}) {
  return (
    <span
      title={title}
      className={cn(
        "inline-flex items-center gap-1 rounded-sm border px-1.5 py-0.5 text-[11px] leading-none",
        tone === "human"
          ? "border-primary/30 bg-primary/5 text-primary"
          : "border-border bg-muted text-muted-foreground",
      )}
    >
      <Icon className="size-3" />
      {children}
    </span>
  );
}
