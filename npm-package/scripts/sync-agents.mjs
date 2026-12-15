#!/usr/bin/env node
// npm-package/scripts/sync-agents.mjs — 发布前把仓库的 agents/ 与 mcp-server/ 同步进 npm 包。
//
// 为什么要同步（而不是软链或 "files": ["../agents"]）：
//  1) npm 打包只收包目录内（npm-package/）的文件，`../agents` 永远不会进 tarball；
//  2) 安装器与 MCP 运行时必须与包同源同版本，复制一份是唯一在 npm 规则内成立的做法；
//  3) 物化（agents/lib/materialize.mjs）在 npm 包里的路径是 `<pkg>/agents` + `<pkg>/mcp-server`
//     + `<pkg>/kb_engine.py`，与仓库开发态一致，所以代码里不需要"两套路径分支"。
//
// 幂等：每次都先删目标目录再整体复制，避免删文件后 tarball 里残留旧模块。
//
// 用法：
//   node scripts/sync-agents.mjs           # 真同步（package.json 的 prepack 会在 npm pack/publish 前自动跑）
//   node scripts/sync-agents.mjs --check   # 只比对、**一个字节都不写**；有漂移列明细并 exit 1
//
// 为什么要有 --check（发布前评审）：prepack 只能在 pack 时触发，平时没人跑；发版前想确认
// 「包内副本 == 仓库源」以前只能真跑（会改工作树，混进 diff 里分不清是手改还是同步产物）。
// --check 把这件事变成只读探针：CI / 发版前跑一次，漂移即非零退出。
import fs from "node:fs";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PKG_ROOT = path.dirname(HERE); // npm-package/
const REPO_ROOT = path.dirname(PKG_ROOT); // 仓库根
const CHECK_MODE = process.argv.slice(2).includes("--check");

/** 同步时跳过的目录/文件：缓存与临时产物绝不能进 tarball。 */
const SKIP_DIRS = new Set(["__pycache__", "node_modules", ".git", ".svn", ".venv", "venv", ".tmp"]);
const SKIP_FILE_RE = /(^\.dsh-ops-update-.*\.lock$|\.pyc$|\.pyo$|\.DS_Store$|~$)/;

/** 逐目录同步的两大块（源路径 == 包内路径，整体替换）。 */
const DIR_SYNC = ["agents", "mcp-server", "scripts/lib"];

/** 逐文件同步：`[仓库源, 包内目标]`。目标路径与源不同时（tools/ → scripts/）必须显式写出。 */
const FILE_SYNC = [
  ["requirements.txt", "requirements.txt"],
  // kb-paper 论文流水线的**可选**依赖清单（PyYAML + python-docx）：默认不装，
  // 但必须随包分发，否则 -WithPaper / --with-paper 没有东西可 pip -r。
  ["requirements-paper.txt", "requirements-paper.txt"],
  ["install.cmd", "install.cmd"],
  ["install-codex.cmd", "install-codex.cmd"],
  ["scripts/install-codex.ps1", "scripts/install-codex.ps1"],
  ["scripts/install.ps1", "scripts/install.ps1"],
  ["scripts/install.sh", "scripts/install.sh"],
  ["scripts/mcp_smoke.py", "scripts/mcp_smoke.py"],
  // 发布前评审：这两个是随包诊断脚本（install-codex.ps1 的浏览器兜底会调
  // scripts/doi_pdf_browser.mjs），以前只靠手工 cp，prepack 不覆盖 → 仓库改了、包里没改。
  ["tools/doi_pdf.mjs", "scripts/doi_pdf.mjs"],
  ["tools/doi_pdf_browser.mjs", "scripts/doi_pdf_browser.mjs"],
  // 下载策略器：两个下载器都 import 它，漏同步会让包里直接 import 失败。
  ["tools/fetch_policy.mjs", "scripts/fetch_policy.mjs"],
  ["tools/download_events.mjs", "scripts/download_events.mjs"],
  // 人工兜底：用持久 profile 打开真实浏览器窗口（用户手动过验证/登录）。
  ["tools/open_kb_profile.mjs", "scripts/open_kb_profile.mjs"],
];

function skipEntry(src) {
  return SKIP_FILE_RE.test(path.basename(src));
}

function copyDir(src, dest, stats) {
  fs.mkdirSync(dest, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const from = path.join(src, entry.name);
    const to = path.join(dest, entry.name);
    if (entry.isDirectory()) {
      if (SKIP_DIRS.has(entry.name)) continue;
      copyDir(from, to, stats);
    } else if (entry.isFile()) {
      if (skipEntry(from)) {
        stats.skipped += 1;
        continue;
      }
      fs.copyFileSync(from, to);
      stats.files += 1;
      stats.bytes += fs.statSync(to).size;
    }
  }
}

function syncOne(relName, stats) {
  const src = path.join(REPO_ROOT, relName);
  const dest = path.join(PKG_ROOT, relName);
  if (!fs.existsSync(src)) {
    throw new Error(`找不到要同步的目录：${src}（本脚本只在仓库内运行；npm 包使用者不需要它）`);
  }
  fs.rmSync(dest, { recursive: true, force: true });
  copyDir(src, dest, stats);
  return { src, dest };
}

// ---------------------------------------------------------------- --check（只读）

/** 列出 root 下所有"会被同步"的相对文件（统一用 `/` 分隔；跳过缓存/锁文件）。 */
function walkFiles(root, stats) {
  const out = new Set();
  const walk = (dir, prefix) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        if (SKIP_DIRS.has(entry.name)) continue;
        walk(path.join(dir, entry.name), rel);
      } else if (entry.isFile()) {
        if (skipEntry(entry.name)) { stats.skipped += 1; continue; }
        out.add(rel);
      }
    }
  };
  walk(root, "");
  return out;
}

