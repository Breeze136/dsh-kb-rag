// agents/lib/materialize.mjs — 由 agents/<agent>/plugin/** 生成物化目录（自包含插件）。
//
// 为什么要有物化这一步（而不是让 Codex 直接指向仓库）：
//  1) 本机 Codex 0.160.1 实测：`codex plugin add` 会把插件整目录**拷到**
//     `~/.codex/plugins/cache/<market>/<plugin>/<version>/`，`.mcp.json` 里 `cwd:"."` 解析到那个
//     缓存目录。仓库里的相对路径到这层全断，所以插件必须**自带运行时**（mcp/ + kb_engine.py），
//     只留解释器 `{{PYTHON}}` 一个绝对路径（GUI 拉起 MCP 时 PATH 不可靠）。
//  2) 占位符替换必须**分类型**：`.mcp.json` 是 JSON 文本，直接塞 `C:\Python\python.exe` 会把
//     反斜杠当转义符写出非法 JSON。所以 JSON 文件走"解析 → 递归替换字符串 → 重新序列化"，
//     只有非 JSON 文本才做裸字符串替换。
//  3) 幂等靠"整目录重建"：先写 `.tmp-<pid>-<rand>`，校验通过后再把旧目录挪成 `.old-*`、新目录
//     rename 到位，最后删旧。中途失败时 staging 直接删掉，旧目录原地保留（不会留下半装的插件）。
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** 物化根里写一份安装清单，doctor/排错时能直接看出"这份是谁用什么解释器生成的"。 */
export const MANIFEST_NAME = ".kb-rag-install.json";

/** Node 下载器文件名（引擎按 <引擎目录>/scripts|tools|./<name> 找，见 kb_engine._node_doi_pdf_script）。 */
export const DOWNLOAD_SCRIPTS = ["doi_pdf.mjs", "doi_pdf_browser.mjs"];

const PLACEHOLDER_RE = /\{\{([A-Z0-9_]+)\}\}/g;
const SKIP_DIRS = new Set(["__pycache__", "node_modules", ".git", ".svn", ".venv", "venv"]);
/** 文件级跳过：dsh 运维工具每写一次文件就可能落一个 0 字节排他锁，绝不能进插件产物
 *  （PS 侧 Copy-Tree 早就跳过它，Node 侧之前会把 lock 一起物化）。 */
const SKIP_FILE_RE = /^\.dsh-ops-update-.*\.lock$/;
const TEXT_EXT = new Set([
  ".json", ".jsonc", ".md", ".markdown", ".txt", ".toml", ".yaml", ".yml",
  ".js", ".mjs", ".cjs", ".ts", ".svg", ".css", ".html", ".htm",
  ".sh", ".bash", ".ps1", ".cmd", ".bat", ".py", ".ini", ".cfg", "",
]);

