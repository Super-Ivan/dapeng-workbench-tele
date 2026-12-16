import type { MonitorEventListItem } from "@/api/monitor";

/**
 * 单流的**类型筛选条**：五个分类分区收成一条按日期倒序的动态流 + 一行可点的类型筛选。
 *
 * 三件事在这里定死，避免页面各处各写一遍：
 *
 * 1. **筛选是纯本地的** —— 计数出自父级已取全的那一份 `events`，点一下只做本地过滤，
 *    不发任何请求（与「一次取全 + 本地切片」同一条硬规则）。
 * 2. **计数与列表同源** —— 筛选条上的数字与列表里的行出自同一个数组，
 *    所以不可能出现"标签说 14 条、点进去 9 条"。
 * 3. **分组沿用产品既有的业务阶段序**（意向 → 采购 / 招标 → 中标 / 签约 → 其他动态），
 *    只是从"分区"变成"筛选条上的一项"；不是按条数排的。
 */

/** 类型筛选的 key。`all` = 不筛。 */
export type StreamTypeKey = "all" | "intent" | "procurement" | "result" | "other" | "renewal";

/**
 * 各类型的归属 —— 与看板既有的分组定义一一对应。
 *
 * ⚠️ **「全部」= 各分组计数之和，前提是每个 `event_type` 都落在某个分组里。**
 * 后端新增事件类型（`enums.EVENT_TYPE` / 契约枚举）时必须同步加进这里：
 * 漏一个，该类型的行就只在「全部」下可见 —— 分组计数之和 < 「全部」，
 * 筛选条自己跟自己打架（那正是本次改版要消除的"两个口径拼一句"）。
 * 未知类型不会静默消失（`streamTypeMatches` 把未知 key 当"不筛"处理），
 * 但它也不属于任何分组，所以点任何一个分组都筛不出它。
 */
const TYPE_GROUPS: {
  key: Exclude<StreamTypeKey, "all">;
  label: string;
  types: readonly string[];
}[] = [
  { key: "intent", label: "意向", types: ["intent"] },
  { key: "procurement", label: "采购·招标", types: ["procurement", "budget"] },
  { key: "result", label: "中标·签约", types: ["result", "signing"] },
  { key: "other", label: "其他动态", types: ["construction", "policy", "enterprise", "other"] },
  { key: "renewal", label: "合同到期", types: ["renewal"] },
];

export type StreamOption = {
  key: StreamTypeKey;
  label: string;
  /** 该筛选下的条数（出自父级已取全的那一份）。 */
  count: number;
};

export function streamTypeMatches(event: MonitorEventListItem, key: StreamTypeKey): boolean {
  if (key === "all") return true;
  const group = TYPE_GROUPS.find((item) => item.key === key);
  // 未知 key 当"不筛"处理，不静默筛空整个列表
  return group ? group.types.includes(event.event_type) : true;
}

/**
 * 筛选条上的按钮与计数。`全部类型` 永远在最前。
 *
 * 这一项为什么写「全部类型」而不是「全部」：同屏还有两个「全部」——快捷项（视图级，
 * 全库计数）与列表口径（本次视图）。三个「全部」挨着读，读者很容易把全库的 171
 * 与本次视图的 9 当成一件事。把筛选条这一项写成「全部类型」，它说的就是**类型轴**
 * 上的"不筛"（与旁边「意向 / 采购·招标 …」同类），三个口径各说各的。
 *
 * 0 条的**类型**按钮仍然出现：筛选条是一个可以反复点的控件，它的形状不该随筛选跳动
 * ——更糟的是，选中项自己消失会让用户"点过的那一项"无声无息地被换掉。
 * 唯一例外是「合同到期」：它平时被拆到页面下方的独立专区（`RenewalSection`），
 * 只有用户显式筛了 renewal 才会进入这条流，那时才需要一根能筛回它的按钮。
 */
export function buildStreamOptions(events: MonitorEventListItem[]): StreamOption[] {
  const options: StreamOption[] = [{ key: "all", label: "全部类型", count: events.length }];
  for (const group of TYPE_GROUPS) {
    const count = events.filter((event) => group.types.includes(event.event_type)).length;
    if (group.key === "renewal" && count === 0) continue;
    options.push({ key: group.key, label: group.label, count });
  }
  return options;
}

/**
 * 这条流**是不是"看合同到期"** —— 列表里全是到期提醒时成立。
 *
 * 为什么按内容判而不是按筛选 key 判：进入"只看合同到期"有**两条路** ——
 * 点筛选条上的「合同到期」，或在筛选面板里勾「存量到期提醒」。只认 key 的话，
 * 后一条路上筛选条停在「全部」，于是同一批数据会换一种排法（最远到期排最前），
 * 与到期提醒专区的口径打起来。
 */
export function isRenewalOnly(events: MonitorEventListItem[]): boolean {
  return events.length > 0 && events.every((event) => event.event_type === "renewal");
}

/**
 * 单流的排序：`event_date` 从新到旧。
 *
 * **例外**：看的是合同到期时按到期日**由近到远**。renewal 的 `event_date` 是合同的
 * **未来到期日**，倒序会把"最久之后才到期"排在最前 —— 与到期提醒专区
 * "最先到期的最紧急"的口径相悖（这条例外沿用了改造前的分组内排序）。
 */
export function sortStreamEvents(events: MonitorEventListItem[]): MonitorEventListItem[] {
  const ascending = isRenewalOnly(events);
  return [...events].sort((a, b) => {
    if (a.event_date === b.event_date) return 0;
    const byDate = a.event_date < b.event_date ? -1 : 1;
    return ascending ? byDate : -byDate;
  });
}
