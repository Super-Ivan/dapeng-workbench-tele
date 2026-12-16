import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  type ReactNode,
} from "react";

import { authApi, type Identity } from "@/api/auth";
import { ApiError, setUnauthorizedHandler } from "@/lib/api";

export const AUTH_QUERY_KEY = ["auth", "me"] as const;

type AuthContextValue = {
  identity: Identity | null;
  isAuthenticated: boolean;
  /** 首屏尚未拿到会话状态时为 true —— 路由守卫据此避免"闪一下登录页" */
  isLoading: boolean;
  login: (password: string) => Promise<void>;
  logout: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

/**
 * 会话状态提供者。
 *
 * 会话状态**不做本地持久化**：唯一权威来源是后端 `/api/auth/me`。
 * 因为凭据是 HttpOnly Cookie，前端读不到也就无从伪造；刷新页面后
 * 重新问一次后端即可，代价只是一次局域网内请求。
 */
export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();

  const { data, isLoading } = useQuery({
    queryKey: AUTH_QUERY_KEY,
    queryFn: async (): Promise<Identity | null> => {
      try {
        return await authApi.me();
      } catch (error) {
        // 401 的含义是"尚未登录"，属正常分支；若抛出去会让页面进入 error 态，
        // 反而不便区分"没登录"和"服务挂了"
        if (error instanceof ApiError && error.status === 401) return null;
        throw error;
      }
    },
    retry: false,
    staleTime: 5 * 60 * 1000,
  });

  // 任何接口返回 401 → 把会话状态置空，路由守卫会自然地把用户送回登录页。
  // 不用 window.location 硬跳转，以免丢掉 SPA 内部状态并触发整页重载。
  useEffect(() => {
    setUnauthorizedHandler(() => {
      queryClient.setQueryData(AUTH_QUERY_KEY, null);
    });
    return () => setUnauthorizedHandler(null);
  }, [queryClient]);

  const login = useCallback(
    async (password: string) => {
      await authApi.login(password);
      // 登录接口只负责下发 Cookie，会话状态以 /auth/me 的返回为准，故重新拉取
      await queryClient.invalidateQueries({ queryKey: AUTH_QUERY_KEY });
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    try {
      await authApi.logout();
    } finally {
      // 清空全部缓存：工作台可能被多人先后用同一台电脑，
      // 不清就会把上一个人的客户列表留在下一个人眼前
      queryClient.clear();
      queryClient.setQueryData(AUTH_QUERY_KEY, null);
    }
  }, [queryClient]);

  const value = useMemo<AuthContextValue>(
    () => ({
      identity: data ?? null,
      isAuthenticated: Boolean(data),
      isLoading,
      login,
      logout,
    }),
    [data, isLoading, login, logout],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext);
  if (!context) throw new Error("useAuth 必须在 AuthProvider 内部使用");
  return context;
}
