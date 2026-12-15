#!/usr/bin/env node
// doi_pdf_browser.mjs — 真实浏览器找下载入口，然后**带着浏览器的会话（cookie）用 HTTP 取 PDF**。
//
// 策略（按用户要求）：
//   1) 打开真实浏览器（Edge/Chrome，headed + 持久 profile）→ 过 Cloudflare / 登录态天然带上；
//   2) 在页面里找下载入口：citation_pdf_url → <a> 里的 .pdf → （没有就）点“PDF / 下载 / Download”；
//   3) 拿到 PDF 的 URL 后，用**浏览器的 cookie + Referer + UA 走普通 HTTP fetch**（等价于 curl 带会话），
//      校验 %PDF 头后落盘 —— 不走浏览器下载目录、也不 base64 过 CDP，大文件也稳。
//
// 用法:
//   node doi_pdf_browser.mjs --out DIR [--profile DIR] [--timeout 90] [--keep-open] <DOI 或 arXiv ID> ...
// 输出: 每个标识符一行 JSON {doi, ok, source, file, title, bytes, error}
// 环境变量:
//   KB_BROWSER_PATH      浏览器可执行文件（默认找 Edge / Chrome）
//   KB_BROWSER_PROFILE   持久 profile 目录（默认 <tmp>/kb-rag-browser）
//   KB_BROWSER_HEADLESS=1 无头（Cloudflare 多半过不去，仅供自测）
//   KB_BROWSER_DEBUG=1   打印每一步（落地页 URL / 挑战状态 / 找到的 PDF URL / cookie 条数）
import { spawn } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, writeFileSync, appendFileSync, rmSync, readdirSync, statSync, renameSync } from "node:fs";
import { join, resolve, dirname } from "node:path";
import { tmpdir, homedir } from "node:os";
import { FetchPacer } from "./fetch_policy.mjs";
import { createDownloadTracker, resolveDownloadedFile } from "./download_events.mjs";

const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const args = process.argv.slice(2);
let outDir = resolve(process.cwd(), "downloads");
let profile = process.env.KB_BROWSER_PROFILE || join(homedir(), ".kb-rag", "browser-profile");
let timeoutMs = 90000;
let waitHumanMs = Number(process.env.KB_BROWSER_WAIT_HUMAN || 0) * 1000;   // 遇到验证/登录时等人多久
let shotPath = null;
let resultsPath = null;   // 每篇完成就落一行 JSON：浏览器被外层超时杀掉时，已完成的不会丢
let keepOpen = false;
const dois = [];
for (let i = 0; i < args.length; i++) {
  const a = args[i];
  if (a === "--out") { outDir = resolve(args[++i]); continue; }
  if (a === "--profile") { profile = resolve(args[++i]); continue; }
  if (a === "--timeout") { timeoutMs = Number(args[++i]) * 1000; continue; }
  if (a === "--keep-open") { keepOpen = true; continue; }
  if (a === "--wait-human") { waitHumanMs = Number(args[++i]) * 1000; continue; }
  if (a === "--shot") { shotPath = resolve(args[++i]); continue; }
  if (a === "--results") { resultsPath = resolve(args[++i]); continue; }
  if (a === "--help" || a === "-h") {
    console.log("用法: node doi_pdf_browser.mjs --out DIR [--profile DIR] [--timeout 秒] [--keep-open] <DOI|arXiv ID> ...");
    process.exit(0);
  }
  dois.push(a);
}
if (dois.length === 0) { console.error("没有标识符"); process.exit(1); }
mkdirSync(outDir, { recursive: true });
mkdirSync(profile, { recursive: true });

const CANDIDATES = [
  process.env.KB_BROWSER_PATH,
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Users\\" + (process.env.USERNAME || "") + "\\AppData\\Local\\Google\\Chrome\\Application\\chrome.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].filter(Boolean);
const browserPath = CANDIDATES.find((p) => existsSync(p));
if (!browserPath) { console.error("找不到 Edge/Chrome；用 KB_BROWSER_PATH 指定"); process.exit(1); }

const debug = process.env.KB_BROWSER_DEBUG === "1";
const log = (...a) => { if (debug) console.error("[browser]", ...a); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// 下载策略器：严格限速 + 随机抖动（跨进程状态，见 fetch_policy.mjs）
const PACER = new FetchPacer(undefined, { log: debug ? (...a) => console.error("[browser]", ...a) : undefined });

/** 目录里的文件集合（用于“点下载后看新增了什么”）。 */
function snapshotDir(dir) {
  try { return new Set(readdirSync(dir)); } catch { return new Set(); }
}

/** 等目录里出现一个新文件（浏览器自己下载的），返回文件名或 null。 */
async function waitNewFile(dir, before, timeoutMs) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeoutMs) {
    await sleep(600);
    for (const name of snapshotDir(dir)) {
      if (!before.has(name)) {
        const p = join(dir, name);
        try {
          const st = statSync(p);
          // 等大小稳定（下载中会持续增长）
          await sleep(700);
          const st2 = statSync(p);
          if (st.size === st2.size && st.size > 10240) return p;
        } catch { /* 文件还没落完 */ }
      }
    }
  }
  return null;
}

/**
 * 等浏览器把文件**真正下完**。主判据是 CDP 下载事件（Browser.downloadWillBegin /
 * downloadProgress），目录扫描只作为老版本/事件缺失时的兜底：
 *   · 事件报 completed → resolveDownloadedFile 取真实文件（处理 "name (1).pdf" 重名与改名滞后）；
 *   · 事件在途（started/inProgress/canceled）→ 说明这次 DOI 确实触发了下载，耐心等到 maxMs；
 *   · quietMs 内既无事件、也无 .crdownload / 新 .pdf → 判定“没触发下载”，尽快返回 null。
 * 为什么不再只轮询目录：Chrome 下载中写的是 .crdownload，完成才改名；大文件（实测 1.78 MB
 * 的 AM PDF 下了 30 s）会错过固定窗口，把已下好误判成 403。
 */
async function waitDownloadOutcome(dir, before, tracker, sinceMs, opts = {}) {
  const quietMs = opts.quietMs || 8000;
  const maxMs = opts.maxMs || 120000;
  const t0 = Date.now();
  let sawActivity = false;
  while (Date.now() - t0 < maxMs) {
    // 1) 事件驱动主判据：completed 事件 + 落盘文件解析
    const done = tracker && tracker.completedSince(sinceMs);
    if (done) {
      const hit = await resolveDownloadedFile(dir, before, done);
      if (hit) {
        log("download event completed:", done.suggested || done.guid, "->", hit.slice(-80));
        return hit;
      }
    }
    if (tracker && (tracker.activeSince(sinceMs) || tracker.canceledSince(sinceMs))) sawActivity = true;

    // 2) 兜底：目录里出现完成的 .pdf（事件缺失/老 Chromium）
    let names = [];
    try { names = readdirSync(dir); } catch { /* ignore */ }
    const fresh = names.filter((n) => !before.has(n));
    if (fresh.some((n) => /\.crdownload$/i.test(n))) sawActivity = true;
    const pdfName = fresh.find((n) => /\.pdf$/i.test(n));
    if (pdfName) {
      const p = join(dir, pdfName);
      try {
        const a = statSync(p).size;
        await sleep(400);
        const b = statSync(p).size;
        if (a === b && b > 10240) return p;
      } catch { /* 还在写 */ }
    }
    if (!sawActivity && Date.now() - t0 > quietMs) return null;
    await sleep(300);
  }
  return null;
}

