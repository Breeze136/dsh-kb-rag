/**
 * fetch_policy.mjs —— 下载策略器（严格限速 + 随机抖动）
 *
 * 为什么要有它：同一个小出口 IP 上连续、密集地自动化下载，会把 Cloudflare 的风险评分
 * 一步步拉高（2026-12-11 实测：20 分钟 16 篇 Wiley 之后，AM 的 pdfdirect 开始出现
 * 403 / 加载极慢，需要冷却 + 人工过一次）。下载不是"越快越好"——真实用户不会在一分钟内
 * 连续打开十几篇 PDF。这里用一个**跨进程持久化**的策略器把速率压到人类水平：
 *
 *   1) 每次请求之间至少间隔 `minGapMs`，并叠加 `[0, jitterMs]` 的随机抖动；
 *   2) 同一 host 另有更宽的 `hostGapMs`（默认比全局间隔更大）；
 *   3) 每连续 `burst` 次请求后强制一次 `longPauseMs` 级的长停顿（模拟看一会儿再继续）；
 *   4) 每个 host 每小时最多 `maxPerHour` 次；超限且等待时间 > `maxWaitMs` 时**直接报错**
 *      （严格限速：不靠"忍一忍再刷"），由调用方记成可重试的失败；
 *   5) 正文下载按字节限速：`maxBps` × `[1-bpsJitter, 1]` 的随机上限，逐块 sleep 拉平。
 *
 * 状态落在 `~/.kb-rag/fetch-policy.json`（可用 KB_FETCH_POLICY_STATE 覆盖），Node 下载器与
 * Python 引擎共用同一格式 —— 同一台机器上无论走哪条通道，速率都是叠加的，不会各算各的。
 *
 * 关掉（仅限测试/紧急）：KB_FETCH_POLICY=off。
 */
