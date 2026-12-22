// dsh-kb-rag — static DSH plugin (Host half)
// 本地文献知识库 RAG：13 个模型工具 + 常驻 Python 引擎（随包分发 kb_engine.py）。
// 加载：部署的 cordis 组合中加入本包（cordis-plugin-loader 按 npm 包名解析）。
import { defineTool } from "@deepseek-ai/dsh-tools";
import { fileURLToPath } from "node:url";
import os from "node:os";
import { join as joinPath, extname, resolve as resolvePath, dirname as dirnamePath } from "node:path";
import { readFileSync, readdirSync, existsSync, unlinkSync } from "node:fs";
import * as fsSync from "node:fs";
import { guidedDescription, resultNotes, makeThrottle, policyInventory } from "./guidance.js";
import {
  createBundledSkillProvider,
  SKILLS_FIRST_PROMPT,
  SKILLS_SECTION_NAME,
  SKILLS_SECTION_ORDER,
} from "./bundled-skills.js";

const name = "kb-rag";
// subprocess 必须声明在 inject 里：cordis 只等待 inject 中的服务，而 loader 并发激活各 entry
// （cordis-plugin-loader 的 group 用 Promise.allSettled），本包体积小、往往在
// @deepseek-ai/dsh-subprocess-local 注册服务之前就执行 apply()，这时 ctx.get("subprocess")
// 是 undefined（未注册返回 undefined 而不抛错）→ 提前 return，15 个工具全部不注册。
const inject = ["tools", "timer", "subprocess"];

const ENGINE_DIR = fileURLToPath(new URL("..", import.meta.url)); // package root
const ENGINE_PATH = fileURLToPath(new URL("../kb_engine.py", import.meta.url));
const ENGINE_ORIGIN_ARG = "--kb-origin=dsh";   // 1.7.1 本地调用日志：来源=dsh
const PLUGIN_VERSION = (() => {
  try { return JSON.parse(readFileSync(joinPath(ENGINE_DIR, "package.json"), "utf-8")).version || "unknown"; }
  catch (e) { return "unknown"; }
})();

const SCOPE_NOTE = {
  kb: "范围：封闭知识库。仅基于库内文献作答；如需开放网络检索，用 kb_scope 切换范围。",
  // 联网两档都指向 kb_web（找"库外匹配文献"）—— web_search 是通用网络工具，拿来替代文献检索
  // 会把结果变成不可核对的网页摘要；契约 §10.5。
  both: "范围：知识库+全网。库内结果之外，用 kb_web 找库外匹配文献（拿到 DOI 用 kb_fetch({identifiers:[doi],ingest:true}) 补库）；web_search 只用于非文献事实（新闻/背景/机构信息），不要用它替代文献检索。",
  web: "范围：仅全网。以 kb_web 找库外文献匹配为主（非文献事实可再用 web_search）；库内命中仅供参考。",
};
const STRICT_NOTE = '严格模式：答案仅允许基于本次检索返回的 evidence/results 内容；禁止补充库外知识、常识外延或未出现在证据中的文献与数据；证据不足时直接说明"根据现有资料无法回答"。';

// ── Python 解释器解析（契约 §3「仅 DSH 环境自举」）────────────────────────────
// 顺序：KB_PYTHON → <DSH_HOME>/kb-rag/python.txt 首行 → <DSH_HOME>/kb-rag/venv/Scripts/python.exe
//       （POSIX 为 bin/python）→ subprocess.resolveExecutable("python") → 裸 "python"。
// 任何一步失败（读不到 / 服务缺失 / 解析不出）都**静默降级到下一项**：解析只是给子进程选解释器，
// 绝不能让"读一个配置文件失败"升级成"工具注册不了"。
//
// 为什么抽成 io 注入的纯函数：env / 读文件 / 判存在 / 解析可执行文件 / 平台全部由调用方给，
// tests/suites/s_python_resolve.mjs 就能用假 env + 假 fs 覆盖每一条降级分支，并与动态半边逐条比对。
const PY_VENV_WIN = ["Scripts", "python.exe"];
const PY_VENV_POSIX = ["bin", "python"];

async function pythonResolveWith(io) {
  const env = io.env || {};
  const fromEnv = typeof env.KB_PYTHON === "string" ? env.KB_PYTHON.trim() : "";
  if (fromEnv.length > 0) return { path: fromEnv, source: "env" };
  const dir = io.join(io.homeDir, "kb-rag");
  let first = "";
  try {
    const text = String((await io.readText(io.join(dir, "python.txt"))) || "");
    first = String(text.split(/\r?\n/)[0] || "").trim();
  } catch (e) {
    first = "";                       // 文件不存在 / 读不了 / fs 服务缺失 → 下一项
  }
  if (first.length > 0) return { path: first, source: "python.txt" };
  const venvDir = io.join(dir, "venv");
  const venv = io.platform === "win32"
    ? io.join.apply(null, [venvDir].concat(PY_VENV_WIN))
    : io.join.apply(null, [venvDir].concat(PY_VENV_POSIX));
  let venvOk = false;
  try { venvOk = (await io.exists(venv)) === true; } catch (e) { venvOk = false; }
  if (venvOk) return { path: venv, source: "venv" };
  let resolved = "";
  try { resolved = String((await io.resolveExecutable("python")) || "").trim(); } catch (e) { resolved = ""; }
  if (resolved.length > 0) return { path: resolved, source: "which" };
  return { path: "python", source: "bare" };
}

