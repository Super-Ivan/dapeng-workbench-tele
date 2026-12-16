import { api } from "@/lib/api";
import { buildQuery } from "@/lib/query";

/**
 * 存量合同台账（M6）。对应后端 `app/schemas/existing_contract.py`。
 *
 * 台账的职责是「提醒」而非经营分析（m6 §8 红线：不做金额计算/续约率统计），
 * 所以这里没有统计类接口 —— 到期扫描的结果直接反映在片区动态的 renewal 事件里。
 */

/**
 * 3 种状态。值域与后端 `ExistingContractStatus` 一致。
 * 没有 "renewed"：续约 = 编辑改到期日（m6 §3.2），一个动作一个语义。
 */
export type ExistingContractStatus = "active" | "lost" | "archived";

/** 到期窗口筛选（m6 §3.2）。后端按「前 30 天临期 / 后 90 天空窗」双窗口口径换算。 */
export type ContractWindow = "all" | "due30" | "due90" | "overdue";

/**
 * 合同归属（V1.1，D96）：同一个到期倒计时的攻防视角标签。
 * 竞对合同复用台账与窗口机制，仅视角与措辞分化。
 */
export type Ownership = "ours" | "competitor";

export type ExistingContract = {
  id: number;
  /** null = 未匹配到客户主数据；界面提示补录，不猜测（m6 §2.2 / 验收 11）。 */
  customer_id: number | null;
  customer_name: string;
  contract_name: string;
  /** 关联项目池项目 id（可选）。 */
  project_id: string | null;
  /** 金额仅展示（原始字符串，如「50万」），不参与任何计算（m6 §8 红线）。 */
  amount: string | null;
  signed_date: string | null;
  /** 到期日 —— 提醒的计算基准。 */
  expiry_date: string;
  /** 归属：ours=我方（防守·续约）/ competitor=竞对（进攻·抢单）。 */
  ownership: Ownership;
  /** 竞对方名称，仅竞对行有意义。 */
  counterparty: string | null;
  owner: string | null;
  notes: string | null;
  status: ExistingContractStatus;
  /** 到期日 - 今天；负数 = 已过期 N 天（后端派生，前端不重复实现）。 */
  remaining_days: number;
};

/**
 * 新建/编辑共用输入。编辑时后端在 expiry_date 变更或 status → lost/archived
 * 的情况下同步归档活跃 renewal 事件（m6 §2.4），前端不需要额外的联动调用。
 */
export type ExistingContractInput = {
  customer_id?: number | null;
  customer_name: string;
  contract_name: string;
  project_id?: string | null;
  amount?: string | null;
  signed_date?: string | null;
  expiry_date: string;
  ownership?: Ownership;
  counterparty?: string | null;
  owner?: string | null;
  notes?: string | null;
  /** 仅编辑语义：新建恒为 active。 */
  status?: ExistingContractStatus;
};

export type ContractListParams = {
  /** 默认 active；`all` = 全部状态（后端显式哨兵值）。 */
  status?: ExistingContractStatus | "all";
  /** ours / competitor；不传 = 全部归属。 */
  ownership?: Ownership;
  window?: ContractWindow;
  /** 客户名/合同名模糊搜索。 */
  q?: string;
  page?: number;
  page_size?: number;
};

/** 后端列表响应只有 items + total（无 page/page_size 回显），与 Page<T> 不同形。 */
export type ExistingContractListResponse = {
  items: ExistingContract[];
  total: number;
};

/**
 * 当前筛选下的**全量**合同 id（不分页）。
 *
 * 列表一页只回一页，而「归档符合这个筛选的全部合同」要的是完整名单 —— 这份就是它。
 * `total` 与列表响应的 `total` 同一口径，前端拿它显示条数、拿 `ids` 干活。
 */
export type ExistingContractIdsResponse = {
  ids: number[];
  total: number;
};

/** 批量归档结果。三个计数分开给，界面才能如实交代"做成了几件、为什么有几件没做"。 */
export type BatchArchiveResult = {
  /** 本次真正改为「已停用」的条数。 */
  archived: number;
  /** 本来就是「已停用」、无需改动的条数（幂等，不是错误）。 */
  skipped: number;
  /** 台账里找不到的 id（已跳过，不影响其余条目）。 */
  missing: number[];
  /** 连带归档的到期提醒条数 —— 合同离开「在履约」时提醒同步退场（m6 §2.4）。 */
  reminders_archived: number;
};

export type ImportErrorRow = {
  line: number;
  customer_name?: string;
  contract_name?: string;
  reason: string;
};

export type ImportResult = {
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  errors: ImportErrorRow[];
  /** 未匹配到客户主数据的客户名 —— 界面提示补录（m6 §2.2）。 */
  unmatched_customers: string[];
  /** 表头中模板没有、系统无法映射的列名（已忽略）；界面提示用。 */
  unrecognized_columns: string[];
};

/** 到期扫描结果（m6 §3.4）。updated 是窗口内既有事件的剩余天数刷新。 */
export type RenewalScanResult = {
  run_id: number;
  contracts_scanned: number;
  created: number;
  updated: number;
  archived: number;
};

export const contractApi = {
  list: (params: ContractListParams = {}) =>
    api.get<ExistingContractListResponse>(`/contracts${buildQuery(params)}`),

  create: (payload: ExistingContractInput) =>
    api.post<ExistingContract>("/contracts", payload),

  update: (id: number, payload: ExistingContractInput) =>
    api.put<ExistingContract>(`/contracts/${id}`, payload),

  /** CSV 批量导入（multipart，幂等 upsert，错误逐条返回不整批回滚）。 */
  importCsv: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return api.upload<ImportResult>("/contracts/import", form);
  },

  /**
   * 下载导入模板（CSV，UTF-8 BOM，表头 + 示例行）。直接触发浏览器保存。
   * 走 `api.download`（与项目池一致）：认证/错误处理统一，文件名优先取后端 `Content-Disposition`。
   */
  downloadTemplate: () => api.download("/contracts/import-template", "contracts-template.csv"),

  /**
   * 手动触发到期扫描：导入后立即看效果 / 演示 / 补跑。
   * 扫描幂等，重复触发安全；是工作台自身功能，不受 D82（外部执行器）限制。
   */
  scan: () => api.post<RenewalScanResult>("/contracts/scan"),

  /**
   * 当前筛选下的全量合同 id（不分页）。
   * 供「全选符合当前筛选的 N 条」使用：那一句要的是整份结果的名单，不是眼前这一页。
   */
  listIds: (params: ContractListParams = {}) =>
    api.get<ExistingContractIdsResponse>(`/contracts/ids${buildQuery(params)}`),

  /**
   * 批量归档（等价于逐条把状态改成「已停用」，只是不用点几十次）。
   * 幂等：已停用的记进 `skipped`，台账里没有的记进 `missing`，都不会中断其余条目。
   * 归档后可随时在「已停用」筛选里回看，也能编辑改回「在履约」。
   */
  batchArchive: (ids: number[]) =>
    api.post<BatchArchiveResult>("/contracts/batch-archive", { ids }),
};
