import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/**
 * 前端构建配置。
 *
 * 两个关键决定（都和 ADR-002「单容器单端口」对齐）：
 *
 * 1. `build.outDir` 直接指向 `backend/static` —— 那是后端 `STATIC_DIR` 常量声明的
 *    「前端构建产物注入点」。这样本地 `npm run build` 之后后端立刻能单端口托管，
 *    不需要额外的复制步骤，也少一个容易忘记执行的环节。
 *
 * 2. `server.proxy` 把 `/api` 转发到后端 —— 开发时浏览器只看到 localhost:5173，
 *    于是 dev 与生产**同为同源**。这是纯 Cookie 认证能在开发环境正常工作的前提：
 *    后端 Set-Cookie 由代理原样回传，浏览器按同域存下，后续请求自动携带。
 *    若不代理而直连 8000，就要处理跨域 Cookie，凭空多一堆配置。
 *
 * 代理目标可通过 `VITE_PROXY_TARGET` 覆盖：容器编排里后端不是 `127.0.0.1`
 * 而是服务名（`http://api:8000`），写死会让 compose 环境连不上。
 */
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    port: 5173,
    // 容器内需要监听 0.0.0.0，否则宿主机访问不到
    host: true,
    proxy: {
      "/api": {
        target: process.env.VITE_PROXY_TARGET ?? "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    // 产物在项目根之外，必须显式声明才会清空旧产物
    outDir: "../backend/static",
    emptyOutDir: true,
    sourcemap: false,
    // 面向旧版 iPhone / WebKit 的语法降级目标。
    //
    // 为什么不设会出问题：Vite 8 的默认 target 是 `baseline-widely-available`
    // （chrome111 / edge111 / firefox114 / safari16.4 / ios16.4）。依赖
    // `@radix-ui/react-collection`（经 dropdown-menu 引入）里用了 **class 静态块
    // `static { ... }`**，那是 ES2022 语法，Safari 16.4 才支持；iOS < 16.4 的
    // WebKit 解析到该语法直接 SyntaxError，整个 bundle 不执行，纯 CSR 的
    // `<div id="root">` 就永久空白。语法错误无法用 polyfill 补救，只能在构建期降级。
    //
    // 取值理由：`es2019` 是能覆盖静态块、私有字段/私有方法等新语法的保守下限；
    // 再叠加 `safari13` / `ios13`，把 Safari 专属语法差异也一并处理，覆盖到
    // iOS 13 一代设备（2015 年前后的机型仍在服役）。更激进的 `safari12` 只多覆盖
    // iOS 12 的极老设备，收益有限而产物会更大，故不采用。
    //
    // 注意：这里必须用 `build.target`，不要用 `esbuild.target` / `esbuild.*`
    // ——Vite 8 已废弃 esbuild 相关选项，写了会被忽略。
    target: ["es2019", "safari13", "ios13"],
  },
});