/** 物化目录的平台路径（README §1）。`KB_RAG_AGENT_HOME` 只给测试/多实例用。 */
export function materializedRoot(agentId, env = process.env) {
  const override = env.KB_RAG_AGENT_HOME;
  const base = override
    ? path.resolve(override)
    : process.platform === "win32"
      ? path.join(env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local"), "kb-rag")
      : path.join(os.homedir(), ".local", "share", "kb-rag");
  return path.join(base, "agents", agentId, "marketplace");
}

function firstExisting(candidates) {
  for (const candidate of candidates) {
    try {
      if (fs.statSync(candidate).isFile()) return path.resolve(candidate);
    } catch { /* 继续下一个 */ }
  }
  return null;
}

/**
 * 运行时来源：mcp-server/ 目录 + kb_engine.py。
 * 顺序覆盖三种布局：npm 包（<pkg>/mcp-server）、仓库开发态（<repo>/mcp-server）、
 * 以及"直接在 npm-package/ 里跑"（<repo>/npm-package + 上一级仓库）。
 */
export function resolveRuntime(agentsDir, env = process.env) {
  const pkgRoot = path.dirname(agentsDir);
  const mcpCandidates = [
    path.join(pkgRoot, "mcp-server"),
    path.join(pkgRoot, "..", "mcp-server"),
    path.join(pkgRoot, "npm-package", "mcp-server"),
  ].map((p) => path.resolve(p));
  const engineCandidates = [
    path.join(pkgRoot, "kb_engine.py"),
    path.join(pkgRoot, "..", "kb_engine.py"),
    path.join(pkgRoot, "npm-package", "kb_engine.py"),
  ].map((p) => path.resolve(p));

  const mcpDir = mcpCandidates.find((dir) => {
    try {
      return fs.statSync(path.join(dir, "server.py")).isFile();
    } catch {
      return false;
    }
  }) || null;

  return {
    pkgRoot,
    mcpDir,
    engine: firstExisting(engineCandidates),
    mcpCandidates,
    engineCandidates,
    env: env.KB_RAG_MCP_DIR ? path.resolve(env.KB_RAG_MCP_DIR) : null,
  };
}

/**
 * 下载器来源：仓库开发态在 <repo>/tools/，npm 包里在 <pkg>/scripts/（prepack 从 tools/ 同步）。
 * 物化时拷进 <plugin>/scripts/，命中引擎的第一条候选路径 —— 插件因此仍然自包含。
 * 找不到就当"这台机器没有下载器"，由调用方给警告（kb_fetch 会退化成 Python urllib）。
 */
export function resolveDownloadScripts(agentsDir) {
  const pkgRoot = path.dirname(agentsDir);
  const roots = [pkgRoot, path.resolve(pkgRoot, ".."), path.join(pkgRoot, "npm-package")];
  const found = {};
  for (const name of DOWNLOAD_SCRIPTS) {
    for (const root of roots) {
      for (const sub of ["tools", "scripts"]) {
        const candidate = path.join(root, sub, name);
        try {
          if (fs.statSync(candidate).isFile()) {
            found[name] = candidate;
            break;
          }
        } catch { /* 继续找 */ }
      }
      if (found[name]) break;
    }
  }
  return found;
}

/**
 * SERVER_PY 解析顺序：环境变量 KB_RAG_SERVER_PY → 包内 <pkgRoot>/mcp-server/server.py →
 * 仓库内 <repo>/mcp-server/server.py。新契约里 .mcp.json 不再写绝对 SERVER_PY，
 * 但旧模板/排错仍需要这个值，所以保留。
 */
export function resolveServerPy(agentsDir, env = process.env) {
  const candidates = [];
  if (env.KB_RAG_SERVER_PY) {
    candidates.push({ path: path.resolve(env.KB_RAG_SERVER_PY), source: "env:KB_RAG_SERVER_PY" });
  }
  const runtime = resolveRuntime(agentsDir, env);
  for (const dir of runtime.mcpCandidates) {
    candidates.push({ path: path.join(dir, "server.py"), source: dir.includes("npm-package") ? "repo" : "package" });
  }
  const hit = candidates.find((c) => {
    try {
      return fs.statSync(c.path).isFile();
    } catch {
      return false;
    }
  });
  return {
    path: hit ? hit.path : null,
    source: hit ? hit.source : null,
    candidates: candidates.map((c) => ({ ...c, exists: (() => { try { return fs.statSync(c.path).isFile(); } catch { return false; } })() })),
  };
}

/** 读 JSON（失败返回 null，不抛）。 */
export function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8").replace(/^\uFEFF/, ""));
  } catch {
    return null;
  }
}

/** 插件名：优先 plugin.json 的 name，其次 selector 的 @ 前半段。
 *  插件清单位置因宿主而异（Codex: `.codex-plugin/plugin.json`；Claude Code: `.claude-plugin/plugin.json`），
 *  所以这里按文件名找，不硬编码目录名。 */
export function pluginNameOf(adapter, pluginSrc) {
  const rel = findNamed(pluginSrc, "plugin.json")[0];
  const meta = rel ? readJson(path.join(pluginSrc, rel)) : null;
  if (meta && typeof meta.name === "string" && meta.name.trim()) return meta.name.trim();
  const selector = adapter?.install?.plugin?.selector || "";
  if (selector.includes("@")) return selector.split("@")[0];
  return selector || "kb-rag";
}

/**
 * 在目录里按文件名找（浅层优先），返回相对路径列表。
 * 为什么不硬编码清单路径：Codex 用 `.codex-plugin/plugin.json` + `.agents/plugins/marketplace.json`，
 * Claude Code 用 `.claude-plugin/plugin.json` + `.claude-plugin/marketplace.json`；
 * 适配器只声明命令，产物布局靠各自的模板表达 —— 安装器跟着模板走，不跟着宿主走。
 */
