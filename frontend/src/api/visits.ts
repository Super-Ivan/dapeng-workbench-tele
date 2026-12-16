import { api } from "@/lib/api";
import type { Page } from "@/api/customers";
import { buildQuery } from "@/lib/query";

/** 走访记录与跟进事项。对应后端 `app/schemas/visit.py`。 */

export type Priority = "high" | "medium" | "low";
export type FollowUpStatus = "pending" | "in_progress" | "completed" | "closed";

/** 活跃状态 —— 计入待办与超期。终止状态（已完成/已关闭）自动退出提醒范围。 */
export const TERMINAL_STATUSES: FollowUpStatus[] = ["completed", "closed"];

export type FollowUp = {
  id: number;
  /** 非空表示挂在某条走访下；为空表示独立事项。 */
  visit_id: number | null;
  customer_id: number;
  customer_name: string | null;
  owner_manager_id: number | null;
  owner_manager_name: string | null;
  content: string;
  due_date: string;
  priority: Priority;
  status: FollowUpStatus;
  status_note: string | null;
  /** 负数表示已超期天数。 */
  days_remaining: number | null;
  created_at: string | null;
};

export type VisitListItem = {
  id: number;
  customer_id: number;
  customer_name: string | null;
  visit_date: string;
  our_participants: string[];
  summary: string;
  owner_manager_id: number | null;
  owner_manager_name: string | null;
  follow_up_count: number;
  created_at: string | null;
};

export type VisitDetail = VisitListItem & {
  their_participants: string[] | null;
  key_conclusions: string | null;
  follow_ups: FollowUp[];
};

export type VisitCreateInput = {
  customer_id: number;
  visit_date: string;
  our_participants: string[];
  their_participants?: string[] | null;
  summary: string;
  key_conclusions?: string | null;
  owner_manager_id?: number | null;
  follow_ups?: FollowUpInlineInput[];
};

export type VisitUpdateInput = {
  visit_date?: string;
  our_participants?: string[];
  their_participants?: string[] | null;
  summary?: string;
  key_conclusions?: string | null;
  owner_manager_id?: number | null;
};

export type FollowUpInlineInput = {
  content: string;
  due_date: string;
  priority: Priority;
  status_note?: string | null;
};

export type FollowUpCreateInput = {
  customer_id: number;
  owner_manager_id?: number | null;
  content: string;
  due_date: string;
  priority: Priority;
  status_note?: string | null;
};

/** 编辑模型刻意不含 status —— 状态走独立的 `changeStatus`（整体赋值、幂等）。 */
export type FollowUpUpdateInput = {
  content?: string;
  due_date?: string;
  priority?: Priority;
  owner_manager_id?: number | null;
};

export type VisitListParams = {
  page?: number;
  page_size?: number;
  customer_id?: number;
  owner_manager_id?: number;
  date_from?: string;
  date_to?: string;
  keyword?: string;
};

export type FollowUpListParams = {
  page?: number;
  page_size?: number;
  statuses?: FollowUpStatus[];
  priorities?: Priority[];
  customer_id?: number;
  owner_manager_id?: number;
  due_from?: string;
  due_to?: string;
  keyword?: string;
};

export type BatchCompleteResult = {
  completed: number;
  skipped: number;
  detail: string;
};

export const visitApi = {
  list: (params: VisitListParams = {}) => api.get<Page<VisitListItem>>(`/visits${buildQuery(params)}`),
  detail: (id: number) => api.get<VisitDetail>(`/visits/${id}`),
  create: (payload: VisitCreateInput) => api.post<VisitDetail>("/visits", payload),
  update: (id: number, payload: VisitUpdateInput) => api.patch<VisitDetail>(`/visits/${id}`, payload),

  /**
   * 删除走访。
   *
   * 用 POST 而非 DELETE：需要携带 `delete_follow_ups` 这个语义开关 ——
   * 它决定其下跟进事项「保留为独立事项」还是「一并删除」，两种后果截然不同，
   * 不适合塞进查询参数（会让手滑删掉一堆待办变得太容易）。
   */
  remove: (id: number, deleteFollowUps = false) =>
    api.post<{ detail: string }>(`/visits/${id}/delete`, { delete_follow_ups: deleteFollowUps }),
};

export const followUpApi = {
  list: (params: FollowUpListParams = {}) =>
    api.get<Page<FollowUp>>(`/follow-ups${buildQuery(params)}`),
  create: (payload: FollowUpCreateInput) => api.post<FollowUp>("/follow-ups", payload),
  update: (id: number, payload: FollowUpUpdateInput) => api.patch<FollowUp>(`/follow-ups/${id}`, payload),
  changeStatus: (id: number, status: FollowUpStatus, statusNote?: string | null) =>
    api.put<FollowUp>(`/follow-ups/${id}/status`, { status, status_note: statusNote ?? null }),
  batchComplete: (ids: number[]) => api.post<BatchCompleteResult>("/follow-ups/batch-complete", { ids }),
  remove: (id: number) => api.delete<{ detail: string }>(`/follow-ups/${id}`),
};