/** 浏览器自己下下来的文件（Browser.setDownloadBehavior 落盘）：校验 %PDF → 稳定文件名 → 记入 rec。 */
async function acceptDownloadedFile(rec, file, title, doi, outDir, isArxiv) {
  try {
    const buf = readFileSync(file);
    if (buf.slice(0, 4).toString() === "%PDF") {
      const crypto2 = await import("node:crypto");
      const tag2 = crypto2.createHash("sha1").update(doi).digest("hex").slice(0, 8);
      const dest = join(outDir, `${safeName((title || doi).replace(/\s*[-|–]\s*.*$/, "")) || doi.replace(/[:/]/g, "_")}__${tag2}.pdf`);
      if (file !== dest) { try { rmSync(dest, { force: true }); } catch {} renameSync(file, dest); }
      rec.ok = true; rec.file = dest; rec.title = title; rec.bytes = buf.length;
      rec.source = isArxiv ? "arxiv-browser" : "browser"; rec.via = "browser-download";
      return true;
    }
    rec.error = "浏览器下载的文件不是 PDF（大小 " + buf.length + " 字节）";
    try { rmSync(file, { force: true }); } catch {}
  } catch (e) { rec.error = "读取浏览器下载文件失败：" + e.message; }
  return false;
}

async function waitPortFile(file, ms) {
  const t0 = Date.now();
  while (Date.now() - t0 < ms) {
    if (existsSync(file)) {
      const first = readFileSync(file, "utf8").trim().split(/\r?\n/)[0];
      if (first) return Number(first);
    }
    await sleep(150);
  }
  throw new Error("浏览器没有写出 DevToolsActivePort");
}

class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = []; }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.addEventListener("open", res, { once: true }); ws.addEventListener("error", rej, { once: true }); });
    const c = new CDP(ws);
    ws.addEventListener("message", (ev) => {
      let msg; try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.id !== undefined && c.pending.has(msg.id)) {
        const { res, rej } = c.pending.get(msg.id); c.pending.delete(msg.id);
        if (msg.error) rej(new Error(msg.error.message)); else res(msg.result);
      } else { for (const h of c.handlers) h(msg); }
    });
    return c;
  }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    const payload = { id, method, params };
    if (sessionId) payload.sessionId = sessionId;
    this.ws.send(JSON.stringify(payload));
    return new Promise((res, rej) => {
      this.pending.set(id, { res, rej });
      setTimeout(() => { if (this.pending.has(id)) { this.pending.delete(id); rej(new Error(method + " timeout")); } }, 60000);
    });
  }
  on(fn) { this.handlers.push(fn); }
  close() { try { this.ws.close(); } catch {} }
}

// 页面里找下载入口；没有就按可点击文本去点（“PDF / 下载 / Download / Full text”）
const FIND_ENTRY_BODY = `(() => {
  // ── 按期刊（域名）的配方表 ───────────────────────────────────────────────
  // 每个期刊写清：先点什么（consent）、再点什么（pdf），以及它们在页面上的位置。
  // 选择器写宽一点（出版社改版频繁）；配方未命中就回落到通用文字/图标匹配。
  const RECIPES = __RECIPES__;
  const host = location.hostname;
  const rkey = Object.keys(RECIPES).find((k) => host === k || host.endsWith('.' + k));
  const recipe = rkey ? RECIPES[rkey] : null;
  const hit = (sels) => {
    for (const sel of sels || []) {
      try {
        const el = document.querySelector(sel);
        if (el) {
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) return el;
        }
      } catch (e) { /* 无效选择器忽略 */ }
    }
    return null;
  };
  if (recipe) {
    // ① cookie 同意（横幅常在底部右/底部整条）
    const c = hit(recipe.consent);
    if (c) { try { c.click(); } catch (e) {} return { kind: 'consent', text: '[recipe] ' + (c.innerText || '').trim().slice(0, 30), title: document.title }; }
    // ② PDF 入口（图标/按钮/链接）
    const p2 = hit(recipe.pdf);
    if (p2) {
      const href = p2.getAttribute('href') || '';
      const r = p2.getBoundingClientRect();
      return { kind: href && /\.pdf|pdfft|pdf\//i.test(href) ? 'anchor' : 'clicked',
               url: href || null, text: '[recipe] ' + (p2.innerText || p2.getAttribute('aria-label') || '').trim().slice(0, 30),
               title: document.title, rect: [r.x, r.y, r.width, r.height] };
    }
  }
  const abs = (h) => { try { return new URL(h, location.href).href; } catch { return null; } };
  const PREFER_CLICK = __PREFER_CLICK__;
  // 先点掉 cookie 同意横幅（右下角“全部接受/Accept all”）：不点的话下面板会盖住下载入口
  const consentText = /^(全部接受|接受全部|接受所有|同意并继续|同意|accept all|accept cookies|accept|i agree|agree)/i;
  const consent = [...document.querySelectorAll('button,a,[role=button],input[type=button]')]
    .find(e => consentText.test(((e.innerText || '') + ' ' + (e.value || '')).trim()));
  if (consent) { try { consent.click(); } catch (e) {} return { kind: 'consent', text: ((consent.innerText || consent.value || '').trim()).slice(0, 30), title: document.title }; }
  const meta = document.querySelector('meta[name="citation_pdf_url"]');
  if (!PREFER_CLICK && meta && meta.content) return { kind: 'meta', url: abs(meta.content), title: document.title };
  const links = [...document.querySelectorAll('a[href]')].map(a => ({ href: abs(a.href), text: (a.innerText || '').trim() }));
  const pdf = links.find(l => /pdf/i.test(l.href) && !/suppl|support|figure|slide/i.test(l.href));
  if (!PREFER_CLICK && pdf) {
    const el = [...document.querySelectorAll('a[href]')].find(a => (a.href || '') === pdf.href);
    const r = el ? el.getBoundingClientRect() : null;
    return { kind: 'anchor', url: pdf.href, title: document.title,
             rect: r ? [r.x, r.y, r.width, r.height] : null };
  }
  const cands = [...document.querySelectorAll('a,button,[role=button]')].filter(e => {
    const t = ((e.innerText || '') + ' ' + (e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || '') + ' ' + (e.className || '') + ' ' + (e.id || '')).toLowerCase();
    return /download\\s*pdf|pdf download|view\\s*pdf|查看\\s*pdf|下载\\s*pdf|full\\s*text|\\.pdf|(^|[^a-z])pdf([^a-z]|$)/.test(t);
  });
  if (cands.length) { cands[0].click(); return { kind: 'clicked', text: (cands[0].innerText || '').trim().slice(0, 60), title: document.title }; }
  return { kind: 'none', title: document.title, url: location.href,
           challenge: /Just a moment|请稍候|验证|checking your browser|cf-browser-verification/i.test(document.documentElement.outerHTML.slice(0, 20000)) };
})()`;
// 期刊 → 步骤（consent 先、pdf 后）。位置描述见 docs/skills/kb-fetch-browser.md §9。
export const HOST_RECIPES = {
  "science.org": {
    consent: ["#onetrust-accept-btn-handler", ".ot-sdk-container button#onetrust-accept-btn-handler"],
    pdf: ["a[aria-label='PDF']", "a[aria-label*='PDF' i]", "a[href*='/doi/pdf/']", "a[href*='pdf']"],
  },
  "sciencedirect.com": {
    consent: ["#onetrust-accept-btn-handler", "button#onetrust-accept-btn-handler", "[id*=onetrust][id*=accept]"],
    pdf: ["a#pdfLink", "a[href*='/pdfft']", "a[href*='.pdf']", "button[aria-label*='PDF' i]"],
  },
  // Wiley：**不要**直接点 a[href*='/doi/pdf/']（那是 403 的 pdf 端点）——
  // 要点工具条里的 “PDF ePDF”，它进 /doi/epdf/<doi>；随后由 pdfdirect 改写拿真正的 PDF。
  "onlinelibrary.wiley.com": {
    consent: ["#onetrust-accept-btn-handler", "[id*=onetrust][id*=accept]", "button[aria-label*='Accept' i]"],
    pdf: ["a[href*='/doi/epdf/']", "a[title*='PDF' i]", "a[aria-label*='PDF' i]"],
  },
  "nature.com": {
    consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
    pdf: ["a[data-track-action='download pdf']", "a[href$='.pdf']"],
  },
  "pubs.acs.org": {
    consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
    pdf: ["a[href*='/doi/pdf/']", "a[title*='PDF' i]"],
  },
  "pubs.rsc.org": {
    consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
    pdf: ["a[href*='articlepdf']", "a[href*='.pdf']"],
  },
  "journals.aps.org": {
    consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
    pdf: ["a[href*='/pdf/']", "a[title*='PDF' i]"],
  },
  "pubs.aip.org": {
    consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
    pdf: ["a[href*='/doi/pdf/']", "a[title*='PDF' i]"],
  },
  "cell.com": {
    consent: ["#onetrust-accept-btn-handler", "button[aria-label*='Accept' i]"],
    pdf: ["a[href*='pdfft']", "a[href*='.pdf']", "a[title*='PDF' i]"],
  },
  "science.org.cn": { consent: [], pdf: [] },
};

