import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  ClipboardList,
  ImageOff,
  Pencil,
  Plus,
  RefreshCw,
  Star,
  Target,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { customerApi } from "@/api/customers";
import { opportunityApi } from "@/api/opportunities";
import { sectorApi } from "@/api/sectors";
import { visitApi, type VisitListItem } from "@/api/visits";
import {
  AmountCell,
  ContactStatusBadge,
  DaysSinceVisitCell,
  KeyCustomerBadge,
  OpportunityStageBadge,
} from "@/components/common/badges";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 客户详情页。
 *
 * 三块要留意的地方：
 *
 * 1. **板块归属的三个动作各自独立**（m2a §4.1）：加关联**不隐含**改主归属；
 *    设为主归属是同事务内「先摘旧后设新」；移出主归属时若还有其它板块，
 *    必须指定新主归属 —— 后端会因为缺这个字段直接拒绝，所以这里先弹选择框，
 *    而不是让请求失败后再报错（那会把「不变式保护」变成一次用户挫败）。
 *
 * 2. **重点客户开关的来源规则**：`can_cancel_key=false` 时开关置灰并说明原因，
 *    不让用户点进一个注定被拒的操作。
 *
 * 3. **商机区在 M3 已填充**（默认在途、可切「含已结束」，「新增商机」带入该客户）；
 *    只剩 **BEIK 区仍是占位** —— 中性文案、不放可点击入口，避免把用户点进死路。
 */
