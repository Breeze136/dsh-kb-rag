#!/usr/bin/env node
// agents/print-mcp-config.mjs — 给「只有 MCP、没有插件体系」的宿主打印可直接粘贴的配置。
//
// 为什么单独一个脚本：Codex / Claude Code 有插件市场，我们走 `install.mjs` 一条命令；
// 但 Cherry Studio、ChatWise、LM Studio、Jan、Windsurf、Trae、Qoder、Cline…这类宿主
// 只吃一份 mcpServers JSON（或 GUI 里粘贴一段），没有"装"这个概念。
// 硬塞一个 adapter 反而不如直接把配置打出来——用户复制粘贴 5 秒搞定。
//
// 关键点：这些宿主多半按自己的 cwd 起进程，所以这里一律给**绝对路径**
// （解释器、mcp-server/server.py、KB_RAG_ROOT），不做相对路径假设。
//
// 用法：
//   node agents/print-mcp-config.mjs                       # 通用（markdown 渲染）
//   node agents/print-mcp-config.mjs --format terminal      # 给 TUI 类宿主
//   node agents/print-mcp-config.mjs --agent codex --with-app
//   node agents/print-mcp-config.mjs --json                # 只要 JSON 片段
//   node agents/print-mcp-config.mjs --write ~/.config/example-host/mcp.json   # 合并写入（不覆盖已有键）
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

import { detectPython } from "./lib/detect.mjs";
import { loadAdapter, resolvePaths } from "./lib/adapter.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const AGENTS_DIR = HERE;
const SERVER_NAME = "kb-rag";

const USAGE = `kb-rag · 打印任意 MCP 宿主的配置片段

用法:
  node agents/print-mcp-config.mjs [选项]

选项:
  --agent <id>     参考某个适配器的默认值（codex / claude-code；可选，纯 MCP 宿主不需要）
  --format <fmt>   auto | markdown | terminal | json（默认 markdown：纯文本宿主最稳）
  --kb-root <dir>  知识库目录（默认 \$KB_RAG_ROOT 或 ~/.kb-rag）
  --python <path>  指定解释器（默认探测 3.9+）
  --with-app       注入 KB_MCP_APP=1（宿主支持 MCP Apps 时才有意义）
  --write <file>   合并写入该 JSON 文件（保留已有 mcpServers 项；同名的会被替换）
  --json           只输出 {"mcpServers":{...}} 片段
  -h, --help       帮助

常见落地位置（以宿主文档为准）:
  · Claude Desktop    %APPDATA%\\Claude\\claude_desktop_config.json
  · Windsurf          ~/.codeium/windsurf/mcp_config.json
  · Cherry Studio / ChatWise / LM Studio / Jan / Trae / Qoder / Cline
                      一般为 GUI 里「添加 MCP 服务器 → stdio → 粘贴命令/JSON」，或用项目的 mcp.json
`;

function takeValue(argv, i, flag) {
  const v = argv[i + 1];
  if (!v || v.startsWith("--")) throw new Error(`${flag} 需要一个值`);
  return v;
}

function parseArgs(argv) {
  const options = { agentId: "", format: "", kbRoot: "", python: "", withApp: false, write: "", json: false, help: false };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    switch (arg) {
      case "--agent": options.agentId = takeValue(argv, i, arg); i += 1; break;
      case "--format": options.format = takeValue(argv, i, arg); i += 1; break;
      case "--kb-root": options.kbRoot = takeValue(argv, i, arg); i += 1; break;
      case "--python": options.python = takeValue(argv, i, arg); i += 1; break;
      case "--write": options.write = takeValue(argv, i, arg); i += 1; break;
      case "--with-app": options.withApp = true; break;
      case "--json": options.json = true; break;
      case "-h": case "--help": options.help = true; break;
      default: throw new Error(arg.startsWith("-") ? `未知选项：${arg}` : `未知位置参数：${arg}`);
    }
  }
  const formats = ["auto", "markdown", "terminal", "json"];
  if (options.format && !formats.includes(options.format)) throw new Error(`--format 只能是 ${formats.join(" / ")}`);
  return options;
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (err) {
    process.stderr.write(`✗ ${err.message}\n\n${USAGE}`);
    process.exitCode = 2;
    return;
  }
  if (options.help) {
    process.stdout.write(USAGE);
    return;
  }

  const adapter = options.agentId
    ? loadAdapter({ agentId: options.agentId, agentsDir: AGENTS_DIR }).adapter
    : null;
  if (options.agentId && !adapter) {
    process.stderr.write(`✗ 未知适配器：${options.agentId}\n`);
    process.exitCode = 2;
    return;
  }

  const python = detectPython({ preferred: options.python, run: true });
  if (!python.found) {
    process.stderr.write(`✗ 找不到可用的 Python（需要 3.9+）\n${python.candidates.map((c) => `  · ${c.command || c.resolved || "?"}：${c.reason}`).join("\n")}\n`);
    process.exitCode = 1;
    return;
  }

  const paths = resolvePaths({ agentId: adapter?.id || "codex", agentsDir: AGENTS_DIR, adapter, kbRoot: options.kbRoot });
  if (!paths.serverPy) {
    process.stderr.write("✗ 找不到 mcp-server/server.py（先确认在仓库或 npm 包里运行）\n");
    process.exitCode = 3;
    return;
  }

  const format = options.format || (options.agentId ? "" : "markdown") || adapter?.ui?.format || "markdown";
  const kbRoot = options.kbRoot ? path.resolve(options.kbRoot) : path.join(os.homedir(), ".kb-rag");
  const env = { KB_MCP_FORMAT: format, KB_RAG_ROOT: kbRoot };
  if (options.withApp) env.KB_MCP_APP = "1";

  const snippet = {
    mcpServers: {
      [SERVER_NAME]: {
        command: python.executable || python.resolvedPath,
        args: [paths.serverPy],
        env,
      },
    },
  };

  if (options.write) {
    const file = path.resolve(options.write);
    const existing = readJson(file) || {};
    existing.mcpServers = { ...(existing.mcpServers || {}), ...snippet.mcpServers };
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, `${JSON.stringify(existing, null, 2)}\n`, "utf8");
    process.stdout.write(`✓ 已写入 ${file}（mcpServers.${SERVER_NAME}）\n`);
    return;
  }

  if (options.json) {
    process.stdout.write(`${JSON.stringify(snippet, null, 2)}\n`);
    return;
  }

  process.stdout.write([
    "kb-rag · 通用 MCP 配置（复制到宿主的 mcpServers）",
    "",
    JSON.stringify(snippet, null, 2),
    "",
    `  解释器：${python.executable || python.resolvedPath}`,
    `  服务：${paths.serverPy}`,
    `  知识库：${kbRoot}`,
    `  渲染：${format}（纯文本宿主用 markdown，TUI 用 terminal）`,
    `  引擎：与 server.py 同级的上一级目录里的 kb_engine.py（仓库/npm 包里天然成立，单独拷 server.py 会缺引擎）`,
    "",
    "落地位置见 --help；只想机读就加 --json。",
    "",
  ].join("\n"));
}

main();
