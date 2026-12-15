/**
 * download_events.mjs —— 浏览器下载的**事件驱动**捕获（CDP Browser.downloadWillBegin / downloadProgress）
 *
 * 为什么不用轮询目录：
 *   · Chrome 下载中写的是 `*.crdownload`，完成后才改名成 `*.pdf`；轮询"新文件 + 大小稳定"
 *     会在大文件（实测 1.78 MB 的 AM PDF 下了 30 s）上错过窗口，把"已下好"误判成 403；
 *   · 事件里有 guid / suggestedFilename / 进度与状态，能准确知道"这次下载何时开始、是否完成"。
 *
 * 用法（browser 下载器里）：
 *   const tracker = createDownloadTracker(outDir);
 *   cdp.on((msg) => tracker.handle(msg.method, msg.params));
 *   ... 触发下载后 ...
 *   const item = tracker.completedSince(doiStartedAt);       // 事件层：这次 DOI 的下载完成了吗
 *   const file = await resolveDownloadedFile(outDir, before, item);   // 落地层：真实文件名（含重名）
 */
import { existsSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

export const DOWNLOAD_EVENT_NAMES = ["Browser.downloadWillBegin", "Browser.downloadProgress"];

/**
 * 下载事件表：只做记账，不碰 IO，便于单测。
 * @param {string} outDir 浏览器 downloadPath（用于把 suggestedFilename 拼成候选路径）
 */
export function createDownloadTracker(outDir = "") {
  const items = [];
  const find = (guid) => items.find((x) => x.guid === guid);

  return {
    /**
     * @param {string} method CDP 方法名
     * @param {object} params 事件参数
     * @param {number} now 毫秒时间戳（可注入，测试用）
     */
    handle(method, params, now = Date.now()) {
      const p = params || {};
      if (!p.guid) return null;
      if (method === "Browser.downloadWillBegin") {
        const item = {
          guid: p.guid,
          url: p.url || "",
          suggested: p.suggestedFilename || "",
          file: p.suggestedFilename && outDir ? join(outDir, p.suggestedFilename) : "",
          state: "started",
          received: 0,
          total: 0,
          at: now,
          updatedAt: now,
        };
        items.push(item);
        return item;
      }
      if (method === "Browser.downloadProgress") {
        let item = find(p.guid);
        if (!item) {
          item = { guid: p.guid, url: "", suggested: "", file: "", state: "started",
                   received: 0, total: 0, at: now, updatedAt: now };
          items.push(item);
        }
        item.state = p.state || item.state;
        item.received = Number(p.receivedBytes) || 0;
        item.total = Number(p.totalBytes) || 0;
        item.updatedAt = now;
        return item;
      }
      return null;
    },

    /** 这个时间点之后完成的第一条下载（事件驱动的主判据）。 */
    completedSince(sinceMs) {
      return items
        .filter((x) => x.at >= sinceMs && x.state === "completed")
        .sort((a, b) => a.at - b.at)[0] || null;
    },

    activeSince(sinceMs) {
      return items.find((x) => x.at >= sinceMs && x.state !== "completed" && x.state !== "canceled") || null;
    },

    canceledSince(sinceMs) {
      return items.find((x) => x.at >= sinceMs && x.state === "canceled") || null;
    },

    counts() {
      return { total: items.length, completed: items.filter((x) => x.state === "completed").length };
    },

    all() {
      return items.slice();
    },
  };
}

/**
 * 完成事件落地后解析真实文件：处理 Chrome 的 "name (1).pdf" 重名与 .crdownload→.pdf 改名滞后。
 * @param {string} outDir
 * @param {Set<string>} before 本 DOI 开始前的目录快照（只认新增文件）
 * @param {object|null} item completedSince() 返回的事件条目（优先用它给的 suggestedFilename）
 */
export async function resolveDownloadedFile(outDir, before, item = null, opts = {}) {
  const timeoutMs = opts.timeoutMs || 8000;
  const sleep = opts.sleep || ((ms) => new Promise((r) => setTimeout(r, ms)));
  const t0 = Date.now();

  const pick = () => {
    const cands = [];
    if (item && item.file && existsSync(item.file)) cands.push(item.file);
    let names = [];
    try { names = readdirSync(outDir); } catch { return null; }
    for (const n of names) {
      if (before && before.has(n)) continue;
      if (/\.crdownload$/i.test(n)) continue;
      cands.push(join(outDir, n));
    }
    for (const p of cands) {
      try {
        const st = statSync(p);
        if (st.isFile() && st.size > 10240) return p;
      } catch { /* 文件还在改名/被占用 */ }
    }
    return null;
  };

  for (;;) {
    const hit = pick();
    if (hit) return hit;
    if (Date.now() - t0 > timeoutMs) return null;
    await sleep(400);
  }
}
