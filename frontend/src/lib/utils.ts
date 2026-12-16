import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** 合并 Tailwind 类名：clsx 处理条件，twMerge 消解冲突（如 px-2 与 px-4 同时出现时保留后者）。 */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}
