import { api } from "@/lib/api";
import { buildQuery } from "@/lib/query";

/**
 * 积分跟进（M5）API。对应后端 `app/schemas/score.py` 与 `routers/score.py`。
 *
 * 三条要遵守的约定：
 *
 * 1. **得分与排名只读不写**。录入接口只提交「周完成量」与「取数区间」，
 *    得分一律由服务端算（m5 §4.1 关键约束）。前端的实时计算仅用于即时预览，
 *    **绝不提交**计算结果 —— 否则篡改请求就能伪造得分。
 * 2. **规则文案从 `/scores/rules` 取**，不在界面硬编码周界说明、加成上限、理论区间。
 * 3. **小组行（`calc_mode = "derived"`）只读**。界面对它不呈现任何编辑入口（m5 §5.1）。
 */

export type PeriodRule = "standard" | "n_standard";
export type ScoreScope = "individual" | "group";
export type ScoreCalcMode = "manual" | "derived";

export type ScoreMetric = {
  metric_key: string;
  category: string;
  sub_category: string;
  default_weight: number;
  period_rule: PeriodRule;
  /** 取数系统：CDAP / DATADIY。口径不同不可混算，录入页必须展示。 */
  data_source: string;
  /** 口径：huaxiao（按划小）/ lanzhuang（按揽装）。 */
  caliber: string;
  sort_order: number;
  is_active: boolean;
};

export type ScoreItem = {
  metric_key: string;
  category: string | null;
  sub_category: string | null;
  data_source: string | null;
  caliber: string | null;
  period_rule: PeriodRule | null;
  /** 周完成量。**可为负**（双线发展积分含存量降值）。 */
  weekly_complete: number;
  /** 周进度；目标值未设置时为 null。 */
  weekly_progress: number | null;
  score: number;
  period_start: string | null;
  period_end: string | null;
  /** 当前生效权重 / 目标值。 */
  weight: number | null;
  target_value: number | null;
  /** 算分当时的快照 —— 目标值改过之后，只靠生效值解释不通记录里的分数。 */
  weight_snapshot: number | null;
  target_snapshot: number | null;
};

export type RankTrend = {
  current_rank: number | null;
  last_week_rank: number | null;
  before_last_week_rank: number | null;
  /** 本周 - 上周；正数为退步、负数为进步。上周无记录时为 null。 */
  rank_change: number | null;
  is_new: boolean;
};

export type ScoreBoardRow = {
  id: number;
  week_label: string;
  period_start: string;
  period_end: string;
  scope_type: ScoreScope;
  calc_mode: ScoreCalcMode;
  group_id: number | null;
  group_name: string | null;
  manager_id: number | null;
  manager_name: string | null;
  total_score: number;
  rank_no: number;
  /** 小组行：该周未录入的成员数（按 0 分计）。 */
  missing_members: number;
  member_count: number | null;
  trend: RankTrend;
  items: ScoreItem[];
};

export type ScoreOverview = {
  week_label: string;
  period_start: string;
  period_end: string;
  n_standard_period_start: string | null;
  n_standard_period_end: string | null;
  individuals: ScoreBoardRow[];
  groups: ScoreBoardRow[];
  total_weight: number;
  weight_warning: string | null;
  entry_count: number;
  trend_thumbnail: { week_label: string; ranks: Record<string, number> }[];
};

export type WeekOption = {
  week_label: string;
  period_start: string;
  period_end: string;
  n_standard_period_start: string;
  n_standard_period_end: string;
  is_current: boolean;
};

export type ScoreEntryForm = {
  week_label: string;
  manager_id: number;
  manager_name: string;
  period_start: string;
  period_end: string;
  n_standard_period_start: string | null;
  n_standard_period_end: string | null;
  /** false = 新增模式（**不是错误**，无记录是正常状态）。 */
  exists: boolean;
  score_id: number | null;
  total_score: number;
  rank_no: number | null;
  metrics: ScoreItem[];
  total_weight: number;
  weight_warning: string | null;
};

