/**
 * 后端 API 客户端。
 *
 * 认证策略：**纯 HttpOnly Cookie**，前端不持有也不管理任何令牌。
 *
 * 这么做的前提是「同源」—— 生产环境后端同端口托管前端（ADR-002），
 * 开发环境 Vite 把 /api 代理到后端，所以 BASE 恒为相对路径 "/api"，
 * 两种情况都不存在跨域，浏览器会自动带上 `wb_session` Cookie。
 *
 * 既然 Cookie 是 HttpOnly，JS 读不到它，XSS 就无法把凭据外带；
 * 同时前端也就没有"令牌过期 / 刷新 / 多标签同步"这类代码 —— 少一整类 bug。
 */

/** 后端统一错误体：{"detail": "..."}；422 校验错误时 detail 是数组；
 *  业务异常（`BusinessError`）还会带上 `field`，指明错误该挂到哪个表单字段上。 */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  /** 出错字段名；后端未指定时为 null。表单页据此把红框打在正确的输入框上。 */
  readonly field: string | null;

  constructor(status: number, detail: string, field: string | null = null) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.field = field;
  }
}

type DetailPayload = { detail?: unknown; field?: unknown };

/** FastAPI 的 422 把 detail 放成数组，这里统一压成一句话，避免前端拿到 "[object Object]"。 */
function extractDetail(payload: unknown, status: number): string {
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as DetailPayload).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const first = detail[0] as { msg?: string } | undefined;
      if (first?.msg) return first.msg;
    }
  }
  if (status === 401) return "登录状态已失效，请重新登录";
  if (status === 403) return "没有权限执行该操作";
  if (status === 409) return "操作与现有数据冲突";
  if (status === 429) return "操作过于频繁，请稍后再试";
  if (status >= 500) return "服务异常，请稍后重试";
  return `请求失败（HTTP ${status}）`;
}

/** 业务异常携带的字段名。只在后端显式给出时使用 —— 不要靠猜。 */
function extractField(payload: unknown): string | null {
  if (!payload || typeof payload !== "object") return null;

  if ("field" in payload) {
    const field = (payload as DetailPayload).field;
    if (typeof field === "string" && field) return field;
  }

  // FastAPI 的 422：loc 形如 ["body", "visit_date"]，取最后一个字符串段即为字段名。
  // 这样 Pydantic 校验器（如「走访日期不可晚于今天」）也能把红框打对位置。
  if ("detail" in payload && Array.isArray((payload as DetailPayload).detail)) {
    const first = (payload as { detail: unknown[] }).detail[0] as { loc?: unknown[] } | undefined;
    const loc = first?.loc;
    if (Array.isArray(loc)) {
      for (let i = loc.length - 1; i >= 0; i -= 1) {
        if (typeof loc[i] === "string" && loc[i] !== "body") return loc[i] as string;
      }
    }
  }

  return null;
}

/**
 * 会话失效的全局回调。
 *
 * 由 AuthProvider 注册：任何接口返回 401 时，把会话状态置空即可，
 * 路由守卫会自然地把用户送回登录页 —— 不需要 window.location 硬跳转（会丢 SPA 状态）。
 */
let onUnauthorized: (() => void) | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}

type RequestOptions = {
  /**
   * 401 时不触发全局「会话失效」处理。
   *
   * 登录接口必须置 true：它返回 401 表示"口令错误"，而不是"会话过期"。
   * 若不区分，登录页会在口令输错时被自己的全局处理踢出，陷入跳转循环。
   */
  skipAuthRedirect?: boolean;
};

const BASE = "/api";

