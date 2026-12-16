import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft, Loader2, Save } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { customerApi, type CustomerCreateInput } from "@/api/customers";
import { orgApi } from "@/api/org";
import { FormField } from "@/components/common/FormField";
import { PageHeader, StateBlock } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/lib/api";

/** 表单字段名 → 值。全部用字符串保存，交给后端做长度与必填校验。 */
type FormState = {
  direct_sales_code: string;
  name: string;
  district: string;
  service_center: string;
  direct_sales_person: string;
  manager_id: string;
  contact_person: string;
  contact_phone: string;
  address: string;
  local_note: string;
};

const EMPTY: FormState = {
  direct_sales_code: "",
  name: "",
  district: "",
  service_center: "",
  direct_sales_person: "",
  manager_id: "",
  contact_person: "",
  contact_phone: "",
  address: "",
  local_note: "",
};

/**
 * 新增 / 编辑客户。
 *
 * 同一个组件服务两个路由（`/customers/create` 与 `/customers/:id/edit`）：
 * 字段、校验、错误映射完全一致，唯一差别是初值来源与提交动词。
 * 拆成两个页面的话，改动一处字段必然忘记另一处。
 *
 * **错误映射**：后端 `BusinessError` 会带 `field`（例如「该直销编码已存在」带
 * `field="direct_sales_code"`），这里据此把红框打到对应输入框上 ——
 * 这正是后端在异常体里加 `field` 的用途，不用它就只能把错误堆在页面顶部，
 * 用户得自己找是哪个框填错了。
 */