const FIND_ENTRY = FIND_ENTRY_BODY
  .replace("__RECIPES__", JSON.stringify(HOST_RECIPES))
  .replace("__PREFER_CLICK__", process.env.KB_BROWSER_PREFER_CLICK === "1" ? "true" : "false");

// 页面里直接取二进制（与点下载按钮同一套会话：cookie、Referer、Sec-Fetch、TLS 指纹全对得上）
const IN_PAGE_GRAB = `(async (url) => {
  const r = await fetch(url, { credentials: 'include' });
  const ct = (r.headers.get('content-type') || '').toLowerCase();
  if (!r.ok) return { ok: false, status: r.status, ct };
  const buf = await r.arrayBuffer();
  const bytes = new Uint8Array(buf);
  const isPdf = bytes[0] === 0x25 && bytes[1] === 0x50 && bytes[2] === 0x44 && bytes[3] === 0x46;
  if (!isPdf) {
    let head = '';
    try { head = new TextDecoder('utf-8').decode(bytes.slice(0, 1200)); } catch (e) {}
    return { ok: false, status: r.status, ct, len: bytes.length, html: ct.includes('html'), head };
  }
  let s = ''; const CH = 0x8000;
  for (let i = 0; i < bytes.length; i += CH) s += String.fromCharCode.apply(null, bytes.subarray(i, i + CH));
  return { ok: true, status: r.status, ct, len: bytes.length, b64: btoa(s) };
})`;

// 自动点人机验证（Turnstile / reCAPTCHA 的 checkbox）：
// 跨域 iframe 里拿不到 DOM，但可以用 CDP 发**真实鼠标事件**（坐标落在 iframe 上，浏览器会转给子帧，isTrusted=true）。
// 能不能过取决于风控（IP 信誉/行为），过了最好，不过就退回“等人点”。
const FIND_CHALLENGE_FRAME = `(() => {
  const out = [];
  for (const f of document.querySelectorAll('iframe')) {
    const r = f.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const s = (f.getAttribute('src') || '') + ' ' + (f.getAttribute('title') || '');
    if (/challenges\\.cloudflare\\.com|turnstile|cf-chl|recaptcha|hcaptcha/i.test(s)) {
      out.push({ x: r.x, y: r.y, w: r.width, h: r.height, src: s.slice(0, 80) });
    }
  }
  return out;
})()`;

const DUMP_CHALLENGE_DOM = `(() => {
  const pick = (el) => ({ tag: el.tagName, id: el.id, cls: String(el.className || '').slice(0, 60),
    text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 40),
    rect: (() => { const r = el.getBoundingClientRect(); return [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)]; })() });
  const iframes = [...document.querySelectorAll('iframe')].map(f => ({ src: (f.getAttribute('src') || '').slice(0, 80), title: f.getAttribute('title') || '', rect: pick(f).rect }));
  const cands = [...document.querySelectorAll('[id*="cf-"],[class*="turnstile"],[class*="challenge"],[class*="robot"],button,input[type=checkbox]')].slice(0, 12).map(pick);
  return { title: document.title, url: location.href, iframes, cands };
})()`;

// 整页托管式挑战（Cloudflare “请稍候…”/“Are you a robot?”）：widget 在封闭 shadow DOM 里，
// 页面层拿不到 iframe；但整页插屏的 checkbox 通常就在视口中心偏左。用真实鼠标事件做一次扫描点击。
async function clickChallengeSweep(cdp, sessionId, log, w, h) {
  const pts = [[Math.round(w / 2) - 120, Math.round(h / 2)], [Math.round(w / 2) - 100, Math.round(h / 2) + 4],
               [Math.round(w / 2) - 60, Math.round(h / 2)], [Math.round(w / 2), Math.round(h / 2)]];
  let n = 0;
  for (const [x, y] of pts) {
    try {
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x - 30, y: y - 8 }, sessionId);
      await sleep(100);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y }, sessionId);
      await sleep(120);
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 }, sessionId);
      await sleep(80);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 }, sessionId);
      n += 1;
      await sleep(500);
    } catch (e) { log("sweep click failed", e.message); }
  }
  log("challenge sweep clicked", n, "points");
  return n;
}

