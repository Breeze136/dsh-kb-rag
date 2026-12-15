// agents/lib/mcpsmoke.mjs — 起 `python server.py`，走一遍 MCP stdio 握手 + tools/list 断言。
//
// 为什么值得单独冒烟（而不是直接让 Codex 拉起来看）：
//  1) "装了但工具少一半"最常见的原因是 `pip install -r requirements.txt` 没跑或跑错解释器。
//     这里直接把**服务端 stderr 尾部**带出来 —— 缺依赖时 python 的 traceback 就是最好的说明书。
//  2) `tools/list` 只依赖注册表，不拉引擎守护进程，所以冒烟是"纯启动验证"，秒级、无副作用。
//  3) 断言工具数 ≥ 8 且包含核心工具：防止把 DSH 侧的半个实现装进宿主。
//
// **两种判定（2026-11-29 修正）**：
//   * 结构集（NO_PROBE）：模板应当注册 14 个工具（13 基础 + kb_library）。少于 14 =
//     模板被裁 / 起错版本 → 失败。
//   * 真实探测：按本机能力隔离后的工具表。缺 Zotero 时 `kb_zotero` 不注册是设计如此
//     （`kb_mcp_status` 会解释），只要求核心工具齐全 —— 隔离**不是**安装失败。
//  旧实现拿总数硬判，把"本机没有 Zotero"误报成安装失败；首次安装最常见的机器就没有 Zotero。
import { spawn } from "node:child_process";

import { tail } from "./hostcli.mjs";

/** 握手用的客户端身份。version 由调用方传（安装器版本），不再写死 —— 写死 1.7.0 之后
 *  每升一版都在协议里报旧版本，排错时反而误导。 */
const CLIENT_NAME = "dsh-kb-rag-installer";
/** 服务端没返回协议版本时的兜底（MCP 2025-06-18）。 */
const DEFAULT_PROTOCOL = "2025-06-18";
/** 真实探测下必须存在的核心工具（少了任何一个 = 安装失败）。 */
const REQUIRED_TOOLS = ["kb_search", "kb_rag", "kb_stats", "kb_mcp_status"];
/** 兜底下限：即使 `--require` 被调用方清空，也不接受明显残缺的工具表。 */
const MIN_TOOLS = 8;
/** 展示类工具（契约 §4）：这四个都必须带 format 参数，否则宿主拿不到终端卡片/JSON 形态。 */
const FORMAT_TOOLS = ["kb_search", "kb_rag", "kb_stats", "kb_mcp_status"];
/** 结构集：NO_PROBE 下应注册的工具数（模板完整性判据，不随本机能力变化）。
 *  1.7.0 起 = 14（13 基础 + `kb_library`）；与 `scripts/mcp_smoke.py` 的 `EXPECTED_TOOLS`、
 *  `mcp-server/availability.py` 的 `ALL_TOOLS` 三处必须同值 —— 这次发版就是因为只改了
 *  install-codex.ps1 的 `$ExpectTools` 而漏了这里，导致 npm 适配器链必失败。 */
const EXPECTED_TOOL_COUNT = 14;
/** 服务端隔离日志：`[kb-rag-mcp] 工具 kb_zotero 已隔离：zotero 不可用 —— …` */
const QUARANTINE_RE = /工具\s+(\w+)\s+已隔离[：:]\s*(.+)$/;

/** 契约断言（非致命）：只发警告、不阻断安装 —— 版本漂移不该把一个能用的插件拦在门外。 */
function contractWarnings({ serverInfo, tools, expectedVersion, requiredSearchParam }) {
  const warnings = [];
  const version = serverInfo && typeof serverInfo.version === "string" ? serverInfo.version : "";
  if (expectedVersion && version !== expectedVersion) {
    warnings.push(`serverInfo.version=${version || "(空)"} ≠ 期望 ${expectedVersion}（插件版本与 MCP 服务端不一致）`);
  }
  if (requiredSearchParam) {
    const missing = FORMAT_TOOLS.filter((name) => {
      const tool = tools.find((item) => item && item.name === name);
      if (!tool) return false;
      const props = tool.inputSchema && tool.inputSchema.properties ? tool.inputSchema.properties : {};
      return !Object.prototype.hasOwnProperty.call(props, requiredSearchParam);
    });
    if (missing.length) {
      warnings.push(`${missing.join("、")} 的 inputSchema 里没有 ${requiredSearchParam} 参数（渲染层可能没接上）`);
    }
  }
  return warnings;
}

function toolsOf(result) {
  const tools = result && Array.isArray(result.tools) ? result.tools : [];
  return tools.map((t) => (t && typeof t.name === "string" ? t.name : "")).filter(Boolean);
}

