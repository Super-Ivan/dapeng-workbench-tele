import { Eye, EyeOff, Loader2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Navigate, useSearchParams } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { APP_NAME } from "@/config";
import { useAuth } from "@/features/auth/AuthProvider";
import { ApiError } from "@/lib/api";

/**
 * 只接受站内绝对路径作为登录后跳转目标。
 *
 * `//evil.com` 这种协议相对地址会被浏览器当成外部站点 —— 不挡住就是一个开放重定向。
 * `next` 来自后端 303 时拼的查询串，正常情况下必然合法，此处是防御性收口。
 */
function safeNext(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//")) return "/";
  return value;
}

export function LoginPage() {
  const { isAuthenticated, isLoading, login } = useAuth();
  const [searchParams] = useSearchParams();
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const next = safeNext(searchParams.get("next"));

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;

    if (!password) {
      setError("请输入团队口令");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      await login(password);
      // 成功后无需手工跳转：isAuthenticated 变化会让下面的 <Navigate> 生效
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "登录失败，请重试");
      // 刻意不清空输入框：口令输错时保留原文便于修正
      setSubmitting(false);
    }
  }

  if (!isLoading && isAuthenticated) return <Navigate to={next} replace />;

  return (
    <div className="flex min-h-full items-center justify-center bg-muted/40 px-4">
      <div className="w-full max-w-[340px]">
        <div className="mb-6 flex flex-col items-center gap-2.5">
          <span className="flex size-11 items-center justify-center rounded-xl bg-primary text-lg font-semibold text-primary-foreground">
            政
          </span>
          <div className="text-center">
            <h1 className="text-base font-semibold">{APP_NAME}</h1>
            <p className="mt-0.5 text-[13px] text-muted-foreground">请使用团队统一口令登录</p>
          </div>
        </div>

        <Card>
          <CardContent className="pt-4">
            <form onSubmit={handleSubmit} className="flex flex-col gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="password">团队口令</Label>
                <div className="relative">
                  <Input
                    id="password"
                    name="password"
                    type={showPassword ? "text" : "password"}
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    autoFocus
                    autoComplete="current-password"
                    placeholder="请输入口令"
                    aria-invalid={Boolean(error)}
                    className="pr-9"
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((value) => !value)}
                    className="absolute right-1 top-1/2 -translate-y-1/2 rounded-sm p-1.5 text-muted-foreground transition-colors hover:text-foreground"
                    aria-label={showPassword ? "隐藏口令" : "显示口令"}
                  >
                    {showPassword ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                  </button>
                </div>
              </div>

              {error ? (
                <p
                  role="alert"
                  className="rounded-md border border-destructive/25 bg-destructive/8 px-2.5 py-1.5 text-[13px] leading-snug text-destructive"
                >
                  {error}
                </p>
              ) : null}

              <Button type="submit" disabled={submitting} className="mt-0.5 w-full">
                {submitting ? (
                  <>
                    <Loader2 className="size-4 animate-spin" />
                    登录中…
                  </>
                ) : (
                  "登录"
                )}
              </Button>
            </form>
          </CardContent>
        </Card>

        <p className="mt-4 text-center text-[12px] leading-relaxed text-muted-foreground">
          口令由团队统一维护，如需获取请联系管理员。
        </p>
      </div>
    </div>
  );
}
