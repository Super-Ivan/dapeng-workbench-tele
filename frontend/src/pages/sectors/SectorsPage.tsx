import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Building2,
  ChevronRight,
  Layers,
  Loader2,
  Pencil,
  Plus,
  RotateCcw,
  Star,
  Trash2,
} from "lucide-react";
import { useMemo, useState, type DragEvent } from "react";
import { Link } from "react-router-dom";

import { customerApi, type CustomerListItem, type CustomerListParams } from "@/api/customers";
import { sectorApi, type Sector, type SectorDeleteImpact } from "@/api/sectors";
import { KeyCustomerBadge } from "@/components/common/badges";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 拖拽载荷的 MIME 类型。自定义类型而非 text/plain，避免与浏览器默认的文本拖拽混淆。 */
const DRAG_MIME = "application/x-workbench-customer";

/** 「未归类」虚拟板块的 id。不是真实板块，用于承接「拖出去」这个动作。 */
const UNCLASSIFIED_ID = -1;

/**
 * 板块经营页。
 *
 * 布局对齐 m2a §3.2：左侧板块卡片（含客户数/重点客户数），右侧选中板块的客户表格。
 *
 * **拖拽语义唯一化**（m2a §4.1）：拖拽**只做加关联**，绝不隐含改主归属。
 * 这条约束对界面是有代价的 —— 用户把客户拖到新板块后，主归属不会跟着变，
 * 可能觉得「没生效」。因此右侧表格里主归属一列始终可见，并在拖拽完成后给明确提示。
 *
 * 拖到「未归类」＝ 移出全部板块。实现上必须先移非主归属、再移主归属：
 * 反过来的话，移除主归属时仍有其它归属存在，后端会要求提供新主归属而拒绝。
 */