/** 用 CDP DOM（pierce 穿透 shadow root / iframe）找验证勾选框，拿到真实盒模型后点它的中心。
 *  这是唯一可靠的办法：Turnstile 的 checkbox 在 shadow DOM 里，页面 JS 的
 *  querySelectorAll('iframe') 看不到（实测 iframes=[]，但屏幕上明明有个勾选框）。 */
async function clickChallengeByDOM(cdp, sessionId, log) {
  // Turnstile 的勾选框在 iframe 里，而 DOM.getBoxModel 对 iframe 内部节点返回的是**iframe 局部坐标**，
  // 直接用会点偏（实测点了 3 次坐标 (476,252) 完全没反应）。所以改成：
  //   找 widget 的 <iframe> 节点 → 取它在宿主页面里的盒模型 → 按“左 30px、垂直居中”点。
  let clicked = 0;
  const frames = [];
  try {
    const doc = await cdp.send("DOM.getDocument", { depth: -1, pierce: true }, sessionId);
    const walk = (node) => {
      if (!node) return;
      if (String(node.nodeName || "").toUpperCase() === "IFRAME") frames.push(node.nodeId);
      for (const child of node.children || []) walk(child);
      if (node.shadowRoots) for (const sr of node.shadowRoots) walk(sr);
      if (node.contentDocument) walk(node.contentDocument);
    };
    walk(doc.root);
    log("iframe nodes:", frames.length);
    for (const nodeId of frames) {
      let box;
      try { box = await cdp.send("DOM.getBoxModel", { nodeId }, sessionId); } catch { continue; }
      const q = box && box.model && box.model.border;
      if (!q || q.length < 8) continue;
      const w = Math.round(q[2] - q[0]);
      const h = Math.round(q[5] - q[1]);
      if (w < 120 || h < 30 || w > 500 || h > 200) { log("skip iframe", w, "x", h); continue; }
      const x = Math.round(q[0] + 30);
      const y = Math.round(q[1] + h / 2);
      log("widget iframe", JSON.stringify({ w, h, at: [q[0], q[1]] }), "-> click", x, y);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x - 24, y: y - 8 }, sessionId);
      await sleep(140);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y }, sessionId);
      await sleep(160);
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 }, sessionId);
      await sleep(90);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 }, sessionId);
      clicked += 1;
      await sleep(1500);
      break;
    }
  } catch (e) { log("dom-click failed", e.message); }
  return clicked;
}

/**
 * 用**无障碍树**找验证勾选框：AX 树会穿透 shadow DOM 和（同进程）iframe，
 * 对 Turnstile 那种“看得见、querySelector 找不到”的 checkbox 往往能拿到 backendNodeId，
 * 再 DOM.getBoxModel 求中心点点下去。比坐标瞎扫准得多。
 */
async function clickChallengeByAX(cdp, sessionId, log) {
  let clicked = 0;
  try {
    await cdp.send("Accessibility.enable", {}, sessionId);
    const tree = await cdp.send("Accessibility.getFullAXTree", {}, sessionId);
    const nodes = tree.nodes || [];
    const want = /verify you are human|verify you are a human|请验证您是真人|确认您是人类|are you a robot|i'm not a robot/i;
    // 优先真正的 checkbox 节点；名字匹配的“正在验证…”只是进度文案，点它没用。
    const boxes = nodes.filter((n) => /^checkbox$/i.test((n.role && n.role.value) || ""));
    const named = nodes.filter((n) => want.test((n.name && n.name.value) || ""));
    log("ax checkbox nodes:", boxes.length, "named:", named.length,
        JSON.stringify(named.slice(0, 3).map((n) => (n.name && n.name.value) || "")));
    const hits = [...boxes, ...named];
    log("ax candidates:", hits.length);
    for (const n of hits) {
      const id = n.backendDOMNodeId;
      if (!id) continue;
      try {
        const box = await cdp.send("DOM.getBoxModel", { backendNodeId: id }, sessionId);
        const q = box && box.model && box.model.border;
        if (!q || q.length < 8) continue;
        const w = Math.round(q[2] - q[0]);
        const h = Math.round(q[5] - q[1]);
        const x = Math.round((q[0] + q[2] + q[4] + q[6]) / 4);
        const y = Math.round((q[1] + q[3] + q[5] + q[7]) / 4);
        if (x <= 0 || y <= 0) continue;
        // 勾选框本身通常 16–40 px；命中大块区域（整页/整条）说明找错了元素
        if (w > 80 || h > 80) { log("skip ax node", w, "x", h); continue; }
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: x - 18, y: y - 6 }, sessionId);
        await sleep(140);
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y }, sessionId);
        await sleep(160);
        await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x, y, button: "left", clickCount: 1 }, sessionId);
        await sleep(90);
        await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x, y, button: "left", clickCount: 1 }, sessionId);
        clicked += 1;
        log("ax-click checkbox at", x, y, JSON.stringify((n.name && n.name.value) || ""));
        await sleep(1800);
        break;
      } catch (e) { log("ax candidate box failed", e.message); }
    }
  } catch (e) { log("ax path failed", e.message); }
  return clicked;
}

async function autoClickChallenge(cdp, sessionId, log) {
  let clicked = 0;
  // 先试 DOM 穿透（能在 shadow root / iframe 里拿到真实坐标）；不行再退到坐标扫描
  try { clicked += await clickChallengeByDOM(cdp, sessionId, log); } catch (e) { log("dom path failed", e.message); }
  if (clicked > 0) return clicked;
  try { clicked += await clickChallengeByAX(cdp, sessionId, log); } catch (e) { log("ax path failed", e.message); }
  if (clicked > 0) return clicked;
  try {
    const ev = await cdp.send("Runtime.evaluate", { expression: FIND_CHALLENGE_FRAME, returnByValue: true }, sessionId);
    const frames = (ev.result && ev.result.value) || [];
    for (const f of frames) {
      // Turnstile 的 checkbox 在 widget 左侧约 30px、垂直居中；先移过去再按，避开瞬移风控
      const tx = Math.round(f.x + 30);
      const ty = Math.round(f.y + f.h / 2);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: tx - 40, y: ty - 12 }, sessionId);
      await sleep(120);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: tx, y: ty }, sessionId);
      await sleep(150);
      await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: tx, y: ty, button: "left", clickCount: 1 }, sessionId);
      await sleep(90);
      await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: tx, y: ty, button: "left", clickCount: 1 }, sessionId);
      clicked += 1;
      log("auto-click challenge frame", JSON.stringify({ x: tx, y: ty, src: f.src }));
      await sleep(1200);
    }
  } catch (e) { log("auto-click failed", e.message); }
  return clicked;
}

