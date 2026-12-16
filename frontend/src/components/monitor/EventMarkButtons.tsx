import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, Star } from "lucide-react";

import { monitorApi, type EventMarkKind, type MonitorEventListItem } from "@/api/monitor";
import { cn } from "@/lib/utils";

/**
 * 关注 / 归档按钮（§4.7）—— 事件卡片、列表行、详情抽屉共用同一份。
 *
 * ## 两种标记语义完全不同，文案不能混
 *
 * | 标记 | 含义 | 谁判定 | 处置方向 |
 * |------|------|--------|---------|
 * | `star` 关注 | 「这条值得重点看」 | **人**（主观） | 无需处置 |
 * | `archive` 归档 | 「我看过了 / 不关心」 | **人**（主观） | 无需处置 |
 * | （对照）`is_noise` 噪音 | 「这条不是本片区的事」 | **采集层**（客观） | 去调匹配规则 |
 *
 * 公共定义 §3.12 要求界面文案体现这个差异，所以归档的 title 明说
 * 「与"噪音"不同：归档只是你看过了，不需要去改采集规则」。
 *
 * ## 为什么做完不手动刷新列表
 *
 * 标记是**幂等**的写操作，且它可能让当前行从列表里消失（归档 = 默认不展示）。
 * 只失效相关查询、让数据重新拉取，比手动 splice 更安全 ——
 * 手动改本地数组会在"归档后又取消"时留下不一致的副本。
 */
export function useEventMark(event: {
  id: number;
  is_starred: boolean;
  is_archived: boolean;
}) {
  const queryClient = useQueryClient();

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["monitor"] });
  };

  const add = useMutation({
    mutationFn: (kind: EventMarkKind) => monitorApi.addMark(event.id, { kind }),
    onSuccess: invalidate,
  });

  const remove = useMutation({
    mutationFn: (kind: EventMarkKind) => monitorApi.removeMark(event.id, kind),
    onSuccess: invalidate,
  });

  const pending = add.isPending || remove.isPending;

  function toggle(kind: EventMarkKind) {
    const on =
      kind === "star" ? event.is_starred : event.is_archived;
    if (on) remove.mutate(kind);
    else add.mutate(kind);
  }

  return { toggle, pending, error: add.error ?? remove.error };
}

/** 单个切换按钮。`variant="icon"` 用于紧凑的列表行，`"text"` 用于卡片与详情。 */
function MarkButton({
  active,
  label,
  activeLabel,
  title,
  disabled,
  onClick,
  icon,
  variant,
}: {
  active: boolean;
  label: string;
  activeLabel: string;
  title: string;
  disabled: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  variant: "icon" | "text";
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      title={title}
      aria-pressed={active}
      className={cn(
        "inline-flex items-center gap-1 transition-colors disabled:opacity-50",
        variant === "icon"
          ? "rounded-sm p-1"
          : "rounded-md border px-2 py-1 text-[11.5px] leading-none",
        active
          ? variant === "icon"
            ? "text-primary"
            : "border-primary/40 bg-primary/10 text-primary"
          : variant === "icon"
            ? "text-muted-foreground hover:bg-accent hover:text-foreground"
            : "border-border text-muted-foreground hover:border-foreground/30 hover:text-foreground",
      )}
    >
      {icon}
      {variant === "text" ? (active ? activeLabel : label) : null}
    </button>
  );
}

export function EventMarkButtons({
  event,
  variant = "text",
}: {
  event: Pick<MonitorEventListItem, "id" | "is_starred" | "is_archived">;
  variant?: "icon" | "text";
}) {
  const { toggle, pending } = useEventMark(event);

  return (
    <span className="inline-flex items-center gap-1">
      <MarkButton
        variant={variant}
        active={event.is_starred}
        activeLabel="已关注"
        label="关注"
        icon={
          <Star className={cn("size-3.5", event.is_starred && "fill-current")} />
        }
        title={
          event.is_starred
            ? "取消关注（关注 = 「这条值得重点看」，是主观标记，与「噪音」的客观判定不同）"
            : "关注：标记为「值得重点看」，可用顶部「已关注」筛出"
        }
        disabled={pending}
        onClick={() => toggle("star")}
      />
      <MarkButton
        variant={variant}
        active={event.is_archived}
        activeLabel="已归档"
        label="归档"
        icon={
          event.is_archived ? (
            <ArchiveRestore className="size-3.5" />
          ) : (
            <Archive className="size-3.5" />
          )
        }
        title={
          event.is_archived
            ? "取消归档（事件会重新出现在默认视图中）"
            : "归档：标记为「我看过了 / 不关心」。默认不展示但不删除，可随时找回。" +
              "与「噪音」不同 —— 归档是人的主观批注，不需要去改采集规则"
        }
        disabled={pending}
        onClick={() => toggle("archive")}
      />
    </span>
  );
}