export function SectorsPage() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const [selectedSectorId, setSelectedSectorId] = useState<number | null>(null);
  const [includeInactive, setIncludeInactive] = useState(false);
  const [dragging, setDragging] = useState<CustomerListItem | null>(null);
  const [dragOverSectorId, setDragOverSectorId] = useState<number | null>(null);

  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Sector | null>(null);
  const [draft, setDraft] = useState({ name: "", description: "", color: "", sort_order: "" });
  const [formError, setFormError] = useState<string | null>(null);
  const [deleteImpact, setDeleteImpact] = useState<SectorDeleteImpact | null>(null);

  const sectorsQuery = useQuery({
    queryKey: ["sectors", { includeInactive }],
    queryFn: () => sectorApi.list(includeInactive),
  });

  const activeSectorId = selectedSectorId ?? sectorsQuery.data?.[0]?.id ?? null;
  const isUnclassifiedView = activeSectorId === UNCLASSIFIED_ID;

  /**
   * 客户列表入参 —— 「指定板块」与「未归类」**二选一**，绝不并列下发。
   *
   * `UNCLASSIFIED_ID = -1` 不是真实板块 id。此前它同时以 `sector_ids=[-1]` 与
   * `unclassified=true` 下发，后端把两者 AND 起来得到 `sector_id = -1 AND sector_id IS NULL`
   * —— 恒为空集，于是「未归类」视图永远显示 0 家。选中未归类时只传 `unclassified`。
   */
  const customersParams: CustomerListParams | null = useMemo(() => {
    if (activeSectorId === null) return null;
    if (activeSectorId === UNCLASSIFIED_ID) {
      return { page: 1, page_size: 100, unclassified: true };
    }
    return { page: 1, page_size: 100, sector_ids: [activeSectorId] };
  }, [activeSectorId]);

  const customersQuery = useQuery({
    // queryKey 与实际入参同源：此前写的是 `sector_id` 单数、且不含 `unclassified`，
    // 会让「未归类」与真实板块共用同一个缓存键（切来切去时拿到对方的数据）。
    queryKey: ["customers", customersParams],
    queryFn: () => customerApi.list(customersParams ?? {}),
    enabled: customersParams !== null,
  });

  const unclassifiedCountQuery = useQuery({
    queryKey: ["customers", "unclassified-count"],
    queryFn: () => customerApi.list({ page: 1, page_size: 1, unclassified: true }),
  });

  function invalidate() {
    void queryClient.invalidateQueries({ queryKey: ["sectors"] });
    void queryClient.invalidateQueries({ queryKey: ["customers"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
  }

  /** 拖拽落点：把客户加进目标板块（或从全部板块中移出）。 */
  const dropMutation = useMutation({
    mutationFn: async ({ customer, targetSectorId }: { customer: CustomerListItem; targetSectorId: number }) => {
      if (targetSectorId === UNCLASSIFIED_ID) {
        // 先移非主归属，最后移主归属 —— 顺序反了会触发「必须指定新主归属」的拒绝
        const ordered = [
          ...customer.sectors.filter((sector) => !sector.is_primary),
          ...customer.sectors.filter((sector) => sector.is_primary),
        ];
        for (const sector of ordered) {
          await customerApi.removeSector(customer.id, sector.sector_id, null);
        }
        return `已将「${customer.name}」移出全部板块`;
      }

      const already = customer.sectors.some((sector) => sector.sector_id === targetSectorId);
      if (already) return `「${customer.name}」已在该板块中`;

      await customerApi.assignSector(customer.id, targetSectorId);
      return `已把「${customer.name}」加入板块`;
    },
    onSuccess: (message) => {
      toast.success(message);
      invalidate();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "操作失败，请重试"),
    onSettled: () => {
      setDragging(null);
      setDragOverSectorId(null);
    },
  });

  const saveMutation = useMutation({
    mutationFn: async () => {
      const payload = {
        name: draft.name.trim(),
        description: draft.description.trim() || null,
        color: draft.color.trim() || null,
        sort_order: draft.sort_order === "" ? null : Number(draft.sort_order),
      };
      if (editing) return sectorApi.update(editing.id, payload);
      return sectorApi.create(payload);
    },
    onSuccess: () => {
      toast.success(editing ? "板块已更新" : "板块已创建");
      setFormOpen(false);
      setEditing(null);
      invalidate();
    },
    onError: (err) => {
      if (err instanceof ApiError) {
        setFormError(err.detail);
        return;
      }
      setFormError("保存失败，请重试");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => sectorApi.remove(id),
    onSuccess: (impact) => {
      toast.success(
        `板块「${impact.sector_name}」已删除` +
          (impact.primary_customer_count > 0
            ? `，已重算 ${impact.primary_customer_count} 位客户的主归属`
            : ""),
      );
      setDeleteImpact(null);
      invalidate();
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "删除失败");
      setDeleteImpact(null);
    },
  });

  const restoreMutation = useMutation({
    mutationFn: (id: number) => sectorApi.restore(id),
    onSuccess: (sector) => {
      toast.info(`板块「${sector.name}」已恢复。原主归属不会自动恢复，需要时可手工重设。`);
      invalidate();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "恢复失败"),
  });

  const sectors = sectorsQuery.data ?? [];
  const activeSector = useMemo(
    () => sectors.find((sector) => sector.id === activeSectorId) ?? null,
    [sectors, activeSectorId],
  );
  const customers = customersQuery.data?.items ?? [];

  function openCreate() {
    setEditing(null);
    setDraft({
      name: "",
      description: "",
      color: "",
      sort_order: String((sectors[sectors.length - 1]?.sort_order ?? 0) + 10),
    });
    setFormError(null);
    setFormOpen(true);
  }

  function openEdit(sector: Sector) {
    setEditing(sector);
    setDraft({
      name: sector.name,
      description: sector.description ?? "",
      color: sector.color ?? "",
      sort_order: String(sector.sort_order),
    });
    setFormError(null);
    setFormOpen(true);
  }

  async function askDelete(sector: Sector) {
    try {
      // 影响面要在用户点确认**之前**拿到，所以是先 GET 再弹窗，而不是等 DELETE 的响应
      setDeleteImpact(await sectorApi.deleteImpact(sector.id));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.detail : "获取影响面失败");
    }
  }

  function handleDrop(event: DragEvent, targetSectorId: number) {
    event.preventDefault();
    const customer = dragging;
    setDragOverSectorId(null);
    if (!customer) return;
    if (targetSectorId !== UNCLASSIFIED_ID && customer.sectors.some((s) => s.sector_id === targetSectorId)) {
      setDragging(null);
      toast.info(`「${customer.name}」已在该板块中`);
      return;
    }
    dropMutation.mutate({ customer, targetSectorId });
  }

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title="板块经营"
        subtitle={
          <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <span>左侧为板块，右侧为该板块下的客户。把客户行拖到板块卡片上即可加入；拖到「未归类」则移出全部板块。</span>
            <span className="inline-flex items-center gap-1 text-muted-foreground">
              <AlertTriangle className="size-3" />
              触屏设备无原生拖拽，请在客户详情页维护归属
            </span>
          </span>
        }
        actions={
          <>
            <label className="flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-input bg-background px-2.5 text-[13px] shadow-xs">
              <input
                type="checkbox"
                className="size-3.5 accent-[var(--primary)]"
                checked={includeInactive}
                onChange={(event) => setIncludeInactive(event.target.checked)}
              />
              显示已删除
            </label>
            <Button size="sm" onClick={openCreate}>
              <Plus className="size-3.5" />
              添加板块
            </Button>
          </>
        }
      />

      <div className="grid gap-3 lg:grid-cols-[280px_1fr]">
        {/* 左：板块列表 */}
        <div className="flex flex-col gap-1.5">
          {sectorsQuery.isLoading ? (
            [0, 1, 2, 3, 4, 5, 6].map((index) => <Skeleton key={index} className="h-[62px]" />)
          ) : sectors.length === 0 ? (
            <StateBlock
              icon={Layers}
              title="尚未定义板块"
              description="板块是客户归类与经营分析的基础，先添加一个。"
              action={
                <Button size="sm" onClick={openCreate}>
                  <Plus className="size-3.5" />
                  添加板块
                </Button>
              }
            />
          ) : (
            <>
              {sectors.map((sector) => (
                <SectorCard
                  key={sector.id}
                  sector={sector}
                  selected={sector.id === activeSectorId}
                  dragOver={dragOverSectorId === sector.id}
                  onSelect={() => setSelectedSectorId(sector.id)}
                  onEdit={() => openEdit(sector)}
                  onDelete={() => void askDelete(sector)}
                  onRestore={() => restoreMutation.mutate(sector.id)}
                  onDragOver={(event) => {
                    event.preventDefault();
                    setDragOverSectorId(sector.id);
                  }}
                  onDragLeave={() => setDragOverSectorId((current) => (current === sector.id ? null : current))}
                  onDrop={(event) => handleDrop(event, sector.id)}
                />
              ))}

              {/* 未归类落点：既是视图入口，也是「移出全部」的拖拽目标 */}
              <button
                type="button"
                onClick={() => setSelectedSectorId(UNCLASSIFIED_ID)}
                onDragOver={(event) => {
                  event.preventDefault();
                  setDragOverSectorId(UNCLASSIFIED_ID);
                }}
                onDragLeave={() =>
                  setDragOverSectorId((current) => (current === UNCLASSIFIED_ID ? null : current))
                }
                onDrop={(event) => handleDrop(event, UNCLASSIFIED_ID)}
                className={cn(
                  "flex flex-col gap-1 rounded-lg border border-dashed px-3 py-2.5 text-left transition-colors",
                  activeSectorId === UNCLASSIFIED_ID
                    ? "border-primary/40 bg-secondary"
                    : "border-border bg-muted/25 hover:bg-accent/60",
                  dragOverSectorId === UNCLASSIFIED_ID ? "border-primary bg-secondary ring-2 ring-primary/25" : "",
                )}
              >
                <span className="flex items-center gap-1.5 text-[13px] font-medium">
                  <Building2 className="size-3.5 text-muted-foreground" />
                  未归类
                </span>
                <span className="text-[12px] text-muted-foreground">
                  {unclassifiedCountQuery.data?.total ?? "—"} 家客户尚无有效归属
                </span>
                <span className="text-[11.5px] text-muted-foreground">拖到此处可移出全部板块</span>
              </button>
            </>
          )}
        </div>

        {/* 右：客户表格 */}
        <div className="flex min-w-0 flex-col gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[13px] font-semibold">
              {isUnclassifiedView ? "未归类客户" : (activeSector?.name ?? "选择板块")}
            </h3>
            {activeSector?.description ? (
              <span className="text-[12px] text-muted-foreground">{activeSector.description}</span>
            ) : null}
            {activeSectorId !== null ? (
              <Badge variant="outline" className="border-border bg-muted text-muted-foreground">
                {customersQuery.data?.total ?? 0} 家
              </Badge>
            ) : null}
            {dragging ? (
              <span className="ml-auto text-[12px] text-primary">
                正在拖动「{dragging.name}」，拖到左侧板块卡片上放开
              </span>
            ) : null}
          </div>

          {activeSectorId === null ? (
            <StateBlock icon={Layers} title="请选择左侧任一板块" description="选中后这里会显示该板块下的客户。" />
          ) : customersQuery.isLoading ? (
            <div className="flex flex-col gap-2">
              {[0, 1, 2, 3, 4].map((index) => (
                <Skeleton key={index} className="h-9" />
              ))}
            </div>
          ) : customers.length === 0 ? (
            <StateBlock
              icon={Building2}
              title={isUnclassifiedView ? "没有未归类客户" : "该板块暂无客户"}
              description={
                isUnclassifiedView
                  ? "所有客户都已有有效板块归属。"
                  : "可从左侧「未归类」中把客户行拖到本板块卡片上添加。"
              }
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-6" />
                  <TableHead>客户名称</TableHead>
                  <TableHead>板块归属</TableHead>
                  <TableHead>客户经理</TableHead>
                  <TableHead className="w-[68px]">重点</TableHead>
                  <TableHead className="w-[104px]">最近走访</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {customers.map((customer) => (
                  <TableRow
                    key={customer.id}
                    draggable
                    onDragStart={(event) => {
                      event.dataTransfer.setData(DRAG_MIME, String(customer.id));
                      event.dataTransfer.effectAllowed = "move";
                      setDragging(customer);
                    }}
                    onDragEnd={() => {
                      setDragging(null);
                      setDragOverSectorId(null);
                    }}
                    className={cn("cursor-grab active:cursor-grabbing", dragging?.id === customer.id ? "opacity-45" : "")}
                  >
                    <TableCell className="pr-0 text-muted-foreground">⠿</TableCell>
                    <TableCell className="max-w-[260px]">
                      <Link
                        to={`/customers/${customer.id}`}
                        className="block truncate font-medium underline-offset-2 hover:underline"
                        title={customer.name}
                      >
                        {customer.name}
                      </Link>
                    </TableCell>
                    <TableCell className="text-[12.5px] text-muted-foreground">
                      {customer.sectors.length === 0
                        ? "未归类"
                        : customer.sectors.map((sector) => (
                            <span
                              key={sector.sector_id}
                              className={cn(
                                "mr-1 inline-flex items-center gap-0.5",
                                sector.is_primary ? "font-medium text-foreground" : "",
                              )}
                            >
                              {sector.is_primary ? <Star className="size-2.5 fill-current text-amber-600" /> : null}
                              {sector.name}
                            </span>
                          ))}
                    </TableCell>
                    <TableCell className="text-muted-foreground">{customer.manager_name ?? "未分配"}</TableCell>
                    <TableCell>
                      <KeyCustomerBadge
                        isKeyCustomer={customer.is_key_customer}
                        source={customer.key_customer_source}
                      />
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {formatDate(customer.last_visit_date, "无记录")}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}

          {customersQuery.data && customersQuery.data.total > customers.length ? (
            <p className="text-[12.5px] text-muted-foreground">
              仅显示前 {customers.length} 条，
              <Link
                to={isUnclassifiedView ? "/customers/unclassified" : `/customers?sector_ids=${activeSectorId}`}
                className="text-primary underline-offset-2 hover:underline"
              >
                去客户列表查看全部
              </Link>
            </p>
          ) : null}
        </div>
      </div>

      {/* 新增 / 编辑板块 */}
      <Dialog
        open={formOpen}
        onOpenChange={(open) => {
          setFormOpen(open);
          if (!open) {
            setEditing(null);
            setFormError(null);
          }
        }}
      >
        <DialogContent size="sm">
          <DialogHeader>
            <DialogTitle>{editing ? "编辑板块" : "添加板块"}</DialogTitle>
          </DialogHeader>

          <div className="flex flex-col gap-3">
            <FormField
              label="板块名称"
              htmlFor="sector-name"
              required
              hint="名称不可与已有板块（含已删除的）重复"
              error={formError}
            >
              <Input
                id="sector-name"
                value={draft.name}
                onChange={(event) => {
                  setDraft({ ...draft, name: event.target.value });
                  setFormError(null);
                }}
                maxLength={50}
                autoFocus
                aria-invalid={Boolean(formError)}
              />
            </FormField>

            <FormField label="说明" htmlFor="sector-description">
              <Textarea
                id="sector-description"
                value={draft.description}
                onChange={(event) => setDraft({ ...draft, description: event.target.value })}
                maxLength={200}
                className="min-h-[56px]"
              />
            </FormField>

            <div className="grid grid-cols-2 gap-3">
              <FormField label="标识色" htmlFor="sector-color" hint="用于看板与标签">
                <div className="flex items-center gap-2">
                  <input
                    id="sector-color"
                    type="color"
                    value={/^#[0-9a-fA-F]{6}$/.test(draft.color) ? draft.color : "#185fa5"}
                    onChange={(event) => setDraft({ ...draft, color: event.target.value })}
                    className="size-8 shrink-0 cursor-pointer rounded-md border border-input bg-background p-0.5"
                  />
                  <Input
                    value={draft.color}
                    onChange={(event) => setDraft({ ...draft, color: event.target.value })}
                    placeholder="#185fa5"
                    maxLength={20}
                    className="font-mono"
                  />
                </div>
              </FormField>

              <FormField label="排序" htmlFor="sector-sort" hint="数字越小越靠前">
                <Input
                  id="sector-sort"
                  type="number"
                  value={draft.sort_order}
                  onChange={(event) => setDraft({ ...draft, sort_order: event.target.value })}
                />
              </FormField>
            </div>
          </div>

          <DialogFooter>
            <Button variant="outline" size="sm" onClick={() => setFormOpen(false)}>
              取消
            </Button>
            <Button
              size="sm"
              disabled={saveMutation.isPending || !draft.name.trim()}
              onClick={() => saveMutation.mutate()}
            >
              {saveMutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {editing ? "保存" : "创建"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* 删除影响面确认 */}
      <ConfirmDialog
        open={deleteImpact !== null}
        onOpenChange={(open) => (open ? undefined : setDeleteImpact(null))}
        tone="destructive"
        title={`删除板块「${deleteImpact?.sector_name ?? ""}」`}
        description={
          deleteImpact
            ? [
                `该板块下有 ${deleteImpact.customer_count} 个客户关联。`,
                deleteImpact.primary_customer_count > 0
                  ? `其中 ${deleteImpact.primary_customer_count} 位客户以它为主归属，删除后主归属会被自动重算为该客户剩余板块中排序最靠前的一个。`
                  : "没有客户以它为主归属，因此不会触发主归属重算。",
                "板块为软删除：关联数据保留，恢复板块后客户归属会自动重新出现（但不会自动恢复原主归属）。",
              ].join("\n")
            : ""
        }
        confirmLabel="确认删除"
        pending={deleteMutation.isPending}
        onConfirm={() => deleteImpact && deleteMutation.mutate(deleteImpact.sector_id)}
      />
    </div>
  );
}

// ============================================================
// 板块卡片
// ============================================================

function SectorCard({
  sector,
  selected,
  dragOver,
  onSelect,
  onEdit,
  onDelete,
  onRestore,
  onDragOver,
  onDragLeave,
  onDrop,
}: {
  sector: Sector;
  selected: boolean;
  dragOver: boolean;
  onSelect: () => void;
  onEdit: () => void;
  onDelete: () => void;
  onRestore: () => void;
  onDragOver: (event: DragEvent) => void;
  onDragLeave: () => void;
  onDrop: (event: DragEvent) => void;
}) {
  return (
    <div
      onDragOver={sector.is_active ? onDragOver : undefined}
      onDragLeave={sector.is_active ? onDragLeave : undefined}
      onDrop={sector.is_active ? onDrop : undefined}
      className={cn(
        "group flex flex-col gap-1 rounded-lg border px-3 py-2.5 transition-colors",
        sector.is_active ? "bg-card" : "border-dashed bg-muted/25 opacity-75",
        selected ? "border-primary/40 ring-1 ring-primary/25" : "border-border",
        dragOver ? "border-primary bg-secondary ring-2 ring-primary/30" : "",
      )}
    >
      <button type="button" onClick={onSelect} className="flex items-center gap-2 text-left">
        {sector.color ? (
          <span
            aria-hidden
            className={cn("size-2.5 shrink-0 rounded-full", sector.is_active ? "" : "grayscale")}
            style={{ backgroundColor: sector.color }}
          />
        ) : null}
        <span
          className={cn(
            "min-w-0 flex-1 truncate text-[13px] font-medium",
            sector.is_active ? "" : "text-muted-foreground line-through",
          )}
        >
          {sector.name}
        </span>
      </button>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[12px] text-muted-foreground">
        <span>
          客户 <span className="font-medium tabular-nums text-foreground/80">{sector.customer_count}</span>
        </span>
        <span>
          重点 <span className="font-medium tabular-nums text-amber-700">{sector.key_customer_count}</span>
        </span>
      </div>

      {/*
        支撑视图入口：客户主数据降为「客户管理」（原「主要客户」）后，板块是进入它的主要路径之一
        （radar-restructure §4.1）。刻意做成常驻链接而非 hover 才浮现的操作，
        因为它是**导航**，不是维护动作 —— 与下面的编辑/删除区分开。
      */}
      <Link
        to={`/customers?sector_ids=${sector.id}`}
        className="inline-flex w-fit items-center gap-0.5 text-[12px] text-muted-foreground underline-offset-2 transition-colors hover:text-primary hover:underline"
        title={`查看「${sector.name}」板块的客户管理`}
      >
        查看客户管理
        <ChevronRight className="size-3" />
      </Link>

      <div className="flex items-center gap-0.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100">
        {sector.is_active ? (
          <>
            <Button variant="ghost" size="icon" className="size-6" title="编辑" onClick={onEdit}>
              <Pencil className="size-3" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="size-6 text-destructive hover:bg-destructive/10"
              title="删除"
              onClick={onDelete}
            >
              <Trash2 className="size-3" />
            </Button>
          </>
        ) : (
          <Button variant="ghost" size="sm" className="h-6 px-1.5 text-[12px]" onClick={onRestore}>
            <RotateCcw className="size-3" />
            恢复
          </Button>
        )}
      </div>
    </div>
  );
}
