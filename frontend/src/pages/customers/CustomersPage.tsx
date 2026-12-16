import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Building2,
  FileDown,
  FileUp,
  Inbox,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import {
  customerApi,
  type ContactStatus,
  type CustomerListItem,
  type CustomerListParams,
  type CustomerSort,
} from "@/api/customers";
import { dashboardApi } from "@/api/dashboard";
import { orgApi } from "@/api/org";
import { sectorApi } from "@/api/sectors";
import { visitApi } from "@/api/visits";
import { ContactStatusBadge, DaysSinceVisitCell, KeyCustomerBadge, SectorTagList } from "@/components/common/badges";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { MultiSelect } from "@/components/common/MultiSelect";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { CustomerImportDialog } from "@/components/customers/CustomerImportDialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { CONTACT_STATUS_LABEL, formatDate, todayISO } from "@/lib/format";
import { useDebounced } from "@/lib/hooks";

/**
 * 客户管理列表（原「主要客户」，再往前是「客户主数据」；radar-restructure §2.2 / §4.1 降为支撑视图）。
 *
 * 不再是导航一档的「主数据维护入口」，而是**支撑视图**：从板块（容器聚合）
 * 或雷达动态里指的客户进入。因此标题改为「客户管理」，副标题点明定位。
 *
 * 同一份实现服务两个入口：
 * - `/customers` 全量列表（含板块筛选；支持 `?sector_ids=<id>` 从板块直达）；
 * - `/customers/unclassified` 未归类视图 —— 「存量底座」的入口，
 *   只显示**没有任何有效板块归属**的客户，是存量客户归类的起点。
 *
 * 两种模式共用一个组件而不是各写一页：栏目、分页、删除逻辑完全相同，
 * 只有筛选区一处有别。拆成两页必然演变成"改了一边忘了另一边"。
 */
