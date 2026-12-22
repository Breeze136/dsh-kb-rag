#!/usr/bin/env node
// dsh-kb-rag — one-click installer entry (npm bin: dsh-kb-rag-install).
// Dispatches to scripts/install.sh (macOS/Linux) or scripts/install.ps1 (Windows).
// Users always pass bash-style flags (--profile / --mirror / --dry-run ...);
// on Windows they are translated to the PowerShell style automatically.
//
// 真·一键行为：
//  - 默认注入 --models（预下载模型；直连失败自动切 hf-mirror.com 镜像重试），
//    传 --no-models 可跳过（只装依赖与插件，首次检索时再下载）；
//  - 默认注入 --yes（不卡交互：缺 pnpm 直接自动装）。
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);

// 与 scripts/install.ps1 的参数面一一对应（1.7.0 起新增 venv 相关四项；1.7.0 补 --force-skills；
// kb-paper 移植补 --with-paper）。
// 带值的选项（--profile / --venv-dir / --requirements）只映射选项名，值原样透传。
const WIN_MAP = {
  "--profile": "-Profile",
  "--mirror": "-Mirror",
  "--models": "-Models",
  "--with-paper": "-WithPaper",
  "--with-docx": "-WithDocx",        // 旧别名：PS 侧统一并入 -WithPaper（PyYAML + python-docx）
  "--dry-run": "-DryRun",
  "--skip-pip": "-SkipPip",
  "--skip-node": "-SkipNode",
  "--skip-dsh": "-SkipDsh",
  "--no-models": "-NoModels",
  "--force-skills": "-ForceSkills",
  "--venv": "-Venv",
  "--no-venv": "-NoVenv",
  "--venv-dir": "-VenvDir",
  "--requirements": "-Requirements",
  "--yes": "-Yes",
  "-y": "-Yes",
};

// 用户显式传参优先；否则按"真一键"缺省补齐
const USAGE = `dsh-kb-rag-install — DSH 插件一键安装（转发到 scripts/install.ps1 | install.sh）

用法：
  npx dsh-kb-rag-install [--profile <名字>] [--mirror <pip 源>] [--dry-run]
                         [--no-models] [--with-paper] [--skip-pip] [--skip-node] [--skip-dsh]
                         [--venv-dir <目录>] [--no-venv] [--requirements <文件>] [--force-skills]

缺省行为：默认预下载模型（等价于 --models）且免交互（等价于 --yes）；
  依赖装进 <DSH_HOME>/kb-rag/venv（不在系统 Python 里装），解释器写进 <DSH_HOME>/kb-rag/python.txt。
  高级选项 --no-models 跳过下载和检索验收，首次入库前请在 DSH 输入 /kb setup。
  只预览不写入：--dry-run。
  换 venv 目录：--venv-dir D:\\kbpy；坚持装进系统 Python：--no-venv。
  技能默认保留 <DSH_HOME>/skills 里本地改过的同名文件；想覆盖：--force-skills。

其它入口：Codex 插件用 npx dsh-kb-rag install --agent codex（见 npx dsh-kb-rag --help）。`;

// 本包的 bin 只装 DSH 插件，不认宿主的 --help；直接转发会让 PowerShell 报参数错误（且 exit 1）。
if (args.includes("--help") || args.includes("-h") || args.includes("-Help")) {
  console.log(USAGE);
  process.exit(0);
}
if (args.includes("--version") || args.includes("-V")) {
  const pkg = JSON.parse(readFileSync(new URL("./package.json", import.meta.url), "utf8"));
  console.log(pkg.version);
  process.exit(0);
}
const RESTART_NOTICE = `
── 装完了，还差一步（不做会以为没装上）──────────────────────────────
插件工具在**会话创建时**注入，客户端卡片（含模型下载进度）在**宿主启动时**注入。
所以必须：完全退出 DSH → 重新启动 → 新建会话。

首次检索会先下载本地模型：嵌入 95MB + 精排 1.1GB。
实时进度看会话头部「后台任务」面板，或在新会话里执行 /kb status。
（不重启的话，工具和进度卡片都不会出现，第一次检索会像"没反应"。）
─────────────────────────────────────────────────────────────`;

const wantsNoModels = args.includes("--no-models") || args.includes("-NoModels");
const wantsYes = args.includes("--yes") || args.includes("-y") || args.includes("-Yes");
const finalArgs = [...args];
if (!wantsNoModels && !finalArgs.includes("--models")) finalArgs.push("--models");
if (!wantsYes) finalArgs.push("--yes");

if (process.platform === "win32") {
  const psArgs = finalArgs.map((a) => WIN_MAP[a] || a);
  const r = spawnSync(
    "powershell",
    ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", join(here, "scripts", "install.ps1"), ...psArgs],
    { stdio: "inherit", shell: false },
  );
  if (r.status === 0) console.log(RESTART_NOTICE);
  process.exit(r.status == null ? 1 : r.status);
} else {
  const r = spawnSync("bash", [join(here, "scripts", "install.sh"), ...finalArgs], { stdio: "inherit", shell: false });
  if (r.status === 0) console.log(RESTART_NOTICE);
  process.exit(r.status == null ? 1 : r.status);
}
