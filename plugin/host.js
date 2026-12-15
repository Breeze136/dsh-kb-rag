// kb-rag — 动态半边已退役（2026-12-06）
//
// 这个文件曾经是 `cordis_define` 用的 host 函数体（独立实现，与 npm 包的
// `lib/index.js` 平行维护并长期漂移）。现在统一到单实现：npm 包的 `lib/index.js`
// （cordis 插件，`export { apply, inject, name }`），由 `cordis.patch.yml` 加载。
//
// 保留此文件只是让老配置不因缺文件报错：它不注册任何工具。
// 需要改宿主逻辑 → 改 `npm-package/lib/index.js`。
export {};