async function request<T>(
  method: string,
  path: string,
  body?: unknown,
  options: RequestOptions = {},
): Promise<T> {
  /** FormData（文件上传）交由 fetch 自行设置 multipart 边界 —— 手写 Content-Type 反而会坏掉。 */
  const isFormData = body instanceof FormData;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined && !isFormData) headers["Content-Type"] = "application/json";

  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, {
      method,
      headers,
      // 同源请求自动携带 Cookie；显式写出以表明这是有意为之
      credentials: "same-origin",
      body: body === undefined ? undefined : isFormData ? (body as FormData) : JSON.stringify(body),
    });
  } catch {
    // fetch 只在网络层失败时 reject（DNS / 断网 / 服务未启动）
    throw new ApiError(0, "无法连接服务器，请检查网络或服务是否已启动");
  }

  if (response.status === 204) return undefined as T;

  const text = await response.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    if (response.status === 401 && !options.skipAuthRedirect) onUnauthorized?.();
    throw new ApiError(
      response.status,
      extractDetail(payload, response.status),
      extractField(payload),
    );
  }

  return payload as T;
}

/**
 * 从 `Content-Disposition` 里取文件名。
 *
 * 后端给的是 `attachment; filename=projects.csv`（无引号）；RFC 5987 的
 * `filename*=UTF-8''…` 也一并认下 —— 中间有反代时格式可能被改写。
 * 取不到就返回 null，由调用方给一个兜底文件名。
 */
function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null;
  const utf8 = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(header);
  if (utf8?.[1]) {
    const raw = utf8[1].trim().replace(/^"|"$/g, "");
    try {
      return decodeURIComponent(raw);
    } catch {
      return raw;
    }
  }
  const plain = /filename=([^;]+)/i.exec(header);
  if (plain?.[1]) return plain[1].trim().replace(/^"|"$/g, "");
  return null;
}

/** 触发浏览器下载：`a[download]` + 对象 URL。URL 延后释放，避免刚点就撤销导致下载被取消。 */
function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/**
 * 文件下载（CSV / JSON 等）。
 *
 * 与 `request` 分开的原因：这些端点的响应体是**文件**（`text/csv`），
 * `request` 会把它 `JSON.parse` 成 `null`，然后把 null 当成结果返回。
 *
 * 出错时后端仍返回 JSON 错误体，所以错误处理与 `request` 完全一致
 * （含 401 触发全局会话失效）。文件名优先取后端 `Content-Disposition`。
 */
async function downloadFile(
  path: string,
  fallbackFilename: string,
  options: RequestOptions = {},
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(`${BASE}${path}`, {
      method: "GET",
      headers: { Accept: "text/csv, application/json, */*" },
      credentials: "same-origin",
    });
  } catch {
    throw new ApiError(0, "无法连接服务器，请检查网络或服务是否已启动");
  }

  if (!response.ok) {
    const text = await response.text();
    let payload: unknown = null;
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch {
        payload = null;
      }
    }
    if (response.status === 401 && !options.skipAuthRedirect) onUnauthorized?.();
    throw new ApiError(response.status, extractDetail(payload, response.status), extractField(payload));
  }

  const blob = await response.blob();
  saveBlob(blob, filenameFromDisposition(response.headers.get("Content-Disposition")) ?? fallbackFilename);
}

export const api = {
  get: <T>(path: string, options?: RequestOptions) => request<T>("GET", path, undefined, options),
  post: <T>(path: string, body?: unknown, options?: RequestOptions) =>
    request<T>("POST", path, body, options),
  patch: <T>(path: string, body?: unknown, options?: RequestOptions) =>
    request<T>("PATCH", path, body, options),
  put: <T>(path: string, body?: unknown, options?: RequestOptions) =>
    request<T>("PUT", path, body, options),
  delete: <T>(path: string, options?: RequestOptions) => request<T>("DELETE", path, undefined, options),
  /** multipart 文件上传（如 CSV 导入）。认证与错误处理与 JSON 请求完全一致。 */
  upload: <T>(path: string, form: FormData, options?: RequestOptions) => request<T>("POST", path, form, options),
  /** 文件下载（如 CSV 导出 / 模板 / JSON 备份）。直接触发浏览器保存，不返回内容。 */
  download: (path: string, fallbackFilename: string, options?: RequestOptions) =>
    downloadFile(path, fallbackFilename, options),
};
