"""仅 DSH 首装：离线契约（模型下载失败信封 / 安装器静态契约）。

这不是"跑一遍安装"——真下载 1.2 GB、真装 venv 都不在 fast suite 里做。这里锁的是
**首装链路上三条会静默失效的约定**，全部离线、不加载模型、不联网：

  A. 模型下载失败的用户可见信封（契约 §4「断网/坏 endpoint：确认错误文案给出镜像与
     KB_HF_MIRROR_FIRST=1」）
     · 下载器抛错时 `models_download` 必须 ok=false（不是"装上了一半却报成功"）；
     · 失败原因里必须同时给出 `KB_HF_MIRROR_FIRST=1` 与 `hf-mirror.com`——本机实测
       huggingface.co 直连 20 s 超时，用户照抄这两句就能自己救；
     · 直连探针判"不可达"时线路顺序必须是镜像优先（首装不再先撞 20 s 超时）。

  B. 安装器静态契约（`scripts/install.ps1` + `scripts/lib/kbrag-common.ps1` + `install.sh`）
     · 12 个 kb_* 工具的文案（1.7.0 前一直是 9，用户数工具数会对不上）；
     · `python.txt` / `<DSH_HOME>/kb-rag/venv` / DSH 运行时三条候选路径（契约 §3 的唯一事实源）；
     · 3 秒探针 + `KB_HF_MIRROR_FIRST` + `roles=embed+rerank`（漏 rerank = 首次 deep 检索再下 1.1 GB）。

  C. npm 发行包的"文件能不能到用户机器上"
     · `files[]` 必须含 `requirements.txt` 与 `scripts/lib`（漏了 npm 安装态直接 exit 1）；
     · `files[]` 里点名的东西必须真存在（npm pack 对不存在的条目只是静默跳过）；
     · `npm-package/` 里的生成物必须与仓库源逐字节一致（否则用户跑的是上一版安装器）。

判据都取自 `reports/round-1.9-contract.md`（12 工具、§3 的路径、§4 的镜像文案）与
`reports/round-1.9-agents.md` 的 P0 结论，**不是**把被测文件的内容读回来当期望。
"""
from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))

SUITE = {"id": "first_install", "title": "仅 DSH 首装：失败信封 / 安装器静态契约 / npm 发行面",
         "tags": ["fast"], "needs_models": False}

ENV_RESTORE = ("HF_HUB_CACHE", "HF_HOME", "HF_ENDPOINT", "KB_HF_MIRROR_FIRST", "KB_HF_PROBE",
               "KB_EMBED_MODEL", "KB_RERANK_MODEL", "HF_HUB_ETAG_TIMEOUT", "HF_HUB_DOWNLOAD_TIMEOUT")

_PATCH = ("_model_cache_state", "_model_repo_files", "_hf_direct_reachable")


def _save_env():
    return {k: os.environ.get(k) for k in ENV_RESTORE}


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


# ---------------------------------------------------------------- A. 失败信封

