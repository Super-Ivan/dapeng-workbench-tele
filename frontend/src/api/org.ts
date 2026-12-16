import { api } from "@/lib/api";

/**
 * 组织维度（小组 / 客户经理）。对应后端 `app/schemas/sector.py` 的 GroupOut / ManagerOut
 * 与 `app/routers/org.py`。
 *
 * ## 两条与本模块相关的后端纪律（界面文案要与之对齐）
 *
 * 1. **不做物理删除，一律软停用**（`toggle-active`）。停用项默认不出现在下拉列表里，
 *    但只要带 `include_inactive=true` 就仍能读到、并能恢复 —— 组织维护页据此展示「已停用」。
 * 2. **停用小组不级联改成员**：成员的小组归属保留，只是该组不再出现在启用列表。
 */

export type Group = {
  id: number;
  name: string;
  is_active: boolean;
};

export type Manager = {
  id: number;
  name: string;
  group_id: number | null;
  group_name: string | null;
  is_active: boolean;
  customer_count: number;
};

export type GroupCreateInput = {
  name: string;
  sort_order?: number | null;
};

/** 局部更新：只改显式传入的字段。 */
export type GroupUpdateInput = {
  name?: string;
  sort_order?: number | null;
};

export type ManagerCreateInput = {
  name: string;
  /** 留空（或 null）= 未分组。 */
  group_id?: number | null;
  sort_order?: number | null;
};

/**
 * 局部更新。`group_id` 的三种语义必须区分（后端用 `exclude_unset` 实现）：
 * 不传 = 不改组；传 `null` = 移出小组；传 id = 改到该组。
 */
export type ManagerUpdateInput = {
  name?: string;
  group_id?: number | null;
  sort_order?: number | null;
};

export const orgApi = {
  /** 小组列表。`include_inactive` 用于组织维护页（默认只看启用项，供下拉使用）。 */
  groups: (params: { include_inactive?: boolean } = {}) =>
    api.get<Group[]>(`/org/groups${params.include_inactive ? "?include_inactive=true" : ""}`),

  managers: (params: { include_inactive?: boolean; group_id?: number } = {}) => {
    const query = new URLSearchParams();
    if (params.include_inactive) query.set("include_inactive", "true");
    if (params.group_id !== undefined) query.set("group_id", String(params.group_id));
    const suffix = query.toString() ? `?${query}` : "";
    return api.get<Manager[]>(`/org/managers${suffix}`);
  },

  // ---------- 小组写入 ----------

  /** 新建小组。重名（含已停用的）后端返回 409。 */
  createGroup: (payload: GroupCreateInput) => api.post<Group>("/org/groups", payload),

  updateGroup: (id: number, payload: GroupUpdateInput) => api.put<Group>(`/org/groups/${id}`, payload),

  /** 启用 / 停用（软停用，不删除；不级联改成员归属）。 */
  toggleGroupActive: (id: number) => api.post<Group>(`/org/groups/${id}/toggle-active`),

  // ---------- 客户经理写入 ----------

  /** 新建客户经理。`group_id` 给了就必须存在，否则 404 + field=group_id。 */
  createManager: (payload: ManagerCreateInput) => api.post<Manager>("/org/managers", payload),

  updateManager: (id: number, payload: ManagerUpdateInput) =>
    api.put<Manager>(`/org/managers/${id}`, payload),

  /** 启用 / 停用。停用后不再出现在启用下拉列表，历史归因不受影响。 */
  toggleManagerActive: (id: number) => api.post<Manager>(`/org/managers/${id}/toggle-active`),
};
