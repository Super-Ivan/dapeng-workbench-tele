import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowDown, ArrowUp, Pencil, Plus, RefreshCw, Target, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import {
  opportunityApi,
  type OpportunityListItem,
  type OpportunityListParams,
  type OpportunitySort,
} from "@/api/opportunities";
import { AmountCell, OpportunityStageBadge, SourceKindBadge } from "@/components/common/badges";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import {
  OpportunityFilters,
  useOpportunityFilters,
} from "@/components/opportunities/OpportunityFilters";
import { OpportunityViewTabs } from "@/components/opportunities/OpportunityViewTabs";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 商机列表视图（`/opportunities/list`）。
 *
 * **筛选、排序、查历史成交全得靠这里** —— 看板列多且卡片面积大，
 * 需要精确查一条时列表更合适。所以这里多了「来源」列，表头可点击切换排序。
 *
 * ## 筛选与看板是同一套（R1/R5/R6）
 *
 * 筛选状态由 `useOpportunityFilters` 统一读写 URL，与看板共用**同一个组件**。
 * 之前列表页有自己的一套顶部控件（含**经理单选**），与看板的左侧竖排互不相通 ——
 * 切换视图筛选即丢。现在经理并入多选维度，两边的 URL 一透传就是同一批数据。
 *
 * 默认范围仍是**纯在途**（由筛选条上的「在途 / 全部」快捷项显式切换）。
 * 不做「在途 + 本月内已结束」这种隐式追加：明明没筛选却有些已结束的看得到、
 * 有些看不到，用户无法预期；显式开关比少点一次鼠标重要。
 */