export function CustomerFormPage() {
  const params = useParams<{ id: string }>();
  const customerId = params.id ? Number(params.id) : null;
  const isEdit = customerId !== null;

  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const toast = useToast();

  const [form, setForm] = useState<FormState>(EMPTY);
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<keyof FormState, string>>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const detailQuery = useQuery({
    queryKey: ["customer", customerId],
    queryFn: () => customerApi.detail(customerId as number),
    enabled: isEdit,
  });

  const managersQuery = useQuery({ queryKey: ["managers"], queryFn: () => orgApi.managers() });

  // 只在拿到详情时回填一次。用「是否已回填」的标记而不是监听 detailQuery.data，
  // 否则每次后台重取（invalidate）都会把用户正在填的内容覆盖掉。
  const [hydrated, setHydrated] = useState(!isEdit);
  useEffect(() => {
    if (!isEdit || hydrated || !detailQuery.data) return;
    const customer = detailQuery.data;
    setForm({
      direct_sales_code: customer.direct_sales_code,
      name: customer.name,
      district: customer.district ?? "",
      service_center: customer.service_center ?? "",
      direct_sales_person: customer.direct_sales_person ?? "",
      manager_id: customer.manager_id === null ? "" : String(customer.manager_id),
      contact_person: customer.contact_person ?? "",
      contact_phone: customer.contact_phone ?? "",
      address: customer.address ?? "",
      local_note: customer.local_note ?? "",
    });
    setHydrated(true);
  }, [isEdit, hydrated, detailQuery.data]);

  const mutation = useMutation({
    mutationFn: (payload: CustomerCreateInput) =>
      isEdit ? customerApi.update(customerId as number, payload) : customerApi.create(payload),
    onSuccess: (customer) => {
      toast.success(isEdit ? "客户信息已保存" : "客户已创建");
      void queryClient.invalidateQueries({ queryKey: ["customers"] });
      void queryClient.invalidateQueries({ queryKey: ["customer", customer.id] });
      void queryClient.invalidateQueries({ queryKey: ["dashboard"] });
      void navigate(`/customers/${customer.id}`);
    },
    onError: (err) => {
      if (err instanceof ApiError) {
        if (err.field && err.field in EMPTY) {
          setFieldErrors({ [err.field as keyof FormState]: err.detail });
          setFormError(null);
          return;
        }
        setFormError(err.detail);
        return;
      }
      setFormError("保存失败，请重试");
    },
  });

  function update<K extends keyof FormState>(key: K, value: string) {
    setForm((current) => ({ ...current, [key]: value }));
    // 用户一动手就把该字段的旧错误清掉，不让红框一直挂着
    setFieldErrors((current) => (current[key] ? { ...current, [key]: undefined } : current));
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFormError(null);

    const localErrors: Partial<Record<keyof FormState, string>> = {};
    if (!form.direct_sales_code.trim()) localErrors.direct_sales_code = "请填写直销编码";
    if (!form.name.trim()) localErrors.name = "请填写客户名称";
    if (Object.keys(localErrors).length > 0) {
      setFieldErrors(localErrors);
      return;
    }

    const payload: CustomerCreateInput = {
      direct_sales_code: form.direct_sales_code.trim(),
      name: form.name.trim(),
      district: form.district.trim() || null,
      service_center: form.service_center.trim() || null,
      direct_sales_person: form.direct_sales_person.trim() || null,
      manager_id: form.manager_id === "" ? null : Number(form.manager_id),
      contact_person: form.contact_person.trim() || null,
      contact_phone: form.contact_phone.trim() || null,
      address: form.address.trim() || null,
      local_note: form.local_note.trim() || null,
    };
    mutation.mutate(payload);
  }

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
        title="客户加载失败"
        description={detailQuery.error instanceof ApiError ? detailQuery.error.detail : "请稍后重试。"}
        action={
          <Button variant="outline" size="sm" asChild>
            <Link to="/customers">返回列表</Link>
          </Button>
        }
      />
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <PageHeader
        title={isEdit ? "编辑客户" : "新增客户"}
        subtitle={
          isEdit
            ? "上游字段（编码/名称/区县局等）改动后仍以本地值为准，下次 CRM 导入会覆盖它们。"
            : "客户名称与直销编码为必填。新增后可在详情页维护板块归属。"
        }
        actions={
          <Button variant="ghost" size="sm" asChild>
            <Link to={isEdit ? `/customers/${customerId}` : "/customers"}>
              <ArrowLeft className="size-3.5" />
              返回
            </Link>
          </Button>
        }
      />

      <form onSubmit={handleSubmit} className="flex flex-col gap-3">
        <Card>
          <CardContent className="pt-4">
            <div className="grid gap-3 sm:grid-cols-2">
              <FormField
                label="客户名称"
                htmlFor="name"
                required
                error={fieldErrors.name}
                className="sm:col-span-2"
              >
                <Input
                  id="name"
                  value={form.name}
                  onChange={(event) => update("name", event.target.value)}
                  maxLength={100}
                  placeholder="例如：示例新能源科技有限公司"
                  aria-invalid={Boolean(fieldErrors.name)}
                  autoFocus={!isEdit}
                />
              </FormField>

              <FormField
                label="直销编码"
                htmlFor="direct_sales_code"
                required
                hint="CRM 中的唯一标识，同一编码只能对应一个客户"
                error={fieldErrors.direct_sales_code}
              >
                <Input
                  id="direct_sales_code"
                  value={form.direct_sales_code}
                  onChange={(event) => update("direct_sales_code", event.target.value)}
                  maxLength={50}
                  placeholder="例如：DP0001"
                  className="font-mono"
                  aria-invalid={Boolean(fieldErrors.direct_sales_code)}
                />
              </FormField>

              <FormField label="客户经理" htmlFor="manager_id" error={fieldErrors.manager_id}>
                <Select
                  id="manager_id"
                  value={form.manager_id}
                  onChange={(event) => update("manager_id", event.target.value)}
                >
                  <option value="">未指定</option>
                  {(managersQuery.data ?? []).map((manager) => (
                    <option key={manager.id} value={manager.id}>
                      {manager.name}
                      {manager.group_name ? `（${manager.group_name}）` : ""}
                    </option>
                  ))}
                </Select>
              </FormField>

              <FormField label="区县局" htmlFor="district" error={fieldErrors.district}>
                <Input
                  id="district"
                  value={form.district}
                  onChange={(event) => update("district", event.target.value)}
                  maxLength={50}
                />
              </FormField>

              <FormField label="营服中心" htmlFor="service_center" error={fieldErrors.service_center}>
                <Input
                  id="service_center"
                  value={form.service_center}
                  onChange={(event) => update("service_center", event.target.value)}
                  maxLength={50}
                />
              </FormField>

              <FormField
                label="直销人员"
                htmlFor="direct_sales_person"
                hint="与客户经理可以不是同一人"
                error={fieldErrors.direct_sales_person}
              >
                <Input
                  id="direct_sales_person"
                  value={form.direct_sales_person}
                  onChange={(event) => update("direct_sales_person", event.target.value)}
                  maxLength={50}
                />
              </FormField>

              <FormField label="联系人" htmlFor="contact_person" error={fieldErrors.contact_person}>
                <Input
                  id="contact_person"
                  value={form.contact_person}
                  onChange={(event) => update("contact_person", event.target.value)}
                  maxLength={50}
                />
              </FormField>

              <FormField label="联系电话" htmlFor="contact_phone" error={fieldErrors.contact_phone}>
                <Input
                  id="contact_phone"
                  value={form.contact_phone}
                  onChange={(event) => update("contact_phone", event.target.value)}
                  maxLength={50}
                  inputMode="tel"
                />
              </FormField>

              <FormField
                label="地址"
                htmlFor="address"
                error={fieldErrors.address}
                className="sm:col-span-2"
              >
                <Input
                  id="address"
                  value={form.address}
                  onChange={(event) => update("address", event.target.value)}
                  maxLength={200}
                />
              </FormField>

              <FormField
                label="本地备注"
                htmlFor="local_note"
                hint="仅本地可见，CRM 导入时不会被覆盖"
                error={fieldErrors.local_note}
                className="sm:col-span-2"
              >
                <Textarea
                  id="local_note"
                  value={form.local_note}
                  onChange={(event) => update("local_note", event.target.value)}
                  maxLength={500}
                  placeholder="记录客户背景、决策链、注意事项…"
                />
              </FormField>
            </div>
          </CardContent>
        </Card>

        {formError ? (
          <p
            role="alert"
            className="rounded-md border border-destructive/25 bg-destructive/8 px-3 py-2 text-[13px] text-destructive"
          >
            {formError}
          </p>
        ) : null}

        <div className="flex items-center gap-2">
          <Button type="submit" size="sm" disabled={mutation.isPending}>
            {mutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <Save className="size-3.5" />}
            {isEdit ? "保存修改" : "创建客户"}
          </Button>
          <Button type="button" variant="outline" size="sm" asChild>
            <Link to={isEdit ? `/customers/${customerId}` : "/customers"}>取消</Link>
          </Button>
        </div>
      </form>
    </div>
  );
}
