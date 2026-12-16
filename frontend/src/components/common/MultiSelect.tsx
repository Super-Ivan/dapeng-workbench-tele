import { ChevronDown, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { cn } from "@/lib/utils";

/**
 * 选项值类型放宽到 `string | number`：板块用数字 id，状态/优先级用字符串枚举。
 * 不做成泛型函数组件是因为 TS 在 `.tsx` 里对箭头泛型函数的语法有歧义，
 * 而这个联合类型已足够覆盖本项目全部用例，不值得为此引入 workaround。
 */
export type MultiSelectValue = string | number;

export type MultiSelectOption<T extends MultiSelectValue = MultiSelectValue> = {
  value: T;
  label: string;
  /** 右侧附加信息，例如客户数。 */
  hint?: string;
};

/**
 * 多选下拉。
 *
 * 板块筛选、状态筛选、优先级筛选都用它 —— 这三处的共同点是「选项少但需要多选」，
 * 而原生 `<select multiple>` 在 Windows 上需要按住 Ctrl 才能多选，
 * 是个反直觉到几乎没法用的控件，不能直接拿来当多选。
 *
 * 选项列表**不设搜索**：板块 7 个、状态 4 个、优先级 3 个，加个搜索框只是添乱。
 * 需要搜索的多选场景（客户）另有 CustomerPicker。
 */
export function MultiSelect<T extends MultiSelectValue>({
  options,
  value,
  onChange,
  placeholder = "全部",
  className,
  disabled,
  emptyText = "无可选项",
}: {
  options: MultiSelectOption<T>[];
  value: T[];
  onChange: (value: T[]) => void;
  placeholder?: string;
  className?: string;
  disabled?: boolean;
  emptyText?: string;
}) {
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  // 点击外部收起。用 mousedown 而非 click：click 会在子元素的点击处理之后冒泡上来，
  // 导致「点选项 → 先触发收起 → 选项的 onChange 在已卸载的节点上执行」。
  useEffect(() => {
    if (!open) return;
    function handle(event: MouseEvent) {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", handle);
    return () => document.removeEventListener("mousedown", handle);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    function handle(event: KeyboardEvent) {
      if (event.key === "Escape") setOpen(false);
    }
    document.addEventListener("keydown", handle);
    return () => document.removeEventListener("keydown", handle);
  }, [open]);

  const selected = options.filter((option) => value.includes(option.value));
  const summary =
    selected.length === 0
      ? null
      : selected.length <= 2
        ? selected.map((option) => option.label).join("、")
        : `已选 ${selected.length} 项`;

  return (
    <div ref={containerRef} className={cn("relative", className)}>
      <button
        type="button"
        onClick={() => setOpen((current) => !current)}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        className={cn(
          "flex h-8 w-full items-center gap-1.5 rounded-md border border-input bg-background pl-2.5 pr-2 text-left text-sm shadow-xs outline-none transition-[color,box-shadow]",
          "focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/25",
          "disabled:cursor-not-allowed disabled:opacity-50",
        )}
      >
        <span className={cn("min-w-0 flex-1 truncate", summary ? "" : "text-muted-foreground")}>
          {summary ?? placeholder}
        </span>

        {value.length > 0 ? (
          <span
            role="button"
            tabIndex={-1}
            aria-label="清空选择"
            onClick={(event) => {
              event.stopPropagation();
              onChange([]);
            }}
            className="rounded-sm p-0.5 text-muted-foreground transition-colors hover:text-foreground"
          >
            <X className="size-3.5" />
          </span>
        ) : null}

        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
      </button>

      {open ? (
        <div
          role="listbox"
          className="absolute left-0 top-[calc(100%+4px)] z-40 max-h-64 w-full min-w-[180px] overflow-y-auto rounded-md border border-border bg-popover p-1 shadow-md animate-in fade-in-0 zoom-in-95"
        >
          {options.length === 0 ? (
            <p className="px-2 py-1.5 text-[12.5px] text-muted-foreground">{emptyText}</p>
          ) : (
            options.map((option) => {
              const checked = value.includes(option.value);
              return (
                <label
                  key={String(option.value)}
                  className="flex cursor-pointer items-center gap-2 rounded-sm px-2 py-1.5 text-[13px] transition-colors hover:bg-accent"
                >
                  <Checkbox
                    checked={checked}
                    onChange={() =>
                      onChange(
                        checked
                          ? value.filter((item) => item !== option.value)
                          : [...value, option.value],
                      )
                    }
                  />
                  <span className="min-w-0 flex-1 truncate">{option.label}</span>
                  {option.hint ? (
                    <span className="shrink-0 text-[11.5px] tabular-nums text-muted-foreground">
                      {option.hint}
                    </span>
                  ) : null}
                </label>
              );
            })
          )}

          {value.length > 0 ? (
            <>
              <div className="my-1 h-px bg-border" />
              <Button
                variant="ghost"
                size="sm"
                className="w-full justify-center"
                onClick={() => onChange([])}
              >
                清空
              </Button>
            </>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
