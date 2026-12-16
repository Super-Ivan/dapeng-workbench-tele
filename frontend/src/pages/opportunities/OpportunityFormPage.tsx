import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Loader2, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { customerApi } from "@/api/customers";
import { monitorApi } from "@/api/monitor";
import { orgApi } from "@/api/org";
import {
  opportunityApi,
  type OpportunityCreateInput,
  type OpportunityStage,
  type OpportunityUpdateInput,
} from "@/api/opportunities";
import { visitApi } from "@/api/visits";
import { CustomerPicker } from "@/components/common/CustomerPicker";
import { ConfirmDialog } from "@/components/common/ConfirmDialog";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";
import { IN_PROGRESS_STAGES, OPPORTUNITY_STAGE_LABEL, formatDate, todayISO } from "@/lib/format";

/**
 * 新增 / 编辑商机。
 *
 * ## 三处需要解释的取舍
 *
 * 1. **重名提示放在**提交前**，而不是依赖响应体**。后端的做法是「先创建、再把
 *    `duplicate_warning` 放进响应体」（m3 §2.1：重名不阻断）。如果照搬，用户看到警告时
 *    商机**已经建好了**，「确认继续？」就成了一句废话。因此这里在提交前用列表接口
 *    按 `customer_id` 查一次在途商机、比对名称，命中则弹确认框；用户确认后才带
 *    `force=true` 提交。这样 PRD §4.1 的「确认继续？」才名副其实，审计里的
 *    `duplicate_confirmed` 也才真的代表用户点过头。
 *    响应体里的 `duplicate_warning` 仍然读 —— 作为并发场景下的兜底提示。
 *
 * 2. **编辑页不提供「阶段」与「关联客户」**。后端 `OpportunityUpdate` 不含
 *    `stage`（阶段必须走 `POST /{id}/stage`，否则回退备注等规则就有后门）也不含
 *    `customer_id`（换客户不是编辑、是重建）。与其放一个保存时不生效的控件，不如不放。
 *
 * 3. **`?from_visit={id}` 进入时客户锁定**。商机只能属于该走访的客户，允许改客户
 *    会让 `source_visit_id` 指向别家客户的走访 —— 那是数据不一致，不是灵活性。
 */
