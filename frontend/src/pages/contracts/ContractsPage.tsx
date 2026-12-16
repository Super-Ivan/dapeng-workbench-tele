import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Archive,
  FileDown,
  FileUp,
  Info,
  Link2Off,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  ScrollText,
  XCircle,
  Zap,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import {
  contractApi,
  type ContractWindow,
  type ExistingContract,
  type ExistingContractInput,
  type ExistingContractStatus,
  type ImportResult,
  type Ownership,
} from "@/api/contracts";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Pagination } from "@/components/common/Pagination";
import { MonitorViewTabs } from "@/components/monitor/MonitorViewTabs";
import { Badge } from "@/components/ui/badge";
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
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { dueOffsetText, formatDate } from "@/lib/format";
import { useDebounced } from "@/lib/hooks";
import { cn } from "@/lib/utils";

/** 状态筛选含 `all`（后端显式哨兵值：查询串构造器不发送空串，缺省即 active）。 */
type StatusFilter = ExistingContractStatus | "all";

const STATUS_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: "active", label: "在履约" },
  { value: "lost", label: "已丢单" },
  { value: "archived", label: "已停用" },
  { value: "all", label: "全部状态" },
];

const WINDOW_OPTIONS: { value: ContractWindow; label: string }[] = [
  { value: "all", label: "全部到期窗口" },
  { value: "due30", label: "30 天内到期" },
  { value: "due90", label: "90 天内到期" },
  { value: "overdue", label: "已过期" },
];

/** 归属筛选（m6 §3.2 V1.1）：不传 = 全部（后端 ownership=None 不过滤）。 */
const OWNERSHIP_OPTIONS: { value: Ownership; label: string }[] = [
  { value: "ours", label: "我方合同" },
  { value: "competitor", label: "竞对合同" },
];

/** 台账行 → PUT 载荷（快速状态变更时复用行内既有值，不改其他字段）。 */
function rowToInput(row: ExistingContract, status?: ExistingContractStatus): ExistingContractInput {
  return {
    customer_name: row.customer_name,
    contract_name: row.contract_name,
    project_id: row.project_id,
    amount: row.amount,
    signed_date: row.signed_date,
    expiry_date: row.expiry_date,
    ownership: row.ownership,
    counterparty: row.counterparty,
    owner: row.owner,
    notes: row.notes,
    status: status ?? row.status,
  };
}

function StatusBadge({ status, ownership }: { status: ExistingContractStatus; ownership: Ownership }) {
  if (status === "active") {
    return (
      <Badge variant="outline" className="border-emerald-200 bg-emerald-50 text-emerald-700">
        在履约
      </Badge>
    );
  }
  if (status === "lost") {
    // lost 语义按归属解释（D98）：我方行 = 已丢单；竞对行 = 竞对已续约、机会关闭
    return (
      <Badge variant="destructive">{ownership === "competitor" ? "机会关闭" : "已丢单"}</Badge>
    );
  }
  return <Badge variant="muted">已停用</Badge>;
}

/** 归属徽章（D96）：我方绿 / 竞对蓝；竞对方名称进 tooltip。 */
function OwnershipBadge({ row }: { row: ExistingContract }) {
  if (row.ownership === "competitor") {
    return (
      <Badge
        variant="outline"
        className="max-w-[110px] border-blue-200 bg-blue-50 text-blue-700"
        title={row.counterparty ? `竞对合同 · 竞对方：${row.counterparty}` : "竞对合同（未登记竞对方）"}
      >
        <span className="truncate">竞对{row.counterparty ? ` · ${row.counterparty}` : ""}</span>
      </Badge>
    );
  }
  return (
    <Badge variant="outline" className="border-emerald-200 bg-emerald-50/60 text-emerald-700">
      我方
    </Badge>
  );
}

/**
 * 剩余天数（m6 §3.2 色阶：≤30 天橙、已过期红、正常绿）。
 * 仅对在履约合同着色 —— 已丢单/停用的合同再标红「已超期」会误导用户去处理一件已结束的事。
 */
function RemainingDaysCell({ contract }: { contract: ExistingContract }) {
  const days = contract.remaining_days;
  if (contract.status !== "active") {
    return <span className="tabular-nums text-muted-foreground">{dueOffsetText(days)}</span>;
  }
  if (days < 0) {
    return <span className="tabular-nums font-medium text-destructive">{dueOffsetText(days)}</span>;
  }
  if (days <= 30) {
    return <span className="tabular-nums font-medium text-orange-600">{dueOffsetText(days)}</span>;
  }
  return <span className="tabular-nums text-emerald-700">{dueOffsetText(days)}</span>;
}

// ============================================================
// 新建 / 编辑表单对话框
// ============================================================

type FormState = {
  customer_name: string;
  contract_name: string;
  signed_date: string;
  expiry_date: string;
  ownership: Ownership;
  counterparty: string;
  amount: string;
  owner: string;
  notes: string;
  status: ExistingContractStatus;
};

const EMPTY_FORM: FormState = {
  customer_name: "",
  contract_name: "",
  signed_date: "",
  expiry_date: "",
  ownership: "ours",
  counterparty: "",
  amount: "",
  owner: "",
  notes: "",
  status: "active",
};