import { existsSync, readFileSync, writeFileSync, renameSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

export const POLICY_VERSION = 1;
export const HOUR_MS = 3600 * 1000;

export const DEFAULTS = {
  minGapMs: 8000,        // 全局：两次请求之间的最小间隔
  jitterMs: 12000,       // 全局：叠加的随机抖动上限（0..jitterMs）
  hostGapMs: 20000,      // 同一 host 的最小间隔（比全局更宽）
  burst: 4,              // 连续请求多少次后进入长停顿
  longPauseMs: 60000,    // 长停顿基准（再叠加 jitterMs）
  maxPerHour: 30,        // 每个 host 每小时硬上限
  maxWaitMs: 90000,      // 超限时最多愿意等这么久；再久就报错（严格限速）
  maxBps: 1200000,       // 正文下载速度上限（字节/秒）
  bpsJitter: 0.35,       // 速度上限的随机下浮比例（实际 ∈ [max*(1-j), max]）
};

function _num(v, dflt) {
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? n : dflt;
}

function _truthy(v) {
  return ["1", "true", "yes", "on", "y", "t"].includes(String(v || "").trim().toLowerCase());
}

export function policyDisabled(env = process.env) {
  return ["off", "0", "false", "no"].includes(String(env.KB_FETCH_POLICY || "").trim().toLowerCase());
}

/** 读环境变量得到策略配置；默认开启（真实下载不该无限速）。 */
export function readPolicy(env = process.env) {
  return {
    disabled: policyDisabled(env),
    statePath: env.KB_FETCH_POLICY_STATE || join(homedir(), ".kb-rag", "fetch-policy.json"),
    minGapMs: _num(env.KB_FETCH_MIN_GAP_MS, DEFAULTS.minGapMs),
    jitterMs: _num(env.KB_FETCH_GAP_JITTER_MS, DEFAULTS.jitterMs),
    hostGapMs: _num(env.KB_FETCH_HOST_GAP_MS, DEFAULTS.hostGapMs),
    burst: Math.max(1, Math.floor(_num(env.KB_FETCH_BURST, DEFAULTS.burst))),
    longPauseMs: _num(env.KB_FETCH_LONG_PAUSE_MS, DEFAULTS.longPauseMs),
    maxPerHour: Math.max(1, Math.floor(_num(env.KB_FETCH_MAX_PER_HOUR, DEFAULTS.maxPerHour))),
    maxWaitMs: _num(env.KB_FETCH_MAX_WAIT_MS, DEFAULTS.maxWaitMs),
    maxBps: Math.max(1, _num(env.KB_FETCH_MAX_BPS, DEFAULTS.maxBps)),
    bpsJitter: Math.min(0.95, _num(env.KB_FETCH_BPS_JITTER, DEFAULTS.bpsJitter)),
  };
}

/** 策略器拒绝继续（如小时配额用尽且等待会超过 maxWaitMs）。调用方应记成"稍后可重试"。 */
export class PolicyError extends Error {
  constructor(message, code = "policy", retryAfterMs = 0) {
    super(message);
    this.name = "PolicyError";
    this.code = code;
    this.retryAfterMs = retryAfterMs;
  }
}

export function hostOf(url) {
  try { return new URL(String(url)).host.toLowerCase() || "unknown"; } catch { return "unknown"; }
}

export function emptyState() {
  return { v: POLICY_VERSION, lastAt: 0, burst: 0, hosts: {} };
}

/** 只保留最近一小时的请求时间戳（避免状态文件无限增长 / 小时窗口永远算旧数据）。 */
function _trimTimes(times, now) {
  return (Array.isArray(times) ? times : []).filter((t) => Number.isFinite(t) && t > now - HOUR_MS);
}

export function normalizeState(raw, now = Date.now()) {
  const s = emptyState();
  if (!raw || typeof raw !== "object") return s;
  s.lastAt = Number(raw.lastAt) || 0;
  s.burst = Math.max(0, Math.floor(Number(raw.burst) || 0));
  const hosts = raw.hosts && typeof raw.hosts === "object" ? raw.hosts : {};
  for (const [h, v] of Object.entries(hosts)) {
    if (!v || typeof v !== "object") continue;
    s.hosts[h] = {
      lastAt: Number(v.lastAt) || 0,
      times: _trimTimes(v.times, now),
    };
  }
  return s;
}

/**
 * 纯函数：算"这次请求还要等多久"，并返回**应用完本次请求之后**的状态。
 * @param {object} state 当前状态（见 emptyState）
 * @param {object} policy readPolicy() 的返回值
 * @param {string} host 目标 host
 * @param {number} now 当前毫秒时间戳（可注入，便于测试）
 * @param {() => number} rand 0..1 随机函数（可注入）
 */
export function planDelay(state, policy, host, now = Date.now(), rand = Math.random) {
  const st = normalizeState(state, now);
  const h = st.hosts[host] || { lastAt: 0, times: [] };
  let wait = 0;

  // 1) 全局最小间隔（已过去的时间不算，抖动总是叠加：人类不会每次都卡同一秒）
  const globalRemain = Math.max(0, (st.lastAt || 0) + policy.minGapMs - now);
  wait = Math.max(wait, globalRemain + rand() * policy.jitterMs);

  // 2) 同 host 最小间隔
  const hostRemain = Math.max(0, (h.lastAt || 0) + policy.hostGapMs - now);
  wait = Math.max(wait, hostRemain + rand() * policy.jitterMs);

  // 3) 连续请求后的长停顿
  let burst = (st.burst || 0) + 1;
  if (burst > policy.burst) {
    wait = Math.max(wait, policy.longPauseMs + rand() * policy.jitterMs);
    burst = 1;
  }

  // 4) 每小时硬上限：能等就在 maxWaitMs 内等，等不了就明确拒绝（严格限速）
  if (h.times.length >= policy.maxPerHour) {
    const retryAfter = (h.times[0] + HOUR_MS) - now;
    if (retryAfter > policy.maxWaitMs) {
      throw new PolicyError(
        `策略器：${host} 本小时已达 ${policy.maxPerHour} 次上限，约 ${Math.ceil(retryAfter / 60000)} 分钟后恢复（严格限速，不自动长等）`,
        "hourly_cap", retryAfter);
    }
    wait = Math.max(wait, retryAfter);
  }

  // 状态里记的必须是**实际发请求的时刻**（计划时刻 + 等待），不能记计划时刻：
  // 否则跨进程/连续调用会按"早于真实请求"的时间算间隔，限速被悄悄放宽（2026-12-12 实测踩到）。
  const waitMs = Math.max(0, Math.ceil(wait));
  const at = now + waitMs;
  st.lastAt = at;
  st.burst = burst;
  h.lastAt = at;
  h.times = _trimTimes(h.times, at);
  h.times.push(at);
  st.hosts[host] = h;
  return { waitMs, state: st, host, at };
}

export function loadState(path) {
  try {
    if (!path || !existsSync(path)) return emptyState();
    return normalizeState(JSON.parse(readFileSync(path, "utf8")));
  } catch {
    return emptyState();
  }
}

export function saveState(path, state) {
  if (!path) return;
  try {
    mkdirSync(dirname(path), { recursive: true });
    const tmp = path + ".tmp-" + process.pid;
    writeFileSync(tmp, JSON.stringify(state, null, 0), "utf8");
    renameSync(tmp, path);
  } catch { /* 状态文件写失败不影响下载本身 */ }
}

/** 下载策略器：一个进程里建一个，跨 DOI 复用（状态也会落盘给其它进程/下一次调用）。 */
export class FetchPacer {
  constructor(policy = readPolicy(), opts = {}) {
    // 防呆：有人直接 new FetchPacer({ log }) 时把选项当成了 policy —— 自动纠正。
    // 否则 minGapMs 全是 undefined，限速会静默失效（2026-12-12 实测踩到：状态文件根本没生成）。
    if (policy && typeof policy === "object"
        && !("minGapMs" in policy) && !("disabled" in policy)
        && ("log" in policy || "now" in policy || "sleep" in policy || "rand" in policy || "state" in policy)) {
      opts = policy;
      policy = readPolicy();
    }
    this.policy = policy;
    this.now = opts.now || (() => Date.now());
    this.sleep = opts.sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
    this.rand = opts.rand || Math.random;
    this.log = opts.log || (() => {});
    this.state = opts.state || loadState(policy.statePath);
  }

  /** 严格限速闸门：等到策略允许再返回；超硬上限抛 PolicyError。 */
  async beforeRequest(url, label = "") {
    if (this.policy.disabled) return { waitedMs: 0, host: hostOf(url) };
    const host = hostOf(url);
    const plan = planDelay(this.state, this.policy, host, this.now(), this.rand);
    if (plan.waitMs > 0) {
      this.log(`[policy] ${host} 等待 ${plan.waitMs}ms${label ? "（" + label + "）" : ""}`);
      await this.sleep(plan.waitMs);
    }
    this.state = plan.state;
    saveState(this.policy.statePath, this.state);
    return { waitedMs: plan.waitMs, host };
  }

  /** 本次正文下载的速度上限（字节/秒），带随机下浮。 */
  bandwidthBps() {
    const p = this.policy;
    const factor = 1 - p.bpsJitter + this.rand() * p.bpsJitter;
    return Math.max(32 * 1024, Math.round(p.maxBps * factor));
  }

  /** 直接给 CDP Network.emulateNetworkConditions 的条件（只用于真正下载 PDF 的那一段）。 */
  networkConditions() {
    return {
      offline: false,
      latency: 80 + Math.floor(this.rand() * 120),
      downloadThroughput: this.bandwidthBps(),
      uploadThroughput: Math.max(32 * 1024, Math.floor(this.bandwidthBps() / 3)),
      connectionType: "wifi",
    };
  }

  /** 读响应体，按本次带宽上限逐块限速（返回 Buffer）。 */
  async readBody(response, label = "") {
    if (this.policy.disabled) return Buffer.from(await response.arrayBuffer());
    const bps = this.bandwidthBps();
    this.log(`[policy] 正文限速 ${Math.round(bps / 1024)} KiB/s${label ? "（" + label + "）" : ""}`);
    return await readThrottled(response, bps, { now: this.now, sleep: this.sleep });
  }
}

/**
 * 把 Response 读完，但平均速度**不超过** bps（逐块 sleep 拉平）。
 * now/sleep 可注入，测试里不用真的等。
 */
export async function readThrottled(response, bps, opts = {}) {
  const now = opts.now || (() => Date.now());
  const sleep = opts.sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
  if (!response || !response.body || typeof response.body.getReader !== "function") {
    return Buffer.from(await response.arrayBuffer());
  }
  const reader = response.body.getReader();
  const chunks = [];
  let received = 0;
  const t0 = now();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value && value.length) {
        chunks.push(Buffer.from(value));
        received += value.length;
      }
      const expectedMs = bps > 0 ? (received / bps) * 1000 : 0;
      const elapsed = now() - t0;
      if (expectedMs > elapsed) await sleep(Math.ceil(expectedMs - elapsed));
    }
  } finally {
    try { reader.releaseLock?.(); } catch { /* ignore */ }
  }
  return Buffer.concat(chunks);
}

/** 给 fetch 响应/卡片看的一行策略快照（不含状态）。 */
export function policySummary(policy = readPolicy()) {
  return {
    enabled: !policy.disabled,
    minGapMs: policy.minGapMs,
    jitterMs: policy.jitterMs,
    hostGapMs: policy.hostGapMs,
    burst: policy.burst,
    longPauseMs: policy.longPauseMs,
    maxPerHour: policy.maxPerHour,
    maxBps: policy.maxBps,
    bpsJitter: policy.bpsJitter,
  };
}
