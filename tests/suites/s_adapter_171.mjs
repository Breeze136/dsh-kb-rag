// npm 适配器（Codex / Claude Code）的 mcp<2 vendoring 回归。
// 用两个假 mcp 包测试 probeMcp 的判定，不依赖本机装的是 mcp 1.x 还是 2.x。
import path from "node:path";
import fs from "node:fs";
import os from "node:os";
import { pathToFileURL } from "node:url";
import { REPO, makeReporter } from "./_nodehelper.mjs";

const rep = makeReporter();
const mod = await import(pathToFileURL(path.join(REPO, "agents", "lib", "adapter.mjs")).href);
const python = process.env.KB_TEST_PYTHON || process.env.PYTHON || "python";
const ctx = { python: { executable: python }, ui: null };
const root = fs.mkdtempSync(path.join(os.tmpdir(), "kbrag-adapter-171-"));

function write(rel, text) {
  const file = path.join(root, rel);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, text, "utf8");
}

try {
  write("good/mcp/__init__.py", "VERSION = '1.x-test'\n");
  write("good/mcp/server/__init__.py", "");
  write("good/mcp/server/fastmcp.py", "class FastMCP:\n    pass\n");
  write("bad/mcp/__init__.py", "VERSION = '2.x-test'\n");
  write("bad/mcp/server/__init__.py", "");

  const good = mod.probeMcp(ctx, { PYTHONPATH: path.join(root, "good") });
  rep.check("probeMcp：mcp 有 FastMCP（1.x 形态）→ compatible=true",
    good.installed === true && good.compatible === true, JSON.stringify(good));

  const bad = mod.probeMcp(ctx, { PYTHONPATH: path.join(root, "bad") });
  rep.check("probeMcp：mcp 存在但没有 FastMCP（2.x 形态）→ compatible=false",
    bad.installed === true && bad.compatible === false, JSON.stringify(bad));

  const old = process.env.PYTHONPATH;
  process.env.PYTHONPATH = "keep-me";
  const env = mod.mcpVendorEnv("/tmp/mcp1");
  const parts = String(env.PYTHONPATH).split(path.delimiter);
  rep.check("mcpVendorEnv：把 mcp1 放最前并保留原 PYTHONPATH",
    parts[0] === "/tmp/mcp1" && parts.includes("keep-me"), env.PYTHONPATH);
  if (old === undefined) delete process.env.PYTHONPATH;
  else process.env.PYTHONPATH = old;

  const src = rep.readText("agents/lib/adapter.mjs");
  rep.check("adapter.mjs：mcp<2 vendoring 关键分支存在（--target / mcp>=1.2.0,<2 / mcp1）",
    /--target/.test(src) && /"mcp>=1\.2\.0,<2"/.test(src) && /mcp1/.test(src) && /doctorMcpEnv/.test(src),
    "");
  rep.check("adapter.mjs：宿主 mcp 不兼容时不走 pip -r 降级（4a 分支）",
    /else if \(mcpInfo\.installed\)/.test(src) && /不降级宿主环境/.test(src), "");
} finally {
  fs.rmSync(root, { recursive: true, force: true });
}

rep.finish();
