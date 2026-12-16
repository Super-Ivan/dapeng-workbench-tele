import { api } from "@/lib/api";
import type { ContactStatus } from "@/api/customers";

/** 首页驾驶舱。对应后端 `app/schemas/dashboard.py`。 */

export type FollowUpCard = {
  follow_up_id: number;
  customer_id: number;
  customer_name: string;
  content: string;
  due_date: string;
  /** 负数 = 超期天数，0 = 今天到期，正数 = 还剩几天。 */
  days_offset: number;
  priority: string;
  status: string;
  owner_manager_id: number | null;
  owner_manager_name: string | null;
};

export type ToVisitItem = {
  customer_id: number;
  name: string;
  is_key_customer: boolean;
  last_visit_date: string | null;
  days_since_visit: number | null;
  contact_status: ContactStatus | null;
  /** 为真才允许红色置顶与「已超 N 天」文案 —— 该标志仅重点客户可能为真。 */
  visit_overdue: boolean;
  manager_name: string | null;
};

export type IngestStatus = {
  /** fresh / warning / stale / unknown。**不编造绿灯** —— 没有文件就如实说「尚无采集记录」。 */
  status: "fresh" | "warning" | "stale" | "unknown" | string;
  last_success_at: string | null;
  message: string;
};

export type DashboardStats = {
  due_today: number;
  overdue: number;
  /** 从今天起算含今天的 7 天窗口内到期，**不含已超期**。 */
  due_this_week: number;
  overdue_key_customers: number;
};

export type Dashboard = {
  today: string;
  stats: DashboardStats;
  overdue: FollowUpCard[];
  due_today: FollowUpCard[];
  due_soon: FollowUpCard[];
  to_visit: ToVisitItem[];
  to_visit_total: number;
  to_visit_truncated: boolean;
  ingest: IngestStatus;
};

/**
 * 侧边栏「今日待跟进」的数字角标（system-overview §3.1）。
 *
 * 刻意不复用 `Dashboard`：侧栏在**每个页面**都渲染，为显示一个数字
 * 把整屏清单（超期/今日/待走访）拉一遍不值得。
 */
export type DashboardBadge = {
  /** 角标显示的数字 = 超期的跟进事项数。 */
  count: number;
  overdue_follow_ups: number;
  due_today: number;
  /** 走访超期的重点客户数 —— 不并入角标，仅在悬浮说明里展示。 */
  overdue_key_customers: number;
};

export const dashboardApi = {
  /** 一次拿全整屏 —— 首页是首屏，四个并发请求在局域网 NAS 上不如「一次拿全」稳。 */
  get: () => api.get<Dashboard>("/dashboard"),
  /** 侧栏角标专用的小接口，只回计数。 */
  badge: () => api.get<DashboardBadge>("/dashboard/badge"),
};

/**
 * 单个渠道在本批次的表现。与后端 `ChannelOutcome` 对应。
 *
 * 注意 `channels` 是**对象数组**而非字符串数组 —— M2 只有 `station`（站内）一个渠道，
 * 但结构从第一天起就是多渠道的，M7 接企业微信/邮件时不必改类型。
 */
export type ChannelOutcome = {
  channel: string;
  sent: number;
  failed: number;
  skipped: number;
  detail: string;
};

export type ReminderBatchResult = {
  run_date: string;
  scan_window_note: string;
  candidates: number;
  already_logged: number;
  recorded: number;
  owners: number;
  channels: ChannelOutcome[];
  message_preview: string[];
};

/** 渠道代号 → 中文名。未知代号原样显示，便于发现后端新增渠道没同步文案。 */
export const CHANNEL_LABEL: Record<string, string> = {
  station: "站内",
  wecom_bot: "企业微信",
  pwa: "浏览器推送",
  email: "邮件",
};

export const taskApi = {
  /** 手动触发提醒批处理。幂等：同日重复执行只增 `already_logged`，不会重复推送。 */
  runReminders: () => api.post<ReminderBatchResult>("/tasks/reminders/run"),
};