export function findNamed(root, filename, maxDepth = 3) {
  const hits = [];
  const visit = (dir, depth, relBase) => {
    if (depth > maxDepth) return;
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const rel = relBase ? path.join(relBase, entry.name) : entry.name;
      if (entry.isDirectory()) {
        if (SKIP_DIRS.has(entry.name)) continue;
        visit(path.join(dir, entry.name), depth + 1, rel);
      } else if (entry.isFile() && entry.name === filename) {
        hits.push(rel);
      }
    }
  };
  visit(root, 0, "");
  return hits.sort((a, b) => a.split(/[\\/]/).length - b.split(/[\\/]/).length);
}

/** 认出模板里的两份清单（与宿主无关，只看文件名）。 */
export function detectManifests(pluginSrc, marketplaceSrc) {
  const pluginManifestRel = findNamed(pluginSrc, "plugin.json")[0] || null;
  const marketplaceManifestRel = findNamed(marketplaceSrc, "marketplace.json")[0] || null;
  return { pluginManifestRel, marketplaceManifestRel };
}

function rmrf(target) {
  try {
    fs.rmSync(target, { recursive: true, force: true, maxRetries: 3 });
  } catch { /* 尽力而为 */ }
}

function isTextFile(file) {
  const ext = path.extname(file).toLowerCase();
  if (!TEXT_EXT.has(ext)) return false;
  try {
    const fd = fs.openSync(file, "r");
    const buf = Buffer.alloc(4096);
    const read = fs.readSync(fd, buf, 0, buf.length, 0);
    fs.closeSync(fd);
    return !buf.subarray(0, read).includes(0);
  } catch {
    return false;
  }
}

/** 递归列出文件（相对路径）。 */
function walk(dir, base = dir, out = []) {
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return out;
  }
  for (const entry of entries) {
    if (entry.isDirectory()) {
      if (SKIP_DIRS.has(entry.name)) continue;
      walk(path.join(dir, entry.name), base, out);
    } else if (entry.isFile()) {
      if (SKIP_FILE_RE.test(entry.name)) continue;
      out.push(path.relative(base, path.join(dir, entry.name)));
    }
  }
  return out;
}

function copyTree(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  for (const rel of walk(src)) {
    const from = path.join(src, rel);
    const to = path.join(dest, rel);
    fs.mkdirSync(path.dirname(to), { recursive: true });
    fs.copyFileSync(from, to);
  }
}

function deepReplace(value, substitutions) {
  if (typeof value === "string") {
    return value.replace(PLACEHOLDER_RE, (match, key) => (
      Object.prototype.hasOwnProperty.call(substitutions, key) ? String(substitutions[key]) : match
    ));
  }
  if (Array.isArray(value)) return value.map((item) => deepReplace(item, substitutions));
  if (value && typeof value === "object") {
    const out = {};
    for (const [key, val] of Object.entries(value)) out[key] = deepReplace(val, substitutions);
    return out;
  }
  return value;
}

function countPlaceholders(text) {
  let count = 0;
  for (const _ of String(text).matchAll(PLACEHOLDER_RE)) count += 1; // eslint-disable-line no-unused-vars
  return count;
}

/** JSON 文件：结构化替换，保证反斜杠路径在 JSON 字符串里合法。 */
function replaceInJsonFile(file, substitutions) {
  const text = fs.readFileSync(file, "utf8");
  const total = countPlaceholders(text);
  if (!total) return 0;
  let data;
  try {
    data = JSON.parse(text.replace(/^\uFEFF/, ""));
  } catch {
    // 不是严格 JSON（带注释的 jsonc 等）：退回文本替换，别把文件写坏。
    const replaced = text.replace(PLACEHOLDER_RE, (match, key) => (
      Object.prototype.hasOwnProperty.call(substitutions, key) ? String(substitutions[key]) : match
    ));
    fs.writeFileSync(file, replaced, "utf8");
    return total;
  }
  const replaced = deepReplace(data, substitutions);
  fs.writeFileSync(file, `${JSON.stringify(replaced, null, 2)}\n`, "utf8");
  return total;
}

function replaceInTextFile(file, substitutions) {
  const text = fs.readFileSync(file, "utf8");
  const total = countPlaceholders(text);
  if (!total) return 0;
  const replaced = text.replace(PLACEHOLDER_RE, (match, key) => (
    Object.prototype.hasOwnProperty.call(substitutions, key) ? String(substitutions[key]) : match
  ));
  fs.writeFileSync(file, replaced, "utf8");
  return total;
}

