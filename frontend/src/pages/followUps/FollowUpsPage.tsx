import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCheck, ListChecks, Loader2, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { orgApi } from "@/api/org";
import {
  followUpApi,
  type FollowUp,
  type FollowUpListParams,
  type FollowUpStatus,
  type Priority,
} from "@/api/visits";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { MultiSelect } from "@/components/common/MultiSelect";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import { FollowUpStatusBadge, PriorityBadge, isTerminalStatus } from "@/components/common/badges";
import { OutreachViewTabs } from "@/components/outreach/OutreachViewTabs";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { FOLLOW_UP_STATUS_LABEL, PRIORITY_LABEL, dueOffsetText, formatDate } from "@/lib/format";
import { useDebounced } from "@/lib/hooks";
import { cn } from "@/lib/utils";

const STATUS_OPTIONS = Object.entries(FOLLOW_UP_STATUS_LABEL).map(([value, label]) => ({
  value: value as FollowUpStatus,
  label,
}));

const PRIORITY_OPTIONS = Object.entries(PRIORITY_LABEL).map(([value, label]) => ({
  value: value as Priority,
  label,
}));

/**
 * 跟进事项列表 —— 「走访跟进」合并模块的**默认视图**。
 *
 * 合并后它与「走访记录」「今日待跟进」共用一个模块外壳（`OutreachViewTabs`）。
 * 默认落在这里（而非走访记录）：跟进是「今天要动」的清单，进模块第一眼应看到待办；
 * 走访记录是来源台账，需要回看时切过去即可。
 *
 * 默认只显示**活跃**事项（待跟进 + 进行中）—— 已完成/已关闭的历史事项占比会越来越大，
 * 默认混在一起会让列表迅速失去可读性。想回看历史时把状态筛选切到「已完成」即可。
 *
 * 批量办结的结果会如实报出「成功 N 条，跳过 M 条」：选中项里混有已完成的是常态
 * （比如刚从首页带过来一批），静默吞掉跳过数会让用户以为程序漏了。
 */