def _check_models_envelope(ctx, eng, tmp):
    saved_env = _save_env()
    orig = {n: getattr(eng, n) for n in _PATCH}
    hub_backup = sys.modules.get("huggingface_hub")
    cache_dir = tmp / "hf_first_install"
    progress_dir = tmp / "progress"
    progress_dir.mkdir(parents=True, exist_ok=True)
    kb_root = tmp / "kb_first_install"
    try:
        os.environ["HF_HUB_CACHE"] = str(cache_dir)
        os.environ.pop("HF_HOME", None)
        os.environ.pop("HF_ENDPOINT", None)
        os.environ.pop("KB_HF_MIRROR_FIRST", None)
        os.environ.pop("KB_HF_PROBE", None)

        # —— 输入侧（真实现）：空缓存 + 拿不到文件清单 + 下载器抛"连不上"——
        eng._model_cache_state = lambda name: {"installed": False}
        eng._model_repo_files = lambda name, mirror=None, timeout=None: None   # 6 s 上限内什么都拿不到
        eng._hf_direct_reachable = lambda timeout=None: False                  # 本机口径：直连不可达

        fake = types.ModuleType("huggingface_hub")

        def _boom(**kw):
            raise OSError("Max retries exceeded: huggingface.co timed out")

        fake.snapshot_download = _boom
        sys.modules["huggingface_hub"] = fake

        res = eng.cmd_models_download({"roles": ["embed"], "kb_root": str(kb_root),
                                       "progress_dir": str(progress_dir), "mirror": "auto"})
        one = (res.get("roles") or {}).get("embed") or {}
        err = str(one.get("error") or "")

        ctx.check("首装下载失败 → models_download 的 ok=false（不把半装当成功）", res.get("ok") is False,
                  res.get("ok"))
        ctx.check("失败信封点名角色且 status=error（宿主据此写「失败」而不是「收尾中」）",
                  one.get("role") == "embed" and one.get("status") == "error"
                  and one.get("ready") is False, one.get("status"))
        ctx.check("失败信封给出 KB_HF_MIRROR_FIRST=1（本机直连不通时的确定性开关）",
                  "KB_HF_MIRROR_FIRST=1" in err, err[:200])
        ctx.check("失败信封给出 hf-mirror.com（用户可换的 HF_ENDPOINT）",
                  "hf-mirror" in err, err[:200])
        ctx.check("直连不可达时线路顺序是镜像优先（首装不再先撞 20 s 超时）",
                  (res.get("attempts") or [])[:1] == ["cn"] and res.get("probe") == "direct-unreachable",
                  (res.get("attempts"), res.get("probe")))

        # 失败也必须把进度文件收尾成终态：否则宿主卡片永远停在"下载中"
        pfile = progress_dir / "models-embed.progress.json"
        fin = json.loads(pfile.read_text(encoding="utf-8")) if pfile.is_file() else {}
        ctx.check("失败后进度帧收尾为 error（宿主不会一直转圈）", fin.get("status") == "error",
                  fin.get("status"))
    finally:
        for n, fn in orig.items():
            setattr(eng, n, fn)
        if hub_backup is None:
            sys.modules.pop("huggingface_hub", None)
        else:
            sys.modules["huggingface_hub"] = hub_backup
        _restore_env(saved_env)


# ---------------------------------------------------------------- B. 安装器静态契约

def _text(rel):
    return (REPO / rel).read_text(encoding="utf-8-sig", errors="replace")