/**
 * 新建/编辑共用表单。
 *
 * 刻意**不提交 customer_id**：后端按客户名精确匹配主数据（m6 §2.2），
 * 名字与 id 永远由同一个来源推导，避免「id 指向客户 A、名字写着客户 B」的脏关联。
 * 客户名与主数据不一致 → customer_id 为空 → 列表标「未关联」提示补录（验收 11）。
 */
function ContractFormDialog({
  open,
  onOpenChange,
  contract,
  onSaved,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** null = 新建；非空 = 编辑该行。 */
  contract: ExistingContract | null;
  onSaved: () => void;
}) {
  const toast = useToast();
  const isEdit = contract !== null;

  const [form, setForm] = useState<FormState>(() =>
    contract
      ? {
          customer_name: contract.customer_name,
          contract_name: contract.contract_name,
          signed_date: contract.signed_date ?? "",
          expiry_date: contract.expiry_date,
          ownership: contract.ownership,
          counterparty: contract.counterparty ?? "",
          amount: contract.amount ?? "",
          owner: contract.owner ?? "",
          notes: contract.notes ?? "",
          status: contract.status,
        }
      : EMPTY_FORM,
  );
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const saveMutation = useMutation({
    mutationFn: (payload: ExistingContractInput) =>
      isEdit && contract ? contractApi.update(contract.id, payload) : contractApi.create(payload),
    onSuccess: () => {
      toast.success(isEdit ? "合同已更新" : "合同已登记");
      onOpenChange(false);
      onSaved();
    },
    onError: (err) => {
      if (err instanceof ApiError) {
        setFormError(null);
        if (err.field) setFieldErrors({ [err.field]: err.detail });
        else setFormError(err.detail);
      } else {
        setFormError("保存失败，请稍后重试");
      }
    },
  });

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((current) => ({ ...current, [key]: value }));
    setFieldErrors((current) => {
      if (!(key in current)) return current;
      const next = { ...current };
      delete next[key as string];
      return next;
    });
  }

  function submit() {
    if (!form.customer_name.trim() || !form.contract_name.trim() || !form.expiry_date) {
      setFieldErrors({
        ...(!form.customer_name.trim() ? { customer_name: "客户名必填" } : {}),
        ...(!form.contract_name.trim() ? { contract_name: "合同名必填" } : {}),
        ...(!form.expiry_date ? { expiry_date: "到期日必填" } : {}),
      });
      return;
    }
    saveMutation.mutate({
      customer_name: form.customer_name.trim(),
      contract_name: form.contract_name.trim(),
      project_id: contract?.project_id ?? null,
      amount: form.amount.trim() || null,
      signed_date: form.signed_date || null,
      expiry_date: form.expiry_date,
      ownership: form.ownership,
      counterparty: form.ownership === "competitor" ? form.counterparty.trim() || null : null,
      owner: form.owner.trim() || null,
      notes: form.notes.trim() || null,
      ...(isEdit ? { status: form.status } : {}),
    });
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{isEdit ? "编辑合同" : "登记合同"}</DialogTitle>
          <DialogDescription>
            {isEdit
              ? "续约 = 修改到期日；修改到期日、归属或状态会同步归档旧的到期提醒，新提醒由下次扫描生成。"
              : "到期日是提醒的计算基准；到期前 30 天与到期后 90 天内会自动生成到期提醒。"}
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-3">
          <FormField
            label="客户名"
            htmlFor="contract-customer"
            required
            error={fieldErrors.customer_name ?? null}
            hint="与客户主数据名称完全一致时自动关联客户"
          >
            <Input
              id="contract-customer"
              value={form.customer_name}
              onChange={(event) => set("customer_name", event.target.value)}
              placeholder="如：某能源工程有限公司"
            />
          </FormField>

          <FormField label="合同名" htmlFor="contract-name" required error={fieldErrors.contract_name ?? null}>
            <Input
              id="contract-name"
              value={form.contract_name}
              onChange={(event) => set("contract_name", event.target.value)}
              placeholder="如：OTN 专线服务合同"
            />
          </FormField>

          <div className="grid grid-cols-2 gap-3">
            <FormField label="签约日" htmlFor="contract-signed" error={fieldErrors.signed_date ?? null}>
              <Input
                id="contract-signed"
                type="date"
                value={form.signed_date}
                onChange={(event) => set("signed_date", event.target.value)}
              />
            </FormField>
            <FormField label="到期日" htmlFor="contract-expiry" required error={fieldErrors.expiry_date ?? null}>
              <Input
                id="contract-expiry"
                type="date"
                value={form.expiry_date}
                onChange={(event) => set("expiry_date", event.target.value)}
              />
            </FormField>
          </div>

          <FormField
            label="归属"
            htmlFor="contract-ownership"
            hint={
              isEdit && contract?.ownership === "competitor" && form.ownership === "ours"
                ? "抢回成功场景：改为我方时请同步把到期日更新为新合同周期（D97）"
                : "我方 = 防守（到期提醒续约）；竞对 = 进攻（到期提醒抢单）"
            }
          >
            <Select
              id="contract-ownership"
              value={form.ownership}
              onChange={(event) => set("ownership", event.target.value as Ownership)}
            >
              {OWNERSHIP_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </Select>
          </FormField>

          {form.ownership === "competitor" ? (
            <FormField label="竞对方" htmlFor="contract-counterparty" hint="如：某运营商 / 铁塔 / 某集成商">
              <Input
                id="contract-counterparty"
                value={form.counterparty}
                onChange={(event) => set("counterparty", event.target.value)}
                placeholder="在跟谁抢"
              />
            </FormField>
          ) : null}

          <div className="grid grid-cols-2 gap-3">
            <FormField label="金额" htmlFor="contract-amount" hint="仅展示，不做计算">
              <Input
                id="contract-amount"
                value={form.amount}
                onChange={(event) => set("amount", event.target.value)}
                placeholder="如：50万"
              />
            </FormField>
            <FormField label="负责人" htmlFor="contract-owner">
              <Input
                id="contract-owner"
                value={form.owner}
                onChange={(event) => set("owner", event.target.value)}
                placeholder="客户经理姓名"
              />
            </FormField>
          </div>

          {isEdit ? (
            <FormField
              label="状态"
              htmlFor="contract-status"
              hint="离开「在履约」会同步归档该合同的到期提醒；之后仍可改回。"
            >
              <Select
                id="contract-status"
                value={form.status}
                onChange={(event) => set("status", event.target.value as ExistingContractStatus)}
              >
                {STATUS_OPTIONS.filter((option) => option.value !== "all").map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </Select>
            </FormField>
          ) : null}

          <FormField label="备注" htmlFor="contract-notes">
            <Textarea
              id="contract-notes"
              rows={2}
              value={form.notes}
              onChange={(event) => set("notes", event.target.value)}
            />
          </FormField>

          {formError ? (
            <p role="alert" className="text-[12.5px] leading-snug text-destructive">
              {formError}
            </p>
          ) : null}
        </div>

        <DialogFooter>
          <Button variant="outline" size="sm" disabled={saveMutation.isPending} onClick={() => onOpenChange(false)}>
            取消
          </Button>
          <Button size="sm" disabled={saveMutation.isPending} onClick={submit}>
            {saveMutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
            {isEdit ? "保存" : "登记"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

// ============================================================
// CSV 导入对话框
// ============================================================

/**
 * CSV 导入（m6 §3.3）：上传 → 结果（四类计数 + 逐条错误 + 未匹配客户提示）。
 * 结果留在对话框里展示，不整批回滚 —— 部分成功本来就是导入的合法结果。
 */
function ImportDialog({
  open,
  onOpenChange,
  onImported,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onImported: () => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [error, setError] = useState<string | null>(null);

  const importMutation = useMutation({
    mutationFn: (csv: File) => contractApi.importCsv(csv),
    onSuccess: (data) => {
      setResult(data);
      setError(null);
      onImported();
    },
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
          <DialogTitle>导入合同 CSV</DialogTitle>
          <DialogDescription>
            幂等导入：同客户同名合同不重复建行，非空字段覆盖更新（续约场景可直接导出新到期日再传一次）。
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

            {result.unmatched_customers.length > 0 ? (
              <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50/60 px-3 py-2 text-[12.5px] leading-relaxed text-amber-800">
                <Link2Off className="mt-0.5 size-3.5 shrink-0" />
                <p>
                  以下客户未匹配到客户主数据，合同已入账但未关联客户：
                  <span className="font-medium">{result.unmatched_customers.join("、")}</span>。
                  可在客户主数据补录后编辑该合同重新保存，即可自动关联。
                </p>
              </div>
            ) : null}

            {result.unrecognized_columns.length > 0 ? (
              <div className="flex items-start gap-2 rounded-md border border-amber-200 bg-amber-50/60 px-3 py-2 text-[12.5px] leading-relaxed text-amber-800">
                <Info className="mt-0.5 size-3.5 shrink-0" />
                <p>
                  表头中以下列没有对应字段，已忽略：
                  <span className="font-medium">{result.unrecognized_columns.join("、")}</span>。
                  如需导入这些信息，请对照模板调整列名后重新导入。
                </p>
              </div>
            ) : null}

            {result.errors.length > 0 ? (
              <div className="flex flex-col gap-1.5 rounded-md border border-destructive/25 bg-destructive/5 px-3 py-2">
                <p className="text-[12.5px] font-medium text-destructive">
                  {result.failed} 行导入失败（其余行已正常入库，未整批回滚）：
                </p>
                <ul className="flex flex-col gap-1 text-[12.5px] leading-snug text-destructive/90">
                  {result.errors.map((item, index) => (
                    <li key={index}>
                      第 {item.line} 行
                      {item.customer_name || item.contract_name
                        ? `（${item.customer_name ?? ""} / ${item.contract_name ?? ""}）`
                        : ""}
                      ：{item.reason}
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            {result.created + result.updated > 0 ? (
              <p className="text-[12.5px] text-muted-foreground">
                需要立即生成到期提醒时可点页头「立即扫描」，不必等每日定时任务。
              </p>
            ) : null}
          </div>
        ) : (
          <div className="flex flex-col gap-3">
            <Input
              type="file"
              accept=".csv,.xlsx,.xlsm,text/csv"
              aria-label="选择 CSV 或 Excel 文件"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
            <p className="text-[12.5px] leading-relaxed text-muted-foreground">
              支持 CSV（UTF-8 或 GBK）与 Excel（.xlsx / .xlsm，取第一个工作表），表头需与模板一致：客户名、合同名、归属、竞对方、金额、签约日、到期日、负责人、备注。
              到期日必填，支持 2024-03-15 / 2024/3/15 / 2024.3.15 / 2024年3月15日 等写法；归属填 我方/竞对，缺省视为我方；竞对方仅竞对行填写。
              旧模板（无归属/竞对方列）可直接导入，不会覆盖已有行的归属。不确定格式时可先「下载模板」。
            </p>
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

// ============================================================
// 清单页
// ============================================================

/**
 * 存量合同台账（m6 §3.2）。
 *
 * 台账的职责是「提醒的基准」而非经营分析（m6 §8 红线）——
 * 页面上没有金额汇总、没有续约率，到期风险统一走片区动态的 renewal 事件呈现。
 */
export function ContractsPage() {
  const queryClient = useQueryClient();
  const toast = useToast();

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [status, setStatus] = useState<StatusFilter>("active");
  const [ownershipFilter, setOwnershipFilter] = useState<Ownership | "all">("all");
  const [windowFilter, setWindowFilter] = useState<ContractWindow>("all");
  const [keyword, setKeyword] = useState("");
  const debouncedKeyword = useDebounced(keyword);

  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<ExistingContract | null>(null);
  const [importOpen, setImportOpen] = useState(false);
  /** 快速状态变更的确认框（标记丢单 / 停用）。 */
  const [pendingStatus, setPendingStatus] = useState<{ row: ExistingContract; status: "lost" | "archived" } | null>(
    null,
  );

  /**
   * 批量归档：已勾选的合同 id。
   *
   * 勾选只覆盖**当前这一页**；想一次归档整个筛选结果时走「全选符合当前筛选」。
   * 翻页或改筛选会清空选中（见下方收敛逻辑）—— 否则会出现"看不见的行被批量改"。
   */
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  /**
   * 跨页全选：非 null = 用户点过「全选符合当前筛选的 N 条」，这里存的是**全量 id**。
   *
   * 与 `selectedIds` 互斥（它在时以它为准，因为它已经包含当前页那些行）。
   * 单独占一份状态而不是把上百个 id 塞进 `selectedIds`，是为了让"这次改的是整份结果"
   * 在代码里始终看得见 —— 两种选中的后果差着一个数量级。
   */
  const [crossPageIds, setCrossPageIds] = useState<number[] | null>(null);
  /** 批量归档的二次确认框。 */
  const [batchConfirmOpen, setBatchConfirmOpen] = useState(false);
  /** 表头复选框的「部分选中」中间态 —— 原生 input 的 `indeterminate` 只能经 ref 设置。 */
  const headerCheckboxRef = useRef<HTMLInputElement>(null);

  /**
   * 只看筛选条件，不带分页。
   * 「全选符合当前筛选的全部结果」要的正是这一份口径：后端按同一组条件取全量 id，
   * 于是列表面上的总数与跨页全选的名单必然一致，不会各说各话。
   */
  const filterParams = useMemo(
    () => ({
      status,
      ownership: ownershipFilter === "all" ? undefined : ownershipFilter,
      window: windowFilter,
      q: debouncedKeyword || undefined,
    }),
    [status, ownershipFilter, windowFilter, debouncedKeyword],
  );

  const params = useMemo(
    () => ({ ...filterParams, page, page_size: pageSize }),
    [filterParams, page, pageSize],
  );

  const listQuery = useQuery({
    queryKey: ["contracts", params],
    queryFn: () => contractApi.list(params),
  });

  const items = listQuery.data?.items ?? [];

  // ---- 多选（批量归档）：范围 = 当前这一页里「还能归档」的行 ----

  /** 本页每一行的 id —— 用来判断"选中的行里有哪些不在眼前"。 */
  const pageIdSet = useMemo(() => new Set(items.map((row) => row.id)), [listQuery.data]);
  /** 本页还能归档的行：已停用的无需再归档，不给勾选框（与批量办结不给已终止事项勾选框同理）。 */
  const selectableIds = items.filter((row) => row.status !== "archived").map((row) => row.id);
  const selectedIdSet = useMemo(() => new Set(selectedIds), [selectedIds]);
  const crossPage = crossPageIds !== null;
  /** 计入本次批量归档的 id（跨页全选时以全量名单为准）。 */
  const batchIds = crossPageIds ?? selectedIds;
  const batchCount = batchIds.length;
  /** 选中集里不在当前页的条数 —— 跨页全选时就是"其他页那些条"。 */
  const otherPageCount = batchIds.filter((id) => !pageIdSet.has(id)).length;
  const pageSelectedCount = crossPage
    ? selectableIds.length
    : selectableIds.filter((id) => selectedIdSet.has(id)).length;
  const allPageSelected = selectableIds.length > 0 && pageSelectedCount === selectableIds.length;
  /**
   * 确认框里能列出名字的选中行。
   * 只有当前页的行带合同名，跨页全选时其余只有 id ——「等 N 条」正是为它们留的位置。
   */
  const previewContractNames = items
    .filter((row) => crossPage || selectedIdSet.has(row.id))
    .slice(0, 5)
    .map((row) => row.contract_name);
  /**
   * 跨页全选时那句范围说明。
   *
   * 单独写出来是因为它有两种收尾：真有几条在别的页（最常见），
   * 以及一页就装下了整份筛选结果（页长 ≥ 总数时会出现）—— 后者不能说"其余 0 条在其他页"。
   */
  const otherPageNote =
    otherPageCount > 0
      ? `本页只显示其中 ${items.length} 条，其余 ${otherPageCount} 条在其他页。`
      : "这些合同正好都在本页。";

  /**
   * 筛选条件或页码一变，选中集清空。
   *
   * 场景：在「全部状态」里勾了一批 → 切到「在履约」（部分行不再出现）→ 点批量归档
   * → 那些看不见的行被静默归档。清掉就没有这条路径。
   * 返回原引用时 React 会跳过更新，不会多一次重渲染。
   */
  useEffect(() => {
    setSelectedIds((current) => (current.length === 0 ? current : []));
    setCrossPageIds((current) => (current === null ? current : null));
  }, [filterParams, page, pageSize]);

  // 表头复选框的中间态：部分选中时既不是全选也不是未选
  useEffect(() => {
    if (headerCheckboxRef.current) {
      headerCheckboxRef.current.indeterminate = pageSelectedCount > 0 && !allPageSelected;
    }
  }, [pageSelectedCount, allPageSelected]);

  /** 勾选 / 取消勾选单个合同。 */
  function toggleRowSelection(id: number) {
    // 跨页全选状态下取消某一行 = 退出全选，并保留「除这一条以外」的其余选中（与被取消的那条一致）
    if (crossPageIds !== null) {
      setSelectedIds(crossPageIds.filter((item) => item !== id));
      setCrossPageIds(null);
      return;
    }
    setSelectedIds((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  }

  /** 表头「全选」：作用于本页还能归档的行。 */
  function toggleSelectPage() {
    setSelectedIds(allPageSelected ? [] : selectableIds);
    setCrossPageIds(null);
  }

  /** 清空选中（含跨页全选）。 */
  function clearSelection() {
    setSelectedIds([]);
    setCrossPageIds(null);
  }

  function invalidateAll() {
    void queryClient.invalidateQueries({ queryKey: ["contracts"] });
    // renewal 事件落在片区动态看板 —— 导入/编辑/扫描都会改变那边的事件集
    void queryClient.invalidateQueries({ queryKey: ["monitor"] });
  }

  const scanMutation = useMutation({
    mutationFn: () => contractApi.scan(),
    onSuccess: (result) => {
      toast.success(
        `扫描完成（${result.contracts_scanned} 份在履约合同）：新增提醒 ${result.created} 条、刷新 ${result.updated} 条、归档 ${result.archived} 条`,
      );
      invalidateAll();
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "扫描失败，请稍后重试"),
  });

  /** 下载导入模板：走 `api.download`（与项目池统一），不再用原生 a 标签直链后端。 */
  const templateMutation = useMutation({
    mutationFn: () => contractApi.downloadTemplate(),
    onSuccess: () => toast.success("模板已下载"),
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "下载模板失败，请稍后重试"),
  });

  const statusMutation = useMutation({
    mutationFn: (input: { id: number; payload: ExistingContractInput }) =>
      contractApi.update(input.id, input.payload),
    onSuccess: (_, variables) => {
      const isCompetitor = variables.payload.ownership === "competitor";
      if (variables.payload.status === "lost") {
        toast.success(isCompetitor ? "已标记机会关闭（竞对已续约），到期提醒已归档" : "已标记丢单，到期提醒已归档");
      } else {
        toast.success("已停用，到期提醒已归档");
      }
      setPendingStatus(null);
      invalidateAll();
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "操作失败");
      setPendingStatus(null);
    },
  });

  /**
   * 「全选符合当前筛选的 N 条」：取回当前筛选的全量 id，进入跨页全选状态。
   *
   * 单独一个动作而不是提前查好放缓存：这份名单一次上百个 id 且随筛选变化，
   * 只有用户明确说"我要的就是整份结果"时才值得取。
   */
  const selectAllMatchingMutation = useMutation({
    mutationFn: () => contractApi.listIds(filterParams),
    onSuccess: (data) => {
      if (data.ids.length === 0) {
        toast.info("当前筛选下没有可归档的合同");
        return;
      }
      setSelectedIds([]);
      setCrossPageIds(data.ids);
    },
    onError: (err) =>
      toast.error(err instanceof ApiError ? err.detail : "没能取到符合条件的合同，请稍后重试"),
  });

  /**
   * 批量归档。
   *
   * 结果分三处交代：做成的（archived）、本就已停用的（skipped）、台账里找不到的（missing）——
   * 勾了十份只成了八份却不说清，用的人下次就不敢用这个按钮了。
   */
  const batchArchiveMutation = useMutation({
    mutationFn: (ids: number[]) => contractApi.batchArchive(ids),
    onSuccess: (result) => {
      const parts = [`已归档 ${result.archived} 条合同`];
      if (result.skipped > 0) parts.push(`${result.skipped} 条已是停用状态、无需改动`);
      if (result.reminders_archived > 0) parts.push(`连带归档到期提醒 ${result.reminders_archived} 条`);
      toast.success(parts.join("；"));
      if (result.missing.length > 0) {
        // 单独一条提示（而不是拼进上面那句）：这是"另有几份没做"，与做成的部分是两件事
        toast.info(`另有 ${result.missing.length} 条合同已不在台账中（可能已由别处改动），已跳过`);
      }
      clearSelection();
      setBatchConfirmOpen(false);
      invalidateAll();
    },
    // 失败时不关确认框、也不清选中：选好的那一批还在，改完网络 / 权限问题再点一次即可
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "批量归档失败，请稍后重试"),
  });

  return (
    <div className="flex flex-col gap-3">
      {/*
        两段式页头（与看板 / 项目池统一）：
        - 第 1 段：标题 + 一句短副标题 + Tab（存量合同现在是看板下的第 3 个视图）；
        - 第 2 段：模块动作（立即扫描 / 下载模板 / 导入 CSV / 登记合同），独占一行。
        原来那句千余像素长的口径解释收进标题旁的「?」气泡，信息不丢、标题行不再被撑长。
      */}
      <PageHeader
        title="存量合同"
        subtitle="我方 / 竞对合同到期雷达"
        hint="到期雷达台账：我方合同到期提醒续约（防守），竞对合同到期提醒抢单（进攻）；续约 / 抢回 = 编辑改归属与到期日。"
        actions={<MonitorViewTabs active="contracts" />}
        toolbar={
          <>
            <Button variant="outline" size="sm" disabled={scanMutation.isPending} onClick={() => scanMutation.mutate()}>
              {scanMutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <Zap className="size-3.5" />}
              立即扫描
            </Button>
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
            <Button size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="size-3.5" />
              登记合同
            </Button>
          </>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <Select
          className="w-[120px]"
          value={ownershipFilter}
          onChange={(event) => {
            setOwnershipFilter(event.target.value as Ownership | "all");
            setPage(1);
          }}
          aria-label="归属筛选"
        >
          <option value="all">全部归属</option>
          {OWNERSHIP_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>

        <Select
          className="w-[120px]"
          value={status}
          onChange={(event) => {
            setStatus(event.target.value as StatusFilter);
            setPage(1);
          }}
          aria-label="状态筛选"
        >
          {STATUS_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>

        <Select
          className="w-[140px]"
          value={windowFilter}
          onChange={(event) => {
            setWindowFilter(event.target.value as ContractWindow);
            setPage(1);
          }}
          aria-label="到期窗口筛选"
        >
          {WINDOW_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </Select>

        <Input
          className="w-[200px]"
          value={keyword}
          onChange={(event) => {
            setKeyword(event.target.value);
            setPage(1);
          }}
          placeholder="搜索客户名 / 合同名"
        />
      </div>

      {/*
        批量操作条：有选中即出现，紧贴筛选行下方（它要改的就是下面这份列表里的行）。

        跨页全选时这里会多一句「含其他页的 N 条」—— 选中集越出了眼前这一页这件事，
        必须在按按钮的地方就说清楚，而不是等确认框里再补。
      */}
      {batchCount > 0 ? (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 rounded-md border border-primary/25 bg-secondary/60 px-3 py-2 text-[12.5px] text-secondary-foreground">
          <span>
            已选 <span className="font-medium tabular-nums">{batchCount}</span> 条合同
          </span>
          {otherPageCount > 0 && !crossPage ? (
            // 跨页全选时这句由下方那条实底提示行负责，这里不重复
            <span className="text-[11.5px] opacity-80">含其他页的 {otherPageCount} 条</span>
          ) : null}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={batchArchiveMutation.isPending}
              onClick={() => setBatchConfirmOpen(true)}
            >
              <Archive className="size-3.5" />
              批量归档
            </Button>
            <Button variant="ghost" size="sm" onClick={clearSelection}>
              取消选择
            </Button>
          </div>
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
          title="合同台账加载失败"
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
          icon={ScrollText}
          title="暂无符合条件的合同"
          description="从 CRM 导出后按模板导入，或手工登记第一份合同。导入后点「立即扫描」即可生成到期提醒。"
          action={
            <Button size="sm" onClick={() => setCreateOpen(true)}>
              <Plus className="size-3.5" />
              登记合同
            </Button>
          }
        />
      ) : listQuery.data ? (
        <>
          {/*
            ---------- 选中范围提示行 ----------

            勾满本页后出现，位置就在表头正上方：它回答的是"我接下来改的到底是哪些行"。

            两副面孔刻意做得**一眼可辨**：
            - 本页全选（灰底细边、安静）：只说"本页都选上了"，并给一句升级入口；
            - 跨页全选（整条主色实底、白字）：数量级不同，必须让人在按「批量归档」之前
              就意识到"这次不止眼前这 20 条"。表格同时套上一圈主色描边（见下方），
              表示"这份列表只是被选中的一部分"。
          */}
          {crossPageIds !== null ? (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 rounded-md bg-primary px-3 py-2 text-[12.5px] text-primary-foreground">
              <Info className="size-3.5 shrink-0" />
              <span>
                已全选符合当前筛选的
                <span className="font-semibold tabular-nums"> 全部 {crossPageIds.length} 条 </span>
                合同 —— {otherPageNote}
              </span>
              <button
                type="button"
                className="ml-auto shrink-0 underline underline-offset-2 opacity-90 transition-opacity hover:opacity-100"
                onClick={() => {
                  setSelectedIds(selectableIds);
                  setCrossPageIds(null);
                }}
              >
                改回只选本页 {selectableIds.length} 条
              </button>
            </div>
          ) : allPageSelected ? (
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 rounded-md border border-border bg-muted/40 px-3 py-2 text-[12.5px] text-muted-foreground">
              <span>
                已选中本页 <span className="font-medium tabular-nums text-foreground">{pageSelectedCount}</span> 条
                <span className="px-1">——</span>
                <button
                  type="button"
                  className="font-medium text-primary underline-offset-2 hover:underline disabled:opacity-60 disabled:hover:no-underline"
                  disabled={selectAllMatchingMutation.isPending}
                  onClick={() => selectAllMatchingMutation.mutate()}
                >
                  {selectAllMatchingMutation.isPending ? (
                    <span className="inline-flex items-center gap-1">
                      <Loader2 className="size-3 animate-spin" />
                      正在统计…
                    </span>
                  ) : (
                    `全选符合当前筛选的 ${listQuery.data.total} 条`
                  )}
                </button>
              </span>
            </div>
          ) : null}

          {/* 跨页全选时给表格套一圈描边：这份列表已不是选中的全部（上面那条实底提示行说明它） */}
          <div className={cn(crossPage && "rounded-lg ring-2 ring-primary/30")}>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-9">
                    <Checkbox
                      ref={headerCheckboxRef}
                      aria-label="全选本页可归档的合同"
                      checked={allPageSelected}
                      disabled={selectableIds.length === 0}
                      onChange={toggleSelectPage}
                      title={
                        selectableIds.length === 0
                          ? "本页没有可归档的合同"
                          : `全选本页 ${selectableIds.length} 条可归档的合同`
                      }
                    />
                  </TableHead>
                  <TableHead className="w-[170px]">客户</TableHead>
                  <TableHead>合同名</TableHead>
                  <TableHead className="w-[104px]">到期日</TableHead>
                  <TableHead className="w-[112px] text-right">剩余天数</TableHead>
                  <TableHead className="w-[76px]">归属</TableHead>
                  <TableHead className="w-[80px]">金额</TableHead>
                  <TableHead className="w-[72px]">负责人</TableHead>
                  <TableHead className="w-[76px]">状态</TableHead>
                  <TableHead className="w-[104px] text-right">操作</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((row) => (
                  <TableRow
                    key={row.id}
                    // 选中的行整行压上底色：勾了十几条时，光看复选框容易漏掉"还选着谁"
                    data-state={crossPage || selectedIdSet.has(row.id) ? "selected" : undefined}
                  >
                    <TableCell>
                      {row.status === "archived" ? (
                        // 已停用的合同无需再归档 —— 与批量办结不给已终止事项勾选框同理。
                        // 一律「禁用且不勾」：勾着的禁用框会被读成"这条已选中"，而它并不参与选中
                        // （切到「已停用」时整表都是这种行，那种误读会被放大）。
                        <Checkbox
                          disabled
                          checked={false}
                          aria-label={`${row.contract_name}（已停用，无需归档）`}
                          title="已停用的合同无需再归档"
                        />
                      ) : (
                        <Checkbox
                          checked={crossPage || selectedIdSet.has(row.id)}
                          onChange={() => toggleRowSelection(row.id)}
                          aria-label={`选择「${row.contract_name}」`}
                        />
                      )}
                    </TableCell>
                    <TableCell className="max-w-[170px]">
                      {row.customer_id ? (
                        <Link
                          to={`/customers/${row.customer_id}`}
                          className="block truncate underline-offset-2 hover:underline"
                          title={row.customer_name}
                        >
                          {row.customer_name}
                        </Link>
                      ) : (
                        <span
                          className="flex items-center gap-1.5"
                          title="客户主数据中未找到同名客户；补录客户后编辑本行重新保存可自动关联"
                        >
                          <span className="truncate text-muted-foreground">{row.customer_name}</span>
                          <Badge variant="outline" className="border-amber-200 bg-amber-50 text-amber-700">
                            未关联
                          </Badge>
                        </span>
                      )}
                    </TableCell>
                    <TableCell className="max-w-[280px]">
                      <span
                        className={cn(
                          "block truncate",
                          row.status === "active" ? "text-foreground/90" : "text-muted-foreground",
                        )}
                        title={row.notes ? `${row.contract_name}（备注：${row.notes}）` : row.contract_name}
                      >
                        {row.contract_name}
                      </span>
                    </TableCell>
                    <TableCell className="tabular-nums text-muted-foreground">{formatDate(row.expiry_date)}</TableCell>
                    <TableCell className="text-right">
                      <RemainingDaysCell contract={row} />
                    </TableCell>
                    <TableCell>
                      <OwnershipBadge row={row} />
                    </TableCell>
                    <TableCell className="max-w-[80px] truncate text-muted-foreground" title={row.amount ?? undefined}>
                      {row.amount ?? <span className="text-muted-foreground">—</span>}
                    </TableCell>
                    <TableCell className="text-muted-foreground">
                      {row.owner ?? <span className="text-muted-foreground">—</span>}
                    </TableCell>
                    <TableCell>
                      <StatusBadge status={row.status} ownership={row.ownership} />
                    </TableCell>
                    <TableCell className="text-right">
                      <div className="flex items-center justify-end gap-0.5">
                        <Button
                          variant="ghost"
                          size="icon"
                          className="size-7"
                          title="编辑（续约 = 改到期日）"
                          onClick={() => setEditing(row)}
                        >
                          <Pencil className="size-3.5" />
                        </Button>
                        {row.status === "active" ? (
                          <>
                            <Button
                              variant="ghost"
                              size="icon"
                              className={cn(
                                "size-7",
                                row.ownership === "competitor"
                                  ? "text-blue-600 hover:bg-blue-10"
                                  : "text-destructive hover:bg-destructive/10",
                              )}
                              title={row.ownership === "competitor" ? "竞对已续约（机会关闭）" : "标记丢单"}
                              onClick={() => setPendingStatus({ row, status: "lost" })}
                            >
                              <XCircle className="size-3.5" />
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              className="size-7"
                              title="停用"
                              onClick={() => setPendingStatus({ row, status: "archived" })}
                            >
                              <Archive className="size-3.5" />
                            </Button>
                          </>
                        ) : null}
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>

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

      {createOpen || editing ? (
        <ContractFormDialog
          open={createOpen || editing !== null}
          onOpenChange={(open) => {
            if (open) return;
            setCreateOpen(false);
            setEditing(null);
          }}
          contract={editing}
          onSaved={invalidateAll}
        />
      ) : null}

      <ImportDialog open={importOpen} onOpenChange={setImportOpen} onImported={invalidateAll} />

      <ConfirmDialog
        open={pendingStatus !== null}
        onOpenChange={(open) => (open ? undefined : setPendingStatus(null))}
        tone={pendingStatus?.status === "lost" ? "destructive" : "default"}
        title={
          pendingStatus?.status === "lost"
            ? pendingStatus.row.ownership === "competitor"
              ? "竞对已续约（机会关闭）"
              : "标记丢单"
            : "停用合同"
        }
        description={
          pendingStatus
            ? pendingStatus.row.ownership === "competitor" && pendingStatus.status === "lost"
              ? `竞对已与「${pendingStatus.row.customer_name}」续约「${pendingStatus.row.contract_name}」，本轮抢单机会关闭。其未完成的到期提醒将同步归档；发现新周期时可编辑到期日重新激活，或改归属记录我方新签合同。`
              : pendingStatus.status === "lost"
                ? `即将把「${pendingStatus.row.contract_name}」标记为「已丢单」，其未完成的到期提醒将同步归档。之后仍可通过编辑改回「在履约」。`
                : `即将把「${pendingStatus.row.contract_name}」停用，其未完成的到期提醒将同步归档。之后仍可通过编辑改回「在履约」。`
            : ""
        }
        confirmLabel={
          pendingStatus?.status === "lost"
            ? pendingStatus.row.ownership === "competitor"
              ? "确认机会关闭"
              : "标记丢单"
            : "停用"
        }
        pending={statusMutation.isPending}
        onConfirm={() =>
          pendingStatus &&
          statusMutation.mutate({
            id: pendingStatus.row.id,
            payload: rowToInput(pendingStatus.row, pendingStatus.status),
          })
        }
      />

      {/*
        ---------- 批量归档的二次确认 ----------

        一次改十几条、归档后又默认从「在履约」里消失，误触不是"再点一下改回来"那么轻：
        所以按钮 → 确认框（列出将归档的合同名 + 说清提醒一并归档、去哪儿回看）→ 才真正提交。

        跨页全选时这里只会列出**当前页那几条**的名字（其余只有 id，前端没有名字可取），
        所以凑不满 5 条就用「等 N 条」把真实条数补齐 —— 宁可能列出的少，不能报出的数少。
      */}
      <ConfirmDialog
        open={batchConfirmOpen}
        onOpenChange={(open) => (open ? undefined : setBatchConfirmOpen(false))}
        title="批量归档合同"
        confirmLabel="归档这些合同"
        pending={batchArchiveMutation.isPending}
        onConfirm={() => {
          if (batchIds.length === 0) return;
          batchArchiveMutation.mutate(batchIds);
        }}
        description={
          <>
            <span className="block">
              即将归档 {batchCount} 条合同
              {previewContractNames.length > 0 ? (
                <>
                  ：{previewContractNames.join("、")}
                  {batchCount > previewContractNames.length ? ` 等 ${batchCount} 条` : ""}
                </>
              ) : null}
              。
            </span>
            <span className="mt-1.5 block">
              这些合同的到期提醒会一并归档；归档后默认不在「在履约」里显示，把状态筛选切到「已停用」可以回看，也可以编辑改回「在履约」。
            </span>
            {!crossPage && otherPageCount > 0 ? (
              <span className="mt-1.5 block">其中 {otherPageCount} 条不在当前这一页。</span>
            ) : null}
          </>
        }
      />
    </div>
  );
}