function apply(ctx) {
  const loadedAt = Date.now();
  // inject 已声明 subprocess，正常情况下这里一定有值；保留兜底只为诊断注入被改坏的场景。
  const subprocess = ctx.get("subprocess");
  if (subprocess === undefined) {
    console.error("[kb-rag] subprocess service unavailable despite inject; tools not registered");
    return;
  }

  // ── 随包技能（新用户第一轮即可见）──────────────────────────────────────────
  // DSH「添加插件」只装 npm 包，不跑 install.ps1，也不把 skills/ 复制进 <DSH_HOME>/skills。
  // 这里在插件装载时把包内技能注册成 DSH provider，并在系统提示里放一条首轮强规则：
  // 涉及 kb-rag 时先调用 skill(00-index)，不再等用户主动点名 skill。
  // 两个服务作为可选等待：宿主没有它们时插件照常注册工具（老版本仍可用）。
  function registerSkillSurface(sctx) {
    const skillsSvc = sctx.get("skills");
    if (skillsSvc !== undefined && typeof skillsSvc.registerProvider === "function") {
      try {
        const provider = createBundledSkillProvider();
        skillsSvc.registerProvider(function () { return provider; });
      } catch (e) {
        console.error("[kb-rag] bundled skill provider unavailable:", String(e));
      }
    }
    const promptSvc = sctx.get("systemPrompt");
    if (promptSvc !== undefined && typeof promptSvc.section === "function") {
      try {
        promptSvc.section({
          name: SKILLS_SECTION_NAME,
          order: SKILLS_SECTION_ORDER,
          // DSH 约定：提示里点名的工具被 preset/restriction 隐藏时，引导也要一起消失。
          text: (context) => {
            try {
              if (ctx.tools.get("skill", context && context.scope) === undefined) return "";
            } catch (e) {
              // 查不到工具表不当作“工具被移除”，宁可保留引导。
            }
            return SKILLS_FIRST_PROMPT;
          },
        });
      } catch (e) {
        console.error("[kb-rag] skills prompt section unavailable:", String(e));
      }
    }
  }
  if (typeof ctx.inject === "function") {
    ctx.inject(["skills", "systemPrompt"], registerSkillSurface);
  } else if (ctx.get("skills") !== undefined && ctx.get("systemPrompt") !== undefined) {
    // 仅兼容没有 ctx.inject 的极简宿主 / 测试桩。
    registerSkillSurface(ctx);
  }

  // ---- 提示层：规则全部声明在 guidance.js，这里只做注入与节流记账 ----
  // （节流记录、会话状态、注册入口见下方"会话级状态"块）

  let netEnv = "unknown";

  // ── 会话级状态（#7）────────────────────────────────────────────────────────
  // 以前 scope/depth/strict 是 apply() 闭包里的**单份**变量：第二个会话起不再询问，
  // 某个会话改一次就污染整个 app（含并行 subagent）。现在按会话键隔离，
  // 并可持久化成工作区默认值（<workspace>/.kb-rag/state.json，由引擎代读写）。
  // 会话键来源：exec.agent —— dsh 的 Agent.id 就是 SessionId（@deepseek-ai/dsh-agent）。
  const SESSION_DEFAULTS = {
    // depth 只是内建缺省（quick），不是会话开关：每次 kb_search/kb_rag 调用自己传 depth，
    // 不传就是 quick。默认 deep 的代价是每次问答都先跑精排（约 +1.9 s），而多数提问只要一句结论。
    scope: "kb", depth: "quick", strict: false, enabled: true,
    diligence: "normal", askedAt: 0, netAsked: false,
    // 答案格式预设（/kb format）：auto = 由模型在 answer.template 里决定（默认）。
    format: "auto",
  };
  const sessionStates = new Map();
  // 会话相关表的条数上限：GUI 长跑（成百上千个会话）时不让它们无限增长。
  const SESSION_MAP_MAX = 100;
  function boundSessionMap(m) {
    while (m.size > SESSION_MAP_MAX) {
      const oldest = m.keys().next().value;
      if (oldest === undefined) break;
      m.delete(oldest);
    }
  }
  let persisted = {};          // state.json 里的默认值（引擎代读写，插件不直接碰文件系统）

  // 把 state.json 里的持久化默认值回填到已存在的会话状态。
  // 为什么必须显式回填：stateOf() 在第一次工具调用时同步建状态，而 loadPersistedDefaults()
  // 是异步的 —— 建状态那会儿 persisted 还是空对象，之后没人再合并，于是"重启后第一个会话"
  // 永远用内置默认（/kb save 看起来没生效，format 之类的新字段也会丢）。
  //
  // 两个判据缺一不可（与动态半边 plugin/host.js 同一实现）：
  //   ① persistedReady —— 读到之前不许把 backfilled 置 true，否则这轮就再也补不上了；
  //   ② backfillAllSessions() —— 读取落地时，把**已经建出来**的会话状态统统补一遍。
  // 旧实现只有"askedAt/kb_rag 时补一次"：会话首调是 kb_ingest / kb_stats 时，
  // state.json 里的 enabled / format / scope 永远不生效（/kb off + /kb save 之后新会话照旧开着）。
  // depth 刻意不在列表里：检索深度逐次调用选择，不做会话开关（2026-12-07）。
  const PERSISTED_KEYS = ["scope", "strict", "diligence", "format", "enabled"];
  let persistedReady = false;
  function backfillPersisted(st) {
    if (!persistedReady || st.backfilled === true) return;
    st.backfilled = true;
    PERSISTED_KEYS.forEach(function (k) {
      if (persisted[k] !== undefined) st[k] = persisted[k];
    });
  }
  function backfillAllSessions() {
    sessionStates.forEach(function (st) { backfillPersisted(st); });
  }

  function sessionKey(exec) {
    const a = exec && exec.agent;
    const id = a && (a.id || a.sessionId);
    return (id === undefined || id === null) ? "__default__" : String(id);
  }

  // 会话内检索计数：来源声明要写「本轮第 N 次检索」，引擎自己不知道这是第几次。
  function bumpQueryNo(exec) {
    const st = stateOf(exec);
    st.kbCalls = (st.kbCalls || 0) + 1;
    return st.kbCalls;
  }
  function stateOf(exec) {
    const k = sessionKey(exec);
    let st = sessionStates.get(k);
    if (st === undefined) {
      st = Object.assign({}, SESSION_DEFAULTS, persisted);   // 会话初始值 = 持久化默认值
      sessionStates.set(k, st);
      boundSessionMap(sessionStates);
    }
    backfillPersisted(st);      // state.json 读回来晚了也能补上（见 backfillPersisted 的注释）
    return st;
  }

  let persistedLoad = null;    // 首次读取工作区默认值的 Promise（避免"还没读完就判断"的竞态）
  function loadPersistedDefaults(kbRoot, exec) {
    if (persistedLoad !== null) return persistedLoad;
    persistedLoad = runEngine("state", { kb_root: kbRoot, action: "read" }, exec).then(function (resp) {
      const s = resp && resp.state;
      if (s !== null && typeof s === "object") persisted = s;
      persistedReady = true;
      backfillAllSessions();
      return persisted;
    }).catch(function (e) {
      console.error("[kb-rag] state read skipped:", String(e));
      persistedLoad = null;      // 允许下一次调用再试
      return persisted;
    });
    return persistedLoad;
  }

  // 答案格式预设：只在模型**确实要出 HTML**（传了 answer）却没指定模板时补会话默认。
  // 没传 answer 时不强行生成 —— 否则"设了格式"会变成"每次检索都落盘一份 HTML"。
  const ANSWER_FORMATS = ["auto", "instant", "review", "method", "compare", "numeric",
    "timeline", "concept", "dispute", "derivation", "qa"];
  function applyFormatDefault(exec, answer) {
    const fmt = stateOf(exec).format;
    if (fmt === undefined || fmt === null || fmt === "auto") return answer;
    if (answer === null || typeof answer !== "object") return answer;
    if (answer.template !== undefined && answer.template !== null && answer.template !== "") return answer;
    return Object.assign({}, answer, { template: fmt });
  }

  function savePersistedDefaults(patch, kbRoot, exec) {
    Object.assign(persisted, patch);
    runEngine("state", { kb_root: kbRoot, action: "write", state: patch }, exec)
      .catch(function (e) { console.error("[kb-rag] state write failed:", String(e)); });
  }

  // 惰性读取 userQuestions（#13）：apply() 期一次性捕获会在"服务尚未注册"时把后续所有询问
  // 静默跳过；而**不能**把它写进 inject —— 它是可选服务，未注册会让插件永远 park
  //（把"丢 15 个工具"升级成"插件永不激活且无日志"）。
  let warnedNoUserQuestions = false;
  function userQuestionsNow() {
    const uq = ctx.get("userQuestions");
    if (uq === undefined && !warnedNoUserQuestions) {
      warnedNoUserQuestions = true;
      console.error("[kb-rag] userQuestions 服务当前不可用：跳过本次询问（可用 kb_scope / /kb 手动设置）");
    }
    return uq;
  }

  // ── 节流按会话隔离（R6）──────────────────────────────────────────────────
  // 规则里的 maxPerSession / once 本来就该是"每会话"；进程级 Map 会让第二个会话看不到
  // 开场提示。会话键随响应传进来（见 reg() 给响应打的 __session），所以无需改规则本身。
  const throttleBySession = new Map();
  function throttleFor(key) {
    const k = String(key || "__default__");
    let store = throttleBySession.get(k);
    if (store === undefined) { store = new Map(); throttleBySession.set(k, store); boundSessionMap(throttleBySession); }
    return makeThrottle((id) => store.get(id), (id, value) => { store.set(id, value); });
  }

  const toolDisposers = [];      // 硬关闭用：ctx.tools.register 返回的 disposer

  // 描述注入：agent 每轮都会读到工具描述，调用纪律就落在这里（规则来自 guidance.js）
  // diligence 由会话状态决定：用户明确要求"深挖"时，描述层换成"深挖流程"（不设调用上限）
  const tool = (spec, exec) => defineTool(Object.assign({}, spec, {
    description: guidedDescription(spec.name, spec.description, {
      diligence: exec === undefined ? "normal" : stateOf(exec).diligence,
    }),
  }));
  // 结果注入：把命中规则的提示追加到渲染文本末尾；tellUser 的那些标成"可转达给用户"
  // 首次准备提示（模型下载中 / 本次已降级为关键词）：任何工具、任何分支都带得上。
  // 为什么统一挂在这里：结果渲染有多条 early-return 分支（探针、无命中、软关闭），
  // 只在主路径加提示，恰好会让"结果变少"的那些调用看不到原因。
  const withSetupNotice = (blocks, value) => {
    const lines = setupNoticeLines(value);
    if (lines.length === 0) return blocks;
    const list = Array.isArray(blocks) ? blocks.slice() : [{ type: "text", text: String(blocks) }];
    list.push({ type: "text", text: lines.join("\n") });
    return list;
  };
  const withNotes = (toolName, renderer) => (args, value) => {
    // 探针结果自带“下一步怎么做”的口径；不再叠结果层提示，否则 no-hit 提示会和它重复。
    if (value !== null && typeof value === "object" && value.probe === true) {
      return withSetupNotice(renderer(args, value), value);
    }
    const out = renderer(args, value);
    try {
      const notes = resultNotes(toolName, value, throttleFor(value && value.__session),
        { diligence: (value && value.__diligence) || "normal" });
      if (notes.lines.length === 0 && notes.userHints.length === 0) return withSetupNotice(out, value);
      const extra = notes.lines.slice();
      if (notes.userHints.length > 0) extra.push("（可转达给用户）" + notes.userHints.join(" "));
      const blocks = Array.isArray(out) ? out.slice() : [{ type: "text", text: String(out) }];
      const last = blocks[blocks.length - 1];
      if (last !== undefined && last !== null && last.type === "text" && typeof last.text === "string") {
        blocks[blocks.length - 1] = Object.assign({}, last, { text: last.text + "\n\n" + extra.join("\n") });
      } else {
        blocks.push({ type: "text", text: extra.join("\n") });
      }
      return withSetupNotice(blocks, value);
    } catch (e) {
      return withSetupNotice(out, value);   // 提示层出错绝不影响检索结果
    }
  };

  // 统一注册入口：① 软关闭（enabled=false 时直接返回"已关闭"，不拉起守护进程）
  // ② 给响应打上会话键与当前 diligence，供结果层节流/规则使用 ③ 收集 disposer 供硬关闭
  const reg = (spec) => {
    const inner = spec.execute;
    const wrapped = Object.assign({}, spec, {
      execute(args, exec) {
        const st = stateOf(exec);
        if (st.enabled === false) {
          return Promise.resolve({
            ok: true, kb_rag_disabled: true, scope: st.scope,
            note: "kb-rag 当前处于关闭状态（/kb on 可开启库内检索）",
          });
        }
        const out = inner(args, exec);
        const tag = (v) => {
          if (v !== null && typeof v === "object" && !Array.isArray(v)) {
            if (v.__session === undefined) v.__session = sessionKey(exec);
            if (v.__diligence === undefined) v.__diligence = st.diligence;
          }
          return v;
        };
        return (out !== null && typeof out === "object" && typeof out.then === "function")
          ? out.then(tag) : tag(out);
      },
    });
    const dispose = ctx.tools.register(wrapped);
    toolDisposers.push({ name: spec.name, dispose: dispose });
    return dispose;
  };

  // ---- 下载前网络环境探测:代理检测(env 变量;本机代理端口由引擎探测) ----
  function envProxyDetect() {
    const keys = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"];
    const set = [];
    try {
      keys.forEach(function (k) { const v = process.env[k]; if (v) set.push(k + "=" + v); });
    } catch (e) { /* process 不可用时忽略 */ }
    return set;
  }

  // ── 提问卡兜底：3 分钟未作答 → 采用默认值 ───────────────────────────────────
  // 背景：DSH 的提问卡在某些状态下点选项不写入答案、`提交` 恒 disabled（实测），
  // 用户不处理就一直卡着。这里给每次**非工具内**提问加一条超时兜底：到时中止等待
  // （AbortController → 宿主收回卡片）并采用默认值，等价于用户选了下述选项：
  //   下载网络环境 → 校园网/机构网络；查询范围 → 仅封闭知识库；旧数据 → 暂不处理。
  // 注：“入库目录/首次准备”两类是**工具内**提问，必须短超时（30s/15s）否则阻塞工具调用，不在此列。
  // KB_ASK_TIMEOUT_MS 可覆盖（自测用）。
  const ASK_TIMEOUT_MS = (function () {
    const v = Number(process.env.KB_ASK_TIMEOUT_MS);
    return Number.isFinite(v) && v > 0 ? v : 180000;
  })();

  /** 带默认值的提问：超时/中止按默认继续，绝不把流程卡死。 */
  // 优先用宿主的 askTimed：Host 会在截止时自己收回卡片并放行模型；
  // 旧的 ask() + 本地 race 只是我们这边不再等，卡片会变成一张挂着的僵尸卡（实测踩到）。
  function askOrDefault(uq, request, onAnswer, onDefault, label) {
    if (typeof uq.askTimed === "function") {
      const callId = request.callId || ("kb-ask-" + String(label).replace(/[^A-Za-z0-9]+/g, "-") + "-" + Date.now());
      const req = Object.assign({}, request);
      delete req.signal;
      try {
        const p = uq.askTimed(req, callId, ASK_TIMEOUT_MS);
        if (p && typeof p.then === "function") {
          return Promise.resolve(p).then(function (answer) {
            const timedOut = answer && (answer.timedOut === true || answer.__kbTimeout === true);
            const hasAnswers = answer && Array.isArray(answer.answers) && answer.answers.length > 0;
            if (timedOut || !hasAnswers) {
              console.log("[kb-rag] " + label + " 提问 " + Math.round(ASK_TIMEOUT_MS / 1000) + "s 未作答 → 采用默认值（卡片已由宿主收回）");
              return onDefault();
            }
            return onAnswer(answer);
          }).catch(function (e) {
            const code = String((e && e.code) || "");
            if (code === "ASK_ABORTED" || /abort/i.test(String(e && e.message))) return onDefault();
            console.error("[kb-rag] " + label + " askTimed 失败，回落 ask：", String(e));
            return askOrDefaultLegacy(uq, request, onAnswer, onDefault, label);
          });
        }
      } catch (e) {
        console.error("[kb-rag] " + label + " askTimed 不可用，回落 ask：", String(e));
      }
    }
    return askOrDefaultLegacy(uq, request, onAnswer, onDefault, label);
  }

  function askOrDefaultLegacy(uq, request, onAnswer, onDefault, label) {
    const controller = typeof AbortController === "function" ? new AbortController() : null;
    if (controller !== null) request.signal = controller.signal;
    let timer = null;
    const timeout = new Promise(function (resolve) {
      timer = setTimeout(function () { resolve({ __kbTimeout: true }); }, ASK_TIMEOUT_MS);
      if (timer && typeof timer.unref === "function") timer.unref();
    });
    return Promise.race([uq.ask(request), timeout]).then(function (answer) {
      if (answer && answer.__kbTimeout === true) {
        console.log("[kb-rag] " + label + " 提问 " + Math.round(ASK_TIMEOUT_MS / 1000) + "s 未作答 → 采用默认值");
        if (controller !== null) { try { controller.abort(); } catch (e) { /* 已结束 */ } }
        return onDefault();
      }
      return onAnswer(answer);
    }).catch(function (e) {
      const code = String((e && e.code) || "");
      if (code === "ASK_ABORTED" || /abort/i.test(String(e && e.message))) return onDefault();
      console.error("[kb-rag] " + label + " 提问失败：" + String(e));
    }).finally(function () { if (timer !== null) clearTimeout(timer); });
  }

  // 下载前询问网络环境(校园网可下订阅版;家庭网络以 OA 为主),非阻塞,**每会话**首次
  function askNetworkOnce(agent, exec) {
    const st = stateOf(exec);
    const uq = userQuestionsNow();
    if (st.netAsked || uq === undefined) return;
    st.netAsked = true;
    const request = {
      questions: [{
        id: "kb-net",
        header: "下载网络环境",
        question: "kb_fetch 下载前确认：当前网络环境？(付费墙期刊的订阅版 PDF 只有校园网/机构 IP 才能直接下)",
        options: [
          { label: "校园网/机构网络（推荐）", description: "可下出版商订阅版 PDF，将优先尝试出版商正式版；3 分钟不作答默认选这项" },
          { label: "家庭网络", description: "以 OA 开放获取为主，付费墙文献会提示手动下载" },
          { label: "不确定", description: "两者都试：先出版商正式版，失败自动转 OA" },
        ],
      }],
    };
    if (agent !== undefined) request.agent = agent;
    askOrDefault(uq, request, function (answer) {
      const picked = answer && answer.answers && answer.answers[0] && answer.answers[0].selected && answer.answers[0].selected[0];
      if (typeof picked === "string") {
        if (picked.indexOf("校园网") === 0) netEnv = "campus";
        else if (picked.indexOf("家庭") === 0) netEnv = "home";
        else netEnv = "unknown";
      }
      console.log("[kb-rag] download network env:", netEnv);
    }, function () {
      netEnv = "campus";   // 用户没选 → 按校园网/机构网络走（能下订阅版，比 OA-only 宽）
      console.log("[kb-rag] download network env:", netEnv, "(默认)");
    }, "下载网络环境");
  }

  // 入库数据版本：先问引擎要"旧解析器入库"的文档数（stats.stale_docs）与陈旧类型
  // （stats.stale_kind：'chunk' 会改变分块/向量，必须全量重灌；'meta' 秒级刷元数据即可）。
  // 取不到（旧引擎/无库/调用失败）就静默跳过这条问题，绝不影响首次工具调用。
  function staleCountOf(kbRoot, exec) {
    return runEngine("stats", { kb_root: kbRoot }, exec).then(function (resp) {
      const n = resp ? Number(resp.stale_docs) : 0;
      if (!Number.isFinite(n) || n <= 0) return { n: 0, kind: "none" };
      const kind = resp && resp.stale_kind === "meta" ? "meta" : "chunk";
      return { n: n, kind: kind };
    }).catch(function (e) {
      console.error("[kb-rag] stale check skipped:", String(e));
      return { n: 0, kind: "none" };
    });
  }

  // 刷新库内旧数据：后台维护动作（不是工具调用，不渲染给模型），失败只写宿主日志。
  function refreshStale(kbRoot, exec, metaOnly) {
    const payload = metaOnly
      ? { kb_root: kbRoot, rebuild: true, metadata_only: true }
      : { kb_root: kbRoot, rebuild: true, async_if_large: true };
    runEngine("ingest", payload, exec).then(function (resp) {
      const jobId = resp && resp.job_id ? String(resp.job_id) : "";
      if (jobId) {
        console.log("[kb-rag] 全量重灌已转后台：job_id=" + jobId + "；用 kb_status(job_id=\"" + jobId + "\") 轮询进度，宿主调用超时不会中断后台任务");
        return;
      }
      const totals = (resp && resp.totals) || {};
      if (metaOnly) {
        console.log("[kb-rag] 元数据刷新完成：meta_updated=" + (totals.meta_updated || 0) + " / 失败 " + (totals.errors || 0));
      } else {
        console.log("[kb-rag] 重灌完成（引擎未转后台）：新增 " + (totals.added || 0) + " / 更新 " + (totals.updated || 0) + " / 失败 " + (totals.errors || 0));
      }
    }).catch(function (e) {
      console.error("[kb-rag] stale refresh failed:", String(e));
    });
  }

  function askScopeOnce(agent, exec, kbRoot) {
    const st = stateOf(exec);
    backfillPersisted(st);
    const uq = userQuestionsNow();
    if (st.askedAt || uq === undefined) return;
    // 用户已经表达过偏好（上次会话选过，或用 /kb save 存过默认值）→ 不再重复询问。
    // 这就是「会话开始问一次并记住」的落点：问一次、写进 state.json、以后各会话直接用。
    if (persisted.scope) {
      st.askedAt = Date.now();
      console.log("[kb-rag] scope 已记住（state.json）：", persisted.scope);
      return;
    }
    st.askedAt = Date.now();
    const root = kbRootPath(kbRoot, exec);
    staleCountOf(root, exec).then(function (staleInfo) {
      const stale = staleInfo && staleInfo.n ? staleInfo.n : 0;
      const staleKind = staleInfo && staleInfo.kind ? staleInfo.kind : "none";
      const request = {
        questions: [{
          id: "kb-scope",
          header: "查询范围",
          question: "知识库查询的默认范围？",
          options: [
            { label: "仅封闭知识库（推荐）", description: "只检索本地文献库，结论只来自库内文献" },
            { label: "知识库+全网", description: "库内检索为主，开放网络（web_search）补充" },
            { label: "仅全网", description: "只用开放网络检索，不用知识库" },
          ],
        }],
      };
      if (stale > 0) {
        // stale_kind='chunk' 时**不提供**"只刷新元数据"：分块/向量的改动刷新元数据不会生效，
        // 给用户一个无效选项比不给更糟（他会以为修好了）。
        const chunkLevel = staleKind === "chunk";
        const opts = [
          { label: "暂不处理", description: "保持现状，随时可用 kb_ingest 的 metadata_only/rebuild 手动刷新" },
        ];
        if (!chunkLevel) {
          opts.push({ label: "只刷新元数据（推荐）", description: "秒级完成，仅重抽标题/作者/DOI，不重切块、不重嵌入" });
        }
        opts.push({
          label: chunkLevel ? "全量重灌（必须）" : "全量重灌（较慢）",
          description: chunkLevel
            ? "本次改动会改变分块与向量，只刷元数据不生效；重新解析并重新嵌入全部文档，期间转后台，可用 kb_status 查进度"
            : "重新解析并重新嵌入全部文档，期间会转后台，可用 kb_status 查进度",
        });
        request.questions.push({
          id: "kb-stale",
          header: "入库数据版本",
          question: "库内有 " + stale + " 篇文档是用旧版解析器入库的（引擎的解析改进不会自动作用于已有数据）。是否刷新？",
          options: opts,
        });
      }
      if (agent !== undefined) request.agent = agent;
      // 答案按 **question id** 匹配，不按数组下标（与动态半边 plugin/host.js 的 applyScopeAnswer 同一口径）。
      // 下标映射只在"每次都答满全部问题"时侥幸成立：用户只答深度、或宿主只回已作答项时，
      // answers[0] 可能是深度题，范围就会被一张深度卡的标签静默改写。
      const answerOf = function (answer, id) {
        const list = (answer && Array.isArray(answer.answers)) ? answer.answers : [];
        for (let i = 0; i < list.length; i++) {
          if (list[i] !== null && list[i] !== undefined && list[i].id === id) {
            const sel = list[i].selected;
            return (Array.isArray(sel) && sel.length > 0) ? sel[0] : undefined;
          }
        }
        return undefined;
      };
      return askOrDefault(uq, request, function (answer) {
        const picked = answerOf(answer, "kb-scope");
        if (typeof picked === "string" && picked.indexOf("仅封闭") === 0) st.scope = "kb";
        else if (typeof picked === "string" && picked.indexOf("知识库+全网") === 0) st.scope = "both";
        else if (typeof picked === "string" && picked.indexOf("仅全网") === 0) st.scope = "web";
        const pickedStale = answerOf(answer, "kb-stale");
        if (typeof pickedStale === "string" && pickedStale.indexOf("只刷新元数据") === 0) refreshStale(root, exec, true);
        else if (typeof pickedStale === "string" && pickedStale.indexOf("全量重灌") === 0) refreshStale(root, exec, false);
        else if (typeof pickedStale === "string") console.log("[kb-rag] 旧数据暂不刷新（需要时用 kb_ingest 的 metadata_only / rebuild）");
        // 用户明确选过的范围写进工作区默认值：下次会话直接用，不再重复问。
        // 深度不写：它逐次调用选，不被“上次点过深度检索”污染。
        savePersistedDefaults({ scope: st.scope }, root, exec);
        console.log("[kb-rag] query scope:", st.scope, "(已记住)");
      }, function () {
        // 3 分钟未作答（或提问被中止）：默认「仅封闭知识库」。
        // 深度不进会话默认（提问卡上也没有深度题）：逐次调用选，不写 state.json。
        st.scope = "kb";
        savePersistedDefaults({ scope: st.scope }, root, exec);
        console.log("[kb-rag] query scope:", st.scope, "(默认，超时)");
      }, "查询范围");
    }).catch(function (e) {
      console.error("[kb-rag] scope question failed:", String(e));
    });
  }

  function scopeWrapped(exec, engineCall, strict, kbRoot) {
    const st = stateOf(exec);
    // 先读完工作区默认值再决定要不要问：否则进程重启后的第一次检索会在 persisted 仍是空对象时
    // 就判断"没有记住偏好"，把用户已经答过的范围又问一遍。
    loadPersistedDefaults(kbRoot, exec).then(function () {
      askScopeOnce(exec && exec.agent, exec, kbRoot);
    }).catch(function (e) {
      console.error("[kb-rag] scope prompt skipped:", String(e));
    });
    return engineCall.then(function (resp) {
      const live = stateOf(exec);            // 询问可能在等待期间写入，这里重新取一次
      resp.scope = live.scope;
      resp.scope_note = SCOPE_NOTE[live.scope];
      const dNow = (resp && (resp.depth === "deep" || resp.depth === "quick")) ? resp.depth : live.depth;
      resp.depth_note = dNow === "deep" ? "深度检索" : "快速检索";
      resp.strict = strict === true;
      if (strict === true) resp.strict_note = STRICT_NOTE;
      return resp;
    });
  }

  function workspaceOf(exec) {
    const session = exec && exec.agent && exec.agent.session;
    try {
      // DSH 0.3: the session directory may be moved after creation. header.cwd only
      // records the original project; the committed directory lives in the
      // workingDirectory service. Read it first, then fall back to the header for
      // older hosts / test contexts that do not mount that service.
      const wd = ctx.get("workingDirectory");
      if (wd && typeof wd.get === "function") {
        const current = wd.get(session);
        if (typeof current === "string" && current.length > 0) return current;
      }
    } catch (e) { /* fall through to header / sandbox root */ }
    try {
      const cwd = session && session.header ? session.header.cwd : undefined;
      if (typeof cwd === "string" && cwd.length > 0) return cwd;
    } catch (e) { /* fall through */ }
    const sandboxPolicy = ctx.get("sandboxPolicy");
    if (sandboxPolicy !== undefined && typeof sandboxPolicy.workspaceRoot === "string" && sandboxPolicy.workspaceRoot.length > 0) {
      // 会话 header 没带 cwd 时只能退到沙箱根。打一条日志：多会话/多工作区下，
      // “到底用的是哪个 .kb”必须可查（实测踩过：两个 .kb 各自 6 篇 / 483 篇）。
      console.error("[kb-rag] session cwd missing; falling back to sandbox workspaceRoot:", sandboxPolicy.workspaceRoot);
      return sandboxPolicy.workspaceRoot;
    }
    console.error("[kb-rag] session cwd and sandbox workspaceRoot both missing; falling back to package dir:", ENGINE_DIR);
    return ENGINE_DIR;
  }

  // ── 默认入库目录（DSH 收件箱）与"先问一次" ──────────────────────────────────
  // 为什么不把"弹目录框"塞进工具：MCP 客户端、TUI、远程会话都没有 picker，
  // 阻塞式弹框会把这些入口卡死。这里只做「问一句 + 兜底默认」，路径仍可用 paths 覆盖。
  const INGEST_EXTS = [".pdf", ".txt", ".md", ".docx"];

  function dshHomeDir() {
    const env = process.env.DSH_HOME;
    if (typeof env === "string" && env.trim().length > 0) return env.trim();
    try { return joinPath(os.homedir(), ".dsh"); } catch (e) { return ".dsh"; }
  }

  // %DSH_HOME%/kb-rag/inbox（Windows: C:\Users\<你>\.dsh\kb-rag\inbox）
  function defaultInboxDir() {
    return joinPath(dshHomeDir(), "kb-rag", "inbox");
  }

  // 解析结果的落地：依赖探测、KB_AUTO_PIP、守护进程、models_download 子进程**共用**这一份
  // （契约 §3 第 3 条：不允许各处再各自调一次 resolveExecutable）。
  //
  // 只缓存"有明确依据"的三种来源：KB_PYTHON / python.txt / venv —— 它们都代表"有人明确指定过"，
  // 本次会话内不会变。**which（PATH 上碰到的 python）与裸 "python" 不缓存**：
  // 首装最常见的时序是 PATH 上恰好有个没装依赖的 python（或压根没有 → 裸名），用户在会话里跑安装器，
  // 安装器写好 <DSH_HOME>/kb-rag/python.txt；如果这时还在用缓存，本次会话永远看不到新解释器、必须重启 DSH
  // （test-runner 实测首装体验断点）。代价只是每次起子进程多解析一次（几次 stat + 一次 which），可忽略。
  const STICKY_PYTHON_SOURCES = ["env", "python.txt", "venv"];
  let pythonPick = null;
  let pythonLogged = false;
  function pythonIo(exec) {
    return {
      env: (typeof process !== "undefined" && process.env) ? process.env : {},
      platform: (typeof process !== "undefined" && process.platform) ? process.platform : "win32",
      homeDir: dshHomeDir(),
      join: joinPath,
      readText: function (p) { return readFileSync(p, "utf-8"); },
      exists: function (p) { return existsSync(p); },
      resolveExecutable: function (n) {
        return subprocess.resolveExecutable(n, undefined, exec && exec.signal);
      },
    };
  }
  function resolvePython(exec) {
    if (pythonPick !== null) return Promise.resolve(pythonPick.path);
    return pythonResolveWith(pythonIo(exec)).then(function (pick) {
      if (STICKY_PYTHON_SOURCES.indexOf(pick.source) >= 0) pythonPick = pick;
      depStatus.python = pick.path;
      if (!pythonLogged) {
        pythonLogged = true;
        // 只打一行：真机排障全靠它（"到底用了哪个解释器"是首装问题里最常见的一问）
        console.log("[kb-rag] python: " + pick.path + " (" + pick.source + ")");
      }
      return pick.path;
    }).catch(function (e) {
      console.error("[kb-rag] python 解析失败，回退裸名 python:", String(e && e.message || e));
      return "python";
    });
  }

  // 数可入库文件（只认扩展名，跳过点开头项；上限防大目录拖慢调用）
  function countIngestible(dir, cap) {
    const limit = typeof cap === "number" && cap > 0 ? cap : 500;
    let n = 0;
    const stack = [{ dir: dir, depth: 0 }];
    while (stack.length > 0 && n < limit) {
      const cur = stack.pop();
      let ents;
      try { ents = readdirSync(cur.dir, { withFileTypes: true }); } catch (e) { continue; }
      for (const ent of ents) {
        if (ent.name.startsWith(".")) continue;
        const p = joinPath(cur.dir, ent.name);
        if (ent.isDirectory()) {
          if (cur.depth < 6) stack.push({ dir: p, depth: cur.depth + 1 });
          continue;
        }
        if (ent.isFile() && INGEST_EXTS.includes(extname(ent.name).toLowerCase())) n += 1;
        if (n >= limit) break;
      }
    }
    return n;
  }

  // 不传 paths 时：交互式会话问一次（默认收件箱 / 当前工作区 / 先不入库），
  // 问不了（无 userQuestions、超时、用户没答）就用默认收件箱。
  function pickIngestPaths(exec) {
    const inbox = defaultInboxDir();
    const workspace = workspaceOf(exec);
    const inboxN = countIngestible(inbox);
    const workspaceN = workspace === inbox ? 0 : countIngestible(workspace);
    const fallback = { kind: "inbox", paths: [inbox] };
    const uq = userQuestionsNow();
    // 两边都空时问了也没意义：直接走默认路径，由调用方给出"把文件放进这里"的说明。
    if (uq === undefined || (inboxN === 0 && workspaceN === 0)) return Promise.resolve(fallback);
    const options = [
      { label: "默认收件箱 · " + inboxN + " 篇", description: inbox },
      { label: "先不入库", description: "本轮不改动知识库" },
    ];
    if (workspaceN > 0) options.splice(1, 0, { label: "当前工作区 · " + workspaceN + " 篇", description: workspace });
    const request = {
      questions: [{
        id: "kb-ingest-dir",
        header: "入库目录",
        question: "这次入库哪个目录？（不选就用默认收件箱）",
        options: options,
      }],
    };
    if (exec && exec.agent !== undefined) request.agent = exec.agent;
    if (exec && exec.signal !== undefined) request.signal = exec.signal;
    // 工具内的询问必须绑定本次调用：前台等待由客户端卡片承载（askTimed 带 callId），
    // 没有 callId 或客户端没接住时返回 pending → 用默认值，绝不把调用挂死。
    const pending = { pending: true };
    const asked = (exec && exec.callId !== undefined && typeof uq.askTimed === "function")
      ? uq.askTimed(request, exec.callId, 30000)
      : Promise.race([uq.ask(request), ctx.timeout(30000).then(function () { return pending; })]);
    return Promise.resolve(asked).then(function (answer) {
      if (answer === null || answer === undefined || answer.pending === true) return fallback;
      const picked = answer.answers && answer.answers[0] && answer.answers[0].selected && answer.answers[0].selected[0];
      if (typeof picked !== "string") return fallback;
      if (picked.indexOf("先不入库") === 0) return { kind: "cancel", paths: [] };
      if (picked.indexOf("当前工作区") === 0) return { kind: "workspace", paths: [workspace] };
      return fallback;
    }).catch(function (e) {
      console.error("[kb-rag] ingest dir question failed:", String(e));
      return fallback;
    });
  }

  const sleep = (ms) => ctx.timeout(ms);

  // 每个工作区根一个常驻引擎。以前是**单个** daemon 变量 + 「root 一变就 terminate 旧的」：
  // 而 root 取的是**会话**的 cwd（workspaceOf），子代理建在仓库里、主会话建在父目录 workspace/ 时，
  // 两边交替调用就会每次杀掉再拉起引擎 —— 慢，而且会把正在跑的长命令（ingest/figures）**打断**；
  // 两边读写的还是**不同的 .kb**（实测：仓库 .kb 6 篇 vs <workspace>\.kb 483 篇，
  // 于是出现「ingest 说新增 2、kb_stats 还是 6」）。
  const daemons = new Map();          // normRoot → daemon
  const spawningByRoot = new Map();   // normRoot → Promise<daemon>
  const DAEMON_MAX = 3;               // 空闲引擎上限：超出按 LRU 回收，只回收「不在跑」的
  // 读类命令可以绕开队列：ingest/figures/queue_run 会把 daemon 的串行队列占住最多 30 min，
  // 而 stats/state 只要几毫秒 —— 这正是用户看到的「卡在 kb_stats」。
  const FAST_ONESHOT = new Set(["stats", "state"]);
  // kb_library 是毫秒级的"读库 + 落目录树"，同样不该排在 30 分钟的入库后面
  FAST_ONESHOT.add("library");
  // 会长期占住队列的命令：入/出库与图抽取（引擎侧 deadline 30 min）。
  const LONG_COMMANDS = new Set(["ingest", "ingest_async", "zotero", "figures", "queue_run",
                                "meta_fix", "classify"]);

  function normRoot(root) {
    let p = String(root || "");
    try { p = resolvePath(p); } catch (e) { /* 非路径就按原样 */ }
    // Windows 盘符与大小写：C:/x 与 c:\\x 必须算同一个 daemon，否则会白白重建。
    return process.platform === "win32" ? p.toLowerCase() : p;
  }

  function daemonFor(root, exec) {
    const key = normRoot(root);
    const live = daemons.get(key);
    if (live !== undefined && !live.dead) return Promise.resolve(live);
    const pending = spawningByRoot.get(key);
    if (pending !== undefined) return pending;
    const p = spawnDaemon(root, exec).then(function (d) {
      daemons.set(key, d);
      spawningByRoot.delete(key);
      reapIdleDaemons(key);
      return d;
    }, function (e) { spawningByRoot.delete(key); throw e; });
    spawningByRoot.set(key, p);
    return p;
  }

  function reapIdleDaemons(keepKey) {
    if (daemons.size <= DAEMON_MAX) return;
    for (const [key, d] of daemons) {
      if (daemons.size <= DAEMON_MAX) break;
      if (key === keepKey) continue;
      // 只回收“空闲且队列已完成”的：正在跑 ingest 的不能被回收（否则又丢一次入库）。
      if (d.busy === true || d.pending > 0) continue;
      daemons.delete(key);
      try { d.handle.terminate(); } catch (e) { /* ignore */ }
    }
  }

  async function spawnDaemon(root, exec) {
    // 解释器只有一个来源（resolvePython，契约 §3）：依赖探测、自动 pip、守护进程、models_download
    // 必须用**同一个**结果，否则"探测说依赖齐了、守护进程却是另一个 python 起不来"这类错配无法归因。
    const python = await resolvePython(exec);
    const handle = subprocess.spawn({
      // 曾试过 "serve", "--warm"（启动即预热模型）：实测更慢（13.2 s → 45.9 s），
      // 见 docs/BACKLOG.md「首问延迟」。别再原样加回来。
      argv: [python, ENGINE_PATH, "serve", ENGINE_ORIGIN_ARG],
      cwd: root,
      stdio: {
        stdin: "pipe",
        stdout: { maxBytes: 32 * 1024 * 1024, spill: { maxBytes: 128 * 1024 * 1024 } },
        stderr: { maxBytes: 2 * 1024 * 1024 },
      },
      graceMs: 5000,
    });
    const d = { root, handle, offset: 0, queue: Promise.resolve(), seq: 0, dead: false,
                busy: false, pending: 0 };
    handle.done.then(function (out) {
      d.dead = true;
      if (daemons.get(normRoot(root)) !== d) return;
      if (out.exitCode !== 0) {
        const err = handle.collected.stderr !== undefined ? handle.collected.stderr.readFrom(0).text : "";
        console.error("[kb-rag] engine daemon exited", out.exitCode, String(err).slice(0, 300));
      }
    });
    return d;
  }

  async function perform(d, command, payload, exec) {
    if (d.dead) throw new Error("kb engine daemon is down; retry the call");
    const id = ++d.seq;
    try {
      d.handle.stdin.write(JSON.stringify({ id, command, payload }) + "\n");
    } catch (e) {
      d.dead = true;
      throw new Error("kb engine daemon write failed: " + String(e && e.message || e));
    }
    // deadline 与 LONG_COMMANDS 同源：ingest / zotero / figures / queue_run / meta_fix /
    // classify 都可能跑几十分钟；fetch 的浏览器兜底预算（引擎 min(3600, 180+(per+wait+30)*n)，
    // 1 篇默认 255 s）以前被硬编码 150 s 先打断 —— 1.7.0 新增的 browser_channel 恰好在
    // 最贵分支回不到卡片。fetch 单独给 870 s（约 9 篇浏览器重试），显式 budget_s 更大时按预算放大。
    const longCommand = LONG_COMMANDS.has(command);
    let deadlineMs = longCommand ? 1800000 : 150000;
    if (command === "fetch") {
      const budgetS = Number(payload && payload.budget_s);
      deadlineMs = 870000;
      if (Number.isFinite(budgetS) && budgetS > 0) {
        deadlineMs = Math.max(deadlineMs, Math.min(1800000, Math.round((budgetS + 180) * 1000)));
      }
    }
    const deadline = Date.now() + deadlineMs;
    while (true) {
      if (d.handle.collected.stdout === undefined) throw new Error("kb engine daemon has no stdout reader");
      const read = d.handle.collected.stdout.readFrom(d.offset);
      d.offset = read.nextOffset;
      if (read.text.length > 0) {
        for (const line of read.text.split("\n")) {
          const t = line.trim();
          if (t.length === 0) continue;
          let parsed = null;
          try { parsed = JSON.parse(t); } catch (e) { parsed = null; }
          if (parsed === null || parsed.id !== id) continue;
          if (parsed.ok !== true) throw new Error("kb engine error: " + String(parsed.error || "unknown").slice(0, 800));
          const resp = parsed.response;
          if (resp === undefined || resp === null || resp.ok !== true) {
            throw new Error("kb engine error: " + String((resp && resp.error) || "unknown").slice(0, 800));
          }
          return resp;
        }
        continue;
      }
      if (read.lossy) throw new Error("kb engine output truncated" + (read.spillPath ? " (spill " + read.spillPath + ")" : ""));
      if (d.dead) throw new Error("kb engine daemon exited before answering");
      if (exec && exec.signal && exec.signal.aborted) throw new Error("tool call aborted");
      if (Date.now() > deadline) {
        // 超时不是"还在跑"：把可操作的下一步直接写进错误里，别让用户对着转圈的卡片干等。
        const waitS = Math.round(deadlineMs / 1000);
        const why = command === "fetch"
          ? " —— 常见原因：出版商站点/浏览器兜底很慢（重试与人工验证都计时），或网络被代理挡。"
            + "可以先单篇验证、加 budget_s，或改用 kb_queue 后台排干。"
          : " —— 常见原因：① 首次深度检索要下载/加载 1.1 GB 精排模型；"
            + "② 本机资源被并发的下载/入库占满（CPU-only 时尤其明显）。"
            + "可以先用 depth=quick 或把 top_k 调小立即重试；模型就绪后再跑 deep。";
        throw new Error("kb engine daemon timed out（" + command + "，上限 " + waitS + " s）" + why);
      }
      await sleep(10);
    }
  }

  /** 一次性跑一个短命令（不经过常驻引擎）：引擎忙时绕开它的串行队列。
   * 请求用 argv 传 JSON（kb_engine.py 支持），不依赖 stdin 管道关闭。 */
  async function runOnce(command, payload, exec, root) {
    const python = await resolvePython(exec);
    const handle = subprocess.spawn({
      argv: [python, ENGINE_PATH, command, JSON.stringify(payload === undefined ? {} : payload),
             ENGINE_ORIGIN_ARG],
      cwd: root,
      stdio: {
        stdout: { maxBytes: 8 * 1024 * 1024, spill: { maxBytes: 16 * 1024 * 1024 } },
        stderr: { maxBytes: 1024 * 1024 },
      },
      graceMs: 3000,
    });
    const out = await handle.done;
    const text = handle.collected.stdout !== undefined ? handle.collected.stdout.readFrom(0).text : "";
    const errText = handle.collected.stderr !== undefined ? handle.collected.stderr.readFrom(0).text : "";
    let resp = null;
    for (const line of String(text).split("\n")) {
      const t = line.trim();
      if (t.length === 0 || t[0] !== "{") continue;
      try { resp = JSON.parse(t); } catch (e) { /* 非 JSON 行跳过 */ }
    }
    if (resp === null) {
      throw new Error("kb engine one-shot " + command + " failed (exit " + out.exitCode + "): "
        + String(errText || text).slice(0, 300));
    }
    if (resp.ok !== true) throw new Error("kb engine error: " + String(resp.error || "unknown").slice(0, 800));
    return resp;
  }

  async function runEngine(command, payload, exec, options) {
    await depsGate; // 等 startup 探测 / KB_AUTO_PIP 自动安装结束（一次性，后续调用零开销）
    // 写库旁路也必须过安装验收门：fetch/queue_run 的 ingest=true 与 refreshStale 的 ingest
    // 以前只走无参 setupBlock()，pending/restart 时仍会到达引擎。这里统一按写库路径处理。
    const ingestWrite = command === "ingest" || command === "ingest_async" || command === "zotero"
      || ((command === "fetch" || command === "queue_run")
          && payload !== null && typeof payload === "object" && payload.ingest === true);
    // models 是只读探测；修复流程带着旧的 setupError 时也要能确认两个模型缓存状态。
    const probeBypass = options && options.allowSetupError === true && command === "models";
    const block = probeBypass ? "" : setupBlock(ingestWrite);
    if (block) throw new Error(block);
    const root = workspaceOf(exec);
    const d = await daemonFor(root, exec);
    // 读类命令不排长队：同一个 daemon 的请求是**串行**的（d.queue），ingest / figures /
    // queue_run 的 deadline 是 1800 s —— 它们一占就是几十分钟，而 stats 只要几毫秒。
    // 正忙时改为一次性子进程（冷启动约 0.3 s，不影响正在跑的入库）。
    // busy=正在跑长命令；pending>0=前面还有排队的长命令（还没开始跑）。两种都绕开，
    // 否则 stats / library 会排在"尚未启动的 30 分钟 ingest"后面。
    if (FAST_ONESHOT.has(command) && (d.busy === true || (d.pending || 0) > 0)) {
      return runOnce(command, payload, exec, root);
    }
    const call = d.queue.then(function () {
      d.pending = Math.max(0, d.pending - 1);
      d.busy = LONG_COMMANDS.has(command) || command === "fetch";
      const p = perform(d, command, payload, exec);
      const clear = function () { d.busy = false; };
      p.then(clear, clear);
      return p;
    });
    d.pending += 1;
    d.queue = call.then(function () {}, function () {});
    return call;
  }

  ctx.effect(() => () => {
    for (const d of daemons.values()) {
      try { d.handle.terminate(); } catch (e) { /* ignore */ }
    }
    daemons.clear();
  });


  // ── 首次准备：模型下载 + 入库进度的会话层（1.8.0）──────────────────────────
  // 为什么需要这一层：embed / rerank 的下载发生在引擎 get_embedder() / get_reranker()
  // 的**构造函数**里，首次 kb_search / kb_ingest 会静默挂住几分钟（95 MB / 1.1 GB），
  // 会话里只看到"工具在等"：用户既不知道在等什么，也不知道还要多久。
  //
  // 落点选 DSH 的后台任务面板（@deepseek-ai/dsh-client-ui-jobs）—— 它是唯一
  // "用户不花一个 token 就能看到实时状态"的通道：
  //   job.updateProgress(line)          → 会话头部那一行（10px、≤60% 宽、单行文本）
  //   job.append(text, {channel:'log'}) → 展开面板里的明细（对模型不可见）
  // 所以进度行只放「百分比 · 已下载/总量 · 速率」，明细走 log。
  //
  // jobs 是**可选**服务：ctx.get 拿不到就退回"引擎自己下载"的老路径。绝不能写进
  // inject —— 未注册会让整个插件 park，15 个工具全丢。
  const SETUP_ROLES = {
    embed: { label: "嵌入模型", env: "KB_EMBED_MODEL", fallback: "BAAI/bge-small-zh-v1.5", hint: 95 * 1024 * 1024 },
    rerank: { label: "精排模型", env: "KB_RERANK_MODEL", fallback: "BAAI/bge-reranker-base", hint: 1100 * 1024 * 1024 },
  };
  const MODEL_PROBE_TTL = 60000;      // 体检结果缓存：检索是快路径，不能每次都问引擎
  const modelProbes = new Map();      // kbRoot → { at, value }

  function modelNameOf(role) {
    const spec = SETUP_ROLES[role];
    if (spec === undefined) return String(role);
    try {
      const v = process.env[spec.env];
      return typeof v === "string" && v.length > 0 ? v : spec.fallback;
    } catch (e) { return spec.fallback; }
  }

  function fmtSize(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n < 0) return "?";
    if (n === 0) return "0B";
    if (n >= 1024 * 1024 * 1024) return (n / 1024 / 1024 / 1024).toFixed(2) + "GB";
    if (n >= 1024 * 1024) return Math.round(n / 1024 / 1024) + "MB";
    if (n >= 1024) return Math.round(n / 1024) + "KB";
    return Math.round(n) + "B";
  }

  // 文本进度条：面板那行最多 60% 行宽（10px 字号），8 格刚好；长文本用 20 格。
  function setupBar(pct, cells) {
    const n = (cells === undefined ? 8 : cells);
    const p = Math.max(0, Math.min(100, Number(pct) || 0));
    const filled = Math.round(p / 100 * n);
    return "▰".repeat(filled) + "▱".repeat(Math.max(0, n - filled));
  }

  function elapsedShort(ms) {
    const sec = Math.max(0, Math.round((Number(ms) || 0) / 1000));
    if (sec < 60) return sec + "s";
    const m = Math.floor(sec / 60);
    return m + "m" + String(sec % 60).padStart(2, "0") + "s";
  }

  // 模型是**全局**缓存（HF_HOME），不属于某一个库：进度文件也放全局目录，
  // 否则换工作区就看不到"另一个会话正在下"。
  function modelProgressDir() { return joinPath(dshHomeDir(), "kb-rag"); }

  /** 尽力删一个文件：不存在 / 被占用 / 权限不足都静默跳过（清理是卫生，不是业务）。 */
  function unlinkQuiet(p) {
    try {
      if (typeof p === "string" && p.length > 0) unlinkSync(p);
    } catch (e) { /* ignore */ }
  }

  function readJsonQuiet(path) {
    try { return JSON.parse(readFileSync(path, "utf-8")); } catch (e) { return null; }
  }

  // kb_root 可能是相对的（引擎按自己的 cwd=工作区根解析）；宿主读进度文件要先归一到绝对路径。
  function kbRootPath(kbRoot, exec) {
    if (typeof kbRoot === "string" && kbRoot.length > 0) {
      return kbHomeResolve(kbRoot, workspaceOf(exec));
    }
    throw new Error("知识库路径尚未初始化，请先执行 /kb setup 后重试。");
  }

  function jobsService() {
    const jobs = ctx.get("jobs");
    // jobs 是**可选**服务：没挂载时 ctx.get 返回 undefined，某些组合会返回 null ——
    // 直接读 jobs.start 会在 null 上抛 TypeError，把"没有进度条"升级成"工具调用崩"。
    return (jobs !== undefined && jobs !== null && typeof jobs.start === "function") ? jobs : null;
  }

  function agentIdOf(exec) {
    try {
      const id = exec && exec.agent ? exec.agent.id : undefined;
      return (id === undefined || id === null) ? undefined : String(id);
    } catch (e) { return undefined; }
  }

  // ── ctx.jobs 的版本适配（两套 API 都在野外，必须都认）────────────────────────
  // 实测两套 @deepseek-ai/dsh-jobs-local：
  //   · 0.2.x（DSH 桌面运行时，GUI 就在这上面跑）：start({owner}) 的 owner 是**会话 id 字符串**
  //     （内部 resolveOwner → agents.get(session)），run(handle) 拿到 {append, updateProgress}，
  //     进度行因此能推到会话头部那一行；list(caller) 的 caller 也是会话 id。
  //   · 0.1.x（`dsh plugin --profile web` 那套 profile 运行时）：owner 必须是**活着的 Agent 实例**
  //     （ensureOwnerCleanup 会读 owner.ctx.effect、校验 agents.get(owner.id) === owner），
  //     run() **不收参数**、没有 updateProgress；list(caller) 的 caller 是 Agent。
  // 所以：owner 先按字符串起任务，抛错且生产方尚未跑起来（说明是 owner 形态被拒，而不是业务失败）
  // 再换 Agent 实例重试。两次都不成只回 null —— 进度条没有可以，把入库/下载搞挂不行。
  function jobOwnerId(exec) { return agentIdOf(exec); }
  function jobOwnerAgent(exec) {
    const agent = exec ? exec.agent : undefined;
    return (agent !== null && typeof agent === "object") ? agent : undefined;
  }

  function startJobCompat(jobs, spec, exec) {
    const id = jobOwnerId(exec);
    const agent = jobOwnerAgent(exec);
    let ran = false;
    const guarded = Object.assign({}, spec, {
      run: function (handle) { ran = true; return spec.run(handle); },
    });
    let firstErr = null;
    if (id !== undefined) {
      try {
        return jobs.start(Object.assign({}, guarded, { owner: id }));
      } catch (e) {
        if (ran || agent === undefined) throw e;
        firstErr = e;
      }
    }
    if (agent !== undefined) return jobs.start(Object.assign({}, guarded, { owner: agent }));
    throw firstErr !== null ? firstErr : new Error("kb-rag: 当前会话没有可用的 agent，无法起后台任务");
  }

  // 同一会话里已经在跑的同类任务：复用，不重复起（并发上限 10，重复起也会被限流）。
  // list 的 caller 形态同样按版本适配：先 id，再 Agent，合并去重（读操作，调两次无害）。
  function findSessionJob(kind, exec) {
    const jobs = jobsService();
    if (jobs === null || typeof jobs.list !== "function") return null;
    const id = jobOwnerId(exec);
    const agent = jobOwnerAgent(exec);
    if (id === undefined && agent === undefined) return null;
    const rows = [];
    const seen = new Set();
    const add = function (list) {
      (list || []).forEach(function (row) {
        const key = row && row.id !== undefined ? String(row.id) : "";
        if (key.length > 0 && seen.has(key)) return;
        if (key.length > 0) seen.add(key);
        rows.push(row);
      });
    };
    if (id !== undefined) { try { add(jobs.list(id)); } catch (e) { /* 该版本不认 id */ } }
    if (agent !== undefined && rows.length === 0) { try { add(jobs.list(agent)); } catch (e) { /* ignore */ } }
    for (const row of rows) {
      if (row && row.kind === kind && (row.status === "running" || row.status === "stopping")) return row;
    }
    return null;
  }

  // 读一个会话层任务的快照：caller 形态同样按版本试（0.2.x 会话 id / 0.1.x Agent）。
  // 查不到回 null（而不是抛），调用方据此给"查不到该任务"的说明。
  function getJobCompat(jobs, id, exec) {
    if (jobs === null || typeof jobs.get !== "function") return null;
    const id2 = jobOwnerId(exec);
    const agent = jobOwnerAgent(exec);
    const tries = [];
    if (id2 !== undefined) tries.push(id2);
    if (agent !== undefined) tries.push(agent);
    for (const caller of tries) {
      try {
        const view = jobs.get(id, caller);
        if (view !== null && view !== undefined) return view;
      } catch (e) { /* 换下一种 caller 形态 */ }
    }
    return null;
  }

  // 引擎侧体检（只读，绝不触发下载）。缓存 60 s；下载进行中只缓存 3 s，
  // 否则刚下完的模型会在缓存过期前一直被当成"没有"。
  async function probeModels(kbRoot, exec, force) {
    const key = String(kbRoot || "");
    const now = Date.now();
    const hit = modelProbes.get(key);
    if (force !== true && hit !== undefined) {
      const ttl = hit.value && hit.value.downloading && hit.value.downloading.length > 0 ? 3000 : MODEL_PROBE_TTL;
      if (now - hit.at < ttl) return hit.value;
    }
    try {
      const resp = await runEngine("models", { kb_root: kbRoot, progress_dir: modelProgressDir() },
        exec, { allowSetupError: true });
      modelProbes.set(key, { at: now, value: resp });
      while (modelProbes.size > 20) {
        const oldest = modelProbes.keys().next().value;
        modelProbes.delete(oldest);
      }
      return resp;
    } catch (e) {
      console.error("[kb-rag] models probe failed:", String(e && e.message || e));
      return null;
    }
  }

  function invalidateProbe(kbRoot) {
    try { modelProbes.delete(String(kbRoot || "")); } catch (e) { /* ignore */ }
  }

  function describeModel(entry) {
    const name = entry && entry.name ? String(entry.name) : "模型";
    const size = entry ? (entry.total_bytes || entry.bytes_hint) : 0;
    return name + (size > 0 ? "（约 " + fmtSize(size) + "）" : "");
  }

  // 生产方的进度出口：0.2.x 的 run(handle) 会给 {append, updateProgress}（进度行推到会话头部）；
  // 0.1.x 的 run() **什么都不给**，进度只能留在生产方自己的缓冲里、由 readOutput() 暴露给
  // job_output。两条路都保留：有句柄就转发，没有就把缓冲原文交出去 —— 不许因句柄缺失而抛。
  function jobSink(job) {
    const handle = (job !== null && job !== undefined && typeof job === "object") ? job : null;
    const lines = [];
    let lastProgress = "";
    return {
      updateProgress(line) {
        const text = String(line === undefined || line === null ? "" : line);
        lastProgress = text;
        try { if (handle !== null && typeof handle.updateProgress === "function") handle.updateProgress(text); }
        catch (e) { /* 宿主不认这条 API：留在缓冲里即可 */ }
      },
      append(text, options) {
        const s = String(text === undefined || text === null ? "" : text);
        lines.push(s);
        try { if (handle !== null && typeof handle.append === "function") handle.append(s, options); }
        catch (e) { /* ignore */ }
      },
      readOutput() {
        // 进度行只留最后一条（每 500 ms 一条会把输出环吃满），明细全留
        return lines.join("") + (lastProgress.length > 0 ? lastProgress + "\n" : "");
      },
    };
  }

  // 仅由用户的 /kb setup 启动。安装环境为 DSH 共享，同一插件实例只允许一个任务写入。
  let activeSetup = null;
  // 模型下载/修复任务也写共享 HF 缓存：同一插件实例同一时间只允许一个准备任务（跨会话）。
  // 以前只有完整安装置 activeSetup，会话 A 修模型时会话 B 仍能起完整安装，二者并发写同一模型缓存。
  let activeModelJob = null;
  let setupError = "";
  let setupErrorRecord = "";          // 错误绑定到的状态文件快照；外部更新后旧错误自动失效

  function readSetupRecordSnapshot() {
    const path = joinPath(modelProgressDir(), "setup-state.json");
    try {
      const raw = fsSync.readFileSync(path, "utf-8");
      let record;
      try {
        record = JSON.parse(raw);
      } catch (e) {
        return { ok: false, exists: true, path, error: "parse: " + String(e && e.message || e) };
      }
      if (record === null || typeof record !== "object" || Array.isArray(record)) {
        return { ok: false, exists: true, path, error: "top-level JSON must be an object" };
      }
      let st;
      try { st = fsSync.statSync(path); }
      catch (e) { return { ok: false, exists: true, path, error: "stat: " + String(e && e.message || e) }; }
      return {
        ok: true, exists: true, path, record, raw,
        stamp: {
          mtimeMs: st.mtimeMs, ctimeMs: st.ctimeMs, size: st.size, ino: Number(st.ino) || 0,
        },
      };
    } catch (e) {
      const missing = !!(e && (e.code === "ENOENT" || e.code === "ENOTDIR"));
      return { ok: false, exists: !missing, missing, path, error: String(e && e.message || e) };
    }
  }

  function setupSnapshotIdentity(snapshot) {
    if (!snapshot || snapshot.ok !== true || !snapshot.record) return "";
    return JSON.stringify([
      snapshot.raw, snapshot.stamp.mtimeMs, snapshot.stamp.ctimeMs, snapshot.stamp.size, snapshot.stamp.ino,
    ]);
  }

  function pendingSnapshotIdentity(snapshot) {
    if (!snapshot || snapshot.ok !== true || !snapshot.record || snapshot.record.status !== "pending") return "";
    return setupSnapshotIdentity(snapshot);
  }

  function samePendingSnapshot(snapshot, expected) {
    return !!expected && pendingSnapshotIdentity(snapshot) === expected;
  }

  function bindSetupError(message, snapshot) {
    setupError = String(message || "").slice(0, 600);
    setupErrorRecord = setupSnapshotIdentity(snapshot);
  }

  function clearSetupError() {
    setupError = "";
    setupErrorRecord = "";
  }

  function currentSetupError() {
    if (!setupError) return "";
    const snap = readSetupRecordSnapshot();
    if (!setupErrorRecord) {
      // 没有对应记录的早期失败仍提示；但别用它遮挡其他进程刚写入的新状态。
      return snap.exists ? "" : setupError;
    }
    return snap.ok && setupSnapshotIdentity(snap) === setupErrorRecord ? setupError : "";
  }

  function setupRecord() {
    return readJsonQuiet(joinPath(modelProgressDir(), "setup-state.json"));
  }

  function writeSetupRecord(record) {
    const path = joinPath(modelProgressDir(), "setup-state.json");
    const tmp = path + ".tmp-" + process.pid;
    try {
      fsSync.mkdirSync(modelProgressDir(), { recursive: true });
      fsSync.writeFileSync(tmp, JSON.stringify(record), "utf-8");
      fsSync.renameSync(tmp, path);
      return true;
    } catch (e) {
      console.error("[kb-rag] setup-state write failed:", String(e && e.message || e));
      try { unlinkSync(tmp); } catch (e2) { /* ignore */ }
      return false;
    }
  }

  // 仅当文件仍是修复启动时那一条 pending 才允许用 verified 替换。
  // 先写独立临时文件，最终重读紧挨 rename；读失败/记录消失/内容或元数据变化都按 stale 退出。
  // 注意：fresh→rename 之间仍有极小窗口，这不是跨进程 CAS。install.ps1 仅串行它自己的
  // 安装器（install.lock）；install.sh 与本函数不参与该锁，实际保障范围以回归与发布说明为准。
  function promotePendingSetup(record, expectedPending) {
    const path = joinPath(modelProgressDir(), "setup-state.json");
    const tmp = path + ".tmp-" + process.pid;
    try {
      fsSync.mkdirSync(modelProgressDir(), { recursive: true });
      fsSync.writeFileSync(tmp, JSON.stringify(record), "utf-8");
      const fresh = readSetupRecordSnapshot();
      if (!samePendingSnapshot(fresh, expectedPending)) {
        try { unlinkSync(tmp); } catch (e) { /* ignore */ }
        return "stale";
      }
      fsSync.renameSync(tmp, path);
      return "saved";
    } catch (e) {
      console.error("[kb-rag] setup-state promote failed:", String(e && e.message || e));
      try { unlinkSync(tmp); } catch (e2) { /* ignore */ }
      return "failed";
    }
  }

  function setupBlock(forIngest) {
    if (activeSetup) return "正在安装依赖和两个模型，请保持 DSH 打开。后台任务验收通过后重试。";
    if (forIngest) {
      const install = setupRecord();
      if (install && install.status === "restart" && install.at >= loadedAt) {
        return "独立安装已完成。请完全退出并重开 DSH，在新会话中重试入库。";
      }
      if (activeModelJob && activeModelJob.verifying) {
        return "模型已下载，首次准备正在验收 PDF 入库、混合检索和重排。请等待验收完成；若中断，重试 /kb setup。";
      }
    }
    const lastSetupError = currentSetupError();
    if (lastSetupError) return lastSetupError;
    if (forIngest) {
      const install = setupRecord();
      if (install && install.status === "pending") {
        return "安装尚未通过验收。若安装仍在运行，请等待完成。若已中断或验收失败，重试 /kb setup。";
      }
    }
    if (depStatus.probed && depStatus.missing === null) {
      return "无法启动或检查 Python。请先输入 /kb setup，让安装器检查 DSH 运行时并准备独立环境。";
    }
    if (Array.isArray(depStatus.missing) && depStatus.missing.length) {
      return "缺少 Python 依赖 " + depStatus.missing.join(", ") + "。请先输入 /kb setup 完成安装。";
    }
    return "";
  }

  function startFullSetup(exec) {
    const jobs = jobsService();
    if (!jobs || activeModelJob) return null;
    const state = { id: "" };
    activeSetup = state;
    try {
      state.id = startJobCompat(jobs, {
        kind: "kb-setup", label: "首次安装 · Python 依赖、向量模型、重排模型和 PDF 验收",
        outputLimitBytes: 32768,
        run(job) { return runFullSetup(job, state); },
      }, exec);
      return state.id;
    } catch (e) {
      if (activeSetup === state) activeSetup = null;
      return null;
    }
  }

  function runFullSetup(job, state) {
    const sink = jobSink(job);
    const started = Date.now();
    let cancelled = false, child = null, offset = 0, carry = "", verified = false;
    let stage = "正在检查环境", item = "", last = "";
    const stages = { "1": "定位 Python", "2": "准备独立环境和依赖", "3": "引擎自检",
      "4": "检查宿主环境", "5": "复用当前插件", "5.5": "复用当前技能", "6": "准备向量和重排模型" };
    function log(line) {
      if (line !== last) sink.append(line + "\n", { channel: "log" });
      last = line;
    }
    // 仅读取阶段、包名和固定完成标志。镜像 URL、令牌、用户目录和原始异常不进入会话。
    function consume(raw) {
      const line = raw.trim();
      const step = /^== (1|2|3|4|5|5\.5|6)\/6\b/.exec(line);
      const pkg = /^(Collecting|Downloading|Using cached|Requirement already satisfied:)\s+([a-zA-Z0-9][a-zA-Z0-9_.-]{0,100})(?=[\s(<>=!~\[]|$)/.exec(line);
      const wheel = /^Processing\s+.*[\\/]([a-zA-Z0-9_.]{1,100})-\d[^\s/\\]*\.whl(?:\s|$)/i.exec(line);
      if (line === "KB_RAG_SETUP_OK") verified = true;
      if (step || line.startsWith("== 验收")) {
        stage = step ? stages[step[1]] : "验收临时 PDF 入库、混合检索和重排";
        item = "";
        log(stage);
      } else if (line.startsWith("[加速安装]")) {
        item = line;
        log(line);
      } else if (pkg) {
        item = ({ Collecting: "解析", Downloading: "下载", "Using cached": "复用缓存",
          "Requirement already satisfied:": "已安装" })[pkg[1]] + " " + pkg[2].split(/-\d/)[0];
        log(item);
      } else if (wheel) {
        item = "本地依赖 " + wheel[1];
        log(item);
      } else if (line.startsWith("Installing collected packages:")) {
        item = "安装已下载的依赖";
        log(item);
      } else if (line.startsWith("Offline model:") || line.startsWith("Bundled model:")) {
        item = line.endsWith("embed") ? "校验随包向量模型" : "校验随包重排模型";
        log(item);
      } else if (line.startsWith("模型通道 ")) {
        item = line.includes(" cn") ? "镜像下载" : "自动选择下载源";
        log(item);
      }
    }
    function poll(final) {
      const stream = child.collected && child.collected.stdout;
      if (stream) {
        const read = stream.readFrom(offset);
        offset = read.nextOffset;
        const rows = (carry + (read.text || "")).split(/[\r\n]+/);
        carry = final ? "" : rows.pop().slice(-1024);
        rows.forEach(consume);
      }
      let detail = item;
      if (stage === stages["6"]) {
        for (const role of ["rerank", "embed"]) {
          const p = readJsonQuiet(joinPath(modelProgressDir(), ".kb-rag", "models-" + role + ".progress.json"));
          if (!p || !(Number(p.updated_at) * 1000 >= started)) continue;
          const total = Number(p.total_bytes) || SETUP_ROLES[role].hint;
          detail = (role === "embed" ? "向量" : "重排") + " " + fmtSize(Number(p.bytes) || 0) + "/" + fmtSize(total);
          break;
        }
      }
      sink.updateProgress(stage + (detail ? " · " + detail : "") + " · 已用 " + elapsedShort(Date.now() - started));
    }
    function failure(detail) {
      bindSetupError(detail, readSetupRecordSnapshot());
      sink.updateProgress(detail);
      return { status: cancelled ? "killed" : "failed", detail: detail };
    }
    const done = (async function () {
      try {
        await depsGate;
        if (cancelled) return failure("安装已取消，可重试 /kb setup。");
        for (const d of daemons.values()) {
          if (d.busy || d.pending > 0) return failure("请等正在运行的入库或检索任务结束，再执行 /kb setup。");
        }
        for (const d of daemons.values()) {
          try { d.handle.terminate(); } catch (e) { /* closed */ }
        }
        daemons.clear();
        const argv = process.platform === "win32"
          ? ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", joinPath(ENGINE_DIR, "scripts", "install.ps1"), "-FromDsh"]
          : ["bash", joinPath(ENGINE_DIR, "scripts", "install.sh"), "--from-dsh"];
        child = subprocess.spawn({ argv: argv, cwd: ENGINE_DIR, graceMs: 5000,
          stdio: { stdin: "ignore", stdout: { maxBytes: 4 * 1024 * 1024 }, stderr: { maxBytes: 256 * 1024 } } });
        let exited = null;
        child.done.then(function (out) { exited = out || { exitCode: -1 }; }, function () { exited = { exitCode: -1 }; });
        while (!exited) {
          poll(false);
          await sleep(1000);
        }
        poll(true);
        if (cancelled) return failure("安装已取消，可重试 /kb setup，复用已有缓存。");
        if (exited.exitCode !== 0 || !verified) {
          const summary = readJsonQuiet(joinPath(modelProgressDir(), "logs", "install-summary.json"));
          const errors = summary && Date.parse(summary.finished_at) >= started - 1000 && Array.isArray(summary.failed)
            ? summary.failed : [];
          const error = errors.find(function (e) { return e.tier === "core" || e.tier === "must"; });
          const reasons = {
            "加速安装版依赖安装": "请检查 Windows x64 版 Python 3.12、包完整性、PyMuPDF 系依赖联网安装/镜像回退（或 KB_PYMUPDF_WHEEL_DIR）及模型缓存。",
            "定位 Python": "请检查 DSH 自带的 Python 或安装 Python 3.12。",
            "模型准备": "模型未就绪，请检查网络和模型缓存。",
            "Python 依赖": "依赖安装失败，请检查网络及磁盘空间。",
            "离线检索验收": "临时 PDF 检索未通过，请检查内存和模型文件。",
          };
          const hint = error && Object.hasOwn(reasons, error.name) ? reasons[error.name] : stage + "未通过。";
          return failure(hint + "请查看 kb-rag/logs/install-summary.json，修复后重试 /kb setup。");
        }
        pythonPick = null;
        pythonLogged = false;
        modelProbes.clear();
        const python = await resolvePython();
        const missing = await probeMissing(python);
        depStatus.missing = missing;
        if (!Array.isArray(missing) || missing.length || !["python.txt", "env"].includes(pythonPick && pythonPick.source)) {
          return failure("DSH 无法使用已安装的 Python，请检查 KB_PYTHON 和 python.txt 后重试 /kb setup。");
        }
        if (pythonPick.source === "env" && python !== readFileSync(joinPath(modelProgressDir(), "python.txt"), "utf-8").trim()) {
          return failure("KB_PYTHON 覆盖了刚通过验收的环境。请取消该变量并重启 DSH，再运行 /kb setup。");
        }
        clearSetupError();
        const message = "临时 PDF 入库、混合检索和重排已通过。现在可以导入第一篇 PDF，无需再次重启 DSH。";
        sink.updateProgress("✓ " + message);
        return { status: "completed", detail: message };
      } catch (e) {
        return failure(stage + "失败。请检查安装脚本和宿主运行权限，再执行 /kb setup。");
      } finally {
        if (activeSetup === state) activeSetup = null;
      }
    })();
    return { done: done, readOutput: sink.readOutput, cancel() {
      cancelled = true;
      try { if (child) child.terminate(); } catch (e) { /* closed */ }
    } };
  }

  // ── 后台任务：模型下载 ──────────────────────────────────────────────────────
  // 一个 job 覆盖一个角色的下载：子进程跑 `kb_engine.py models_download`，
  // 这里每 500 ms 读一次进度 JSON，把百分比推给会话头部那一行。
  function startModelDownloadJob(roles, exec, kbRoot) {
    const jobs = jobsService();
    if (jobs === null || (jobOwnerId(exec) === undefined && jobOwnerAgent(exec) === undefined)) return null;
    // 跨会话互斥：完整安装 / 任意模型准备任务进行中，都不再起第二个写共享模型缓存的任务。
    if (activeSetup) return null;
    if (activeModelJob) return activeModelJob.rootKey === normRoot(kbRootPath(kbRoot, exec)) ? activeModelJob.id : null;
    const want = (Array.isArray(roles) ? roles : [roles]).filter(function (r) { return SETUP_ROLES[r] !== undefined; });
    if (want.length === 0) return null;
    const totalBytes = want.reduce(function (n, r) { return n + SETUP_ROLES[r].hint; }, 0);
    const label = "下载 " + want.map(modelNameOf).join(" + ") + " · " + fmtSize(totalBytes);
    const payload = {
      roles: want,
      kb_root: kbRootPath(kbRoot, exec),
      progress_dir: modelProgressDir(),
      mirror: (function () {
        try { return process.env.KB_SETUP_MIRROR || "auto"; } catch (e) { return "auto"; }
      })(),
    };
    const toolCall = (exec && exec.callId !== undefined)
      ? { callId: exec.callId, rootCallId: exec.rootCallId }
      : undefined;
    const cwd = workspaceOf(exec);
    // 修复启动时绑定当时的 pending 快照；之后任何外部写入都会使它失效。
    const pendingIdentity = pendingSnapshotIdentity(readSetupRecordSnapshot());
    const state = { id: "", rootKey: normRoot(payload.kb_root), roles: want.slice(), pendingIdentity };
    activeModelJob = state;
    try {
      const id = startJobCompat(jobs, {
        kind: "kb-setup",
        label: label,
        toolCall: toolCall,
        outputLimitBytes: 8192,
        run(job) { return runModelDownloadJob(job, payload, want, kbRoot, cwd, exec, state); },
      }, exec);
      state.id = id;
      return id;
    } catch (e) {
      // preset 没挂 jobs 控制器 / 并发到上限 / 两套 owner 形态都不认：退回老路径（引擎自己下，只是没有进度）
      if (activeModelJob === state) activeModelJob = null;
      console.error("[kb-rag] 后台下载任务未能启动:", String(e && e.message || e));
      return null;
    }
  }

  function runModelDownloadJob(job, payload, roles, kbRoot, cwd, exec, state) {
    const sink = jobSink(job);
    const started = Date.now();
    let child = null;
    let cancelled = false;
    let cancelReason = "";
    const said = new Set();
    const progressPaths = roles.map(function (r) {
      return joinPath(payload.progress_dir, "models-" + r + ".progress.json");
    });
    const VERIFY_OK = "PDF + embeddings + hybrid search + reranking OK";
    const repairPending = state.pendingIdentity || "";

    function snapshot() {
      let bytes = 0;
      let total = 0;
      const rows = [];
      roles.forEach(function (r, i) {
        const p = readJsonQuiet(progressPaths[i]);
        if (p !== null) {
          bytes += Number(p.bytes) || 0;
          total += Number(p.total_bytes) || 0;
          rows.push({ role: r, data: p });
        } else {
          total += SETUP_ROLES[r].hint;
          rows.push({ role: r, data: null });
        }
      });
      const pct = total > 0 ? Math.min(99, Math.round(bytes * 100 / total)) : 0;
      return { bytes: bytes, total: total, pct: pct, rows: rows };
    }

    // 过期任务只更新自己的任务结果/进度；全局错误仅在状态文件仍是本轮 pending 时绑定写入。
    function rememberRepairFailure(message) {
      if (!repairPending) return false;
      const fresh = readSetupRecordSnapshot();
      if (!samePendingSnapshot(fresh, repairPending)) return false;
      bindSetupError(message, fresh);
      return true;
    }

    function staleRepairOutcome() {
      sink.updateProgress("✗ 首次准备验收结果已过期 · 未写入状态");
      return {
        status: "failed", stale: true,
        detail: "首次准备验收结果已过期，未覆盖当前准备状态；以最新状态文件为准。",
      };
    }

    function repairCancelledOutcome() {
      rememberRepairFailure("首次准备验收已取消，模型已下载但仍待验收；请重试 /kb setup。");
      sink.updateProgress("✗ 首次准备验收已取消 · 未写入新状态");
      return { status: "killed", detail: cancelReason + "；当前准备状态以最新状态文件为准。" };
    }

    function verificationReason(stdout, stderr) {
      const rows = (String(stderr || "") + "\n" + String(stdout || ""))
        .split(/\r?\n/).map(function (s) { return s.trim(); }).filter(function (s) {
          return s.length > 0 && !/^\[kb-rag\]|FutureWarning|warnings\.warn|^Checking (PDF|hybrid)/i.test(s);
        });
      const failed = rows.find(function (s) { return /^Verification failed:/i.test(s); });
      const picked = failed || rows[rows.length - 1] || "";
      return picked.replace(/^Verification failed:\s*/i, "").slice(0, 220);
    }

    const done = (async function () {
      let python = "python";
      try { python = await resolvePython(); } catch (e) { /* 落到裸名，与守护进程同处理 */ }
      try {
        child = subprocess.spawn({
          argv: [python, ENGINE_PATH, "models_download", JSON.stringify(payload), ENGINE_ORIGIN_ARG],
          cwd: cwd,
          stdio: {
            stdin: "ignore",
            stdout: { maxBytes: 1024 * 1024 },
            stderr: { maxBytes: 256 * 1024 },
          },
          graceMs: 5000,
        });
      } catch (e) {
        rememberRepairFailure("模型下载未能启动，首次准备仍待验收；请重试 /kb setup。");
        return { status: "failed", detail: "下载进程启动失败：" + String(e && e.message || e) };
      }
      let exited = null;
      child.done.then(function (out) { exited = out || { exitCode: -1 }; },
        function () { exited = { exitCode: -1 }; });
      sink.updateProgress("▱▱▱▱▱▱▱▱ 0% · 准备下载");
      sink.append("▸ " + roles.map(modelNameOf).join(" + ") + " → " + payload.progress_dir + "\n", { channel: "log" });

      while (exited === null) {
        if (cancelled) {
          try { child.terminate(); } catch (e) { /* ignore */ }
          break;
        }
        await sleep(500);
        const snap = snapshot();
        const attempt = snap.rows.map(function (r) { return r.data && r.data.attempt; }).filter(Boolean)[0] || "";
        const attemptLabel = attempt === "cn" ? "镜像" : (attempt === "direct" ? "直连" : "");
        const waited = elapsedShort(Date.now() - started);
        // 0 字节时不写 "0/95MB"：下载器还没拿到首字节，那个数字只会让人以为卡住了。
        // 这时更需要的是"在试哪条线路 + 等了多久"（直连慢/被墙时用户据此改 HF_ENDPOINT）。
        const line = snap.bytes > 0
          ? setupBar(snap.pct, 8) + " " + snap.pct + "% · " + fmtSize(snap.bytes) + "/" + fmtSize(snap.total) + " · " + waited
          : setupBar(0, 8) + " 0% · " + (attemptLabel.length > 0 ? attemptLabel + " · " : "") + waited;
        sink.updateProgress(line);
        // 明细只在"阶段第一次出现"时写一行：面板是给人看的，别刷屏也不要吃满输出环
        snap.rows.forEach(function (row) {
          const d = row.data;
          const phase = (d && d.phase) ? String(d.phase) : "start";
          const key = row.role + ":" + phase;
          if (said.has(key)) return;
          said.add(key);
          sink.append("  " + row.role + " · " + phase
            + (d && d.attempt ? " · " + d.attempt : "")
            + (d && d.error ? " · ✗ " + String(d.error).slice(0, 160) : "") + "\n", { channel: "log" });
        });
      }
      try { if (typeof child.wait === "function") await child.wait(5000); } catch (e) { /* ignore */ }
      const collected = readCollected(child);
      const lines = String(collected.stdout || "").trim().split("\n").filter(function (s) { return s.trim().length > 0; });
      let parsed = null;
      for (let i = lines.length - 1; i >= 0 && parsed === null; i -= 1) {
        try { parsed = JSON.parse(lines[i]); } catch (e) { parsed = null; }
      }
      if (cancelled) {
        rememberRepairFailure("模型修复已取消，首次准备仍待验收；请重试 /kb setup。");
        return { status: "killed", detail: cancelReason + "（已下载的部分保留，首次准备仍待验收；可重试 /kb setup）" };
      }
      const downloadOk = !!(exited && exited.exitCode === 0 && parsed && parsed.ok === true && parsed.roles
        && roles.every(function (r) { return parsed.roles[r] && parsed.roles[r].ready === true; }));
      if (!downloadOk) {
        const reason = (parsed !== null && parsed.error)
          ? String(parsed.error)
          : (function () {
            const rows = parsed !== null && parsed.roles ? parsed.roles : {};
            const first = Object.keys(rows).map(function (k) { return rows[k].error; }).filter(Boolean)[0];
            return first ? String(first) : "下载失败（未拿到结果）";
          })();
        rememberRepairFailure("模型下载未完成，首次准备仍待验收：" + reason.slice(0, 160) + "；请重试 /kb setup。");
        return {
          status: "failed",
          detail: reason.slice(0, 240)
            + " · 网络中断可重试 /kb setup；直连一直失败就设 HF_ENDPOINT=https://hf-mirror.com 再试",
        };
      }
      invalidateProbe(kbRoot);
      const summary = roles.map(function (r) {
        const one = parsed.roles ? parsed.roles[r] : null;
        return modelNameOf(r) + " " + (one && one.ready ? "就绪" : "未完成");
      }).join(" · ");

      // 普通后台模型下载 / 启动时并非 pending：保持原有普通下载语义。
      if (!repairPending) {
        sink.updateProgress("✓ 100% · 模型已下载");
        return {
          status: "completed",
          detail: "模型已下载：" + summary + " · 用时 " + elapsedShort(Date.now() - started),
          result: JSON.stringify({ ok: true, downloaded: true, roles: parsed.roles || {} }),
        };
      }

      // 下载也经过异步等待：探测前再次确认仍是本轮绑定那条 pending。
      if (activeModelJob !== state) return staleRepairOutcome();
      const beforeProbe = readSetupRecordSnapshot();
      if (!samePendingSnapshot(beforeProbe, repairPending)) return staleRepairOutcome();

      // 首次安装仍 pending：模型文件就绪只是下载成功，必须再看两个角色是否齐全。
      let all = null;
      try { all = await probeModels(kbRoot, exec, true); } catch (e) { all = null; }
      // 异步探测之后、启动验收/写任何状态之前重新读取；其他进程写过的新状态优先。
      if (activeModelJob !== state) return staleRepairOutcome();
      if (cancelled) return repairCancelledOutcome();
      const afterProbe = readSetupRecordSnapshot();
      if (!samePendingSnapshot(afterProbe, repairPending)) return staleRepairOutcome();
      const roleReady = function (r) {
        return !!(all && all.roles && all.roles[r] && all.roles[r].ready === true);
      };
      const missing = ["embed", "rerank"].filter(function (r) { return !roleReady(r); });
      if (missing.length > 0) {
        const msg = "模型已下载（" + summary + "），首次准备仍待验收：缺少 "
          + missing.map(modelNameOf).join("、") + "；请继续 /kb setup " + missing[0] + " 或 /kb setup。";
        bindSetupError(msg, afterProbe);
        sink.updateProgress("✓ 模型已下载 · 首次准备仍待验收（缺少 " + missing.join("、") + "）");
        return {
          status: "completed",
          detail: msg + " · 用时 " + elapsedShort(Date.now() - started),
          result: JSON.stringify({ ok: true, downloaded: true, verified: false, missing: missing }),
        };
      }

      // 两模型均就绪：自动用同一个解释器/环境跑包内真实离线验收（绝不带 --cache）。
      state.phase = "verifying";
      state.verifying = true;
      sink.updateProgress("模型已下载 · 首次准备验收中：临时 PDF 入库、混合检索和重排");
      sink.append("▸ 模型已下载；继续运行 scripts/lib/verify_install.py 验收（无 --cache）\n", { channel: "log" });
      const verifyScript = joinPath(ENGINE_DIR, "scripts", "lib", "verify_install.py");
      let vchild = null;
      try {
        vchild = subprocess.spawn({
          argv: [python, "-B", verifyScript],
          cwd: cwd,
          stdio: {
            stdin: "ignore",
            stdout: { maxBytes: 1024 * 1024 },
            stderr: { maxBytes: 256 * 1024 },
          },
          graceMs: 5000,
        });
        child = vchild;
      } catch (e) {
        state.verifying = false;
        const msg = "模型已下载，但首次准备验收无法启动：" + String(e && e.message || e).slice(0, 120)
          + "；请重试 /kb setup。";
        rememberRepairFailure(msg);
        sink.updateProgress("✗ 模型已下载 · 首次准备验收无法启动");
        return { status: "failed", detail: msg };
      }
      let vExited = null;
      vchild.done.then(function (out) { vExited = out || { exitCode: -1 }; },
        function () { vExited = { exitCode: -1 }; });
      const verifyStarted = Date.now();
      const configuredTimeout = Number(process.env.KB_RAG_VERIFY_TIMEOUT_MS);
      const verifyTimeoutMs = Number.isFinite(configuredTimeout) && configuredTimeout > 0
        ? configuredTimeout : 300000;
      let verifyTimedOut = false;
      while (vExited === null) {
        if (cancelled) {
          try { vchild.terminate(); } catch (e) { /* ignore */ }
          break;
        }
        if (Date.now() - verifyStarted > verifyTimeoutMs) {
          verifyTimedOut = true;
          try { vchild.terminate(); } catch (e) { /* ignore */ }
          break;
        }
        await sleep(100);
      }
      try { if (typeof vchild.wait === "function") await vchild.wait(5000); } catch (e) { /* ignore */ }
      state.verifying = false;
      if (cancelled) return repairCancelledOutcome();
      if (activeModelJob !== state) return staleRepairOutcome();
      if (verifyTimedOut) {
        const msg = "模型已下载，但首次准备验收超时，仍待验收；请重试 /kb setup。";
        rememberRepairFailure(msg);
        sink.updateProgress("✗ 模型已下载 · 首次准备验收超时");
        return { status: "failed", detail: msg };
      }
      const vout = readCollected(vchild);
      const vstdout = String(vout.stdout || "");
      const vstderr = String(vout.stderr || "");
      const verified = !!(vExited && vExited.exitCode === 0 && vstdout.includes(VERIFY_OK));
      if (!verified) {
        let why = verificationReason(vstdout, vstderr);
        if (vExited && vExited.exitCode === 0) {
          why = "脚本成功输出缺失（退出码 0 不代表验收通过）";
        } else if (!why || why.includes(VERIFY_OK)) {
          why = "脚本退出码 " + (vExited ? vExited.exitCode : "?");
        }
        const msg = "模型已下载，但首次准备验收失败：" + why.slice(0, 180) + "；请重试 /kb setup。";
        // 只有本轮 pending 仍是当前记录时才更新全局错误；过期任务不遮挡新状态。
        rememberRepairFailure(msg);
        sink.updateProgress("✗ 模型已下载 · 首次准备验收失败");
        sink.append("▸ 验收脚本退出码 " + (vExited ? vExited.exitCode : "?") + " · " + why.slice(0, 200) + "\n",
          { channel: "log" });
        return { status: "failed", detail: msg.slice(0, 520) };
      }
      // 只允许本轮任务、未取消，且 rename 前最后一次重读仍是同一条 pending 时晋级。
      if (activeModelJob !== state) return staleRepairOutcome();
      if (cancelled) return repairCancelledOutcome();
      const promoted = promotePendingSetup(
        { status: "verified", at: Date.now(), source: "model-repair" }, repairPending);
      if (promoted === "stale") return staleRepairOutcome();
      if (promoted !== "saved") {
        const msg = "模型已下载且首次准备验收已通过，但保存准备状态失败；请重试 /kb setup 完成保存。";
        rememberRepairFailure(msg);
        sink.updateProgress("✗ 验收已通过但状态保存失败 · 仍待保存");
        return { status: "failed", detail: msg };
      }
      clearSetupError();
      invalidateProbe(kbRoot);
      const message = "模型已下载，首次准备已通过 PDF 入库、混合检索和重排验收。现在可以入库。";
      sink.updateProgress("✓ 100% · 首次准备已通过验收");
      return {
        status: "completed",
        detail: message + " · 用时 " + elapsedShort(Date.now() - started),
        result: JSON.stringify({ ok: true, downloaded: true, verified: true,
          source: "model-repair", roles: parsed.roles || {} }),
      };
    })().finally(function () {
      state.verifying = false;
      if (activeModelJob === state) activeModelJob = null;
    });

    return {
      cancel(reason) {
        cancelled = true;
        cancelReason = String(reason || "用户停止");
        try { if (child !== null) child.terminate(); } catch (e) { /* ignore */ }
      },
      done: done,
      readOutput: sink.readOutput,
    };
  }

  // ── 后台任务：入库进度桥（1.8.1：同步路径也覆盖）────────────────────────────
  // 进度有三个来源，全部收敛到**同一个**会话层任务（ctx.jobs）：
  //   ① 同步入库（篇数 ≤ 阈值）：引擎在守护进程里跑，宿主除了最终结果读不到任何东西；
  //   ② 异步入库：引擎 fork 子进程，自己写 <kb>/.kb-jobs/<engine_job>.progress.json；
  //   ③ live_progress_path（本次新增）：宿主指定的文件，①②**都会**写。
  // 每次真实入库先起一个 kind=kb-ingest 的会话层任务，按 500 ms 读 ③：
  //   job.updateProgress(line)          → 会话头部那一行 + 工具卡片里的进度条
  //                                       （客户端半边订阅 ctx.jobs 的 rows[sessionId]）
  //   job.append(text, {channel:'log'}) → 展开面板里的逐篇明细（对模型不可见、不吃 token）
  // 注意：停这个任务只停"显示"，引擎任务继续在后台跑完 —— 所以 detail 里要写清楚。
  function baseNameOf(p) {
    const parts = String(p || "").split(/[\\/]/).filter(function (s) { return s.length > 0; });
    return parts.length > 0 ? parts[parts.length - 1] : String(p || "");
  }

  function ingestLabelOf(args, paths) {
    if (args !== null && typeof args === "object" && args.rebuild === true) return "全量重灌";
    const list = Array.isArray(paths) ? paths : [];
    if (list.length === 0) return "默认收件箱";
    const first = baseNameOf(list[0]);
    return list.length > 1 ? first + " 等 " + list.length + " 个路径" : first;
  }

  /** ETA：分钟 → "12m" / "1h05m"；不足 1 分钟写 "<1m"（不写 0，避免看成已完成）。 */
  function fmtEtaShort(minutes) {
    const m = Math.max(0, Math.round(Number(minutes) || 0));
    if (m < 1) return "<1m";
    if (m < 60) return m + "m";
    return Math.floor(m / 60) + "h" + String(m % 60).padStart(2, "0") + "m";
  }

  /** 跳过数里含"预算用尽"那部分（引擎把这个计数同时记进 skipped 与 deferred）：拆出来才看得懂。 */
  function skippedText(totals) {
    const t = (totals !== null && typeof totals === "object") ? totals : {};
    const skipped = t.skipped || 0;
    const deferred = typeof t.deferred === "number" && t.deferred > 0 ? t.deferred : 0;
    return String(skipped) + (deferred > 0 ? "（其中预算用尽 " + deferred + "）" : "");
  }

  /** 入库结果的统计行（卡片和任务面板共用一套措辞）。 */
  function totalsLineOf(totals) {
    const t = (totals !== null && typeof totals === "object") ? totals : {};
    // 拒绝 = 入库垃圾闸门（空壳 PDF / 错误页 / 拦截页）；与「失败」分开，否则会被当成解析错误。
    const rej = Number(t.rejected) || 0;
    return "新增 " + (t.added || 0) + " / 更新 " + (t.updated || 0)
      + " / 跳过 " + skippedText(t) + " / 失败 " + (t.errors || 0)
      + (rej > 0 ? " / 拒绝 " + rej + "（非正文）" : "");
  }

  /**
   * 进度文件 → 一行给人看的文字。
   * 客户端（lib/client.js）会从这行里解析百分比与「已处理/总数」，所以格式必须稳定：
   *   `<bar> 37% · 45/120 篇 · 3.4 篇/分 · 剩 22m · 论文A.pdf`
   * 没有 total 时省略百分比（客户端画不确定条），但保留已处理篇数。
   */
  function progressLineOf(prog, startedAt, fallbackTotal) {
    const p = (prog !== null && typeof prog === "object") ? prog : {};
    const processed = Math.max(0, Number(p.processed) || 0);
    const total = Math.max(0, Number(p.total) || Number(fallbackTotal) || 0);
    const pct = total > 0 ? Math.min(99, Math.round(processed * 100 / total)) : 0;
    const minutes = Math.max(0, Date.now() - startedAt) / 60000;
    const rate = (processed > 0 && minutes > 0.05) ? processed / minutes : 0;
    const parts = [];
    parts.push(total > 0 ? setupBar(pct, 8) + " " + pct + "%" : setupBar(0, 8));
    parts.push(processed + "/" + (total > 0 ? total : "?") + " 篇");
    if (rate > 0) parts.push(rate.toFixed(1) + " 篇/分");
    if (rate > 0 && total > processed) parts.push("剩 " + fmtEtaShort((total - processed) / rate));
    if (Number(p.errors) > 0) parts.push("✗ " + Number(p.errors));
    const cur = p.current ? String(p.current) : "";
    if (cur.length > 0) parts.push(cur.slice(0, 40));
    return parts.join(" · ");
  }

  /**
   * 起一个会话层进度任务。
   * @returns {{ id: string, livePath: string, end: (resp:any)=>void, fail:(err:any)=>void } | null}
   *   id 会写进工具结果（progress_job），客户端卡片据此精确对上任务；
   *   end() 在引擎调用返回时调用：后台句柄 → 任务继续跑到结果文件出现；终态结果 → 就地收尾。
   */
  function startIngestJob(exec, kind, kbRoot, label) {
    const jobs = jobsService();
    if (jobs === null || (jobOwnerId(exec) === undefined && jobOwnerAgent(exec) === undefined)) return null;
    const rootDir = kbRootPath(kbRoot, exec);
    const livePath = joinPath(rootDir, ".kb-jobs",
      "live-" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8) + ".progress.json");
    const state = { final: null, failed: null, background: false, engineJobId: "" };
    const toolCall = (exec && exec.callId !== undefined)
      ? { callId: exec.callId, rootCallId: exec.rootCallId }
      : undefined;
    let id;
    try {
      id = startJobCompat(jobs, {
        kind: kind,
        label: label,
        ...(toolCall !== undefined ? { toolCall: toolCall } : {}),
        outputLimitBytes: 16384,
        run(job) { return runIngestJob(job, { rootDir: rootDir, livePath: livePath, kind: kind, label: label, state: state }); },
      }, exec);
    } catch (e) {
      // preset 没挂 jobs 控制器 / 并发到上限 / 两套 owner 形态都不认：退回老路径（没有进度条，但入库照常）
      console.error("[kb-rag] 入库进度任务未能启动:", String(e && e.message || e));
      return null;
    }
    return {
      id: String(id),
      livePath: livePath,
      end(resp) {
        if (resp !== null && typeof resp === "object" && resp.background === true) {
          state.background = true;
          state.engineJobId = resp.job_id ? String(resp.job_id) : "";
          return;
        }
        state.final = (resp !== null && typeof resp === "object") ? resp : { ok: true };
      },
      fail(err) { state.failed = err || new Error("ingest failed"); },
    };
  }

  function runIngestJob(job, opts) {
    const sink = jobSink(job);
    const startedAt = Date.now();
    const state = opts.state;
    let cancelled = false;
    let cancelReason = "";
    let lastNote = "";
    const loop = (async function () {
      sink.updateProgress(setupBar(0, 8) + " 准备中 · " + opts.label);
      sink.append("▸ " + opts.label + "（" + opts.kind + "）\n", { channel: "log" });
      for (;;) {
        if (cancelled) {
          return { status: "killed", detail: cancelReason + "（只停显示：引擎任务仍在后台跑，结果用 kb_status / job_output 取）" };
        }
        if (state.failed !== null) {
          const msg = String((state.failed && state.failed.message) || state.failed);
          sink.updateProgress("✗ 失败 · " + msg.slice(0, 60));
          return { status: "failed", detail: msg.slice(0, 300) };
        }
        if (state.final !== null) {
          const resp = state.final;
          if (resp !== null && typeof resp === "object" && resp.ok === false) {
            const msg = String(resp.error || "入库失败");
            sink.updateProgress("✗ 失败 · " + msg.slice(0, 60));
            return { status: "failed", detail: msg.slice(0, 300) };
          }
          const line = totalsLineOf(resp && resp.totals);
          sink.updateProgress("✓ " + setupBar(100, 8) + " 完成 · " + line);
          return {
            status: "completed",
            detail: line + " · 用时 " + elapsedShort(Date.now() - startedAt),
            result: JSON.stringify(resp === null ? {} : resp),
          };
        }
        const prog = readJsonQuiet(opts.livePath);
        if (prog !== null) {
          sink.updateProgress(progressLineOf(prog, startedAt, 0));
          // 明细只在"逐篇数字变了"时写一行：面板是给人看的，别刷屏也不要吃满输出环
          const note = (Number(prog.processed) || 0) + "/" + (Number(prog.total) || "?") + " 篇"
            + (prog.current ? " · " + String(prog.current).slice(0, 60) : "")
            + (Number(prog.errors) > 0 ? " · ✗" + Number(prog.errors) : "");
          if (note !== lastNote) {
            lastNote = note;
            sink.append("  " + note + "\n", { channel: "log" });
          }
        }
        if (state.background === true && state.engineJobId.length > 0) {
          const res = readJsonQuiet(joinPath(opts.rootDir, ".kb-jobs", state.engineJobId + ".result.json"));
          if (res !== null) {
            if (res.status === "error") {
              return { status: "failed", detail: String(res.error || "入库失败").slice(0, 300) };
            }
            const body = (res.result !== null && typeof res.result === "object") ? res.result : {};
            const line = totalsLineOf(body.totals);
            sink.updateProgress("✓ " + setupBar(100, 8) + " 完成 · " + line);
            return {
              status: "completed",
              detail: line + " · 用时 " + elapsedShort(Date.now() - startedAt),
              result: JSON.stringify(body),
            };
          }
        }
        if (Date.now() - startedAt > 6 * 3600 * 1000) {
          return { status: "failed", detail: "进度桥超时（引擎任务可能已退出，用 kb_status 查结果）" };
        }
        await sleep(500);
      }
    })();
    // 终态（completed / failed / killed，含生产方抛错）后删掉本轮 live 进度文件：
    // 每次入库留一个 <kb>/.kb-jobs/live-*.json 会永久累积（engine-audit 复核 C2）。
    // 删不掉（文件不存在 / 被占用 / 权限）一律忽略 —— 卫生问题不能影响入库结果。
    const done = loop.then(function (out) {
      unlinkQuiet(opts.livePath);
      return out;
    }, function (err) {
      unlinkQuiet(opts.livePath);
      throw err;
    });
    return {
      cancel(reason) {
        cancelled = true;
        cancelReason = String(reason || "用户停止");
      },
      done: done,
      readOutput: sink.readOutput,
    };
  }

  function ensureModelDownload(exec, kbRoot, roles) {
    const running = findSessionJob("kb-setup", exec);
    if (running !== null) return running.id;
    return startModelDownloadJob(roles, exec, kbRoot);
  }

  // ── 检索侧门：缺模型就降级（不阻塞），并把下载挂到后台 ──────────────────────
  // 以前缺模型时 get_embedder() 会在引擎里直接下载：一次 kb_search 静默挂 1–3 分钟。
  // 现在先体检（只读），缺 embed → 本次按纯关键词返回；缺 rerank → 本次关精排。
  async function prepareVectorCall(exec, kbRoot, want) {
    const depth = (want && want.depth === "deep") ? "deep" : "quick";
    const out = { mode: want ? want.mode : undefined, rerank: want ? want.rerank : undefined, notice: [], jobId: null };
    const probe = await probeModels(kbRoot, exec);
    if (probe === null || probe.roles === undefined) return out;
    const embed = probe.roles.embed || {};
    const rerank = probe.roles.rerank || {};
    if (embed.ready !== true) {
      out.mode = "keyword";                      // 向量路要 embed；缺模型就只能走 BM25
      out.degraded = true;
      const running = stateOf(exec).setupDeferred || rerank.ready !== true
        ? null : ensureModelDownload(exec, kbRoot, ["embed"]);
      out.jobId = running === null ? null : String(running);
      out.notice.push("**首次准备** · " + describeModel(embed) + " 未下载 → 本次按纯关键词检索返回（不阻塞）。"
        + (out.jobId
          ? "后台下载已开始，进度见会话头部「后台任务」面板（可展开看明细）。"
          : "可用 `/kb setup` 手动开始下载。"));
    }
    const wantRerank = (want && want.rerank !== undefined) ? want.rerank === true : (depth === "deep");
    if (wantRerank && rerank.ready !== true) {
      out.rerank = false;
      out.notice.push("**精排不可用** · " + describeModel(rerank) + " 未下载 → 本次跳过精排（结果仍可用）。"
        + "需要精排时用 `/kb setup rerank`（约 1.1GB）。");
    }
    return out;
  }

  function tagSetup(value, prep) {
    if (value !== null && typeof value === "object" && prep !== null && prep !== undefined) {
      if (Array.isArray(prep.notice) && prep.notice.length > 0) value.__setup = prep.notice.slice();
      if (prep.jobId) value.__setupJob = String(prep.jobId);
      // 提示层据此抑制"向量链路不可用"那条告警：本次降级的原因已经写在首次准备里了。
      if (prep.degraded === true) value.setup_degraded = true;
    }
    return value;
  }

  // 首次准备提示统一在 withNotes 里落地：任何工具、任何分支都带得上。
  function setupNoticeLines(value) {
    if (value === null || typeof value !== "object") return [];
    const lines = Array.isArray(value.__setup) ? value.__setup.slice() : [];
    if (typeof value.__setupJob === "string" && value.__setupJob.length > 0 && lines.length > 0) {
      lines.push("进度任务：`" + value.__setupJob + "`（job_output 可读，wait:true 可等）");
    }
    return lines.filter(function (s) { return typeof s === "string" && s.length > 0; });
  }

  // 按实际安装状态拦截入库，缺模型时只补齐缺失角色。
  async function ingestSetupGate(exec, kbRoot) {
    await depsGate;
    const block = setupBlock(true);
    if (block) return { probe: null, blocked: { setup_required: true, deferred: !activeSetup,
      started: !!activeSetup, job_id: activeSetup ? activeSetup.id : undefined, note: block } };
    const probe = await probeModels(kbRoot, exec);
    if (!probe || !probe.roles || !probe.roles.embed || !probe.roles.rerank) {
      return { probe: null, blocked: { setup_required: true, deferred: true,
        note: "暂时无法确认两个模型的状态。请运行 /kb setup 验收后再入库。" } };
    }
    const missing = ["embed", "rerank"].filter(function (r) { return probe.roles[r].ready !== true; });
    if (missing.length === 0) return { probe: probe, blocked: null };
    const label = missing.map(function (r) { return describeModel(probe.roles[r]); }).join(" + ");
    const running = findSessionJob("kb-setup", exec);
    if (running !== null) {
      return {
        probe: probe,
        blocked: {
          setup_required: true, started: true, job_id: String(running.id),
          note: "首次准备进行中：" + label + " 正在后台下载（进度见会话头部「后台任务」面板）。"
            + "下载完成后重试本次入库；也可以先 job_output(job_id=\"" + running.id + "\", wait=true) 在这里等。",
        },
      };
    }
    const choice = await askSetupOnce(exec, label, missing);
    if (choice === "later") {
      return {
        probe: probe,
        blocked: {
          setup_required: true, deferred: true,
          note: "本次未下载模型，未写入文献库。"
            + "想现在开始可调 `/kb setup`。",
        },
      };
    }
    const jobId = startModelDownloadJob(missing, exec, kbRoot);
    if (jobId === null) {
      return {
        probe: probe,
        blocked: {
          setup_required: true, deferred: true, fallback: true,
          note: "首次入库需要 " + label + "，但当前会话没有可用的后台任务通道"
            + "。请运行随包的安装脚本，完成后重启 DSH。",
        },
      };
    }
    return {
      probe: probe,
      blocked: {
        setup_required: true, started: true, job_id: String(jobId),
        note: "首次使用：已在后台开始下载 " + label + "。"
          + "进度显示在会话头部「后台任务」面板（展开可看逐阶段明细），也可以"
          + " job_output(job_id=\"" + jobId + "\", wait=true) 直接在这里等；"
          + "下载完成后请重试入库。",
      },
    };
  }

  // 下载量最多约 1.2 GB。明确推迟过的会话不重复弹窗，用户可主动 /kb setup。
  async function askSetupOnce(exec, label, missing) {
    const st = stateOf(exec);
    if (st.setupDeferred) return "later";
    const uq = userQuestionsNow();
    if (!uq) return missing.includes("rerank") ? "later" : "download";
    const request = {
      questions: [{
        id: "kb-setup",
        header: "首次准备",
        question: "入库前需要先下载 " + label + "。现在后台下载吗？",
        options: [
          { label: "现在下载（推荐）", description: "只下载缺失的模型，进度显示在会话头部任务面板" },
          { label: "先不下载", description: "本次不入库；库里已有文本仍可用关键词检索" },
        ],
      }],
    };
    if (exec && exec.agent !== undefined) request.agent = exec.agent;
    if (exec && exec.signal !== undefined) request.signal = exec.signal;
    const pending = { pending: true };
    try {
      const asked = (exec && exec.callId !== undefined && typeof uq.askTimed === "function")
        ? uq.askTimed(request, exec.callId, 15000)
        : Promise.race([uq.ask(request), ctx.timeout(15000).then(function () { return pending; })]);
      const answer = await asked;
      if (!answer || answer.pending === true) { st.setupDeferred = true; return "later"; }
      const picked = answer.answers && answer.answers[0] && answer.answers[0].selected && answer.answers[0].selected[0];
      if (typeof picked === "string" && picked.indexOf("现在下载") === 0) return "download";
      st.setupDeferred = true;
      return "later";
    } catch (e) {
      console.error("[kb-rag] setup question failed:", String(e && e.message || e));
      return "later";
    }
  }

  // 引擎把大批入库转后台后：把**同一个**会话层任务 id 交给工具结果/卡片。
  // 任务在调引擎之前就起了（见 startIngestJob）——这里只做 id 投影，不再另起一个任务。
  function attachIngestProgress(resp, tracker) {
    if (tracker === null || resp === null || typeof resp !== "object") return resp;
    if (resp.background !== true) return resp;   // 已完成的入库结果：卡片照常显示 totals
    resp.progress_job = tracker.id;
    return resp;
  }

  // 首次准备的结果卡（模型下载中/用户选了稍后）：kb_ingest 被门挡住时就是整份结果。
  const renderSetupRequired = (value) => {
    const lines = [];
    lines.push("**首次准备 · 本次没有入库**"
      + (value.deferred === true ? "" : "（等待模型就绪）"));
    if (value.note) lines.push(String(value.note));
    if (value.job_id) lines.push("进度任务：`" + String(value.job_id) + "`");
    lines.push("");
    lines.push("模型下载是**一次性**的：装好之后入库/检索都不再需要联网。");
    return [{ type: "text", text: lines.join("\n") }];
  };


  // 启动时自动检测 Python 依赖（pymupdf / faiss-cpu / sentence-transformers / torch）。
  // 探测用 importlib.util.find_spec 一次性拿完整缺失清单（裸 import 链会在首个缺失处中断，只能看到一个）。
  // 默认只在宿主日志打印安装命令；设置环境变量 KB_AUTO_PIP=1 时自动执行 pip 安装（固定 argv，不进 shell）。
  // depsGate：首次工具调用先等探测/自动安装结束；确认缺失时直接返回可操作的错误，而不是让引擎子进程反复崩。
  const depStatus = { probed: false, missing: null, python: null };
  let depsGateResolve = null;
  const depsGate = new Promise(function (resolve) { depsGateResolve = resolve; });
  const autoPipEnabled = function () {
    try { return typeof process !== "undefined" && process.env && process.env.KB_AUTO_PIP === "1"; }
    catch (e) { return false; }
  };

  const DEP_PROBE_CODE = "import importlib.util, json; print(json.dumps([p for m, p in "
    + "(('fitz','pymupdf'),('faiss','faiss-cpu'),('sentence_transformers','sentence-transformers'),('torch','torch'),('numpy','numpy'),('PIL','Pillow'))"
    + " if importlib.util.find_spec(m) is None]))";

  function readCollected(handle) {
    const out = { stdout: "", stderr: "" };
    try { if (handle.collected.stdout !== undefined) out.stdout = handle.collected.stdout.readFrom(0).text; } catch (e) { /* ignore */ }
    try { if (handle.collected.stderr !== undefined) out.stderr = handle.collected.stderr.readFrom(0).text; } catch (e) { /* ignore */ }
    return out;
  }

  // resolvePython / pythonResolveWith 在上面的「DSH 收件箱」一节（与 dshHomeDir 同处），
  // 依赖探测、KB_AUTO_PIP、守护进程、models_download 共用同一个结果。

  async function probeMissing(python) {
    let handle;
    try {
      handle = subprocess.spawn({
        argv: [python, "-c", DEP_PROBE_CODE],
        cwd: ENGINE_DIR,
        stdio: { stdin: "ignore", stdout: { maxBytes: 65536 }, stderr: { maxBytes: 16384 } },
        graceMs: 5000,
      });
    } catch (e) {
      console.error("[kb-rag] dependency probe failed to spawn:", String(e && e.message || e));
      return null;
    }
    const out = await handle.done;
    if (out.exitCode !== 0) return null;
    try {
      return JSON.parse(readCollected(handle).stdout.trim().split("\n").pop());
    } catch (e) {
      return null;
    }
  }

  async function ensurePythonDeps() {
    const python = await resolvePython();
    const missing = await probeMissing(python);
    depStatus.probed = true;
    if (missing === null) {
      console.error("[kb-rag] dependency probe inconclusive; use /kb setup");
      return;
    }
    depStatus.missing = missing;
    if (missing.length === 0) {
      console.log("[kb-rag] Python dependencies OK");
      return;
    }
    const installCmd = "\"" + python + "\" -m pip install --disable-pip-version-check " + missing.join(" ");
    if (!autoPipEnabled()) {
      console.error("[kb-rag] Python dependencies missing: " + missing.join(", "));
      console.error("[kb-rag] Install with: " + installCmd);
      console.error("[kb-rag] (or set KB_AUTO_PIP=1 and restart DSH to let the plugin install them;"
        + " DSH-only machines: run the bundled installer — it builds <DSH_HOME>/kb-rag/venv and writes python.txt;"
        + " see docs/INSTALL.md)");
      return;
    }
    console.log("[kb-rag] KB_AUTO_PIP=1 — auto-installing: " + missing.join(", "));
    let handle;
    try {
      handle = subprocess.spawn({
        argv: [python, "-m", "pip", "install", "--disable-pip-version-check"].concat(missing),
        cwd: ENGINE_DIR,
        stdio: { stdin: "ignore", stdout: { maxBytes: 1024 * 1024 }, stderr: { maxBytes: 1024 * 1024 } },
        graceMs: 1800000,
      });
    } catch (e) {
      console.error("[kb-rag] auto pip install failed to spawn:", String(e && e.message || e));
      return;
    }
    const out = await handle.done;
    if (out.exitCode !== 0) {
      const err = readCollected(handle).stderr;
      console.error("[kb-rag] auto pip install failed (exit " + out.exitCode + "): " + String(err).trim().slice(-500));
      return;
    }
    const still = await probeMissing(python);
    depStatus.missing = Array.isArray(still) ? still : missing;
    if (depStatus.missing.length === 0) console.log("[kb-rag] auto pip install OK — dependencies ready");
    else console.error("[kb-rag] still missing after install: " + depStatus.missing.join(", ") + " — manual: " + installCmd);
  }

  ensurePythonDeps().catch(function (e) {
    depStatus.probed = true;
    console.error("[kb-rag] dependency check error:", String(e));
  }).then(function () {
    if (depsGateResolve !== null) depsGateResolve();
  });


  // ── 共享数据根：自动选盘和首次初始化只由 Python 引擎负责 ─────────────────────
  // 顺序：单次 kb_root > KB_RAG_ROOT > config.kb_root > <config.data_root>/kb > 推荐默认。
  // Node 不再用 statfs 猜盘类型。状态查询只读已有配置或调用 root show；
  // 普通工具需要首次初始化时调用 root ensure，失败则提示重试，不静默起第二个库。
  const ROOT_CONFIG_VERSION = 1;

  function kbHomeExpand(raw) {
    const s = String(raw === undefined || raw === null ? "" : raw).trim();
    if (!s) return "";
    if (s === "~") return os.homedir();
    if (s.startsWith("~/") || s.startsWith("~\\")) return joinPath(os.homedir(), s.slice(2));
    return s;
  }

  function kbHomeResolve(raw, baseDir) {
    const s = kbHomeExpand(raw);
    if (!s) return "";
    return resolvePath(baseDir || process.cwd(), s);
  }

  function rootConfigPath() {
    let override = "";
    try { override = String(process.env.KB_RAG_CONFIG || "").trim(); } catch (e) { override = ""; }
    if (override) return kbHomeResolve(override, process.cwd());
    if (process.platform === "win32") {
      const base = process.env.LOCALAPPDATA || joinPath(os.homedir(), "AppData", "Local");
      return joinPath(base, "kb-rag", "config.json");
    }
    const xdg = String(process.env.XDG_CONFIG_HOME || "").trim();
    const base = xdg ? kbHomeResolve(xdg, process.cwd()) : joinPath(os.homedir(), ".config");
    return joinPath(base, "kb-rag", "config.json");
  }

  function readRootConfig() {
    const cfgPath = rootConfigPath();
    if (!existsSync(cfgPath)) return { cfg: {}, exists: false, error: "" };
    try {
      const text = String(readFileSync(cfgPath, "utf-8")).replace(/^\uFEFF/, "");
      const raw = JSON.parse(text);
      if (raw === null || typeof raw !== "object" || Array.isArray(raw)) throw new Error("top-level JSON must be an object");
      const ver = raw.version === undefined ? ROOT_CONFIG_VERSION : raw.version;
      if (ver !== ROOT_CONFIG_VERSION) throw new Error("unsupported version " + JSON.stringify(ver));
      return { cfg: raw, exists: true, error: "" };
    } catch (e) {
      return { cfg: {}, exists: true, error: String(e && e.message || e).slice(0, 200) };
    }
  }

  async function runRootCommand(action, payload, exec) {
    let python = "python";
    try { python = await resolvePython(exec); } catch (e) { python = "python"; }
    let handle = null;
    try {
      handle = subprocess.spawn({
        argv: [python, ENGINE_PATH, "root", String(action), JSON.stringify(payload || {}), ENGINE_ORIGIN_ARG],
        cwd: workspaceOf(exec || {}),
        stdio: {
          stdin: "ignore",
          stdout: { maxBytes: 1024 * 1024 },
          stderr: { maxBytes: 256 * 1024 },
        },
        graceMs: 3000,
      });
    } catch (e) {
      return { ok: false, unavailable: true,
        error: "无法启动 Python 引擎：" + String(e && e.message || e).slice(0, 200) };
    }
    let out = null;
    try { out = await handle.done; } catch (e) { out = { exitCode: 1 }; }
    const collected = readCollected(handle);
    let resp = null;
    for (const line of String(collected.stdout || "").split(/\r?\n/)) {
      const t = line.trim();
      if (t.length === 0 || t[0] !== "{") continue;
      try { resp = JSON.parse(t); } catch (e) { /* skip non-protocol line */ }
    }
    if (resp === null || typeof resp !== "object") {
      const tail = String(collected.stderr || "").trim().slice(-180);
      return { ok: false, unavailable: true,
        error: "Python 引擎未返回数据根状态（退出码 " + String(out && out.exitCode) + "）"
          + (tail ? "：" + tail : "") };
    }
    if (resp.ok !== true) return Object.assign({}, resp, { ok: false });
    return resp;
  }

  function rootFields(raw) {
    return {
      ok: raw.ok !== false,
      configPath: String(raw.config_path || rootConfigPath()),
      configExists: raw.config_exists === true,
      configError: String(raw.config_error || ""),
      dataRoot: String(raw.data_root || ""),
      dataRootSource: String(raw.data_root_source || ""),
      kbRoot: String(raw.kb_root || ""),
      kbRootSource: String(raw.kb_root_source || ""),
      hfHubCache: String(raw.hf_hub_cache || ""),
      hfHubCacheSource: String(raw.hf_hub_cache_source || ""),
      recommendedDataRoot: raw.recommended_data_root ? String(raw.recommended_data_root) : "",
      warnings: Array.isArray(raw.warnings) ? raw.warnings.map(String) : [],
      created: raw.created === true,
    };
  }

  // 已有完整配置时的纯本地只读解析；缺字段才回退引擎，避免每次调用都起子进程或扫盘。
  function settingsFromExistingConfig(loaded, exec) {
    if (!loaded || !loaded.exists || loaded.error) return null;
    const cfg = loaded.cfg || {};
    const cfgPath = rootConfigPath();
    const cfgDir = dirnamePath(cfgPath);
    let dataRootCfg = "";
    let kbRoot = "", kbRootSource = "";
    let envRoot = "";
    try { envRoot = String(process.env.KB_RAG_ROOT || "").trim(); } catch (e) { envRoot = ""; }
    if (envRoot) {
      kbRoot = kbHomeResolve(envRoot, workspaceOf(exec || {}));
      kbRootSource = "env:KB_RAG_ROOT";
    } else if (typeof cfg.kb_root === "string" && cfg.kb_root.trim()) {
      kbRoot = kbHomeResolve(cfg.kb_root, cfgDir);
      kbRootSource = "config:kb_root";
    }
    if (typeof cfg.data_root === "string" && cfg.data_root.trim()) {
      dataRootCfg = kbHomeResolve(cfg.data_root, cfgDir);
      if (!kbRoot) { kbRoot = joinPath(dataRootCfg, "kb"); kbRootSource = "config:data_root"; }
    }
    // 配置缺少 data_root/hf 推导字段时不猜，回退只读 root show 由引擎补齐推荐值。
    if (!kbRoot || !dataRootCfg) return null;
    let hf = "", hfSource = "";
    const envHub = String(process.env.HF_HUB_CACHE || "").trim();
    const envHub2 = String(process.env.HUGGINGFACE_HUB_CACHE || "").trim();
    const envHome = String(process.env.HF_HOME || "").trim();
    if (envHub) { hf = kbHomeResolve(envHub, process.cwd()); hfSource = "env:HF_HUB_CACHE"; }
    else if (envHub2) { hf = kbHomeResolve(envHub2, process.cwd()); hfSource = "env:HUGGINGFACE_HUB_CACHE"; }
    else if (envHome) { hf = joinPath(kbHomeResolve(envHome, process.cwd()), "hub"); hfSource = "env:HF_HOME"; }
    else if (typeof cfg.hf_hub_cache === "string" && cfg.hf_hub_cache.trim()) {
      hf = kbHomeResolve(cfg.hf_hub_cache, cfgDir); hfSource = "config:hf_hub_cache";
    } else {
      hf = joinPath(dataRootCfg, "models", "huggingface", "hub"); hfSource = "config:data_root";
    }
    const dataRoot = dataRootCfg;
    return {
      ok: true, configPath: cfgPath, configExists: true, configError: "",
      dataRoot: dataRoot, dataRootSource: dataRootCfg ? "config:data_root" : "",
      kbRoot: kbRoot, kbRootSource: kbRootSource,
      hfHubCache: hf, hfHubCacheSource: hfSource,
      recommendedDataRoot: "", warnings: [], created: false,
    };
  }

  async function rootStatusInfo(exec) {
    const cfgPath = rootConfigPath();
    const loaded = readRootConfig();
    if (loaded.exists && loaded.error) {
      const warning = "配置文件无法解析，未覆盖：" + loaded.error;
      return { ok: false, configPath: cfgPath, configExists: true, configError: loaded.error,
        dataRoot: "", kbRoot: "", hfHubCache: "", warnings: [warning], error: warning };
    }
    if (loaded.exists) {
      const local = settingsFromExistingConfig(loaded, exec);
      if (local) return local;
    }
    const raw = await runRootCommand("show", {}, exec);
    if (!raw.ok) {
      return { ok: false, unavailable: true, configPath: cfgPath, configExists: false,
        dataRoot: "", kbRoot: "", hfHubCache: "", warnings: [],
        error: "尚未初始化，请执行 /kb setup" };
    }
    return rootFields(raw);
  }

  function rootInitFailure(detail) {
    return new Error("共享数据根初始化失败：" + String(detail || "未知错误").slice(0, 260)
      + "。请执行 /kb setup 完成初始化后重试。");
  }

  async function resolveKbRootPreference(explicit, exec) {
    const raw = typeof explicit === "string" ? explicit.trim() : "";
    if (raw) return kbHomeResolve(raw, workspaceOf(exec));
    const env = String(process.env.KB_RAG_ROOT || "").trim();
    if (env) return kbHomeResolve(env, workspaceOf(exec));
    const cfgPath = rootConfigPath();
    const loaded = readRootConfig();
    if (loaded.exists && loaded.error) {
      throw new Error("共享配置文件无法解析，未覆盖原文件：" + loaded.error
        + "。请修复 " + cfgPath + " 后重试，或执行 /kb setup。");
    }
    if (loaded.exists) {
      const local = settingsFromExistingConfig(loaded, exec);
      if (local && local.kbRoot) return local.kbRoot;
    }
    // 无配置或配置缺少可推导字段：由引擎 root ensure 做唯一首次初始化。
    const rawInfo = await runRootCommand("ensure", {}, exec);
    if (!rawInfo.ok) throw rootInitFailure(rawInfo.error);
    const info = rootFields(rawInfo);
    if (!info.kbRoot) throw rootInitFailure("引擎未返回 kb_root");
    return info.kbRoot;
  }

  const kbRootOf = async (args, exec) => resolveKbRootPreference(args && args.kb_root, exec);

  // 宿主对 output.schema = {type:"json"} 做无损序列化；对象里带 undefined 值会导致
  // 整个工具调用失败（"value is not lossless JSON"）。这里递归剔除 undefined，
  // 与 JSON.stringify 的语义一致（对象属性丢弃、数组元素转 null）。
  const dropUndefined = (v) => {
    if (Array.isArray(v)) return v.map(dropUndefined);
    if (v && typeof v === "object") {
      const o = {};
      for (const k of Object.keys(v)) {
        if (v[k] !== undefined) o[k] = dropUndefined(v[k]);
      }
      return o;
    }
    return v;
  };
  // 软关闭（/kb off）时，15 个工具都返回同一个 {ok:true, kb_rag_disabled:true, scope, note} 壳。
  // 不统一拦的话：统计显示成"0 文档"、入库显示"完成 0/0/0"、检索显示"没有返回片段"——
  // 把"已关闭"误报成"空库/无结果"，用户会照着这个结论去排查一个不存在的故障。
  const closedBlock = (value) => [{
    type: "text",
    text: "**kb-rag 已关闭**" + (value.scope ? "（范围 " + String(value.scope) + "）" : "")
      + " —— " + String(value.note || "库内检索与统计均已停用，用 `/kb on` 开启。"),
  }];

  const renderJson = (_args, value) => {
    if (value !== null && typeof value === "object" && value.kb_rag_disabled === true) return closedBlock(value);
    return [{ type: "text", text: JSON.stringify(dropUndefined(value)) }];
  };

  // 大批量入库：引擎已转后台，返回的是 job 句柄而不是入库结果——不能按入库结果渲染。
  const renderIngestAsync = (_args, value) => {
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    if (value.kb_rag_disabled === true) return closedBlock(value);
    const jobId = value.job_id ? String(value.job_id) : "";
    const lines = [];
    lines.push("**已转入后台处理**" + (jobId.length > 0 ? " · job_id " + jobId : ""));
    if (typeof value.pending_files === "number") lines.push("待处理文件 " + value.pending_files + " 篇");
    if (value.progress_job) {
      lines.push("**实时进度**：工具卡片里有进度条（百分比 · 已处理/总数 · 速率 · 当前文件，随入库实时走）；"
        + "会话头部「后台任务」面板可展开看逐篇明细，或 job_output(job_id=\"" + String(value.progress_job) + "\", wait=true)。");
    }
    if (value.note) lines.push(String(value.note));
    // 引擎的 note 通常已经带了 kb_status 指引，此时不要再重复一遍；
    // 有进度任务（progress_job）时也跳过：答案就在 job_output 里，两条指引并列只会让人不知道听谁。
    const noteHasHint = typeof value.note === "string" && value.note.indexOf("kb_status") >= 0;
    if (!noteHasHint && !value.progress_job) {
      lines.push("");
      lines.push("用 kb_status(job_id=\"" + jobId + "\") 轮询进度；宿主调用超时不会中断后台任务，结果在完成时返回 totals。");
    }
    return [{ type: "text", text: lines.join("\n") }];
  };

  // 元数据刷新（metadata_only）：只更新 docs 的元数据字段，totals 里是 meta_updated 系列，
  // 没有 added/updated/chunks/vectors——按入库结果渲染会显示成"什么都没做"，必须单独渲染。
  const renderMetaRefresh = (_args, value) => {
    if (value !== null && typeof value === "object" && value.kb_rag_disabled === true) return closedBlock(value);
    const totals = value.totals || {};
    const files = Array.isArray(value.files) ? value.files : [];
    const lines = [];
    lines.push("**元数据刷新完成** · 已刷新 " + (totals.meta_updated || 0) + " 篇"
      + "（其中 " + (totals.meta_changed || 0) + " 篇内容有变化）");
    const extra = [];
    if (totals.changed) extra.push("跳过（文件内容已变，需正常入库）" + totals.changed + " 篇");
    if (totals.not_indexed) extra.push("未入库 " + totals.not_indexed + " 篇");
    if (totals.errors) extra.push("失败 " + totals.errors + " 篇");
    if (extra.length > 0) lines.push(extra.join(" · "));
    const totalMs = typeof value.ms === "number" ? value.ms : 0;
    lines.push("总耗时 " + (totalMs >= 1000 ? (totalMs / 1000).toFixed(1) + "s" : totalMs + "ms")
      + " · 未重切块、未重嵌入");
    if (files.length > 0) {
      lines.push("");
      lines.push("**最近刷新（滚动）**");
      files.slice(-8).forEach(function (f) {
        const nm = String(f.path || "").split(/[\\/]/).pop();
        const bits = [f.status || ""];
        if (f.changed === true) bits.push("有变化");
        if (f.doi) bits.push("doi " + String(f.doi));
        if (typeof f.ms === "number") bits.push(f.ms + "ms");
        lines.push("· " + nm + " · " + bits.filter(Boolean).join(" · "));
      });
    }
    return [{ type: "text", text: lines.join("\n") }];
  };

  // 入库/Zotero 迁移：紧凑滚动视图——总览一行 + 最近 N 条（文件名 + 耗时），不甩大 JSON。
  const renderIngest = (_args, value) => {
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    if (value.kb_rag_disabled === true) return closedBlock(value);
    // 首次准备：入库被门挡住时整份结果就是这个说明（没有 totals，别渲染成"入库完成 0 篇"）。
    if (value.setup_required === true) return renderSetupRequired(value);
    if (value.background === true || (value.job_id !== undefined && value.status === "running" && value.totals === undefined)) {
      return renderIngestAsync(_args, value);
    }
    if (value.mode === "metadata_only") return renderMetaRefresh(_args, value);
    // Zotero 预演（dry_run）：引擎返回 candidates + 全部候选清单，totals 全 0——
    // 按入库结果渲染会显示成"入库完成 新增 0…"，看起来像什么都没干。
    if (value.dry_run === true) {
      const cands = Array.isArray(value.files) ? value.files : [];
      const n = typeof value.candidates === "number" ? value.candidates : cands.length;
      const dry = [];
      dry.push("**Zotero 预演**（dry_run，未写入库）· 候选 " + n + " 篇");
      if (value.zotero_db) dry.push("zotero.sqlite：" + String(value.zotero_db));
      const missing = cands.filter(function (f) { return f.status === "missing"; }).length;
      if (missing > 0) dry.push("附件缺失（正常跳过）" + missing + " 篇");
      if (cands.length > 0) {
        dry.push("");
        dry.push("**候选（前 8 条）**");
        cands.slice(0, 8).forEach(function (f) {
          const nm = String(f.path || "").split(/[\\/]/).pop();
          const bits = [f.year ? String(f.year) : null, f.status || null].filter(Boolean).join(" · ");
          dry.push("· " + nm + (bits.length > 0 ? " · " + bits : ""));
        });
        if (n > cands.length) dry.push("…另 " + (n - cands.length) + " 篇");
      }
      dry.push("");
      dry.push("去掉 dry_run 即执行真实迁移；大批量会自动转后台，用 kb_status 轮询。");
      return [{ type: "text", text: dry.join("\n") }];
    }
    const totals = value.totals || {};
    const files = Array.isArray(value.files) ? value.files : [];
    const lines = [];
    lines.push("**入库完成** · 新增 " + (totals.added || 0) + " / 更新 " + (totals.updated || 0)
      + " / 跳过 " + skippedText(totals) + " / 重复 " + (totals.duplicates || 0)
      + " / 失败 " + (totals.errors || 0)
      + ((Number(totals.rejected) || 0) > 0 ? " / 拒绝 " + totals.rejected + "（非正文）" : ""));
    const totalMs = typeof value.ms === "number" ? value.ms : 0;
    lines.push("总耗时 " + (totalMs >= 1000 ? (totalMs / 1000).toFixed(1) + "s" : totalMs + "ms")
      + (value.embedding ? " · " + value.embedding : "")
      + (typeof totals.chunks === "number" ? " · " + totals.chunks + " 块 / " + (totals.vectors || 0) + " 向量" : ""));
    // 「N 块 / 0 向量」必须给原因：以前只有 embedding=null，用户看不出向量根本没建，
    // 也不知道检索已经退化成纯关键词（issue #2）。
    if (value.embedding_error) {
      lines.push("⚠ 未建向量（嵌入模型不可用：" + String(value.embedding_error).slice(0, 160)
        + "）—— 本次只建了关键词索引，检索会降级为纯关键词。修好环境后重跑 kb_ingest 即可补齐缺失向量（无需全量重建）。");
    }
    if (files.length > 0) {
      lines.push("");
      lines.push("**最近入库（滚动）**");
      const tail = files.slice(-8).reverse();
      tail.forEach(function (f) {
        const name = String(f.path || "").split(/[\\/]/).pop();
        const icon = f.status === "added" ? "✓" : (f.status === "skipped" ? "·" : (f.status === "duplicate" ? "≈" : (f.status === "error" || f.status === "missing" ? "✗" : "·")));
        const ms = typeof f.ms === "number" ? f.ms : 0;
        // 失败/缺失要给出原因：只显示"✗ 文件"会让用户完全不知道下一步该做什么
        const why = (f.status === "error" || f.status === "missing")
          ? (f.error ? " · " + String(f.error).slice(0, 160) : "")
          : (f.note && f.status === "changed" ? " · " + String(f.note).slice(0, 120) : "");
        lines.push(icon + " " + name + " · " + ms + "ms" + why);
      });
      const totalN = typeof value.files_total === "number" ? value.files_total : files.length;
      if (files.length > tail.length) lines.push("（共 " + totalN + " 个文件，仅显示最近 " + tail.length + " 条；完整统计见 kb_stats）");
    }
    if (value.note) lines.push(String(value.note));
    return [{ type: "text", text: lines.join("\n") }];
  };

  const renderLibrary = (_args, value) => {
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    if (value.ok === false) return [{ type: "text", text: "**目录树构建失败** · " + String(value.error || "unknown") }];
    const lines = [];
    const action = value.action || "build";
    const doms = value.domains || {};
    const keys = Object.keys(doms);
    if (action === "plan" || action === "stats") {
      lines.push("**文献目录预览** · " + (value.docs || 0) + " 篇 · " + keys.length + " 个领域 · 未归类 " + (value.uncategorized || 0));
    } else {
      lines.push("**文献目录已生成** · " + (value.placed || 0) + " 篇 · " + keys.length + " 个领域 · 未归类 " + (value.uncategorized || 0)
        + " · 落位 " + JSON.stringify(value.place_mode || {}) + " · " + (value.ms || 0) + " ms");
      if (value.target) lines.push("- 目录：" + value.target);
      if (value.catalog_html) lines.push("- 目录页：" + value.catalog_html);
      if (value.index_csv) lines.push("- 索引表：" + value.index_csv);
      if (Array.isArray(value.pruned) && value.pruned.length) lines.push("- 清理上次残留：" + value.pruned.length + " 个");
    }
    const rows = keys.map((k) => {
      const d = doms[k] || {};
      const subs = Object.keys(d.subdomains || {}).map((x) => x + "(" + d.subdomains[x] + ")").join("、");
      return "| " + (d.label || k) + " | " + (d.count || 0) + " | " + subs + " |";
    });
    if (rows.length) {
      lines.push("", "| 领域 | 篇数 | 子领域 |", "|---|---:|---|");
      for (const r of rows) lines.push(r);
    }
    const skipped = Array.isArray(value.skipped) ? value.skipped : [];
    const skippedTotal = typeof value.skipped_total === "number" ? value.skipped_total : skipped.length;
    if (skippedTotal > 0) {
      lines.push("", "**未纳入 " + skippedTotal + " 个**（前 5 个）：");
      for (const s of skipped.slice(0, 5)) {
        lines.push("- " + String(s.path || "").split(/[\\/]/).pop() + " · " + String(s.reason || ""));
      }
    }
    if (Number(value.failed_place) > 0) {
      lines.push("", "⚠ 落位失败 " + value.failed_place + " 篇（原因见上方；旧副本已保留）。");
    }
    return [{ type: "text", text: lines.join("\n") }];
  };

  const renderStats = (_args, value) => {
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    // 软关闭时 wrapper 只回 {ok, kb_rag_disabled, scope, note}，没有 docs/chunks/vectors。
    // 以前直接落到统计行，渲染成"0 文档 / 0 块 / 0 向量"——把"已关闭"谎报成"空库"，最误导的一种输出。
    if (value.kb_rag_disabled === true) return closedBlock(value);
    const lines = [];
    lines.push("**知识库统计** · " + (value.docs || 0) + " 文档 / " + (value.chunks || 0) + " 块 / " + (value.vectors || 0) + " 向量");
    if (value.db) lines.push("数据库：" + value.db);
    // kb_root 回显：多会话/多工作区时，“这个统计到底算的是哪个库”必须一眼可见。
    // 实测踩过：入库写到父目录 workspace\.kb（483 篇），stats 读的是仓库 .kb（6 篇）。
    if (value.kb_root) lines.push("库根：" + value.kb_root);
    // 模型缓存预检：README 承诺"没下载会说明"，但引擎早就在 stats 里回了 models，
    // 渲染层一直没输出，用户只能看到第一次检索莫名等十几秒。
    const models = value.models !== null && typeof value.models === "object" ? value.models : null;
    if (models !== null) {
      const bits = [];
      [["embed", "嵌入"], ["rerank", "精排"]].forEach(function (kv) {
        const m = models[kv[0]];
        if (m === null || typeof m !== "object") return;
        const label = kv[1] + " " + (m.name || "?");
        if (m.installed === true) bits.push(label + " ✓");
        else if (m.partial === true) bits.push(label + " ⚠ 下载不完整（重跑安装器或删缓存后重试）");
        else bits.push(label + " ✗ 未下载（`/kb setup` 可后台下载）");
      });
      if (bits.length > 0) lines.push("模型缓存：" + bits.join(" · "));
    }
    // 首次准备：还缺什么、多大、有没有在下载 —— 它决定第一次入库/检索会不会卡。
    const setup = value.models_setup !== null && typeof value.models_setup === "object" ? value.models_setup : null;
    if (setup !== null) {
      const roles = setup.roles || {};
      const missing = ["embed", "rerank"].filter(function (r) { return roles[r] && roles[r].ready !== true; });
      if (missing.length > 0) {
        const detail = missing.map(function (r) { return (roles[r].label || r) + " " + describeModel(roles[r]); }).join(" · ");
        lines.push("**首次准备** · 还缺 " + detail + "（共 " + fmtSize(setup.missing_bytes) + "）"
          + (setup.downloading.length > 0
            ? " · 正在后台下载（进度见会话头部「后台任务」）"
            : " · `/kb setup` 后台下载，或直接入库/检索时会先问你一次"));
      }
    }
    // 向量链路状态：缺失向量是"检索退化成纯关键词"的直接信号，以前完全没渲染（issue #2）
    if (typeof value.embedding === "string" && value.embedding.length > 0) lines.push("嵌入模型：" + value.embedding);
    if (value.embedding_error) lines.push("⚠ 嵌入模型加载失败：" + String(value.embedding_error).slice(0, 160));
    // 计算设备：装了 GPU 却没吃上、或 OOM 已回退 CPU —— 这两种情况以前完全看不出来
    const dev = value.device !== null && typeof value.device === "object" ? value.device : null;
    if (dev !== null) {
      const bits = [];
      if (dev.embed_device) bits.push("嵌入=" + dev.embed_device);
      if (dev.rerank_device) bits.push("精排=" + dev.rerank_device);
      if (dev.gpu) bits.push(dev.gpu);
      if (dev.cuda_available === false) bits.push("CUDA 不可用（torch " + (dev.torch || "?") + "）→ 装 CUDA 版 torch 可加速");
      else if (dev.cuda_available === true && !dev.embed_device) bits.push("CUDA 可用（模型未加载）");
      if (dev.note) bits.push(dev.note);
      if (bits.length > 0) lines.push("计算设备：" + bits.join(" · "));
    }
    const health = value.health && typeof value.health === "object" ? value.health : null;
    if (health !== null && (Number(health.missing_vecs) > 0 || Number(health.orphan_chunks) > 0)) {
      lines.push("⚠ 索引不完整：缺失向量 " + (health.missing_vecs || 0) + " 块 · 孤儿分块 " + (health.orphan_chunks || 0)
        + " —— 缺失向量的分块不参与向量检索；重跑 kb_ingest 可补齐，或用 kb_ingest(rebuild=true) 全量重灌。");
    }
    // 整篇不可检索：这些文档在搜索里等于不存在，以前完全没有信号（References 判定误吞正文的后果）
    if (health !== null && Number(health.docs_without_retrievable_chunks) > 0) {
      const sample = Array.isArray(health.blind_sample) && health.blind_sample.length > 0
        ? "（示例：" + health.blind_sample.slice(0, 3).join("、") + "）" : "";
      const missing = Number(health.blind_docs_missing) || 0;
      if (missing > 0) {
        // 源文件已经不在了：rebuild 全量重灌也修不了（找不到文件）。实测踩过：给用户推了
        // “全部重灌”，结果白跑 483 篇；真正要做的只是“把这两篇按新路径重新入库”。
        lines.push("⚠ " + health.docs_without_retrievable_chunks + " 篇文档没有任何可检索分块" + sample
          + " —— 其中 **" + missing + " 篇的源文件已不在记录路径**：这类 rebuild **修不了**"
          + "（找不到文件）；把文件找回后用**新路径单独重新入库**（旧记录可删），再谈重建。");
      } else {
        lines.push("⚠ " + health.docs_without_retrievable_chunks + " 篇文档没有任何可检索分块" + sample
          + " —— 这些文档**查不到**（通常是解析时整篇被误判为参考文献）；需 kb_ingest(rebuild=true) 全量重灌。");
      }
    }
    // 记录路径已不存在：与“查不到”是两件事，单独报一句，免得被当成解析问题
    if (value.missing_files !== undefined && Number(value.missing_files) > 0) {
      const sample = Array.isArray(value.missing_sample) && value.missing_sample.length > 0
        ? "（示例：" + value.missing_sample.slice(0, 3).join("、") + "）" : "";
      lines.push("⚠ " + Number(value.missing_files) + " 篇文档的记录路径已不存在" + sample
        + " —— 这些文档抽不了插图、rebuild 也修不了；把文件找回后用新路径入库，或在库里删掉这些记录。");
    }
    const recent = Array.isArray(value.recent) ? value.recent : [];
    if (recent.length > 0) {
      lines.push("");
      lines.push("**最近入库**");
      recent.slice(0, 10).forEach(function (r) {
        lines.push("- " + String(r.file || "").split(/[\\/]/).pop() + " · " + (r.year || "-") + " · " + (r.chunks || 0) + " 块");
      });
      if (recent.length > 10) lines.push("（共 " + recent.length + " 条，仅显示最近 10 条）");
    }
    return [{ type: "text", text: lines.join("\n") }];
  };

  // 后台任务轮询：running 给进度，done 给 totals + 最近文件，error/not_found 说明原因。
  const renderStatus = (_args, value) => {
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    if (value.kb_rag_disabled === true) return closedBlock(value);
    const jobId = value.job_id ? String(value.job_id) : "";
    const status = value.status ? String(value.status) : "unknown";
    const head = (title) => title + (jobId.length > 0 ? " · job_id " + jobId : "");
    const lines = [];
    if (value.dsh_job === true) {
      lines.push("**进度任务** · " + String(value.label || jobId) + " · " + status);
      if (value.progress) lines.push(String(value.progress));
      if (value.detail) lines.push(String(value.detail));
      if (value.note) lines.push(String(value.note));
      return [{ type: "text", text: lines.join("\n") }];
    }
    if (status === "running") {
      lines.push(head(value.stale === true ? "**后台任务疑似僵死（仍在 running）**" : "**后台任务进行中**"));
      const p = value.progress && typeof value.progress === "object" ? value.progress : {};
      lines.push("已处理 " + (p.processed || 0) + " 篇 · 错误 " + (p.errors || 0) + " · 分块 " + (p.chunks || 0));
      if (typeof value.note === "string" && value.note.length > 0) lines.push(String(value.note));
      return [{ type: "text", text: lines.join("\n") }];
    }
    if (status === "done") {
      lines.push(head("**后台任务完成**"));
      const result = value.result && typeof value.result === "object" ? value.result : {};
      const totals = result.totals && typeof result.totals === "object" ? result.totals : {};
      const totLabels = [["added", "新增"], ["updated", "更新"], ["skipped", "跳过"], ["errors", "失败"], ["duplicates", "重复"], ["chunks", "分块"], ["vectors", "向量"]];
      const parts = [];
      totLabels.forEach(function (kv) {
        const n = totals[kv[0]] || 0;
        if (n) parts.push(kv[1] + " " + n);
      });
      lines.push(parts.length > 0 ? parts.join(" · ") : "无变化（统计见 kb_stats）");
      const files = Array.isArray(result.files) ? result.files : [];
      if (files.length > 0) {
        lines.push("");
        lines.push("**最近处理**");
        files.slice(-5).reverse().forEach(function (f) {
          lines.push("- " + String(f.path || "").split(/[\\/]/).pop() + (f.status ? " · " + String(f.status) : ""));
        });
        const totalN = typeof result.files_total === "number" ? result.files_total : files.length;
        if (totalN > files.length) lines.push("（共 " + totalN + " 个文件，仅显示最近 " + files.length + " 条）");
      }
      return [{ type: "text", text: lines.join("\n") }];
    }
    if (status === "error") {
      lines.push(head("**后台任务失败**"));
      const result = value.result && typeof value.result === "object" ? value.result : {};
      const err = value.error || result.error;
      lines.push(err ? String(err) : "引擎未返回错误详情，请检查宿主日志后再重试。");
      return [{ type: "text", text: lines.join("\n") }];
    }
    lines.push(head("**未找到该任务**"));
    lines.push("job_id 未知，或任务记录已被清理（任务完成后结果文件保留，kb_clear 会一并清空）。");
    if (typeof value.note === "string" && value.note.length > 0) lines.push(String(value.note));
    return [{ type: "text", text: lines.join("\n") }];
  };

  const renderFetch = (_args, value) => {
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    if (value.kb_rag_disabled === true) return closedBlock(value);
    const lines = [];
    // 浏览器通道起不来时，第一屏就要说清楚"不是让你去点窗口"，并给出可执行的下一步。
    // 旧版把这句话塞在 note 末尾，用户读到的却是"每篇都失败"。
    const bc = value.browser_channel;
    // disabled（自动关闭或 KB_FETCH_BROWSER=0）与 failed（起来了但跑挂）即使
    // user_action_required=false 也要在第一屏说清楚，否则用户只看到"每篇都失败"。
    if (bc && (bc.user_action_required === true || bc.state === "disabled" || bc.state === "failed")) {
      // 状态语义：not_started=通道根本没起来；failed=起来了但跑挂；disabled=自动/显式关闭。
      // 以前三者共用"未启动"标题，failed 会写成"未启动·启动失败"（同一行自相矛盾）。
      const BC_TITLE = { not_started: "浏览器通道未启动", failed: "浏览器通道启动/运行失败",
                         disabled: "浏览器兜底已关闭", skipped_budget: "浏览器兜底跳过",
                         ok: "浏览器兜底" };
      lines.push("⚠ **" + (BC_TITLE[bc.state] || "浏览器通道") + "** · " + String(bc.reason || "原因未记录"));
      if (bc.hint) lines.push("→ " + String(bc.hint));
      lines.push("");
    }
    lines.push("**下载完成** · " + (value.downloaded || 0) + " / " + (value.total || 0) + " 篇");
    if (value.network) {
      const envLabel = value.network.env === "campus" ? "校园网/机构网络" : value.network.env === "home" ? "家庭网络" : "未确认";
      lines.push("网络环境：" + envLabel);
      const p = value.network.proxy || {};
      const proxyMsgs = [];
      if (Array.isArray(p.env) && p.env.length) proxyMsgs.push("环境变量代理");
      if (Array.isArray(p.localPorts) && p.localPorts.length) proxyMsgs.push("本机代理端口:" + p.localPorts.join(","));
      if (p.system === true) proxyMsgs.push("系统代理");
      if (proxyMsgs.length) lines.push("注意：检测到代理(" + proxyMsgs.join("; ") + ")——代理可能干扰下载(TLS/反爬)，如失败请关闭代理后重试");
    }
    if (value.target) lines.push("保存到：" + value.target);
    const files = Array.isArray(value.files) ? value.files : [];
    const fails = [];
    files.forEach(function (f) {
      const name = f.path ? String(f.path).split(/[\\/]/).pop() : String(f.id || "");
      if (f.status === "downloaded") {
        lines.push("✓ " + name);
      } else {
        fails.push(f);
        lines.push("✗ " + name + (f.error ? " · " + String(f.error).slice(0, 200) : ""));
      }
    });
    if (fails.length > 0) {
      lines.push("");
      lines.push("**未能自动下载 " + fails.length + " 篇** —— 失败原因已标注在上方（含打开链接），请在浏览器中打开对应 DOI 手动下载，再用 kb_ingest 入库（或 Zotero 抓取后同步）");
    }
    if (value.note) { lines.push(""); lines.push(String(value.note)); }
    return [{ type: "text", text: lines.join("\n") }];
  };

  // #5 一等输出物：把答案渲染成自包含 HTML（引擎侧确定性渲染，不经 LLM）。
  // fields 的键是模板的 section id，refs 用本次 evidence 的 1 基下标（越界会被拦下并写进 warnings）。
  const answerSchema = {
    type: "object",
    additionalProperties: false,
    description: "可选：把本次答案渲染成自包含单文件 HTML 并落盘（引擎确定性渲染，不经 LLM），路径随结果返回，浏览器打开即可阅读/打印/分享。",
    properties: {
      stage: { type: "string", enum: ["instant", "detail"], description: "instant=第一跳极简直答卡（自动套用 instant 模板、锁死三个字段、300 字符总预算）；detail=第二跳完整模板（默认）。只想一句话直答时用 instant，比 detail 便宜得多。" },
      template: { type: "string", enum: ["instant", "review", "method", "compare", "timeline", "concept", "dispute", "derivation", "qa", "numeric"], description: "预设格式：instant 直答卡 / review 综述 / method 方法（含流程链）/ compare 横向对比（三线表 + 数值条）/ numeric 数值发现（关键数字卡 + 数值条 + 变化曲线）/ timeline 时间线（有数值画曲线，没数值排事件）/ concept 概念速查 / dispute 争议清单 / derivation 推导 / qa 概念答疑。**省略时用会话默认**（`/kb format <模板>` 设定，未设则 review）。各模板的字段名见工具描述末尾的「answer 格式速查」。" },
      layout: { type: "string", enum: ["card", "doc"], description: "card=卡片式（默认，适合速读）；doc=长文式（推导、答疑更合适）。" },
      query: { type: "string", description: "标题（默认取本次检索的 query）。" },
      summary: { type: "string", description: "一句话结论（模板首位有 bottom_line 时优先用 fields.bottom_line）。" },
      fields: { type: "object", additionalProperties: true, description: "章节内容：键 = 模板的 section id（如 compare 的 bottom_line/matrix/numbers/reading）。表格直接写 markdown 管道表字符串；数值块给 {label,value} 数组即可 —— 轴界、刻度、条长、排序、热度、单位解析都由引擎计算，不要自己算。未填的节会自动省略，所以只填能回答问题的节。" },
      budget: { type: "object", additionalProperties: false, description: "整封字符预算（渲染端强制截断，超出会在 warnings 里说明）。", properties: { max_total_chars: { type: "integer", description: "整封字符上限。" } } },
      theme: { type: "object", additionalProperties: true, description: "配色覆盖（可选）：{palette:'blue|green|ink|warm', accent:'#RRGGBB', overrides:{'--accent':'#..'}, css:'任意 CSS'}。不传则读工作区 .kb-rag/answer-theme.json；显式传的优先。" },
      answer_dir: { type: "string", description: "答案落盘目录（默认 ~/.kb-rag/answers）。" },
    },
  };

  // 意图探针（probe=true）：只回标题级命中，供 agent 先看一眼"库里有什么"，再决定要不要
  // 问用户要多深。不返回正文、不生成答案 —— 这一步的成本必须显著低于一次完整回答，
  // 否则"先探后问"就变成了额外的等待。
  const PROBE_TOP_K = 5;
  const probeRows = (value) => (Array.isArray(value && value.results) ? value.results
    : (Array.isArray(value && value.evidence) ? value.evidence : []));
  const toProbe = (value) => {
    const rows = probeRows(value);
    return {
      ok: !(value && value.ok === false),
      probe: true,
      query: value && value.query ? String(value.query) : "",
      count: rows.length,
      verdict: (value && value.verdict) || null,
      no_hit: Boolean(value && value.no_hit === true),
      ms: value && typeof value.ms === "number" ? value.ms : null,
      mode_used: (value && value.mode_used) || null,
      cached: Boolean(value && value.cached === true),
      lang_note: (value && typeof value.lang_note === "string") ? value.lang_note : null,
      // 探针也是 scopeWrapped 的产物，scope/strict 提示必须一起带过来；以前只留 lang_note，
      // scope=both/web 或 strict 下"先探后问"会看不到范围约束，等于白探。
      scope: (value && value.scope) || null,
      scope_note: (value && typeof value.scope_note === "string") ? value.scope_note : null,
      strict: Boolean(value && value.strict === true),
      strict_note: (value && typeof value.strict_note === "string") ? value.strict_note : null,
      hits: rows.slice(0, PROBE_TOP_K).map(function (r) {
        return {
          title: r && (r.title || r.file) ? String(r.title || r.file) : "(无标题)",
          authors: r && typeof r.authors === "string" && r.authors.length > 0 ? r.authors : null,
          year: r && r.year ? r.year : null,
          doi: r && typeof r.doi === "string" && r.doi.length > 0 ? r.doi : null,
          section: r && r.section ? r.section : null,
        };
      }),
      closest: Array.isArray(value && value.closest) ? value.closest.slice(0, 5) : [],
    };
  };

  // 结构化来源投影（output.presentationMeta）：客户端半边（lib/client.js）用它渲染来源卡片。
  // 为什么不塞进 render 的文本里：ContentBlockMap 只有 text/reasoning/image/tool-call/tool-result，
  // 没有自定义块类型；结构化数据的**正规通道**是 presentationMeta → 客户端 props.block.meta。
  const sourcesMeta = (_args, value) => {
    if (value === null || typeof value !== "object") return null;
    if (value.probe === true) {
      return {
        probe: true,
        count: typeof value.count === "number" ? value.count : 0,
        ms: typeof value.ms === "number" ? value.ms : null,
        cached: value.cached === true,
        no_hit: value.no_hit === true,
        hits: Array.isArray(value.hits) ? value.hits : [],
      };
    }
    const list = Array.isArray(value.evidence) ? value.evidence : (Array.isArray(value.results) ? value.results : []);
    return {
      verdict: value.verdict === undefined ? null : value.verdict,
      no_hit: value.no_hit === true,
      max_score: value.max_score === undefined ? null : value.max_score,
      floor: value.floor === undefined ? null : value.floor,
      // 客户端卡片要根据判"无关"的那条闸门分情况说理由（见 lib/client.js noHitReason）：
      // 少了这两个字段，卡片只能无条件写"精排最高分 X"，而 missing 闸门压根没跑精排。
      relevance_rule: value.relevance_rule === undefined ? null : value.relevance_rule,
      missing: value.missing === undefined ? null : value.missing,
      mode_used: value.mode_used || null,
      cached: value.cached === true,
      // 卡片要显示"多快、哪一档"：ms 与 depth 在文本通道里早就写了（见 renderSources），
      // 但此前没有进 presentationMeta，客户端卡片只能显示"知识库来源"四个字。
      ms: typeof value.ms === "number" ? value.ms : null,
      depth: (value.depth === "quick" || value.depth === "deep") ? value.depth : null,
      closest: Array.isArray(value.closest) ? value.closest.slice(0, 5) : [],
      // 「这次到底查了什么、库有多大」：卡片顶部要让用户看见 kb-rag 真在访问文献库，
      // 而不是只丢一个标题列表。library_docs 由引擎在响应里给（一次 COUNT）。
      query: typeof value.query === "string" && value.query.length > 0 ? value.query : null,
      // 耗时拆分（召回 / 精排）：卡片上写「检索 412ms · 精排 280ms」，让用户看见时间花在哪。
      timing: value.timing && typeof value.timing === "object" ? value.timing : null,
      library_docs: typeof value.library_docs === "number" ? value.library_docs : null,
      n_docs: (function () {
        const seen = {};
        let n = 0;
        list.forEach(function (r) {
          const t = r && (r.title || r.file) ? String(r.title || r.file) : "";
          if (t.length > 0 && seen[t] !== true) { seen[t] = true; n += 1; }
        });
        return n;
      })(),
      // 首次准备：卡片要能说清"本次为什么只有关键词结果 / 精排为什么没跑"，
      // 以及实时进度该去哪儿看（宿主画好了提示，客户端只负责呈现）。
      setup: Array.isArray(value.__setup) ? value.__setup.slice(0, 3) : null,
      setup_job: value.__setupJob ? String(value.__setupJob) : null,
      sources: list.slice(0, 10).map(function (r, i) {
        const page = Array.isArray(r && r.page) && r.page.length > 0 && r.page[0] !== null
          && r.page[0] !== undefined
          ? ((r.page.length > 1 && r.page[1] !== null && r.page[1] !== undefined && r.page[1] !== r.page[0])
            ? "p." + r.page[0] + "–" + r.page[1] : "p." + r.page[0])
          : null;
        return {
          idx: i + 1,
          title: r && (r.title || r.file) ? String(r.title || r.file) : null,
          doi: r && typeof r.doi === "string" && r.doi.length > 0 ? r.doi : null,
          authors: r && typeof r.authors === "string" ? r.authors : null,
          year: r && r.year ? r.year : null,
          section: r && r.section ? r.section : null,
          journal: r && typeof r.journal === "string" && r.journal.length > 0 ? r.journal : null,
          // 书没有刊名：卡片上的「期刊」槽位用 publisher（引擎的 venue 同理，这里取原始字段）
          publisher: r && typeof r.publisher === "string" && r.publisher.length > 0 ? r.publisher : null,
          doc_type: r && typeof r.doc_type === "string" && r.doc_type.length > 0 ? r.doc_type : null,
          page: page,
          score: r && typeof r.score === "number" ? r.score : null,
          // 本地 PDF 的绝对路径：只走 presentationMeta（UI 通道），不进模型读到的文本 ——
          // 客户端据此把标题做成「侧栏打开 PDF」；没有本地文件就不要这个键。
          path: r && typeof r.path === "string" && r.path.length > 0 ? r.path : null,
        };
      }),
    };
  };

  // kb_verify 也要让用户看见"这次核对了哪几篇"：claims 的 locator 形如
  // `标题 · 1993 · §Methods · seq=1`，按标题去重成 sources 复用来源卡片；
  // kind="verify" 让客户端换一句标题，避免把"核对原文"说成"访问文献"。
  const verifyMeta = (_args, value) => {
    if (value === null || typeof value !== "object") return null;
    if (value.mode === "answer" && Array.isArray(value.checks)) {
      const seen = {};
      const sources = [];
      value.checks.forEach(function (c) {
        const r = c && c.resolved;
        if (!r || typeof r !== "object") return;
        const key = String(r.doc_id);
        if (seen[key] === true) return;
        seen[key] = true;
        sources.push({
          idx: sources.length + 1, title: r.title || ("doc " + key),
          doi: r.doi || null, authors: r.authors || null, year: r.year || null,
          section: (c.locate && c.locate.section) || null,
          journal: r.journal || null, page: null, score: null,
        });
      });
      if (sources.length === 0) return null;
      return {
        kind: "verify", verdict: null, no_hit: false, max_score: null, floor: null,
        mode_used: null, cached: false, depth: value.depth || null, closest: [], query: null,
        library_docs: null, n_docs: sources.length,
        claims: (value.summary && value.summary.quotes) || 0,
        ms: typeof value.ms === "number" ? value.ms : null, sources: sources,
      };
    }
    if (!Array.isArray(value.claims)) return null;
    const seen = {};
    const sources = [];
    value.claims.forEach(function (c) {
      if (c === null || typeof c !== "object") return;
      const loc = typeof c.locator === "string" ? c.locator : "";
      if (loc.length === 0) return;
      const parts = loc.split(" · ");
      const title = String(parts[0] || "").trim();
      if (title.length === 0 || seen[title] === true) return;
      seen[title] = true;
      let year = null;
      let section = null;
      parts.forEach(function (p) {
        if (/^\d{4}$/.test(p)) year = Number(p);
        if (p.charAt(0) === "§") section = p.slice(1);
      });
      sources.push({
        idx: sources.length + 1, title: title, doi: null, authors: null,
        year: year, section: section, journal: null, page: null, score: null,
      });
    });
    if (sources.length === 0) return null;
    return {
      kind: "verify", verdict: null, no_hit: false, max_score: null, floor: null,
      mode_used: null, cached: false, depth: null, closest: [], query: null,
      library_docs: null, n_docs: sources.length, claims: value.claims.length,
      ms: typeof value.ms === "number" ? value.ms : null, sources: sources,
    };
  };

  // 入库 / Zotero 迁移的结构化投影（kb_ingest、kb_zotero 共用）：
  // 这两个调用最久（分钟级或转后台），但 1.6.8 的客户端一张卡都没有——用户在聊天里只看到
  // 一句"已转入后台"的文本。卡片要显示的 job_id / 待处理篇数 / totals 由这里投影，
  // 不让客户端去正则解析 renderIngest 的散文。
  const ingestMeta = (_args, value) => {
    if (value === null || typeof value !== "object") return null;
    const totals = (value.totals !== null && typeof value.totals === "object") ? value.totals : {};
    const num = (k) => (typeof totals[k] === "number" ? totals[k] : null);
    return {
      // 与 renderIngest 判后台的规则一致：background 标记，或 job_id + running + 没有 totals。
      background: value.background === true
        || (value.job_id !== undefined && value.status === "running" && value.totals === undefined),
      job_id: value.job_id ? String(value.job_id) : null,
      status: value.status ? String(value.status) : null,
      pending_files: typeof value.pending_files === "number" ? value.pending_files : null,
      // 首次准备：会话层进度任务 id 与"被门挡住"的两种结果（下载中 / 用户选了稍后）
      setup_required: value.setup_required === true,
      setup_started: value.started === true,
      setup_deferred: value.deferred === true,
      progress_job: value.progress_job ? String(value.progress_job) : (value.job_id && value.setup_required === true ? String(value.job_id) : null),
      note: typeof value.note === "string" ? value.note : null,
      mode: value.mode === "metadata_only" ? "metadata_only" : null,
      dry_run: value.dry_run === true,
      candidates: typeof value.candidates === "number" ? value.candidates : null,
      ms: typeof value.ms === "number" ? value.ms : null,
      added: num("added"), updated: num("updated"), skipped: num("skipped"),
      duplicates: num("duplicates"), errors: num("errors"),
      meta_updated: num("meta_updated"), meta_changed: num("meta_changed"),
      chunks: num("chunks"), vectors: num("vectors"),
    };
  };

  // 范围 / 严格提示：`scopeWrapped` 一直把 `scope_note`、`strict_note` 挂在响应上，但渲染器
  // 此前只打印了 `strict` 这个布尔值（渲染成"· 严格模式"四个字），**note 文本全被丢掉** ——
  // 后果是 scope=both（库+全网兜底）时模型不知道还要去调 web_search、scope=web 时也不知道
  // 该以网络结果为准，两档范围等于没生效。工具描述明确承诺"返回的 scope/scope_note 指明当前范围"，
  // 这里把它兑现。**无命中分支（提前 return）与正常分支都要加**，否则恰恰是库外查询看不到范围提示。
  const scopeHintLines = (value) => {
    const out = [];
    if (typeof value.scope_note === "string" && value.scope_note.length > 0) out.push(value.scope_note);
    if (value.strict === true && typeof value.strict_note === "string" && value.strict_note.length > 0) {
      out.push(value.strict_note);
    }
    return out;
  };

  // #4 知识块起止标记：每一处渲染、**每一条分支**都要包，否则消费者无法可靠地把
  // "知识库给出的内容"与助手自己的话分开。验收正则（行锚定）：
  // ^=== KB (BEGIN|END) ===$，且成对出现。客户端卡片走结构化 presentationMeta，
  // 退回路径的正则只认 `N. [标题](链接)`，标记不会被误匹配。
  const KB_BEGIN = "=== KB BEGIN ===";
  const KB_END = "=== KB END ===";
  const kbWrap = function (text) { return KB_BEGIN + "\n" + text + "\n" + KB_END; };
  // 把 relevance_rule 翻译成人话：不能无条件写"精排最高分 X < 地板 Y" —— 3.3.0 起
  // missing 闸门判无关时压根没跑精排（quick 更从来没有 floor），那样会打印 "? < ?"。
  const noHitReason = function (value) {
    const rule = typeof value.relevance_rule === "string" ? value.relevance_rule : "";
    if (rule.indexOf("missing") === 0) {
      const n = (value.missing === null || value.missing === undefined) ? "?" : value.missing;
      return "查询的关键词在库内不存在（缺失 " + n + " 个实词）";
    }
    if (rule.indexOf("over_floor") === 0) {
      const lim = rule.split("<").pop().trim() || "?";
      return "精排后达到地板分的片段不足 " + lim + " 条";
    }
    const ms = value.max_score;
    const fl = value.floor;
    if (ms !== null && ms !== undefined && fl !== null && fl !== undefined) {
      return "精排最高分 " + ms + " < 地板 " + fl;
    }
    return "库内没有相关资料";
  };

  // 探针结果：只列"库里有什么"，并在结果里写死下一步口径，避免 agent 每次现编问题。
  const renderProbe = (value) => {
    const ms = typeof value.ms === "number"
      ? (value.ms < 1000 ? Math.round(value.ms) + "ms" : (value.ms / 1000).toFixed(1) + "s") : "";
    const lines = ["**意图探针** · 命中 " + value.count + " 篇" + (ms.length > 0 ? " · " + ms : "")
      + (value.cached === true ? " · 缓存命中" : "")];
    if (value.count === 0) {
      lines.push(value.no_hit === true ? "库里没有相关资料（这是结论，不是故障）。" : "库里没有返回片段。");
    } else {
      value.hits.forEach(function (h, i) {
        lines.push((i + 1) + ". " + h.title
          + (h.authors ? " · " + String(h.authors).split(";")[0] : "")
          + (h.year ? " · " + h.year : "")
          + (h.section ? " · §" + h.section : ""));
      });
      if (value.count < 2) lines.push("只有 1 篇：不要提供“对比”选项。");
    }
    if (typeof value.lang_note === "string" && value.lang_note.length > 0) {
      lines.push("");
      lines.push("提示：" + value.lang_note);
    }
    scopeHintLines(value).forEach(function (t) { lines.push(t); });
    lines.push("");
    if (value.count === 0) {
      // 0 命中是结论，不是"还没选粒度"：这时再让 agent 去问"一句话/对比表/综述"
      // 与上一条自相矛盾，agent 会照着问一个没有内容可答的问题。
      lines.push("下一步：不要问粒度、不要换词穷举。直接说明库里没有相关资料，"
        + "并按 scope 设置决定是否转 web_search（both）或以网络结果为准（web）。");
    } else {
      lines.push("下一步：用户没说粒度时，先用一句话说明命中 + 初步结论，再问一次"
        + "（一句话 / 对比表 / 路线或综述，带默认项）；用户选定后直接用 kb_rag(depth=deep)，"
        + "不要重新探针、不要重复问。");
    }
    return [{ type: "text", text: kbWrap(lines.join("\n")) }];
  };

  // 标题去 TeX/HTML：arXiv 标题常带 $\mathrm{...}$，PDF 标题常带 <sub>；工具文本里也得可读。
  function plainTitle(s) {
    return String(s || "")
      .replace(/<\/?[a-zA-Z][^>]*>/g, "")
      .replace(/\\(?:mathrm|text|textrm|mathbf|mathit)\s*\{([^{}]*)\}/g, "$1")
      .replace(/\$/g, "")
      .replace(/[_^]\{?([0-9])\}?/g, "$1")
      .replace(/[{}]/g, "")
      .replace(/\s+/g, " ").trim();
  }

  // ── 证据升级（1.7.0）：原句 / 上下文 / 整段 / 相邻块 / 定位 / 数值分歧 ────────────
  // 620 °C 误读的根因是"命中词居中 + 固定字符窗口"的半句话证据：模型把
  // 「…initial growth temperature of 620 °C…」（原文带 presumed/expected 推断语）与另一篇的
  // 「熔剂熔点 <622 °C」拼成「620 °C 开始析出」。引擎现在逐条附上**逐字原句 + 定位**，
  // 渲染层要做的就是把它原样送到模型眼前 —— 不汇总、不改写、不省略 flags。
  const clipOne = function (s, n) {
    return String(s === null || s === undefined ? "" : s).replace(/\s+/g, " ").trim().slice(0, n);
  };
  // 相邻块页码是 [a,b]（PDF 物理页）；单页时不要印成 "p.5–5"。
  const pageText = function (p) {
    if (!Array.isArray(p) || p.length === 0) return "";
    const a = p[0];
    if (a === null || a === undefined || a === "") return "";
    const b = p.length > 1 ? p[1] : a;
    return (b !== null && b !== undefined && b !== a) ? "p." + a + "–" + b : "p." + a;
  };
  // flags 是引擎给的机器标签（[数值] / [推断性措辞]）：原样贴在原句同一行尾，
  // 「作者推断」与「实测数字」因此一眼可分。
  const flagText = function (flags) {
    const list = Array.isArray(flags)
      ? flags.filter(function (f) { return typeof f === "string" && f.trim().length > 0; }).map(function (f) { return f.trim(); })
      : [];
    return list.length > 0 ? " " + list.join(" ") : "";
  };
  // 每条来源的"证据升级"行。字段可能全部缺省（老引擎）：缺省即不打印，保持向后兼容。
  const evidenceDetailLines = function (r) {
    const out = [];
    if (r === null || typeof r !== "object") return out;
    const quote = typeof r.quote === "string" ? r.quote.trim() : "";
    if (quote.length > 0) out.push("❝ 原句：" + clipOne(quote, 600) + flagText(r.flags));
    const ctx = typeof r.context === "string" ? r.context.trim() : "";
    // context 通常包含 quote 本身：与 quote 相同（或等价）时不再重复占 token
    if (ctx.length > 0 && clipOne(ctx, 600) !== clipOne(quote, 600)) out.push("↳ 上下文：" + clipOne(ctx, 400));
    const para = typeof r.paragraph === "string" ? r.paragraph.trim() : "";
    // quick 档也可能显式传 detail=true，所以这里不受 quick 限制
    if (para.length > 0) out.push("¶ 原文段落：" + clipOne(para, 700));
    const nbrs = Array.isArray(r.neighbors) ? r.neighbors : [];
    nbrs.slice(0, 2).forEach(function (nb) {
      if (nb === null || typeof nb !== "object") return;
      const where = [nb.section ? "§" + String(nb.section) : "", pageText(nb.page)].filter(Boolean).join(" ");
      const body = typeof nb.text === "string" ? clipOne(nb.text, 240) : "";
      if (body.length === 0 && where.length === 0) return;
      out.push("↳ 相邻段：" + (where.length > 0 ? where + " — " : "") + body
        + (typeof nb.seq === "number" ? "（seq=" + nb.seq + "）" : ""));
    });
    const loc = typeof r.locator === "string" ? r.locator.trim() : "";
    if (loc.length > 0) out.push("↳ 定位：" + clipOne(loc, 240));
    // 范围过滤的入口：doc_id 可传给 filters.doc_id 只看这一篇；seq 用于 kb_verify 的 refs 定位。
    const idBits = [];
    if (typeof r.doc_id === "number") idBits.push("doc_id=" + r.doc_id);
    if (typeof r.seq === "number") idBits.push("seq=" + r.seq);
    if (idBits.length > 0) out.push("↳ 索引：" + idBits.join(" · "));
    return out;
  };
  // ── 真实插图（1.8.0）：结果带 figures 时，把**可直接粘贴的 markdown 图片**印出来 ────
  // 为什么印 `md` 而不是只印路径：模型只需要“原样复制这一行”，不必理解宿主怎么解析图片路径；
  // 路径含空格时裸写会断链，所以引擎生成的 md 用尖括号包住目的地（DSH 客户端认这个写法）。
  // quick 档也要印：这是“对话里放原图”的唯一通道，省掉它特性就等于不存在。
  const figureLines = function (r) {
    const out = []
    if (r === null || typeof r !== "object") return out
    const figs = Array.isArray(r.figures) ? r.figures : []
    if (figs.length === 0) {
      if (typeof r.figures_hint === "string" && r.figures_hint.length > 0) {
        out.push("↳ 这篇还没有插图：" + r.figures_hint)
      }
      return out
    }
    out.push("↳ 真实插图（把下面的 ![..](<路径>) 原样写进回复，客户端会直接显示原图）")
    figs.forEach(function (f) {
      if (f === null || typeof f !== "object") return
      const head = ["p." + String(f.page), f.label ? String(f.label) : null,
        f.cite ? String(f.cite) : null,
        (f.w && f.h) ? (String(f.w) + "×" + String(f.h)) : null,
        f.bytes ? (Math.round(Number(f.bytes) / 1024) + " KB") : null].filter(Boolean).join(" · ")
      out.push("  · " + head + (f.missing === true ? "（文件缺失）" : ""))
      if (typeof f.md === "string" && f.md.length > 0) out.push("    " + f.md)
      const cap = typeof f.caption === "string" ? f.caption.trim() : ""
      if (cap.length > 0) out.push("    ↳ 图注：" + clipOne(cap, 160))
      else out.push("    ↳ 图注：（原文无图注）" + (f.cite ? " " + String(f.cite) : ""))
    })
    return out
  };
  // 顶层数值分歧：必须印在来源列表**之前**（模型自上而下读，先看到"这里有两套数"），
  // 否则它会像 620 °C 那次一样，把两个不同来源的数合成一个结论。
  const conflictLines = function (value) {
    const out = [];
    const list = Array.isArray(value && value.conflicts) ? value.conflicts : [];
    if (list.length === 0) return out;
    out.push("⚠ 数值分歧（同单位多来源不一致，回答中必须并列说明，不得合并成一个数）");
    list.slice(0, 3).forEach(function (c) {
      if (c === null || typeof c !== "object") return;
      const unit = typeof c.unit === "string" && c.unit.trim().length > 0 ? c.unit.trim() : "同单位";
      const values = Array.isArray(c.values) ? c.values.map(function (v) { return String(v); }) : [];
      const sources = Array.isArray(c.sources) ? c.sources.map(function (s) { return String(s); }) : [];
      let body;
      if (values.length > 0 && sources.length === values.length) {
        // 一一对应（引擎按同一顺序给出值与其来源）：852–934（Majumder 2025）| 957（RSC Adv 2020）
        body = values.map(function (v, i) { return v + "（" + sources[i] + "）"; }).join(" | ");
      } else if (values.length > 0) {
        body = values.join(" / ") + (sources.length > 0 ? "（" + sources.join("、") + "）" : "");
      } else {
        body = sources.join("、");
      }
      const spread = typeof c.spread_pct === "number" && isFinite(c.spread_pct)
        ? " · 相差 " + Math.round(c.spread_pct) + "%" : "";
      out.push("- " + unit + "：" + body + spread);
    });
    return out;
  };

  const renderSources = (_args, value) => {
    if (value !== null && typeof value === "object" && value.kb_rag_disabled === true) return closedBlock(value);
    if (value !== null && typeof value === "object" && value.probe === true) return renderProbe(value);
    if (value === null || typeof value !== "object") return [{ type: "text", text: kbWrap(String(value)) }];
    const items = Array.isArray(value.evidence) ? value.evidence : (Array.isArray(value.results) ? value.results : []);
    // 相关性地板判为"无关"时：结果为空是**结论**而不是故障。必须把理由与"库内最接近的几篇"
    // 一起说出来，否则 agent 会以为检索失败、换词穷举（实测那种循环是最大的体验问题）。
    if (items.length === 0 && value.no_hit === true) {
      const lines = [];
      lines.push("**库内无相关资料**（" + noHitReason(value) + "）");
      // 纪律分档必须在这里也生效：规则层在深挖档会跳过 stopRule，把"无命中"换成补库循环（见 guidance.js
      // 的 no-hit-thorough）；但这段渲染两种档位都会跑，曾经无条件写"不要换词反复重试"——与深挖指引对撞。
      if (value.__diligence === "thorough") {
        lines.push("深挖模式：这一轮没命中，**不要收尾**。下一步按顺序做：① 换术语或放宽 filters 再检索；"
          + "② 从已命中结果的 citations 里取 DOI，用 kb_fetch({ identifiers: [doi], ingest: true }) 补库后重查；"
          + "③ 用 related 列表横向扩展。");
      } else {
        lines.push("请如实说明库里没有相关资料，并按 scope 设置转 web_search；不要反复改写同一句话重试。");
      }
      scopeHintLines(value).forEach(function (t) { lines.push(t); });
      const close = Array.isArray(value.closest) ? value.closest : [];
      if (close.length > 0) {
        lines.push("");
        lines.push("库内最接近的 " + close.length + " 篇（供你判断是否真的无关，不要当答案引用）：");
        close.forEach(function (c, i) {
          lines.push("  " + (i + 1) + ". " + String(c.title || "(无标题)") + (c.year ? " · " + c.year : "")
            + (c.section ? " · §" + c.section : ""));
        });
      }
      return [{ type: "text", text: kbWrap(lines.join("\n")) }];
    }
    // 有 items 但两个数组都空之外的"空结果"：库为空或过滤条件过严 —— 是配置问题，不是判定结论。
    if (items.length === 0) {
      const elines = ["**知识库没有返回任何片段**"];
      if (typeof value.note === "string" && value.note.length > 0) elines.push(value.note);
      return [{ type: "text", text: kbWrap(elines.join("\n")) }];
    }
    const refRange = function (cs) {
      const ns = cs.map(function (c) { return c && c.n; }).filter(function (n) { return n !== null && n !== undefined; }).map(Number).sort(function (a, b) { return a - b; });
      const parts = [];
      let start = null, prev = null;
      ns.forEach(function (x) {
        if (start === null) { start = prev = x; }
        else if (x === prev + 1) { prev = x; }
        else { parts.push(start === prev ? String(start) : start + "–" + prev); start = prev = x; }
      });
      if (start !== null) parts.push(start === prev ? String(start) : start + "–" + prev);
      return parts.join(", ");
    };
    // score 仅在精排后显示（bge 余弦相似度可校准；RRF 融合分无绝对含义，显示反而误导）
    const scoreNote = value.reranker ? " · score " : "";
    const quick = value.depth === "quick";
    const lines = [];
    // #7 第一跳：instant 卡片放在最前面（结论先行）——agent 直接转达即可，不必再组织语言。
    // 这条也是通道 C 的降级形态：宿主不支持打开文件时，用户在对话里照样看得到答案。
    if (value.answer_file !== null && value.answer_file !== undefined
        && typeof value.answer_file === "object" && typeof value.answer_file.card === "string"
        && value.answer_file.card.length > 0) {
      lines.push(value.answer_file.card);
      lines.push("");
    }
    lines.push("**知识库来源 Top-" + items.length + "**" + (quick ? "（快速检索）" : (value.depth === "deep" ? "（深度检索）" : "")));
    // 实际使用的检索路径（引擎会因 mode 参数或向量不可用而降级）：写死"混合检索"会误导
    const MODE_LABEL = { hybrid: "混合检索", keyword: "关键词检索", vector: "向量检索" };
    const metaLine = (MODE_LABEL[value.mode_used] || "混合检索") + (value.reranker ? " · 精排 " + value.reranker.split(" ")[0] : "") + (value.cached === true ? " · 缓存命中" : "") + (typeof value.ms === "number" ? " · " + value.ms + "ms" : "") + (value.strict === true ? " · 严格模式" : "") + (typeof value.library_docs === "number" ? " · 库内 " + value.library_docs + " 篇" : "") + (value.timing && typeof value.timing.rerank_ms === "number" ? " · 精排 " + value.timing.rerank_ms + "ms" : "") + (value.dup_collapsed > 0 ? " · 已折叠 " + value.dup_collapsed + " 份同论文副本" : "");
    lines.push(metaLine);
    // 给模型一行**可直接照抄的统计行**：用户要的是"回答最后能看见检索时间/规模"，
    // 而这些数字只出现在工具结果里、不会自动进回复正文（实测被反馈"最后没有耗时"）。
    const statsBits = [];
    statsBits.push(quick ? "快速检索" : (value.depth === "deep" ? "深度检索" : "检索"));
    if (MODE_LABEL[value.mode_used]) statsBits.push(MODE_LABEL[value.mode_used]);
    if (typeof value.ms === "number") statsBits.push("检索 " + value.ms + " ms");
    if (value.timing && typeof value.timing.rerank_ms === "number") statsBits.push("精排 " + value.timing.rerank_ms + " ms");
    if (value.cached === true) statsBits.push("缓存命中");
    if (typeof value.library_docs === "number") statsBits.push("库内 " + value.library_docs + " 篇");
    if (typeof value.n_docs === "number" || items.length > 0) statsBits.push("本次访问 " + items.length + " 篇");
    const statsLine = statsBits.join(" · ");
    lines.push("**stats_line**（回答最后另起一行，原样照抄）：" + statsLine);
    // 引用写法示例：把第一条来源拼成「标题, 年份」，模型照抄即可。
    // 标题是最强的“这是检索结果”信号；只给规则时模型仍会写 [n] 或 [n](DOI)。
    try {
      const c0 = items[0] || {};
      const a0 = typeof c0.authors === "string" && c0.authors.trim()
        ? String(c0.authors).split(";")[0].trim() : "";
      const t0 = typeof c0.title === "string" && c0.title.trim() ? c0.title.trim() : "";
      const y0 = c0.year ? String(c0.year) : "年份未记录";
      const title0 = t0.length > 40 ? t0.slice(0, 40) + "…" : t0;
      const j0 = typeof c0.journal === "string" && c0.journal.trim() ? String(c0.journal).trim() : "";
      const label0 = [title0 || a0 || "标题未记录", j0, y0].filter(Boolean).join(" · ");
      const cite0 = c0.doi ? "[" + label0 + "](https://doi.org/" + c0.doi + ")" : "（" + label0 + "）";
      lines.push("引用写法：正文里写 `[标题 · 刊名 · 年份](DOI)`，并在每处引用后加上标编号（如 `…结论¹`，" + "上标数字 = 本次 evidence 序号，与下方来源列表同号），例如 " + cite0 + "；编号与来源必须一一对上，别只写 `[2]`，也别把编号当链接文字。");
    } catch (e) { /* 示例是锦上添花，拼不出来不影响来源列表 */ }
    // `§` 是排版符号而不是乱码：用户实测直接问过「这个神秘符号是什么」。把解释放在这里，
    // 模型顺手就能答，也不必去查 Unicode 表 —— 同时提醒它别把这个符号当噪声删掉。
    lines.push("`§` 是节号（U+00A7，读作「节」）：`§Abstract` = 摘要节、`§Methods` = 方法节、"
      + "`§Table I…` = 表格块；用户问起时照这句解释，别当成乱码删掉。");
    // 期刊是数据层字段（入库抽取 / meta_fix 回填）：缺了就明说缺，绝不让模型编一个刊名。
    // 书不一样：书没有刊名，引擎给的是 venue（出版社）——那不算「缺」。
    if (items.some(function (it) {
      return it && !(typeof it.venue === "string" && it.venue.trim())
        && !(typeof it.journal === "string" && it.journal.trim());
    })) {
      lines.push("有的来源期刊为空（显示「期刊未记录」）：那是文献元数据没抓到，**不要自己补刊名**；"
        + "需要时先回填元数据（引擎 `meta_fix` / `tools/kb_fix_meta.py`）再查。");
    }
    // 范围/严格提示放在来源之前：模型自上而下读，先看到"当前范围是什么、还要不要联网"
    scopeHintLines(value).forEach(function (t) { lines.push(t); });
    // 引擎的语言提示（中文查询 + 几乎全英文库）：原样转达，提醒用英文术语重查
    if (typeof value.lang_note === "string" && value.lang_note.length > 0) {
      lines.push("提示：" + value.lang_note);
    }
    // 引擎的降级原因（如"向量索引缺失，降级为纯关键词"）以前被丢弃：用户只看到检索方式从
    // 混合变成关键词，不知道原因。只在含"降级"时透传，避免重复"命中 N 块，返回 Top-N"这类常规文案。
    if (typeof value.note === "string" && value.note.indexOf("降级") >= 0) {
      lines.push("提示：" + String(value.note).replace(/命中 \d+ 块，返回 Top-\d+/, "").trim());
    }
    // 弱相关：给一次明确的升级机会（深查），而不是让 agent 自由发挥式重试
    if (value.verdict === "弱相关") {
      lines.push("提示：本次结果相关性偏弱（精排最高分 " + (value.max_score === undefined ? "?" : value.max_score)
        + " < " + (value.floor_weak === undefined ? "0.35" : value.floor_weak) + "）。最多再升一次 depth=deep；仍弱就按「库内无资料」处理。");
    }
    // 数值分歧（同单位多来源不一致）：放在来源列表之前 —— 模型先看到"有两套数"，
    // 才不会把两个来源的数合并成一个结论（620 °C 误读的机械复现路径）。
    const cfLines = conflictLines(value);
    if (cfLines.length > 0) {
      lines.push("");
      cfLines.forEach(function (t) { lines.push(t); });
    }
    items.forEach(function (r, i) {
      const rawTitle = plainTitle(r.title || r.file || "");
      // 长标题（例如审稿意见文件把整段正文当标题）在列表里会占满屏；展示层截到首句/90 字。
      // 完整值仍在结构化来源（sourcesMeta）里，不影响引用与后续查询。
      const title = rawTitle.length > 90
        ? (rawTitle.split(/[。.]\s/)[0].slice(0, 90).replace(/[\s,;:，；：、]+$/, "") + "…")
        : rawTitle;
      const doi = typeof r.doi === "string" && r.doi.length > 0 ? r.doi : null;
      const t = doi !== null ? "[" + title + "](https://doi.org/" + doi + ")" : title;
      const authorShort = typeof r.authors === "string" && r.authors.length > 0
        ? String(r.authors).split(";").map(function (s) { return s.trim(); }).filter(Boolean).slice(0, 2).join("; ")
        : "";
      const journal = typeof r.journal === "string" && r.journal.trim().length > 0 ? r.journal.trim() : "";
      // venue：引擎算好的「期刊槽位」——书是出版社（没有就「图书」），论文就是刊名。
      // 书没有刊名，这里要是硬写「期刊未记录」，两本书就会看起来像「元数据全丢」的论文。
      const venue = typeof r.venue === "string" && r.venue.trim().length > 0 ? r.venue.trim() : journal;
      const year = r.year === undefined || r.year === null || r.year === "" ? "" : String(r.year);
      // 审稿意见/编辑决定信没有期刊，明确标出来，别让它冒充论文
      const isReport = /peer[- ]?review|reviewers?'? (comments|reports?)|decision letter/i.test(rawTitle);
      // 引用要素按"可信度"排序：期刊 → 年份 → 作者 → 章节。
      // 期刊与年份**永远出现**（缺失写"未记录"），这样每条来源都能一眼判断可信度；
      // 作者缺失时省略，避免每行都拖一串"作者未记录"。
      const cite = [
        venue || (isReport ? "审稿意见（非期刊文献）" : "期刊未记录"),
        year || "年份未记录",
        authorShort || null,
        r.section ? ("§" + r.section) : null,
      ].filter(Boolean).join(" · ");
      lines.push("");
      lines.push((i + 1) + ". " + t + " — " + cite);
        lines.push("> " + String(r.snippet || "").slice(0, quick ? 200 : 280).replace(/\n/g, " "));
        // 证据升级行必须放在 quick 的提前 return **之前**：quick 档也能显式传 detail=true，
        // 而"半句话证据"正是 620 °C 误读的根因 —— 只要引擎给了原句就照印。
        evidenceDetailLines(r).forEach(function (t) { lines.push(t); });
        figureLines(r).forEach(function (t) { lines.push(t); });
        if (quick) {
          // 快速检索：不带图注/引文链；无 DOI 时补文件名与可点击检索链接，便于继续追查
          if (doi === null) {
            const qk = String(r.search || r.title || "").trim().slice(0, 200);
            const encK = qk.length > 0 ? encodeURIComponent(qk) : "";
            lines.push("无 DOI · 文件：" + String(r.file)
              + (encK ? " · [Semantic Scholar](https://www.semanticscholar.org/search?q=" + encK + ")"
                + " · [Crossref](https://search.crossref.org/?q=" + encK + ")" : ""));
          }
          return;
        }
        if (typeof r.figure === "string" && r.figure.length > 0) {
        lines.push("↳ 图注坐标: " + String(r.figure).slice(0, 220));
      }
      // 引文关联：本证据的参考文献条目；库内命中（[库内]）优先展示，未命中折叠到汇总行
      if (Array.isArray(r.citations) && r.citations.length > 0) {
        const hits = r.citations.filter(function (c) { return c && c.lib && typeof c.lib === "object"; });
        const others = r.citations.filter(function (c) { return !(c && c.lib && typeof c.lib === "object"); });
        lines.push(hits.length > 0
          ? "↳ 引文补充（本证据的参考文献；[库内]=已在库内，可检索引用）"
          : "↳ 引文补充（本证据的参考文献，供补库/深读）");
        hits.slice(0, 5).concat(others.slice(0, 3)).forEach(function (c) {
          lines.push("  · [Ref " + c.n + "] " + String(c.text || "").slice(0, 150));
          if (c.lib) {
            const ldoi = typeof c.lib.doi === "string" && c.lib.doi.length > 0 ? c.lib.doi : null;
            const lt = ldoi !== null ? "[" + String(c.lib.title || "") + "](https://doi.org/" + ldoi + ")" : String(c.lib.title || "");
            const lmeta = [
              typeof c.lib.authors === "string" && c.lib.authors.length > 0 ? String(c.lib.authors).split(";").map(function (s) { return s.trim(); }).filter(Boolean).slice(0, 2).join("; ") : null,
              c.lib.year,
              c.lib.journal,
            ].filter(Boolean).join(" · ");
            let tail = "（即本证据的 Ref " + c.n + "，可检索引用）";
            if (typeof c.lib.zotero_key === "string" && c.lib.zotero_key.length > 0) {
              tail += " · [Zotero 打开](zotero://open-pdf/library/items/" + c.lib.zotero_key + ")";
            }
            lines.push("    [库内] " + lt + (lmeta.length > 0 ? "（" + lmeta + "）" : "") + tail);
          }
        });
        const rest = hits.slice(5).concat(others.slice(3));
        if (rest.length > 0) {
          lines.push("  ↳ 另有 " + rest.length + " 条引文未展开（Ref " + refRange(rest) + "），补库时可按编号定位");
        }
      }
      if (doi !== null) {
        lines.push("[DOI " + doi + "](https://doi.org/" + doi + ")" + (scoreNote !== "" ? scoreNote + r.score : ""));
      } else {
        lines.push("无 DOI" + (scoreNote !== "" ? scoreNote + r.score : "") + " · 文件：" + String(r.file || ""));
        // 元数据不全的文献（审稿意见、补充材料、扫描件）也要能"顺藤摸瓜"：
        // 给可点击的 Semantic Scholar / Crossref 检索链接，而不是只给一串要手工复制的文字。
        const sq = String(r.search || r.title || "").trim().slice(0, 200);
        if (sq.length > 0) {
          const enc = encodeURIComponent(sq);
          lines.push("↳ 检索：" + "[Semantic Scholar](https://www.semanticscholar.org/search?q=" + enc + ")"
            + " · [Crossref](https://search.crossref.org/?q=" + enc + ")");
          lines.push("↳ 检索串（可复制）：" + sq.slice(0, 120));
        }
      }
      // 这里曾经无条件再推一行 r.path：上一行已经印了"文件：<基名>"，绝对路径纯属重复，
      // 还每篇来源泄露一次本机目录结构。定位文件用基名 + 库根即可（kb_stats 里有库路径）。
      if (typeof r.zotero_key === "string" && r.zotero_key.length > 0) {
        lines.push("[在 Zotero 中打开 PDF](zotero://open-pdf/library/items/" + r.zotero_key + ")");
      }
    });
    // #5 通道 C：引擎已把答案渲染成自包含 HTML（只在传 answer 参数时出现）。
    // 抽成函数是为了 quick 分支也能打印路径 —— 之前 quick 在下面提前 return，
    // 结果"HTML 生成了但路径永远不显示"，只有 deep 才看得到（B6）。
    function pushAnswerFile() {
      const af = value.answer_file;
      if (af === null || af === undefined || typeof af !== "object") return;
      lines.push("");
      if (af.ok === true && typeof af.path === "string") {
        // warnings 里既有「按上限裁剪」，也有引注越界、HTML 未配平、外部资源等；统一叫告警。
        const clipped = Array.isArray(af.warnings) && af.warnings.length > 0
          ? " · " + af.warnings.length + " 条告警" : "";
        lines.push("**HTML 答案已生成**（自包含单文件，直接打开 / 打印 / 分享均可）：" + af.path
          + " · " + Math.round((af.bytes || 0) / 1024) + " KB · 模板 " + String(af.template || "") + clipped);
        lines.push("（浏览器打开该文件即可；同一信封重复渲染落到同一文件，不会堆垃圾）");
      } else {
        lines.push("**HTML 渲染失败**：" + String(af.error || "未知原因").slice(0, 200));
      }
    }
    // 收尾声明放在工具输出**最后**：模型对最后一条指令的遵循率明显高于开头那条。
    function pushLastLineNote() {
      lines.push("");
      // 引擎按本次检索拼好的来源声明（查了多大库 / 命中多少 / 多少高度相关）优先：
      // 它比固定句多给了「这次真的动了几篇」，而且数字由引擎算，模型不用自己编。
      const note = (value !== null && typeof value === "object" && typeof value.source_note === "string")
        ? value.source_note.trim() : "";
      if (note.length > 0) {
        lines.push("**回答最后一行必须逐字写**：" + note
          + "（有超出库内证据的推断时，在句末加「推断部分为模型补充」）");
        return;
      }
      lines.push("**回答最后一行必须逐字写**：`以上内容全部由 kb-rag 查询反馈信息整理。`"
        + "（有超出库内证据的推断时写：`以上内容全部由 kb-rag 查询反馈信息整理，推断部分为模型补充。`）");
    }
    // 参考文献块：引擎已按 evidence 下标拼好「[n] 作者. 题目. 刊名, 年份. DOI」一行式条目
    // （一条一行、空行分段、不贴原句），模型整段复制进回答即可 —— 渲染层不重排编号，避免与正文引用块错号。
    function pushRefBlock() {
      const b = (value && typeof value.reference_block === "string") ? value.reference_block.trim() : "";
      if (b.length === 0) return;
      lines.push("");
      lines.push(b);
    }
    if (quick) {
      pushAnswerFile();
      lines.push("");
      lines.push("（快速检索：直接输出查到的信息即可，一两句话答完，无需展开分析；需要深入背景时用 depth=deep 重查）");
      pushRefBlock();
      pushLastLineNote();
      return [{ type: "text", text: kbWrap(lines.join("\n")) }];
    }
    if (Array.isArray(value.related) && value.related.length > 0) {
      lines.push("");
      lines.push("**关联文献（可作补充建议）**");
      value.related.forEach(function (r) {
        const doi = typeof r.doi === "string" && r.doi.length > 0 ? r.doi : null;
        const t = doi !== null
          ? "[" + plainTitle(r.title || r.file || "") + "](https://doi.org/" + doi + ")"
          : plainTitle(r.title || r.file || "");
        const meta = [
          typeof r.authors === "string" && r.authors.length > 0 ? String(r.authors).split(";").map(function (s) { return s.trim(); }).filter(Boolean).slice(0, 2).join("; ") : null,
          r.year,
          r.journal,
        ].filter(Boolean).join(" · ");
        lines.push("- " + t + (meta.length > 0 ? " — " + meta : "") + "（" + String(r.reason || "内容相关") + "）");
      });
    }
    // #5 通道 C：引擎已把答案渲染成自包含 HTML（只在传 answer 参数时出现）。
    // 路径要原样给出（用户复制到浏览器就能开），另附体积与模板，便于判断值不值得点开。
    pushAnswerFile();
    pushRefBlock();
    pushLastLineNote();
    return [{ type: "text", text: kbWrap(lines.join("\n")) }];
  };

  // ── kb_web 渲染（1.9.0）：网络匹配清单 —— 只服务"要不要补库"这个判断，不下载、不入库 ──────
  // 判据（引擎已冻结，契约 §10.2 补充）：**`ok` 只说"这次调用执行了没"，`web_ok` 才是"网上到底有没有东西"**。
  //   · ok:false              → 参数错/调用没跑起来（空 query、来源非法、旧引擎没有 websearch）
  //   · ok:true + web_ok:false → 离线 / 全部源失败：**不是异常**，要给出 errors 摘要 + 手工搜索入口
  //   · ok:true + web_ok:true  → 正常；errors 非空就是"部分来源失败"，已拿到的条目照常显示
  // 每条都给 DOI 链接（能点开核对）+ 180 字摘要（够判断主题，又不吃上下文）。
  const WEB_ENTRY_ORDER = [["scholar", "Scholar"], ["pubmed", "PubMed"], ["arxiv", "arXiv"],
    ["crossref", "Crossref"], ["openalex", "OpenAlex"]];
  function pushWebEntries(lines, urls) {
    const src = (urls !== null && typeof urls === "object") ? urls : {};
    const parts = WEB_ENTRY_ORDER.map(function (pair) {
      const href = typeof src[pair[0]] === "string" ? src[pair[0]] : "";
      return href.length > 0 ? "[" + pair[1] + "](" + href + ")" : pair[1];
    });
    lines.push("");
    lines.push("搜索入口：" + parts.join(" / "));
  }
  // 旧引擎/守护进程异常时的兜底入口：引擎给不了 search_urls 就自己拼（与引擎 _web_search_urls 同形）。
  function webSearchUrlsOf(query) {
    const q = encodeURIComponent(String(query === undefined || query === null ? "" : query).trim());
    return {
      scholar: "https://scholar.google.com/scholar?q=" + q,
      pubmed: "https://pubmed.ncbi.nlm.nih.gov/?term=" + q,
      arxiv: "https://arxiv.org/search/?query=" + q + "&searchtype=all",
      crossref: "https://search.crossref.org/?q=" + q,
      openalex: "https://api.openalex.org/works?search=" + q,
    };
  }
  function webAuthorsOf(r) {
    const list = Array.isArray(r && r.authors) ? r.authors : [];
    return list.filter(function (s) { return typeof s === "string" && s.length > 0; }).slice(0, 3).join("; ");
  }
  function webErrorsText(errors) {
    return errors.map(function (e) {
      return String((e && e.source) || "?") + "（" + String((e && e.error) || "失败").slice(0, 80) + "）";
    }).join("、");
  }
  const renderWeb = (_args, value) => {
    if (value !== null && typeof value === "object" && value.kb_rag_disabled === true) return closedBlock(value);
    if (value === null || typeof value !== "object") return [{ type: "text", text: String(value) }];
    const items = Array.isArray(value.results) ? value.results : [];
    const errors = Array.isArray(value.errors) ? value.errors : [];
    // 旧引擎没有 web_ok：按"结果说了算"处理（有结果就是 true，没有也不冒充"未完成"，走无命中分支）
    const webOk = value.web_ok !== false;
    const lines = [];
    if (value.ok === false) {
      lines.push("**网络检索失败**：" + String(value.error || "引擎未给出原因").slice(0, 200));
      errors.forEach(function (e) {
        lines.push("· " + String((e && e.source) || "?") + "：" + String((e && e.error) || "失败").slice(0, 160));
      });
      pushWebEntries(lines, value.search_urls);
      return [{ type: "text", text: lines.join("\n") }];
    }
    lines.push("**网络匹配 · " + items.length + " 条**"
      + (typeof value.ms === "number" ? " · " + value.ms + "ms" : "")
      + (value.cached === true ? " · 缓存命中" : "")
      + (Array.isArray(value.sources) && value.sources.length > 0 ? " · 源 " + value.sources.join("/") : ""));
    if (items.length === 0) {
      lines.push("");
      if (webOk === false) {
        // 离线 / 全部源失败：这是**结论**不是故障 —— 说清为什么、并给手工入口，别让模型去换词试。
        lines.push("**网络检索未完成**：" + String(value.error
          || (errors.length > 0 ? webErrorsText(errors) : "所有来源都没有返回结果")).slice(0, 240));
        errors.forEach(function (e) {
          lines.push("· " + String((e && e.source) || "?") + "：" + String((e && e.error) || "失败").slice(0, 160));
        });
      } else {
        lines.push("网络检索没有匹配到文献"
          + (typeof value.query === "string" && value.query.length > 0
            ? "（query：" + value.query.slice(0, 80) + "）" : "")
          + "。换 2–3 个更宽的英文术语重试，或用下面的搜索入口人工确认。");
      }
    }
    items.forEach(function (r, i) {
      const doi = r && typeof r.doi === "string" && r.doi.length > 0 ? r.doi : null;
      const title = String((r && r.title) || "(无标题)").slice(0, 200);
      const meta = [webAuthorsOf(r), r && r.year, r && r.venue].filter(Boolean).join(" · ");
      lines.push("");
      lines.push((i + 1) + ". " + (doi !== null ? "[" + title + "](https://doi.org/" + doi + ")" : title)
        + (meta.length > 0 ? " — " + meta : ""));
      const bits = [];
      if (doi !== null) bits.push("DOI " + doi);
      if (r && typeof r.citations === "number") bits.push("被引 " + r.citations);
      if (r && typeof r.source === "string" && r.source.length > 0) bits.push("源 " + r.source);
      if (r && typeof r.oa_pdf === "string" && r.oa_pdf.length > 0) bits.push("OA PDF：[PDF](" + r.oa_pdf + ")");
      if (bits.length > 0) lines.push("   " + bits.join(" · "));
      const abs = String((r && r.abstract) || "").replace(/\s+/g, " ").trim();
      if (abs.length > 0) lines.push("   摘要：" + abs.slice(0, 180));
    });
    if (items.length > 0 && errors.length > 0) {
      lines.push("");
      lines.push("部分来源失败：" + webErrorsText(errors));
    }
    pushWebEntries(lines, value.search_urls);
    if (items.length > 0) {
      lines.push("");
      lines.push("下一步：把要引用的条目用 kb_fetch({identifiers:[<DOI>], ingest:true}) 补进库，"
        + "再 kb_search 引用原文；本工具只做匹配，不下载、不入库。");
    }
    return [{ type: "text", text: lines.join("\n") }];
  };

  // ── kb_verify 渲染（1.7.0）：把 verdict 机器码翻成中文口径 ────────────────────
  // 为什么宿主侧必须翻译：verdict 只有 matched / author_claim / mismatch / not_found 四个词，
  // 直接丢给模型它会自己"解释"成"差不多对"  —— 而 author_claim 的真实含义是
  // 「原句只是作者推断/预期，不能当实测」，这正是 620 °C 误读的那一步。
  const CAVEAT_TEXT = "ℹ 数字在库内，但原句里没有 claim 的语境词（中文 claim + 英文库时恒为此）——matched 只代表“这个数存在”，不代表这句话被支持";
  const VERDICT_TEXT = {
    matched: "原句支持（可当原文陈述引用）",
    author_claim: "原文只是推断·不得当实测",
    mismatch: "同单位数值不符（并列说明，不要取平均）",
    not_found: "库内无此数",
  };
  const renderVerify = (_args, value) => {
    if (value !== null && typeof value === "object" && value.kb_rag_disabled === true) return closedBlock(value);
    if (value === null || typeof value !== "object") return [{ type: "text", text: kbWrap(String(value)) }];
    if (value.mode === "answer") {
      if (value.ok === false) {
        return [{ type: "text", text: kbWrap("**答案审计失败**：" + String(value.error || "未知原因")) }];
      }
      const report = typeof value.report_md === "string" && value.report_md.trim()
        ? value.report_md
        : ("**答案审计**\n" + JSON.stringify(value.summary || {}));
      return [{ type: "text", text: kbWrap(report) }];
    }
    const claims = Array.isArray(value.claims) ? value.claims : [];
    const lines = ["**数字核对 · kb_verify**（" + claims.length + " 条 claim"
      + (typeof value.ms === "number" ? " · " + value.ms + "ms" : "") + "）"];
    if (claims.length === 0) {
      lines.push("引擎没有返回任何 claim 结论。先用 kb_search 取回原句，再用 claim 的原文措辞重新核对。");
      return [{ type: "text", text: kbWrap(lines.join("\n")) }];
    }
    claims.forEach(function (c, i) {
      const claim = String((c && c.claim) || "(空 claim)");
      const verdict = String((c && c.verdict) || "not_found");
      const label = VERDICT_TEXT[verdict] || verdict;
      lines.push("");
      lines.push((i + 1) + ". " + claim + " → **" + label + "**" + flagText(c && c.flags));
      const q = typeof (c && c.best_quote) === "string" ? c.best_quote.trim() : "";
      if (q.length > 0) lines.push("   ❝ 原句：" + clipOne(q, 500));
      // 上下文是判"这句话在描述什么程序/条件"的关键：620 °C 那次就是靠相邻句的
      // "soaking temperature 850 °C … down to 620 °C" 才看清它只是慢冷终点。
      const cctx = typeof (c && c.context) === "string" ? c.context.trim() : "";
      if (cctx.length > 0 && clipOne(cctx, 500) !== clipOne(q, 500)) lines.push("   ↳ 上下文：" + clipOne(cctx, 300));
      // term_match=false：数字在库里，但库里没有 claim 的语境词。跨语言（中文 claim + 英文库）恒为此，
      // 此时 matched 只代表“这个数存在”，不代表“这句话被支持”——不写出来，模型会把 matched 当“原文证实”。
      if (verdict === "matched" && c && c.term_match === false) lines.push("   " + CAVEAT_TEXT);
      const loc = typeof (c && c.locator) === "string" ? c.locator.trim() : "";
      if (loc.length > 0) lines.push("   ↳ 定位：" + clipOne(loc, 240));
      const matches = Array.isArray(c && c.matches) ? c.matches : [];
      matches.slice(0, 2).forEach(function (m) {
        const mq = typeof (m && m.quote) === "string" ? clipOne(m.quote, 200) : "";
        if (mq.length === 0) return;
        const mloc = typeof (m && m.locator) === "string" ? " · " + clipOne(m.locator, 120) : "";
        lines.push("   · 候选：" + mq + flagText(m && m.flags) + mloc);
      });
    });
    lines.push("");
    lines.push("用法：matched=可当原文陈述引用（挂 DOI）；author_claim=只能写「作者推断/预期」；"
      + "mismatch=写「库内数值不一致」并列出候选；not_found=写「库内无数据」，不给数字。");
    return [{ type: "text", text: kbWrap(lines.join("\n")) }];
  };

  // ── 真实插图（对话贴图）的取图渲染 ─────────────────────────────────────────
  const renderFigures = (_args, value) => {
    if (value !== null && typeof value === "object" && value.kb_rag_disabled === true) return closedBlock(value)
    if (value === null || typeof value !== "object") return [{ type: "text", text: kbWrap(String(value)) }]
    if (value.ok === false) {
      return [{ type: "text", text: kbWrap("**取图失败**：" + String(value.error || "未知原因").slice(0, 300)) }]
    }
    const lines = []
    const ex = (value !== null && typeof value.extract === "object" && value.extract !== null)
      ? value.extract : {}
    if (value.mode === "all") {
      lines.push("**全库补图 · kb_figures**：" + String(value.docs || 0) + " 篇里 "
        + String(value.docs_with_figures || 0) + " 篇有图，共 " + String(value.count || 0) + " 张")
      lines.push("新增 " + String(ex.added || 0) + " · 跳过 " + String(ex.skipped || 0)
        + " · 源文件缺失 " + String(ex.missing || 0) + " 篇 · 预算截断 " + String(ex.truncated || 0) + " 篇")
      if (Array.isArray(ex.errors) && ex.errors.length > 0) {
        lines.push("错误 " + ex.errors.length + " 条（首条：" + String((ex.errors[0] && ex.errors[0].error) || "").slice(0, 140) + "）")
      }
      if (typeof value.note === "string" && value.note.length > 0) lines.push(String(value.note))
      return [{ type: "text", text: kbWrap(lines.join("\n")) }]
    }
      if (value.mode === "batch") {
        const list = Array.isArray(value.docs) ? value.docs : []
        lines.push("**真实插图 · kb_figures**（批量 " + String(value.targets || list.length)
          + " 篇 · 库内共 " + String(value.count || 0) + " 张 · 本次返回 "
          + String(value.returned === undefined ? 0 : value.returned) + " 张）")
        if (ex.added || ex.skipped || ex.missing) {
          lines.push("抽取：新增 " + String(ex.added || 0) + " · 已有 " + String(ex.skipped || 0)
            + (ex.missing ? " · 源文件缺失 " + String(ex.missing) + " 篇" : ""))
        }
        list.forEach(function (item, i) {
          const d = (item && typeof item.doc === "object" && item.doc !== null) ? item.doc : {}
          const figs = (item && Array.isArray(item.figures)) ? item.figures : []
          lines.push("")
          lines.push((i + 1) + ". doc " + String(d.id === undefined ? "" : d.id) + " · "
            + String(d.title || d.file || "") + "（"
            + String(item && item.count !== undefined ? item.count : figs.length) + " 张）")
          figs.slice(0, 2).forEach(function (f) {
            if (f && typeof f.md === "string" && f.md.length > 0) lines.push("   " + f.md)
          })
        })
        lines.push("")
        lines.push("（每篇最多印 2 张；其余用 `kb_figures({doc: <id>})` 单独取。"
          + "把 `![..](<路径>)` 原样写进回复即可在对话里显示原图。）")
        return [{ type: "text", text: lines.join("\n") }]
      }
    const doc = (typeof value.doc === "object" && value.doc !== null) ? value.doc : {}
    lines.push("**真实插图 · kb_figures**（" + String(doc.id === undefined ? "" : doc.id) + " · "
      + String(doc.title || doc.file || "") + "）")
    if (ex.added || ex.skipped || ex.missing) {
      lines.push("抽取：新增 " + String(ex.added || 0) + " · 已有 " + String(ex.skipped || 0)
        + (ex.missing ? " · 源文件缺失" : "") + (ex.truncated ? " · 预算截断" : ""))
    }
    const figs = Array.isArray(value.figures) ? value.figures : []
    if (figs.length === 0) {
      if (typeof value.note === "string" && value.note.length > 0) lines.push(String(value.note))
      return [{ type: "text", text: kbWrap(lines.join("\n")) }]
    }
    figs.forEach(function (f, i) {
      if (f === null || typeof f !== "object") return
      const head = ["p." + String(f.page), f.label ? String(f.label) : null,
        f.cite ? String(f.cite) : null,
        (f.w && f.h) ? (String(f.w) + "×" + String(f.h)) : null].filter(Boolean).join(" · ")
      lines.push("")
      lines.push((i + 1) + ". " + head + (f.missing === true ? "（文件缺失）" : ""))
      if (typeof f.md === "string" && f.md.length > 0) lines.push(f.md)
      const cap = typeof f.caption === "string" ? f.caption.trim() : ""
      if (cap.length > 0) lines.push("↳ 图注：" + clipOne(cap, 240))
      else lines.push("↳ 图注：（原文无图注）" + (f.cite ? " " + String(f.cite) : ""))
    })
    lines.push("")
    lines.push("（把 `![..](<路径>)` 那几行**原样**写进回复即可在对话里显示原图；只贴与结论直接相关的 1–2 张。）")
    if (Array.isArray(value.other_matches) && value.other_matches.length > 1) {
      lines.push("同名的其他匹配：" + value.other_matches.map(function (m) {
        return String(m && m.id) + "·" + String((m && (m.title || m.file)) || "")
      }).join(" | "))
    }
    return [{ type: "text", text: kbWrap(lines.join("\n")) }]
  };

  const presentQueryCall = (args) => ({ card: "generic", title: args.query, kind: "other", rawInput: args.query });

  const filterSchema = {
    type: "object",
    additionalProperties: false,
    description: "可选元数据预过滤。",
    properties: {
      authors: { type: "string", description: "作者子串匹配（如 Zhang）。" },
      title: { type: "string", description: "标题子串匹配。" },
      journal: { type: "string", description: "期刊子串匹配。入库时自动抽取（PDF `/Subject` 的「刊名, doi:…」前缀、XMP 的 prism:publicationName、首页/文档头的「刊名 卷, 页 (年). DOI」引证行）；老库或抽不到的用引擎 `meta_fix` 按 DOI 回填。仍为 NULL 的条目用它过滤会漏掉——那一类改用 authors/year/title。" },
      kind: { type: "string", description: "文件类型：pdf/txt/md/docx。" },
      section: { type: "string", description: "章节子串匹配（如 Methods、Results、方法）。" },
      doc_id: { type: "integer", description: "单篇文献 id（docs.id；检索结果与 kb_stats.recent 里都有）。" },
      path_prefix: { type: "string", description: "目录或文件路径前缀（按库内文档的绝对路径匹配）；用来只看某个文件夹或某一篇。" },
      year: { oneOf: [{ type: "integer", description: "精确年份（如 2024）。" }, { type: "string", description: "年份比较式（如 \">=2020\"）。" }], description: "年份过滤。" },
    },
  };

  // 证据升级参数（1.7.0，kb_search / kb_rag 共用同一份声明）：
  // **宿主侧不写默认值** —— 默认由引擎按 depth 决定（quick: detail=false、context=1；
  // deep: detail=true、context=2）。两边各写一套默认值会让"同一个 quick 调用"出现三种口径。
  // 代价分档写进描述：quote/context 便宜（每条 +1–2 行），paragraph/neighbors 明显增加 token。
  const evidenceParams = {
    detail: { type: "boolean", description: "详细查询档（默认：quick 模式 false、deep 模式 true）。true 时引擎附原文整段 `paragraph` 与相邻块 `neighbors`（**明显增加 token**，用于核对方法段前后文）。写关键数字前想看清上下文时开它，而不是换词重试。" },
    quote: { type: "boolean", description: "附命中所在的**原句逐字**（默认 true）。便宜（每条约 +1 行），强烈建议保持开：数字只能引用这个字段的原句，不要用 snippet 转述。" },
    context: { type: "integer", description: "原句前后各取几句组成 `context`（默认 quick 1 / deep 2）。便宜；遇到「presumed / expected / initial」这类措辞要看前后文时调到 2–3。" },
    paragraph: { type: "boolean", description: "附原文整段 `paragraph`（默认 = detail）。比 quote 贵得多，只在需要核对完整方法段时开。" },
    neighbors: { type: "boolean", description: "附相邻块 `neighbors`（同文档 seq±1，默认 = detail）。最贵的一项；核对时序/前后程序段时开。" },
  };

  // 15 个工具集中注册：包成函数是为了支持**硬关闭**（运行时撤掉再恢复，不用重启 DSH）
  function registerAllTools() {
  reg(tool({
    name: "kb_ingest",
    description: "把本地文档（PDF/TXT/MD/DOCX）导入 DSH 知识库并建立索引（轻量 RAG 工作流的入库步骤）。支持单个文件或目录（递归扫描并只处理 PDF/TXT/MD/DOCX）；按章节切分并抽取元数据（标题/作者/年份/DOI）；同时用本地 bge-small 模型生成向量（数据默认持久化在共享数据根的 kb/，可用 kb_root 覆盖；旧工作区 .kb 不再自动扫描）。已入库且内容未变的文件自动跳过；同一内容（sha256 相同）在其他路径已入库时标记为 duplicate 跳过（增量）。paths 用工作区内的相对路径或绝对路径。**省略 paths 时入默认收件箱 <DSH_HOME>/kb-rag/inbox**（Windows 通常是 C:\\Users\\<你>\\.dsh\\kb-rag\\inbox）：交互式会话会先问一次（默认收件箱 / 当前工作区 / 先不入库），问不了（MCP、TUI、超时）就直接用默认收件箱；收件箱为空时明确报错并给出该路径，不会假装入库成功。入库后用 kb_search 检索、kb_rag 问答、kb_stats 看统计。重复调用安全。metadata_only=true 只刷新元数据（秒级，不重切块/不重嵌入，适合引擎升级后让老库的标题/作者/DOI 生效）；rebuild=true 原地重灌库内全部已入库文档（不会因传目录而重复入库）；大批量会自动转后台并返回 job_id，用 kb_status 轮询。入库 PDF 时会顺带把插图裁下来存到 <库根>/figures/（KB_FIGURES_INGEST=0 可关；老库用 kb_figures 补）。budget_s：本批总墙钟上限（秒，0=不限）；超预算会把剩余条目跳过并记录，可用 KB_BATCH_BUDGET_S 设默认。",
    parameters: {
      // paths 与 rebuild 二选一：rebuild=true 时引擎按库内现有路径重灌，不需要 paths；
      // 都不传时走默认收件箱（先问一次，问不了用默认）。
      paths: { type: "array", items: { type: "string" }, description: "要入库的文件或目录路径列表。省略时入默认收件箱 <DSH_HOME>/kb-rag/inbox，交互式会话会先问一次；rebuild=true 时也不需要它。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
      force: { type: "boolean", description: "true 时强制重新解析并重新编码向量（默认 false）。" },
      metadata_only: { type: "boolean", description: "true 时只刷新元数据（重抽标题/作者/年份/期刊/DOI，秒级；不重切块、不重嵌入；内容已变的文件不动）。" },
      rebuild: { type: "boolean", description: "true 时原地重灌库内全部已入库文档（路径取自库内，可省略 paths）。大批量会自动转后台并返回 job_id。" },
      budget_s: { type: "number", description: "本批总墙钟上限（秒，0=不限；默认取环境变量 KB_BATCH_BUDGET_S）。超预算时剩余条目逐条记为 skipped、reason=budget（计入 totals.deferred），整批仍算跑完。" },
    },
    output: { schema: { type: "json" }, render: withNotes("kb_ingest", renderIngest), presentationMeta: ingestMeta },
    timeoutMs: 1800000,
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      // 安装未完成时先返回可操作的说明，不启动入库任务。
      return ingestSetupGate(exec, root).then(function (gate) {
        if (gate !== null && gate.blocked !== null) return gate.blocked;
        const probe = gate !== null && gate.probe ? gate.probe : null;
        const base = {
          kb_root: root,
          force: args.force === true,
          metadata_only: args.metadata_only === true,
          rebuild: args.rebuild === true,
          async_if_large: true,
          budget_s: args.budget_s,
        };
        // 首次入库（库还是空的）只要有后台任务通道就转后台：
        // 它是最慢的一次（模型冷加载 + 建向量），用户需要看得见进度。
        if (jobsService() !== null && probe !== null && probe.docs === 0 && args.metadata_only !== true) {
          base.async_threshold = 1;
        }
        // 每次真实入库都起一个会话层进度任务：同步路径（篇数 ≤ 阈值）以前**完全**没有进度，
        // 现在由 live_progress_path 把逐篇数字送到卡片；metadata_only 是秒级操作，不建任务。
        const call = function (paths) {
          const tracker = args.metadata_only === true
            ? null
            : startIngestJob(exec, "kb-ingest", root, "入库 · " + ingestLabelOf(args, paths));
          const payload = Object.assign({ paths: paths }, base);
          if (tracker !== null) payload.live_progress_path = tracker.livePath;
          return runEngine("ingest", payload, exec).then(function (resp) {
            if (tracker !== null) tracker.end(resp);
            return attachIngestProgress(resp, tracker);
          }, function (err) {
            if (tracker !== null) tracker.fail(err);
            throw err;
          });
        };
        if (args.rebuild === true || (Array.isArray(args.paths) && args.paths.length > 0)) {
          return call(args.paths);
        }
        // 没给路径：先问一次再用默认收件箱（见 pickIngestPaths）。
        return pickIngestPaths(exec).then(function (pick) {
          if (pick.kind === "cancel") {
            throw new Error("用户选择先不入库：本轮未改动知识库。收件箱：" + defaultInboxDir());
          }
          const dir = pick.paths[0];
          if (countIngestible(dir, 1) === 0) {
            throw new Error("入库目录为空或不存在：" + dir
              + "（只处理 PDF/TXT/MD/DOCX）。把文件放进这个目录，或用 paths 指定别处。");
          }
          return call([dir]);
        });
      });
    },
  }));

  reg(tool({
    name: "kb_search",
    description: "在知识库中做混合检索（关键词 BM25 + 向量余弦，RRF 融合，×章节权重），返回最相关片段及精确来源（文件/标题/作者/年份/期刊/DOI/章节）。想在已入库文档中查找事实、数据或术语时优先于直接读文件（更省 token）。depth 双模式：quick（默认）=快速检索，混合召回直出、跳过精排与引文扩展，亚秒级响应，适合事实性查询；工具返回后立即作答，不展开背景与延伸分析；deep=深度检索，bge-reranker 精排 + 引文链 + 关联文献（适合领域调研与综述性问题）。query 的语言要和库内正文一致：英文库先把中文问句转写成英文术语串（BM25 对中文空转，只靠向量侧跨语言匹配会明显变差）；中文库直接用中文术语；写法为 3–12 个词，结构「材料/体系 + 方法/工艺 + 性质/表征」（如 \"graphene CVD copper single crystal nucleation suppression\"），不要用整句问句，年份/期刊/作者请放 filters，需要中文文献时用用户原话另发一条中文查询；引擎按原样检索，不会替你翻译；mode 可选 keyword/vector/hybrid（默认 hybrid）；filters 支持 authors/title/journal/kind/section/year 元数据预过滤（year 可用 \">=2020\" 形式），以及 doc_id / path_prefix 范围过滤（只看某一篇或某个文件夹）；journal 由入库时自动抽取（PDF 元数据 / XMP / 引证行），老库可用引擎 `meta_fix` 按 DOI 回填，抓不到的为 NULL。查询范围由会话开始时的范围询问或 kb_scope 工具控制；返回的 scope/scope_note 指明当前范围。strict 可选（true=严格模式：答案仅基于本次结果，禁止库外知识/常识外延；默认继承 kb_scope 设置）。回答用户时必须标注来源：正文引用统一写 `[文献标题, 年份](https://doi.org/DOI)`（用来源字段里的 doi，保证能点开；标题超过 40 字截断加「…」，年份缺失写「年份未记录」）；无 DOI 时写纯文本 `（标题, 年份, 文件名）`。**不要**只写 `[n]` 或把 `[n]` 当链接文字。无命中时先检查是否已入库（kb_stats）。相同查询命中**进程内**缓存（默认 memory，不落盘）；要跨进程复用再传 cache=disk——多会话并发时落盘会因写锁拖慢（实测 8 并发 9.7→2.45 QPS、p95 7.6 s），必要时用 cache=off。插图：命中篇目可能带 figures（真实插图，含现成的 `![图注](<路径>)`）—— 与结论直接相关的图可把那条 md 原样写进回复（客户端直接渲染原图）；要某篇的全部图或给老库补图用 kb_figures。",
    parameters: {
      query: { type: "string", required: true, description: "检索词：3–12 个术语，语言与库内正文一致（英文库用英文术语串，中文库用中文术语），结构「材料/体系 + 方法/工艺 + 性质/表征」（如 \"graphene CVD copper single crystal nucleation suppression\"）；限定条件放 filters；引擎按原样检索、不翻译。需要中文文献时用中文原话另发一条查询。" },
      depth: { type: "string", enum: ["quick", "deep"], description: "quick=快速检索（默认：无精排/引文链/关联文献，响应最快，适合查个信息）；deep=深度检索（精排+引文链+关联文献，适合领域调研与综述性问题）。不传按 quick；深度没有会话默认，要深就这一次传 deep。" },
      top_k: { type: "integer", description: "返回结果数（默认 quick 3 / deep 5，上限 10）。" },
      snippet: { type: "integer", description: "片段长度字符数（默认 quick 300 / deep 400）。" },
      cache: { type: "string", enum: ["memory", "disk", "off"], description: "查询缓存档位（默认 memory，可不传）：memory=进程内 LRU，重复查询 0 ms 且**不落盘**；disk=同时写库（跨进程/跨重启可复用，但多会话并发会抢 SQLite 写锁——实测 8 并发吞吐 9.7→2.45 QPS、p95 7.6 s）；off=关闭（压测/排查用）。" },
      mode: { type: "string", enum: ["keyword", "vector", "hybrid"], description: "检索模式（默认 hybrid）。" },
      rerank: { type: "boolean", description: "是否启用 bge-reranker-base 精排（默认 quick 关 / deep 开）。短术语查询想要更准时传 true，代价约 +0.5–1.5s。" },
      related: { type: "boolean", description: "true 时附带 related 关联文献列表（默认 quick 关 / deep 开，供补充建议引用）。" },
      strict: { type: "boolean", description: "严格模式：true 时答案仅基于本次检索结果，禁止补充库外知识/常识外延（默认继承 kb_scope 的 strict 设置）。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
      probe: { type: "boolean", description: "true 时只做意图探针：快速召回 Top-5 的标题/作者/年份，不返回正文、不生成答案（约 0.3s）。用于“开放问题但用户没说要多深”时先看一眼库里有什么、再决定是否问用户；事实问题不要用它。" },
      filters: filterSchema,
      ...evidenceParams,
    },
    output: { schema: { type: "json" }, render: withNotes("kb_search", renderSources), presentationMeta: sourcesMeta },
    presentCall: presentQueryCall,
    async execute(args, exec) {
      const strict = args.strict === undefined ? stateOf(exec).strict : args.strict === true;
      const root = await kbRootOf(args, exec);
      // 首次准备门（检索侧）：缺 embed → 本次纯关键词；缺 rerank → 本次关精排。
      // 两条都是"降级返回真结果"，绝不因为模型没下载就把调用挂住几分钟。
      const prep = prepareVectorCall(exec, root, {
        depth: args.depth === undefined ? "quick" : args.depth,
        mode: args.mode,
        rerank: args.rerank,
      });
      if (args.probe === true) {
        const probe = prep.then(function (p) {
          return runEngine("search", {
            query: args.query,
            depth: "quick",
            top_k: args.top_k === undefined ? PROBE_TOP_K : args.top_k,
            snippet: 40,
            mode: p.mode,
            filters: args.filters,
            kb_root: root,
          }, exec).then(toProbe).then(function (v) { return tagSetup(v, p); });
        });
        return prep.then(function (p) {
          return scopeWrapped(exec, probe, strict, root).then(function (v) { return tagSetup(v, p); });
        });
      }
      const call = prep.then(function (p) {
        return runEngine("search", {
        query: args.query,
        query_no: bumpQueryNo(exec),
        depth: args.depth === undefined ? "quick" : args.depth,
        top_k: args.top_k,
        snippet: args.snippet,
        cache: args.cache,
        mode: p.mode,
        rerank: p.rerank,
        related: args.related,
        // 证据升级参数透传：未传即不留键（JSON 序列化会丢掉 undefined），
        // 由引擎按 depth 取缺省 —— 老逻辑（depth 决定默认）因此原样保留。
        detail: args.detail,
        quote: args.quote,
        context: args.context,
        paragraph: args.paragraph,
        neighbors: args.neighbors,
        filters: args.filters,
        kb_root: root,
        }, exec).then(function (v) { return tagSetup(v, p); });
      });
      return prep.then(function (p) {
        return scopeWrapped(exec, call, strict, root).then(function (v) { return tagSetup(v, p); });
      });
    },
  }));

  reg(tool({
    name: "kb_rag",
    description: "在知识库中检索证据片段供当前模型直接作答：基于 evidence 回答问题，每个事实后写 `[文献标题, 年份](https://doi.org/DOI)`（标题/年份/DOI 都取对应 evidence 条目；标题超过 40 字截断加「…」，年份缺失写「年份未记录」）。DOI 为 null 时写纯文本 `（标题, 年份, 文件名）`（文件名过长截到约 60 字符）。**不要**把引用写成 `[n]`、`[n](DOI)` 或只写数字——`[n]` 只用于来源列表编号和 `answer.fields.refs`，正文里出现即为格式错误。depth 双模式：quick（**默认**，第一跳）=快速检索，仅基于少量证据直接作答，不展开论述；deep（第二跳）=深度检索，重排序 + 引文关联 + 相关文献全链路，回答可综合多篇展开论述（适合领域调研）。strict 可选（true=严格模式：仅基于 evidence 作答，禁止补充库外知识/常识外延或未出现在 evidence 中的文献数据，证据不足直接说明无法回答；默认继承 kb_scope 设置，当前默认 false）。filters 支持 authors/title/journal/kind/section/year 与 doc_id/path_prefix 范围过滤（只看某一篇或某个文件夹）。资料不足时明确回答\"根据现有资料无法回答\"；多源冲突时分别列出并说明来源。答案末尾的补充建议按来源分三列（哪列为空就整列省略）：①「库内可查（循引文找到）」——citations 里标 [库内] 的文献，必须写出关系链「《被引文献》(作者, 年份) 被 [证据编号] 的引文 Ref n 引用，已在库内可直接提问」；②「建议补库（循引文发现）」——citations 未命中库内的条目，注明被 Ref n 引用、尚不在库内，可用 Ref 编号定位下载；③「相关文献」——related 列表（同作者/同期刊/主题相似的库内文献，元数据相似）。每条推荐的理由必须写明属于哪种，引文关联的必须带关系链，不得混列；若库内缺少关键资料，明确指出应补充哪些文献/主题（用户重视此提示）。回答**最后一行**照抄工具结果里的 `source_note`，再**另起一行**照抄结果里给的那行 `stats_line`（形如「深度检索 · 混合检索 · 检索 412 ms · 精排 280 ms · 库内 318 篇 · 本次访问 12 篇」；没给就不写）（形如「以上内容全部由 kb-rag 查询本地文献库中 318 篇文献整理：其中主题相关 12 篇，高度相关 3 篇。」；工具没给时写「以上内容全部由 kb-rag 查询反馈信息整理。」；有超出库内证据的推断就在句末加「，推断部分为模型补充」）。这是知识库 RAG 问答的唯一入口；查询范围由会话开始时的范围询问或 kb_scope 工具控制。插图：evidence 可能带 figures（含现成 `![图注](<路径>)`），与结论直接相关的 1–2 张把 md 原样写进回复即可在对话里显示原图；不要堆图。",
    parameters: {
      query: { type: "string", required: true, description: "要回答的问题：请先转写成 3–12 个检索词，语言与库内正文一致（英文库用英文术语，中文库用中文术语；不要整句中文问句）。引擎按原样检索、不替你翻译。" },
      depth: { type: "string", enum: ["quick", "deep"], description: "quick=快速检索（**默认**，第一跳：少量证据直接给答案，不展开）；deep=深度检索（第二跳：精排+引文链+关联文献，回答展开背景，适合跨文献综合）。不传按 quick；深度没有会话默认，要深就这一次传 deep。" },
      top_k: { type: "integer", description: "证据条数（默认 quick 2 / deep 3，上限 10）。" },
      rerank: { type: "boolean", description: "是否启用精排（默认 quick 关 / deep 开）。短术语查询想要更准时传 true，代价约 +0.5–1.5s。" },
      related: { type: "boolean", description: "true 时附带 related 关联文献列表供补充建议引用（默认 quick 关 / deep 开）。" },
      strict: { type: "boolean", description: "严格模式：true 时仅基于 evidence 作答，禁止库外知识补充（默认继承 kb_scope 的 strict 设置）。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
      probe: { type: "boolean", description: "true 时只做意图探针（走 search）：快速召回 Top-5 的标题/作者/年份，不返回证据正文、不生成答案（约 0.3s）。用于“开放问题但用户没说要多深”时先看一眼库里有什么；确认粒度后再用正常调用作答。" },
      filters: filterSchema,
      ...evidenceParams,
      cache: { type: "string", enum: ["memory", "disk", "off"], description: "查询缓存档位（默认 memory，可不传）：memory=进程内 LRU，重复查询 0 ms 且**不落盘**；disk=同时写库（跨进程/跨重启可复用，但多会话并发会抢 SQLite 写锁——实测 8 并发吞吐 9.7→2.45 QPS、p95 7.6 s）；off=关闭（压测/排查用）。" },
      answer: answerSchema,
    },
    output: { schema: { type: "json" }, render: withNotes("kb_rag", renderSources), presentationMeta: sourcesMeta },
    presentCall: presentQueryCall,
    async execute(args, exec) {
      const strict = args.strict === undefined ? stateOf(exec).strict : args.strict === true;
      const root = await kbRootOf(args, exec);
      if (args.probe === true) {
        // 探针同样走首次准备门：它也是 hybrid 检索，缺 embed 时不该在引擎里静默下载。
        const probe = prepareVectorCall(exec, root, { depth: "quick", mode: "hybrid" })
          .then(function (p) {
            return runEngine("search", {
              query: args.query,
              depth: "quick",
              top_k: args.top_k === undefined ? PROBE_TOP_K : args.top_k,
              snippet: 40,
              mode: p.mode,
              filters: args.filters,
              kb_root: root,
            }, exec).then(toProbe).then(function (v) { return tagSetup(v, p); });
          });
        return scopeWrapped(exec, probe, strict, root);
      }
      // 先等一次持久化默认值（/kb save 写进 state.json 的 scope/depth/format 等）再决定参数。
      // 否则新会话/重启后的**第一次**调用总是用内置默认：state 的异步加载比 execute 晚到，
      // `/kb format compare` 会看起来"设了但第一问不生效"。loadPersistedDefaults 自身缓存
      // 那个 promise，所以后续调用零成本。
      return loadPersistedDefaults(root, exec).then(function () {
        backfillPersisted(stateOf(exec));
        return prepareVectorCall(exec, root, {
          depth: args.depth === undefined ? "quick" : args.depth,
          mode: "hybrid",
          rerank: args.rerank,
        }).then(function (p) {
        const call = runEngine("rag", {
          query: args.query,
          query_no: bumpQueryNo(exec),
          depth: args.depth === undefined ? "quick" : args.depth,
          top_k: args.top_k,
          rerank: p.rerank,
          related: args.related,
          // 证据升级参数透传（与 kb_search 同一份声明、同一套缺省：由 depth 决定）
          detail: args.detail,
          quote: args.quote,
          context: args.context,
          paragraph: args.paragraph,
          neighbors: args.neighbors,
          cache: args.cache,
          filters: args.filters,
          answer: applyFormatDefault(exec, args.answer),
          kb_root: root,
        }, exec).then(function (v) { return tagSetup(v, p); });
        return scopeWrapped(exec, call, strict, root).then(function (v) { return tagSetup(v, p); });
        });
      });
    },
  }));

  // 1.7.0 新增：数字核对。放在 kb_rag 之后 —— agent 的典型路径是"先检索 → 写答案前逐条核对"。
  reg(tool({
    name: "kb_verify",
    description: "**两种模式，二选一**：① 写关键数字前传 `claims` 逐条核对；② 交付后传 `answer` 审计整份 markdown（`depth` 默认 section，可选 block/doc；返回 `checks` / `integrity` / `format` / `summary` / `report_md`；verdict=fail 的条目回原文重抄或降级为推断，改完再跑一次）。**写关键数字（温度/配比/时间/尺寸）之前先调用它**：把准备写进答案的每条 claim 逐条丢进库内核对，确认这句话在原文里到底是**实测/陈述**还是**作者推断**。每条 claim 在库内检索原句并判定 verdict：matched=原句支持（可当原文陈述引用，挂 DOI）；author_claim=命中句（或其相邻句）只是作者推断/预期，**不得当实测**；mismatch=同单位数值与 claim 不符（并列说明，不要取平均）；not_found=库内无此数（写「库内无数据」，不要给数字）。flags 有三个可能值：[数值]（原句含数字+单位）、[推断性措辞]（原句自身含 presumed / expected / suggests / 推测 / 推断）、[邻近句推断]（原句自己没有推断语，但同一窗口的相邻句有 —— 1050 °C 那句就是这种形态：「an annealing temperature of 1050 °C」后面紧跟「is expected to be optimal」）；后两者**都不能当实测**。返回每条 claim 的：best_quote（逐字原句）、context（前后句）、locator（一行定位串，如「Author A · 2024 · §Methods · p.4 · seq=87」）与候选 matches。典型用法：claim 里带上你**打算写的那句话**（如「1050 °C 开始成核」「铜箔熔点 1085 °C」），而不是只给一个数——原文措辞是判定的关键；一次提问最多 2 次调用，换 claim 不换措辞。",
    parameters: {
      claims: { type: "array", items: { type: "string" }, description: "模式①：要核对的 claim 列表（每条一句话，含你打算写进答案的数值与措辞，如「该文 1050 °C 是退火温度」）。也接受单个字符串。与 answer 互斥。" },
      answer: { type: "string", description: "模式②：刚生成的回答 markdown（含引用块 `> **[n]** ❝ 原句（cite · §章节 · p.页码）` 与 `## 参考文献`）。与 claims 互斥。" },
      depth: { type: "string", enum: ["block", "section", "doc"], description: "答案审计的回读深度（默认 section）：block=命中块±1；section=命中句所在整节；doc=该篇全文。" },
      refs: { type: "object", additionalProperties: true, description: "可选：本轮 evidence 的编号映射 `{n:{doc_id,seq}}`。传了会加做编号是否指向同一篇的硬校验（ref_mismatch）；不传也能审。" },
      top_k: { type: "integer", description: "每条 claim 在库内取几条候选原句（默认 3，上限 10）。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
    },
    output: { schema: { type: "json" }, render: withNotes("kb_verify", renderVerify), presentationMeta: verifyMeta },
    async execute(args, exec) {
      const payload = { kb_root: await kbRootOf(args, exec) };
      if (typeof args.answer === "string" && args.answer.trim()) {
        payload.answer = args.answer;
        if (args.claims !== undefined) payload.claims = args.claims;
        if (args.depth !== undefined) payload.depth = args.depth;
        if (args.refs !== undefined) payload.refs = args.refs;
      } else {
        payload.claims = args.claims;
        payload.top_k = args.top_k;
      }
      return runEngine("verify", payload, exec);
    },
  }));

  reg(tool({
    name: "kb_figures",
    description: "取/补某篇文献的真实插图（PDF 原图裁切），返回可直接贴进对话的图片路径与 markdown。用法：doc=<id 或标题片段> 或 path=<库内 PDF 路径>；只看某页给 page，只看某张给 label（如 \"Fig. 3\"）。默认幂等：图已在库里就直接返回（不重抽），force=true 才重抽。返回的 figures[i].md 是现成的 `![图注](<路径>)`，**直接粘进回复**即可在对话里显示原图；回答里一般贴与结论直接相关的 1–2 张，不要堆图。入库（kb_ingest）时已自动抽图；老库或换机后没图时用 all=true 全库补（按篇有预算上限，truncated=true 表示还有页没抽完，可再调或加 force=true）。doc 可给逗号分隔的多个（如 \"282,210\"），path 也可直接给**目录**（该目录下所有库内 PDF）——按需补哪一片就只动那几篇，不会碰全库。budget_s：本批总墙钟上限（秒，0=不限）；超预算会把剩余条目跳过并记录，可用 KB_BATCH_BUDGET_S 设默认。",
    parameters: {
      doc: { type: "string", description: "文档 id（如 \"12\"）或标题片段（如 \"graphene CVD\"）；与 path 二选一。" },
      path: { type: "string", description: "库内 PDF 的绝对路径（kb_stats 的 recent 列表里能抄到）；与 doc 二选一。" },
      page: { type: "integer", description: "只看某一页（PDF 物理页码，1 基）；不传则按页序给。" },
      label: { type: "string", description: "只看某一张，如 \"Fig. 3\" 或 \"3\"（按图注编号过滤）。" },
      limit: { type: "integer", description: "最多返回几张（默认 8，上限 30）。" },
      force: { type: "boolean", description: "true 时重抽（覆盖已落盘的图）；默认 false。" },
      all: { type: "boolean", description: "true 时对全库所有 PDF 补图（会明显耗时，适合一次性补库）。" },
      budget_s: { type: "number", description: "本批总墙钟上限（秒，0=不限；默认取环境变量 KB_BATCH_BUDGET_S）。超预算时剩余条目逐条记为 skipped、reason=budget（计入 totals.deferred），整批仍算跑完。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
    },
    output: { schema: { type: "json" }, render: renderFigures },
    // 全库补图是分钟级任务：给 30 分钟，与 kb_ingest 同一量级（单篇取图仍在百毫秒级）
    timeoutMs: 1800000,
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      return runEngine("figures", {
        doc: args.doc,
        path: args.path,
        page: args.page,
        label: args.label,
        limit: args.limit,
        force: args.force === true,
        all: args.all === true,
        budget_s: args.budget_s,
        kb_root: root,
      }, exec)
    },
  }));

  reg(tool({
    name: "kb_zotero",
    description: "把本地 Zotero 文献库中带 PDF 附件的文献批量迁移到知识库（轻量 RAG 工作流的 Zotero 接口）。读取 zotero.sqlite（默认自动定位 ~/Zotero、~/Documents/Zotero、%APPDATA% 配置；找不到时用 zotero_db 显式指定），解析每篇文献的元数据（标题/作者/年份/期刊/DOI）与 PDF 附件路径（storage 目录），逐篇解析入库并生成向量；已入库附件自动跳过，重复内容标记 duplicate 跳过（增量，可反复运行）。附件文件本体缺失的条目标记为 missing 并跳过（不尝试下载）。dry_run=true 时只列候选不写入；limit 限制迁移条数。budget_s：本批总墙钟上限（秒，0=不限）；超预算会把剩余条目跳过并记录，可用 KB_BATCH_BUDGET_S 设默认。",
    parameters: {
      zotero_db: { type: "string", description: "zotero.sqlite 显式路径（默认自动定位）。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
      limit: { type: "integer", description: "迁移条数上限（默认全部）。" },
      force: { type: "boolean", description: "true 时强制重新解析已入库附件（默认 false）。" },
      dry_run: { type: "boolean", description: "true 时只列候选文献，不导入（默认 false）。" },
      budget_s: { type: "number", description: "本批总墙钟上限（秒，0=不限；默认取环境变量 KB_BATCH_BUDGET_S）。超预算时剩余条目逐条记为 skipped、reason=budget（计入 totals.deferred），整批仍算跑完。" },
    },
    output: { schema: { type: "json" }, render: withNotes("kb_zotero", renderIngest), presentationMeta: ingestMeta },
    timeoutMs: 1800000,
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      if (args.dry_run !== true) {
        const gate = await ingestSetupGate(exec, root);
        if (gate && gate.blocked) return gate.blocked;
      }
      const payload = {
        zotero_db: args.zotero_db,
        kb_root: root,
        limit: args.limit,
        force: args.force === true,
        dry_run: args.dry_run === true,
        budget_s: args.budget_s,
      };
      // Zotero 整库迁移是分钟级同步调用（引擎不 fork）：同样走 live_progress_path，
      // 卡片里能看到「已处理/候选」推进；dry_run 只列候选，不建任务。
      const tracker = args.dry_run === true
        ? null
        : startIngestJob(exec, "kb-zotero", root, "Zotero 迁移 · " + (args.limit ? "前 " + args.limit + " 篇" : "全部候选"));
      if (tracker !== null) payload.live_progress_path = tracker.livePath;
      return runEngine("zotero", payload, exec).then(function (resp) {
        if (tracker !== null) tracker.end(resp);
        return resp;
      }, function (err) {
        if (tracker !== null) tracker.fail(err);
        throw err;
      });
    },
  }));

  reg(tool({
    name: "kb_dedup",
    description: "清理知识库中的重复文档：删除 sha256 与早期文档相同的后来入库项（保留最早 id）并同步清除其分块/向量/缓存。返回 removed 与当前总数。反复调用安全。",
    parameters: {
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
    },
    output: { schema: { type: "json" }, render: renderJson },
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      return runEngine("dedup", { kb_root: root }, exec);
    },
  }));

  reg(tool({
    name: "kb_clear",
    description: "清空知识库中的全部文献与索引（文档/分块/向量/缓存全部删除，不可恢复；数据库文件保留结构）。必须显式传 confirm: true 才会执行（否则拒绝）。清空后可重新 kb_ingest 或 kb_zotero 重建。",
    parameters: {
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
      confirm: { type: "boolean", required: true, description: "必须显式传 true 确认清空全部文献。" },
    },
    output: { schema: { type: "json" }, render: renderJson },
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      return runEngine("clear", { kb_root: root, confirm: args.confirm === true }, exec);
    },
  }));

  reg(tool({
    name: "kb_fetch",
    description: "按 DOI / arXiv ID 把论文 PDF 下载到本地目录（默认 <kb_root>/downloads，可用 target_dir 覆盖）。按标准元标签与公开 API 解析地址，顺序为：arXiv 直连 → 出版商正式版（落地页 citation_pdf_url；在校园网/机构订阅网络下可直接取得订阅版 PDF，无需额外配置）→ 落地页内常见 pdf 链接 → 开放获取兜底（Unpaywall / Crossref）。只做常规抓取，不绕过付费墙、不访问 Sci-Hub、不伪造凭据。下载后不会自动进 Zotero——需用户手动在 Zotero 里「文件→添加文件」或拖入该目录 PDF 入库。落盘结构为 <目录>/<来源>/<年份>/<标题>__<内容哈希8>.pdf，并在 <目录>/manifest.json 维护索引（同一内容自动去重；旧版平铺文件保留原位，首次建索引时标记为 legacy）。budget_s：本批总墙钟上限（秒，0=不限）；超预算会把剩余条目跳过并记录，可用 KB_BATCH_BUDGET_S 设默认。",
    parameters: {
      identifiers: { type: "array", required: true, items: { type: "string" }, description: "DOI 或 arXiv ID 列表（如 10.5555/12345679 或 arXiv:2401.00001）。" },
      target_dir: { type: "string", description: "下载目录（默认 <kb_root>/downloads）；文件按 <来源>/<年份>/ 分层存放。" },
      ingest: { type: "boolean", description: "true 时下载完直接入库到知识库（等价于紧接着调一次 kb_ingest；增量入库按 sha256 自动跳过已入库文件，重复调用安全）。深挖模式里用它减少往返。" },
      budget_s: { type: "number", description: "本批总墙钟上限（秒，0=不限；默认取环境变量 KB_BATCH_BUDGET_S）。超预算时剩余条目逐条记为 skipped、reason=budget（计入 totals.deferred），整批仍算跑完。" },
      retry_skipped: { type: "boolean", description: "true 时忽略 .fetch-skips.json 里「上次拿不到」的记录，重新尝试这些标识符（换网络/登录后再试）。" },
    },
    output: { schema: { type: "json" }, render: renderFetch },
    // 浏览器兜底 1 篇默认就要 ~255 s（引擎 180+(45+0+30)*n），300 s 会把结果掐掉；
    // 与 perform() 的 fetch deadline（870 s）留出余量。
    timeoutMs: 900000,
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      askNetworkOnce(exec && exec.agent, exec);
      const network = { env: netEnv, proxy: { env: envProxyDetect() } };
      return runEngine("fetch", {
        identifiers: args.identifiers, target_dir: args.target_dir, network: network,
        // ingest=true：下载即入库（"深挖模式"里"找文献 → 入库 → 再查"少一次往返）
        ingest: args.ingest === true, budget_s: args.budget_s,
        retry_skipped: args.retry_skipped === true, kb_root: root,
      }, exec);
    },
  }));

  // 异步下载队列：主 agent 只投递，下载由子代理/后台任务排干（不阻塞主流程）。
  reg(tool({
    name: "kb_queue",
    description: "论文下载队列（异步）。action='add'：把 DOI/arXiv ID 追加进 <kb_root>/download-queue.json 后**立即返回**（主 agent 继续干活，不要等下载）；action='status'：看队列计数与最近条目（running 超过阈值无完成记录会带 stale 标记，疑似僵死）；action='run'：排干队列（取 max 条 pending，走完整 kb_fetch 管线：HTTP → 浏览器兜底 → 重试 → 跳过表），ingest=true 时下完直接入库，budget_s 透传为整批下载总预算。典型用法：主 agent 发现需要 A 就 add，再发现需要 B 继续 add；子代理/后台任务定期 run，跑完主 agent 用 kb_search 检查是否已入库。",
    parameters: {
      action: { type: "string", enum: ["add", "status", "run"], required: true, description: "add=投递；status=查看；run=排干（会真的下载，较慢）。" },
      identifiers: { type: "array", items: { type: "string" }, description: "action=add 时的 DOI / arXiv ID 列表。" },
      note: { type: "string", description: "action=add 时的备注（如“第 3 篇方法参考”）。" },
      max: { type: "integer", description: "action=run 时本轮最多处理几条（默认 20）。" },
      ingest: { type: "boolean", description: "action=run 时下载成功即入库（默认 false）。" },
      target_dir: { type: "string", description: "action=run 时的下载目录（默认 <kb_root>/downloads）。" },
      budget_s: { type: "number", description: "action=run 时整批下载的总墙钟上限（秒，0=不限；默认取 KB_BATCH_BUDGET_S）。超预算会停下并把未尝试条目记 skipped/deferred。" },
    },
    output: { schema: { type: "json" }, render: renderJson },
    // engine queue_run 的宿主 deadline 是 1800 s；旧 300 s 会先把长队列调用掐断，
    // 留下 running 条目。这里覆盖整个引擎窗口。
    timeoutMs: 1900000,
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      if (args.action === "add") {
        return runEngine("queue_add", { identifiers: args.identifiers || [], note: args.note, kb_root: root }, exec);
      }
      if (args.action === "status") {
        return runEngine("queue_status", { kb_root: root, limit: 30 }, exec);
      }
      askNetworkOnce(exec && exec.agent, exec);
      return runEngine("queue_run", {
        kb_root: root, max: args.max, ingest: args.ingest === true, target_dir: args.target_dir,
        budget_s: args.budget_s,
        network: { env: netEnv, proxy: { env: envProxyDetect() } },
      }, exec);
    },
  }));

  reg(tool({
    name: "kb_web",
    description: "按关键词在开放学术源（Crossref / OpenAlex / arXiv）检索**匹配文献**，返回标题/作者/年份/期刊/DOI/被引数/OA PDF/摘要。库内没命中或结果太弱时用它找库外文献：拿到 DOI 后调 kb_fetch({identifiers:[doi], ingest:true}) 补库再查；非文献事实（新闻/背景/机构信息）用 web_search，不要用它替代文献检索。query 与 kb_search 同口径：3–12 个关键词，英文库用英文术语串（中文问句会让 BM25 空转），引擎按原样检索、不翻译。sources 默认 crossref/openalex/arxiv 三源都查，单个源失败只记 errors、不影响其它源；open_access_only=true 只保留有 OA PDF 的条目（arXiv 天然满足）；year_min 过滤出版年。本工具**只做匹配，不下载、不入库**；离线（KB_WEB_OFFLINE=1 / KB_RAG_OFFLINE=1）时返回明确错误。",
    parameters: {
      query: { type: "string", required: true, description: "检索词：3–12 个关键词，英文库用英文术语串（如 \"graphene CVD copper single crystal nucleation suppression\"），中文库用中文术语；引擎原样检索、不翻译。" },
      limit: { type: "integer", description: "返回条数（1–20，默认 5）。" },
      sources: { type: "array", items: { type: "string" }, description: "要查询的源：crossref / openalex / arxiv（默认三者都查；单个源失败只记 errors，不影响其它源）。" },
      year_min: { type: "integer", description: "只要 year_min 年及之后发表的条目（不传则不过滤）。" },
      open_access_only: { type: "boolean", description: "true 时只保留有 OA PDF 的条目（arXiv 天然满足）。" },
      format: { type: "string", enum: ["auto", "markdown", "terminal"], description: "展示形态（默认 auto）：auto/markdown 同一条卡片；terminal 给不支持 markdown 的宿主预留纯文本形态（DSH 卡片恒为 markdown）。" },
    },
    output: { schema: { type: "json" }, render: renderWeb },
    timeoutMs: 120000,
    execute(args, exec) {
      // 只做匹配：不下载、不入库。找到 DOI 后由调用方用 kb_fetch(ingest=true) 补库。
      const payload = {
        query: args.query,
        limit: args.limit,
        sources: args.sources,
        year_min: args.year_min,
        open_access_only: args.open_access_only === true,
        format: args.format,
      };
      // 旧引擎没有 websearch 命令 / 守护进程异常时：**不要把异常冒给模型**（它就只会说"检索失败"），
      // 而是回一条可读错误 + 自己拼的手工搜索入口，让渲染层照常给出下一步。
      return runEngine("websearch", payload, exec).catch(function (e) {
        return {
          ok: false, web_ok: false, query: args.query, results: [], errors: [],
          error: "网络检索没跑起来：" + String((e && e.message) || e).slice(0, 200),
          search_urls: webSearchUrlsOf(args.query),
        };
      });
    },
  }));

  reg(tool({
    name: "kb_scope",
    description: "设置/查看知识库查询范围与严格模式（**按会话隔离**；会话开始时也会询问一次范围）：scope：kb=仅封闭知识库；both=知识库+全网（kb 检索 + web_search 补充）；web=仅全网。**检索深度不设会话开关**：每次 kb_search / kb_rag 调用自己传 depth（缺省 quick），要深就这一次传 deep。strict 可选：true=严格模式（答案仅基于库内证据，禁止库外知识/常识外延）；false=关闭（默认 false）。diligence 可选：normal=默认（检索有调用上限、无命中即停）；thorough=**深挖模式**（用户明确要求「仔细找/慢慢来/别省时间/把相关文献都找齐」时设置：解除调用上限，允许「反复检索 → kb_fetch 补库 → 引文关联 → 增量入库 → 再查」的循环）。用户说\"封闭库/全网/都要/严格只按库内/深挖\"等要求时，调本工具设定后再检索；说「快速检索 / 深度检索」就直接在这一次检索调用里传 depth，不必调本工具。",
    parameters: {
      scope: { type: "string", enum: ["kb", "both", "web"], description: "kb=仅封闭库；both=知识库+全网；web=仅全网。不传则只查看当前设置。" },
      strict: { type: "boolean", description: "可选：同时设置严格模式。true=仅基于库内证据作答；false=关闭（默认）。" },
      diligence: { type: "string", enum: ["normal", "thorough"], description: "可选：检索纪律。normal=默认（≤3 次调用、无命中即停）；thorough=深挖（用户明确要求彻底查找时用：不限调用次数，允许补库循环）。" },
      save: { type: "boolean", description: "可选：true 时把本次设置写进工作区默认值（<工作区>/.kb-rag/state.json），以后新会话直接生效。" },
    },
    output: { schema: { type: "json" }, render: renderJson },
    async execute(args, exec) {
      const st = stateOf(exec);
      // scope 是可选的：不传时本工具只返回当前会话设置（描述里承诺了"设置/查看"）
      const patch = {};
      if (args.scope !== undefined) { st.scope = args.scope; patch.scope = args.scope; }
      if (args.strict !== undefined) { st.strict = args.strict === true; patch.strict = st.strict; }
      if (args.diligence !== undefined) {
        st.diligence = args.diligence === "thorough" ? "thorough" : "normal";
        patch.diligence = st.diligence;
      }
      if (args.save === true && Object.keys(patch).length > 0) {
        const root = await kbRootOf(args, exec);
        savePersistedDefaults(patch, root, exec);
      }
      console.log("[kb-rag] query scope:", st.scope, "strict:", st.strict,
        "diligence:", st.diligence, "| session:", sessionKey(exec));
      return {
        ok: true, scope: st.scope, strict: st.strict, diligence: st.diligence,
        saved: args.save === true && Object.keys(patch).length > 0,
        session: sessionKey(exec),
        scope_note: SCOPE_NOTE[st.scope],
        depth_note: "深度逐次调用选：kb_search / kb_rag 传 depth，缺省 quick，要深就在那一次调用传 deep（不设会话默认）",
        strict_note: st.strict ? STRICT_NOTE : "",
        diligence_note: st.diligence === "thorough"
          ? "深挖模式：不设检索调用上限；库内不足时按「kb_fetch 补库（ingest=true 可直接入库）→ 引文关联 → 增量入库 → 再查」循环，并把每轮新增/仍缺什么告诉用户。"
          : "默认纪律：一次提问最多 3 次检索，每次换实质策略；无命中就如实说明，不要反复重试。",
      };
    },
  }));

  reg(tool({
    name: "kb_library",
    description: "把库里的 PDF 整理成面向用户的「按领域分类的文件夹树」：<target>/<领域>/<子领域>/作者 年 - 标题.pdf，并生成可搜索的 catalog.html、Excel 能直接打开的 index.csv、README.md。默认硬链接落位（同盘不占额外空间），跨盘自动退化成复制。action=plan 只预览不落盘；stats 只看领域分布。分类只用元数据 + 正文关键词（离线确定性），判不出来的进 00-uncategorized。",
    parameters: {
      action: { type: "string", enum: ["build", "plan", "stats"], description: "build=落盘重建（默认）；plan=只预览目录树；stats=只看领域分布。" },
      target: { type: "string", description: "输出目录（默认 <库根>/library）。" },
      mode: { type: "string", enum: ["hardlink", "copy", "symlink"], description: "落位方式，默认 hardlink。" },
      min_score: { type: "number", description: "归类阈值，默认 3；调大更保守，更多进 00-uncategorized。" },
      include_non_pdf: { type: "boolean", description: "是否把 md/txt/docx 也纳入（默认 false，只整理 PDF）。" },
      prune: { type: "boolean", description: "是否清理上次构建留下、这次不再产出的文件（默认 true；只删自己记录过的路径）。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
    },
    output: { schema: { type: "json" }, render: renderLibrary },
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      const payload = { action: args.action || "build", kb_root: root };
      for (const k of ["target", "mode", "min_score", "include_non_pdf", "prune"]) {
        if (args[k] !== undefined && args[k] !== null && args[k] !== "") payload[k] = args[k];
      }
      return runEngine("library", payload, exec);
    },
  }));

  reg(tool({
    name: "kb_stats",
    description: "查看知识库统计：文档数、分块数、向量数、最近入库列表及数据库位置。用于检查哪些文档已入库、索引状态；检索无命中时先调它确认库里有什么。",
    parameters: {
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
    },
    output: { schema: { type: "json" }, render: renderStats },
    async execute(args, exec) {
      const root = await kbRootOf(args, exec);
      // 统计顺带做一次**只读**体检：让"模型还没下载"在 kb_stats 里就看得见，
      // 而不是等用户第一次检索/入库卡住几分钟才发现。体检失败不影响统计本身。
      return Promise.all([
        runEngine("stats", { kb_root: root }, exec),
        probeModels(root, exec),
      ]).then(function (both) {
        const resp = both[0];
        const probe = both[1];
        if (resp !== null && typeof resp === "object" && probe !== null) {
          resp.models_setup = {
            ready: probe.ready === true,
            first_run: probe.first_run === true,
            missing_bytes: probe.missing_bytes || 0,
            downloading: Array.isArray(probe.downloading) ? probe.downloading : [],
            roles: probe.roles || {},
          };
        }
        return resp;
      });
    },
  }));

  reg(tool({
    name: "kb_status",
    description: "查询后台任务进度或结果。大批量入库（kb_ingest）会自动转后台并返回 job_id，用本工具轮询：running 时给出已处理篇数/错误数/分块数（长时间无进展会标 stale，疑似僵死），done 时给出 totals 与最近 20 条文件，error/not_found 时说明原因。宿主调用超时不会中断后台任务。",
    parameters: {
      job_id: { type: "string", required: true, description: "后台任务 id（kb_ingest 转后台时返回的 job_id，12 位十六进制）。" },
      kb_root: { type: "string", description: "知识库目录（默认由共享数据根解析：单次 kb_root > KB_RAG_ROOT > config.json 的 kb_root / <data_root>/kb；旧工作区 .kb 不自动扫描）。" },
    },
    output: { schema: { type: "json" }, render: renderStatus },
    async execute(args, exec) {
      // 会话层任务（kb-setup-… / kb-ingest-…）不是引擎 job：它们的进度在 ctx.jobs 里。
      // 直接交给 job_output 更准，但模型很可能顺手拿这个 id 来问，别让它看到一条"id 非法"。
      const id = args.job_id ? String(args.job_id) : "";
      if (/^kb-(setup|ingest)-/.test(id)) {
        const jobs = jobsService();
        if (jobs !== null) {
          // get(id, caller) 的 caller 形态同样按版本区分（0.2.x 收会话 id，0.1.x 收 Agent）。
          const view = getJobCompat(jobs, id, exec);
          if (view !== null) {
            return Promise.resolve({
              ok: true, dsh_job: true, job_id: id, status: view.status,
              label: view.label, progress: view.progress || null, detail: view.detail || null,
              note: "这是会话层进度任务：用 job_output(job_id=\"" + id + "\", wait=true) 读它的输出与结果。"
                + "引擎侧的入库结果仍以引擎 job_id（12 位十六进制）为准。",
            });
          }
          return Promise.resolve({ ok: false, error: "查不到该进度任务：" + id + "（用 job_list 看当前会话的后台任务）" });
        }
      }
      const root = await kbRootOf(args, exec);
      return runEngine("status", { job_id: args.job_id, kb_root: root }, exec);
    },
  }));

  console.log("[kb-rag] static tools registered (v" + PLUGIN_VERSION + "): kb_ingest / kb_search / kb_verify / kb_rag / kb_figures / kb_zotero / kb_dedup / kb_clear / kb_fetch / kb_queue / kb_web / kb_scope / kb_library / kb_stats / kb_status");
  }   // registerAllTools()

  registerAllTools();

  // ── /kb 命令（#9）：显式开关与状态可见性 ──────────────────────────────────
  // direct UI handler：不进模型、天然按 invocation.agent 会话隔离（CommandInvocation.agent）。
  // 三档关闭语义：软关闭（enabled=false，工具在但调用即返回"已关闭"，不拉守护进程，默认）/
  // 硬关闭（撤掉工具注册，运行时生效、无需重启）/ 半关闭（只关检索，保留入库与统计）。
  const SEARCH_TOOLS = ["kb_search", "kb_rag", "kb_web"];
  const TOTAL_TOOLS = 15;   // 2026-12-06 新增 kb_queue；2026-12-10 新增 kb_library（按领域分目录树）
  function disposeTools(pred) {
    const kept = [];
    toolDisposers.forEach(function (d) {
      if (pred(d.name)) { try { d.dispose(); } catch (e) { /* 已撤销则忽略 */ } }
      else kept.push(d);
    });
    toolDisposers.length = 0;
    kept.forEach(function (d) { toolDisposers.push(d); });
  }
  function toolsRegistered() { return toolDisposers.length; }

  // commands 是**可选**服务：只能用 ctx.get 做可选查询，不能写成 ctx.commands ——
  // Cordis 的 Guard 规定属性访问 ctx.commands 必须先声明 inject: ['commands']，而声明成
  // 硬依赖又会让本插件在缺少该服务时永远 park。写法与 plugin/host.js 的动态半边保持一致。
  const commands = ctx.get("commands");
  if (commands !== undefined && typeof commands.register === "function") {
    commands.register({
      name: "kb",
      description: "kb-rag 状态与控制：on / off / status / setup / kb / both / web / quick / deep / strict / format / thorough / normal / save / policy",
      input: { hint: "status | on | off | soft | hard | setup [embed|rerank|all] | kb | both | web | quick | deep | strict on|off | format <模板|auto> | thorough | normal | save | policy" },
      async handler(invocation) {
        const exec = { agent: invocation && invocation.agent };
        const st = stateOf(exec);
        const raw = (invocation && invocation.rawInput ? invocation.rawInput : "").trim().toLowerCase();
        const parts = raw.split(/\s+/).filter(Boolean);
        const cmd = parts[0] || "status";
        const arg = parts[1] || "";
        const lines = [];
        // 注意：这里改的都是**本会话**状态；只有 `/kb save` 才写进工作区默认值。
        // （第一版实现直接持久化，结果 `/kb both` 会污染之后所有新会话 —— 与"会话级状态"
        //   的目标正好相反。）
        const persistHint = "（本会话生效；`/kb save` 可存为新会话默认）";
        switch (cmd) {
          case "kb": case "both": case "web":
            st.scope = cmd; lines.push("范围已设为 " + cmd + " " + persistHint); break;
          case "quick": case "deep":
            lines.push("深度不做会话设置：在 kb_search / kb_rag 的**这一次调用**里传 depth=\"" + cmd + "\"（不传＝quick；`/kb save` 也不存深度）。"); break;
          case "strict":
            st.strict = (arg === "on" || arg === "true" || arg === "");
            lines.push("严格模式：" + (st.strict ? "开" : "关") + " " + persistHint);
            break;
          case "thorough": case "深挖":
            st.diligence = "thorough";
            lines.push("已进入**深挖模式**：不设检索调用上限；库内不足时按「kb_fetch(ingest=true) 补库 → 引文关联 → 增量入库 → 再查」循环，直到收敛或你喊停。" + persistHint);
            break;
          case "normal":
            st.diligence = "normal";
            lines.push("已回到默认纪律：一次提问最多 3 次检索、无命中即停。" + persistHint);
            break;
          case "on": {
            // 判据不能只看"工具数为 0"：半关闭（撤掉检索、留着入库/统计）之后 count 是 8，
            // 旧写法会认为"已经开着"而不重新注册，kb_search/kb_rag 就永远回不来了（实测抓到）。
            const needRepair = st.enabled === false || toolsRegistered() < TOTAL_TOOLS;
            st.enabled = true;
            if (needRepair) {
              disposeTools(function () { return true; });   // 先全撤，避免重复注册
              registerAllTools();
            }
            lines.push("kb-rag 已开启" + (needRepair ? "（工具已重新注册齐全，" + toolsRegistered() + "/" + TOTAL_TOOLS + "）"
                                                     : "（本来就是开着的）") + "。");
            break;
          }
          case "off":
            if (arg === "hard") {
              st.enabled = false;
              disposeTools(function () { return true; });
              lines.push("kb-rag 已**硬关闭**：" + TOTAL_TOOLS + " 个工具已从本进程所有会话撤销（/kb on 可恢复，无需重启）。");
            } else if (arg === "search") {
              st.enabled = true;
              disposeTools(function (n) { return SEARCH_TOOLS.indexOf(n) >= 0; });
              lines.push("kb-rag 已**半关闭**：kb_search / kb_rag / kb_web 已从本进程所有会话撤掉，入库与统计仍可用（/kb on 恢复）。");
            } else {
              st.enabled = false;
              lines.push("kb-rag 已**软关闭**：工具仍在，但调用会直接返回「已关闭」（不拉守护进程）。");
            }
            break;
          case "setup": {
            if (parts.length > 2 || !["", "embed", "rerank", "all"].includes(arg)) {
              lines.push("完整安装请用 /kb setup。单独修复模型可用 /kb setup embed、rerank 或 all。");
              break;
            }
            const running = activeSetup || activeModelJob || findSessionJob("kb-setup", exec);
            if (running) {
              lines.push("已有准备任务 " + String(running.id) + "，请在后台任务面板查看进度。");
              break;
            }
            st.setupDeferred = false;
            const which = arg === "all" ? ["embed", "rerank"] : [arg];
            let repairRoot = "";
            if (arg) {
              try {
                repairRoot = await kbRootOf({}, exec);
              } catch (e) {
                lines.push("模型修复前需要先初始化共享数据根失败：" + String(e && e.message || e));
                break;
              }
            }
            const jobId = arg ? startModelDownloadJob(which, exec, repairRoot) : startFullSetup(exec);
            if (jobId == null) {
              lines.push("后台任务通道不可用。请运行随包的 scripts/install.ps1 或 scripts/install.sh，完成后重启 DSH。");
              break;
            }
            lines.push((arg ? "正在修复 " + which.map(modelNameOf).join(" + ")
              : "正在安装 Python 依赖和两个模型（模型共约 1.2 GB），最后会用临时 PDF 验收") + "。任务 " + String(jobId));
            lines.push("请保持 DSH 打开，在会话头部的后台任务面板查看进度。完成后重试入库。");
            break;
          }
          case "policy":
            try {
              const inv = policyInventory();
              lines.push("**当前提示规则**（" + inv.length + " 条）");
              inv.forEach(function (r) {
                lines.push("- `" + r.id + "` · " + r.seat + (r.tools ? " · " + r.tools.join("/") : "")
                  + (r.tellUser ? " · 会给用户看" : "") + (r.throttle ? " · 节流 " + JSON.stringify(r.throttle) : ""));
                if (r.doc) lines.push("  " + r.doc);
              });
            } catch (e) { lines.push("规则清单读取失败：" + String(e)); }
            break;
          case "save":
            try {
              const saveRoot = await kbRootOf({}, exec);
              savePersistedDefaults({
                scope: st.scope, strict: st.strict,
                diligence: st.diligence, enabled: st.enabled, format: st.format,
              }, saveRoot, exec);
              lines.push("当前设置已写进工作区默认值（新会话直接生效）。");
            } catch (e) {
              lines.push("保存工作区默认值失败：" + String(e && e.message || e));
            }
            break;
          case "format": {
            if (!arg || arg === "?") {
              lines.push("当前答案格式：**" + (st.format || "auto") + "**"
                + "（可选：" + ANSWER_FORMATS.join(" / ") + "）");
              break;
            }
            if (ANSWER_FORMATS.indexOf(arg) < 0) {
              lines.push("未知格式 `" + arg + "`。可选：" + ANSWER_FORMATS.join(" / "));
              break;
            }
            st.format = arg;
            lines.push(arg === "auto"
              ? "答案格式已交回模型判断（默认）" + persistHint
              : "答案格式已设为 **" + arg + "**：kb_rag 生成 HTML 时若没显式指定模板，就用它" + persistHint);
            break;
          }
          case "status": default:
            break;
        }
        lines.push("");
        lines.push("**kb-rag 状态**（会话 " + sessionKey(exec) + "）");
        // 开关有四个档位（on / soft / search / hard，见 setEnabledState），以前只判 enabled 布尔
        // → 四种状态塌成两种标签，`/kb off hard` 卸掉全部工具后仍写"关（软关闭）"。
        // 不新增持久化字段：档位可以由 enabled + 实际注册的工具数**无损推出**（旧 state.json 同样适用）。
        const reg = toolsRegistered();
        const switchText = st.enabled === false
          ? (reg === 0
            ? "关（硬关闭：工具已卸载，仅 `/kb on` 可恢复）"
            : "关（软关闭：工具仍在注册表里，调用会返回\"已关闭\"）")
          : (reg < TOTAL_TOOLS ? "开（半关闭：检索工具已卸载，入库/统计仍可用）" : "开");
        lines.push("- 范围 " + st.scope + " · 严格 " + (st.strict ? "开" : "关")
          + " · 格式 " + (st.format || "auto")
          + " · 纪律 " + (st.diligence === "thorough" ? "深挖" : "默认")
          + " · 开关 " + switchText);
        lines.push("- 工具注册数：" + toolsRegistered() + " / " + TOTAL_TOOLS);
        const rr = await rootStatusInfo(exec);
        if (rr.ok) {
          lines.push("- 状态文件：" + rr.kbRoot + "/.kb-rag/state.json（`/kb save` 写入当前设置）");
          const pendingPrefix = rr.configExists ? "" : "尚未初始化，";
          lines.push("- 数据根：" + pendingPrefix + rr.dataRoot + "（" + rr.dataRootSource + "） · 库根："
            + pendingPrefix + rr.kbRoot + "（" + rr.kbRootSource + "）");
          lines.push("- 模型缓存：" + rr.hfHubCache + "（" + rr.hfHubCacheSource + "）");
          if (!rr.configExists) {
            lines.push("- 初始化：尚未初始化，以上为推荐建议，未写入配置；请执行 /kb setup，或在首次实际使用工具时由引擎初始化。");
          } else if (process.platform === "win32") {
            lines.push("- 数据根提示：如为旧版自动选盘结果，请核对盘符；本版本不会自动迁移、删除或改写。");
          }
        } else {
          lines.push("- 状态文件：尚未初始化（请执行 /kb setup）");
          lines.push("- 数据根：" + String(rr.error || "尚未初始化，请执行 /kb setup"));
          for (const w of (rr.warnings || [])) lines.push("- 数据根提示：" + w);
        }
        const install = setupRecord();
        const ready = install && ["verified", "restart"].includes(install.status);
        lines.push("- 首次准备：" + (setupBlock(true) || (ready
          ? "已通过 PDF 入库、混合检索和重排验收。可导入第一篇带文字的 PDF。"
          : "输入 /kb setup 一次装齐依赖和两个模型，并验收 PDF 检索。")));
        lines.push("- 可用：`/kb kb|both|web` 范围 · `/kb strict on|off` · "
          + "`/kb format <模板|auto>` 答案格式 · `/kb setup [embed|rerank|all]` 单独修复模型 · `/kb thorough|normal` 纪律 · "
          + "`/kb off [hard|search]` · `/kb on` · `/kb policy` 提示规则");
        return { kind: "success", text: lines.join("\n") };
      },
    });
  } else {
    console.error("[kb-rag] commands 服务不可用：/kb 命令未注册（工具与检索不受影响）");
  }

  console.log("[kb-rag] ready (v" + PLUGIN_VERSION + "): " + TOTAL_TOOLS + " tools + " + (commands === undefined ? "no /kb command" : "/kb command"));
}

export { apply, inject, name };
