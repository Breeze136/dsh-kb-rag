#!/usr/bin/env node
// tools/sync-skills.mjs — skill 真源同步：docs/skills/ → 2 个宿主 + npm 包副本 + DSH 会话级。
//
// 为什么需要：`docs/skills/` 是唯一真源，但同一份内容有 4 个落点（2 个宿主 + npm 包副本 + DSH 会话级）。
// 以前全靠手 `cp`，改一处忘一处就会让不同宿主看到不同规则（提示层有 sync-host-guidance --check 兜着，
// skill 这层一直是裸的）。本脚本负责物化，`--check` 供测试/CI 查漂移。
//
// 真源支持两种形态：
//   docs/skills/<name>.md              单文件 skill（14 份常规技能）
//   docs/skills/<name>/SKILL.md        目录型 skill（多文件、带 scripts/ 与 references/）
// 目录型 skill 会整棵树复制到各落点；`--check` 递归比对。
//
// 作用域写在真源的 front-matter 里，而不是写死在脚本里：
//   hosts: none            → 不进任何宿主包（维护者流程，如 kb-release；kb-paper 也是 DSH-only）
//   hosts: codex,claude-code → 只进指定宿主（默认两家都进）
//   dsh: true              → 同时写 <DSH_HOME>/skills（DSH 会话级技能目录；目录型写 <name>/）
//
// 用法:
//   node tools/sync-skills.mjs                  # 按 front-matter 物化（含 dsh:true 的会话级副本）
//   node tools/sync-skills.mjs --check          # 只检查，漂移则退出码 1
//   node tools/sync-skills.mjs --repo-only      # 忽略 DSH 目录（测试用，不依赖本机 ~/.dsh）
//   node tools/sync-skills.mjs --host codex     # 临时只处理指定宿主
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.dirname(HERE);
const SRC_DIR = path.join(REPO, "docs", "skills");
const ALL_HOSTS = ["codex", "claude-code"];
const NL = String.fromCharCode(10);
const SKIP_RE = /(^|[\\/])(__pycache__|\.git|node_modules)([\\/]|$)|\.pyc$|\.lock$|\.DS_Store$/;

const argv = process.argv.slice(2);
const checkOnly = argv.includes("--check");
const repoOnly = argv.includes("--repo-only");
const hostArg = (() => {
  const i = argv.indexOf("--host");
  return i >= 0 && argv[i + 1] ? argv[i + 1].split(",").map((s) => s.trim()).filter(Boolean) : null;
})();

function readFileOrNull(p) {
  try { return fs.readFileSync(p, "utf8"); } catch (e) { return null; }
}

function frontMatter(body) {
  const m = /^---\r?\n([\s\S]*?)\r?\n---/.exec(body || "");
  const out = {};
  if (!m) return out;
  const lines = String(m[1]).split(/\r?\n/);
  for (let i = 0; i < lines.length; i += 1) {
    const kv = /^([A-Za-z_][\w-]*)\s*:\s*(.*)$/.exec(lines[i].trim());
    if (!kv) continue;
    let value = kv[2].trim();
    // YAML 块标量（description: >- / |）：收集后续缩进行；kb-paper 用多行 description。
    if (/^[>|][+-]?$/.test(value)) {
      const block = [];
      for (let j = i + 1; j < lines.length; j += 1) {
        if (!/^\s+\S/.test(lines[j])) break;
        block.push(lines[j].trim());
        i = j;
      }
      value = block.join(value.startsWith("|") ? "\n" : " ");
    }
    out[kv[1]] = value;
  }
  return out;
}

function hostsOf(fm) {
  if (Object.prototype.hasOwnProperty.call(fm, "hosts")) {
    const raw = String(fm.hosts || "").trim();
    if (raw === "" || raw.toLowerCase() === "none") return [];
    return raw.split(",").map((s) => s.trim()).filter((h) => ALL_HOSTS.includes(h));
  }
  return ALL_HOSTS.slice();
}

function dshSkillsDir() {
  const home = process.env.DSH_HOME || path.join(os.homedir(), ".dsh");
  return path.join(home, "skills");
}