function sameFile(a, b) {
  return fs.readFileSync(a).equals(fs.readFileSync(b));
}

function compareFile(relSrc, relDest, drift, stats) {
  const src = path.join(REPO_ROOT, relSrc);
  const dest = path.join(PKG_ROOT, relDest);
  if (!fs.existsSync(src)) { drift.push(`${relDest}: 仓库源缺失（${relSrc}）`); return; }
  if (!fs.existsSync(dest)) { drift.push(`${relDest}: 包内缺失`); return; }
  stats.files += 1;
  if (!sameFile(src, dest)) drift.push(`${relDest}: 内容与 ${relSrc} 不一致`);
}

function compareDir(relName, drift, stats) {
  const src = path.join(REPO_ROOT, relName);
  const dest = path.join(PKG_ROOT, relName);
  if (!fs.existsSync(src)) { drift.push(`${relName}/: 仓库源缺失`); return; }
  if (!fs.existsSync(dest)) { drift.push(`${relName}/: 包内缺失（prepack 没跑？）`); return; }
  const srcFiles = walkFiles(src, stats);
  const destFiles = walkFiles(dest, { skipped: 0 });
  for (const rel of srcFiles) {
    const sf = path.join(src, rel);
    const df = path.join(dest, rel);
    if (!fs.existsSync(df)) { drift.push(`${relName}/${rel}: 包内缺失`); continue; }
    if (!fs.statSync(df).isFile()) { drift.push(`${relName}/${rel}: 包内不是普通文件`); continue; }
    stats.files += 1;
    if (!sameFile(sf, df)) drift.push(`${relName}/${rel}: 内容不一致`);
  }
  for (const rel of destFiles) {
    if (!srcFiles.has(rel)) drift.push(`${relName}/${rel}: 包内多余（仓库已删除？）`);
  }
}

function runCheck() {
  if (!fs.existsSync(path.join(REPO_ROOT, "agents", "install.mjs"))) {
    process.stderr.write(`✗ 仓库结构不对：${path.join(REPO_ROOT, "agents", "install.mjs")} 不存在\n`);
    process.exitCode = 1;
    return;
  }
  const drift = [];
  const stats = { files: 0, skipped: 0 };
  for (const relName of DIR_SYNC) compareDir(relName, drift, stats);
  compareFile("kb_engine.py", "kb_engine.py", drift, stats);
  for (const [relSrc, relDest] of FILE_SYNC) compareFile(relSrc, relDest, drift, stats);
  if (drift.length) {
    process.stderr.write(
      `✗ sync-agents --check: ${drift.length} 处漂移（只读，未写任何文件；`
      + `真同步：node npm-package/scripts/sync-agents.mjs，或 npm pack 触发 prepack）\n`,
    );
    for (const line of drift) process.stderr.write(`  - ${line}\n`);
    process.exitCode = 1;
    return;
  }
  process.stderr.write(
    `✓ sync-agents --check: ${stats.files} 个文件全部一致（只读，未写任何文件）`
    + `${stats.skipped ? ` · 跳过 ${stats.skipped}（缓存/锁文件）` : ""}\n`,
  );
}

// ---------------------------------------------------------------- 真同步

function runSync() {
  if (!fs.existsSync(path.join(REPO_ROOT, "agents", "install.mjs"))) {
    process.stderr.write(`✗ 仓库结构不对：${path.join(REPO_ROOT, "agents", "install.mjs")} 不存在\n`);
    process.exitCode = 1;
    return;
  }
  const stats = { files: 0, bytes: 0, skipped: 0 };
  const synced = [];
  for (const relName of DIR_SYNC) {
    if (!fs.existsSync(path.join(REPO_ROOT, relName))) continue;
    synced.push(syncOne(relName, stats));
  }
  const kb = path.join(REPO_ROOT, "kb_engine.py");
  if (fs.existsSync(kb)) {
    fs.copyFileSync(kb, path.join(PKG_ROOT, "kb_engine.py"));
    stats.files += 1;
    stats.bytes += fs.statSync(kb).size;
    synced.push({ src: kb, dest: path.join(PKG_ROOT, "kb_engine.py") });
  }
  // 一键安装入口与它的依赖：npm 包里的 .cmd 用 %~dp0scripts\ 找 PowerShell 脚本，
  // 所以 .cmd 必须落在包根、.ps1/.py/.mjs 必须落在包内 scripts/。漏同步的后果不是报错而是
  // "双击后找不到脚本"（用户看到一闪而过的窗口），因此跟 agents/ 一样在 prepack 里强制同步。
  // FILE_SYNC 是唯一清单：以后往 scripts/ 加随包文件时改那一处即可（--check 也用它）。
  for (const [relSrc, relDest] of FILE_SYNC) {
    const src = path.join(REPO_ROOT, relSrc);
    if (!fs.existsSync(src)) continue;
    const dest = path.join(PKG_ROOT, relDest);
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.copyFileSync(src, dest);
    stats.files += 1;
    stats.bytes += fs.statSync(dest).size;
    synced.push({ src, dest });
  }
  // 写 stderr：prepack 跑在 npm 内部，stdout 会被 `npm pack --json` / `publish --json`
  // 当作命令输出解析，插一行人类摘要会让 JSON.parse 直接抛。
  process.stderr.write(
    `✓ sync-agents: ${synced.length} 项 · ${stats.files} 个文件 · ${(stats.bytes / 1024).toFixed(1)} KB`
    + `${stats.skipped ? ` · 跳过 ${stats.skipped}（缓存/锁文件）` : ""}\n`,
  );
  for (const item of synced) process.stderr.write(`  ${item.src} → ${item.dest}\n`);
}

if (CHECK_MODE) runCheck();
else runSync();
