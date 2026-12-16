import { api } from "@/lib/api";
import { buildQuery } from "@/lib/query";

/** 客户主数据。对应后端 `app/schemas/customer.py`。 */

/** 后端 `Page[T]` 统一形状。 */
export type Page<T> = {
  items: T[];
  total: number;
  page: number;
  page_size: number;
};

export type SectorTag = {
  sector_id: number;
  name: string;
  color: string | null;
  is_primary: boolean;
  /** 所属板块已被软删除。标签置灰展示而非隐藏 —— 隐藏会让用户以为数据丢了。 */
  is_active: boolean;
};

/** 联系状态（派生，观察口径）。阈值见公共定义 §3.11。 */
export type ContactStatus = "active" | "to_contact" | "long_absent";

export type CustomerListItem = {
  id: number;
  direct_sales_code: string;
  name: string;
  district: string | null;
  service_center: string | null;
  direct_sales_person: string | null;
  manager_id: number | null;
  manager_name: string | null;
  is_key_customer: boolean;
  key_customer_source: "crm" | "local" | "both" | null;
  sectors: SectorTag[];
  primary_sector_name: string | null;
  last_visit_date: string | null;
  days_since_visit: number | null;
  contact_status: ContactStatus | null;
  /** 重点客户超 30 天未走访。**仅此时为真** —— 非重点客户再久也不叫「超期」。 */
  visit_overdue: boolean;
  visit_count: number;
  open_follow_up_count: number;
  /** 在途商机数（M3）。**只数在途** —— 详情页「商机」区标题用它，含已结束的条数按需另查列表接口。 */
  opportunity_count: number;
};

export type CustomerDetail = CustomerListItem & {
  contact_person: string | null;
  contact_phone: string | null;
  address: string | null;
  local_note: string | null;
  data_source: string;
  created_at: string | null;
  updated_at: string | null;
  /** 来源含 crm 时为 false —— 上游认定的重点客户不因本地操作而降级。 */
  can_cancel_key: boolean;
};

export type CustomerCreateInput = {
  direct_sales_code: string;
  name: string;
  district?: string | null;
  service_center?: string | null;
  direct_sales_person?: string | null;
  manager_id?: number | null;
  contact_person?: string | null;
  contact_phone?: string | null;
  address?: string | null;
  local_note?: string | null;
};

export type CustomerUpdateInput = Partial<CustomerCreateInput>;

/** 客户列表排序。与后端 `CUSTOMER_SORT_*` 两个取值一一对应。 */
export type CustomerSort = "recent_visit" | "visit_days";

export type CustomerListParams = {
  page?: number;
  page_size?: number;
  keyword?: string;
  sector_ids?: number[];
  manager_id?: number;
  is_key_customer?: boolean;
  contact_status?: ContactStatus;
  unclassified?: boolean;
  /**
   * `recent_visit` 最近走访在前（列表默认）；
   * `visit_days` 待走访优先、重点客户超 30 天置顶（首页「查看全部」带过来的口径）。
   */
  sort?: CustomerSort;
};

// ============================================================
// CSV 导入（HTTP 通道）
// ============================================================

/**
 * 客户导入模板的列（顺序即模板列序）。
 *
 * 与后端 `services/customer_csv.py` 的 `TEMPLATE_COLUMNS` 同源 ——
 * 导入对话框的「字段说明」直接读它拼文案，避免两处各写一份列名后悄悄漂移。
 */
export const CUSTOMER_CSV_COLUMNS = [
  "直营码",
  "客户名",
  "板块",
  "客户经理",
  "区县",
  "服务中心",
  "重点客户",
  "联系人",
  "电话",
  "地址",
  "备注",
] as const;

/**
 * 多值单元格的推荐分隔符。后端同一宽容口径：`|`、顿号、逗号都认，
 * 这里只取一个写进说明文案（用 `|` 最不容易与中文文本里的逗号混淆）。
 */
export const CUSTOMER_CSV_MULTI_SEPARATOR = "|";

/** 一行被拒的原因。`row` 是**物理行号**（表头=1），便于对着 Excel 定位。 */
export type CustomerImportError = {
  row: number;
  reason: string;
  /** 该行的直营码（能解析出来时给出），便于在文件里回查那一行。 */
  code?: string | null;
};

/**
 * 客户 CSV 导入结果。
 *
 * **逐行结果，不整批回滚**：出错的行只报该行，其余行照常入库。
 * `skipped` = 整行空白或与库中现状完全一致（重复导入同一份文件的预期结果）。
 */
export type CustomerImportResult = {
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  errors: CustomerImportError[];
  /** 文件中无法匹配到板块的板块名（去重）—— 需先去「板块管理」补上，相关行才会成功。 */
  unmatched_sectors: string[];
  /** 无法匹配到组织表成员的客户经理姓名（去重）—— 需先去「系统设置 → 组织维护」补上。 */
  unmatched_managers: string[];
};

export const customerApi = {
  list: (params: CustomerListParams = {}) => api.get<Page<CustomerListItem>>(`/customers${buildQuery(params)}`),

  detail: (id: number) => api.get<CustomerDetail>(`/customers/${id}`),

  create: (payload: CustomerCreateInput) => api.post<CustomerDetail>("/customers", payload),

  update: (id: number, payload: CustomerUpdateInput) => api.patch<CustomerDetail>(`/customers/${id}`, payload),

  remove: (id: number) => api.delete<{ detail: string }>(`/customers/${id}`),

  /** 重点客户标记走独立接口（只在服务端判定「来源含 crm 不可取消」）。 */
  setKeyCustomer: (id: number, isKeyCustomer: boolean) =>
    api.put<CustomerDetail>(`/customers/${id}/key-customer`, { is_key_customer: isKeyCustomer }),

  /** 加关联。**只加关联，不隐含改主归属**；首个归属会自动成为主归属。 */
  assignSector: (id: number, sectorId: number) =>
    api.post<CustomerDetail>(`/customers/${id}/sectors`, { sector_id: sectorId }),

  setPrimarySector: (id: number, sectorId: number) =>
    api.put<CustomerDetail>(`/customers/${id}/sectors/primary`, { sector_id: sectorId }),

  /** 移出板块。移除主归属且仍有其它板块时 `newPrimarySectorId` 必填，否则后端拒绝。 */
  removeSector: (id: number, sectorId: number, newPrimarySectorId?: number | null) =>
    api.post<CustomerDetail>(`/customers/${id}/sectors/remove`, {
      sector_id: sectorId,
      new_primary_sector_id: newPrimarySectorId ?? null,
    }),

  /**
   * CSV 批量导入（multipart，字段名 `file`）。
   *
   * 业务键 = `direct_sales_code`（直营码）：相同直营码幂等 upsert，空单元格不覆盖既有值；
   * 板块 / 客户经理按名字解析，未匹配则该行失败并出现在结果的未匹配名单里。
   */
  importCsv: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return api.upload<CustomerImportResult>("/customers/import", form);
  },

  /**
   * 下载导入模板（CSV，UTF-8 BOM，表头 + 示例行）。直接触发浏览器保存。
   * 走 `api.download`（与合同 / 项目池一致）：认证与错误处理统一，
   * 文件名优先取后端 `Content-Disposition`，不手写 `<a href>` 直链。
   */
  downloadImportTemplate: () => api.download("/customers/import-template", "customers-template.csv"),
};
