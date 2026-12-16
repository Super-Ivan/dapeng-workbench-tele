import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ClipboardList, Pencil, Plus, RefreshCw, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { orgApi } from "@/api/org";
import { visitApi, type VisitListParams, type VisitListItem } from "@/api/visits";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { OutreachViewTabs } from "@/components/outreach/OutreachViewTabs";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { useDebounced } from "@/lib/hooks";

/**
 * 走访记录列表 —— 「走访跟进」合并模块的**来源视图**。
 *
 * 合并后它与「跟进事项」「今日待跟进」共用一个模块外壳（`OutreachViewTabs`），
 * 三者同属一个导航入口（`/follow-ups` 的 `activeFor` 覆盖 `/visits`）。
 * 业务上跟进多由走访产生，故这里保留完整的走访台账：
 * 走访与其下跟进事项在同一事务内写入，删除走访时其下事项默认保留为独立事项。
 *
 * 支持从 URL 带初值（`?customer_id=` / `?owner_manager_id=`）——
 * 客户详情页的「查看全部走访」正是指向这里，不带初值的话用户还得再筛一次。
 */
export function VisitsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [pendingDelete, setPendingDelete] = useState<VisitListItem | null>(null);
  const [alsoDeleteFollowUps, setAlsoDeleteFollowUps] = useState(false);

  const debouncedKeyword = useDebounced(keyword);
  const customerId = searchParams.get("customer_id");
  const ownerParam = searchParams.get("owner_manager_id");

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  const params = useMemo<VisitListParams>(
    () => ({
      page,
      page_size: pageSize,
      keyword: debouncedKeyword || undefined,
      customer_id: customerId ? Number(customerId) : undefined,
      owner_manager_id: ownerParam ? Number(ownerParam) : undefined,
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
    }),
    [page, pageSize, debouncedKeyword, customerId, ownerParam, dateFrom, dateTo],
  );

  const listQuery = useQuery({
    queryKey: ["visits", params],
    queryFn: () => visitApi.list(params),
  });

  const deleteMutation = useMutation({
    mutationFn: ({ id, removeFollowUps }: { id: number; removeFollowUps: boolean }) =>
      visitApi.remove(id, removeFollowUps),
    onSuccess: (_data, variables) => {
      toast.success(variables.removeFollowUps ? "走访及其跟进事项已删除" : "走访已删除，其下跟进事项已保留为独立事项");
      setPendingDelete(null);
      setAlsoDeleteFollowUps(false);
      void queryClient.invalidateQueries({ queryKey: ["visits"] });
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void queryClient.invalidateQueries({ queryKey: ["customer"] });
      void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "删除失败，请重试");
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

  const hasFilter =
    Boolean(debouncedKeyword) || Boolean(customerId) || Boolean(ownerParam) || Boolean(dateFrom) || Boolean(dateTo);

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-2">
        <PageHeader
          className="mb-0"
          title="走访跟进"
          subtitle="走访记录视图 · 走访与其下跟进事项在同一事务内写入；删除走访时其下事项默认保留为独立事项。"
          actions={
            <Button size="sm" asChild>
              <Link to="/visits/create">
                <Plus className="size-3.5" />
                记录走访
              </Link>
            </Button>
          }
        />

        <OutreachViewTabs active="visits" />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <CustomerPicker
          className="w-[220px]"
          value={customerId ? Number(customerId) : null}
          onChange={(id) => setParam("customer_id", id === null ? "" : String(id))}
        />

        <Select
          className="w-[150px]"
          value={ownerParam ?? ""}
          onChange={(event) => setParam("owner_manager_id", event.target.value)}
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
          走访日期
          <Input
            type="date"
            className="w-[142px]"
            value={dateFrom}
            max={dateTo || undefined}
            onChange={(event) => {
              setDateFrom(event.target.value);
              setPage(1);
            }}
          />
          <span>至</span>
          <Input
            type="date"
            className="w-[142px]"
            value={dateTo}
            min={dateFrom || undefined}
            onChange={(event) => {
              setDateTo(event.target.value);
              setPage(1);
            }}
          />
        </label>

        <Input
          className="w-[200px]"
          value={keyword}
          onChange={(event) => {
            setKeyword(event.target.value);
            setPage(1);
          }}
          placeholder="搜索摘要或关键结论"
        />

        {hasFilter ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setKeyword("");
              setDateFrom("");
              setDateTo("");
              setSearchParams(new URLSearchParams(), { replace: true });
              setPage(1);
            }}
          >
            清空筛选
          </Button>
        ) : null}
      </div>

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
          title="走访列表加载失败"
          description={listQuery.error instanceof ApiError ? listQuery.error.detail : "请稍后重试。"}
          action={
            <Button variant="outline" size="sm" onClick={() => void listQuery.refetch()}>
              <RefreshCw className="size-3.5" />
              重试
            </Button>
          }
        />
      ) : listQuery.data && listQuery.data.items.length === 0 ? (
        <StateBlock
          icon={ClipboardList}
          title={hasFilter ? "没有符合条件的走访记录" : "暂无走访记录"}
          description={hasFilter ? "试试放宽筛选条件。" : "记录一次走访后，它会出现在这里。"}
          action={
            <Button size="sm" asChild>
              <Link to="/visits/create">
                <Plus className="size-3.5" />
                记录走访
              </Link>
            </Button>
          }
        />
      ) : listQuery.data ? (
        <>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-[104px]">走访日期</TableHead>
                <TableHead>客户名称</TableHead>
                <TableHead>我方参与人员</TableHead>
                <TableHead>沟通摘要</TableHead>
                <TableHead className="w-[88px]">负责人</TableHead>
                <TableHead className="w-[72px] text-right">跟进事项</TableHead>
                <TableHead className="w-[92px] text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {listQuery.data.items.map((visit) => (
                <TableRow key={visit.id}>
                  <TableCell className="tabular-nums">{formatDate(visit.visit_date)}</TableCell>
                  <TableCell className="max-w-[200px]">
                    <Link
                      to={`/customers/${visit.customer_id}`}
                      className="block truncate font-medium underline-offset-2 hover:underline"
                      title={visit.customer_name ?? undefined}
                    >
                      {visit.customer_name ?? "（客户已删除）"}
                    </Link>
                  </TableCell>
                  <TableCell className="max-w-[160px] truncate text-muted-foreground">
                    {visit.our_participants.join("、") || "—"}
                  </TableCell>
                  <TableCell className="max-w-[360px]">
                    <Link
                      to={`/visits/${visit.id}`}
                      className="block truncate text-foreground/85 underline-offset-2 hover:underline"
                      title={visit.summary}
                    >
                      {visit.summary}
                    </Link>
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {visit.owner_manager_name ?? "未分配"}
                  </TableCell>
                  <TableCell className="text-right">
                    {visit.follow_up_count > 0 ? (
                      <Badge variant="outline" className="border-border bg-muted">
                        {visit.follow_up_count}
                      </Badge>
                    ) : (
                      <span className="text-muted-foreground">—</span>
                    )}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex items-center justify-end gap-0.5">
                      <Button variant="ghost" size="icon" className="size-7" title="编辑" asChild>
                        <Link to={`/visits/${visit.id}/edit`}>
                          <Pencil className="size-3.5" />
                        </Link>
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-7 text-destructive hover:bg-destructive/10"
                        title="删除"
                        onClick={() => {
                          setAlsoDeleteFollowUps(false);
                          setPendingDelete(visit);
                        }}
                      >
                        <Trash2 className="size-3.5" />
                      </Button>
                    </div>
                  </TableCell>
                </TableRow>
              ))}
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
        onOpenChange={(open) => {
          if (open) return;
          setPendingDelete(null);
          setAlsoDeleteFollowUps(false);
        }}
        tone="destructive"
        title="删除走访记录"
        description={
          pendingDelete
            ? `即将删除 ${formatDate(pendingDelete.visit_date)} 对「${pendingDelete.customer_name ?? "该客户"}」的走访记录。删除后该客户的最近走访日期会按剩余记录重算。`
            : ""
        }
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() =>
          pendingDelete && deleteMutation.mutate({ id: pendingDelete.id, removeFollowUps: alsoDeleteFollowUps })
        }
      >
        {pendingDelete && pendingDelete.follow_up_count > 0 ? (
          <label className="flex cursor-pointer items-start gap-2 rounded-md border border-border bg-muted/35 px-3 py-2">
            <input
              type="checkbox"
              className="mt-0.5 size-3.5 accent-[var(--destructive)]"
              checked={alsoDeleteFollowUps}
              onChange={(event) => setAlsoDeleteFollowUps(event.target.checked)}
            />
            <span className="text-[13px] leading-snug">
              一并删除其下 <span className="font-medium">{pendingDelete.follow_up_count}</span> 条跟进事项
              <span className="mt-0.5 block text-[12px] text-muted-foreground">
                不勾选（默认）时这些事项会保留为独立事项，仍会照常提醒。仅当这些待办确实作废时才勾选。
              </span>
            </span>
          </label>
        ) : null}
      </ConfirmDialog>
    </div>
  );
}
