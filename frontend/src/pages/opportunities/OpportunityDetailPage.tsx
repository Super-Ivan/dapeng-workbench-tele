import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  CalendarClock,
  CheckCheck,
  Pencil,
  RefreshCw,
  Trash2,
  UserRound,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { opportunityApi, type OpportunityDetail, type StageLog } from "@/api/opportunities";
import { AmountCell, OpportunityStageBadge, SourceKindBadge } from "@/components/common/badges";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { StageChangeDialog } from "@/components/opportunities/StageChangeDialog";
import { StageProgressBar } from "@/components/opportunities/StageProgressBar";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useToast } from "@/components/ui/toast";
import { useStageChangeFlow } from "@/features/opportunities/useStageChangeFlow";
import { ApiError } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 「误建可删」窗口，与后端 `DELETABLE_WINDOW_HOURS` 一致。 */
const DELETABLE_WINDOW_HOURS = 24;

/**
 * 商机详情。
 *
 * ## 页面上的四件事，按用户实际会做的顺序排
 *
 * 1. **阶段进度条**（顶部，最显眼）：6 格横向排列，点哪格就是请求流转到哪格。
 *    回退、丢单、推进至签约的二次确认由 `useStageChangeFlow` 统一裁决 ——
 *    同一份规则也管着看板拖拽与卡片按钮，三条路径不会各说各话。
 * 2. **下一步行动**：这是本模块的**核心目标**（PRD §1.2「全部在途商机 100% 有明确的
 *    下一步行动与日期」）。因此它比基本信息区更靠前，且「标记完成」就地可达。
 * 3. **基本信息**：关联客户、双金额、预计签约、负责人、来源走访。
 * 4. **阶段变更时间线**：复盘用。`from_stage` 为空的那条是「创建商机」，不是一次流转。
 */