export function OpportunityFormPage() {
  const params = useParams<{ id: string }>();
  const opportunityId = params.id ? Number(params.id) : null;
  const isEdit = opportunityId !== null;

  const [searchParams] = useSearchParams();
  // PRD §3.1 规定的入口参数是 `from_visit`；同时兼容后端同义的 `from_visit_id`
  const fromVisitParam = searchParams.get("from_visit") ?? searchParams.get("from_visit_id");
  const fromVisitId = fromVisitParam ? Number(fromVisitParam) : null;
  // 客户详情页「新增商机」带入的客户（PRD §3.2 客户详情页商机区）
  const presetCustomerParam = searchParams.get("customer_id");
  const presetCustomerId =
    presetCustomerParam && Number.isFinite(Number(presetCustomerParam)) ? Number(presetCustomerParam) : null;
  /**
   * 项目详情页「新增商机」带入的项目（D109）。项目 id 是**字符串业务键**，不转数字。
   * 带入后仍可清除 —— 清掉即本次不关联（不是「关联到空项目」）。
   */
  const presetProjectParam = searchParams.get("project_id");
  const presetProjectId = presetProjectParam && presetProjectParam.trim() !== "" ? presetProjectParam : null;

  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const today = todayISO();

  const [title, setTitle] = useState("");
  const [customerId, setCustomerId] = useState<number | null>(presetCustomerId);
  const [stage, setStage] = useState<OpportunityStage>("lead");
  const [estAmount, setEstAmount] = useState("");
  const [actualAmount, setActualAmount] = useState("");
  const [estCloseDate, setEstCloseDate] = useState("");
  const [nextAction, setNextAction] = useState("");
  const [nextActionDate, setNextActionDate] = useState("");
  const [ownerId, setOwnerId] = useState<number | "">("");
  /**
   * 关联项目（D109）。`originalProjectId` 用于「清除后还能撤销」——
   * 没有它的话，用户手滑点掉关联就只能退出去重进。
   */
  const [projectId, setProjectId] = useState<string | null>(isEdit ? null : presetProjectId);
  const [originalProjectId, setOriginalProjectId] = useState<string | null>(isEdit ? null : presetProjectId);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [duplicateHit, setDuplicateHit] = useState<{ stage: string } | null>(null);

  const detailQuery = useQuery({
    queryKey: ["opportunity", opportunityId],
    queryFn: () => opportunityApi.detail(opportunityId as number),
    enabled: isEdit,
  });

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  // 从走访进来时先取该走访，用它的客户预填并锁定
  const visitQuery = useQuery({
    queryKey: ["visit", fromVisitId],
    queryFn: () => visitApi.detail(fromVisitId as number),
    enabled: fromVisitId !== null && !isEdit,
  });

  const customerQuery = useQuery({
    queryKey: ["customer", customerId],
    queryFn: () => customerApi.detail(customerId as number),
    enabled: customerId !== null && !isEdit,
  });

  /**
   * 带入项目的名称。建单时只为「显示给人看」——`project_id` 本身来自 URL，
   * 不依赖这次查询成功；查不到就回落到显示 id，提交仍由后端校验并给出可读错误。
   */
  const projectQuery = useQuery({
    queryKey: ["monitor", "projectDetail", projectId],
    queryFn: () => monitorApi.projectDetail(projectId as string),
    enabled: !isEdit && projectId !== null,
  });

  const [hydrated, setHydrated] = useState(!isEdit);
  useEffect(() => {
    if (!isEdit || hydrated || !detailQuery.data) return;
    const item = detailQuery.data;
    setTitle(item.title);
    setCustomerId(item.customer_id);
    setStage(item.stage);
    setEstAmount(item.est_amount === null ? "" : String(item.est_amount));
    setActualAmount(item.actual_amount === null ? "" : String(item.actual_amount));
    setEstCloseDate(item.est_close_date ?? "");
    setNextAction(item.next_action ?? "");
    setNextActionDate(item.next_action_date ?? "");
    setOwnerId(item.owner_manager_id ?? "");
    setProjectId(item.project_id);
    setOriginalProjectId(item.project_id);
    setHydrated(true);
  }, [isEdit, hydrated, detailQuery.data]);

  // 走访 → 客户：客户与经理都跟着走访走
  useEffect(() => {
    if (isEdit || customerId !== null || !visitQuery.data) return;
    setCustomerId(visitQuery.data.customer_id);
  }, [isEdit, customerId, visitQuery.data]);

  // 选中客户后把负责人默认填成该客户的客户经理（可改）—— 与后端「未显式指定时
  // 取客户当前经理」一致，避免界面显示空、保存后却有值
  useEffect(() => {
    if (isEdit || ownerId !== "" || !customerQuery.data) return;
    setOwnerId(customerQuery.data.manager_id ?? "");
  }, [isEdit, ownerId, customerQuery.data]);

  const createMutation = useMutation({
    mutationFn: (payload: OpportunityCreateInput) => opportunityApi.create(payload, fromVisitId ?? undefined),
    onSuccess: (created) => {
      if (created.duplicate_warning) {
        // 只可能出现在并发场景（提交前那一次检查之后、写入之前别人建了同名的）
        toast.info(created.duplicate_warning);
      } else {
        toast.success("商机已创建");
      }
      invalidateAfterWrite(created.customer_id);
      void navigate(`/opportunities/${created.id}`);
    },
    onError: handleError,
  });

  const updateMutation = useMutation({
    mutationFn: (payload: OpportunityUpdateInput) => opportunityApi.update(opportunityId as number, payload),
    onSuccess: (updated) => {
      if (updated.duplicate_warning) toast.info(updated.duplicate_warning);
      else toast.success("商机已更新");
      invalidateAfterWrite(updated.customer_id);
      void navigate(`/opportunities/${updated.id}`);
    },
    onError: handleError,
  });

  function invalidateAfterWrite(targetCustomerId: number) {
    void queryClient.invalidateQueries({ queryKey: ["opportunities"] });
    void queryClient.invalidateQueries({ queryKey: ["opportunity"] });
    void queryClient.invalidateQueries({ queryKey: ["opportunity-badge"] });
    void queryClient.invalidateQueries({ queryKey: ["customer", targetCustomerId] });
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

  function collectErrors(): Record<string, string> {
    const errors: Record<string, string> = {};
    const trimmed = title.trim();
    if (trimmed.length < 5) errors.title = `商机名称至少 5 字（当前 ${trimmed.length} 字）`;
    if (trimmed.length > 100) errors.title = "商机名称不超过 100 字";
    if (customerId === null) errors.customer_id = "请选择关联客户";

    const est = toNumberOrNull(estAmount);
    const actual = toNumberOrNull(actualAmount);
    if (est !== null && est < 0) errors.est_amount = "预计金额不可为负数";
    if (actual !== null && actual < 0) errors.actual_amount = "实际金额不可为负数";
    if (nextAction.trim().length > 200) errors.next_action = "下一步行动不超过 200 字";
    return errors;
  }

  function buildPayload(force: boolean): OpportunityCreateInput {
    return {
      customer_id: customerId as number,
      title: title.trim(),
      stage,
      est_amount: toNumberOrNull(estAmount),
      actual_amount: toNumberOrNull(actualAmount),
      est_close_date: estCloseDate || null,
      next_action: nextAction.trim() || null,
      next_action_date: nextActionDate || null,
      owner_manager_id: ownerId === "" ? null : ownerId,
      project_id: projectId,
      ...(force ? { force: true } : {}),
    };
  }

  /**
   * 提交前查一次同客户下的同名「在途」商机。
   *
   * 按 `customer_id` 拉在途清单后在本地做**精确**比对，而不是把标题塞进 `keyword` ——
   * 后者的匹配规则（包含匹配？分词？）一旦变化，这个校验就会悄悄失效，
   * 而失效的表现是「重名提示再也不出现」，没人会注意到。
   */
  async function findDuplicate(targetCustomerId: number): Promise<{ stage: string } | null> {
    const page = await opportunityApi.list({
      customer_id: targetCustomerId,
      stages: [...IN_PROGRESS_STAGES] as OpportunityStage[],
      page_size: 100,
    });
    const wanted = title.trim();
    const hit = page.items.find((item) => item.title.trim() === wanted);
    return hit ? { stage: hit.stage } : null;
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    const errors = collectErrors();
    if (Object.keys(errors).length > 0) {
      setFieldErrors(errors);
      document.querySelector("[aria-invalid='true']")?.scrollIntoView({ block: "center", behavior: "smooth" });
      return;
    }
    setFieldErrors({});

    if (isEdit) {
      const payload: OpportunityUpdateInput = {
        title: title.trim(),
        est_amount: toNumberOrNull(estAmount),
        actual_amount: toNumberOrNull(actualAmount),
        est_close_date: estCloseDate || null,
        next_action: nextAction.trim() || null,
        next_action_date: nextActionDate || null,
        owner_manager_id: ownerId === "" ? null : ownerId,
        // 不发送 project_id：编辑页不动项目关联，不发即保持原样（后端 exclude_unset 语义）
      };
      updateMutation.mutate(payload);
      return;
    }

    // 先查重名，命中就停下弹确认框 —— 确认后才真正写入
    const duplicate = await findDuplicate(customerId as number).catch(() => null);
    if (duplicate) {
      setDuplicateHit(duplicate);
      return;
    }
    createMutation.mutate(buildPayload(false));
  }

  const pending = createMutation.isPending || updateMutation.isPending;
  const estClosePast = estCloseDate !== "" && estCloseDate < today;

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
        title="商机加载失败"
        description={detailQuery.error instanceof ApiError ? detailQuery.error.detail : "请稍后重试。"}
        action={
          <Button variant="outline" size="sm" asChild>
            <Link to="/opportunities">返回看板</Link>
          </Button>
        }
      />
    );
  }

  const customerLocked = isEdit || fromVisitId !== null;

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={isEdit ? "编辑商机" : "新增商机"}
        subtitle={
          isEdit
            ? "阶段不在这里修改 —— 请回详情页用进度条流转，那里会记录原因与操作者。"
            : "保存后写入一条阶段变更记录；关联客户决定默认负责人。"
        }
        actions={
          <Button variant="ghost" size="sm" asChild>
            <Link to={isEdit ? `/opportunities/${opportunityId}` : "/opportunities"}>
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
                label="商机名称"
                htmlFor="title"
                required
                error={fieldErrors.title}
                labelExtra={`${title.trim().length} / 100`}
                hint="5 字以上，写清「谁 + 买什么」，例如：XX集团二期专线扩容"
              >
                <Input
                  id="title"
                  value={title}
                  maxLength={100}
                  onChange={(event) => {
                    setTitle(event.target.value);
                    setFieldErrors((current) => ({ ...current, title: "" }));
                  }}
                  aria-invalid={Boolean(fieldErrors.title)}
                  placeholder="例如：XX集团二期专线扩容"
                />
              </FormField>

              <FormField
                label="关联客户"
                htmlFor="customer_id"
                required
                error={fieldErrors.customer_id}
                hint={
                  customerLocked
                    ? isEdit
                      ? "客户不可更改；如需换客户，请新建一条商机"
                      : "本条商机由该走访创建，客户随走访固定"
                    : customerQuery.data?.primary_sector_name
                      ? `所属板块：${customerQuery.data.primary_sector_name}（随客户确定，不单独修改）`
                      : "选中后自动带入客户经理与所属板块"
                }
              >
                {customerLocked ? (
                  <Input
                    value={
                      isEdit
                        ? (detailQuery.data?.customer_name ?? "")
                        : (visitQuery.data?.customer_name ?? "")
                    }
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

              {!isEdit ? (
                <FormField
                  label="初始阶段"
                  htmlFor="stage"
                  hint="保存后想改阶段，请到详情页流转（会记录变更原因）"
                >
                  <Select
                    id="stage"
                    value={stage}
                    onChange={(event) => setStage(event.target.value as OpportunityStage)}
                  >
                    {Object.entries(OPPORTUNITY_STAGE_LABEL).map(([value, label]) => (
                      <option key={value} value={value}>
                        {label}
                      </option>
                    ))}
                  </Select>
                </FormField>
              ) : null}

              <FormField
                label="负责客户经理"
                htmlFor="owner_manager_id"
                error={fieldErrors.owner_manager_id}
                hint="留空则取客户当前客户经理；写入后为快照，不随客户经理变更而变"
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

              {/*
                所属项目（D109）。只在**新增**且 URL 带 `?project_id=` 时出现 ——
                项目详情页的「新增商机」走这条路进来。
                做成「可见且可清除」而不是只读展示：用户可能点错了项目，
                要能当场去掉，而不是退出去重来。
              */}
              {!isEdit && projectId !== null ? (
                <FormField
                  label="所属项目"
                  hint="由项目详情页带入；清除后本条商机将不与任何项目关联"
                >
                  <div className="flex items-center gap-2 rounded-md border border-primary/20 bg-secondary/40 px-2.5 py-1.5">
                    <span className="min-w-0 flex-1 truncate text-[13px] text-secondary-foreground">
                      {projectQuery.data?.name ?? projectId}
                    </span>
                    <button
                      type="button"
                      className="shrink-0 text-[12px] text-muted-foreground underline-offset-2 transition-colors hover:text-destructive hover:underline"
                      onClick={() => setProjectId(null)}
                    >
                      清除
                    </button>
                  </div>
                </FormField>
              ) : !isEdit && originalProjectId !== null ? (
                // 清除后给一次反悔机会 —— 否则手滑就得退出去重进
                <FormField label="所属项目" hint="已清除关联，本条商机保存后不与任何项目关联">
                  <div className="flex items-center gap-2 rounded-md border border-dashed border-border bg-muted/25 px-2.5 py-1.5">
                    <span className="min-w-0 flex-1 truncate text-[13px] text-muted-foreground line-through">
                      {originalProjectId}
                    </span>
                    <button
                      type="button"
                      className="shrink-0 text-[12px] text-primary underline-offset-2 hover:underline"
                      onClick={() => setProjectId(originalProjectId)}
                    >
                      撤销
                    </button>
                  </div>
                </FormField>
              ) : null}
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>金额与签约</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="grid gap-3 sm:grid-cols-3">
              <FormField
                label="预计金额（万元）"
                htmlFor="est_amount"
                error={fieldErrors.est_amount}
                hint="选填。看板统计会把未填的条数单独标出"
              >
                <Input
                  id="est_amount"
                  type="number"
                  min={0}
                  step="0.1"
                  value={estAmount}
                  onChange={(event) => {
                    setEstAmount(event.target.value);
                    setFieldErrors((current) => ({ ...current, est_amount: "" }));
                  }}
                  aria-invalid={Boolean(fieldErrors.est_amount)}
                  placeholder="例如：500"
                />
              </FormField>

              <FormField
                label="实际金额（万元）"
                htmlFor="actual_amount"
                error={fieldErrors.actual_amount}
                hint="签约后回填；推进至「签约录单」时会提示补录"
              >
                <Input
                  id="actual_amount"
                  type="number"
                  min={0}
                  step="0.1"
                  value={actualAmount}
                  onChange={(event) => {
                    setActualAmount(event.target.value);
                    setFieldErrors((current) => ({ ...current, actual_amount: "" }));
                  }}
                  aria-invalid={Boolean(fieldErrors.actual_amount)}
                  placeholder="例如：480"
                />
              </FormField>

              <FormField
                label="预计签约日期"
                htmlFor="est_close_date"
                error={fieldErrors.est_close_date}
                hint={
                  estClosePast ? (
                    // m3 §4.5：过去的日期**允许保存** —— 真实场景是先谈定、后补录。
                    // 因此这里是黄色软提示而非红框：红框意味着「不改正就交不了」
                    <span className="text-amber-700">
                      该日期已过，请确认是否已实际签约（若已签约建议直接推进阶段）
                    </span>
                  ) : (
                    "选填。填过去的日期也允许保存，仅作提示"
                  )
                }
              >
                <Input
                  id="est_close_date"
                  type="date"
                  value={estCloseDate}
                  onChange={(event) => setEstCloseDate(event.target.value)}
                  aria-invalid={Boolean(fieldErrors.est_close_date)}
                  className={estClosePast ? "border-amber-300" : undefined}
                />
              </FormField>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex-row items-center gap-2">
            <CardTitle>下一步行动</CardTitle>
            <span className="text-[12px] text-muted-foreground">
              在途商机应有明确的下一步与日期，超期会在看板与导航角标上标出
            </span>
          </CardHeader>
          <CardContent>
            <div className="grid gap-3 sm:grid-cols-[1fr_170px]">
              <FormField
                label="行动描述"
                htmlFor="next_action"
                error={fieldErrors.next_action}
                labelExtra={`${nextAction.trim().length} / 200`}
              >
                <Textarea
                  id="next_action"
                  rows={2}
                  value={nextAction}
                  maxLength={200}
                  onChange={(event) => setNextAction(event.target.value)}
                  aria-invalid={Boolean(fieldErrors.next_action)}
                  placeholder="例如：下周三前把扩容方案初稿发给对方技术负责人"
                />
              </FormField>

              <FormField label="行动日期" htmlFor="next_action_date" error={fieldErrors.next_action_date}>
                <Input
                  id="next_action_date"
                  type="date"
                  value={nextActionDate}
                  onChange={(event) => setNextActionDate(event.target.value)}
                  aria-invalid={Boolean(fieldErrors.next_action_date)}
                />
              </FormField>
            </div>
          </CardContent>
        </Card>

        {fromVisitId !== null && !isEdit ? (
          <p className="rounded-md border border-primary/20 bg-secondary/40 px-3 py-2 text-[12.5px] text-secondary-foreground">
            由 {formatDate(visitQuery.data?.visit_date)} 对「{visitQuery.data?.customer_name ?? "该客户"}」的走访创建，
            商机会带上来源走访并可相互跳转。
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
            {isEdit ? "保存修改" : "保存商机"}
          </Button>
          <Button type="button" variant="outline" size="sm" asChild>
            <Link to={isEdit ? `/opportunities/${opportunityId}` : "/opportunities"}>取消</Link>
          </Button>
        </div>
      </form>

      <ConfirmDialog
        open={duplicateHit !== null}
        onOpenChange={(open) => {
          if (!open) setDuplicateHit(null);
        }}
        title="该客户已有同名在途商机"
        description={`「${title.trim()}」在「${customerQuery.data?.name ?? "该客户"}」名下已有一条在途商机，当前阶段是「${
          duplicateHit ? (OPPORTUNITY_STAGE_LABEL[duplicateHit.stage] ?? duplicateHit.stage) : ""
        }」。确认这是两条不同的机会吗？`}
        confirmLabel="仍然创建"
        onConfirm={() => {
          setDuplicateHit(null);
          createMutation.mutate(buildPayload(true));
        }}
      />
    </div>
  );
}

/** 数字输入的草稿 → 数字。空串与非法值都归为 `null`（后端把 null 视为「未填」）。 */
function toNumberOrNull(value: string): number | null {
  if (value.trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}
