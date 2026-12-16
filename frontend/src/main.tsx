// ---------------------------------------------------------------------------
// 运行时 polyfill —— 必须最先执行，任何业务代码之前
//
// 为什么需要它：`vite.config.ts` 的 `build.target` 只负责把「新语法」降级
// （class 静态块、私有字段/私有方法等），它不会、也无法为「运行时 API」补实现。
// 缺失的 API 不会导致解析失败，而是在**被调用的那一刻**抛 TypeError，让页面
// 在交互中途崩溃。下面这些方法在旧版 Safari/WebKit 上就是这种情况：
//   - Array.prototype.at         Safari 15.4+ / iOS 15.4+
//   - Array.prototype.toSorted   Safari 16.4+ / iOS 16.4+
//   - Array.prototype.toReversed Safari 16.4+ / iOS 16.4+
// 所以语法降级与运行时补齐是两件互补的事，不能只靠 build target。
//
// 位置说明：ES Module 的 import 会被提升到模块体之前执行，因此本块实际在
// react / react-dom 等依赖初始化之后运行；而它要保护的是业务页面代码（App 渲染
// 及其组件），业务代码一定在本块之后执行，满足「先于任何业务代码」的要求。
//
// 实现遵循 TC39 语义：`at` 支持负索引；`toSorted` / `toReversed` 返回新数组、
// 不修改原数组。每项都带 `typeof ... !== "function"` 守卫，天然幂等，重复加载无害。
// ---------------------------------------------------------------------------
{
  type ArrayPolyfills = {
    at?: (index: number) => unknown;
    toSorted?: (compareFn?: (a: unknown, b: unknown) => number) => unknown[];
    toReversed?: () => unknown[];
  };

  // 以独立接口引用 Array.prototype：ES2023 的 toSorted/toReversed 不在
  // tsconfig 的 lib(ES2022) 里，直接访问会报错，这里用可选成员声明规避。
  const arrayProto: ArrayPolyfills = Array.prototype;

  if (typeof arrayProto.at !== "function") {
    arrayProto.at = function at(this: unknown[], index: number): unknown {
      const length = this.length >>> 0;
      let i = Math.trunc(index) || 0;
      if (i < 0) i += length;
      if (i < 0 || i >= length) return undefined;
      return this[i];
    };
  }

  if (typeof arrayProto.toSorted !== "function") {
    arrayProto.toSorted = function toSorted(
      this: unknown[],
      compareFn?: (a: unknown, b: unknown) => number,
    ): unknown[] {
      // slice 先复制，再排序，保证不改动原数组
      return Array.prototype.slice.call(this).sort(compareFn);
    };
  }

  if (typeof arrayProto.toReversed !== "function") {
    arrayProto.toReversed = function toReversed(this: unknown[]): unknown[] {
      // slice 先复制，再反转，保证不改动原数组
      return Array.prototype.slice.call(this).reverse();
    };
  }
}

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";

import App from "./App";
import { APP_NAME } from "./config";
import "./index.css";

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // 局域网内接口很快，失败一次重试就够；多试只会让"服务没起来"的提示迟到
      retry: 1,
      // 客户经理习惯在表单与 Excel 之间来回切窗口，
      // 每次切回来就刷新会打断正在填的内容
      refetchOnWindowFocus: false,
      staleTime: 30_000,
    },
    mutations: { retry: 0 },
  },
});

const container = document.getElementById("root");
if (!container) throw new Error("未找到 #root 挂载点，请检查 index.html");

// 页面标题按构建期注入的展示名设定。index.html 里保留了静态 <title> 作为
// JS 未执行时的兜底，此处以 APP_NAME 为准（两者在未注入时值相同）。
document.title = APP_NAME;

createRoot(container).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
