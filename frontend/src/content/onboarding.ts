import { useQueries, type UseQueryResult } from "@tanstack/react-query";

import { contractApi } from "@/api/contracts";
import { customerApi } from "@/api/customers";
import { monitorApi } from "@/api/monitor";
import { opportunityApi } from "@/api/opportunities";
import { sectorApi } from "@/api/sectors";

/**
 * ============================================================================
 * 新手引导的**唯一内容出处**。
 * ============================================================================
 *
 * 「向导 / 设置→帮助 / 「?」抽屉」三处都从这里取内容 —— **改文案只改这里**。
 *
 * 为什么要有这么一层：同一套「上线顺序」会被三个界面复用（首次进入的多步向导弹窗、
 * 设置页的帮助区块、侧栏 [?] 抽屉）。若各自抄一份，改动会漂移：向导说 6 步、
 * 帮助里还写着旧的 4 步；更隐蔽的是**探测口径**漂移 —— 一个界面算 5 步、
 * 另一个算 6 步，进度数字对不上却没人会报错。所以步骤文案、跳转目标、
 * queryKey 与探测函数**全部只在本文档定义一次**，复用的界面只负责渲染。
 *
 * ## 完成状态从哪来（不新增后端接口）
 *
 * 每一步的「是否已就绪」都从**既有列表接口**只读推导，不写任何数据、不加专用端点：
 * - 板块 `GET /api/sectors` → 数组长度 ≥ 1
 * - 项目池 `GET /api/monitor/projects` → `total`（兜底 `items.length`）≥ 1
 * - 客户 `GET /api/customers?page_size=1` → `total` ≥ 1
 * - 合同 `GET /api/contracts?page_size=1` → `total` ≥ 1
 * - 采集 `GET /api/monitor/status` → `runs_total` ≥ 1
 * - 商机 `GET /api/opportunities?page_size=1` → `total` ≥ 1
 *
 * `queryKey` **刻意沿用各页既有前缀**（`sectors` / `monitor` / `customers` /
 * `contracts` / `opportunities`）：在别处新建数据后 `invalidateQueries` 会顺带把这里
 * 刷新，不必为引导单独做联动。
 */

/**
 * 采集指南锚点 id。由 `MonitorDashboardPage` 挂在看板底部（`MonitorBottomPanel` 外层容器），
 * 也是向导第 3 屏「去看采集指南」滚动定位的目标。
 */
export const MONITOR_COLLECTION_GUIDE_ID = "monitor-collection-guide";

/** 六步的稳定标识。用于 `key` 渲染、以及在界面里判断"这一步是不是接采集"。 */
export type OnboardingStepKey =
  | "sectors"
  | "projects"
  | "customers"
  | "contracts"
  | "collection"
  | "opportunities";

export type OnboardingStep = {
  key: OnboardingStepKey;
  /** 步骤短标题（清单里的主文案）。 */
  title: string;
  /** 一句话说明「这一步在干什么、为什么排在前面」。 */
  description: string;
  /** 跳转路由；`null` 表示本页内定位（接采集指看板底部采集指南）。 */
  to: string | null;
  /** 标「可选」的步骤不计入进度、也不阻塞"全部完成"，只提示「跳过也不影响主流程」。 */
  optional?: boolean;
  /** react-query 缓存键，沿用各页既有前缀以便 `invalidateQueries` 联动。 */
  queryKey: readonly unknown[];
  /** 只读探测：返回「这一步是否已就绪」。 */
  probe: () => Promise<boolean>;
};

/**
 * 六步清单，**顺序即依赖**：先有板块才有归属；有项目 / 客户，采集回来的动态才有东西可关联；
 * 有动态才能转成商机跟进。文案与其余界面共享，改动请改这里。
 */
