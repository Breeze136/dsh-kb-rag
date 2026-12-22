"""静态一致性：语法、同哈希、JSON、提示镜像、manifest 与引擎命令表对齐。

这些是"发布前必然要过"的硬门槛，也是最便宜的保底：任何一处不一致都说明仓库处于半改状态。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import ENGINE, load_engine                                # noqa: E402

SUITE = {"id": "static", "title": "静态一致性（语法/哈希/JSON/镜像/manifest）", "tags": ["fast"]}


def _node_check(path: Path):
    p = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.returncode, (p.stderr or p.stdout).strip()[:200]


def run(ctx):
    # —— Python 语法 ——
    for rel in ("kb_engine.py", "npm-package/kb_engine.py", "mcp-server/server.py"):
        f = REPO / rel
        p = subprocess.run([sys.executable, "-m", "py_compile", str(f)], capture_output=True, text=True)
        ctx.check("py_compile %s" % rel, p.returncode == 0, (p.stderr or "")[:200])

    # —— 双份引擎同哈希（前置检查已查一遍，这里作为用例留痕）——
    a = (REPO / "kb_engine.py").read_bytes()
    b = (REPO / "npm-package" / "kb_engine.py").read_bytes()
    ctx.check("kb_engine.py 与 npm 副本逐字节一致", a == b)

    # —— PowerShell 脚本必须带 UTF-8 BOM ——
    # Windows PowerShell 5.1 读"无 BOM 的 UTF-8"会按 ANSI(GBK) 解码；中文注释里的字节拼出引号
    # 时整份脚本直接 ParseException，一键安装双击即失效。2026-11-17 真机踩到一次（编辑工具
    # 重写文件把 BOM 丢了，脚本从"能跑"变成"第 129 行开始报意外的标记"）。
    for rel in ("scripts/install.ps1", "scripts/install-codex.ps1"):
        f = REPO / rel
        if not f.is_file():
            continue
        has_bom = f.read_bytes().startswith(b"\xef\xbb\xbf")
        ctx.check("PowerShell 脚本带 UTF-8 BOM %s" % rel, has_bom,
                  "" if has_bom else "缺 BOM：PS 5.1 按 GBK 解码，中文注释可能让整份脚本解析失败")

    # —— MCP server 必须保留"插件自带 mcp 运行时"引导 ——
    # 宿主 python 装的是 mcp 2.x 时（FastMCP 改名 MCPServer），这是 server 能起来的唯一出路：
    # 安装器把 mcp<2 装进 <plugin>/mcp1，server.py 启动时优先加载它。丢了这段 = 那类机器上直接崩。
    srv = (REPO / "mcp-server" / "server.py").read_text(encoding="utf-8")
    ctx.check("server.py 保留 mcp1/ 自带运行时引导", "_VENDOR" in srv and '"mcp1"' in srv,
              "缺引导：宿主 python 是 mcp 2.x 的机器上 MCP server 会 ModuleNotFoundError")

    # —— JS 语法 ——
    for rel in ("npm-package/lib/index.js", "npm-package/lib/guidance.js", "npm-package/lib/client.js",
                "tools/sync-host-guidance.mjs"):
        rc, err = _node_check(REPO / rel)
        ctx.check("node --check %s" % rel, rc == 0, err)

    # —— host.js / 动态客户端半边：宿主按"函数体"加载，用 new Function 验 ——
    js = ("const fs=require('fs');"
          "for (const f of ['plugin/client.js']) {"
          " new Function(fs.readFileSync(f,'utf8')); console.log('ok '+f); }")
    p = subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=str(REPO))
    ctx.check("动态 client.js 作为函数体可解析", p.returncode == 0, (p.stderr or "")[:200])

    # —— JSON ——
    for rel in ("npm-package/package.json", "plugin/kbrag.plugin.json"):
        try:
            json.loads((REPO / rel).read_text(encoding="utf-8"))
            ctx.check("JSON 可解析 %s" % rel, True)
        except Exception as e:                                    # noqa: BLE001
            ctx.check("JSON 可解析 %s" % rel, False, str(e)[:160])

    # —— DSH 兼容声明：必须覆盖运行中的 0.3.0-rc.2，且带 engines.dsh（DSH 优先读它）——
    for rel in ("package.json", "npm-package/package.json"):
        try:
            meta = json.loads((REPO / rel).read_text(encoding="utf-8"))
            engine_range = str(((meta.get("engines") or {}).get("dsh") or ""))
            tools_range = str(((meta.get("peerDependencies") or {}).get("@deepseek-ai/dsh-tools") or ""))
            covers_03 = engine_range and "0.4.0" in engine_range and tools_range and "0.4.0" in tools_range
            ctx.check("DSH 兼容声明覆盖 0.3.x（%s）" % rel, bool(covers_03),
                      "engines.dsh=%r / dsh-tools=%r" % (engine_range, tools_range))
        except Exception as e:                                    # noqa: BLE001
            ctx.check("DSH 兼容声明覆盖 0.3.x（%s）" % rel, False, str(e)[:160])

    # —— manifest 的 engine.commands 必须都在引擎的命令表里 ——
    eng = load_engine("kbe_static")
    manifest = json.loads((REPO / "plugin/kbrag.plugin.json").read_text(encoding="utf-8"))
    cmds = (manifest.get("engine") or {}).get("commands") or []
    src = ENGINE.read_text(encoding="utf-8")
    registered = set(re.findall(r'"(\w+)": cmd_\w+', src))
    # serve 不在 handler 表里，由 main() 的 `if command == "serve"` 分支处理
    if 'command == "serve"' in src:
        registered.add("serve")
    missing = [c for c in cmds if c not in registered]
    ctx.check("manifest 的 engine.commands 都在引擎命令表里", not missing,
              "缺登记：%s（引擎有：%s）" % (missing, sorted(registered)))
    ctx.check("引擎命令表里的命令也都在 manifest 里（双向一致）",
              not [c for c in registered if c not in cmds],
              "manifest 未列：%s" % sorted(c for c in registered if c not in cmds))

    # —— 工具清单与注册数 ——
    tools = manifest.get("tools") or []
    ctx.check("manifest 列出 15 个工具", len(tools) == 15, len(tools))
    idx = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    reg = re.findall(r'reg\(tool\(\{\s*\n\s*name: "(\w+)"', idx)
    ctx.check("lib/index.js 注册的工具与 manifest 一致", sorted(reg) == sorted(tools),
              "注册 %s" % sorted(reg))

    # —— skill 真源一致性：docs/skills/*.md 是唯一真源，agents/<host>/plugin/skills/ 是物化 ——
    # 以前全靠手 cp（3 个 skill × 3 宿主 + 4 处 DSH 副本），改一处忘一处不同宿主就会看到不同规则。
    # --repo-only：不依赖本机 ~/.dsh，只校仓库内副本；作用域（hosts:/dsh:）由脚本读 front-matter。
    _skills_sync = subprocess.run(
        ["node", str(REPO / "tools" / "sync-skills.mjs"), "--check", "--repo-only"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(REPO))
    ctx.check("skill 副本与 docs/skills 真源一致（含 hosts:none 的多余副本清理）",
              _skills_sync.returncode == 0,
              ((_skills_sync.stderr or "") + (_skills_sync.stdout or ""))[:400])

    # —— 多工作区隔离：守护进程按工作区根分桶 + 读类命令不排长队列 ——
    # 背景（2026-12-07 实测）：子代理建在仓库里、主会话建在父目录 workspace/，两边交替调用时
    # 旧实现「root 一变就 terminate 旧 daemon」→ 每次重建、打断在跑的 ingest，且两边读写
    # 不同的 .kb（仓库 6 篇 vs Desktop\workspace\.kb 483 篇），表现为「入库说新增 2、stats 还是 6」。
    ctx.check("守护进程按工作区根分桶（daemons Map，不再单例变量）",
              "const daemons = new Map()" in idx and "daemonFor(" in idx, "缺 daemons Map / daemonFor")
    ctx.check("切换工作区不再 terminate 旧守护进程（会打断在跑的 ingest）",
              "daemon.root !== root" not in idx, "仍有「root 变化即杀进程」逻辑")
    ctx.check("kb_stats/state 在引擎忙时改走一次性子进程（不排 30 min 队列）",
              'FAST_ONESHOT = new Set(["stats", "state"])' in idx and "async function runOnce(" in idx,
              "缺 FAST_ONESHOT / runOnce")
    ctx.check("一次性调用用 argv 传 JSON（不依赖 stdin 管道）",
              "ENGINE_PATH, command, JSON.stringify(" in idx, "未用 argv JSON")
    ctx.check("引擎 main() 支持 argv JSON（一次性调用的前提）",
              'argv_req.strip().startswith("{")' in src, "引擎 main() 不认 argv JSON")
    # 两个分发表：serve（常驻循环，含 .get(req.get("command"))）与 main（一次性，含 .get(command)）。
    # 允许的差异只有两个：`answer`（插件从不把它当命令发，它是 search/rag 的一个参数）
    # 与 `models_download`（main 里在分发表之前单独用 argv 处理）。
    # 这条守卫来自真实事故：给 serve 表加 meta_fix/classify 时把 verify/figures 挤掉了，
    # 结果 kb_verify 一直报 "unknown command: verify"，而 25 个套件里只有 quote 套件碰到它。
    _dicts = re.findall(r'handler = \{"ingest": cmd_ingest.*?\.get\(', src, re.S)
    _sets = [set(re.findall(r'"(\w+)": cmd_\w+', d)) for d in _dicts if len(d) > 200]
    _serve, _main = (_sets[0], _sets[1]) if len(_sets) >= 2 else (set(), set())
    ctx.check("两个命令分发表（serve 循环 / 一次性调用）命令集一致（仅允 answer / models_download）",
              _serve == (_main - {"answer", "models_download"}),
              "差异：%s" % sorted(_serve ^ (_main - {"answer", "models_download"})))

    ctx.check("kb_stats 渲染层能区分「源文件搬走」与「解析误判」（不再一味推全量重灌）",
              "源文件已不在记录路径" in idx and "missing_files" in idx,
              "缺 missing_files / 新文案")

    # 浏览器通道起不来时，DSH 卡片必须在**第一屏**给结论（不是埋在 note 末尾）。
    # 这条守的是 2026-12-10 的真实误导：队列里 9 条 failed 都写着"去浏览器窗口点一次"，
    # 而那台机器上通道根本没起来、没有窗口可点。
    ctx.check("kb_fetch 卡片把「浏览器通道未启动」放到第一屏（带可执行 hint）",
              "浏览器通道未启动" in idx and "browser_channel" in idx
              and "user_action_required" in idx,
              "缺 browser_channel ⚠ 分支")
    ctx.check("引擎在 kb_fetch 响应里给出结构化的 browser_channel",
              '"browser_channel": browser_meta' in src and 'browser_meta = {"state"' in src,
              "引擎未回传 browser_channel")

    # 队列里的历史条目还留着"去浏览器窗口点一次"的文案；通道起不来时必须就地纠偏。
    ctx.check("kb_queue status 也提示「这些条目的点窗口不成立」",
              "_browser_channel_unavailable(len(human))" in src and "在本机不成立" in src,
              "队列状态缺 browser_channel 提示")

    ctx.check("kb_stats 回显共享数据根解析出的库根（能看出读写的是哪个库）",
              '"库根："' in idx and '"kb_root": str(Path(resolve_kb_root(req.get("kb_root"))' in src,
              "缺 kb_root 回显")

    # —— 引擎版本/解析器版本 ——
    ctx.check("引擎 VERSION 与 package.json 同步（3.8.0）", eng.VERSION == "3.8.0", eng.VERSION)
    ctx.check("PARSER_REV 已提升到 5（References 判定改动）", eng.PARSER_REV == 5, eng.PARSER_REV)
    ctx.check("CHUNK_AFFECTING_REVS 含 5", 5 in eng.CHUNK_AFFECTING_REVS,
              sorted(eng.CHUNK_AFFECTING_REVS))

    # —— 两半边逻辑漂移：可选服务不得用属性访问 ——
    # 背景：1.6.7 的 npm 半边把 `ctx.get('commands')` 写成了 `ctx.commands`，而该名字没在
    # inject 里声明。Cordis 的 Guard 对未声明服务的**属性访问**直接抛错，于是整个插件树加载
    # 失败、profile 起不来（`cannot get property "commands" without inject`）。动态半边写对了，
    # 静态半边没有 —— 两份实现是手工并行维护的（没有生成脚本），所以会悄悄漂移。
    # 判据：每个半边的 `ctx.<name>` 属性访问，必须能用「本文件自己声明的 inject」或
    #       「plugin/host.js 也这么用（它在沙箱 Guard 下真跑过，用错会立刻抛）」解释。
    # 注意必须先剥注释：注释里写的 `ctx.commands` 和 `inject: ['commands']` 会把判据带偏。
    def _strip_js_comments(text):
        text = re.sub(r"/\*[\s\S]*?\*/", " ", text)
        return re.sub(r"(^|[^:])//[^\n]*", r"\1 ", text, flags=re.M)

    def _prop_names(text):
        return set(re.findall(r"\bctx\.([A-Za-z_$][\w$]*)", _strip_js_comments(text)))

    def _inject_names(text):
        out = set()
        for m in re.finditer(r"inject\s*[:=]\s*\[([^\]]*)\]", _strip_js_comments(text)):
            out |= set(re.findall(r"['\"]([^'\"]+)['\"]", m.group(1)))
        return out

    # 动态半边已退役（2026-12-06）：属性对照以 npm 包实现为唯一源，
    # 其它半边只要不引入它没有的新 ctx 属性即可。
    host_props = _prop_names((REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8"))
    for rel in ("npm-package/lib/index.js", "plugin/client.js", "npm-package/lib/client.js"):
        text = (REPO / rel).read_text(encoding="utf-8")
        unexplained = sorted(n for n in _prop_names(text)
                             if n not in _inject_names(text) and n not in host_props)
        ctx.check("%s 没有未声明 inject 的 ctx 属性访问（与 host.js 无漂移）" % rel,
                  not unexplained, "、".join(unexplained))

    # —— 部署指示必须带上 Node 下载器 ——
    # 引擎的 _node_doi_pdf_script() 只在**引擎所在目录**旁找 scripts/doi_pdf.mjs（其次 tools/、同级），
    # 而手工部署路线只把 kb_engine.py 放进工作区。漏了下载器**不会报错**，只会静默退化成内置的
    # Python 兜底：裸 arXiv ID 直接失败、文件名丢标题、候选源与反爬处理都变弱。
    # 所以「放引擎」这一步必须同时交代它 —— 这条断言就是替用户盯着这件事。
    qs = (REPO / "QUICKSTART.md").read_text(encoding="utf-8")
    step = next((l for l in qs.splitlines() if "放引擎" in l), "")
    ctx.check("QUICKSTART 的「放引擎」步骤同时交代了 doi_pdf.mjs（否则下载器静默失效）",
              "doi_pdf" in step, step[:140] or "没找到「放引擎」这一步")

    # —— 隐私约定（AGENTS.md）：tracked 文件里不得出现本机路径 ——
    tracked = subprocess.run(["git", "-C", str(REPO), "ls-files"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout.split()
    generated_tracked = [
        rel for rel in tracked
        if rel == "npm-package/kb_engine.py"
        or rel in ("npm-package/requirements.txt", "npm-package/requirements-paper.txt",
                   "npm-package/install.cmd", "npm-package/install-codex.cmd")
        or (rel.startswith("npm-package/scripts/") and rel != "npm-package/scripts/sync-agents.mjs")
        or rel.startswith("npm-package/agents/") or rel.startswith("npm-package/mcp-server/")
    ]
    ctx.check("npm 包生成物不再 tracked（只留真源，prepack/测试前置生成）",
              not generated_tracked, "；".join(generated_tracked[:6]))
    bad = []
    pat = re.compile(r"C:\\+Users\\+[A-Za-z0-9_.\-]+|/home/[A-Za-z0-9_.\-]+|/Users/[A-Za-z0-9_.\-]+")
    for rel in tracked:
        f = REPO / rel
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        m = pat.search(text)
        if m:
            bad.append("%s: %s" % (rel, m.group(0)))
    ctx.check("tracked 文件里没有本机绝对路径", not bad, "；".join(bad[:5]))

    # —— 版本字段一致性（#63/64）——
    # 四处清单各写一份 version，靠人同步必然漂移（历史上就漂过）：npm 包、DSH 插件、
    # Codex 插件清单、Claude 插件清单；再加 server.py 的常量兜底，五处必须同一个号。
    versions = {}
    # 动态半边已退役（2026-12-06）：plugin/kbrag.plugin.json 的版本是 0.0.0-retired，
    # 不参与版本一致性比较；现行实现只在 npm 包与两个宿主清单里。
    for rel in ("npm-package/package.json",
                "agents/codex/plugin/.codex-plugin/plugin.json",
                "agents/claude-code/plugin/.claude-plugin/plugin.json"):
        try:
            versions[rel] = json.loads((REPO / rel).read_text(encoding="utf-8")).get("version")
        except Exception as e:                                     # noqa: BLE001
            versions[rel] = "读取失败: %s" % e
    uniq = {v for v in versions.values()}
    ctx.check("四处版本清单一致（npm 包 / DSH 插件 / Codex / Claude）",
              len(uniq) == 1 and all(isinstance(v, str) and re.match(r"^\d+\.\d+\.\d+$", v or "")
                                     for v in uniq),
              versions)
    srv_src = (REPO / "mcp-server" / "server.py").read_text(encoding="utf-8")
    m = re.search(r'def _package_version\(fallback="([\d.]+)"', srv_src)
    same = bool(m) and list(uniq)[0] == m.group(1) if len(uniq) == 1 else False
    ctx.check("server.py 的版本兜底与清单同号", same, m.group(1) if m else "未找到 fallback")

    # —— 用户可见版本口径（发布前评审补的守卫）——
    # npm 首页就是包内 README；上一轮漏改导致"npm 页面教人装一个从未发布的版本"。
    pkg_ver = versions.get("npm-package/package.json")
    readme_path = REPO / "npm-package" / "README.md"
    readme = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else ""
    head = "\n".join(readme.splitlines()[:40])
    ctx.check("npm 首页 README 首屏版本 == package.json 版本",
              bool(pkg_ver) and pkg_ver in head and "Latest version" in head,
              head.splitlines()[0][:100] if head else "README 缺失")
    bad_installs = [v for v in re.findall(r"dsh-kb-rag@(\d+\.\d+\.\d+)", readme) if v != pkg_ver]
    ctx.check("npm 首页安装命令只钉当前版本（不得出现 @旧版本）", not bad_installs, bad_installs)
    m_tools = re.search(r"## Tools \((\d+)\)", readme)
    ctx.check("npm 首页工具表标题与实际工具数一致（15）",
              bool(m_tools) and m_tools.group(1) == "15", m_tools.group(1) if m_tools else "未找到## Tools")
    ctx.check("npm 首页工具表含 kb_queue（15 个工具一个不能少）", "`kb_queue`" in readme, "")

    # —— 随包发布的文档脱敏（发布前评审补的守卫）——
    # 公共发版规则：示例统一石墨烯题材，不出现维护者研究领域/真实论文/个人路径/设备型号。
    # 具体姓名/研究领域词不写进公共测试；这里保留可复用的结构化隐私/真实文献模式。
    # 需要额外拦截私有词时，可在本地/CI 用 KB_RELEASE_FORBIDDEN="词1|词2" 注入（不提交）。
    # 只扫"发布内容里的文本文件"（.md/.json/.yml），引擎 taxonomy 的通用材料关键词不算范例。
    FORBIDDEN = (
        r"C:\\+Users\\+[A-Za-z0-9_.\-]+",
        r"/home/[A-Za-z0-9_.\-]+",
        r"/Users/[A-Za-z0-9_.\-]+",
        r"\bRTX\s*\d{4}\b",
        r"\b[A-Za-z]:[\\/](?:papers|pdfs|Documents)\b",
        r"10\.(?!5555/|0000/|48550/arxiv\.)\d{4,9}/"
        r"(?![A-Za-z0-9._;()/:-]*[xX]{3,})[A-Za-z0-9][A-Za-z0-9._;()/:-]*",
        r"zotero://open-pdf/library/items/(?!EXAMPLEKEY)[A-Za-z0-9]{4,}",
    )
    extra_forbidden = tuple(s.strip() for s in
                            (os.environ.get("KB_RELEASE_FORBIDDEN") or "").split("|")
                            if s.strip())
    hits = []
    for f in (REPO / "npm-package").rglob("*"):
        if not f.is_file() or f.suffix.lower() not in (".md", ".json", ".yml", ".yaml"):
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pat in FORBIDDEN:
            m = re.search(pat, text, re.I)
            if m:
                hits.append("%s: %s" % (f.relative_to(REPO / "npm-package"), m.group(0)))
        for pat in extra_forbidden:
            if pat in text:
                hits.append("%s: %s" % (f.relative_to(REPO / "npm-package"), pat))
    ctx.check("npm 包内文档已脱敏（本机路径/设备型号/真实 DOI/Zotero key/私有词表）",
              not hits, hits[:6])
