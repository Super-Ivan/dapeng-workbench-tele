import { Loader2, Search, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { customerApi, type CustomerListItem } from "@/api/customers";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

/**
 * 客户搜索选择器。
 *
 * 用在「记录走访」「新增跟进事项」等表单里，以及列表页的客户筛选。
 *
 * 为什么不做成本地过滤：客户全量 270+ 家，真实部署只会更多。把全部客户拉到前端
 * 再 `includes` 过滤，既传了几百 KB 又无法分页；因此这里**打到后端关键词接口**，只取前 20 条。
 *
 * 两件必须做的事：
 * 1. **输入防抖 250ms** —— 否则「海洋生物」四个字会打 4 次请求；
 * 2. **选中名单独存** —— 不能继续用搜索结果里那一行来显示，因为关键词一变
 *    列表里就没有它了，界面上已选客户会突然变成空白。
 */
export function CustomerPicker({
  value,
  onChange,
  placeholder = "搜索客户名称或直销编码",
  id,
  invalid,
  autoFocus,
  className,
}: {
  value: number | null;
  onChange: (customerId: number | null) => void;
  placeholder?: string;
  id?: string;
  invalid?: boolean;
  autoFocus?: boolean;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [debounced, setDebounced] = useState("");
  const [loading, setLoading] = useState(false);
  const [results, setResults] = useState<CustomerListItem[]>([]);
  const [selected, setSelected] = useState<{ id: number; name: string } | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(query.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  // 已选中但不知道名字（从详情页带 customerId 进来）时补查一次。
  // 这一步是为了让"已选"在界面上始终以**客户名**呈现，而不是裸 ID。
  useEffect(() => {
    if (value === null) {
      setSelected(null);
      return;
    }
    if (selected?.id === value) return;
    let cancelled = false;
    void customerApi
      .detail(value)
      .then((customer) => {
        if (!cancelled) setSelected({ id: customer.id, name: customer.name });
      })
      .catch(() => {
        if (!cancelled) setSelected({ id: value, name: `客户 #${value}` });
      });
    return () => {
      cancelled = true;
    };
  }, [value, selected?.id]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    void customerApi
      .list({ page: 1, page_size: 20, keyword: debounced || undefined })
      .then((page) => {
        if (!cancelled) setResults(page.items);
      })
      .catch(() => {
        if (!cancelled) setResults([]);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, debounced]);

  useEffect(() => {
    if (!open) return;
    function handle(event: MouseEvent) {
      if (!containerRef.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", handle);
    return () => document.removeEventListener("mousedown", handle);
  }, [open]);

  function pick(customer: CustomerListItem) {
    onChange(customer.id);
    setSelected({ id: customer.id, name: customer.name });
    setQuery("");
    setOpen(false);
  }

  function clear() {
    onChange(null);
    setSelected(null);
    setQuery("");
  }

  return (
    <div ref={containerRef} className={cn("relative", className)}>
      <div className="relative">
        <Search className="pointer-events-none absolute left-2 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
        <Input
          id={id}
          value={open ? query : (selected?.name ?? "")}
          onChange={(event) => {
            setQuery(event.target.value);
            if (!open) setOpen(true);
          }}
          onFocus={() => {
            setQuery("");
            setOpen(true);
          }}
          placeholder={placeholder}
          autoFocus={autoFocus}
          autoComplete="off"
          aria-invalid={invalid}
          className="pl-7 pr-7"
        />
        {value !== null ? (
          <button
            type="button"
            onClick={clear}
            aria-label="清除已选客户"
            className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-sm p-0.5 text-muted-foreground transition-colors hover:text-foreground"
          >
            <X className="size-3.5" />
          </button>
        ) : null}
      </div>

      {open ? (
        <div className="absolute left-0 top-[calc(100%+4px)] z-40 max-h-72 w-full min-w-[240px] overflow-y-auto rounded-md border border-border bg-popover p-1 shadow-md animate-in fade-in-0 zoom-in-95">
          {/* 聚焦时输入框会清空以便重新搜索，这里补一行「当前」把上下文接回来，
              否则用户会以为已选客户丢了 */}
          {selected && !query ? (
            <>
              <p className="px-2 py-1 text-[11.5px] text-muted-foreground">当前已选</p>
              <div className="flex items-center gap-2 rounded-sm bg-secondary px-2 py-1.5 text-[13px]">
                <span className="min-w-0 flex-1 truncate">{selected.name}</span>
              </div>
              <div className="my-1 h-px bg-border" />
            </>
          ) : null}

          {loading ? (
            <p className="flex items-center gap-1.5 px-2 py-2 text-[12.5px] text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" />
              搜索中…
            </p>
          ) : results.length === 0 ? (
            <p className="px-2 py-2 text-[12.5px] text-muted-foreground">
              {debounced ? "没有匹配的客户" : "暂无客户数据"}
            </p>
          ) : (
            results.map((customer) => (
              <button
                key={customer.id}
                type="button"
                // 阻止默认行为：避免 mousedown 先让输入框失焦，进而触发 onBlur 副作用
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => pick(customer)}
                className={cn(
                  "flex w-full items-center gap-2 rounded-sm px-2 py-1.5 text-left text-[13px] transition-colors hover:bg-accent",
                  customer.id === value ? "bg-secondary" : "",
                )}
              >
                <span className="min-w-0 flex-1 truncate">{customer.name}</span>
                <span className="shrink-0 font-mono text-[11.5px] text-muted-foreground">
                  {customer.direct_sales_code}
                </span>
              </button>
            ))
          )}
        </div>
      ) : null}
    </div>
  );
}