function safeName(s) {
  return (s || "").replace(/[\\/:*?"<>|\n\r\t]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 160);
}
function norm(d) {
  return String(d || "").replace(/^https?:\/\/(dx\.)?doi\.org\//i, "").replace(/^https?:\/\/arxiv\.org\/abs\//i, "")
    .replace(/^arXiv[:/]/i, "").replace(/[,.;]+$/, "").trim();
}
function cookiesFor(url, all) {
  try {
    const host = new URL(url).hostname;
    return all.filter((c) => {
      const d = String(c.domain || "").replace(/^\./, "");
      return host === d || host.endsWith("." + d);
    });
  } catch { return all; }
}

/** 用浏览器自己导航到 PDF 地址（等同点 “View PDF”），从 Network 响应体里拿字节。 */
async function grabByNavigation(cdp, url, log, timeoutMs = 45000, netConditions = null) {
  let targetId = null;
  try {
    ({ targetId } = await cdp.send("Target.createTarget", { url: "about:blank" }));
    const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
    await cdp.send("Page.enable", {}, sessionId);
    await cdp.send("Network.enable", {}, sessionId);
    if (netConditions) { try { await cdp.send("Network.emulateNetworkConditions", netConditions, sessionId); } catch { /* 版本不支持就跳过 */ } }
    const hitP = new Promise((resolve) => {
      const timer = setTimeout(() => resolve(null), timeoutMs);
      cdp.on((msg) => {
        if (msg.sessionId !== sessionId || msg.method !== "Network.responseReceived") return;
        const p = msg.params || {};
        const r = p.response || {};
        if (String(r.type || "").toLowerCase() !== "document") return;
        // 只认**真正是 PDF** 的文档响应：ScienceDirect 的 /pdfft 先返回一层 craft 挑战页(HTML)，
        // 再由页面 JS 跳到 pdf.sciencedirectassets.com/...（mime=application/pdf）。等后者。
        const mime = String(r.mimeType || "").toLowerCase();
        const isPdfResp = mime.includes("pdf") || (/\.pdf(\?|$)/i.test(String(r.url || "")) && mime !== "text/html");
        if (!isPdfResp) return;
        clearTimeout(timer);
        resolve({ requestId: p.requestId, url: r.url, mime: r.mimeType, status: r.status });
      });
    });
    await cdp.send("Page.navigate", { url }, sessionId);
    const hit = await hitP;
    if (!hit) { log("navigate-grab: 没拿到文档响应", url); return null; }
    log("navigate-grab:", JSON.stringify({ status: hit.status, mime: hit.mime }));
    const body = await cdp.send("Network.getResponseBody", { requestId: hit.requestId }, sessionId);
    if (!body) return null;
    const buf = body.base64Encoded ? Buffer.from(body.body, "base64") : Buffer.from(body.body, "binary");
    return { buf, mime: hit.mime, status: hit.status };
  } catch (e) {
    log("navigate-grab failed:", e.message);
    return null;
  } finally {
    if (targetId) { try { await cdp.send("Target.closeTarget", { targetId }); } catch {} }
  }
}

/**
 * 点 “View PDF” 之后，PDF 常常是在**新标签页**里打开的：这时用 Target.setAutoAttach 抓住新目标，
 * 在它上面开 Network，等 mime=application/pdf 的响应，再用 getResponseBody 把真实字节取回来。
 * 这是“人点一下、机器接着抓”的最后一环。
 */
async function armPdfCapture(cdp, log, timeoutMs, netConditions = null) {
  const sessions = new Set();
  let settled = false;
  const result = new Promise((resolve) => {
    const timer = setTimeout(() => { if (!settled) { settled = true; resolve(null); } }, timeoutMs);
    cdp.on(async (msg) => {
      try {
        if (settled) return;
        if (msg.method === "Target.attachedToTarget") {
          const sid = msg.params && msg.params.sessionId;
          if (sid) {
            sessions.add(sid);
            try { await cdp.send("Network.enable", {}, sid); } catch (e) { log("child Network.enable failed", e.message); }
            if (netConditions) { try { await cdp.send("Network.emulateNetworkConditions", netConditions, sid); } catch (e) { /* 不支持就跳过 */ } }
          }
          return;
        }
        if (msg.method === "Network.responseReceived" && sessions.has(msg.sessionId)) {
          const p = msg.params || {};
          const r = p.response || {};
          const mime = String(r.mimeType || "").toLowerCase();
          if (!mime.includes("pdf")) return;
          const body = await cdp.send("Network.getResponseBody", { requestId: p.requestId }, msg.sessionId);
          if (!body) return;
          settled = true;
          clearTimeout(timer);
          const buf = body.base64Encoded ? Buffer.from(body.body, "base64") : Buffer.from(body.body, "binary");
          log("auto-capture pdf from new tab:", buf.length, "bytes");
          resolve(buf);
        }
      } catch (e) { log("auto-capture error", e.message); }
    });
  });
  try { await cdp.send("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: false, flatten: true }); }
  catch (e) { log("setAutoAttach failed", e.message); }
  return result;
}

const portFile = join(profile, "DevToolsActivePort");
let launch = null;

function spawnBrowser() {
  launch = spawn(browserPath, [
    "--remote-debugging-port=0",
    "--user-data-dir=" + profile,
    "--no-first-run", "--no-default-browser-check",
    "--window-size=1400,960",
    ...(process.env.KB_BROWSER_HEADLESS === "1" ? ["--headless=new"] : []),
    // 不要一上来就开一张 about:blank：跑完（尤其 --keep-open）会留一张空白页，
    // 用户看到的就是“kb_fetch 打开了一个 about:blank”。直接落到第一篇的落地页。
    dois.length > 0 ? `https://doi.org/${encodeURIComponent(dois[0])}` : "about:blank",
  ], { stdio: "ignore" });
  // spawn 的错误是**异步**的：没有 error 监听时 Node 会直接抛未捕获异常，
  // 调用方只看到一堆栈，误以为是"人机验证没过"。这里说清楚是"进程都没起来"。
  launch.on("error", (e) => {
    console.error("[browser] 浏览器进程启动失败（通道不可用，不是人机验证问题）："
      + String((e && e.message) || e));
    console.error("[browser] browserPath=" + browserPath + "  ·  可用 KB_BROWSER_PATH 显式指定 Edge/Chrome 路径");
    process.exit(3);
  });
  try { rmSync(portFile, { force: true }); } catch {}
}

/** 复用**已经开着**的同一个浏览器（同一个 profile 的 DevToolsActivePort 还在就接上去）。
 *  这样不会每次跑都新开一个窗口——新窗口没登录态、还容易被风控当成新访客；
 *  人工在窗口里点完，下一次跑直接接着用。 */
/** 连**用户真实浏览器**：它自己用 --remote-debugging-port=PORT 启动（同一份日常 profile，
 *  cookie/登录态/插件全在），我们只 attach，不开新窗口、也不关它。
 *  用法：KB_BROWSER_CDP=127.0.0.1:9222 */
async function connectRealBrowser() {
  const addr = process.env.KB_BROWSER_CDP;
  if (!addr) return null;
  try {
    const ver = await (await fetch(`http://${addr}/json/version`)).json();
    if (!ver || !ver.webSocketDebuggerUrl) return null;
    const cdp = await CDP.connect(ver.webSocketDebuggerUrl);
    log("attached to real browser", addr, ver.Browser);
    return cdp;
  } catch (e) { log("attach failed", addr, e.message); return null; }
}

async function connectExisting() {
  if (process.env.KB_BROWSER_NEW === "1") return null;      // 显式要求开新窗口时才开
  try {
    if (!existsSync(portFile)) return null;
    const raw = readFileSync(portFile, "utf8").trim();
    const port = Number(raw.split(String.fromCharCode(10))[0].trim());
    if (!port) return null;
    const ver = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
    if (!ver || !ver.webSocketDebuggerUrl) return null;
    const cdp = await CDP.connect(ver.webSocketDebuggerUrl);
    log("reuse running browser on port", port);
    return cdp;
  } catch (e) { return null; }
}

async function main() {
  let cdp = await connectRealBrowser();
  if (!cdp) cdp = await connectExisting();
  if (!cdp) {
    spawnBrowser();
    const port = await waitPortFile(portFile, 30000);
    log("devtools port", port);
    const ver = await (await fetch(`http://127.0.0.1:${port}/json/version`)).json();
    cdp = await CDP.connect(ver.webSocketDebuggerUrl);
  }
  // 让浏览器把下载存到我们的输出目录（“点下载按钮”这条路必须开）
  try { await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: outDir, eventsEnabled: true }); }
  catch (e) { log("setDownloadBehavior failed", e.message); }
  // 事件驱动：下载事件由浏览器主动推过来，不用轮询目录（见 download_events.mjs）
  const downloadTracker = createDownloadTracker(outDir);
  cdp.on((msg) => {
    try { downloadTracker.handle(msg.method, msg.params); } catch { /* 事件处理失败不影响主流程 */ }
  });
  const results = [];

  for (const raw of dois) {
    const d = norm(raw);
    const rec = { doi: d, ok: false, source: null, file: null, title: null, bytes: null, error: null, via: "browser" };
    // Science 系列（AAAS，DOI 前缀 10.1126）在校园网下也常要机构登录；错误里直接给出下一步，
    // 免得用户只看到“人机验证未通过/403”不知道该干嘛。同一浏览器 profile 会记住登录态。
    const sciLoginHint = /^10\.1126\//.test(d)
      ? "；Science 系列：请先在持久浏览器 profile 里手动登录一次（打开 https://www.science.org → Sign in → 机构登录），再用同一 profile 重试（retry_skipped=true 可无视跳过表）"
      : "";
    let targetId = null;
    let sessionId = null;
    try {
      await PACER.beforeRequest("https://doi.org/" + encodeURIComponent(d), d);
      const doiStartedAt = Date.now();
      const isArxiv = /^\d{4}\.\d{4,5}$/.test(d);
      const landing = isArxiv ? `https://arxiv.org/abs/${d}` : `https://doi.org/${encodeURIComponent(d)}`;
      let pdfUrl = isArxiv ? `https://arxiv.org/pdf/${d}` : null;
      let title = null;
      let challenge = false;
      let downloadedFile = null;
      let capturedBuf = null;

      // 武装：任何新开的标签页里出现 application/pdf 就抓住字节（“人点 View PDF → 机器接管”）
      const pdfCap = await armPdfCapture(cdp, log, 75000, PACER.networkConditions());

      if (!pdfUrl) {
        // 先建空白页 → 装隐身脚本 → 再导航（脚本必顶先于文档创建）
        ({ targetId } = await cdp.send("Target.createTarget", { url: "about:blank" }));
        ({ sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true }));
        await cdp.send("Page.enable", {}, sessionId);
        await cdp.send("Runtime.enable", {}, sessionId);
        try { await cdp.send("Network.enable", {}, sessionId); } catch { /* 老版本不支持就跳过 */ }
        try {
          await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
            source: "Object.defineProperty(navigator,'webdriver',{get:()=>undefined});" +
                    "window.chrome=window.chrome||{runtime:{}};" +
                    "Object.defineProperty(navigator,'languages',{get:()=>['zh-CN','zh','en']});",
          }, sessionId);
        } catch (e) { log("stealth inject failed", e.message); }
        await cdp.send("Page.navigate", { url: landing }, sessionId);

        const t0 = Date.now();
        let challengeAt = 0;
        let challengeLogged = false;
        let autoClicked = false;
        let clickTries = 0;
        let sweepDone = false;
        let lastClickAt = 0;   // 点完要“安静等验证跑完”，连点会把 Turnstile 重置回初始态
        // Science 系列（AAAS）默认不自动点：CDP 合成点击过不了 Turnstile 第二阶段，
        // 连续点击还会重置 widget / 拉低评分；留给人在窗口里点一次（配合 --wait-human）。
        const scienceSeries = /^10\.1126\//.test(d);
        const autoClick = process.env.KB_BROWSER_AUTOCLICK === "1"
          ? true
          : process.env.KB_BROWSER_AUTOCLICK === "0"
            ? false
            : !scienceSeries;
        while (Date.now() - t0 < timeoutMs + waitHumanMs) {
          await sleep(1500);
          let ev;
          try { ev = await cdp.send("Runtime.evaluate", { expression: FIND_ENTRY, returnByValue: true }, sessionId); }
          catch { continue; }
          const info = (ev.result && ev.result.value) || {};
          title = title || info.title || null;
          if (info.kind === "consent") { log("clicked cookie consent:", info.text); continue; }
          if (info.kind === "meta" || info.kind === "anchor") {
            pdfUrl = info.url;
            log("found", info.kind, pdfUrl);
            // 真实点击（等同人点 “View PDF”）：很多出版商只认用户手势，不给 fetch。
            if (process.env.KB_BROWSER_CLICK_ANCHOR !== "0" && info.rect && info.rect[2] > 0) {
              const cx = Math.round(info.rect[0] + info.rect[2] / 2);
              const cy = Math.round(info.rect[1] + info.rect[3] / 2);
              try {
                await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: cx - 20, y: cy - 8 }, sessionId);
                await sleep(120);
                await cdp.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: cx, y: cy }, sessionId);
                await sleep(140);
                await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", x: cx, y: cy, button: "left", clickCount: 1 }, sessionId);
                await sleep(90);
                await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: cx, y: cy, button: "left", clickCount: 1 }, sessionId);
                log("clicked pdf anchor at", cx, cy);
                const beforeF = snapshotDir(outDir);
                capturedBuf = await pdfCap;
                if (!capturedBuf) downloadedFile = await waitDownloadOutcome(outDir, beforeF, downloadTracker, doiStartedAt, { quietMs: 8000, maxMs: 120000 });
              } catch (e) { log("anchor click failed", e.message); }
            }
            break;
          }
          if (info.kind === "clicked") {
            log("clicked download control:", info.text);
            const beforeFiles = snapshotDir(outDir);
            // 点完之后：等页面跳成 PDF / 重新找到入口 / 或者浏览器自己把文件下下来
            for (let k = 0; k < 10; k++) {
              await sleep(1000);
              let cur;
              try {
                cur = await cdp.send("Runtime.evaluate", { expression: "({url: location.href, t: document.title})", returnByValue: true }, sessionId);
              } catch { continue; }
              const v = (cur.result && cur.result.value) || {};
              if (/\.pdf(\?|$)/i.test(v.url || "")) { pdfUrl = v.url; break; }
              try {
                const again = await cdp.send("Runtime.evaluate", { expression: FIND_ENTRY, returnByValue: true }, sessionId);
                const gi = (again.result && again.result.value) || {};
                if (gi.kind === "meta" || gi.kind === "anchor") { pdfUrl = gi.url; break; }
              } catch { /* ignore */ }
            }
            if (!pdfUrl) {
              const got = await waitDownloadOutcome(outDir, beforeFiles, downloadTracker, doiStartedAt, { quietMs: 8000, maxMs: 120000 });
              if (got) {
                downloadedFile = got;
                log("browser downloaded file:", got);
              } else {
                capturedBuf = await pdfCap;   // 等“View PDF”在新标签页里加载出 PDF
              }
            }
            break;
          }
          if (info.challenge) {
            challenge = true;
            if (challengeAt === 0) challengeAt = Date.now();
            if (autoClick && clickTries < 3 && Date.now() - lastClickAt > 20000) {
              clickTries += 1;
              lastClickAt = Date.now();
              const n = await autoClickChallenge(cdp, sessionId, log);
              log("auto-click attempts:", n, "(try " + clickTries + ")");
              if (n === 0 && process.env.KB_BROWSER_DUMP === "1") {
                try {
                  const d = await cdp.send("Runtime.evaluate", { expression: DUMP_CHALLENGE_DOM, returnByValue: true }, sessionId);
                  log("challenge dom:", JSON.stringify(d.result && d.result.value).slice(0, 600));
                } catch (e) { log("dump failed", e.message); }
              }
            }
            if (waitHumanMs > 0) {
              // 托管式挑战：先扫描点击一次（整页插屏的 checkbox 在中心偏左），再继续等它自己放行
              if (!sweepDone && Date.now() - challengeAt > 12000 && !scienceSeries) {
                sweepDone = true;
                try {
                  const dim = await cdp.send("Runtime.evaluate", { expression: "({w: innerWidth, h: innerHeight})", returnByValue: true }, sessionId);
                  const d = (dim.result && dim.result.value) || { w: 1280, h: 900 };
                  await clickChallengeSweep(cdp, sessionId, log, d.w, d.h);
                } catch (e) { log("sweep failed", e.message); }
              }
              if (!challengeLogged) {
                challengeLogged = true;
                log("遇到验证/登录页，窗口已弹出，等人处理（最多 " + Math.round(waitHumanMs / 1000) + "s）");
                if (shotPath) {
                  try {
                    const shot = await cdp.send("Page.captureScreenshot", { format: "png" }, sessionId);
                    if (shot && shot.data) {
                      mkdirSync(dirname(shotPath), { recursive: true });
                      writeFileSync(shotPath, Buffer.from(shot.data, "base64"));
                      log("screenshot", shotPath);
                    }
                  } catch (e) { log("screenshot failed", e.message); }
                }
              }
              if (Date.now() - challengeAt < waitHumanMs) continue;   // 等人点完
            }
            continue;
          }
        }
        // Wiley：点 “PDF” 会进 /doi/epdf/<doi> 阅读器（页内没有 iframe，PDF 是 JS 画的）；
        // 真正的文件在 /doi/pdfdirect/<doi>?download=true（实测 200 + application/pdf + %PDF-）。
        if (!downloadedFile && !capturedBuf) {
          // Wiley：点 “PDF” 会进 /doi/epdf/<doi> 阅读器（PDF 是 JS 画的，没有 iframe）。
          // 真正的文件在 <当前页面 origin>/doi/pdfdirect/<doi>?download=true。
          // **必须用当前页面的 origin**：advanced.onlinelibrary.wiley.com 能取，
          // 换到 onlinelibrary.wiley.com 就 403（实测）。
          try {
            const o = sessionId
              ? (await cdp.send("Runtime.evaluate", { expression: "location.origin", returnByValue: true }, sessionId)).result.value
              : null;
            if (o && /wiley\.com$/.test(new URL(o).hostname)) {
              pdfUrl = `${o}/doi/pdfdirect/${d}?download=true`;
              log("wiley pdfdirect (page origin):", pdfUrl);
            }
          } catch (e) { log("wiley rewrite failed", e.message); }

          // 其它出版商的“真 PDF 地址”惯例（点完入口后按当前 origin / 页面 PII 拼）
          try {
            if (!sessionId) throw new Error("no session");
            const info = (await cdp.send("Runtime.evaluate", { expression:
              "({origin: location.origin, href: location.href})", returnByValue: true }, sessionId)).result.value || {};
            const origin = info.origin || "";
            const href = info.href || "";
            if (/cell\.com$/.test(new URL(origin).hostname)) {
              // Cell Press：落地页 /xxx/fulltext/S0092-8674(22)01253-3 → PII 去括号连字符
              const m = href.match(/\/fulltext\/((?:S|P)[\w()-]+)/) || href.match(/\/pdf\/((?:S|P)[\w()-]+)/);
              if (m) pdfUrl = `${origin}/action/showPdf?pii=${m[1].replace(/[()\-]/g, "")}`;
            } else if (/aps\.org$/.test(new URL(origin).hostname)) {
              pdfUrl = `${origin}/pdf/${d}`;              // journals.aps.org/prl/pdf/<doi>
            }
            if (pdfUrl) log("rewrite pdf url:", pdfUrl);
          } catch (e) { log("rewrite rules failed", e.message); }
        }
        if (!pdfUrl && !downloadedFile) {
          rec.error = (challenge
            ? "人机验证未通过：浏览器窗口里需要人工点一次（同一 profile 会记住会话，之后可无人值守）"
            : "落地页没有 citation_pdf_url / PDF 链接 / 下载按钮") + sciLoginHint;
          if (challenge) rec.needs_human = true;
        }
      }

      if (capturedBuf) {
        try {
          const crypto3 = await import("node:crypto");
          const tag3 = crypto3.createHash("sha1").update(d).digest("hex").slice(0, 8);
          const dest = join(outDir, `${safeName((title || d).replace(/\s*[-|–]\s*.*$/, "")) || d.replace(/[:/]/g, "_")}__${tag3}.pdf`);
          writeFileSync(dest, capturedBuf);
          rec.ok = true; rec.file = dest; rec.title = title; rec.bytes = capturedBuf.length;
          rec.source = isArxiv ? "arxiv-browser" : "browser"; rec.via = "browser-tab-capture";
        } catch (e) { rec.error = "写入抓取结果失败：" + e.message; }
      } else if (downloadedFile) {
        await acceptDownloadedFile(rec, downloadedFile, title, d, outDir, isArxiv);
      } else if (pdfUrl) {
        // 第一选择：**在页面里**取（与点下载按钮同一会话，TLS/头部全对得上）
        let buf = null;
        let how = "browser-native";
        try {
          if (sessionId) {
            try { await cdp.send("Network.emulateNetworkConditions", PACER.networkConditions(), sessionId); } catch { /* ignore */ }
            const ev = await cdp.send("Runtime.evaluate", {
              expression: `${IN_PAGE_GRAB}(${JSON.stringify(pdfUrl)})`,
              awaitPromise: true, returnByValue: true,
            }, sessionId);
            const r = (ev.result && ev.result.value) || {};
            log("in-page grab:", JSON.stringify({ ok: r.ok, status: r.status, ct: r.ct, len: r.len }));
            if (!r.ok && r.head && process.env.KB_BROWSER_DUMP_HTML === "1") log("html head:", r.head.replace(/\s+/g, " ").slice(0, 500));
            if (r.ok && r.b64) buf = Buffer.from(r.b64, "base64");
            else if (r.status) rec.lastStatus = r.status;
          }
        } catch (e) { log("in-page grab failed:", e.message); }

        // 第二选择：**浏览器自己导航到 PDF 地址**（等同点 “View PDF”），把响应体拿下来。
        // Elsevier/Wiley 这种：页面内 fetch 会被风控，但浏览器直接打开同一个 URL 就能拿到。
        // 注意：URL 带 ?download=true 时 Chromium 把它当“下载”（不是文档响应），由
        // Browser.setDownloadBehavior 直接落盘 —— 所以导航前后要盯 outDir，否则文件已经
        // 下好了这里仍会判失败（2026-12-11 实测：Wiley AM 8 MB 已落盘却报 HTTP 403）。
        if (buf === null) {
          const beforeNavFiles = snapshotDir(outDir);
          try {
            const got = await grabByNavigation(cdp, pdfUrl, log, 45000, PACER.networkConditions());
            if (got && got.buf) { buf = got.buf; how = "browser-view"; }
          } catch (e) { log("navigate-grab failed", e.message); }
          if (buf === null && !downloadedFile) {
            const got = await waitDownloadOutcome(outDir, beforeNavFiles, downloadTracker, doiStartedAt, { quietMs: 8000, maxMs: 120000 });
            if (got) { downloadedFile = got; log("browser downloaded file (after navigate):", got); }
          }
        }

        // 第三选择：带浏览器 cookie 的普通 HTTP（等价于 curl 带会话）
        if (buf === null) {
          const { cookies } = await cdp.send("Storage.getCookies", {});
          const jar = cookiesFor(pdfUrl, cookies || []);
          const cookieHeader = jar.map((c) => `${c.name}=${c.value}`).join("; ");
          log("cookie fetch", pdfUrl, "cookies", jar.length);
          const r = await fetch(pdfUrl, {
            headers: { "User-Agent": UA, Accept: "application/pdf,*/*", ...(cookieHeader ? { Cookie: cookieHeader } : {}), Referer: landing },
            redirect: "follow",
          });
          const ct = (r.headers.get("content-type") || "").toLowerCase();
          const body = Buffer.from(await r.arrayBuffer());
          if (body.slice(0, 4).toString() === "%PDF" || ct.includes("pdf")) { buf = body; how = "browser-cookie"; }
          else rec.lastStatus = r.status;
        }

        if (downloadedFile) {
          await acceptDownloadedFile(rec, downloadedFile, title, d, outDir, isArxiv);
        } else if (buf !== null) {
          // 文件名：标题不可靠（挑战页会叫“请稍候…”）——遇到挑战标题就用 DOI；
          // 再拼 8 位内容标签，避免两篇落成同名文件互相覆盖（实际踩过：PNAS/NEJM 同一 sha256）。
          const crypto = await import("node:crypto");
          const CHALLENGE_TITLE = /^(请稍候|just a moment|attention required|安全验证|访问验证|验证中)/i;
          const t0 = String(title || "").replace(/\s*[-|–]\s*.*$/, "").trim();
          const base = (!t0 || CHALLENGE_TITLE.test(t0)) ? d.replace(/[/:]/g, "_") : t0;
          const tag = crypto.createHash("sha1").update(d + "|" + pdfUrl).digest("hex").slice(0, 8);
          const fn = `${safeName(base) || d.replace(/[/:]/g, "_")}__${tag}.pdf`;
          const p = join(outDir, fn);
          writeFileSync(p, buf);
          // 标题也要洗：挑战页标题（“请稍候…”）不能当文献标题交给引擎（会变成 slug/目录名）。
          const cleanTitle = (!t0 || CHALLENGE_TITLE.test(t0)) ? null : t0;
          rec.ok = true; rec.file = p; rec.title = cleanTitle; rec.bytes = buf.length;
          rec.source = isArxiv ? "arxiv-browser" : "browser"; rec.via = how;
        } else {
          rec.error = `取 PDF 失败：HTTP ${rec.lastStatus || "?"}（页面内取 + 带 cookie 的 curl 都被拒：可能需要订阅/登录）` + sciLoginHint;
          if (sciLoginHint) rec.needs_human = true;
        }
      }
    } catch (e) {
      rec.error = String((e && e.message) || e);
    }
    results.push(rec);
    if (targetId) { try { await cdp.send("Target.closeTarget", { targetId }); } catch {} }
    console.log(JSON.stringify(rec));
    if (resultsPath) {
      try {
        mkdirSync(dirname(resultsPath), { recursive: true });
        appendFileSync(resultsPath, JSON.stringify(rec) + "\n", "utf8");
      } catch (e) { log("append results failed", e.message); }
    }
  }

  // 收尾：把本次残留的空白标签关掉（--keep-open 也关，只留用户自己的页面）。
  try {
    const tg = await cdp.send("Target.getTargets");
    for (const t of (tg.targetInfos || [])) {
      if (t.type !== "page") continue;
      const u = String(t.url || "");
      if (u === "about:blank" || u === "edge://newtab/" || u === "chrome://newtab/") {
        try { await cdp.send("Target.closeTarget", { targetId: t.targetId }); } catch {}
      }
    }
  } catch (e) { log("cleanup blank tabs failed", e.message); }

  // 先让浏览器自己退（Browser.close），再兜底 kill：否则 Edge 的子进程会残留，
  // 堆到几十个 renderer 把机器拖慢（实测跑完测试后残留 50 个进程）。
  if (launch && !keepOpen) { try { await cdp.send("Browser.close", {}); } catch (e) { /* 已退出 */ } }
  cdp.close();
  const ok = results.filter((r) => r.ok).length;
  console.error(`[doi_pdf_browser] ${ok}/${results.length} 下载成功（profile: ${profile}）`);
  return ok === results.length ? 0 : 2;
}

main().then((code) => { if (!keepOpen) { try { launch.kill(); } catch {} } process.exit(code); })
  .catch((e) => { console.error("[doi_pdf_browser] 失败:", e && e.message); if (!keepOpen) { try { launch.kill(); } catch {} } process.exit(1); });