export type ScoreEntryResult = {
  score_id: number;
  week_label: string;
  manager_id: number;
  manager_name: string;
  total_score: number;
  rank_no: number;
  created: boolean;
  message: string;
  items: ScoreItem[];
};

export type ScoreTargetRow = {
  metric_key: string;
  category: string;
  sub_category: string;
  period_rule: PeriodRule;
  /** 取数系统与口径是维度的固有属性，改目标值的人正是要按它去取数。 */
  data_source: string;
  caliber: string;
  weight: number;
  /** 为空或 0 = 目标值未设置，该子项得分按 0 计。 */
  target_value: number | null;
  bonus_cap_pct: number;
  is_inherited: boolean;
};

export type ScoreTargets = {
  week_label: string | null;
  metrics: ScoreTargetRow[];
  total_weight: number;
  weight_warning: string | null;
  has_week_config: boolean;
  affected_entries: number;
};

export type ScoreTrend = {
  scope_type: ScoreScope;
  week_labels: string[];
  series: { id: number; name: string; ranks: (number | null)[]; scores: (number | null)[] }[];
  insufficient: boolean;
  message: string | null;
};

export type ScoreHistoryRow = {
  id: number;
  week_label: string;
  period_start: string;
  period_end: string;
  scope_type: ScoreScope;
  calc_mode: ScoreCalcMode;
  manager_id: number | null;
  manager_name: string | null;
  group_id: number | null;
  group_name: string | null;
  total_score: number;
  rank_no: number;
  created_at: string | null;
  updated_at: string | null;
};

export type ScoreHistory = {
  items: ScoreHistoryRow[];
  total: number;
  page: number;
  page_size: number;
};

export type ScoreRules = {
  period_rules: Record<string, string>;
  bonus_cap_default_pct: number;
  expected_total_weight: number;
  score_total_max: number;
  derived_notice: string;
  negative_notice: string;
  caliber_notice: string;
};

export type ScoreEntryInput = {
  week_label: string;
  manager_id: number;
  items: { metric_key: string; weekly_complete: number; period_start?: string | null; period_end?: string | null }[];
  remark?: string | null;
};

export const scoreApi = {
  metrics: () => api.get<ScoreMetric[]>("/scores/metrics"),
  weeks: (count = 12) => api.get<WeekOption[]>(`/scores/weeks${buildQuery({ count })}`),
  rules: () => api.get<ScoreRules>("/scores/rules"),

  overview: (weekLabel?: string) =>
    api.get<ScoreOverview>(`/scores/overview${buildQuery({ week_label: weekLabel })}`),

  entryForm: (weekLabel: string, managerId: number) =>
    api.get<ScoreEntryForm>(
      `/scores/entry-form${buildQuery({ week_label: weekLabel, manager_id: managerId })}`,
    ),

  /** upsert：新增与编辑是同一个动作，由服务端识别（§6）。 */
  saveEntry: (input: ScoreEntryInput) => api.post<ScoreEntryResult>("/scores/entries", input),

  deleteEntry: (scoreId: number) => api.delete<{ detail: string }>(`/scores/entries/${scoreId}`),

  targets: (weekLabel?: string | null) =>
    api.get<ScoreTargets>(`/scores/targets${buildQuery({ week_label: weekLabel })}`),

  saveTargets: (input: {
    week_label: string | null;
    items: { metric_key: string; weight?: number | null; target_value?: number | null; bonus_cap_pct?: number | null }[];
  }) => api.put<ScoreTargets>("/scores/targets", input),

  trend: (scopeType: ScoreScope = "individual", weeks = 8) =>
    api.get<ScoreTrend>(`/scores/trend${buildQuery({ scope_type: scopeType, weeks })}`),

  history: (params: {
    week_label?: string;
    scope_type?: ScoreScope;
    manager_id?: number;
    page?: number;
    page_size?: number;
  } = {}) => api.get<ScoreHistory>(`/scores/history${buildQuery({ ...params })}`),
};