export function CustomerDetailPage() {
  const params = useParams<{ id: string }>();
  const customerId = Number(params.id);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [addSectorId, setAddSectorId] = useState<number | "">("");
  const [pendingRemove, setPendingRemove] = useState<{ sectorId: number; name: string; isPrimary: boolean } | null>(
    null,
  );
  const [newPrimaryId, setNewPrimaryId] = useState<number | "">("");
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [noteDraft, setNoteDraft] = useState("");
  const [noteEditing, setNoteEditing] = useState(false);

  const customerQuery = useQuery({
    queryKey: ["customer", customerId],
    queryFn: () => customerApi.detail(customerId),
    enabled: Number.isFinite(customerId),
  });

  const sectorsQuery = useQuery({ queryKey: ["sectors"], queryFn: () => sectorApi.list() });
  const visitsQuery = useQuery({
    queryKey: ["visits", { customer_id: customerId, page_size: 20 }],
    queryFn: () => visitApi.list({ customer_id: customerId, page: 1, page_size: 20 }),
    enabled: Number.isFinite(customerId),
  });

  // 商机区：默认只取在途（后端默认口径），勾「含已结束」才把历史一起拉进来
  const [includeClosedOpp, setIncludeClosedOpp] = useState(false);
  const opportunitiesQuery = useQuery({
    queryKey: ["opportunities", "list", { customer_id: customerId, scope: includeClosedOpp ? "all" : undefined }],
    queryFn: () =>
      opportunityApi.list({ customer_id: customerId, scope: includeClosedOpp ? "all" : undefined, page_size: 50 }),
    enabled: Number.isFinite(customerId),
  });

  const customer = customerQuery.data;

  // 备注草稿只在「首次拿到数据」与「主动进入编辑」时同步，
  // 否则每次 invalidate 重取都会把用户正在写的内容覆盖掉。
  useEffect(() => {
    if (customer && !noteEditing) setNoteDraft(customer.local_note ?? "");
  }, [customer, noteEditing]);

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["customer", customerId] });
    void queryClient.invalidateQueries({ queryKey: ["customers"] });
    void queryClient.invalidateQueries({ queryKey: ["sectors"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
  }

  const keyMutation = useMutation({
    mutationFn: (next: boolean) => customerApi.setKeyCustomer(customerId, next),
    onSuccess: (_data, next) => {
      toast.success(next ? "已标记为重点客户" : "已取消重点客户标记");
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "操作失败，请重试"),
  });

  const assignMutation = useMutation({
    mutationFn: (sectorId: number) => customerApi.assignSector(customerId, sectorId),
    onSuccess: () => {
      toast.success("已加入板块");
      setAddSectorId("");
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "加入板块失败"),
  });

  const primaryMutation = useMutation({
    mutationFn: (sectorId: number) => customerApi.setPrimarySector(customerId, sectorId),
    onSuccess: () => {
      toast.success("已设为主归属");
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "设置主归属失败"),
  });

  const removeMutation = useMutation({
    mutationFn: ({ sectorId, newPrimary }: { sectorId: number; newPrimary: number | null }) =>
      customerApi.removeSector(customerId, sectorId, newPrimary),
    onSuccess: () => {
      toast.success("已移出板块");
      setPendingRemove(null);
      setNewPrimaryId("");
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "移出板块失败"),
  });

  const noteMutation = useMutation({
    mutationFn: (note: string) => customerApi.update(customerId, { local_note: note || null }),
    onSuccess: () => {
      toast.success("备注已保存");
      setNoteEditing(false);
      void queryClient.invalidateQueries({ queryKey: ["customer", customerId] });
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "保存失败"),
  });

  const deleteMutation = useMutation({
    mutationFn: () => customerApi.remove(customerId),
    onSuccess: () => {
      toast.success("客户已删除");
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void navigate("/customers");
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "删除失败");
      setDeleteOpen(false);
    },
  });

  const availableSectors = useMemo(() => {
    if (!customer || !sectorsQuery.data) return [];
    const owned = new Set(customer.sectors.map((sector) => sector.sector_id));
    return sectorsQuery.data.filter((sector) => !owned.has(sector.id));
  }, [customer, sectorsQuery.data]);

  const otherSectors = useMemo(
    () => (customer?.sectors ?? []).filter((sector) => sector.sector_id !== pendingRemove?.sectorId),
    [customer, pendingRemove],
  );

  if (customerQuery.isLoading) return <DetailSkeleton />;

  if (customerQuery.isError || !customer) {
    return (
      <StateBlock
        tone="danger"
        icon={AlertTriangle}
        title="客户加载失败"
        description={customerQuery.error instanceof ApiError ? customerQuery.error.detail : "请稍后重试。"}
        action={
          <>
            <Button variant="outline" size="sm" onClick={() => void customerQuery.refetch()}>
              <RefreshCw className="size-3.5" />
              重试
            </Button>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/customers">返回列表</Link>
            </Button>
          </>
        }
      />
    );
  }

  const visits = visitsQuery.data?.items ?? [];

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            {customer.name}
            <KeyCustomerBadge
              isKeyCustomer={customer.is_key_customer}
              source={customer.key_customer_source}
            />
            <ContactStatusBadge status={customer.contact_status} />
          </span>
        }
        subtitle={
          <span className="flex flex-wrap items-center gap-2">
            <span className="font-mono">{customer.direct_sales_code}</span>
            <span>·</span>
            <span>
              最近走访 {formatDate(customer.last_visit_date, "无记录")} ·{" "}
              <DaysSinceVisitCell
                days={customer.days_since_visit}
                visitCount={customer.visit_count}
                visitOverdue={customer.visit_overdue}
              />
            </span>
            <span>·</span>
            <span>共 {customer.visit_count} 次走访</span>
          </span>
        }
        actions={
          <>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/customers">
                <ArrowLeft className="size-3.5" />
                返回
              </Link>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <Link to={`/customers/${customer.id}/edit`}>
                <Pencil className="size-3.5" />
                编辑
              </Link>
            </Button>
            <Button size="sm" asChild>
              <Link to={`/visits/create?customer_id=${customer.id}`}>
                <ClipboardList className="size-3.5" />
                记录走访
              </Link>
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="size-8 text-destructive hover:bg-destructive/10"
              title="删除客户"
              onClick={() => setDeleteOpen(true)}
            >
              <Trash2 className="size-3.5" />
            </Button>
          </>
        }
      />

      <div className="grid gap-3 lg:grid-cols-3">
        {/* 概览 */}
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>客户概览</CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-[13px] sm:grid-cols-3">
              <Field label="区县局" value={customer.district} />
              <Field label="营服中心" value={customer.service_center} />
              <Field label="客户经理" value={customer.manager_name} />
              <Field label="直销人员" value={customer.direct_sales_person} />
              <Field label="联系人" value={customer.contact_person} />
              <Field label="联系电话" value={customer.contact_phone} />
              <Field label="地址" value={customer.address} className="col-span-2 sm:col-span-3" />
              <Field label="建档来源" value={customer.data_source === "manual" ? "手工新增" : "CRM 导入"} />
              <Field label="建档时间" value={formatDateTime(customer.created_at)} />
            </dl>
          </CardContent>
        </Card>

        {/* 重点客户 + 待办 */}
        <Card>
          <CardHeader>
            <CardTitle>经营状态</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <div className="min-w-0">
                <p className="text-[13px] font-medium">重点客户</p>
                <p className="text-[12px] leading-snug text-muted-foreground">
                  {customer.is_key_customer
                    ? customer.can_cancel_key
                      ? "由本地标记，可在此取消"
                      : "重点标记来自 CRM，无法在此取消"
                    : "标记后计入走访超期考核"}
                </p>
              </div>
              <Button
                variant={customer.is_key_customer ? "outline" : "default"}
                size="sm"
                disabled={!customer.can_cancel_key || keyMutation.isPending}
                title={
                  customer.can_cancel_key
                    ? undefined
                    : "该客户重点标记来自 CRM，无法在此取消；需在 CRM 侧取消后重新导入"
                }
                onClick={() => keyMutation.mutate(!customer.is_key_customer)}
              >
                <Star className={cn("size-3.5", customer.is_key_customer ? "fill-current" : "")} />
                {customer.is_key_customer ? "取消标记" : "标为重点"}
              </Button>
            </div>

            <div className="flex items-center justify-between text-[13px]">
              <span className="text-muted-foreground">待跟进事项</span>
              <Link
                to={`/follow-ups?customer_id=${customer.id}`}
                className="font-medium text-primary underline-offset-2 hover:underline"
              >
                {customer.open_follow_up_count} 条
              </Link>
            </div>

            <div className="flex items-center justify-between text-[13px]">
              <span className="text-muted-foreground">走访记录</span>
              <span className="font-medium tabular-nums">{customer.visit_count} 条</span>
            </div>
          </CardContent>
        </Card>
      </div>

      {/* 板块区 */}
      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>所属板块</CardTitle>
          <span className="text-[12px] text-muted-foreground">
            主归属高亮；加板块不会改变主归属
          </span>
        </CardHeader>
        <CardContent className="flex flex-col gap-2">
          {customer.sectors.length === 0 ? (
            <p className="rounded-md border border-dashed border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
              该客户尚未归类。从下方选择板块加入后，归类结果立即生效。
            </p>
          ) : (
            <div className="flex flex-wrap items-center gap-1.5">
              {customer.sectors.map((sector) => (
                <span
                  key={sector.sector_id}
                  className={cn(
                    "inline-flex items-center gap-1.5 rounded-md border px-2 py-1 text-[12.5px]",
                    sector.is_active
                      ? sector.is_primary
                        ? "border-primary/35 bg-secondary font-medium text-secondary-foreground"
                        : "border-border bg-background text-foreground/80"
                      : "border-dashed border-border text-muted-foreground",
                  )}
                >
                  {sector.color && sector.is_active ? (
                    <span
                      aria-hidden
                      className="size-2 shrink-0 rounded-full"
                      style={{ backgroundColor: sector.color }}
                    />
                  ) : null}
                  <span className={sector.is_active ? "" : "line-through"}>{sector.name}</span>

                  {sector.is_active ? (
                    <>
                      {sector.is_primary ? (
                        <Badge variant="secondary" className="px-1 py-0 text-[11px]">
                          主归属
                        </Badge>
                      ) : (
                        <button
                          type="button"
                          className="text-[11.5px] text-primary underline-offset-2 hover:underline"
                          disabled={primaryMutation.isPending}
                          onClick={() => primaryMutation.mutate(sector.sector_id)}
                        >
                          设为主
                        </button>
                      )}
                      <button
                        type="button"
                        aria-label={`将 ${sector.name} 移出`}
                        className="rounded-sm p-0.5 text-muted-foreground transition-colors hover:text-destructive"
                        onClick={() =>
                          setPendingRemove({
                            sectorId: sector.sector_id,
                            name: sector.name,
                            isPrimary: sector.is_primary,
                          })
                        }
                      >
                        <X className="size-3" />
                      </button>
                    </>
                  ) : (
                    <span className="text-[11.5px]">已删除</span>
                  )}
                </span>
              ))}
            </div>
          )}

          {availableSectors.length > 0 ? (
            <div className="flex items-center gap-2">
              <Select
                className="w-[220px]"
                value={addSectorId === "" ? "" : String(addSectorId)}
                onChange={(event) =>
                  setAddSectorId(event.target.value === "" ? "" : Number(event.target.value))
                }
                aria-label="选择要加入的板块"
              >
                <option value="">选择板块…</option>
                {availableSectors.map((sector) => (
                  <option key={sector.id} value={sector.id}>
                    {sector.name}
                  </option>
                ))}
              </Select>
              <Button
                variant="outline"
                size="sm"
                disabled={addSectorId === "" || assignMutation.isPending}
                onClick={() => addSectorId !== "" && assignMutation.mutate(addSectorId)}
              >
                <Plus className="size-3.5" />
                加入板块
              </Button>
            </div>
          ) : (
            <p className="text-[12px] text-muted-foreground">已归属全部板块。</p>
          )}
        </CardContent>
      </Card>

      {/* 走访时间线 */}
      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>走访记录</CardTitle>
          <Button variant="ghost" size="sm" className="ml-auto" asChild>
            <Link to={`/visits/create?customer_id=${customer.id}`}>
              <Plus className="size-3.5" />
              记录走访
            </Link>
          </Button>
        </CardHeader>
        <CardContent>
          {visitsQuery.isLoading ? (
            <div className="flex flex-col gap-2">
              {[0, 1].map((index) => (
                <Skeleton key={index} className="h-16" />
              ))}
            </div>
          ) : visits.length === 0 ? (
            <StateBlock
              icon={ClipboardList}
              title="暂无走访记录"
              description={
                customer.visit_count === 0 && customer.last_visit_date === null
                  ? "该客户还没有任何走访记录，距今天数按建档日期计算并标注。"
                  : "暂无走访记录。"
              }
              action={
                <Button size="sm" asChild>
                  <Link to={`/visits/create?customer_id=${customer.id}`}>
                    <Plus className="size-3.5" />
                    记录走访
                  </Link>
                </Button>
              }
            />
          ) : (
            <ol className="relative flex flex-col gap-2 border-l border-border pl-4">
              {visits.map((visit) => (
                <VisitTimelineItem key={visit.id} visit={visit} />
              ))}
              {visitsQuery.data && visitsQuery.data.total > visits.length ? (
                <li className="text-[12.5px] text-muted-foreground">
                  仅显示最近 {visits.length} 条，
                  <Link
                    to={`/visits?customer_id=${customer.id}`}
                    className="text-primary underline-offset-2 hover:underline"
                  >
                    查看全部 {visitsQuery.data.total} 条
                  </Link>
                </li>
              ) : null}
            </ol>
          )}
        </CardContent>
      </Card>

      {/* 备注区 */}
      <Card>
        <CardHeader className="flex-row items-center gap-2">
          <CardTitle>本地备注</CardTitle>
          <span className="text-[12px] text-muted-foreground">导入 CRM 数据时不会被覆盖</span>
          {noteEditing ? (
            <div className="ml-auto flex items-center gap-1.5">
              <Button
                variant="ghost"
                size="sm"
                disabled={noteMutation.isPending}
                onClick={() => {
                  setNoteEditing(false);
                  setNoteDraft(customer.local_note ?? "");
                }}
              >
                取消
              </Button>
              <Button
                size="sm"
                disabled={noteMutation.isPending}
                onClick={() => noteMutation.mutate(noteDraft)}
              >
                保存
              </Button>
            </div>
          ) : (
            <Button variant="ghost" size="sm" className="ml-auto" onClick={() => setNoteEditing(true)}>
              <Pencil className="size-3.5" />
              编辑
            </Button>
          )}
        </CardHeader>
        <CardContent>
          {noteEditing ? (
            <Textarea
              value={noteDraft}
              onChange={(event) => setNoteDraft(event.target.value)}
              maxLength={500}
              placeholder="记录该客户的背景、决策链、注意事项…"
            />
          ) : (
            <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-foreground/85">
              {customer.local_note || <span className="text-muted-foreground">暂无备注</span>}
            </p>
          )}
        </CardContent>
      </Card>

      {/* 商机区（M3 填充）—— 默认在途，可切「含已结束」 */}
      <Card>
        <CardHeader className="flex-row flex-wrap items-center gap-x-2 gap-y-1.5">
          <CardTitle className="flex items-center gap-1.5">
            <Target className="size-3.5" />
            商机
          </CardTitle>
          <span className="text-[12px] text-muted-foreground">
            {includeClosedOpp
              ? `共 ${opportunitiesQuery.data?.total ?? 0} 条`
              : `在途 ${customer.opportunity_count} 条`}
          </span>
          <label className="flex cursor-pointer items-center gap-1.5 text-[12px] text-foreground/80">
            <input
              type="checkbox"
              className="size-3.5 accent-[var(--primary)]"
              checked={includeClosedOpp}
              onChange={(event) => setIncludeClosedOpp(event.target.checked)}
            />
            含已结束
          </label>
          <Button variant="outline" size="sm" className="ml-auto" asChild>
            {/* 客户带入走 URL 参数，新增页据此预填客户与该客户的经理 */}
            <Link to={`/opportunities/create?customer_id=${customer.id}`}>
              <Plus className="size-3.5" />
              新增商机
            </Link>
          </Button>
        </CardHeader>
        <CardContent>
          {opportunitiesQuery.isLoading ? (
            <div className="flex flex-col gap-1.5">
              <Skeleton className="h-8" />
              <Skeleton className="h-8" />
            </div>
          ) : opportunitiesQuery.isError ? (
            <p className="flex items-center gap-2 rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2 text-[12.5px] text-destructive">
              <AlertTriangle className="size-3.5 shrink-0" />
              商机列表加载失败。
              <button
                type="button"
                className="underline underline-offset-2"
                onClick={() => void opportunitiesQuery.refetch()}
              >
                重试
              </button>
            </p>
          ) : (opportunitiesQuery.data?.items.length ?? 0) === 0 ? (
            <p className="rounded-md border border-dashed border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
              该客户暂无商机。走访中发现的销售机会可点右上角「新增商机」录入。
            </p>
          ) : (
            <ul className="flex flex-col gap-1.5">
              {opportunitiesQuery.data?.items.map((item) => (
                <li
                  key={item.id}
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border bg-card px-3 py-2"
                >
                  <OpportunityStageBadge stage={item.stage} />
                  <Link
                    to={`/opportunities/${item.id}`}
                    className="min-w-0 flex-1 truncate text-[13px] font-medium underline-offset-2 hover:underline"
                    title={item.title}
                  >
                    {item.title}
                  </Link>
                  <span className="shrink-0 text-[12.5px]">
                    <AmountCell value={item.est_amount} />
                  </span>
                  <span
                    className={cn(
                      "w-[104px] shrink-0 text-right text-[12px] tabular-nums",
                      item.action_overdue_days !== null
                        ? "font-medium text-destructive"
                        : item.action_is_today
                          ? "font-medium text-orange-700"
                          : "text-muted-foreground",
                    )}
                    title="下一步行动日期"
                  >
                    {item.action_overdue_days !== null
                      ? `超期 ${item.action_overdue_days} 天`
                      : formatDate(item.next_action_date)}
                  </span>
                </li>
              ))}
              {(opportunitiesQuery.data?.total ?? 0) > (opportunitiesQuery.data?.items.length ?? 0) ? (
                <li className="text-[12.5px] text-muted-foreground">
                  仅显示前 {opportunitiesQuery.data?.items.length ?? 0} 条，
                  <Link
                    to={`/opportunities/list?customer_id=${customer.id}`}
                    className="text-primary underline-offset-2 hover:underline"
                  >
                    查看全部 {opportunitiesQuery.data?.total} 条
                  </Link>
                </li>
              ) : null}
            </ul>
          )}
        </CardContent>
      </Card>

      {/* BEIK 画像 —— 仍为占位，中性文案、无可点击入口 */}
      <Card className="opacity-80">
        <CardHeader>
          <CardTitle className="flex items-center gap-1.5 text-muted-foreground">
            <ImageOff className="size-3.5" />
            BEIK 画像
          </CardTitle>
        </CardHeader>
        <CardContent>
          <p className="text-[12.5px] leading-relaxed text-muted-foreground">
            暂无画像。画像分析将在后续版本接入。
          </p>
        </CardContent>
      </Card>

      {/* 移出板块确认 */}
      <ConfirmDialog
        open={pendingRemove !== null}
        onOpenChange={(open) => {
          if (open) return;
          setPendingRemove(null);
          setNewPrimaryId("");
        }}
        tone="destructive"
        title={`移出板块「${pendingRemove?.name ?? ""}」`}
        description={
          pendingRemove?.isPrimary && otherSectors.length > 0
            ? "移出的是当前主归属，该客户仍有其它板块，必须指定新的主归属。未选择时不会变更任何数据。"
            : "移出后该客户将不再属于该板块。"
        }
        confirmLabel="确认移出"
        pending={removeMutation.isPending}
        onConfirm={() => {
          if (!pendingRemove) return;
          const needNewPrimary = pendingRemove.isPrimary && otherSectors.length > 0;
          removeMutation.mutate({
            sectorId: pendingRemove.sectorId,
            newPrimary: needNewPrimary ? (newPrimaryId === "" ? null : newPrimaryId) : null,
          });
        }}
      >
        {pendingRemove?.isPrimary && otherSectors.length > 0 ? (
          <div className="flex flex-col gap-1.5">
            <label htmlFor="new-primary" className="text-[13px] font-medium">
              新主归属
            </label>
            <Select
              id="new-primary"
              value={newPrimaryId === "" ? "" : String(newPrimaryId)}
              onChange={(event) =>
                setNewPrimaryId(event.target.value === "" ? "" : Number(event.target.value))
              }
            >
              <option value="">请选择…</option>
              {otherSectors.map((sector) => (
                <option key={sector.sector_id} value={sector.sector_id}>
                  {sector.name}
                </option>
              ))}
            </Select>
          </div>
        ) : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        tone="destructive"
        title="删除客户"
        description={`即将删除「${customer.name}」。若该客户已有走访记录或跟进事项，系统会拒绝删除并提示先处理关联数据。`}
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => deleteMutation.mutate()}
      />
    </div>
  );
}