def _check_installer(ctx):
    ps1 = _text("scripts/install.ps1")
    codex_ps1 = _text("scripts/install-codex.ps1")
    sh = _text("scripts/install.sh")
    lib = _text("scripts/lib/kbrag-common.ps1")

    # 工具数口径（2026-12-10）：DSH 会话集 15（13 基础 + kb_queue + kb_scope + kb_library 里
    # 三个新增的净增数），MCP 结构集 14（13 + kb_library）。旧版两处都写 13，装完提示对不上。
    ok15 = "ExpectTools = 15" in ps1
    ctx.check("install.ps1 的 15 工具口径（$ExpectTools = 15）", ok15,
              "" if ok15 else "没找到 $ExpectTools = 15")
    ctx.check("install.ps1 的收尾文案引用 $ExpectTools（不是硬编码数字）",
              "个 kb_* 工具" in ps1 and "$ExpectTools 个 kb_* 工具" in ps1, "")
    ctx.check("install.sh 同样声明 EXPECT_TOOLS=15 且文案引用它",
              "EXPECT_TOOLS=15" in sh and "$EXPECT_TOOLS 个 kb_* 工具" in sh, "")
    ctx.check("install-codex.ps1 是 14（MCP 结构集 = 13 + kb_library）",
              "ExpectTools = 14" in codex_ps1, "")

    # —— 技能分发（2026-12-10）：新用户装完必须真的拿到 skill ——
    # 旧版：安装器 0 处提 skills，<DSH_HOME>/skills 是空的，catalog 里没有条目 →
    # "技能默认不调用"变成"根本没有可调用"。这里锁死三件事：包里有、安装器会写、索引随包。
    pkg = json.loads((REPO / "npm-package" / "package.json").read_text(encoding="utf-8"))
    ctx.check("npm 包 files[] 含 skills（否则用户机器上没有技能可装）",
              "skills" in (pkg.get("files") or []), pkg.get("files"))
    skill_dir = REPO / "npm-package" / "skills"
    skills = sorted(p.name for p in skill_dir.glob("*.md")) if skill_dir.is_dir() else []
    skill_dirs = sorted(p.name for p in skill_dir.iterdir()
                        if p.is_dir() and (p / "SKILL.md").is_file()) if skill_dir.is_dir() else []
    ctx.check("npm-package/skills 里 14 份单文件（13 技能 + 00-index 路由表）",
              len(skills) == 14 and "00-index.md" in skills, skills)
    ctx.check("npm-package/skills 里含目录型 kb-paper（SKILL.md + scripts/gate.py）",
              "kb-paper" in skill_dirs and (skill_dir / "kb-paper" / "scripts" / "gate.py").is_file(), skill_dirs)
    ctx.check("00-index 路由表含 kb-paper",
              "kb-paper" in (skill_dir / "00-index.md").read_text(encoding="utf-8", errors="replace"), "")
    ctx.check("install.ps1 会写 <DSH_HOME>\\skills（5.5/6 步骤，含目录型 skill）",
              "5.5/6 会话级技能" in ps1 and "$srcDirs" in ps1 and "SKILL.md" in ps1 and "ForceSkills" in ps1, "")
    ctx.check("install.sh 同样有技能步骤且支持目录型 skill",
              "5.5/6 会话级技能" in sh and "DSH_HOME_DIR" in sh and "FORCE_SKILLS" in sh and "_base=$(basename" in sh, "")

    # —— kb-paper 可选依赖（2026-12-10，移植自 kb-rag-code 交接）：默认不装、失败不影响 Ok/退出码 ——
    paper_path = REPO / "requirements-paper.txt"
    paper_txt = paper_path.read_text(encoding="utf-8", errors="replace") if paper_path.is_file() else ""
    ctx.check("requirements-paper.txt 存在且声明 PyYAML + python-docx",
              paper_path.is_file() and "PyYAML>=6.0" in paper_txt
              and "python-docx>=1.1" in paper_txt, paper_txt[:80])
    ctx.check("requirements-paper.txt 是纯 ASCII（中文 Windows 上 pip -r 按 cp936 解码）",
              bool(paper_txt) and all(ord(c) < 128 for c in paper_txt), "")
    core_req = _text("requirements.txt")
    # 只看真正生效的行；`# python-docx>=1.1` 这类历史注释不算"并进默认安装"。
    core_active = "\n".join(ln for ln in core_req.splitlines() if not ln.strip().startswith("#"))
    ctx.check("核心 requirements.txt 不含 PyYAML/python-docx（可选依赖不得并进默认安装）",
              "PyYAML" not in core_active and "python-docx" not in core_active, core_active[:80])
    ctx.check("install.ps1 有 -WithPaper，且 -WithDocx 归一为它的旧别名",
              "[switch]$WithPaper" in ps1 and "[switch]$WithDocx" in ps1
              and "if ($WithDocx) { $WithPaper = $true }" in ps1, "")
    ctx.check("install.ps1 两处依赖调用都传 -Paper:$WithPaper",
              ps1.count("-Paper:$WithPaper") == 2, ps1.count("-Paper:$WithPaper"))
    ctx.check("install.sh 支持 --with-paper 且失败不阻断（|| true）",
              "--with-paper" in sh and "WITH_PAPER" in sh and "|| true" in sh, "")
    ctx.check("kbrag-common.ps1 的论文依赖计划/复检按 import 名（docx/yaml）且支持 -FindSpec",
              "KbragPaperDepPlan" in lib and 'KbragPaperDepModules = @("docx", "yaml")' in lib
              and "-FindSpec" in lib and "PaperMissing" in lib, "")
    ctx.check("论文依赖失败不参与 Ok（Ok 仍只看核心 missing）",
              "Ok = ($missing.Count -eq 0)" in lib, "")
    npm_install = _text("npm-package/install.mjs")
    ctx.check("npm-package/install.mjs 把 --with-paper 映射为 -WithPaper",
              "--with-paper" in npm_install and '"-WithPaper"' in npm_install, "")
    agents_install = _text("agents/install.mjs")
    ctx.check("agents/install.mjs（第三方宿主链）支持 --with-paper",
              "--with-paper" in agents_install and "withPaper" in agents_install, "")
    sync_mjs = _text("npm-package/scripts/sync-agents.mjs")
    ctx.check("sync-agents.mjs 的 FILE_SYNC 登记 requirements-paper.txt",
              "requirements-paper.txt" in sync_mjs, "")

    # 共享层：两条安装链必须用同一个 Python/venv，否则同一台机器上会有两套半装环境。
    ctx.check("install.ps1 依赖共享层 scripts/lib/kbrag-common.ps1，缺失即 exit 1",
              "lib\\kbrag-common.ps1" in ps1 and "缺少安装器共享层" in ps1, "")
    ctx.check("install-codex.ps1 也走同一共享层（不是各自实现一份解析）",
              "lib\\kbrag-common.ps1" in codex_ps1, "")
    ctx.check("install.ps1 打印 DSH 运行时候选（首装排障要能看见用了哪个解释器）",
              "Get-KbragDshPythonCandidates" in ps1 and "DSH 运行时候选" in ps1, "")

    # 契约 §3 的三条 DSH 运行时路径
    contract_paths = [
        ("安装目录推导", "resources\\runtime\\primary-runtime\\dependencies\\python\\python.exe"),
        ("DSH_HOME 运行时", "dsh-runtimes"),
        ("默认安装位置", "Programs\\DSH Desktop"),
    ]
    missing = [name for name, frag in contract_paths if frag not in lib]
    ctx.check("kbrag-common.ps1 覆盖契约 §3 的三条 DSH 运行时路径", not missing,
              "缺：%s" % "、".join(missing))

    ctx.check("venv 落在 <DSH_HOME>\\kb-rag\\venv（插件按同一路径解析）",
              'Join-Path (Join-Path (Get-KbragDshHome) "kb-rag") "venv"' in lib, "")
    ctx.check("写 <DSH_HOME>\\kb-rag\\python.txt（单行解释器绝对路径，UTF-8 无 BOM）",
              "Get-KbragPythonTxtPath" in lib and "python.txt" in lib
              and "UTF8Encoding($false)" in lib, "")
    ctx.check("3 秒探针 + KB_HF_MIRROR_FIRST 决定模型通道",
              "function Test-KbragTcp" in lib and "TimeoutMs = 3000" in lib
              and "KB_HF_MIRROR_FIRST" in lib and "hf-mirror.com" in lib, "")
    ctx.check("Windows 依赖探测与验收复用同一份含 PIL 的模块清单",
              'else { $script:KbragDepModules }' in lib
              and '"PIL"' in next(line for line in lib.splitlines() if '$script:KbragDepModules =' in line), "")
    ctx.check("模型预下载显式 roles=embed+rerank（漏 rerank = 首次 deep 检索再下 1.1 GB）",
              'roles = @("embed", "rerank")' in lib, "")
    ctx.check("install.sh 具备等价能力（python.txt / venv / 双角色 / 3 s 探针）",
              "python.txt" in sh and "/venv" in sh and '"roles":["embed","rerank"]' in sh
              and "3s 探针" in sh, "")