/** 从服务端 stderr 里解析隔离结论（去重保序）。 */
function parseQuarantined(map) {
  return [...map.entries()].map(([name, reason]) => ({ name, reason }));
}

/**
 * 一次冒烟（单次进程）：initialize → initialized → tools/list。
 * @param {{python?:string, serverPy:string, cwd?:string, kbRoot?:string, format?:string,
 *          timeout?:number, env?:object, expectedVersion?:string, clientVersion?:string,
 *          requiredSearchParam?:string, requiredTools?:string[], minimumTools?:number,
 *          expectExact?:number}} opts
 * @returns {Promise<{ok:boolean, toolCount:number, tools:string[], missing:string[],
 *                    quarantined:{name:string,reason:string}[], protocolVersion:string,
 *                    serverInfo:any, stderrTail:string, contractWarnings:string[],
 *                    error?:string, elapsedMs:number}>}
 */
function runOnce(opts = {}) {
  const {
    python,
    serverPy,
    cwd = "",
    kbRoot = "",
    format = "terminal",
    timeout = 60000,
    env = {},
    expectedVersion = "",
    clientVersion = "",
    requiredSearchParam = "format",
    requiredTools = REQUIRED_TOOLS,
    minimumTools = MIN_TOOLS,
    expectExact = 0,
  } = opts;

  return new Promise((resolve) => {
    const startedAt = Date.now();
    const state = {
      ok: false,
      toolCount: 0,
      tools: [],
      toolSchemas: {},
      missing: [],
      quarantined: [],
      protocolVersion: "",
      serverInfo: null,
      stderrTail: "",
      contractWarnings: [],
      elapsedMs: 0,
    };
    if (!python) {
      resolve({ ...state, error: "没有可用的 python 解释器（探测失败）", elapsedMs: Date.now() - startedAt });
      return;
    }
    if (!serverPy) {
      resolve({ ...state, error: "没有可用的 server.py 路径", elapsedMs: Date.now() - startedAt });
      return;
    }

    let child;
    try {
      child = spawn(python, [serverPy], {
        cwd: cwd || undefined,
        env: {
          ...process.env,
          PYTHONIOENCODING: "utf-8",
          PYTHONUTF8: "1",
          // 不写 __pycache__：物化目录要原样被 `codex plugin add` 拷进插件缓存，
          // 冒烟产生的 .pyc 会跟着进去（无害但脏，而且改了 python 版本后会成为垃圾）。
          PYTHONDONTWRITEBYTECODE: "1",
          // 冒烟不该污染/新建知识库目录：只传路径，不触发入库
          ...(kbRoot ? { KB_RAG_ROOT: kbRoot } : {}),
          KB_MCP_FORMAT: format || "terminal",
          ...env,
        },
        stdio: ["pipe", "pipe", "pipe"],
        windowsHide: true,
      });
    } catch (err) {
      resolve({ ...state, error: `无法启动 python：${err.message}`, elapsedMs: Date.now() - startedAt });
      return;
    }

    let stdoutBuf = "";
    let stderrBuf = "";
    const quarantine = new Map();
    let finished = false;
    let stage = "initialize";

    const finish = (patch = {}) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      try { child.kill(); } catch { /* 已退出 */ }
      const stderrTail = tail(stderrBuf, 3000);
      resolve({
        ...state,
        ...patch,
        quarantined: parseQuarantined(quarantine),
        protocolVersion: patch.protocolVersion || state.protocolVersion || "",
        serverInfo: patch.serverInfo || state.serverInfo,
        stderrTail: patch.stderrTail || stderrTail,
        elapsedMs: Date.now() - startedAt,
      });
    };

    const timer = setTimeout(() => {
      finish({ ok: false, error: `MCP 冒烟超时（${Math.round(timeout / 1000)}s，卡在 ${stage}）` });
    }, timeout);

    const send = (message) => {
      try {
        child.stdin.write(`${JSON.stringify(message)}\n`);
      } catch (err) {
        finish({ ok: false, error: `写入 MCP 请求失败：${err.message}` });
      }
    };

    const handleMessage = (msg) => {
      if (!msg || typeof msg !== "object") return;
      if (msg.id === 1) {
        if (msg.error) {
          finish({ ok: false, error: `initialize 失败：${msg.error.message || JSON.stringify(msg.error)}` });
          return;
        }
        const result = msg.result || {};
        state.protocolVersion = typeof result.protocolVersion === "string" ? result.protocolVersion : DEFAULT_PROTOCOL;
        state.serverInfo = result.serverInfo || null;
        // 契约要求：initialize 之后必须补一条 initialized 通知，再发 tools/list。
        send({ jsonrpc: "2.0", method: "notifications/initialized", params: {} });
        stage = "tools/list";
        send({ jsonrpc: "2.0", id: 2, method: "tools/list", params: {} });
        return;
      }
      if (msg.id === 2) {
        if (msg.error) {
          finish({ ok: false, error: `tools/list 失败：${msg.error.message || JSON.stringify(msg.error)}` });
          return;
        }
        const tools = msg.result && Array.isArray(msg.result.tools) ? msg.result.tools : [];
        const names = toolsOf(msg.result);
        const missing = requiredTools.filter((name) => !names.includes(name));
        state.tools = names;
        state.toolCount = names.length;
        state.missing = missing;
        state.toolSchemas = Object.fromEntries(
          tools.filter((tool) => tool && tool.name).map((tool) => [tool.name, tool.inputSchema || null]),
        );
        state.contractWarnings = contractWarnings({
          serverInfo: state.serverInfo,
          tools,
          expectedVersion,
          requiredSearchParam,
        });
        if (names.length < minimumTools) {
          finish({ ok: false, error: `工具数 ${names.length} < ${minimumTools}（期望 ≥ ${minimumTools}）` });
          return;
        }
        if (expectExact && names.length !== expectExact) {
          finish({ ok: false, error: `结构集 ${names.length} ≠ 期望 ${expectExact}（模板被裁过？）` });
          return;
        }
        if (missing.length) {
          finish({ ok: false, error: `缺少必需工具：${missing.join("、")}` });
          return;
        }
        finish({ ok: true });
      }
    };

    child.stdout.on("data", (chunk) => {
      stdoutBuf += chunk.toString("utf8");
      let newline = stdoutBuf.indexOf("\n");
      while (newline >= 0) {
        const line = stdoutBuf.slice(0, newline).trim();
        stdoutBuf = stdoutBuf.slice(newline + 1);
        if (line) {
          try {
            handleMessage(JSON.parse(line));
          } catch {
            // 非 JSON 行：服务端日志（stdout 被污染时也算证据，留在 stderrTail 之外不阻断）
          }
        }
        newline = stdoutBuf.indexOf("\n");
      }
    });
    child.stderr.on("data", (chunk) => {
      const text = chunk.toString("utf8");
      stderrBuf = `${stderrBuf}${text}`.slice(-12000);
      // 流式收集隔离行：它们出现在启动瞬间，等收尾再从 tail 里找可能已被截断。
      for (const line of text.split(/\r?\n/)) {
        const m = line.match(QUARANTINE_RE);
        if (m && !quarantine.has(m[1])) quarantine.set(m[1], m[2].trim());
      }
    });
    child.on("error", (err) => {
      finish({ ok: false, error: `无法启动 python：${err.message}` });
    });
    child.on("exit", (code, signal) => {
      finish({
        ok: false,
        error: `MCP 服务端提前退出（code=${code}${signal ? `, signal=${signal}` : ""}）`,
      });
    });

    stage = "initialize";
    send({
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: { protocolVersion: DEFAULT_PROTOCOL, capabilities: {}, clientInfo: { name: CLIENT_NAME, version: clientVersion || "0.0.0" } },
    });
  });
}

