import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Loader2, Save, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { customerApi } from "@/api/customers";
import { orgApi } from "@/api/org";
import {
  followUpApi,
  type FollowUpCreateInput,
  type FollowUpStatus,
  type FollowUpUpdateInput,
  type Priority,
} from "@/api/visits";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { FOLLOW_UP_STATUS_LABEL, dueOffsetText, formatDate, todayISO } from "@/lib/format";
import { cn } from "@/lib/utils";

/**
 * 新增 / 编辑跟进事项。
 *
 * 一处需要留意的规则（m2b §2.2）：**「截止日期不可早于今天」只在用户主动改动它时校验**。
 * 否则编辑一条已过期事项（比如只改优先级）就会被无故拦下 —— 所以这里记录初始值，
 * 只有值真的变了才做校验，与后端服务层的判据保持一致。
 *
 * 状态不在编辑表单里：它走 `PUT /follow-ups/{id}/status` 这个幂等的整体赋值端点。
 * 放在编辑页会让人以为「改状态要记得点保存」，而状态往往是随手切一下就走的动作。
 */
export function FollowUpFormPage() {
  const params = useParams<{ id: string }>();
  const followUpId = params.id ? Number(params.id) : null;
  const isEdit = followUpId !== null;

  const [searchParams] = useSearchParams();
  const presetCustomerId = searchParams.get("customer_id");

  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const today = todayISO();

  const [customerId, setCustomerId] = useState<number | null>(
    presetCustomerId ? Number(presetCustomerId) : null,
  );
  const [ownerId, setOwnerId] = useState<number | "">("");
  const [content, setContent] = useState("");
  const [dueDate, setDueDate] = useState("");
  const [priority, setPriority] = useState<Priority>("medium");
  const [statusNote, setStatusNote] = useState("");
  const [status, setStatus] = useState<FollowUpStatus>("pending");
  /** 编辑时的截止日期原值。用于判断「用户是否真的改过它」。 */
  const [originalDueDate, setOriginalDueDate] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const detailQuery = useQuery({
    queryKey: ["follow-up", followUpId],
    queryFn: async () => {
      // 没有单条 GET，用列表接口按 id 过滤 —— 但它不支持 id 筛选，
      // 因此改为直接请求该事项所属客户的事项列表后本地定位。
      // 这样只多一次请求，且不新增后端端点。
      const list = await followUpApi.list({ page: 1, page_size: 200 });
      const found = list.items.find((item) => item.id === followUpId);
      if (!found) throw new ApiError(404, "该跟进事项不存在或已被删除");
      return found;
    },
    enabled: isEdit,
  });

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  const customerQuery = useQuery({
    queryKey: ["customer", customerId],
    queryFn: () => customerApi.detail(customerId as number),
    enabled: customerId !== null,
  });

  const [hydrated, setHydrated] = useState(!isEdit);
  useEffect(() => {
    if (!isEdit || hydrated || !detailQuery.data) return;
    const item = detailQuery.data;
    setCustomerId(item.customer_id);
    setOwnerId(item.owner_manager_id === null ? "" : item.owner_manager_id);
    setContent(item.content);
    setDueDate(item.due_date);
    setOriginalDueDate(item.due_date);
    setPriority(item.priority);
    setStatusNote(item.status_note ?? "");
    setStatus(item.status);
    setHydrated(true);
  }, [isEdit, hydrated, detailQuery.data]);

  // 新建时，选中客户后把负责人默认为该客户的客户经理（与后端回落规则一致）
  useEffect(() => {
    if (isEdit || ownerId !== "" || !customerQuery.data) return;
    setOwnerId(customerQuery.data.manager_id ?? "");
  }, [isEdit, ownerId, customerQuery.data]);

  function invalidate(targetCustomerId: number | null) {
    void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
    void queryClient.invalidateQueries({ queryKey: ["follow-up", followUpId] });
    void queryClient.invalidateQueries({ queryKey: ["visit"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
    if (targetCustomerId !== null) {
      void queryClient.invalidateQueries({ queryKey: ["customer", targetCustomerId] });
    }
    void queryClient.invalidateQueries({ queryKey: ["customers"] });
  }

  const createMutation = useMutation({
    mutationFn: (payload: FollowUpCreateInput) => followUpApi.create(payload),
    onSuccess: (item) => {
      toast.success("跟进事项已创建");
      invalidate(item.customer_id);
      void navigate("/follow-ups");
    },
    onError: handleError,
  });

  const updateMutation = useMutation({
    mutationFn: (payload: FollowUpUpdateInput) => followUpApi.update(followUpId as number, payload),
    onSuccess: (item) => {
      toast.success("跟进事项已保存");
      invalidate(item.customer_id);
      void navigate("/follow-ups");
    },
    onError: handleError,
  });

  const statusMutation = useMutation({
    mutationFn: (next: FollowUpStatus) => followUpApi.changeStatus(followUpId as number, next, statusNote || null),
    onSuccess: (item, next) => {
      setStatus(next);
      toast.success(
        next === "completed" || next === "closed"
          ? "已终止该事项，它将不再产生提醒"
          : `状态已更新为 ${FOLLOW_UP_STATUS_LABEL[next] ?? next}`,
      );
      invalidate(item.customer_id);
    },
    onError: (err) => toast.error(err instanceof ApiError ? err.detail : "状态更新失败"),
  });

  const deleteMutation = useMutation({
    mutationFn: () => followUpApi.remove(followUpId as number),
    onSuccess: () => {
      toast.success("跟进事项已删除");
      invalidate(customerId);
      void navigate("/follow-ups");
    },
    onError: (err) => {
      toast.error(err instanceof ApiError ? err.detail : "删除失败");
      setDeleteOpen(false);
    },
  });

  function handleError(err: unknown) {
    if (err instanceof ApiError) {
      if (err.field) {
        setFieldErrors({ [err.field]: err.detail });
        return;
      }
      setFormError(err.detail);
      return;
    }
    setFormError("保存失败，请重试");
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    const errors: Record<string, string> = {};
    if (customerId === null) errors.customer_id = "请选择客户";
    if (content.trim().length < 5) errors.content = `事项内容至少 5 字（当前 ${content.trim().length} 字）`;
    if (!dueDate) errors.due_date = "请选择截止日期";
    // 只在**用户真的改过**截止日期时才校验「不可早于今天」
    if (dueDate && (!isEdit || dueDate !== originalDueDate) && dueDate < today) {
      errors.due_date = "截止日期不可早于今天";
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      document.querySelector("[aria-invalid='true']")?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    setFieldErrors({});

    const ownerPayload = ownerId === "" ? null : ownerId;
    if (isEdit) {
      updateMutation.mutate({
        content: content.trim(),
        due_date: dueDate,
        priority,
        owner_manager_id: ownerPayload,
      });
      return;
    }

    createMutation.mutate({
      customer_id: customerId as number,
      owner_manager_id: ownerPayload,
      content: content.trim(),
      due_date: dueDate,
      priority,
      status_note: statusNote.trim() || null,
    });
  }

  const pending = createMutation.isPending || updateMutation.isPending;

  if (isEdit && detailQuery.isLoading) {
    return (
      <div className="flex flex-col gap-3">
        <Skeleton className="h-9 w-48" />
        <Skeleton className="h-72" />
      </div>
    );
  }

  if (isEdit && (detailQuery.isError || !detailQuery.data)) {
    return (
      <StateBlock
        tone="danger"
        icon={AlertTriangle}
        title="跟进事项加载失败"
        description={detailQuery.error instanceof ApiError ? detailQuery.error.detail : "请稍后重试。"}
        action={
          <Button variant="outline" size="sm" asChild>
            <Link to="/follow-ups">返回列表</Link>
          </Button>
        }
      />
    );
  }

  const item = detailQuery.data;
  const terminal = status === "completed" || status === "closed";
  const dueChanged = isEdit && dueDate !== originalDueDate;

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={isEdit ? "编辑跟进事项" : "新增跟进事项"}
        subtitle={
          isEdit
            ? "改动截止日期后会按新日期重新计算提醒；只改其它字段不会受「不可早于今天」限制。"
            : "事项会进入到期提醒：截止当天与前一天各提醒一次，超期后每日提醒。"
        }
        actions={
          <>
            <Button variant="ghost" size="sm" asChild>
              <Link to="/follow-ups">
                <ArrowLeft className="size-3.5" />
                返回
              </Link>
            </Button>
            {isEdit ? (
              <Button
                variant="ghost"
                size="icon"
                className="size-8 text-destructive hover:bg-destructive/10"
                title="删除事项"
                onClick={() => setDeleteOpen(true)}
              >
                <Trash2 className="size-3.5" />
              </Button>
            ) : null}
          </>
        }
      />

      <form onSubmit={handleSubmit} className="flex flex-col gap-3">
        <Card>
          <CardContent className="pt-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <FormField
                label="客户"
                htmlFor="customer_id"
                required
                error={fieldErrors.customer_id}
                hint={isEdit ? "客户不可更改" : undefined}
              >
                {isEdit ? (
                  <Input value={item?.customer_name ?? ""} readOnly disabled className="bg-muted/60" />
                ) : (
                  <CustomerPicker
                    id="customer_id"
                    value={customerId}
                    onChange={(id) => {
                      setCustomerId(id);
                      setOwnerId("");
                      setFieldErrors((current) => ({ ...current, customer_id: "" }));
                    }}
                    invalid={Boolean(fieldErrors.customer_id)}
                  />
                )}
              </FormField>

              <FormField
                label="负责人"
                htmlFor="owner_manager_id"
                hint="留空则取客户当前客户经理；写入后为快照，不随客户经理变更而变"
                error={fieldErrors.owner_manager_id}
              >
                <Select
                  id="owner_manager_id"
                  value={ownerId === "" ? "" : String(ownerId)}
                  onChange={(event) => setOwnerId(event.target.value === "" ? "" : Number(event.target.value))}
                >
                  <option value="">取客户当前客户经理</option>
                  {(managersQuery.data ?? []).map((manager) => (
                    <option key={manager.id} value={manager.id}>
                      {manager.name}
                      {manager.group_name ? `（${manager.group_name}）` : ""}
                    </option>
                  ))}
                </Select>
              </FormField>

              <FormField
                label="事项内容"
                htmlFor="content"
                required
                error={fieldErrors.content}
                labelExtra={`${content.trim().length} / 500`}
                className="sm:col-span-2"
              >
                <Textarea
                  id="content"
                  value={content}
                  onChange={(event) => {
                    setContent(event.target.value);
                    setFieldErrors((current) => ({ ...current, content: "" }));
                  }}
                  maxLength={500}
                  placeholder="例如：完成二期厂房现场勘测并出具网络方案"
                  aria-invalid={Boolean(fieldErrors.content)}
                />
              </FormField>

              <FormField
                label="截止日期"
                htmlFor="due_date"
                required
                error={fieldErrors.due_date}
                hint={
                  dueChanged
                    ? "截止日期已改动，保存后将按新日期重算提醒"
                    : isEdit && dueDate < today
                      ? `该事项已超期 ${Math.abs(daysBetween(dueDate, today))} 天；不改此项可正常保存`
                      : "不可早于今天"
                }
              >
                <Input
                  id="due_date"
                  type="date"
                  value={dueDate}
                  min={dueChanged || !isEdit ? today : undefined}
                  onChange={(event) => {
                    setDueDate(event.target.value);
                    setFieldErrors((current) => ({ ...current, due_date: "" }));
                  }}
                  aria-invalid={Boolean(fieldErrors.due_date)}
                />
              </FormField>

              <FormField label="优先级" htmlFor="priority">
                <Select
                  id="priority"
                  value={priority}
                  onChange={(event) => setPriority(event.target.value as Priority)}
                >
                  <option value="high">高</option>
                  <option value="medium">中</option>
                  <option value="low">低</option>
                </Select>
              </FormField>

              <FormField
                label="状态备注"
                htmlFor="status_note"
                hint={isEdit ? "修改备注后点下方状态按钮会一并保存" : "选填"}
                error={fieldErrors.status_note}
                className="sm:col-span-2"
              >
                <Textarea
                  id="status_note"
                  value={statusNote}
                  onChange={(event) => setStatusNote(event.target.value)}
                  maxLength={300}
                  className="min-h-[56px]"
                  placeholder="例如：已发出需求确认邮件，等待对方技术回复"
                />
              </FormField>
            </div>
          </CardContent>
        </Card>

        {isEdit ? (
          <Card>
            <CardContent className="flex flex-wrap items-center gap-2 pt-4">
              <span className="text-[13px] font-medium">状态</span>
              <Badge
                variant="outline"
                className={cn(
                  "border-border",
                  terminal ? "bg-muted text-muted-foreground" : "bg-background text-foreground/80",
                )}
              >
                {FOLLOW_UP_STATUS_LABEL[status] ?? status}
              </Badge>
              <span className="text-[12px] text-muted-foreground">
                状态即时生效，无需点保存；进入已完成/已关闭后不再产生提醒
              </span>

              <div className="ml-auto flex flex-wrap items-center gap-1.5">
                {(["pending", "in_progress", "completed", "closed"] as FollowUpStatus[])
                  .filter((candidate) => candidate !== status)
                  .map((candidate) => (
                    <Button
                      key={candidate}
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={statusMutation.isPending}
                      onClick={() => statusMutation.mutate(candidate)}
                    >
                      {statusMutation.isPending && statusMutation.variables === candidate ? (
                        <Loader2 className="size-3.5 animate-spin" />
                      ) : null}
                      改为{FOLLOW_UP_STATUS_LABEL[candidate]}
                    </Button>
                  ))}
              </div>
            </CardContent>
          </Card>
        ) : null}

        {isEdit && item ? (
          <p className="text-[12px] text-muted-foreground">
            创建于 {formatDate(item.created_at)} · 当前剩余{" "}
            {item.days_remaining !== null ? dueOffsetText(item.days_remaining) : "—"}
          </p>
        ) : null}

        {formError ? (
          <p
            role="alert"
            className="rounded-md border border-destructive/25 bg-destructive/8 px-3 py-2 text-[13px] text-destructive"
          >
            {formError}
          </p>
        ) : null}

        <div className="flex items-center gap-2">
          <Button type="submit" size="sm" disabled={pending}>
            {pending ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
            {isEdit ? "保存修改" : "创建事项"}
          </Button>
          <Button type="button" variant="outline" size="sm" asChild>
            <Link to="/follow-ups">取消</Link>
          </Button>
        </div>
      </form>

      <ConfirmDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        tone="destructive"
        title="删除跟进事项"
        description={`即将删除「${content}」。删除后不再产生提醒，也不会出现在客户的待办统计里。`}
        confirmLabel="删除"
        pending={deleteMutation.isPending}
        onConfirm={() => deleteMutation.mutate()}
      />
    </div>
  );
}

function daysBetween(from: string, to: string): number {
  const a = new Date(from.slice(0, 10));
  const b = new Date(to.slice(0, 10));
  return Math.round((b.getTime() - a.getTime()) / 86_400_000);
}
