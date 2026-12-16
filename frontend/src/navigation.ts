import {
  Building2,
  Layers,
  ListChecks,
  Radar,
  Settings,
  Target,
  Trophy,
  type LucideIcon,
} from "lucide-react";

/**
 * 侧边栏导航配置 —— **唯一来源**。
 *
 * 路由表来自 `docs/PRD/system-overview.md` §3（全局路由前缀），
 * 此处只是把同一张表翻译成前端可渲染的结构；改路由必须两处同时改。
 *
 * `plannedIn` 用于标记该页面由哪个模块实现：尚未开工的模块仍指向占位页，
 * 侧边栏显示灰点、顶栏显示「建设中」徽章，避免后来者误以为这里坏了。
 * 每完成一个模块，删掉对应项的 plannedIn 即可 —— M2 与 M3 的入口已全部移除。
 */

export type NavItem = {
  to: string;
  label: string;
  icon: LucideIcon;
  /** 仅精确匹配才视为当前页（"/" 这类前缀会误匹配所有路径，必须置 true） */
  exact?: boolean;
  /** 尚未实现时标注归属模块；已实现则删除此字段 */
  plannedIn?: string;
  /**
   * 除 `to` 之外、也应视为「当前页」的路径前缀（同样按段边界匹配）。
   *
   * 用于**一个模块横跨多条旧路径**的场景：走访跟进合并后，导航只保留一个入口
   * （`to: "/follow-ups"`），但「走访记录」视图仍住在 `/visits` —— 用户从其它页面
   * 深链进 `/visits` 或 `/visits/:id` 时，侧边栏这一项必须保持高亮，否则看起来像
   * 「没有选中任何模块」。
   *
   * 只在**合并模块**里用；新增页面应直接把 `to` 指向该模块的规范路径。
   */
  activeFor?: string[];
  /**
   * 需要显示数字角标的项。当前两处：
   *
   * - `opportunities` —— 商机不进首页、不进推送层，角标是零成本的「余光可见」方案（m3 §3.6）
   * - `overdue_follow_ups` —— 挂在合并后的「走访跟进」入口上。「超期」是必须处理的事，
   *   若不带提示就会被埋进列表里（system-overview §3.1）
   *
   * 这里只声明「这一项带角标」，具体取数与渲染由 `NavList` 负责 ——
   * 导航配置不该知道任何一个接口的地址。
   */
  badgeKey?: "opportunities" | "overdue_follow_ups";
};

export type NavGroup = {
  /** 分组标题；首组不设标题 */
  label?: string;
  items: NavItem[];
};

/**
 * 侧边栏两档分组 —— **顺序即优先级**。
 *
 * 「一档在最上」不是排版偏好，是晨会节奏的落点：
 *
 * - 经营雷达：**日常动作面**，覆盖「看 → 跟」的完整节奏 ——
 *   片区动态看板（落地页，项目池 / 存量合同 / 采集状态都是它的 Tab）、商机管理、
 *   走访跟进（走访记录 + 跟进事项 + 今日待跟进三合一）、积分跟进。
 * - 经营支撑：配置与维护，低频、不占日常视线 ——
 *   板块管理、客户管理（底册维护）、系统设置。
 *
 * **2026-09-22 产品决策：以本两档布局取代原三档分组**（ADR-010 S1 / radar-restructure
 * §2.1 的旧口径）。原独立的「客户经营」档取消：客户管理降入经营支撑，
 * 走访跟进、积分跟进上移到经营雷达。
 *
 * 项目池与存量合同都是看板下的 Tab，**不单列导航**（ADR-010 R2：慢变量不该稀释快变量
 * 注意力）。存量合同的规范路径是 `/monitor/contracts`，旧入口 `/contracts` 由路由层
 * 重定向过去（老书签不 404）。
 */
export const NAV_GROUPS: NavGroup[] = [
  {
    label: "经营雷达",
    items: [
      { to: "/monitor", label: "片区动态看板", icon: Radar },
      { to: "/opportunities", label: "商机管理", icon: Target, badgeKey: "opportunities" },
      {
        to: "/follow-ups",
        label: "走访跟进",
        icon: ListChecks,
        badgeKey: "overdue_follow_ups",
        activeFor: ["/visits"],
      },
      { to: "/scores", label: "积分跟进", icon: Trophy },
    ],
  },
  {
    label: "经营支撑",
    items: [
      { to: "/sectors", label: "板块管理", icon: Layers },
      { to: "/customers", label: "客户管理", icon: Building2 },
      { to: "/settings", label: "系统设置", icon: Settings },
    ],
  },
];

const NAV_ITEMS: NavItem[] = NAV_GROUPS.flatMap((group) => group.items);

/**
 * 按路径找当前导航项，供顶栏显示页面标题。
 *
 * 先用精确匹配（覆盖 "/"），再退化为「最长前缀匹配」 ——
 * 最长优先是为了让 `/monitor/projects` 命中 `/monitor` 而不是别的短前缀。
 *
 * 两步都没命中时（例如合并模块的旧路径 `/visits/:id`），再试 `activeFor` 前缀：
 * 这些路径虽然不在 `to` 之下，但语义上属于同一个模块，顶栏标题应保持一致。
 */
export function findNavItem(pathname: string): NavItem | undefined {
  const exact = NAV_ITEMS.find((item) => item.to === pathname);
  if (exact) return exact;

  const byPrimary = NAV_ITEMS.filter(
    (item) => item.to !== "/" && pathname.startsWith(`${item.to}/`),
  ).sort((a, b) => b.to.length - a.to.length)[0];
  if (byPrimary) return byPrimary;

  return NAV_ITEMS.find((item) =>
    (item.activeFor ?? []).some(
      (base) => pathname === base || pathname.startsWith(`${base}/`),
    ),
  );
}
