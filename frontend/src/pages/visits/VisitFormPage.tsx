import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Loader2, Plus, Save, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { customerApi } from "@/api/customers";
import { orgApi } from "@/api/org";
import {
  visitApi,
  type FollowUpInlineInput,
  type Priority,
  type VisitCreateInput,
  type VisitUpdateInput,
} from "@/api/visits";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { TagInput } from "@/components/common/TagInput";
import { FollowUpStatusBadge, PriorityBadge } from "@/components/common/badges";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { dueOffsetText, formatDate, todayISO } from "@/lib/format";

type FollowUpDraft = {
  /** 本地行 key。用递增 id 而不是数组下标 —— 下标做 key 会在删除中间行时错位。 */
  key: number;
  content: string;
  due_date: string;
  priority: Priority;
  status_note: string;
};

let nextRowKey = 1;
function emptyRow(): FollowUpDraft {
  return { key: nextRowKey++, content: "", due_date: "", priority: "medium", status_note: "" };
}

/**
 * 记录 / 编辑走访。
 *
 * **内联跟进事项只在新建时提供**：后端的 `PATCH /api/visits/{id}` 不接受 `follow_ups`
 * （它只管走访本身的字段），因此编辑页把已有事项列为只读清单并给出管理入口，
 * 而不是做一个保存时不生效的假表单。
 *
 * 走访日期与截止日期都被 `max` / `min` 约束在「不晚于今天 / 不早于今天」——
 * 这只是第一道提示，真正把关的是后端校验器（它返回的 422 带 `field`，
 * 这里会把红框打到正确的输入框上）。
 */
