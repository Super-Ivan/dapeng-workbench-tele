import { api } from "@/lib/api";
import type { Page } from "@/api/customers";
import { buildQuery } from "@/lib/query";

/** 商机管理。对应后端 `app/schemas/opportunity.py`。 */

/**
 * 6 个阶段。值域与后端 `OpportunityStage` 完全一致 ——
 * 这里刻意用联合类型而非 string，写错阶段名会在编译期就被拦下。
 *
 * 合并关系：proposal+requirement → requirement、contract+sign → sign、
 * done+implement → implement；`lost` 为终态。
 */
export type OpportunityStage =
  | "lead"
  | "contact"
  | "requirement"
  | "sign"
  | "implement"
  | "lost";

/**
 * 派生来源类型（读取时推导，不落库，设计稿 §2.4 R7）。
 *
 * 优先级固定为「事件 > 走访 > 项目 > 手动」：`signal` 覆盖**任意可转事件**
 * （采购/预算/意向/中标/签约等），只有 `renewal` 单独成类。
 */
export type SourceKind = "signal" | "renewal" | "visit" | "project" | "manual";

export type StageLog = {
  id: number;
  /** 为空表示这是「创建商机」那条首记录。 */
  from_stage: string | null;
  to_stage: string;
  note: string | null;
  actor: string;
  changed_at: string;
};

export type OpportunityListItem = {
  id: number;
  title: string;
  customer_id: number;
  customer_name: string | null;
  /** 关联客户已不存在。界面上仍要保留商机并标注「已删除」，跳转按钮禁用。 */
  customer_deleted: boolean;
  stage: OpportunityStage;
  est_amount: number | null;
  actual_amount: number | null;
  est_close_date: string | null;
  next_action: string | null;
  next_action_date: string | null;
  owner_manager_id: number | null;
  owner_manager_name: string | null;
  stage_changed_at: string;
  source_visit_id: number | null;
  source_event_id: number | null;

  // ---------- D109：与项目池的轻量关联 ----------
  /** 关联项目池 id（字符串业务键）；未关联为 `null`。 */
  project_id: string | null;
  /** 关联项目名称（后端读取时联查 projects）；未关联为 `null`。 */
  project_name: string | null;

  // ---------- 来源派生（后端算好，前端零推导，设计稿 §2.4） ----------
  /** 派生来源类型。 */
  source_kind: SourceKind;
  /** 徽章文案（后端给，前端不自己拼）——「片区动态 / 续约到期 / 走访 / 项目 / 手动」。 */
  source_kind_label: string;
  /**
   * 可跳转的前端路径（`/monitor?event={id}` | `/visits/{id}` |
   * `/monitor/projects?project={id}`）；手动或**来源已归档**时为 `null`。
   */
  source_link: string | null;
  /** 来源实体是否仍存在。false 时徽章标注「来源已归档」且不可点。 */
  source_available: boolean;

  // ---------- 派生（后端算好，前端不重复实现） ----------
  stalled_days: number;
  is_stalled: boolean;
  /** 已超期天数；未超期或未填日期为 null。 */
  action_overdue_days: number | null;
  action_is_today: boolean;
  is_won: boolean;
  is_lost: boolean;
  /** 阶段为「签约」但实际金额为空 → 详情页标记「金额待补」。 */
  amount_pending: boolean;
};

export type OpportunityDetail = OpportunityListItem & {
  source_visit_date: string | null;
  /** 来源走访是否仍存在。false 时显示「走访记录已删除」且不可跳转。 */
  source_visit_exists: boolean;
  source_event_title: string | null;
  stage_logs: StageLog[];
  created_at: string | null;
  updated_at: string | null;
  /** 同客户同名在途商机提示。**不阻断提交** —— 前端确认后带 force 重提。 */
  duplicate_warning: string | null;
};

export type StageColumn = {
  /** 阶段值。看板恒返回全 6 阶段列，「已结束」合并列的 `"closed"` 已退役。 */
  stage: OpportunityStage;
  count: number;
  amount_sum: number;
  amount_missing: number;
  items: OpportunityListItem[];
};

export type OpportunityStats = {
  in_progress_count: number;
  action_overdue_count: number;
  in_progress_amount: number;
  amount_missing_count: number;
  due_this_month_count: number;
  signed_this_month_count: number;
};

export type BoardResponse = {
  stats: OpportunityStats;
  /** 恒为全 6 阶段列（线索发现→丢单和归档），顺序即阶段顺序。 */
  columns: StageColumn[];
};

export type OpportunityBadge = {
  /** 行动超期数 + 停滞数（两者取并集去重后的条数）。 */
  count: number;
  action_overdue: number;
  stalled: number;
};

export type OpportunityCreateInput = {
  customer_id: number;
  title: string;
  stage?: OpportunityStage;
  est_amount?: number | null;
  actual_amount?: number | null;
  est_close_date?: string | null;
  next_action?: string | null;
  next_action_date?: string | null;
  owner_manager_id?: number | null;
  source_visit_id?: number | null;
  /**
   * 关联项目池（D109）。从项目详情页「新增商机」时经 `?project_id=` 带入；
   * 不在项目上下文里创建时留空（不关联）。提供则必须存在，否则 404 + field=project_id。
   */
  project_id?: string | null;
  /** 同名在途商机存在时，用户确认后带 true 重提。 */
  force?: boolean;
};