export function FollowUpsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState("");
  const [statuses, setStatuses] = useState<FollowUpStatus[]>(["pending", "in_progress"]);
  const [priorities, setPriorities] = useState<Priority[]>([]);
  const [ownerId, setOwnerId] = useState<string>("");
  const [dueFrom, setDueFrom] = useState(() => searchParams.get("due_from") ?? "");
  const [dueTo, setDueTo] = useState(() => searchParams.get("due_to") ?? "");
  const [selected, setSelected] = useState<number[]>([]);
  const [pendingDelete, setPendingDelete] = useState<FollowUp | null>(null);

  const debouncedKeyword = useDebounced(keyword);
  const customerId = searchParams.get("customer_id");

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  const params = useMemo<FollowUpListParams>(
    () => ({
      page,
      page_size: pageSize,
      keyword: debouncedKeyword || undefined,
      statuses: statuses.length ? statuses : undefined,
      priorities: priorities.length ? priorities : undefined,
      customer_id: customerId ? Number(customerId) : undefined,
      owner_manager_id: ownerId ? Number(ownerId) : undefined,
      due_from: dueFrom || undefined,
      due_to: dueTo || undefined,
    }),
    [page, pageSize, debouncedKeyword, statuses, priorities, customerId, ownerId, dueFrom, dueTo],
  );

  const listQuery = useQuery({
    queryKey: ["follow-ups", params],
    queryFn: () => followUpApi.list(params),
  });

  const items = listQuery.data?.items ?? [];
  // 已终止的事项本身已在提醒范围外，批量办结时必然被跳过 —— 干脆不提供勾选框
  const selectableIds = items.filter((item) => !isTerminalStatus(item.status)).map((item) => item.id);
  const allSelected = selectableIds.length > 0 && selectableIds.every((id) => selected.includes(id));

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    void queryClient.invalidateQueries({ queryKey: ["customer"] });
    void queryClient.invalidateQueries({ queryKey: ["customers"] });
  }

  const batchMutation = useMutation({
    mutationFn: (ids: number[]) => followUpApi.batchComplete(ids),
    onSuccess: (result) => {
      toast.success(`已办结 ${result.completed} 条，跳过 ${result.skipped} 条`);
      setSelected([]);
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "批量办结失败"),
  });

  const singleMutation = useMutation({
    mutationFn: (id: number) => followUpApi.changeStatus(id, "completed"),
    onSuccess: (item) => {
      toast.success(`已办结：${item.content}`);
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "办结失败"),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => followUpApi.remove(id),
    onSuccess: () => {
      toast.success("跟进事项已删除");
      setPendingDelete(null);
      invalidateAll();
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "删除失败");
      setPendingDelete(null);
    },
  });

  function setParam(key: string, value: string) {
    const next = new URLSearchParams(searchParams);
    if (value) next.set(key, value);
    else next.delete(key);
    setSearchParams(next, { replace: true });
    setPage(1);
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-2">
        <PageHeader
          className="mb-0"
          title="走访跟进"
          subtitle="跟进事项视图 · 截止日期当天与前一天会触发提醒；办结或关闭后自动退出提醒范围。"
          actions={
            <Button size="sm" asChild>
              <Link to="/follow-ups/create">
                <Plus className="size-3.5" />
                新增事项
              </Link>
            </Button>
          }
        />

        <OutreachViewTabs active="follow-ups" />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <MultiSelect<FollowUpStatus>
          className="w-[170px]"
          options={STATUS_OPTIONS}
          value={statuses}
          onChange={(value) => {
            setStatuses(value);
            setPage(1);
          }}
          placeholder="全部状态"
        />

        <MultiSelect<Priority>
          className="w-[130px]"
          options={PRIORITY_OPTIONS}
          value={priorities}
          onChange={(value) => {
            setPriorities(value);
            setPage(1);
          }}
          placeholder="全部优先级"
        />

        <CustomerPicker
          className="w-[200px]"
          value={customerId ? Number(customerId) : null}
          onChange={(id) => setParam("customer_id", id === null ? "" : String(id))}
        />

        <Select
          className="w-[130px]"
          value={ownerId}
          onChange={(event) => {
            setOwnerId(event.target.value);
            setPage(1);
          }}
          aria-label="负责人"
        >
          <option value="">全部负责人</option>
          {(managersQuery.data ?? []).map((manager) => (
            <option key={manager.id} value={manager.id}>
              {manager.name}
            </option>
          ))}
        </Select>

        <label className="flex items-center gap-1.5 text-[12.5px] text-muted-foreground">
          截止
          <Input
            type="date"
            className="w-[142px]"
            value={dueFrom}
            max={dueTo || undefined}
            onChange={(event) => {
              setDueFrom(event.target.value);
              setPage(1);
            }}
          />
          <span>至</span>
          <Input
            type="date"
            className="w-[142px]"
            value={dueTo}
            min={dueFrom || undefined}
            onChange={(event) => {
              setDueTo(event.target.value);
              setPage(1);
            }}
          />
        </label>

        <Input
          className="w-[180px]"
          value={keyword}
          onChange={(event) => {
            setKeyword(event.target.value);
            setPage(1);
          }}
          placeholder="搜索事项内容"
        />
      </div>

      {selected.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2 rounded-md border border-primary/25 bg-secondary/60 px-3 py-2 text-[13px] text-secondary-foreground">
          <span>已选 {selected.length} 条</span>
          <Button
            size="sm"
            disabled={batchMutation.isPending}
            onClick={() => batchMutation.mutate(selected)}
          >
            {batchMutation.isPending ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <CheckCheck className="size-3.5" />
            )}
            批量办结
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setSelected([])}>
            取消选择
          </Button>
        </div>
      ) : null}

      {listQuery.isLoading ? (
        <div className="flex flex-col gap-2">
          {[0, 1, 2, 3, 4, 5].map((index) => (
            <Skeleton key={index} className="h-9" />
          ))}
        </div>
      ) : listQuery.isError ? (
        <StateBlock
          tone="danger"
          icon={AlertTriangle}
          title="跟进事项加载失败"
          description={listQuery.error instanceof ApiError ? listQuery.error.detail : "请稍后重试。"}
          action={
            <Button variant="outline" size="sm" onClick={() => void listQuery.refetch()}>
              <RefreshCw className="size-3.5" />
              重试
            </Button>
          }
        />
      ) : items.length === 0 ? (
        <StateBlock
          icon={ListChecks}
          title="没有符合条件的跟进事项"
          description="默认只显示待跟进与进行中的事项；想看历史记录请把状态筛选切到「已完成」或「已关闭」。"
          action={
            <Button size="sm" asChild>
              <Link to="/follow-ups/create">
                <Plus className="size-3.5" />
                新增事项
              </Link>
            </Button>
          }
        />
      ) : listQuery.data ? (
        <>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-9">
                  <Checkbox
                    aria-label="全选可办结事项"
                    checked={allSelected}
                    onChange={() => setSelected(allSelected ? [] : selectableIds)}
                  />
                </TableHead>
                <TableHead className="w-[84px]">状态</TableHead>
                <TableHead>事项内容</TableHead>
                <TableHead className="w-[170px]">客户</TableHead>
                <TableHead className="w-[104px]">截止日期</TableHead>
                <TableHead className="w-[104px] text-right">剩余天数</TableHead>
                <TableHead className="w-[68px]">优先级</TableHead>
                <TableHead className="w-[88px]">负责人</TableHead>
                <TableHead className="w-[92px] text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((item) => {
                const terminal = isTerminalStatus(item.status);
                const overdue = !terminal && item.days_remaining !== null && item.days_remaining < 0;
                return (
                  <TableRow key={item.id} className={overdue ? "bg-destructive/4" : undefined}>
                    <TableCell>
                      <Checkbox
                        aria-label={`选择「${item.content}」`}
                        disabled={terminal}
                        checked={selected.includes(item.id)}
                        onChange={() =>
                          setSelected((current) =>
                            current.includes(item.id)
                              ? current.filter((id) => id !== item.id)
                              : [...current, item.id],
                          )
                        }
                      />
                    </TableCell>
                    <TableCell>
                      <FollowUpStatusBadge status={item.status} />
                    </TableCell>
                    <TableCell className="max-w-[300px]">
                      <Link
                        to={`/follow-ups/${item.id}/edit`}
                        className={cn(
                          "block truncate underline-offset-2 hover:underline",
                          terminal ? "text-muted-foreground" : "text-foreground/90",
                        )}
                        title={item.content}
                      >
                        {item.content}
                      </Link>
                    </TableCell>
                    <TableCell className="max-w-[170px]">
                      {item.customer_name ? (
                        <Link
                          to={`/customers/${item.customer_id}`}
                          className="block truncate underline-offset-2 hover:underline"
                          title={item.customer_name}
                        >
                          {item.customer_name}
                        </Link>
                      ) : (
                        <span className="text-muted-foreground">（客户已删除）</span>
                      )}
                    </TableCell>
                    <TableCell className="tabular-nums text-muted-foreground">
                      {formatDate(item.due_date)}
                    </TableCell>
                    <TableCell className="text-right">
                      {item.days_remaining === null ? (
                        <span className="text-muted-foreground">—</span>
                      ) : (
                        <span className={cn("tabular-nums", overdue ? "font-medium text-destructive" : "text-muted-foreground")}>
                          {dueOffsetText(item.days_remaining)}
                        </span>
                      )}
                    </TableCell>
                    <TableCell>
                      <PriorityBadge priority={item.priority} />
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {item.owner_manager_name ?? "未分配"}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex items-center justify-end gap-0.5">
                        {terminal ? null : (
                          <Button
                            variant="ghost"
                            size="icon"
                            className="size-7"
                            title="办结"
                            disabled={singleMutation.isPending && singleMutation.variables === item.id}
                            onClick={() => singleMutation.mutate(item.id)}
                          >
                            <CheckCheck className="size-3.5" />
                          </Button>
                        )}
                        <Button variant="ghost" size="icon" className="size-7" title="编辑" asChild>
                          <Link to={`/follow-ups/${item.id}/edit`}>
                            <Pencil className="size-3.5" />
                          </Link>
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="size-7 text-destructive hover:bg-destructive/10"
                          title="删除"
                          onClick={() => setPendingDelete(item)}
                        >
                          <Trash2 className="size-3.5" />
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>

          <Pagination
            page={page}
            pageSize={pageSize}
            total={listQuery.data.total}
            onPageChange={setPage}
            onPageSizeChange={(size) => {
              setPageSize(size);
              setPage(1);
            }}
          />
        </>
      ) : null}

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => (open ? undefined : setPendingDelete(null))}
        tone="destructive"
        title="删除跟进事项"
        description={
          pendingDelete
            ? `即将删除「${pendingDelete.content}」。删除后不再产生提醒，也不会出现在客户的待办统计里。`
            : ""
        }
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => pendingDelete && deleteMutation.mutate(pendingDelete.id)}
      />
    </div>
  );
}
