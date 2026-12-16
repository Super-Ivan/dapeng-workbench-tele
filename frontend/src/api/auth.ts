import { api } from "@/lib/api";

/** 对应后端 `app/schemas/auth.py`。 */

export type Identity = {
  kind: string;
  name: string;
  expires_at: string | null;
};

export type LoginResponse = {
  access_token: string;
  token_type: string;
  expires_at: string;
};

export type MessageResponse = {
  detail: string;
};

export const authApi = {
  /**
   * 获取当前会话身份 —— 前端判断"是否已登录"的唯一依据。
   * 401 在这里的含义是"尚未登录"，属正常分支，因此跳过全局会话失效处理。
   */
  me: () => api.get<Identity>("/auth/me", { skipAuthRedirect: true }),

  /** 登录。401 表示口令错误（属业务结果，不是会话过期）。 */
  login: (password: string) =>
    api.post<LoginResponse>("/auth/login", { password }, { skipAuthRedirect: true }),

  logout: () => api.post<MessageResponse>("/auth/logout"),
};