/** 扫描残留占位符（物化后必须为空，否则插件会在运行期拿到字面量 "{{PYTHON}}"）。 */
export function scanResidualPlaceholders(dir) {
  const findings = [];
  for (const rel of walk(dir)) {
    const file = path.join(dir, rel);
    if (!isTextFile(file)) continue;
    const text = fs.readFileSync(file, "utf8");
    if (!PLACEHOLDER_RE.test(text)) continue;
    PLACEHOLDER_RE.lastIndex = 0;
    text.split(/\r?\n/).forEach((line, idx) => {
      const matches = line.match(PLACEHOLDER_RE);
      if (matches) findings.push({ file: rel, line: idx + 1, tokens: [...new Set(matches)] });
    });
  }
  return findings;
}

/** 物化产物完整性校验：缺哪件就直说，别等 Codex 抛一句看不懂的错。 */
/** 物化产物完整性校验：缺哪件就直说，别等宿主抛一句看不懂的错。
 *  manifests 来自 detectManifests（模板里实际的清单相对路径）；省略时按 Codex 布局兜底。 */
export function validateMaterializedDir(root, pluginName, manifests = {}) {
  const pluginBase = path.join("plugins", pluginName);
  const pluginManifestRel = manifests.pluginManifestRel || path.join(".codex-plugin", "plugin.json");
  const marketplaceManifestRel = manifests.marketplaceManifestRel || path.join(".agents", "plugins", "marketplace.json");
  const required = [
    [marketplaceManifestRel, "市场清单 marketplace.json"],
    [path.join(pluginBase, pluginManifestRel), "插件清单 plugin.json"],
    [path.join(pluginBase, ".mcp.json"), "MCP 配置 .mcp.json"],
    [path.join(pluginBase, "mcp", "server.py"), "MCP 入口 mcp/server.py"],
    [path.join(pluginBase, "mcp", "engine_client.py"), "引擎客户端 mcp/engine_client.py"],
    [path.join(pluginBase, "kb_engine.py"), "引擎 kb_engine.py"],
  ];
  const missing = [];
  for (const [rel, label] of required) {
    try {
      if (!fs.statSync(path.join(root, rel)).isFile()) missing.push({ rel, label });
    } catch {
      missing.push({ rel, label });
    }
  }
  return missing;
}

/** 可选产物（缺了不算装坏，但功能会退化）：目前只有 Node 下载器。
 *  单独一个函数是为了让 doctor 报"警告"而不是"失败"——1.7.0 之前装的插件没有它，
 *  但插件本身是能用的（kb_fetch 退化到 Python urllib）。 */
export function validateOptionalArtifacts(root, pluginName) {
  const pluginBase = path.join("plugins", pluginName);
  const missing = [];
  for (const name of DOWNLOAD_SCRIPTS) {
    const rel = path.join(pluginBase, "scripts", name);
    try {
      if (!fs.statSync(path.join(root, rel)).isFile()) missing.push({ rel, label: `下载器 ${name}` });
    } catch {
      missing.push({ rel, label: `下载器 ${name}` });
    }
  }
  return missing;
}

/** 运行期文件的注入清单：mcp-server 顶层所有 .py + requirements.txt（render_terminal.py 有就带）。 */
function runtimeFiles(runtime) {
  if (!runtime.mcpDir) return { files: [], problems: ["找不到 mcp-server 目录（server.py）"] };
  const files = [];
  for (const name of fs.readdirSync(runtime.mcpDir)) {
    const full = path.join(runtime.mcpDir, name);
    try {
      if (!fs.statSync(full).isFile()) continue;
    } catch {
      continue;
    }
    if (name.endsWith(".py") || name === "requirements.txt") files.push({ name, src: full });
  }
  const problems = [];
  for (const required of ["server.py", "engine_client.py", "availability.py"]) {
    if (!files.some((f) => f.name === required)) problems.push(`mcp-server 缺少 ${required}`);
  }
  return { files, problems };
}

/**
 * 计算物化计划（只读，不写任何文件）。
 * @param {{adapter:object, agentId:string, agentsDir:string, env?:object}} ctx
 */
