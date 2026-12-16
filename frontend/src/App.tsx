import { AuthProvider } from "@/features/auth/AuthProvider";
import { ToastProvider } from "@/components/ui/toast";

import { AppRoutes } from "./router";

/**
 * 应用根组件。
 *
 * AuthProvider 必须在 BrowserRouter 之内（路由守卫要用到 location），
 * 又必须在 Routes 之外（否则每次路由切换都会重新拉会话）。
 * QueryClientProvider 由 main.tsx 更外层提供。
 *
 * ToastProvider 放在最外层：提示条与路由、登录态都无关，
 * 放在 Routes 里面反而会在页面切换时被卸载、把还没消失的提示一并带走。
 */
export default function App() {
  return (
    <ToastProvider>
      <AuthProvider>
        <AppRoutes />
      </AuthProvider>
    </ToastProvider>
  );
}
