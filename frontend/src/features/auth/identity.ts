import type { Identity } from "@/api/auth";

/**
 * 身份显示名。
 *
 * 后端 `sub` 固定为 "user"（M1 只有统一口令，无个人账号体系），
 * 直接把 "user" 显示在界面上很突兀，因此在展示层做一层映射。
 * 将来若引入个人账号，这里换成真实姓名即可，不影响接口契约。
 */
const KIND_LABELS: Record<string, string> = {
  user: "团队账号",
  ingest: "采集管道",
  agent: "Agent",
};

export function principalLabel(identity: Identity | null | undefined): string {
  if (!identity) return "未登录";
  return KIND_LABELS[identity.kind] ?? identity.name;
}

/** 头像占位字符：取显示名首字。 */
export function principalInitial(identity: Identity | null | undefined): string {
  return principalLabel(identity).slice(0, 1);
}
