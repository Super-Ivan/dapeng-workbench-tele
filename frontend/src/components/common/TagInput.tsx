import { X } from "lucide-react";
import { useState, type KeyboardEvent } from "react";

import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

/**
 * 标签输入（用于「我方参与人员」「对方参与人员」）。
 *
 * 交互约定：回车/逗号成标签，退格删最后一个，粘贴逗号分隔的内容自动切分。
 *
 * 为什么不用一个文本域让人自己写「张三、李四」再在后端切分：参与人员要参与
 * M5 的积分归因与走访筛选，**必须在录入时就成为结构化数组**。留成自由文本的话，
 * 「张三、李四」和「张三,李四」「张三 李四」会变成三种不同的数据。
 *
 * 服务端还有一次 `strip` 清洗兜底（见后端 `VisitBase._clean_our_participants`），
 * 两层都做是因为标签输入最容易留下空白项。
 */
export function TagInput({
  value,
  onChange,
  placeholder,
  id,
  invalid,
  disabled,
}: {
  value: string[];
  onChange: (value: string[]) => void;
  placeholder?: string;
  id?: string;
  invalid?: boolean;
  disabled?: boolean;
}) {
  const [draft, setDraft] = useState("");

  function addTags(raw: string) {
    // 中英文逗号、顿号、分号都当作分隔符 —— 中文输入法下打出顿号是常态
    const parts = raw
      .split(/[,，、;；]/)
      .map((item) => item.trim())
      .filter(Boolean);
    if (parts.length === 0) return;

    const next = [...value];
    for (const part of parts) {
      if (!next.includes(part)) next.push(part);
    }
    onChange(next);
    setDraft("");
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter") {
      event.preventDefault();
      addTags(draft);
      return;
    }
    if (event.key === "Backspace" && draft === "" && value.length > 0) {
      onChange(value.slice(0, -1));
      return;
    }
    if (event.key === "Escape" && draft) {
      setDraft("");
    }
  }

  return (
    <div
      className={cn(
        "flex min-h-8 w-full flex-wrap items-center gap-1 rounded-md border border-input bg-background px-1.5 py-1 shadow-xs transition-[color,box-shadow]",
        "focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/25",
        invalid ? "border-destructive ring-destructive/20" : "",
        disabled ? "cursor-not-allowed opacity-50" : "",
      )}
    >
      {value.map((tag) => (
        <span
          key={tag}
          className="inline-flex items-center gap-1 rounded-sm border border-primary/25 bg-secondary px-1.5 py-0.5 text-[12.5px] leading-none text-secondary-foreground"
        >
          {tag}
          {disabled ? null : (
            <button
              type="button"
              onClick={() => onChange(value.filter((item) => item !== tag))}
              className="rounded-sm opacity-60 transition-opacity hover:opacity-100"
              aria-label={`移除 ${tag}`}
            >
              <X className="size-3" />
            </button>
          )}
        </span>
      ))}

      <Input
        id={id}
        value={draft}
        onChange={(event) => {
          const next = event.target.value;
          // 直接粘贴「张三,李四」时立即切分，不必让用户再按一次回车
          if (/[,，、;；]/.test(next)) addTags(next);
          else setDraft(next);
        }}
        onKeyDown={handleKeyDown}
        onBlur={() => addTags(draft)}
        placeholder={value.length === 0 ? placeholder : ""}
        disabled={disabled}
        aria-invalid={invalid}
        className="h-6 min-w-[72px] flex-1 border-0 px-1 py-0 shadow-none focus-visible:ring-0"
      />
    </div>
  );
}