export function planMaterialize(ctx) {
  const env = ctx.env || process.env;
  const agentsDir = ctx.agentsDir;
  const templateRoot = path.join(agentsDir, ctx.agentId);
  const pluginSrc = path.join(templateRoot, "plugin");
  const marketplaceSrc = path.join(templateRoot, "marketplace");
  const targetDir = materializedRoot(ctx.agentId, env);
  const pluginName = pluginNameOf(ctx.adapter, pluginSrc);
  const runtime = resolveRuntime(agentsDir, env);
  const downloadScripts = resolveDownloadScripts(agentsDir);
  const { files: mcpFiles, problems: mcpProblems } = runtimeFiles(runtime);
  const marketplaceName = ctx.adapter?.install?.marketplace?.name || "dsh-kb-rag";
  const manifests = detectManifests(pluginSrc, marketplaceSrc);

  const problems = [];
  if (!fs.existsSync(pluginSrc)) {
    problems.push(`缺少插件模板：${pluginSrc}（应由适配器目录提供 agents/${ctx.agentId}/plugin/**）`);
  } else if (!manifests.pluginManifestRel) {
    problems.push(`插件模板里找不到 plugin.json（Codex 在 .codex-plugin/、Claude Code 在 .claude-plugin/ 下）：${pluginSrc}`);
  }
  if (!fs.existsSync(marketplaceSrc)) {
    problems.push(`缺少市场模板：${marketplaceSrc}（应含 marketplace.json，如 .agents/plugins/marketplace.json 或 .claude-plugin/marketplace.json）`);
  } else if (!manifests.marketplaceManifestRel) {
    problems.push(`市场模板里找不到 marketplace.json：${marketplaceSrc}`);
  }
  problems.push(...mcpProblems);
  if (!runtime.engine) problems.push(`找不到 kb_engine.py（找过：${runtime.engineCandidates.join("、")}）`);

  const templateFiles = fs.existsSync(pluginSrc) ? walk(pluginSrc) : [];
  const marketplaceFiles = fs.existsSync(marketplaceSrc) ? walk(marketplaceSrc) : [];

  return {
    agentId: ctx.agentId,
    templateRoot,
    pluginSrc,
    marketplaceSrc,
    targetDir,
    pluginDir: path.join(targetDir, "plugins", pluginName),
    pluginName,
    marketplaceName,
    manifests,
    marketplaceJson: manifests.marketplaceManifestRel
      ? path.join(targetDir, manifests.marketplaceManifestRel)
      : path.join(targetDir, ".agents", "plugins", "marketplace.json"),
    runtime,
    downloadScripts,
    mcpFiles,
    templateFiles,
    marketplaceFiles,
    problems,
  };
}

function buildSubstitutions(ctx, plan) {
  const adapter = ctx.adapter || {};
  const ui = adapter.ui || {};
  const pythonPath = ctx.python?.executable || ctx.python?.resolvedPath || "";
  const serverPy = ctx.serverPy?.path || path.join(plan.runtime.mcpDir || "", "server.py");
  return {
    // 插件里唯一的绝对路径：解释器（Codex 拉起 MCP 时的 PATH 不可靠）
    PYTHON: pythonPath,
    SERVER_PY: serverPy,
    SERVER_DIR: serverPy ? path.dirname(serverPy) : "",
    FORMAT: ctx.format || ui.format || "terminal",
    KB_ROOT: ctx.kbRoot || "",
    MARKETPLACE_DIR: plan.targetDir,
    PLUGIN_NAME: plan.pluginName,
    MARKETPLACE_NAME: plan.marketplaceName,
    AGENT: adapter.id || ctx.agentId,
    AGENT_VERSION: String(adapter.version ?? 1),
    KB_MCP_WIDTH: String(ui.width ?? 100),
    KB_MCP_COLOR: ui.color === false ? "0" : "1",
    KB_MCP_APP: ctx.withApp ? "1" : "",
  };
}