/** 编辑模型**不含 stage**：阶段必须走 `changeStage`，否则回退备注等规则会被绕过。 */
export type OpportunityUpdateInput = {
  title?: string;
  est_amount?: number | null;
  actual_amount?: number | null;
  est_close_date?: string | null;
  next_action?: string | null;
  next_action_date?: string | null;
  owner_manager_id?: number | null;
  /**
   * 关联项目池（D109）。**不传 = 不改**；传字符串 = 关联（须存在）；
   * 显式传 `null` = 解除关联。与 `group_id` 同一套「区分没传与传 null」的语义。
   */
  project_id?: string | null;
};

export type StageChangeInput = {
  to_stage: OpportunityStage;
  /** 回退时**必填**；推进至「签约」选填；标记丢单选填（= 丢单原因）。 */
  note?: string | null;
  actual_amount?: number | null;
};

export type OpportunitySort =
  | "stage_changed"
  | "est_close_date"
  | "est_amount"
  | "next_action_date"
  | "created";

/**
 * 商机的**一套筛选语义** —— 看板 / 列表 / facets 三个端点共用同一份参数。
 *
 * 集中定义的意义：两个视图的筛选能力必须对等（设计稿 R6）。若各写各的，
 * 迟早出现「看板支持按来源筛、列表忘了加」这类不一致，而用户只会在切换视图时撞上。
 */
export type OpportunityFilterParams = {
  /** 客户经理**多选**（命中任一即匹配）。 */
  manager_ids?: number[];
  /** 板块多选（走客户板块归属，任一命中）。 */
  sector_ids?: number[];
  /** 阶段多选；**显式指定后不再叠加默认在途**（沿用后端既有口径）。 */
  stages?: OpportunityStage[];
  /** 匹配商机名或客户名。 */
  keyword?: string;
  /** 来源类型多选（派生维度，见 `SourceKind`）。 */
  source_kind?: SourceKind[];
  /** 范围：`in_progress`（仅线索发现~需求和报价，默认）/ `all`（含签约录单/交付实施/丢单和归档）。 */
  scope?: "in_progress" | "all";
  /** 只看超期：在途且 `next_action_date < 今天`。 */
  overdue?: boolean;
  /** 只看停滞：在途且 `stage_changed_at` 距今 > 90 天。 */
  stalled?: boolean;
  /** 预计签约月份 `YYYY-MM`。 */
  est_close_month?: string;
};

export type OpportunityListParams = OpportunityFilterParams & {
  page?: number;
  page_size?: number;
  customer_id?: number;
  sort?: OpportunitySort;
  order?: "asc" | "desc";
};

/** 看板参数与筛选参数同形（看板无分页/排序）。 */
export type BoardParams = OpportunityFilterParams;

/**
 * 筛选维度条数。与片区动态的 `/api/monitor/events/facets` **同形** ——
 * 两个看板共用同一份侧栏组件，响应形状不一致就没法共用。
 */
export type OpportunityFacets = {
  total: number;
  dimensions: {
    key: string;
    label: string;
    options: { value: string | null; label: string; count: number; is_missing?: boolean }[];
    max_count: number;
    /** 板块维度为 true：各选项条数之和可能大于总数，界面须给出解释（D72）。 */
    multi_valued?: boolean;
    note?: string | null;
  }[];
};

export const opportunityApi = {
  list: (params: OpportunityListParams = {}) =>
    api.get<Page<OpportunityListItem>>(`/opportunities${buildQuery(params)}`),

  board: (params: BoardParams = {}) => api.get<BoardResponse>(`/opportunities/board${buildQuery(params)}`),

  /** 侧栏筛选选项的条数；入参与看板一致，故侧栏数字就是点下去会得到的条数。 */
  facets: (params: BoardParams = {}) =>
    api.get<OpportunityFacets>(`/opportunities/facets${buildQuery(params)}`),

  /** 导航角标：行动超期数 + 停滞数。 */
  badge: () => api.get<OpportunityBadge>("/opportunities/badge"),

  detail: (id: number) => api.get<OpportunityDetail>(`/opportunities/${id}`),

  /**
   * 新增。`fromVisitId` 走查询参数（与后端 `?from_visit_id=` 对应）——
   * 走访详情页的「由此走访创建商机」是拼 URL 跳过来的，URL 参数更接近事实来源。
   */
  create: (payload: OpportunityCreateInput, fromVisitId?: number) =>
    api.post<OpportunityDetail>(`/opportunities${fromVisitId ? `?from_visit_id=${fromVisitId}` : ""}`, payload),

  update: (id: number, payload: OpportunityUpdateInput) =>
    api.put<OpportunityDetail>(`/opportunities/${id}`, payload),

  /** 变更阶段。回退未填备注会被后端拒（400 + field=note）。 */
  changeStage: (id: number, payload: StageChangeInput) =>
    api.post<OpportunityDetail>(`/opportunities/${id}/stage`, payload),

  stageLogs: (id: number) => api.get<StageLog[]>(`/opportunities/${id}/stage-logs`),

  /** 标记下一步行动完成：清空行动与日期，不做阶段变更。 */
  markNextActionDone: (id: number) =>
    api.post<OpportunityDetail>(`/opportunities/${id}/next-action/done`),

  /** 删除。**仅限误建**（24h 内且无阶段变更记录），否则后端返回 403。 */
  remove: (id: number) => api.delete<{ detail: string }>(`/opportunities/${id}`),
};
