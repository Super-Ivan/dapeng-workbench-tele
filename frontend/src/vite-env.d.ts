/// <reference types="vite/client" />

/**
 * Vite 客户端类型。
 *
 * 提供 `*.css` / `*.svg` 等资源模块的声明，以及 `import.meta.env` 的类型。
 * TypeScript 7 起对"副作用导入"（`import "./index.css"`）也要求有类型声明，
 * 缺了这份文件会直接报 TS2882 构建失败。
 */