/** 清掉上次崩溃留下的临时目录（只动本适配器目录下以 .tmp- 或 .old- 开头的目录）。 */
function cleanupStale(parent) {
  let entries = [];
  try {
    entries = fs.readdirSync(parent, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    if (!/^\.(tmp|old)-/.test(entry.name)) continue;
    rmrf(path.join(parent, entry.name));
  }
}

/** MCP App 默认关（--with-app 才写）：宿主能不能渲染 ui:// 卡片本机无法离线验证，
 *  默认把未验证的面塞给所有用户不划算；开的时候只多一个 env 键。
 *  withApp=true → 确保 env.KB_MCP_APP="1"；false → 确保这个键不存在。 */
/** 占位符被替换成空串时把 env 键删掉：`KB_RAG_ROOT: ""` 会让引擎/服务读到空路径，
 *  而"没有这个键"才是"用默认值"的正确表达。导出市场（export-marketplace.mjs 不传 kb_root）
 *  和 `--format ""` 这类边界都会走到这里。 */
function stripEmptyEnv(pluginDir) {
  const file = path.join(pluginDir, ".mcp.json");
  const data = readJson(file);
  if (!data || !data.mcpServers) return false;
  let changed = false;
  for (const server of Object.values(data.mcpServers)) {
    if (!server || typeof server.env !== "object" || server.env === null) continue;
    for (const [key, value] of Object.entries(server.env)) {
      if (value === "") {
        delete server.env[key];
        changed = true;
      }
    }
  }
  if (changed) fs.writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`, "utf8");
  return changed;
}

function applyAppFlag(pluginDir, withApp) {
  const file = path.join(pluginDir, ".mcp.json");
  const data = readJson(file);
  if (!data || !data.mcpServers) return false;
  let changed = false;
  for (const server of Object.values(data.mcpServers)) {
    if (!server || typeof server !== "object") continue;
    const env = server.env && typeof server.env === "object" ? server.env : null;
    if (withApp) {
      const target = env || (server.env = {});
      if (target.KB_MCP_APP !== "1") {
        target.KB_MCP_APP = "1";
        changed = true;
      }
    } else if (env && Object.prototype.hasOwnProperty.call(env, "KB_MCP_APP")) {
      delete env.KB_MCP_APP;
      changed = true;
    }
  }
  if (changed) fs.writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`, "utf8");
  return changed;
}

/**
 * 执行物化。dryRun=true 时只返回计划，不建目录、不写文件。
 * @returns {{ok:boolean, dryRun?:boolean, plan:object, targetDir?:string, pluginDir?:string,
 *            files?:number, replacements?:number, problems?:string[], error?:string}}
 */
