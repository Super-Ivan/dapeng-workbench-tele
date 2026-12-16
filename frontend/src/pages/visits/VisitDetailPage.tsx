import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCheck,
  Clock,
  Pencil,
  Plus,
  RefreshCw,
  Target,
  Trash2,
  UserRound,
} from "lucide-react";
import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { followUpApi, visitApi, type FollowUp } from "@/api/visits";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { FollowUpStatusBadge, PriorityBadge, isTerminalStatus } from "@/components/common/badges";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { dueOffsetText, formatDate, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 走访详情。
 *
 * 事项办结直接在这里做 —— 用户看完走访记录后紧接着的判断往往是「这条待办已经完成了」，
 * 让他再跳去跟进事项页操作一次是多余的。状态流转走 `PUT /follow-ups/{id}/status`，
 * 进入终止态后该事项自动退出提醒范围。
 */
export function VisitDetailPage() {
  const params = useParams<{ id: string }>();
  const visitId = Number(params.id);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [deleteOpen, setDeleteOpen] = useState(false);
  const [alsoDeleteFollowUps, setAlsoDeleteFollowUps] = useState(false);

  const visitQuery = useQuery({
    queryKey: ["visit", visitId],
    queryFn: () => visitApi.detail(visitId),
    enabled: Number.isFinite(visitId),
  });

  const visit = visitQuery.data;

  const statusMutation = useMutation({
    mutationFn: ({ id, status }: { id: number; status: "completed" | "in_progress" | "pending" }) =>
      followUpApi.changeStatus(id, status),
    onSuccess: (item) => {
      toast.success(`「${item.content}」已更新为 ${statusText(item.status)}`);
      void queryClient.invalidateQueries({ queryKey: ["visit", visitId] });
      void queryClient.invalidateQueries({ queryKey: ["visits"] });
      void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      void queryClient.invalidateQueries({ queryKey: ["customer"] });
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "操作失败，请重试"),
  });

  const deleteMutation = useMutation({
    mutationFn: () => visitApi.remove(visitId, alsoDeleteFollowUps),
    onSuccess: () => {
      toast.success(alsoDeleteFollowUps ? "走访及其跟进事项已删除" : "走访已删除，其下跟进事项已保留为独立事项");
      void queryClient.invalidateQueries({ queryKey: ["visits"] });
      void queryClient.invalidateQueries({ queryKey: ["customer"] });
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      void navigate("/visits");
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "删除失败，请重试");
      setDeleteOpen(false);
    },
  });

  if (visitQuery.isLoading) {
    return (
      <div className="flex flex-col gap-3">
        <Skeleton className="h-10 w-64" />
        <Skeleton className="h-52" />
        <Skeleton className="h-40" />
      </div>
    );
  }

  if (visitQuery.isError || !visit) {
    return (
      <StateBlock
        tone="danger"
        icon={AlertTriangle}
        title="走访记录加载失败"
        description={visitQuery.error instanceof ApiError ? visitQuery.error.detail : "请稍后重试。"}
        action={
          <>
            <Button variant="outline" size="sm" onClick={() => void visitQuery.refetch()}>
              <RefreshCw className="size-3.5" />
              重试
            </Button>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/visits">返回列表</Link>
            </Button>
          </>
        }
      />
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={`${formatDate(visit.visit_date)} 走访 · ${visit.customer_name ?? "（客户已删除）"}`}
        subtitle={
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span className="inline-flex items-center gap-1">
              <UserRound className="size-3" />
              负责人 {visit.owner_manager_name ?? "未分配"}
            </span>
            <span>·</span>
            <span>录入于 {formatDateTime(visit.created_at)}</span>
            {visit.follow_up_count > 0 ? (
              <>
                <span>·</span>
                <span>关联 {visit.follow_up_count} 条跟进事项</span>
              </>
            ) : null}
          </span>
        }
        actions={
          <>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/visits">
                <ArrowLeft className="size-3.5" />
                返回
              </Link>
            </Button>
            {/*
              由此走访创建商机（PRD §4.1）。客户会被锁定为该走访的客户 ——
              允许改客户会让 source_visit_id 指向别家客户的走访。
            */}
            <Button variant="outline" size="sm" asChild>
              <Link to={`/opportunities/create?from_visit=${visit.id}`}>
                <Target className="size-3.5" />
                创建商机
              </Link>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <Link to={`/visits/${visit.id}/edit`}>
                <Pencil className="size-3.5" />
                编辑
              </Link>
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="size-8 text-destructive hover:bg-destructive/10"
              title="删除走访"
              onClick={() => {
                setAlsoDeleteFollowUps(false);
                setDeleteOpen(true);
              }}
            >
              <Trash2 className="size-3.5" />
            </Button>
          </>
        }
      />

      <Card>
        <CardHeader>
          <CardTitle>参与人员与结论</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="grid gap-2 sm:grid-cols-2">
            <div>
              <p className="text-[12px] text-muted-foreground">我方参与人员</p>
              <p className="text-[13px]">{visit.our_participants.join("、") || "—"}</p>
            </div>
            <div>
              <p className="text-[12px] text-muted-foreground">对方参与人员</p>
              <p className="text-[13px]">{visit.their_participants?.join("、") || "—"}</p>
            </div>
          </div>

          <div>
            <p className="mb-1 text-[12px] text-muted-foreground">沟通内容摘要</p>
            <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-foreground/90">
              {visit.summary}
            </p>
          </div>

          {visit.key_conclusions ? (
            <div className="rounded-md border border-primary/20 bg-secondary/40 px-3 py-2">
              <p className="mb-1 text-[12px] font-medium text-secondary-foreground">关键结论</p>
              <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-secondary-foreground">
                {visit.key_conclusions}
              </p>
            </div>
          ) : null}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>关联跟进事项</CardTitle>
          <span className="text-[12px] text-muted-foreground">
            至 {formatDate(visit.visit_date)} 为止可办理的事务
          </span>
          <Button variant="ghost" size="sm" className="ml-auto" asChild>
            <Link to={`/follow-ups/create?customer_id=${visit.customer_id}`}>
              <Plus className="size-3.5" />
              新增事项
            </Link>
          </Button>
        </CardHeader>
        <CardContent>
          {visit.follow_ups.length === 0 ? (
            <p className="rounded-md border border-dashed border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
              本条走访没有关联的跟进事项。若走访产生了待办，可点右上角新增。
            </p>
          ) : (
            <ul className="flex flex-col gap-1.5">
              {visit.follow_ups.map((item) => (
                <FollowUpRow
                  key={item.id}
                  item={item}
                  pending={statusMutation.isPending && statusMutation.variables?.id === item.id}
                  onComplete={() => statusMutation.mutate({ id: item.id, status: "completed" })}
                  onReopen={() => statusMutation.mutate({ id: item.id, status: "in_progress" })}
                />
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={(open) => {
          setDeleteOpen(open);
          if (!open) setAlsoDeleteFollowUps(false);
        }}
        tone="destructive"
        title="删除走访记录"
        description={`即将删除 ${formatDate(visit.visit_date)} 对「${visit.customer_name ?? "该客户"}」的走访记录。删除后该客户的最近走访日期会按剩余记录重算。`}
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => deleteMutation.mutate()}
      >
        {visit.follow_up_count > 0 ? (
          <label className="flex cursor-pointer items-start gap-2 rounded-md border border-border bg-muted/35 px-3 py-2">
            <input
              type="checkbox"
              className="mt-0.5 size-3.5 accent-[var(--destructive)]"
              checked={alsoDeleteFollowUps}
              onChange={(event) => setAlsoDeleteFollowUps(event.target.checked)}
            />
            <span className="text-[13px] leading-snug">
              一并删除其下 <span className="font-medium">{visit.follow_up_count}</span> 条跟进事项
              <span className="mt-0.5 block text-[12px] text-muted-foreground">
                不勾选（默认）时这些事项会保留为独立事项，仍会照常提醒。
              </span>
            </span>
          </label>
        ) : null}
      </ConfirmDialog>
    </div>
  );
}

function FollowUpRow({
  item,
  pending,
  onComplete,
  onReopen,
}: {
  item: FollowUp;
  pending: boolean;
  onComplete: () => void;
  onReopen: () => void;
}) {
  const terminal = isTerminalStatus(item.status);
  const overdue = !terminal && item.days_remaining !== null && item.days_remaining < 0;

  return (
    <li
      className={cn(
        "flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-md border px-3 py-2",
        overdue ? "border-destructive/25 bg-destructive/4" : "border-border bg-card",
      )}
    >
      <FollowUpStatusBadge status={item.status} />
      <PriorityBadge priority={item.priority} />

      <span className={cn("min-w-0 flex-1 truncate text-[13px]", terminal ? "text-muted-foreground" : "")}>
        {item.content}
      </span>

      <span className="shrink-0 text-[12px] text-muted-foreground">
        截止 {formatDate(item.due_date)}
        {item.days_remaining !== null ? (
          <span className={cn("ml-1", overdue ? "font-medium text-destructive" : "")}>
            {dueOffsetText(item.days_remaining)}
          </span>
        ) : null}
      </span>

      {item.status_note ? (
        <Badge variant="outline" className="border-border bg-muted text-muted-foreground" title={item.status_note}>
          <Clock className="size-3" />
          有备注
        </Badge>
      ) : null}

      <Button variant="ghost" size="sm" className="h-7 px-2 text-[12px]" asChild>
        <Link to={`/follow-ups/${item.id}/edit`}>
          <Pencil className="size-3" />
          编辑
        </Link>
      </Button>

      {terminal ? (
        <Button variant="outline" size="sm" className="h-7 px-2 text-[12px]" disabled={pending} onClick={onReopen}>
          重新打开
        </Button>
      ) : (
        <Button variant="outline" size="sm" className="h-7 px-2 text-[12px]" disabled={pending} onClick={onComplete}>
          <CheckCheck className="size-3" />
          办结
        </Button>
      )}
    </li>
  );
}

function statusText(status: string): string {
  return { pending: "待跟进", in_progress: "进行中", completed: "已完成", closed: "已关闭" }[status] ?? status;
}