# ---------------------------------------------------------------- C. npm 发行面

_GENERATED = (
    "scripts/install.ps1",
    "scripts/install.sh",
    "scripts/install-codex.ps1",
    "scripts/mcp_smoke.py",
    "scripts/lib/kbrag-common.ps1",
    "scripts/lib/verify_install.py",
    "scripts/lib/offline_setup.py",
    "scripts/lib/requirements-win-py312.lock",
    "scripts/lib/models.lock.json",
    "scripts/doi_pdf_browser.mjs",
    "scripts/doi_pdf.mjs",
    "scripts/fetch_policy.mjs",
    "scripts/download_events.mjs",
    "scripts/open_kb_profile.mjs",
    "requirements.txt",
    "requirements-paper.txt",
    "install.cmd",
    "install-codex.cmd",
)


def _check_npm_package(ctx):
    pkg = json.loads(_text("npm-package/package.json"))
    files = pkg.get("files") or []
    ctx.check("npm files[] 含 requirements.txt（否则 npm 安装态装不到检索栈）",
              "requirements.txt" in files, files)
    ctx.check("npm files[] 含 scripts/lib（否则 install.ps1 报「缺少安装器共享层」并 exit 1）",
              "scripts/lib" in files, files)
    ctx.check("npm files[] 含 requirements-paper.txt（可选清单要随包分发）",
              "requirements-paper.txt" in files, files)

    listed = [f for f in files if f.startswith("scripts/") or f in ("requirements.txt", "kb_engine.py",
                                                                   "install.mjs", "install.cmd",
                                                                   "install-codex.cmd")]
    gone = [f for f in listed if not (REPO / "npm-package" / f).exists()]
    ctx.check("files[] 点名的入口在 npm-package 下真实存在（npm pack 对缺失条目只是静默跳过）",
              not gone, "缺：%s" % "、".join(gone))

    src_map = {"scripts/doi_pdf_browser.mjs": "tools/doi_pdf_browser.mjs",
               "scripts/doi_pdf.mjs": "tools/doi_pdf.mjs",
               "scripts/fetch_policy.mjs": "tools/fetch_policy.mjs",
               "scripts/download_events.mjs": "tools/download_events.mjs",
               "scripts/open_kb_profile.mjs": "tools/open_kb_profile.mjs"}
    diff = []
    for rel in _GENERATED:
        src = REPO / src_map.get(rel, rel)
        dst = REPO / "npm-package" / rel
        if not src.is_file():
            diff.append("%s: 源缺失" % rel)
        elif not dst.is_file():
            diff.append("%s: 生成物缺失" % rel)
        elif src.read_bytes() != dst.read_bytes():
            diff.append("%s: 内容不一致" % rel)
    ctx.check("npm-package 的安装器生成物与仓库源逐字节一致（否则用户跑的是上一版）",
              not diff, "；".join(diff[:4]))