export function VisitFormPage() {
  const params = useParams<{ id: string }>();
  const visitId = params.id ? Number(params.id) : null;
  const isEdit = visitId !== null;

  const [searchParams] = useSearchParams();
  const presetCustomerId = searchParams.get("customer_id");

  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const today = todayISO();

  const [customerId, setCustomerId] = useState<number | null>(
    presetCustomerId ? Number(presetCustomerId) : null,
  );
  const [visitDate, setVisitDate] = useState(today);
  const [ownerId, setOwnerId] = useState<number | "">("");
  const [ourParticipants, setOurParticipants] = useState<string[]>([]);
  const [theirParticipants, setTheirParticipants] = useState<string[]>([]);
  const [summary, setSummary] = useState("");
  const [conclusions, setConclusions] = useState("");
  const [rows, setRows] = useState<FollowUpDraft[]>([]);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const detailQuery = useQuery({
    queryKey: ["visit", visitId],
    queryFn: () => visitApi.detail(visitId as number),
    enabled: isEdit,
  });

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  // 选中客户后把负责人默认填成该客户的客户经理（可改）—— 与后端「未显式指定时
  // 取客户当前经理」的规则保持一致，避免界面上显示空、保存后却有值。
  const customerQuery = useQuery({
    queryKey: ["customer", customerId],
    queryFn: () => customerApi.detail(customerId as number),
    enabled: customerId !== null && !isEdit,
  });

  const [hydrated, setHydrated] = useState(!isEdit);
  useEffect(() => {
    if (!isEdit || hydrated || !detailQuery.data) return;
    const visit = detailQuery.data;
    setCustomerId(visit.customer_id);
    setVisitDate(visit.visit_date);
    setOwnerId(visit.owner_manager_id === null ? "" : visit.owner_manager_id);
    setOurParticipants(visit.our_participants);
    setTheirParticipants(visit.their_participants ?? []);
    setSummary(visit.summary);
    setConclusions(visit.key_conclusions ?? "");
    setHydrated(true);
  }, [isEdit, hydrated, detailQuery.data]);

  useEffect(() => {
    if (isEdit || ownerId !== "" || !customerQuery.data) return;
    setOwnerId(customerQuery.data.manager_id ?? "");
  }, [isEdit, ownerId, customerQuery.data]);

  const createMutation = useMutation({
    mutationFn: (payload: VisitCreateInput) => visitApi.create(payload),
    onSuccess: (visit) => {
      toast.success("走访记录已保存");
      invalidateAfterWrite(visit.customer_id, visit.id);
      void navigate(`/visits/${visit.id}`);
    },
    onError: handleError,
  });

  const updateMutation = useMutation({
    mutationFn: (payload: VisitUpdateInput) => visitApi.update(visitId as number, payload),
    onSuccess: (visit) => {
      toast.success("走访记录已更新");
      invalidateAfterWrite(visit.customer_id, visit.id);
      void navigate(`/visits/${visit.id}`);
    },
    onError: handleError,
  });

  function invalidateAfterWrite(targetCustomerId: number, targetVisitId: number) {
    void queryClient.invalidateQueries({ queryKey: ["visit", targetVisitId] });
    void queryClient.invalidateQueries({ queryKey: ["visits"] });
    void queryClient.invalidateQueries({ queryKey: ["customer", targetCustomerId] });
    void queryClient.invalidateQueries({ queryKey: ["customers"] });
    void queryClient.invalidateQueries({ queryKey: ["follow-ups"] });
    void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
  }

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
    if (!visitDate) errors.visit_date = "请选择走访日期";
    if (visitDate > today) errors.visit_date = "走访日期不可晚于今天";
    if (ourParticipants.length === 0) errors.our_participants = "请至少填写 1 位我方参与人员";
    if (summary.trim().length < 20) errors.summary = `沟通内容摘要至少 20 字（当前 ${summary.trim().length} 字）`;

    const followUps: FollowUpInlineInput[] = [];
    if (!isEdit) {
      for (const [index, row] of rows.entries()) {
        const hasAny = row.content.trim() || row.due_date || row.status_note.trim();
        if (!hasAny) continue;
        if (row.content.trim().length < 5) {
          errors[`follow_ups.${index}.content`] = "事项内容至少 5 字";
          continue;
        }
        if (!row.due_date) {
          errors[`follow_ups.${index}.due_date`] = "请选择截止日期";
          continue;
        }
        if (row.due_date < today) {
          errors[`follow_ups.${index}.due_date`] = "截止日期不可早于今天";
          continue;
        }
        followUps.push({
          content: row.content.trim(),
          due_date: row.due_date,
          priority: row.priority,
          status_note: row.status_note.trim() || null,
        });
      }
    }

    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      // 把第一条错误滚进视野，否则表单很长时用户看不到提示
      document.querySelector("[aria-invalid='true']")?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    setFieldErrors({});

    if (isEdit) {
      updateMutation.mutate({
        visit_date: visitDate,
        our_participants: ourParticipants,
        their_participants: theirParticipants.length ? theirParticipants : null,
        summary: summary.trim(),
        key_conclusions: conclusions.trim() || null,
        owner_manager_id: ownerId === "" ? null : ownerId,
      });
      return;
    }

    createMutation.mutate({
      customer_id: customerId as number,
      visit_date: visitDate,
      our_participants: ourParticipants,
      their_participants: theirParticipants.length ? theirParticipants : null,
      summary: summary.trim(),
      key_conclusions: conclusions.trim() || null,
      owner_manager_id: ownerId === "" ? null : ownerId,
      follow_ups: followUps,
    });
  }

  const pending = createMutation.isPending || updateMutation.isPending;

  if (isEdit && detailQuery.isLoading) {
    return (
      <div className="flex flex-col gap-3">
        <Skeleton className="h-9 w-48" />
        <Skeleton className="h-96" />
      </div>
    );
  }

  if (isEdit && (detailQuery.isError || !detailQuery.data)) {
    return (
      <StateBlock
        tone="danger"
        icon={AlertTriangle}
        title="走访记录加载失败"
        description={detailQuery.error instanceof ApiError ? detailQuery.error.detail : "请稍后重试。"}
        action={
          <Button variant="outline" size="sm" asChild>
            <Link to="/visits">返回列表</Link>
          </Button>
        }
      />
    );
  }

  const existingFollowUps = detailQuery.data?.follow_ups ?? [];

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={isEdit ? "编辑走访" : "记录走访"}
        subtitle={
          isEdit
            ? "修改日期后，该客户的最近走访日期会按剩余记录自动重算。"
            : "保存后走访与其下跟进事项同时创建，并更新该客户的最近走访日期。"
        }
        actions={
          <Button variant="ghost" size="sm" asChild>
            <Link to={isEdit ? `/visits/${visitId}` : "/visits"}>
              <ArrowLeft className="size-3.5" />
              返回
            </Link>
          </Button>
        }
      />

      <form onSubmit={handleSubmit} className="flex flex-col gap-3">
        <Card>
          <CardHeader>
            <CardTitle>基本信息</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid gap-3 sm:grid-cols-2">
              <FormField
                label="客户"
                htmlFor="customer_id"
                required
                error={fieldErrors.customer_id}
                hint={isEdit ? "客户不可更改；如需记录到其它客户，请新建一条走访" : undefined}
              >
                {isEdit ? (
                  <Input
                    value={detailQuery.data?.customer_name ?? ""}
                    readOnly
                    disabled
                    className="bg-muted/60"
                  />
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
                label="走访日期"
                htmlFor="visit_date"
                required
                error={fieldErrors.visit_date}
                hint="不可晚于今天"
              >
                <Input
                  id="visit_date"
                  type="date"
                  value={visitDate}
                  max={today}
                  onChange={(event) => {
                    setVisitDate(event.target.value);
                    setFieldErrors((current) => ({ ...current, visit_date: "" }));
                  }}
                  aria-invalid={Boolean(fieldErrors.visit_date)}
                />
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

              <div className="hidden sm:block" />

              <FormField
                label="我方参与人员"
                htmlFor="our_participants"
                required
                error={fieldErrors.our_participants}
                hint="回车或逗号分隔；至少 1 人"
              >
                <TagInput
                  id="our_participants"
                  value={ourParticipants}
                  onChange={(value) => {
                    setOurParticipants(value);
                    setFieldErrors((current) => ({ ...current, our_participants: "" }));
                  }}
                  placeholder="例如：张三、李四"
                  invalid={Boolean(fieldErrors.our_participants)}
                />
              </FormField>

              <FormField
                label="对方参与人员"
                htmlFor="their_participants"
                hint="选填"
                error={fieldErrors.their_participants}
              >
                <TagInput
                  id="their_participants"
                  value={theirParticipants}
                  onChange={setTheirParticipants}
                  placeholder="例如：李建国、行政部主管"
                />
              </FormField>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>沟通内容</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <FormField
              label="沟通内容摘要"
              htmlFor="summary"
              required
              error={fieldErrors.summary}
              labelExtra={`${summary.trim().length} / 2000`}
              hint="20 字以上，写清对方诉求与当前进展"
            >
              <Textarea
                id="summary"
                value={summary}
                onChange={(event) => {
                  setSummary(event.target.value);
                  setFieldErrors((current) => ({ ...current, summary: "" }));
                }}
                maxLength={2000}
                className="min-h-[100px]"
                aria-invalid={Boolean(fieldErrors.summary)}
                placeholder="对方介绍了…，现有…存在…问题，希望…"
              />
            </FormField>

            <FormField
              label="关键结论"
              htmlFor="key_conclusions"
              error={fieldErrors.key_conclusions}
              labelExtra={`${conclusions.trim().length} / 1000`}
              hint="选填。写清下一步动作与责任分工，便于后续回溯。"
            >
              <Textarea
                id="key_conclusions"
                value={conclusions}
                onChange={(event) => setConclusions(event.target.value)}
                maxLength={1000}
                className="min-h-[72px]"
              />
            </FormField>
          </CardContent>
        </Card>

        {/* 跟进事项：新建时可内联录入；编辑时只读展示并给出管理入口 */}
        {isEdit ? (
          <Card>
            <CardHeader className="flex-row items-center gap-2">
              <CardTitle>关联跟进事项</CardTitle>
              <Badge variant="outline" className="border-border bg-muted text-muted-foreground">
                {existingFollowUps.length}
              </Badge>
              <span className="text-[12px] text-muted-foreground">
                走访编辑不含事项增删，请在跟进事项页维护
              </span>
            </CardHeader>
            <CardContent>
              {existingFollowUps.length === 0 ? (
                <p className="rounded-md border border-dashed border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
                  本条走访没有关联的跟进事项。
                </p>
              ) : (
                <ul className="flex flex-col gap-1.5">
                  {existingFollowUps.map((item) => (
                    <li
                      key={item.id}
                      className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-border bg-card px-3 py-2"
                    >
                      <FollowUpStatusBadge status={item.status} />
                      <PriorityBadge priority={item.priority} />
                      <span className="min-w-0 flex-1 truncate text-[13px]">{item.content}</span>
                      <span className="shrink-0 text-[12px] text-muted-foreground">
                        截止 {formatDate(item.due_date)}
                        {item.days_remaining !== null ? `（${dueOffsetText(item.days_remaining)}）` : ""}
                      </span>
                      <Button variant="ghost" size="sm" className="h-6 px-1.5 text-[12px]" asChild>
                        <Link to={`/follow-ups/${item.id}/edit`}>编辑</Link>
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        ) : (
          <Card>
            <CardHeader className="flex-row items-center gap-2">
              <CardTitle>跟进事项</CardTitle>
              <span className="text-[12px] text-muted-foreground">
                与走访同一事务创建；留空的行会被忽略
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="ml-auto"
                onClick={() => setRows((current) => [...current, emptyRow()])}
              >
                <Plus className="size-3.5" />
                添加跟进事项
              </Button>
            </CardHeader>
            <CardContent className="flex flex-col gap-2">
              {rows.length === 0 ? (
                <p className="rounded-md border border-dashed border-border bg-muted/25 px-3 py-2 text-[12.5px] text-muted-foreground">
                  暂无跟进事项。若本次走访产生了待办，点右上角「添加跟进事项」录入，它们会进入到期提醒。
                </p>
              ) : (
                rows.map((row, index) => (
                  <div
                    key={row.key}
                    className="flex flex-col gap-2 rounded-md border border-border bg-muted/20 p-2.5"
                  >
                    <div className="flex items-center gap-2">
                      <span className="text-[12px] font-medium text-muted-foreground">
                        事项 {index + 1}
                      </span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        className="ml-auto size-6 text-destructive hover:bg-destructive/10"
                        title="移除这一行"
                        onClick={() => setRows((current) => current.filter((item) => item.key !== row.key))}
                      >
                        <Trash2 className="size-3" />
                      </Button>
                    </div>

                    <div className="grid gap-2 sm:grid-cols-[1fr_150px_110px]">
                      <FormField
                        label="事项内容"
                        htmlFor={`fu-content-${row.key}`}
                        error={fieldErrors[`follow_ups.${index}.content`]}
                      >
                        <Input
                          id={`fu-content-${row.key}`}
                          value={row.content}
                          maxLength={500}
                          placeholder="例如：完成二期厂房现场勘测并出具网络方案"
                          onChange={(event) =>
                            setRows((current) =>
                              current.map((item) =>
                                item.key === row.key ? { ...item, content: event.target.value } : item,
                              ),
                            )
                          }
                          aria-invalid={Boolean(fieldErrors[`follow_ups.${index}.content`])}
                        />
                      </FormField>

                      <FormField
                        label="截止日期"
                        htmlFor={`fu-due-${row.key}`}
                        error={fieldErrors[`follow_ups.${index}.due_date`]}
                      >
                        <Input
                          id={`fu-due-${row.key}`}
                          type="date"
                          value={row.due_date}
                          min={today}
                          onChange={(event) =>
                            setRows((current) =>
                              current.map((item) =>
                                item.key === row.key ? { ...item, due_date: event.target.value } : item,
                              ),
                            )
                          }
                          aria-invalid={Boolean(fieldErrors[`follow_ups.${index}.due_date`])}
                        />
                      </FormField>

                      <FormField label="优先级" htmlFor={`fu-priority-${row.key}`}>
                        <Select
                          id={`fu-priority-${row.key}`}
                          value={row.priority}
                          onChange={(event) =>
                            setRows((current) =>
                              current.map((item) =>
                                item.key === row.key
                                  ? { ...item, priority: event.target.value as Priority }
                                  : item,
                              ),
                            )
                          }
                        >
                          <option value="high">高</option>
                          <option value="medium">中</option>
                          <option value="low">低</option>
                        </Select>
                      </FormField>
                    </div>

                    <FormField label="状态备注" htmlFor={`fu-note-${row.key}`} hint="选填">
                      <Input
                        id={`fu-note-${row.key}`}
                        value={row.status_note}
                        maxLength={300}
                        placeholder="例如：已发出需求确认邮件，等待对方技术回复"
                        onChange={(event) =>
                          setRows((current) =>
                            current.map((item) =>
                              item.key === row.key ? { ...item, status_note: event.target.value } : item,
                            ),
                          )
                        }
                      />
                    </FormField>
                  </div>
                ))
              )}
            </CardContent>
          </Card>
        )}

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
            {isEdit ? "保存修改" : "保存走访"}
          </Button>
          <Button type="button" variant="outline" size="sm" asChild>
            <Link to={isEdit ? `/visits/${visitId}` : "/visits"}>取消</Link>
          </Button>
        </div>
      </form>
    </div>
  );
}