function walk(dir, base = dir) {
  const out = [];
  for (const name of fs.readdirSync(dir).sort()) {
    const p = path.join(dir, name);
    const st = fs.statSync(p);
    if (st.isDirectory()) out.push(...walk(p, base));
    else if (st.isFile() && !SKIP_RE.test(path.relative(base, p))) out.push(p);
  }
  return out;
}

function treeFiles(dir) {
  return walk(dir).map((abs) => ({ rel: path.relative(dir, abs), body: fs.readFileSync(abs, "utf8") }));
}

function entries() {
  if (!fs.existsSync(SRC_DIR)) {
    console.error("[sync-skills] 缺少真源目录:", SRC_DIR);
    process.exit(2);
  }
  const out = [];
  for (const name of fs.readdirSync(SRC_DIR).sort()) {
    const p = path.join(SRC_DIR, name);
    const st = fs.statSync(p);
    if (st.isFile() && name.endsWith(".md")) {
      const body = fs.readFileSync(p, "utf8");
      out.push({ name: name.slice(0, -3), kind: "flat", body, fm: frontMatter(body) });
    } else if (st.isDirectory() && fs.existsSync(path.join(p, "SKILL.md"))) {
      out.push({ name, kind: "dir", srcDir: p, fm: frontMatter(fs.readFileSync(path.join(p, "SKILL.md"), "utf8")) });
    }
  }
  return out;
}

const ALL = entries();

function buildPlan() {
  const items = [];
  for (const e of ALL) {
    const hosts = hostArg ? hostsOf(e.fm).filter((h) => hostArg.includes(h)) : hostsOf(e.fm);
    for (const host of hosts) {
      const base = path.join(REPO, "agents", host, "plugin", "skills", e.name);
      items.push(e.kind === "flat"
        ? { kind: "file", name: e.name, host, dst: path.join(base, "SKILL.md"), body: e.body }
        : { kind: "tree", name: e.name, host, dst: base, files: treeFiles(e.srcDir) });
    }
    if (String(e.fm.dsh || "").toLowerCase() === "true" && !repoOnly && !hostArg) {
      const base = path.join(dshSkillsDir(), e.name);
      items.push(e.kind === "flat"
        ? { kind: "file", name: e.name, host: "dsh", dst: path.join(dshSkillsDir(), e.name + ".md"), body: e.body }
        : { kind: "tree", name: e.name, host: "dsh", dst: base, files: treeFiles(e.srcDir) });
    }
    if (!hostArg) {
      const base = path.join(REPO, "npm-package", "skills", e.kind === "flat" ? e.name + ".md" : e.name);
      items.push(e.kind === "flat"
        ? { kind: "file", name: e.name, host: "npm", dst: base, body: e.body }
        : { kind: "tree", name: e.name, host: "npm", dst: base, files: treeFiles(e.srcDir) });
    }
  }
  return items;
}

// hosts: none 的 skill 若在宿主包里还留着旧副本，必须清掉（作用域收窄后最容易忘的一步）。
function staleItems() {
  const out = [];
  if (hostArg) return out;
  const keep = new Set(ALL.map((e) => e.name));
  for (const e of ALL) {
    const hosts = hostsOf(e.fm);
    for (const host of ALL_HOSTS) {
      if (hosts.includes(host)) continue;
      const dst = path.join(REPO, "agents", host, "plugin", "skills", e.name);
      if (fs.existsSync(dst)) out.push({ name: e.name, host, dst, kind: "dir" });
    }
  }
  for (const host of ALL_HOSTS) {
    const dir = path.join(REPO, "agents", host, "plugin", "skills");
    if (!fs.existsSync(dir)) continue;
    for (const name of fs.readdirSync(dir)) {
      if (keep.has(name)) continue;
      const dst = path.join(dir, name);
      if (fs.existsSync(path.join(dst, "SKILL.md"))) out.push({ name, host, dst, kind: "dir" });
    }
  }
  return out;
}