export const ONBOARDING_STEPS: OnboardingStep[] = [
  {
    key: "sectors",
    title: "建板块",
    description:
      "板块是归类的基础：项目、客户、动态都按它分组。先建几个，例如「能源与能源贸易」「文旅升级」。",
    to: "/sectors",
    queryKey: ["sectors"],
    probe: async () => (await sectorApi.list()).length >= 1,
  },
  {
    key: "projects",
    title: "项目池",
    description: "板块里的大项目。可导入 CSV 或手工新增；动态命中后会自动关联。",
    to: "/monitor/projects",
    queryKey: ["monitor", "projects"],
    probe: async () => {
      const data = await monitorApi.projects();
      return data.total >= 1 || data.items.length >= 1;
    },
  },
  {
    key: "customers",
    title: "客户管理",
    description: "要跟进的客户建进来，支持 CSV 批量导入。",
    to: "/customers",
    queryKey: ["customers", { page: 1, page_size: 1 }],
    probe: async () => (await customerApi.list({ page: 1, page_size: 1 })).total >= 1,
  },
  {
    key: "contracts",
    title: "存量合同",
    description: "录入现有合同，到期时自动生成续约提醒。",
    to: "/monitor/contracts",
    optional: true,
    queryKey: ["contracts", { page: 1, page_size: 1 }],
    probe: async () => (await contractApi.list({ page: 1, page_size: 1 })).total >= 1,
  },
  {
    key: "collection",
    title: "接采集",
    description: "把采集提示词发给 AI 助手，片区动态就会进来。",
    to: null,
    queryKey: ["monitor", "status", "onboarding"],
    probe: async () => (await monitorApi.status()).runs_total >= 1,
  },
  {
    key: "opportunities",
    title: "看动态 → 转商机",
    description: "有信号后转成商机跟进，形成闭环。",
    to: "/opportunities",
    queryKey: ["opportunities", "list", { page: 1, page_size: 1 }],
    probe: async () => (await opportunityApi.list({ page: 1, page_size: 1 })).total >= 1,
  },
];

/**
 * 必需步骤（过滤掉可选步骤）。
 *
 * 「存量合同」是可选步骤：故意不录合同的部署也必须能走完引导，
 * 否则引导会永远停在"差一步"。可选步骤仍显示自己的完成态，只是不计分。
 */
export const REQUIRED_STEPS: OnboardingStep[] = ONBOARDING_STEPS.filter((step) => !step.optional);

export type OnboardingStatus = {
  /** 与 `ONBOARDING_STEPS` **逐下标对应**的查询结果。`data === true` 表示该步已就绪。 */
  results: UseQueryResult<boolean>[];
  /** 已完成的**必需**步骤数。 */
  completedCount: number;
  /** **必需**步骤总数（不含可选步骤）。 */
  totalCount: number;
  /** 必需步骤是否全部已就绪（未取到时为 false）。 */
  allComplete: boolean;
  /** 是否至少有一个探测已返回 —— 用于区分"还在检查中"和"确实没完成"。 */
  anyLoaded: boolean;
};

/**
 * 读取六步的实时完成状态。给向导、设置→帮助、[?] 抽屉共用。
 *
 * 说明：
 * - `staleTime` 60s：真正的"刚配完就回来看"由各页的 `invalidateQueries` 兜住，
 *   这里不必每次都打 6 个请求。
 * - 进度统计**只算必需步骤**（见 `REQUIRED_STEPS`）。
 * - 本 hook 一调用就会发起 6 个探测请求。**没打算展示完成状态时不要调用它** ——
 *   把"是否展示"的判断放在外层，让调用它的组件只在真正需要时才挂载（例如弹窗打开时）。
 */
export function useOnboardingStatus(): OnboardingStatus {
  const results = useQueries({
    queries: ONBOARDING_STEPS.map((step) => ({
      queryKey: step.queryKey,
      queryFn: step.probe,
      staleTime: 60_000,
      retry: 1,
    })),
  });

  const anyLoaded = results.some((result) => result.isSuccess);
  const completedFlags = ONBOARDING_STEPS.map((_, index) => results[index].data === true);

  const requiredIndexes = ONBOARDING_STEPS.map((step, index) => ({ step, index }))
    .filter(({ step }) => !step.optional)
    .map(({ index }) => index);

  const completedCount = requiredIndexes.filter((index) => completedFlags[index]).length;
  const totalCount = requiredIndexes.length;
  const requiredLoaded = requiredIndexes.every((index) => results[index].isSuccess);
  const allComplete = requiredLoaded && requiredIndexes.every((index) => completedFlags[index]);

  return { results, completedCount, totalCount, allComplete, anyLoaded };
}