/**
 * 完整冒烟：真实探测 + 结构集探测（NO_PROBE）。
 *
 * `ok` 的判据（2026-11-29 起）：
 *   * 真实探测里核心工具齐全（`requiredTools`，默认 kb_search/kb_rag/kb_stats/kb_mcp_status）；
 *   * 结构集正好等于 `expectedStructural`（默认 14）—— 少了说明模板被裁，不是环境问题。
 * 环境性隔离（缺 Zotero 等）只出现在 `quarantined` 里，不影响 `ok`。
 */
export async function smokeMCP(opts = {}) {
  const expectedStructural = opts.expectedStructural ?? EXPECTED_TOOL_COUNT;
  const probed = await runOnce(opts);
  const out = {
    ...probed,
    structuralCount: null,
    structuralExpected: expectedStructural,
    structuralError: "",
  };
  if (!opts.skipStructural) {
    const structural = await runOnce({
      ...opts,
      env: { ...(opts.env || {}), KB_MCP_NO_PROBE: "1" },
      requiredTools: [],
      minimumTools: 0,
      expectExact: expectedStructural,
    });
    out.structuralCount = structural.toolCount;
    out.structuralError = structural.ok ? "" : (structural.error || "结构集探测失败");
  }
  const problems = [];
  if (!probed.ok && probed.error) problems.push(probed.error);
  if (out.structuralError) problems.push(out.structuralError);
  out.ok = problems.length === 0;
  out.error = problems.length ? problems.join("；") : undefined;
  return out;
}

export { REQUIRED_TOOLS, MIN_TOOLS, FORMAT_TOOLS, DEFAULT_PROTOCOL, EXPECTED_TOOL_COUNT };
