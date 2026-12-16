import type { MonitorEventListItem } from "@/api/monitor";

/**
 * 「值得关注」名单与事件行上的 ⚡ —— **同一个来源，只在这里定义一次**。
 *
 * ## 为什么换掉旧判据
 *
 * 旧判据是「机会类 + `confidence=strong`」。实测 `strong` 在生产数据里占 **60%**
 * （233 / 385），于是 ⚡ 出现在六成的行上 —— 那不是提醒，是花纹。
 *
 * 新判据是三档**降级阶梯**，按顺序取第一个非空的：
 *
 * 1. **这次新进来的 ∧ 落在项目池的项目上 ∧ 不是政策 / 企业 / 其他资讯**
 *    （这条动态既新、又落在我们自己盯着的项目上，今天就能动）
 * 2. ① 为空 → 放宽到「这次新进来的 ∧ 不是政策 / 企业 / 其他资讯」
 * 3. ② 仍为空 → **一条都不显示**，由界面**明说**「今天没有要紧的」（不凑数、不空着）
 *
 * ## ⚡ 标记的就是这份名单（`pickFocusEvents` 的输出，最多 3 条）
 *
 * 判据与名单**必须同一份**：名单是页面唯一算得出来的"特别值得关注"，所以行上的 ⚡
 * 就是"在名单里" —— 由页面把名单的 id 集合传进行组件判断，行组件**不再自己算判据**。
 *
 * 两个后果都是要的：
 * - **永远一致**：榜上有 ⚡ 的行，行上也一定有 ⚡（第 ① 档为空、第 ② 档顶上时同样成立）；
 * - **稀有**：稀有性来自"最多 3 条"这个名额上限，不是来自"最严的那一档"——
 *   早先版本让 ⚡ 跟着第 ① 档走，第 ① 档为空时整页一条闪电都没有，⚡ 成了不会亮的死图标。
 *
 * ## 判「新」为什么必须用 `created_at`
 *
 * `collected_at` 会被重跑改写 —— 实测 193 / 385 行的「首次入库日」与「采集日」不是同一天，
 * 拿它判"新"会把早就入库的老事件算成新的。`created_at` 才是**首次入库时间**，
 * 而它已经在列表项里（`MonitorEventListItem.created_at`），所以判定**零新增请求**。
 */

/**
 * 背景资讯类：政策 / 企业 / 泛资讯。
 *
 * 实测这部分大半是媒体门户转发的泛资讯，不是商机信号，所以不进「值得关注」。
 *
 * ⚠️ **`construction`（开工建设）不在这一组**：实测它 11 条里有 10 条关联到项目池的项目
 * （91%，全类型最高），那是**项目进展**而不是泛资讯。把它整体当"背景"是错的。
 */
const BACKGROUND_EVENT_TYPES = new Set(["policy", "enterprise", "other"]);

export function isBackgroundEvent(event: MonitorEventListItem): boolean {
  return BACKGROUND_EVENT_TYPES.has(event.event_type);
}

/**
 * 判「新」的时间窗 —— 与「近三天」快捷项**同一个窗口**（最近采集日往前 2 天 → 最近采集日）。
 *
 * 两处同源是刻意的：界面上「近三天」筛选与「这次新进来的」说的是同一段时间，
 * 一个锚在 `collected_at`、一个锚在 `created_at` —— 差别正是这个功能要暴露的东西
 * （采集回来的，未必是新的）。
 *
 * 空串表示窗口未知（最近采集日还没取回来）：此时判"新"一律为假 —— 不知道就不猜。
 */
export type IngestWindow = { from: string; to: string };

export function isNewlyIngested(event: MonitorEventListItem, window: IngestWindow): boolean {
  const day = event.created_at?.slice(0, 10);
  if (!day || !window.from || !window.to) return false;
  // 两个 ISO 日期串（YYYY-MM-DD）可以直接比大小
  return day >= window.from && day <= window.to;
}