export function CustomersPage({ mode = "all" }: { mode?: "all" | "unclassified" }) {
  const isUnclassified = mode === "unclassified";
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [searchParams] = useSearchParams();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState("");
  /*
   * 板块筛选从 URL 取初值：板块管理页每个板块卡片都指向 `/customers?sector_ids=<id>`
   * —— 这是「客户管理」支撑视图的主要入口。不读 URL 的话，从板块点进来会丢掉板块上下文，
   * 用户会以为链接坏了。（与下面 `sort` 取初值同一套做法：只读初值，不把后续筛选写回 URL。）
   */
  const [sectorIds, setSectorIds] = useState<number[]>(() =>
    searchParams
      .getAll("sector_ids")
      .map((value) => Number(value))
      .filter((value) => Number.isFinite(value)),
  );
  const [managerId, setManagerId] = useState<number | "">("");
  const [onlyKey, setOnlyKey] = useState(false);
  const [contactStatus, setContactStatus] = useState<ContactStatus | "">("");
  /*
   * 排序从 URL 取初值：首页「待走访 / 超 30 天未走访重点客户」两块都靠
   * `/customers?sort=visit_days` 才能看到完整的有序列表（首页只截断显示前 10 条）。
   * 不读 URL 的话，点进来会退回默认排序，第一屏跟首页对不上。
   */
  const [sort, setSort] = useState<CustomerSort>(
    searchParams.get("sort") === "visit_days" ? "visit_days" : "recent_visit",
  );
  const [pendingDelete, setPendingDelete] = useState<CustomerListItem | null>(null);
  /** CSV 导入对话框开关（上传 → 逐行结果，形态与存量合同页 / 项目池页一致）。 */
  const [importOpen, setImportOpen] = useState(false);

  const debouncedKeyword = useDebounced(keyword);

  const params = useMemo<CustomerListParams>(() => {
    const base: CustomerListParams = {
      page,
      page_size: pageSize,
      keyword: debouncedKeyword || undefined,
      manager_id: managerId === "" ? undefined : managerId,
      is_key_customer: onlyKey ? true : undefined,
      contact_status: contactStatus || undefined,
      sort,
    };
    if (isUnclassified) return { ...base, unclassified: true };
    return { ...base, sector_ids: sectorIds.length ? sectorIds : undefined };
  }, [page, pageSize, debouncedKeyword, managerId, onlyKey, contactStatus, sectorIds, sort, isUnclassified]);

  const listQuery = useQuery({
    queryKey: ["customers", params],
    queryFn: () => customerApi.list(params),
  });

  const sectorsQuery = useQuery({ queryKey: ["sectors"], queryFn: () => sectorApi.list() });
  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });
  const statsQuery = useCustomerStats();

  const deleteMutation = useMutation({
    mutationFn: (id: number) => customerApi.remove(id),
    onSuccess: () => {
      toast.success("客户已删除");
      setPendingDelete(null);
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    },
    onError: (err) => {
      // 409 带的是「该客户有 N 条走访、M 条跟进事项」这类可操作信息，原样抛出给用户
      toast.error(err instanceof ApiError ? err.detail : "删除失败，请重试");
      setPendingDelete(null);
    },
  });

  /** 下载导入模板：走 `api.download`（与合同 / 项目池统一），不用原生 a 标签直链后端。 */
  const templateMutation = useMutation({
    mutationFn: () => customerApi.downloadImportTemplate(),
    onSuccess: () => toast.success("模板已下载"),
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "下载模板失败，请稍后重试"),
  });

  /**
   * 导入会同时改动客户册、板块计数与客户经理的客户数，
   * 四处查询都要失效 —— 否则导入后列表是新的、筛选下拉里的计数还是旧的。
   */
  function invalidateAfterImport() {
    void queryClient.invalidateQueries({ queryKey: ["customers"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    void queryClient.invalidateQueries({ queryKey: ["sectors"] });
    void queryClient.invalidateQueries({ queryKey: ["managers"] });
  }

  const sectorOptions = (sectorsQuery.data ?? []).map((sector) => ({
    value: sector.id,
    label: sector.name,
    hint: String(sector.customer_count),
  }));

  /** 任一筛选条件变化都要把页码拉回第 1 页 —— 否则会停在「超出结果范围」的空页。 */
  function withPageReset<T>(setter: (value: T) => void) {
    return (value: T) => {
      setter(value);
      setPage(1);
    };
  }

  const hasFilter =
    Boolean(debouncedKeyword) ||
    (!isUnclassified && sectorIds.length > 0) ||
    managerId !== "" ||
    onlyKey ||
    Boolean(contactStatus) ||
    sort !== "recent_visit";

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={isUnclassified ? "未归类客户" : "客户管理"}
        subtitle={
          isUnclassified
            ? "尚无有效板块归属的客户。归类后即从本视图移出。"
            : "支撑视图：客户是雷达里的主体，可从板块或动态进入；数据以 CRM 导出为上游，板块归属与本地字段由工作台维护。"
        }
        actions={
          !isUnclassified ? (
            <Button variant="outline" size="sm" asChild>
              <Link to="/customers/unclassified">
                <Inbox className="size-3.5" />
                未归类
                {statsQuery.data?.unclassified ? (
                  <Badge variant="secondary" className="ml-0.5">
                    {statsQuery.data.unclassified}
                  </Badge>
                ) : null}
              </Link>
            </Button>
          ) : null
        }
        /*
         * 两段式页头的第 2 段：本页的模块动作，独占一行、右对齐
         * （与存量合同 / 项目池同一套词与排布）。
         * 批量维护的主流程是「下载模板 → 只填要改的行 → 导入 CSV（直营码相同即更新）」，
         * 不必先导出全量再改回，所以这里没有「导出 CSV」。
         */
        toolbar={
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={templateMutation.isPending}
              onClick={() => templateMutation.mutate()}
            >
              {templateMutation.isPending ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <FileDown className="size-3.5" />
              )}
              下载模板
            </Button>
            <Button variant="outline" size="sm" onClick={() => setImportOpen(true)}>
              <FileUp className="size-3.5" />
              导入 CSV
            </Button>
            <Button size="sm" asChild>
              <Link to="/customers/create">
                <Plus className="size-3.5" />
                新增客户
              </Link>
            </Button>
          </>
        }
      />

      {!isUnclassified ? <StatCards stats={statsQuery.data} /> : null}

      {/* 筛选区 */}
      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={keyword}
          onChange={(event) => withPageReset(setKeyword)(event.target.value)}
          placeholder="搜索客户名称或直销编码"
          className="w-[220px]"
        />

        {!isUnclassified ? (
          <MultiSelect
            className="w-[170px]"
            options={sectorOptions}
            value={sectorIds}
            onChange={withPageReset(setSectorIds)}
            placeholder="全部板块"
            emptyText="尚未定义板块"
          />
        ) : null}

        <Select
          className="w-[140px]"
          value={managerId === "" ? "" : String(managerId)}
          onChange={(event) =>
            withPageReset(setManagerId)(event.target.value === "" ? "" : Number(event.target.value))
          }
          aria-label="客户经理"
        >
          <option value="">全部客户经理</option>
          {(managersQuery.data ?? []).map((manager) => (
            <option key={manager.id} value={manager.id}>
              {manager.name}（{manager.customer_count}）
            </option>
          ))}
        </Select>

        <Select
          className="w-[130px]"
          value={contactStatus}
          onChange={(event) =>
            withPageReset(setContactStatus)(event.target.value as ContactStatus | "")
          }
          aria-label="联系状态"
        >
          <option value="">全部联系状态</option>
          {Object.entries(CONTACT_STATUS_LABEL).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </Select>

        <Select
          className="w-[140px]"
          value={sort}
          onChange={(event) => withPageReset(setSort)(event.target.value as CustomerSort)}
          aria-label="排序方式"
        >
          <option value="recent_visit">最近走访优先</option>
          <option value="visit_days">待走访优先</option>
        </Select>

        <label className="flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-input bg-background px-2.5 text-[13px] shadow-xs">
          <input
            type="checkbox"
            className="size-3.5 accent-[var(--primary)]"
            checked={onlyKey}
            onChange={(event) => withPageReset(setOnlyKey)(event.target.checked)}
          />
          仅重点客户
        </label>

        {hasFilter ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setKeyword("");
              setSectorIds([]);
              setManagerId("");
              setOnlyKey(false);
              setContactStatus("");
              setSort("recent_visit");
              setPage(1);
            }}
          >
            清空筛选
          </Button>
        ) : null}
      </div>

      {sort === "visit_days" ? (
        <p className="text-[12px] text-muted-foreground">
          当前为「待走访优先」：重点客户超 30 天未走访者置顶（超得多的在前），其余按距最近走访天数倒序。
        </p>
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
          title="客户列表加载失败"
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
          icon={Building2}
          title={hasFilter ? "没有符合条件的客户" : isUnclassified ? "没有未归类客户" : "暂无客户数据"}
          description={
            hasFilter
              ? "试试放宽筛选条件，或清空筛选后重新查找。"
              : isUnclassified
                ? "所有客户都已有板块归属。"
                : "可以手工新增客户，或用上方「导入 CSV」批量导入 —— 可先「下载模板」拿到表头与示例行。"
          }
          action={
            hasFilter ? null : (
              <div className="flex items-center gap-2">
                {!isUnclassified ? (
                  <Button size="sm" variant="outline" onClick={() => setImportOpen(true)}>
                    <FileUp className="size-3.5" />
                    导入 CSV
                  </Button>
                ) : null}
                <Button size="sm" asChild>
                  <Link to="/customers/create">
                    <Plus className="size-3.5" />
                    新增客户
                  </Link>
                </Button>
              </div>
            )
          }
        />
      ) : listQuery.data ? (
        <>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>客户名称</TableHead>
                <TableHead>直销编码</TableHead>
                <TableHead>板块</TableHead>
                <TableHead>客户经理</TableHead>
                <TableHead className="w-[68px]">重点</TableHead>
                <TableHead className="w-[104px]">最近走访</TableHead>
                <TableHead className="w-[84px] text-right">距今</TableHead>
                <TableHead className="w-[92px]">联系状态</TableHead>
                <TableHead className="w-[64px] text-right">待办</TableHead>
                <TableHead className="w-[92px] text-right">操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {listQuery.data.items.map((customer) => (
                <TableRow key={customer.id}>
                  <TableCell className="max-w-[240px]">
                    <Link
                      to={`/customers/${customer.id}`}
                      className="block truncate font-medium text-foreground underline-offset-2 hover:underline"
                      title={customer.name}
                    >
                      {customer.name}
                    </Link>
                  </TableCell>
                  <TableCell className="font-mono text-[12px] text-muted-foreground">
                    {customer.direct_sales_code}
                  </TableCell>
                  <TableCell>
                    <SectorTagList sectors={customer.sectors} />
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {customer.manager_name ?? "未分配"}
                  </TableCell>
                  <TableCell>
                    <KeyCustomerBadge
                      isKeyCustomer={customer.is_key_customer}
                      source={customer.key_customer_source}
                    />
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {formatDate(customer.last_visit_date, "无记录")}
                  </TableCell>
                  <TableCell className="text-right">
                    <DaysSinceVisitCell
                      days={customer.days_since_visit}
                      visitCount={customer.visit_count}
                      visitOverdue={customer.visit_overdue}
                    />
                  </TableCell>
                  <TableCell>
                    <ContactStatusBadge status={customer.contact_status} />
                  </TableCell>
                  <TableCell className="text-right tabular-nums text-muted-foreground">
                    {customer.open_follow_up_count > 0 ? customer.open_follow_up_count : "—"}
                  </TableCell>
                  <TableCell className="text-right">
                    <div className="flex items-center justify-end gap-0.5">
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-7"
                        title="编辑"
                        onClick={() => void navigate(`/customers/${customer.id}/edit`)}
                      >
                        <Pencil className="size-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        className="size-7 text-destructive hover:bg-destructive/10"
                        title="删除"
                        onClick={() => setPendingDelete(customer)}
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
            onPageSizeChange={withPageReset(setPageSize)}
          />
        </>
      ) : null}

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => (open ? undefined : setPendingDelete(null))}
        tone="destructive"
        title="删除客户"
        description={
          pendingDelete
            ? `即将删除「${pendingDelete.name}」。若该客户已有走访记录或跟进事项，系统会拒绝删除并提示先处理关联数据。`
            : ""
        }
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => pendingDelete && deleteMutation.mutate(pendingDelete.id)}
      />

      <CustomerImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onImported={invalidateAfterImport}
        onDownloadTemplate={() => templateMutation.mutate()}
      />
    </div>
  );
}

