import { api } from "@/lib/api";

/**
 * 工作台级设置（`/api/settings/*`）。对应后端 `app/schemas/settings.py`
 * 与 `app/routers/settings.py`。
 *
 * 目前只有「对外地址」一项，但三个字段的语义要分清：
 *
 * 1. `override` —— **库里的手动覆盖值**，null = 从没设过。界面用它**回显输入框**
 *    （而不是用 `effective` 回显：那样会把"推断来的值"显示成"用户设过的值"）。
 * 2. `effective` —— **最终生效地址**。优先级是「库里有值」>「按请求上下文推断」，
 *    而后端是**唯一**算这条优先级的地方（`services/settings.py` 的
 *    `effective_public_url`）。前端照用即可，不要自己再写一遍 `override ?? 推断` ——
 *    两处口径早晚会漂移，而漂移的表现是"提示词里的地址和界面上显示的不一样"。
 * 3. `source` —— `effective` 的来源（`db` = 手动设置 / `inferred` = 自动推断），
 *    界面据此说明"这个值是推断来的、可能不对"。
 *
 * 写操作的两种语义必须分开表达：**传非空串 = 设覆盖**；**传 `null` = 清除覆盖**。
 * 后端把 `public_url` 定义成必填字段（不传字段是 422）就是为了让"清除"只能是一次
 * 显式动作，而不是"手滑传了个空对象"的副作用。
 *
 * 访问控制：**仅用户会话**。这是工作台级配置，采集器 / Agent 的服务令牌无权读写。
 */

/** `effective` 的来源：`db` = 库内手动覆盖；`inferred` = 按当前请求上下文推断。 */
export type PublicUrlSource = "db" | "inferred";

/**
 * 新手引导的「看过没」标记。
 *
 * `seen_at` 是**服务端时间戳**：`null` = 从没看过（该弹向导），非 null = 看过并记下时间。
 * 之所以放服务端而不是像旧版那样只看 `localStorage`：默认口令是公开秘密，
 * 换一个人在同一台机器登录、或换浏览器，都应当再被引导一次；反之同一个人换设备也不该重弹。
 * 时钟以服务端为准，前端只判空、不解析这个时间。
 */
export type OnboardingState = {
  seen_at: string | null;
};

export type PublicUrlState = {
  /** 库内手动覆盖值；null = 未覆盖（当前走自动推断）。 */
  override: string | null;
  /** 最终生效地址。后端已按优先级算好，前端直接用，别重算。 */
  effective: string;
  source: PublicUrlSource;
};

export const settingsApi = {
  /** 读取对外地址状态（覆盖值 + 生效值 + 来源）。 */
  getPublicUrl: () => api.get<PublicUrlState>("/settings/public-url"),

  /**
   * 设置 / 清除对外地址覆盖，返回**更新后的完整状态**（省一次 GET，
   * 也让界面拿到后端归一化后的值 —— 例如结尾斜杠已被去掉）。
   *
   * - 非空：设为覆盖。必须 `http://` 或 `https://` 开头，否则 400（`field=public_url`）。
   * - `null`：清除覆盖，回到自动推断。
   */
  updatePublicUrl: (publicUrl: string | null) =>
    api.put<PublicUrlState>("/settings/public-url", { public_url: publicUrl }),

  /**
   * 读取新手引导标记（`seen_at`）。工作台挂载时调一次，决定要不要弹向导。
   *
   * 这是**全局一人一份**的标记（不是每人一份）—— 与「对外地址」同属工作台级配置，
   * 仅用户会话可读写，采集器 / Agent 的服务令牌无权访问。
   */
  getOnboarding: () => api.get<OnboardingState>("/settings/onboarding"),

  /**
   * 写入新手引导标记。向导被关闭 / 跳过 / 走完时调用，返回**更新后的状态**
   * （与 `updatePublicUrl` 同样省一次 GET）。
   *
   * `seen: false` 是「重置引导」这一显式动作（供设置页将来需要时用），
   * 会清空 `seen_at`，下次进入就会重新弹向导。
   */
  updateOnboarding: (seen: boolean) => api.put<OnboardingState>("/settings/onboarding", { seen }),
};
