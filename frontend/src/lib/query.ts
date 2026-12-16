/** 查询串构造。集中一处，避免各页面各拼一遍数组参数（拼错的后果是筛选静默失效）。 */

type ParamValue = string | number | boolean | null | undefined | (string | number)[];

/**
 * 把对象拼成查询串。
 *
 * 三条规则：
 * - `undefined` / `null` / 空字符串一律**不发送**（后端 Query(default=None) 才是「未筛选」，
 *   发个 `keyword=` 空串会让它变成「关键词为空」的筛选条件）；
 * - `false` **要发送**（`unclassified=false` 与「不传」在后端是同一个分支，但显式发送更利于排查）；
 * - 数组重复同名键（`sector_ids=1&sector_ids=2`），这是 FastAPI `list[int]` 的接收格式。
 */
export function buildQuery(params: Record<string, ParamValue>): string {
  const parts: string[] = [];

  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) {
      for (const item of value) {
        if (item === undefined || item === null || item === "") continue;
        parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(item))}`);
      }
      continue;
    }
    parts.push(`${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  }

  return parts.length ? `?${parts.join("&")}` : "";
}