// ============================================================
// 局部组件
// ============================================================

function Field({
  label,
  value,
  className,
}: {
  label: string;
  value: string | null | undefined;
  className?: string;
}) {
  return (
    <div className={cn("min-w-0", className)}>
      <dt className="text-[12px] text-muted-foreground">{label}</dt>
      <dd className="truncate text-[13px]" title={value ?? undefined}>
        {value || <span className="text-muted-foreground">—</span>}
      </dd>
    </div>
  );
}

function VisitTimelineItem({ visit }: { visit: VisitListItem }) {
  return (
    <li className="relative">
      <span
        aria-hidden
        className="absolute -left-[21px] top-1.5 size-2 rounded-full border-2 border-background bg-primary"
      />
      <Link
        to={`/visits/${visit.id}`}
        className="block rounded-md border border-border bg-card px-3 py-2 transition-colors hover:bg-accent/50"
      >
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="text-[13px] font-medium tabular-nums">{formatDate(visit.visit_date)}</span>
          <span className="text-[12px] text-muted-foreground">
            我方：{visit.our_participants.join("、") || "—"}
          </span>
          <span className="text-[12px] text-muted-foreground">负责人：{visit.owner_manager_name ?? "未分配"}</span>
          {visit.follow_up_count > 0 ? (
            <Badge variant="outline" className="border-border bg-muted">
              跟进 {visit.follow_up_count}
            </Badge>
          ) : null}
        </div>
        <p className="mt-1 line-clamp-2 text-[12.5px] leading-relaxed text-foreground/80">
          {visit.summary}
        </p>
      </Link>
    </li>
  );
}

function DetailSkeleton() {
  return (
    <div className="flex flex-col gap-3">
      <Skeleton className="h-10 w-72" />
      <div className="grid gap-3 lg:grid-cols-3">
        <Skeleton className="h-40 lg:col-span-2" />
        <Skeleton className="h-40" />
      </div>
      <Skeleton className="h-28" />
      <Skeleton className="h-48" />
    </div>
  );
}