export function materialize(ctx) {
  const plan = planMaterialize(ctx);
  if (plan.problems.length) return { ok: false, plan, problems: plan.problems };

  if (ctx.dryRun) {
    return {
      ok: true,
      dryRun: true,
      plan,
      targets: {
        targetDir: plan.targetDir,
        pluginDir: plan.pluginDir,
        marketplaceJson: plan.marketplaceJson,
      },
      planned: {
        templateFiles: plan.templateFiles.length,
        marketplaceFiles: plan.marketplaceFiles.length,
        runtimeFiles: plan.mcpFiles.map((f) => f.name),
        downloadScripts: Object.keys(plan.downloadScripts),
        engine: path.basename(plan.runtime.engine),
      },
    };
  }

  const parent = path.dirname(plan.targetDir);
  fs.mkdirSync(parent, { recursive: true });
  cleanupStale(parent);

  const stamp = `${process.pid}-${Date.now().toString(36)}`;
  const staging = path.join(parent, `.tmp-${stamp}`);
  const backup = path.join(parent, `.old-${stamp}`);
  let moved = false;

  try {
    fs.mkdirSync(staging, { recursive: true });
    copyTree(plan.marketplaceSrc, staging);
    copyTree(plan.pluginSrc, path.join(staging, "plugins", plan.pluginName));

    const mcpDest = path.join(staging, "plugins", plan.pluginName, "mcp");
    fs.mkdirSync(mcpDest, { recursive: true });
    for (const item of plan.mcpFiles) fs.copyFileSync(item.src, path.join(mcpDest, item.name));
    fs.copyFileSync(plan.runtime.engine, path.join(staging, "plugins", plan.pluginName, "kb_engine.py"));
    // 下载器进 <plugin>/scripts/：引擎只按引擎目录旁的 scripts|tools|./ 找，插件跑在
    // ~/.codex/plugins/cache/... 里，仓库的 tools/ 那时早就够不着了。
    const scriptNames = Object.keys(plan.downloadScripts || {});
    if (scriptNames.length) {
      const scriptsDest = path.join(staging, "plugins", plan.pluginName, "scripts");
      fs.mkdirSync(scriptsDest, { recursive: true });
      for (const name of scriptNames) fs.copyFileSync(plan.downloadScripts[name], path.join(scriptsDest, name));
    }

    // 占位符替换（JSON 走结构化替换，其余文本裸替换）
    const substitutions = buildSubstitutions(ctx, plan);
    let replacements = 0;
    for (const rel of walk(staging)) {
      const file = path.join(staging, rel);
      if (!isTextFile(file)) continue;
      const ext = path.extname(file).toLowerCase();
      replacements += ext === ".json" ? replaceInJsonFile(file, substitutions) : replaceInTextFile(file, substitutions);
    }

    // MCP App 默认关：不加 --with-app 就把 KB_MCP_APP 从 env 里抹除（模板里写了也不会生效）
    applyAppFlag(path.join(staging, "plugins", plan.pluginName), Boolean(ctx.withApp));
    // 空值的 env 键直接删掉（KB_RAG_ROOT="" 不是"默认值"，是空路径）
    stripEmptyEnv(path.join(staging, "plugins", plan.pluginName));

    fs.writeFileSync(path.join(staging, MANIFEST_NAME), `${JSON.stringify({
      agent: plan.agentId,
      adapterVersion: ctx.adapter?.version ?? 1,
      pluginName: plan.pluginName,
      marketplaceName: plan.marketplaceName,
      python: substitutions.PYTHON,
      format: substitutions.FORMAT,
      kbRoot: substitutions.KB_ROOT,
      generatedAt: new Date().toISOString(),
      generator: "dsh-kb-rag agents/install.mjs",
    }, null, 2)}\n`, "utf8");

    const residual = scanResidualPlaceholders(staging);
    if (residual.length) {
      const sample = residual.slice(0, 5).map((r) => `${r.file}:${r.line} ${r.tokens.join(",")}`).join("；");
      throw new Error(`物化后仍有占位符未替换：${sample}${residual.length > 5 ? `（共 ${residual.length} 处）` : ""}`);
    }

    const missing = validateMaterializedDir(staging, plan.pluginName, plan.manifests);
    if (missing.length) {
      throw new Error(`物化产物不完整：${missing.map((m) => `${m.label}（${m.rel}）`).join("、")}`);
    }

    // 原子替换：旧目录先让位，新目录 rename 到位，再删旧
    if (fs.existsSync(plan.targetDir)) {
      fs.renameSync(plan.targetDir, backup);
      moved = true;
    }
    fs.renameSync(staging, plan.targetDir);
    rmrf(backup);

    return {
      ok: true,
      plan,
      targetDir: plan.targetDir,
      pluginDir: plan.pluginDir,
      files: walk(plan.targetDir).length,
      runtimeFiles: plan.mcpFiles.map((f) => f.name),
      downloadScripts: Object.keys(plan.downloadScripts || {}),
      replacements,
      pluginName: plan.pluginName,
    };
  } catch (err) {
    rmrf(staging);
    // 旧目录已被挪走但新目录没就位：还原，别让用户落到"插件目录都没了"的状态
    if (moved && !fs.existsSync(plan.targetDir) && fs.existsSync(backup)) {
      try {
        fs.renameSync(backup, plan.targetDir);
      } catch { /* ignore */ }
    }
    return { ok: false, plan, error: err.message, problems: [err.message] };
  }
}

/** 校验已存在的物化目录（doctor 用；不重建）。 */
export function validateMaterialized(ctx) {
  const env = ctx.env || process.env;
  const pluginSrc = path.join(ctx.agentsDir, ctx.agentId, "plugin");
  const marketplaceSrc = path.join(ctx.agentsDir, ctx.agentId, "marketplace");
  const pluginName = ctx.pluginName || pluginNameOf(ctx.adapter, pluginSrc);
  const targetDir = materializedRoot(ctx.agentId, env);
  const exists = fs.existsSync(targetDir);
  // 清单相对路径从模板推（与宿主布局无关）；模板没了就按实际物化目录里能找到的来。
  const manifests = exists
    ? detectManifests(pluginSrc, marketplaceSrc)
    : { pluginManifestRel: null, marketplaceManifestRel: null };
  const missing = exists ? validateMaterializedDir(targetDir, pluginName, manifests) : [];
  const optionalMissing = exists ? validateOptionalArtifacts(targetDir, pluginName) : [];
  return {
    exists,
    targetDir,
    pluginDir: path.join(targetDir, "plugins", pluginName),
    pluginName,
    manifests,
    missing,
    optionalMissing,
    manifest: readJson(path.join(targetDir, MANIFEST_NAME)),
  };
}

export { walk, isTextFile, PLACEHOLDER_RE };
