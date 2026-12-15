#!/usr/bin/env node
/**
 * open_kb_profile.mjs —— 用 kb-rag 的**持久 profile**打开一个真实浏览器窗口（不是自动化）。
 *
 * 用途（人工兜底）：Cloudflare 的 Turnstile 用 CDP 合成点击过不了第二阶段；
 * 最可靠的路子是让用户在这个 profile 里亲手点一次、登录一次，之后 kb_fetch 的浏览器通道
 * 复用同一 profile（同一 IP + 同一 UA）就不再反复挑战。
 *
 * 用法:
 *   node open_kb_profile.mjs <DOI 或 URL> [更多 DOI...]
 *   node open_kb_profile.mjs --profile "D:\some\profile" 10.5555/12345678
 *   node open_kb_profile.mjs --browser "C:\...\msedge.exe" <DOI>
 *   node open_kb_profile.mjs            # 不带参数则打开 www.science.org（常用于登录/验证）
 *
 * 输出一行 JSON（宿主/agent 可以直接把命令转给用户）。
 */
import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const args = process.argv.slice(2);
let profile = process.env.KB_BROWSER_PROFILE || join(homedir(), ".kb-rag", "browser-profile");
let browserPath = process.env.KB_BROWSER_PATH || "";
const targets = [];

for (let i = 0; i < args.length; i++) {
  const a = args[i];
  if (a === "--profile") { profile = args[++i]; continue; }
  if (a === "--browser") { browserPath = args[++i]; continue; }
  if (a === "--help" || a === "-h") {
    console.log("用法: node open_kb_profile.mjs [--profile DIR] [--browser PATH] [DOI|URL ...]");
    process.exit(0);
  }
  targets.push(a);
}

const CANDIDATES = [
  browserPath,
  process.env.KB_BROWSER_PATH,
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe",
  "/usr/bin/google-chrome", "/usr/bin/chromium",
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].filter(Boolean);
const browser = CANDIDATES.find((p) => existsSync(p));
if (!browser) {
  console.error("找不到 Edge/Chrome；用 --browser 显式指定可执行文件路径");
  process.exit(1);
}

const urls = targets.length
  ? targets.map((t) => (/^https?:\/\//i.test(t) ? t
      : "https://doi.org/" + encodeURIComponent(t.replace(/^doi:/i, "").trim())))
  : ["https://www.science.org"];

const child = spawn(browser, [
  "--user-data-dir=" + profile,
  "--no-first-run",
  "--no-default-browser-check",
  ...urls,
], { detached: true, stdio: "ignore" });
child.unref();

console.log(JSON.stringify({
  ok: true,
  browser,
  profile,
  urls,
  hint: "在这个窗口里手动完成验证/登录，然后用窗口右上角 X 正常关闭（让 cookie 落盘）；"
      + "之后 kb_fetch(retry_skipped=true) 会复用同一个 profile。",
}));