/**
 * **第 ① 档判据**：这条动态这次新进来、落在项目池的项目上、不是资讯类。
 *
 * ⚠️ **不要拿它去画行上的 ⚡**。它只是阶梯的第一档 —— 第 ① 档为空时（生产实测最近三天
 * 就是 0 条）它一条都不成立，跟着它走的 ⚡ 会整页不亮。行上的 ⚡ 标记的是
 * `pickFocusEvents` 选出的**名单本身**（页面上算出来的那一份"特别值得关注"）。
 * 这个函数只被 `pickFocusEvents` 用：它是第 ① 档的定义，删掉阶梯就读不懂了。
 *
 * 额外带了 `!is_noise`（沿用既有「值得关注」的口径）：噪音是采集层的客观判定
 * 「这条不是本片区的事」，把它标成"特别值得看"是自相矛盾。默认视图本就不含噪音行，
 * 这一条只在用户主动打开「包含噪音」时才起作用。
 */
export function isWorthAttention(event: MonitorEventListItem, window: IngestWindow): boolean {
  return (
    isNewlyIngested(event, window) &&
    event.project !== null &&
    !isBackgroundEvent(event) &&
    !event.is_noise
  );
}

/** 三档阶梯里实际命中的那一档。界面据此把**当前规则**如实说出来。 */
export type FocusTier = 1 | 2 | 3;

/**
 * 项目优先级的次序：A → B → C（项目池既有字段）。未知优先级排最后 ——
 * 同日并列时先看 A 级项目，而不是按 id 顺序碰运气。
 */
const PRIORITY_RANK: Record<string, number> = { A: 0, B: 1, C: 2 };

function priorityRank(event: MonitorEventListItem): number {
  const priority = event.project?.priority;
  if (!priority) return 3;
  return PRIORITY_RANK[priority] ?? 3;
}

/**
 * 「值得关注」的候选：日期从新到旧；**同一天按项目优先级 A → B → C**。
 *
 * 同日这一层是必须的：实测选中过"三条全是同一天"的名单，那条路径上的顺序
 * 完全由接口返回次序决定 —— 用户读到的"前 3"于是是排序的偶然。
 */
function sortFocus(events: MonitorEventListItem[]): MonitorEventListItem[] {
  return [...events].sort((a, b) => {
    if (a.event_date !== b.event_date) return a.event_date < b.event_date ? 1 : -1;
    const byPriority = priorityRank(a) - priorityRank(b);
    if (byPriority !== 0) return byPriority;
    return b.id - a.id;
  });
}

/**
 * 取「值得关注」名单（最多 `max` 条）、**命中的档位**与**该档符合条件的总条数**。
 *
 * 不足 `max` 条就少显示 —— 不凑数。第 ③ 档返回空名单，由界面明说"今天没有要紧的"。
 *
 * **返回的 `items` 就是行上 ⚡ 的唯一来源**：页面把它的 id 集合传进行组件，
 * 于是"行上有 ⚡" ⟺ "在这份名单里"，无论命中的是哪一档。
 *
 * `matched` 是**给界面说实话用的**：名单最多 3 条，看到 2 条时读者无从判断
 * "只有 2 条符合"还是"被截到了 3 条上限" —— 把这个数交给界面，它就能一句话说清。
 */
export function pickFocusEvents(
  events: MonitorEventListItem[],
  window: IngestWindow,
  max = 3,
): { items: MonitorEventListItem[]; tier: FocusTier; matched: number } {
  // 第 ① 档：第 ① 档判据（isWorthAttention）—— 阶梯的第一档，不是 ⚡ 的判据
  const onProject = events.filter((event) => isWorthAttention(event, window));
  if (onProject.length > 0) {
    return { items: sortFocus(onProject).slice(0, max), tier: 1, matched: onProject.length };
  }

  // 第 ② 档：放宽"落在项目池的项目上"这一条，其余不变
  const nonBackground = events.filter(
    (event) => isNewlyIngested(event, window) && !isBackgroundEvent(event) && !event.is_noise,
  );
  if (nonBackground.length > 0) {
    return { items: sortFocus(nonBackground).slice(0, max), tier: 2, matched: nonBackground.length };
  }

  // 第 ③ 档：空着，但不含糊
  return { items: [], tier: 3, matched: 0 };
}
