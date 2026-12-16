import { api } from "@/lib/api";

/** 板块。对应后端 `app/schemas/sector.py`。 */

export type Sector = {
  id: number;
  name: string;
  description: string | null;
  color: string | null;
  sort_order: number;
  is_active: boolean;
  customer_count: number;
  key_customer_count: number;
};

/** 软删除前的影响面预览 —— 用于二次确认弹窗。 */
export type SectorDeleteImpact = {
  sector_id: number;
  sector_name: string;
  customer_count: number;
  primary_customer_count: number;
};

export type SectorCreateInput = {
  name: string;
  description?: string | null;
  color?: string | null;
  sort_order?: number | null;
};

export type SectorUpdateInput = Partial<SectorCreateInput> & { is_active?: boolean };

export const sectorApi = {
  list: (includeInactive = false) =>
    api.get<Sector[]>(`/sectors${includeInactive ? "?include_inactive=true" : ""}`),

  create: (payload: SectorCreateInput) => api.post<Sector>("/sectors", payload),

  update: (id: number, payload: SectorUpdateInput) => api.patch<Sector>(`/sectors/${id}`, payload),

  /** 删除前预览影响面。必须在用户点确认**之前**调用，放在 DELETE 响应里就晚了。 */
  deleteImpact: (id: number) => api.get<SectorDeleteImpact>(`/sectors/${id}/delete-impact`),

  /** 软删除。返回影响面，供提示「已重算 N 位客户的主归属」。 */
  remove: (id: number) => api.delete<SectorDeleteImpact>(`/sectors/${id}`),

  /** 恢复。**不自动恢复原主归属** —— 恢复后客户可能仍处于未归类。 */
  restore: (id: number) => api.post<Sector>(`/sectors/${id}/restore`),

  reorder: (items: { id: number; sort_order: number }[]) =>
    api.post<{ detail: string }>("/sectors/reorder", { items }),
};