export function OpportunitiesListPage() {
  const [searchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();

  const { value, params: filterParams, setField, clearAll } = useOpportunityFilters();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [sort, setSort] = useState<OpportunitySort>("stage_changed");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [pendingDelete, setPendingDelete] = useState<OpportunityListItem | null>(null);

  const customerParam = searchParams.get("customer_id");

  // 筛选一变就回到第 1 页 —— 否则「第 5 页」会落在一个已经不存在的结果集上。
  // 以 JSON 串做依赖：`value` 的键顺序由 parseState 固定，串是稳定的。
  const filterKey = JSON.stringify(value);
  useEffect(() => {
    setPage(1);
  }, [filterKey]);

  const params: OpportunityListParams = {
    ...filterParams,
    page,
    page_size: pageSize,
    customer_id: customerParam ? Number(customerParam) : undefined,
    sort,
    order,
  };

  const listQuery = useQuery({
    queryKey: ["opportunities", "list", params],
    queryFn: () => opportunityApi.list(params),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => opportunityApi.remove(id),
    onSuccess: () => {
      toast.success("商机已删除");
      setPendingDelete(null);
      void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
      void queryClient.invalidateQueries({ queryKey: ["opportunity-badge"] });
      void queryClient.invalidateQueries({ queryKey: ["customer"] });
    },
    onError: (err) => {
      // 403 的文案本身就是给用户的解释（「请变更为丢单和归档或交付实施」），原样透出
      toast.error(err instanceof ApiError ? err.detail : "删除失败，请重试");
      setPendingDelete(null);
    },
  });

  function toggleSort(field: OpportunitySort) {
    if (sort === field) {
      setOrder((current) => (current === "desc" ? "asc" : "desc"));
    } else {
      setSort(field);
      setOrder("desc");
    }
    setPage(1);
  }

  const hasFilter =
    value.managerIds.length > 0 ||
    value.sectorIds.length > 0 ||
    value.stages.length > 0 ||
    value.sourceKinds.length > 0 ||
    Boolean(value.estCloseMonth) ||
    value.scope === "all" ||
    value.overdue ||
    value.stalled ||
    Boolean(value.keyword.trim()) ||
    Boolean(customerParam);

  const columns: { key: OpportunitySort | null; label: string; className?: string }[] = [
    { key: null, label: "商机名称" },
    { key: null, label: "客户" },
    { key: null, label: "阶段", className: "w-[92px]" },
    { key: null, label: "来源", className: "w-[116px]" },
    { key: "est_amount", label: "预计金额", className: "w-[100px] text-right" },
    { key: null, label: "实际金额", className: "w-[100px] text-right" },
    { key: "est_close_date", label: "预计签约", className: "w-[104px]" },
    { key: "next_action_date", label: "下一步行动", className: "w-[104px]" },
    { key: null, label: "负责人", className: "w-[80px]" },
    { key: "stage_changed", label: "阶段变更", className: "w-[132px]" },
    { key: null, label: "操作", className: "w-[84px] text-right" },
  ];

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <PageHeader
        title="商机列表"
        subtitle="筛选、排序与查历史成交都在这里；筛选条件与看板完全一致。"
        actions={
          <div className="flex items-center gap-2">
            <OpportunityViewTabs active="list" />
            <Button size="sm" asChild>
              <Link to="/opportunities/create">
                <Plus className="size-3.5" />
                新增商机
              </Link>
            </Button>
          </div>
        }
      />

      {/* 与看板同一个统一筛选条；表格作为它的内容区（面板展开时自然下推） */}
      <OpportunityFilters
        value={value}
        params={filterParams}
        onChange={setField}
        clearAll={clearAll}
        hitCount={listQuery.data?.total}
      >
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
            title="商机列表加载失败"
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
            icon={Target}
            title={hasFilter ? "没有符合条件的商机" : "暂无商机"}
            description={
              hasFilter
                ? "试试放宽或清空筛选条件；若找的是已成交 / 丢单和归档的历史商机，把范围切到「全部」。"
                : "新增一条商机后，它会出现在这里。"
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
        ) : listQuery.data ? (
          <>
            <Table>
              <TableHeader>
                <TableRow>
                  {columns.map((column) => (
                    <TableHead key={column.label} className={column.className}>
                      {column.key ? (
                        <button
                          type="button"
                          onClick={() => toggleSort(column.key as OpportunitySort)}
                          className={cn(
                            "inline-flex items-center gap-0.5 transition-colors hover:text-foreground",
                            sort === column.key && "font-medium text-foreground",
                          )}
                        >
                          {column.label}
                          {sort === column.key ? (
                            order === "desc" ? (
                              <ArrowDown className="size-3" />
                            ) : (
                              <ArrowUp className="size-3" />
                            )
                          ) : null}
                        </button>
                      ) : (
                        column.label
                      )}
                    </TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {listQuery.data.items.map((item) => (
                  <TableRow key={item.id}>
                    <TableCell className="max-w-[220px]">
                      <Link
                        to={`/opportunities/${item.id}`}
                        className="block truncate font-medium underline-offset-2 hover:underline"
                        title={item.title}
                      >
                        {item.title}
                      </Link>
                      {item.action_overdue_days !== null ? (
                        <span className="text-[11.5px] text-destructive">行动超期 {item.action_overdue_days} 天</span>
                      ) : item.is_stalled ? (
                        <span className="text-[11.5px] text-muted-foreground">停滞 {item.stalled_days} 天</span>
                      ) : null}
                    </TableCell>
                    <TableCell className="max-w-[180px]">
                      {item.customer_deleted ? (
                        <span className="truncate text-muted-foreground">
                          {item.customer_name ?? "关联客户已删除"}
                        </span>
                      ) : (
                        <Link
                          to={`/customers/${item.customer_id}`}
                          className="block truncate text-foreground/85 underline-offset-2 hover:underline"
                          title={item.customer_name ?? undefined}
                        >
                          {item.customer_name ?? "—"}
                        </Link>
                      )}
                    </TableCell>
                    <TableCell>
                      <OpportunityStageBadge stage={item.stage} />
                    </TableCell>
                    <TableCell>
                      {/* 来源徽章：可跳转时整枚可点，回到最初的信号 / 走访 / 项目 */}
                      <SourceKindBadge
                        kind={item.source_kind}
                        label={item.source_kind_label}
                        link={item.source_link}
                        available={item.source_available}
                      />
                    </TableCell>
                    <TableCell className="text-right">
                      <AmountCell value={item.est_amount} />
                    </TableCell>
                    <TableCell className="text-right">
                      {item.amount_pending ? (
                        <span className="text-[12px] text-amber-700" title="阶段为「签约录单」但实际金额为空">
                          待补
                        </span>
                      ) : (
                        <AmountCell value={item.actual_amount} />
                      )}
                    </TableCell>
                    <TableCell className="tabular-nums text-muted-foreground">
                      {formatDate(item.est_close_date)}
                    </TableCell>
                    <TableCell className="tabular-nums">
                      {item.action_overdue_days !== null ? (
                        <span className="font-medium text-destructive" title="下一步行动已超期">
                          {formatDate(item.next_action_date)}
                        </span>
                      ) : item.action_is_today ? (
                        <span className="font-medium text-orange-700" title="今日行动">
                          {formatDate(item.next_action_date)}
                        </span>
                      ) : (
                        <span className="text-muted-foreground">{formatDate(item.next_action_date)}</span>
                      )}
                    </TableCell>
                    <TableCell className="truncate text-muted-foreground">
                      {item.owner_manager_name ?? "未分配"}
                    </TableCell>
                    <TableCell className="tabular-nums text-muted-foreground">
                      {formatDateTime(item.stage_changed_at)}
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex items-center justify-end gap-0.5">
                        <Button variant="ghost" size="icon" className="size-7" title="编辑" asChild>
                          <Link to={`/opportunities/${item.id}/edit`}>
                            <Pencil className="size-3.5" />
                          </Link>
                        </Button>
                        <Button
                          variant="ghost"
                          size="icon"
                          className="size-7 text-destructive hover:bg-destructive/10"
                          title="删除（仅限误建）"
                          onClick={() => setPendingDelete(item)}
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
      </OpportunityFilters>

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (open) return;
          setPendingDelete(null);
        }}
        tone="destructive"
        title="删除商机"
        description={
          pendingDelete
            ? `即将删除「${pendingDelete.title}」。仅创建 24 小时内、且从未变更过阶段的商机可以删除；若该商机已有跟进痕迹，请改用「丢单和归档」或「交付实施」。`
            : ""
        }
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => pendingDelete && deleteMutation.mutate(pendingDelete.id)}
      />
    </div>
  );
}