export function OpportunityDetailPage() {
  const params = useParams<{ id: string }>();
  const opportunityId = Number(params.id);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [deleteOpen, setDeleteOpen] = useState(false);

  const detailQuery = useQuery({
    queryKey: ["opportunity", opportunityId],
    queryFn: () => opportunityApi.detail(opportunityId),
    enabled: Number.isFinite(opportunityId),
  });

  const opportunity = detailQuery.data;
  const flow = useStageChangeFlow();

  const markDoneMutation = useMutation({
    mutationFn: () => opportunityApi.markNextActionDone(opportunityId),
    onSuccess: () => {
      toast.success("已标记完成，请补充新的下一步行动");
      invalidate();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "操作失败，请重试"),
  });

  const deleteMutation = useMutation({
    mutationFn: () => opportunityApi.remove(opportunityId),
    onSuccess: () => {
      toast.success("商机已删除");
      void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void queryClient.invalidateQueries({ queryKey: ["opportunity-badge"] });
      void queryClient.invalidateQueries({ queryKey: ["customer"] });
      void navigate("/opportunities");
    },
    onError: (err) => {
      // 403 的文案本身就是解释（「请变更为丢单和归档或交付实施」），原样透出
      toast.error(err instanceof ApiError ? err.detail : "删除失败，请重试");
      setDeleteOpen(false);
    },
  });

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: ["opportunity", opportunityId] });
    void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    void queryClient.invalidateQueries({ queryKey: ["opportunity-badge"] });
    void queryClient.invalidateQueries({ queryKey: ["customer"] });
  }

  if (detailQuery.isLoading) {
    return (
      <div className="flex flex-col gap-3">
        <Skeleton className="h-10 w-72" />
        <Skeleton className="h-14" />
        <Skeleton className="h-52" />
        <Skeleton className="h-40" />
      </div>
    );
  }

  if (detailQuery.isError || !opportunity) {
    return (
      <StateBlock
        tone="danger"
        icon={AlertTriangle}
        title="商机加载失败"
        description={detailQuery.error instanceof ApiError ? detailQuery.error.detail : "请稍后重试。"}
        action={
          <>
            <Button variant="outline" size="sm" onClick={() => void detailQuery.refetch()}>
              <RefreshCw className="size-3.5" />
              重试
            </Button>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/opportunities">返回看板</Link>
            </Button>
          </>
        }
      />
    );
  }

  const deletable = isDeletable(opportunity);

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={opportunity.title}
        subtitle={
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <OpportunityStageBadge stage={opportunity.stage} />
            <span>·</span>
            <span>
              阶段变更于 {formatDateTime(opportunity.stage_changed_at)}
              {opportunity.is_stalled ? (
                <span className="ml-1 text-muted-foreground">（停滞 {opportunity.stalled_days} 天）</span>
              ) : null}
            </span>
            {opportunity.amount_pending ? (
              <>
                <span>·</span>
                <span className="text-amber-700">实际金额待补</span>
              </>
            ) : null}
          </span>
        }
        actions={
          <>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/opportunities">
                <ArrowLeft className="size-3.5" />
                返回
              </Link>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <Link to={`/opportunities/${opportunity.id}/edit`}>
                <Pencil className="size-3.5" />
                编辑
              </Link>
            </Button>
            {/*
              删除按钮只对「误建」显示。判据与后端完全一致（24h 内 + 无真实阶段变更），
              但**裁决权仍在后端** —— 前端先判一次只是不让用户点进一个注定 403 的操作。
            */}
            {deletable ? (
              <Button
                variant="ghost"
                size="icon"
                className="size-8 text-destructive hover:bg-destructive/10"
                title="删除（仅限误建）"
                onClick={() => setDeleteOpen(true)}
              >
                <Trash2 className="size-3.5" />
              </Button>
            ) : null}
          </>
        }
      />

      {opportunity.action_overdue_days !== null ? (
        <p className="flex items-center gap-1.5 rounded-md border border-destructive/25 bg-destructive/8 px-3 py-2 text-[12.5px] text-destructive">
          <AlertTriangle className="size-3.5 shrink-0" />
          下一步行动已超期 {opportunity.action_overdue_days} 天（{formatDate(opportunity.next_action_date)}）
        </p>
      ) : opportunity.action_is_today ? (
        <p className="flex items-center gap-1.5 rounded-md border border-orange-200 bg-orange-50/60 px-3 py-2 text-[12.5px] text-orange-700">
          <CalendarClock className="size-3.5 shrink-0" />
          今天到期：{opportunity.next_action ?? "（未填写行动描述）"}
        </p>
      ) : null}

      {/* ---------- 阶段进度条 ---------- */}
      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>阶段</CardTitle>
          <span className="text-[12px] text-muted-foreground">点击任意阶段即流转；回退需填备注</span>
        </CardHeader>
        <CardContent>
          <StageProgressBar
            currentStage={opportunity.stage}
            disabled={flow.isChanging}
            onSelect={(stage) => flow.requestStageChange(opportunity, stage)}
          />
        </CardContent>
      </Card>

      {/* ---------- 下一步行动（本模块的核心目标） ---------- */}
      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>下一步行动</CardTitle>
          {opportunity.next_action_date ? (
            <span
              className={cn(
                "text-[12px]",
                opportunity.action_overdue_days !== null
                  ? "font-medium text-destructive"
                  : opportunity.action_is_today
                    ? "font-medium text-orange-700"
                    : "text-muted-foreground",
              )}
            >
              截止 {formatDate(opportunity.next_action_date)}
            </span>
          ) : null}
          <div className="ml-auto flex items-center gap-1.5">
            {opportunity.next_action || opportunity.next_action_date ? (
              <Button
                variant="outline"
                size="sm"
                disabled={markDoneMutation.isPending}
                onClick={() => markDoneMutation.mutate()}
              >
                <CheckCheck className="size-3.5" />
                标记完成
              </Button>
            ) : null}
            <Button variant="ghost" size="sm" asChild>
              <Link to={`/opportunities/${opportunity.id}/edit`}>
                <Pencil className="size-3.5" />
                编辑
              </Link>
            </Button>
          </div>
        </CardHeader>
        <CardContent>
          {opportunity.next_action || opportunity.next_action_date ? (
            <div className="flex flex-col gap-1">
              <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-foreground/90">
                {opportunity.next_action || <span className="text-muted-foreground">（未填写行动描述）</span>}
              </p>
              <p className="text-[12px] text-muted-foreground">
                标记完成后行动与日期会被清空，阶段不变 —— 请记得补充新的下一步。
              </p>
            </div>
          ) : (
            <p className="rounded-md border border-dashed border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
              尚未设定下一步行动。在途商机应有明确的下一步与日期，点「编辑」补上。
            </p>
          )}
        </CardContent>
      </Card>

      {/* ---------- 基本信息 ---------- */}
      <Card>
        <CardHeader>
          <CardTitle>基本信息</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <Field label="关联客户">
            {opportunity.customer_deleted ? (
              <span className="text-muted-foreground">
                {opportunity.customer_name ?? "关联客户"}（已删除）
              </span>
            ) : (
              <Link
                to={`/customers/${opportunity.customer_id}`}
                className="text-primary underline-offset-2 hover:underline"
              >
                {opportunity.customer_name ?? "查看客户"}
              </Link>
            )}
          </Field>

          {/*
            D109：有 `project_name` 才显示「所属项目」并链接到项目池对应项；
            未关联（null）时**整个字段不渲染** —— 不占位、不写「无」、不编造。
          */}
          {opportunity.project_name ? (
            <Field label="所属项目">
              <Link
                to={`/monitor/projects?project=${encodeURIComponent(opportunity.project_id ?? "")}`}
                className="text-primary underline-offset-2 hover:underline"
              >
                {opportunity.project_name}
              </Link>
            </Field>
          ) : null}

          <Field label="预计金额">
            <AmountCell value={opportunity.est_amount} />
          </Field>

          <Field label="实际金额">
            {opportunity.amount_pending ? (
              <span className="text-amber-700" title="阶段为「签约录单」但实际金额为空">
                待补
              </span>
            ) : (
              <AmountCell value={opportunity.actual_amount} />
            )}
          </Field>

          <Field label="预计签约日期">{formatDate(opportunity.est_close_date)}</Field>

          <Field label="负责客户经理">
            <span className="inline-flex items-center gap-1">
              <UserRound className="size-3 text-muted-foreground" />
              {opportunity.owner_manager_name ?? "未分配"}
            </span>
          </Field>

          {/*
            来源：**唯一说法**（设计稿 §3.4）。徽章由后端派生（事件 > 走访 > 项目 > 手动），
            可跳转时点击回到最初的信号 / 走访 / 项目；来源被清理时标注「来源已归档」且不可点。
            原来这里只有「来源走访」一项，无走访时写「人工录入」—— 对一条来自信号或项目的
            商机，那句话是错的，所以改成派生徽章，不再由前端自行判断。
          */}
          <Field label="来源">
            <SourceKindBadge
              kind={opportunity.source_kind}
              label={opportunity.source_kind_label}
              link={opportunity.source_link}
              available={opportunity.source_available}
            />
          </Field>

          {/*
            走访作为**次级信息**保留：当来源徽章已经被事件占用（优先级 1/2），
            详情页仍应看得到「它同时也来自某次走访」，否则这段关系就查不到了。
            没有走访关联时整块不渲染（不写「人工录入」——那是与徽章重复的第二套说法）。
          */}
          {opportunity.source_visit_id !== null ? (
            <Field label="来源走访">
              {opportunity.source_visit_exists ? (
                <Link
                  to={`/visits/${opportunity.source_visit_id}`}
                  className="text-primary underline-offset-2 hover:underline"
                >
                  {formatDate(opportunity.source_visit_date)} 的走访
                </Link>
              ) : (
                // 走访是硬删除且来源字段是弱引用（不加 FK）—— 查不到即判定「已删除」
                <span className="text-muted-foreground">走访记录已删除</span>
              )}
            </Field>
          ) : null}

          <Field label="创建时间">{formatDateTime(opportunity.created_at)}</Field>
          <Field label="最近更新">{formatDateTime(opportunity.updated_at)}</Field>
        </CardContent>
      </Card>

      {/* ---------- 阶段变更记录 ---------- */}
      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>阶段变更记录</CardTitle>
          <span className="text-[12px] text-muted-foreground">{opportunity.stage_logs.length} 条</span>
        </CardHeader>
        <CardContent>
          {opportunity.stage_logs.length === 0 ? (
            <p className="text-[12.5px] text-muted-foreground">暂无记录。</p>
          ) : (
            <ol className="flex flex-col gap-2.5">
              {opportunity.stage_logs.map((log, index) => (
                <StageLogRow key={log.id} log={log} isLatest={index === 0} />
              ))}
            </ol>
          )}
        </CardContent>
      </Card>

      <StageChangeDialog {...flow.dialogProps} />

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        tone="destructive"
        title="删除商机"
        description={`即将删除「${opportunity.title}」。仅创建 24 小时内、且从未变更过阶段的商机可以删除；若该商机已有跟进痕迹，后端会拒绝并提示改用「丢单和归档」或「交付实施」。`}
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => deleteMutation.mutate()}
      />
    </div>
  );
}

