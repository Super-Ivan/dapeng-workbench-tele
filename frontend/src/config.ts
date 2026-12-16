/** 前端常量。集中一处，避免版本号、应用名散落各处。 */

/** 与 frontend/package.json 的 version 同源，改版本只需改 package.json。 */
export { version as APP_VERSION } from "../package.json";

/** 展示名。构建期可用 VITE_APP_NAME 注入（按部署定制）；未配置时回落通用默认名。 */
export const APP_NAME =
  (import.meta.env.VITE_APP_NAME as string | undefined)?.trim() || "政企客户经营工作台";