// ============================================================
// 统计卡
// ============================================================

type CustomerStats = {
  total: number | null;
  key: number | null;
  unclassified: number | null;
  overdueKey: number | null;
  monthlyVisits: number | null;
};

/**
 * 四项指标。
 *
 * 各自发一个 `page_size=1` 的计数请求，而不是让后端新增一个 `/customers/stats` 端点：
 * 这四个数分别来自客户表、板块关联判定、首页派生态与走访表，
 * 强行合成一个端点会把「未归类」的判定口径复制到第二处 —— 而那个口径
 * （必须 join 有效板块）正是最容易写错的地方，只应存在一份。
 */
function useCustomerStats() {
  return useQuery({
    queryKey: ["customers", "stats"],
    staleTime: 60_000,
    queryFn: async (): Promise<CustomerStats> => {
      const monthStart = `${todayISO().slice(0, 7)}-01`;
      const [all, key, unclassified, dashboard, monthlyVisits] = await Promise.all([
        customerApi.list({ page: 1, page_size: 1 }),
        customerApi.list({ page: 1, page_size: 1, is_key_customer: true }),
        customerApi.list({ page: 1, page_size: 1, unclassified: true }),
        dashboardApi.get(),
        visitApi.list({ page: 1, page_size: 1, date_from: monthStart }),
      ]);
      return {
        total: all.total,
        key: key.total,
        unclassified: unclassified.total,
        overdueKey: dashboard.stats.overdue_key_customers,
        monthlyVisits: monthlyVisits.total,
      };
    },
  });
}

function StatCards({ stats }: { stats: CustomerStats | undefined }) {
  const cards = [
    { label: "客户总数", value: stats?.total, tone: "text-foreground" },
    { label: "重点客户", value: stats?.key, tone: "text-amber-700" },
    {
      label: "本月新增走访",
      value: stats?.monthlyVisits,
      tone: "text-primary",
    },
    {
      label: "超 30 天未走访重点客户",
      value: stats?.overdueKey,
      tone: stats && stats.overdueKey && stats.overdueKey > 0 ? "text-destructive" : "text-muted-foreground",
    },
  ];

  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {cards.map((card) => (
        <Card key={card.label} className="gap-1 py-3">
          <div className="px-4 text-[12.5px] text-muted-foreground">{card.label}</div>
          <div className={`px-4 text-xl font-semibold leading-none tabular-nums ${card.tone}`}>
            {card.value ?? "—"}
          </div>
        </Card>
      ))}
    </div>
  );
}