/**
 * 是否属于「误建」——判据与后端 `services/opportunity.py::delete_opportunity` 一致：
 * 创建后 24 小时内 **且** 没有任何**真实**阶段变更。
 *
 * 「真实变更」的判据是 `from_stage IS NOT NULL`：创建时会写入一条 `from_stage=NULL`
 * 的首记录，那**不算**一次变更。用「日志条数 = 1」来判断是错的 —— 一旦将来
 * 记录里混入别的类型就会失效。
 */
function isDeletable(opportunity: OpportunityDetail): boolean {
  if (!opportunity.created_at) return false;
  const created = new Date(opportunity.created_at.replace(" ", "T"));
  if (Number.isNaN(created.getTime())) return false;
  const ageHours = (Date.now() - created.getTime()) / 3_600_000;
  if (ageHours > DELETABLE_WINDOW_HOURS) return false;
  return !opportunity.stage_logs.some((log) => log.from_stage !== null);
}

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <p className="text-[12px] text-muted-foreground">{label}</p>
      <p className="mt-0.5 text-[13px]">{children}</p>
    </div>
  );
}

/**
 * 时间线上的一行。
 *
 * `from_stage` 为空的是**创建记录**，不是一次流转 —— 显示成「创建商机」，
 * 否则时间线第一行会出现「— → 线索」这种不成立的箭头。
 */