# ---------------------------------------------------------------- D. 无人值守契约（§8 追加原则）

def _check_unattended(ctx):
    """静态锁住「无人值守」的四条硬约定（契约 §8.1 / §8.2 / §8.4）。

    这一节全部是**源码级**断言：不执行安装器（真装要下 1.2 GB / 建 venv），
    但每条都能在有人改坏实现时立刻失败 —— 这正是首装链路上最容易静默退化的地方：

      1) `-Unattended` 存在，且与 `-Yes` 分离（-Yes 只免交互，-Unattended 才是失败继续 + 写总结）；
      2) 三档分级真的落到代码里：core / must / optional；
      3) 可选步骤失败走「跳过 + 记录」，**不能**走 exit；
      4) 模型（MUST）未就绪 → 最终非零；`-DryRun` 零写入（连日志 / 总结都不建）。
    """
    ps1 = _text("scripts/install.ps1")
    codex = _text("scripts/install-codex.ps1")
    lib = _text("scripts/lib/kbrag-common.ps1")
    sh = _text("scripts/install.sh")
    cmd = _text("install.cmd")
    cmd_codex = _text("install-codex.cmd")

    # ---- 开关面
    ctx.check("install.ps1 与 install-codex.ps1 都提供 -Unattended（两条安装链同一口径）",
              "[switch]$Unattended" in ps1 and "[switch]$Unattended" in codex, "")
    ctx.check("-Yes 与 -Unattended 分离：-Yes 只免交互，-Unattended 才隐含有序号（$NoPrompt）",
              "$NoPrompt = ([bool]$Yes -or [bool]$Unattended)" in ps1
              and "$NoPrompt = ([bool]$Yes -or [bool]$Unattended)" in codex, "")
    ctx.check("install.sh 有 --unattended，且隐含 -y（不提问）",
              "--unattended)" in sh and "UNATTENDED=1; ASSUME_YES=1" in sh, "")

    # ---- 三档分级（§8.1）
    tiers = ('-Tier "core"', '-Tier "must"', '-Tier "optional"')
    missing_tiers = [t for t in tiers if t not in ps1]
    ctx.check("install.ps1 真的按 core / must / optional 三档记账（不是只写在注释里）",
              not missing_tiers, "缺：%s" % "、".join(missing_tiers))
    ctx.check("install-codex.ps1 同样三档（CORE=依赖/物化/注册，MUST=模型，optional=冒烟/校验）",
              all(t in codex for t in tiers), "")
    ctx.check("共享层定义三档常量 + 失败分岔（optional 一律继续，core/must 才可能中断）",
              "$script:KbragTierCore" in lib and "$script:KbragTierMust" in lib
              and "$script:KbragTierOptional" in lib
              and "if ($Tier -eq $script:KbragTierOptional) {" in lib, "")

    # ---- 记录面（§8.2）
    ctx.check("日志落在 <DSH_HOME>/kb-rag/logs/install-<yyyyMMdd-HHmmss>.log（全文 tee）",
              '("install-" + $stamp + ".log")' in lib, "")
    ctx.check("总结落在 install-summary.json", '"install-summary.json"' in lib, "")
    ctx.check("summary 字段齐全：steps / skipped / failed / models_ready / duration_s",
              all(k in lib for k in ("steps        = @($run.Steps)",
                                     "skipped      = @($run.Skipped)",
                                     "failed       = @($run.Failed)",
                                     "models_ready = [bool]$run.ModelsReady",
                                     "duration_s   = $dur")), "")
    ctx.check("跳过一律打印「[!!] 跳过：<原因>」（与契约 §8.1 的字面口径一致）",
              '"[!!] 跳过："' in lib, "")

    # ---- MUST（模型绝不许跳）
    ctx.check("模型准备在两条安装链里都是 MUST 档（-Tier \"must\"）",
              '-Tier "must"' in ps1 and '-Tier "must"' in codex, "")
    ctx.check("模型失败走 Resolve-KbragFailure -Tier must（不是 warning 后继续）",
              'Resolve-KbragFailure -Name "模型准备" -Tier "must"' in ps1
              and 'Resolve-KbragFailure -Name "模型准备" -Tier "must"' in codex, "")
    ctx.check("无人值守 + 模型未 ready → 最终退出码必为 1（双保险，不靠调用方自觉）",
              "$run.Unattended -and -not $run.ModelsReady -and -not $run.DryRun" in lib, "")
    ctx.check("summary 里带 roles.*.error（引擎不给顶层 error 时按角色取失败原因）",
              "$dl.Json.roles.$roleName" in lib, "")

    # ---- CORE 重试 + optional 不 exit
    ctx.check("CORE 失败有显式重试一次（pip 换清华源整轮重试 / venv 重试）",
              "换清华源整轮重试一次" in ps1 and "换清华源整轮重试一次" in codex
              and "重试一次" in ps1, "")
    ctx.check("可选步骤（引擎冒烟 / Node-pnpm / MCP 冒烟 / 校验）都只跳过、不 exit",
              'Resolve-KbragFailure -Name "引擎冒烟" -Tier "optional"' in ps1
              and 'Resolve-KbragFailure -Name "MCP 冒烟" -Tier "optional"' in codex
              and 'Resolve-KbragFailure -Name "校验插件登记" -Tier "optional"' in codex, "")
    ctx.check("可选步骤有超时（不许无限等待）：Get-KbragTimeout + taskkill 兜底",
              "function Get-KbragTimeout" in lib and "taskkill" in lib and "-TimeoutSec" in ps1, "")

    # ---- DryRun 零写入（§8.4）
    ctx.check("-DryRun 零写入：不建日志目录 / 不建日志（Start-KbragRun 判 -DryRun）",
              "if ($LogDir -and -not $DryRun) {" in lib, "")
    ctx.check("-DryRun 零写入：不写 summary（Write-KbragRunSummary 判 DryRun）",
              'if ($run.DryRun -or -not $run.Summary) { return "" }' in lib, "")
    ctx.check("install.sh --dry-run 同样零写入（日志只在非 dry-run 时开）",
              'if [ "$DRY_RUN" -eq 0 ]; then' in sh and "install-summary.json" in sh
              and 'if [ "$UNATTENDED" -eq 1 ] && [ "$DRY_RUN" -eq 0 ]; then' in sh, "")

    # ---- Unix 等价 + .cmd 透传
    ctx.check("install.sh 也有三档与模型 MUST（无人值守未就绪 → FATAL=1 → exit 1）",
              "core_fail()" in sh and "FATAL=1" in sh and 'finish_and_exit "$FATAL"' in sh
              and "models_ready" in sh, "")
    ctx.check("两个 .cmd 入口把参数与退出码透传（%* / exit /b %RC%）",
              "%*" in cmd and "exit /b %RC%" in cmd
              and "%*" in cmd_codex and "exit /b %RC%" in cmd_codex, "")
    ctx.check("--no-models 在 -Unattended 下被忽略（不给模型留可跳过的正常路径）",
              "$Unattended -and $NoModels" in ps1 and "已忽略 -NoModels" in ps1
              and "--no-models 与 --unattended 冲突" in sh, "")


# ---------------------------------------------------------------- 入口

def run(ctx):
    from _helpers import load_engine
    eng = load_engine("kbe_first_install")
    tmp = ctx.tmpdir("first_install")

    _check_models_envelope(ctx, eng, tmp)
    _check_installer(ctx)
    _check_npm_package(ctx)
    _check_unattended(ctx)
