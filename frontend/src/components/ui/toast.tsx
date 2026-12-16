import { AlertTriangle, CheckCircle2, Info, X } from "lucide-react";
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import { cn } from "@/lib/utils";

/**
 * 轻量提示条（Toast）。
 *
 * 刻意不引入 sonner 之类的库：本项目的提示需求只有三类 ——
 * 「保存成功」「操作被拒绝」「批量结果含跳过」—— 全部是一行文字，
 * 没有队列、富内容、拖动关闭的诉求。自己写 90 行比引入一个依赖更省。
 *
 * 位置固定在**右下角**而非顶部居中：工作台的表单页顶部就是标题与保存按钮，
 * 顶部弹出的提示会盖住正在操作的位置。
 */

type ToastKind = "success" | "error" | "info";

type ToastItem = {
  id: number;
  kind: ToastKind;
  message: string;
};

type ToastContextValue = {
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string) => void;
};

const ToastContext = createContext<ToastContextValue | null>(null);

const KIND_STYLE: Record<ToastKind, { icon: typeof Info; className: string }> = {
  success: { icon: CheckCircle2, className: "border-primary/30 bg-secondary text-secondary-foreground" },
  error: { icon: AlertTriangle, className: "border-destructive/30 bg-destructive/8 text-destructive" },
  info: { icon: Info, className: "border-border bg-muted text-foreground" },
};

/** 停留时长。错误留久一点 —— 用户需要读完再决定怎么改。 */
const DURATION_MS: Record<ToastKind, number> = { success: 2500, error: 5000, info: 3000 };

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);

  const dismiss = useCallback((id: number) => {
    setItems((list) => list.filter((item) => item.id !== id));
  }, []);

  const push = useCallback(
    (kind: ToastKind, message: string) => {
      const id = nextId.current++;
      setItems((list) => [...list, { id, kind, message }]);
      window.setTimeout(() => dismiss(id), DURATION_MS[kind]);
      return id;
    },
    [dismiss],
  );

  const value = useMemo<ToastContextValue>(
    () => ({
      success: (message) => void push("success", message),
      error: (message) => void push("error", message),
      info: (message) => void push("info", message),
    }),
    [push],
  );

  return (
    <ToastContext.Provider value={value}>
      {children}
      {/* aria-live=polite：读屏软件会在不打断当前朗读的前提下播报提示 */}
      <div
        aria-live="polite"
        aria-atomic="false"
        className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(92vw,340px)] flex-col gap-2"
      >
        {items.map((item) => {
          const { icon: Icon, className } = KIND_STYLE[item.kind];
          return (
            <div
              key={item.id}
              role="status"
              className={cn(
                "pointer-events-auto flex items-start gap-2 rounded-md border px-3 py-2 text-[13px] shadow-sm",
                "animate-in slide-in-from-bottom-2 fade-in-0",
                className,
              )}
            >
              <Icon className="mt-0.5 size-3.5 shrink-0" />
              <span className="min-w-0 flex-1 whitespace-pre-wrap break-words leading-snug">
                {item.message}
              </span>
              <button
                type="button"
                onClick={() => dismiss(item.id)}
                className="-mr-1 shrink-0 rounded-sm p-0.5 opacity-60 transition-opacity hover:opacity-100"
                aria-label="关闭提示"
              >
                <X className="size-3.5" />
              </button>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const context = useContext(ToastContext);
  if (!context) throw new Error("useToast 必须在 ToastProvider 内部使用");
  return context;
}