function StageLogRow({ log, isLatest }: { log: StageLog; isLatest: boolean }) {
  const isCreation = log.from_stage === null;

  return (
    <li className="flex gap-2.5">
      {/* 左侧时间轴：最新一条实心，其余空心 */}
      <div className="flex flex-col items-center pt-1">
        <span
          className={cn(
            "size-2 shrink-0 rounded-full",
            isLatest ? "bg-primary" : "border border-border bg-background",
          )}
        />
        <span className="mt-1 w-px flex-1 bg-border" />
      </div>

      <div className="min-w-0 flex-1 pb-1">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[12.5px]">
          <span className="tabular-nums text-muted-foreground">{formatDateTime(log.changed_at)}</span>
          <span className="text-muted-foreground">·</span>
          <span className="text-foreground/80">{log.actor}</span>
        </div>

        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[13px]">
          {isCreation ? (
            <>
              <span className="text-muted-foreground">创建商机</span>
              <ArrowRight className="size-3 text-muted-foreground" />
              <OpportunityStageBadge stage={log.to_stage} />
            </>
          ) : (
            <>
              <OpportunityStageBadge stage={log.from_stage as string} />
              <ArrowRight className="size-3 text-muted-foreground" />
              <OpportunityStageBadge stage={log.to_stage} />
            </>
          )}
        </div>

        {log.note ? (
          <p className="mt-1 whitespace-pre-wrap rounded-md bg-muted/45 px-2 py-1.5 text-[12.5px] leading-relaxed text-foreground/85">
            {log.note}
          </p>
        ) : null}
      </div>
    </li>
  );
}