function staleNpmSkills() {
  const out = [];
  const dir = path.join(REPO, "npm-package", "skills");
  if (!fs.existsSync(dir)) return out;
  const keep = new Set(ALL.map((e) => e.name).concat(["00-index"]));
  for (const f of fs.readdirSync(dir)) {
    const p = path.join(dir, f);
    const st = fs.statSync(p);
    if (st.isDirectory() && !keep.has(f)) {
      if (fs.existsSync(path.join(p, "SKILL.md"))) out.push({ name: f, host: "npm", dst: p, kind: "dir" });
    } else if (st.isFile() && f.endsWith(".md") && !keep.has(f.replace(/\.md$/, ""))) {
      out.push({ name: f, host: "npm", dst: p, kind: "file" });
    }
  }
  return out;
}

function buildIndexBody() {
  const rows = [];
  for (const e of ALL) {
    const desc = String(e.fm.description || "").replace(/\s+/g, " ").replace(/\|/g, "／");
    const brief = desc.length > 90 ? desc.slice(0, 90) + "…" : desc;
    rows.push("| `" + e.name + "` | " + brief + " |");
  }
  return [
    "---",
    "name: 00-index",
    "description: 技能索引（随 kb-rag 一起安装）。任何任务开始前先扫这张表：命中左列名字就 skill(<名字>) 载入它，再动手。",
    "---",
    "",
    "# 技能索引（先扫表，再动手）",
    "",
    "**规则**：任务开始前扫这张表；命中就 `skill(<名字>)` 载入，不要凭记忆复述里面的规则。",
    "这张表由 `tools/sync-skills.mjs` 从 `docs/skills/` 的 front-matter 生成——不要手改。",
    "",
    "| skill | 什么时候读它 |",
    "|---|---|",
  ].concat(rows).concat([""]).join(NL);
}

const items = buildPlan();
items.push({ kind: "file", name: "00-index", host: "npm", dst: path.join(REPO, "npm-package", "skills", "00-index.md"), body: buildIndexBody() });

const drift = [];
let written = 0;

function treeDrift(item) {
  let missing = 0;
  let changed = 0;
  for (const f of item.files) {
    const dst = path.join(item.dst, f.rel);
    const cur = readFileOrNull(dst);
    if (cur === null) missing += 1;
    else if (cur !== f.body) changed += 1;
  }
  return { missing, changed, total: item.files.length };
}

for (const it of items) {
  if (it.kind === "file") {
    const cur = readFileOrNull(it.dst);
    if (cur === it.body) continue;
    drift.push({ name: it.name, host: it.host, missing: cur === null });
    if (checkOnly) continue;
    fs.mkdirSync(path.dirname(it.dst), { recursive: true });
    fs.writeFileSync(it.dst, it.body);
    written += 1;
  } else {
    const d = treeDrift(it);
    if (d.missing === 0 && d.changed === 0) continue;
    drift.push({ name: it.name, host: it.host, missing: d.missing === d.total, detail: d });
    if (checkOnly) continue;
    for (const f of it.files) {
      const dst = path.join(it.dst, f.rel);
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.writeFileSync(dst, f.body);
    }
    written += 1;
  }
}

const stale = staleItems().concat(staleNpmSkills());
if (!checkOnly) {
  for (const s of stale) {
    fs.rmSync(s.dst, { recursive: s.kind === "dir", force: true });
    written += 1;
  }
}

if (checkOnly) {
  if (drift.length === 0 && stale.length === 0) {
    console.log("[sync-skills] 一致（" + items.length + " 个落点）");
    process.exit(0);
  }
  if (drift.length > 0) {
    console.error("[sync-skills] 漂移 " + drift.length + " 处（真源：docs/skills/）：");
    for (const d of drift) {
      let how = d.missing ? "缺失" : "内容不同";
      if (d.detail) how += "（" + d.detail.missing + " 缺失 / " + d.detail.changed + " 不同）";
      console.error("  " + d.name.padEnd(26) + d.host.padEnd(13) + how);
    }
  }
  for (const s of stale) {
    console.error("[sync-skills] 多余副本：" + s.name.padEnd(26) + s.host + "（front-matter 已不含该宿主 / 真源已删）");
  }
  console.error("修复：node tools/sync-skills.mjs");
  process.exit(1);
}

console.log("[sync-skills] 落点 " + items.length + " 个，写入 " + written + " 个"
            + (written === 0 ? "（已是最新）" : ""));
