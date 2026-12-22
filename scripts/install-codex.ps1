# dsh-kb-rag — Codex 一键安装（Windows PowerShell 5.1+，零命令行、免 Node/npx）
#
# 与 `npx dsh-kb-rag install --agent codex` 等价，但**不依赖 Node**：双击 install-codex.cmd
# 就会把 kb-rag 装成一个 Codex 插件（结构集 14 个 kb_* MCP 工具 + 8 个 skill + 市场卡片）。
# 工具按本机能力隔离：没有 Zotero 时 kb_zotero 不注册，由 kb_mcp_status 解释原因——
# **隔离不是安装失败**（2026-11-29 修正：旧版拿总数硬判，无 Zotero 的机器首装必报失败）。
#
# 一条链：解释器定位（与 DSH 安装器同一套，含 DSH 桌面运行时）→ 共享 venv + 分步装依赖
#        → 物化自包含插件 → MCP 冒烟 → 引擎自检 → 注册市场 → 装插件 → 校验。
#
# 用法：
#   install-codex.cmd                       # 双击即装（等价于 powershell -File scripts\install-codex.ps1）
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install-codex.ps1 -DryRun
#   ... -Force                              # 强制重装（改过 agents\codex\** 模板后必须带它）
#   ... -Doctor                             # 体检，只读
#   ... -Uninstall                          # 卸插件（不删知识库；1.7.2 默认在共享数据根，旧环境可能 ~\.kb-rag）
#   ... -Python "C:\Python312\python.exe" -KbRoot "D:\kb" -Format markdown
#   ... -InstallCodex                       # 缺 codex CLI 时顺带 npm i -g @openai/codex
#   ... -Venv                               # 显式要求建 venv（1.7.0 起**默认就建**，这个开关只为兼容旧命令行）
#   ... -NoVenv                             # 不建 venv，直接把依赖装进 -Python 指定的解释器（旧行为）
#   ... -VenvDir "D:\kbpy"                  # 指定 venv 目录（默认 <DSH_HOME>\kb-rag\venv，兼容旧位置）
#   ... -Requirements <path>                # 用指定 requirements.txt 装依赖
#   ... -Models                             # 预下载嵌入 + 精排模型（3 秒探针决定直连还是镜像）
# 环境变量：PIP_INDEX_URL（pip 镜像）、HF_ENDPOINT（模型镜像）、KB_PYTHON（基础解释器）、
#           KB_RAG_VENV（venv 目录）、KB_HF_MIRROR_FIRST=1（模型直接走镜像）、
#           KB_RAG_ROOT（知识库目录）、KB_MCP_FORMAT（terminal|markdown|json）、
#           KB_RAG_AGENT_HOME（物化根覆盖，多实例/测试用）。
[CmdletBinding()]
param(
  [string]$Python = "",
  [string]$KbRoot = "",
  [ValidateSet("terminal", "markdown", "json")][string]$Format = "",
  [string]$Mirror = "",
  [string]$HfEndpoint = "",
  [string]$Codex = "",   # 注意：PowerShell 变量名大小写不敏感，局部结果变量因此叫 $codexInfo
  [switch]$Force,
  [switch]$DryRun,
  [switch]$Doctor,
  [switch]$Uninstall,
  [switch]$SkipPip,
  [switch]$SkipSmoke,
  [switch]$Models,
  [switch]$InstallCodex,
  [switch]$Venv,
  [string]$VenvDir = "",
  [switch]$NoVenv,
  [string]$Requirements = "",
  [switch]$WithPaper,
  [switch]$Yes,
  [switch]$Unattended
)

$ErrorActionPreference = "Continue"
# Windows PowerShell 5.1 的 $OutputEncoding 默认是 ASCII：中文用户名/中文路径传给原生进程会变 "?"。
# 这里统一强制 UTF-8（不带 BOM），覆盖本脚本所有通向 python / codex 的管道。
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

# 共享层：Python 解析 / venv / pip 分步 / python.txt / 模型下载（与 install.ps1 同一份）
$CommonLib = Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "lib\kbrag-common.ps1"
if (-not (Test-Path -LiteralPath $CommonLib)) {
  Write-Host ("[XX] 缺少安装器共享层：" + $CommonLib + "（发行包不完整：scripts\lib\kbrag-common.ps1 必须随包分发）") -ForegroundColor Red
  exit 1
}
. $CommonLib

$AgentId = "codex"
$MarketplaceName = "dsh-kb-rag"
$PluginName = "kb-rag"
$Selector = "$PluginName@$MarketplaceName"
$MinPython = "3.9"
$MinCodex = "0.160.0"
# 结构集 = 模板应当注册的全部工具（NO_PROBE 下应有这么多）。环境性隔离不改变它，
# 所以它判的是"模板被裁 / server 起错版本"，不是"本机缺能力"。
# 12 = kb_ingest / kb_status / kb_zotero / kb_search / kb_rag / kb_verify / kb_figures /
#      kb_stats / kb_dedup / kb_clear / kb_fetch / kb_mcp_status（见 mcp-server/availability.py）。
$ExpectTools = 14   # MCP 结构集：13 基础 + kb_library
# 真实探测下必须存在的核心工具：缺任何一个才算安装失败。
$RequiredTools = "kb_search,kb_rag,kb_stats,kb_mcp_status"

# -Yes 只表示"不提问"；-Unattended 才是"无人值守"（= 不提问 + 失败继续 + 写 log/summary + 模型必须就绪）。
# 两个开关故意分开：CI 里可能只想免交互、仍希望出错就停。
$NoPrompt = ([bool]$Yes -or [bool]$Unattended)
$EnsureModels = ([bool]$Models -or [bool]$Unattended)

# ---------------------------------------------------------------- 输出
$script:Problems = New-Object System.Collections.ArrayList
function Write-Step($msg)  { Out-Kbrag ""; Out-Kbrag ("== " + $msg) "Cyan" }
function Write-Ok($msg)    { Out-Kbrag ("[OK] " + $msg) "Green" }
function Write-Warn2($msg) { Out-Kbrag ("[!!] " + $msg) "Yellow" }
function Write-Fail($msg)  { Out-Kbrag ("[XX] " + $msg) "Red" }
function Write-Info($msg)  { Out-Kbrag ("     " + $msg) "Gray" }
# 问题分级（契约 §8.1）：core/must 计入最终退出码；optional（体检类）只记录，不改变退出码。
function Add-Problem($msg, [string]$Tier = "optional") {
  $null = $script:Problems.Add([pscustomobject]@{ Msg = "$msg"; Tier = $Tier })
  if ($Tier -eq "core" -or $Tier -eq "must") {
    [void](Register-KbragFailure -Name ("问题：" + $msg) -Tier $Tier -Reason "$msg")
  }
}

# ---------------------------------------------------------------- 路径
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = Split-Path -Parent $ScriptDir

function Get-AgentHome([string]$agentId) {
  if ($env:KB_RAG_AGENT_HOME) { return (Join-Path $env:KB_RAG_AGENT_HOME ("agents\" + $agentId + "\marketplace")) }
  if ($env:LOCALAPPDATA) { $base = $env:LOCALAPPDATA } else { $base = Join-Path $env:USERPROFILE "AppData\Local" }
  return (Join-Path $base ("kb-rag\agents\" + $agentId + "\marketplace"))
}

# 布局探测：仓库开发态（<root>\agents、<root>\mcp-server、<root>\kb_engine.py）
# 与 npm 包态（<pkg>\agents、<pkg>\mcp-server、<pkg>\kb_engine.py）都认。
function Get-Layout() {
  $roots = @($RepoDir)
  if (Test-Path (Join-Path $RepoDir "npm-package\agents")) { $roots += (Join-Path $RepoDir "npm-package") }
  foreach ($root in $roots) {
    $pluginTpl = Join-Path $root "agents\$AgentId\plugin"
    $marketTpl = Join-Path $root "agents\$AgentId\marketplace"
    $mcpDir = Join-Path $root "mcp-server"
    $engine = Join-Path $root "kb_engine.py"
    if ((Test-Path $pluginTpl) -and (Test-Path (Join-Path $mcpDir "server.py")) -and (Test-Path $engine)) {
      # 下载器位置随发行形态变：仓库开发态在 tools\，npm 包在 scripts\（prepack 从 tools\ 同步）。
      $doiPdf = @(
        (Join-Path $root "tools\doi_pdf.mjs"),
        (Join-Path $root "scripts\doi_pdf.mjs")
      ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
      $doiBrowser = @(
        (Join-Path $root "tools\doi_pdf_browser.mjs"),
        (Join-Path $root "scripts\doi_pdf_browser.mjs")
      ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
      return [pscustomobject]@{
        Root = $root; PluginTemplate = $pluginTpl; MarketplaceTemplate = $marketTpl
        McpDir = $mcpDir; Engine = $engine
        Adapter = (Join-Path $root "agents\$AgentId\adapter.json")
        Smoke = (Join-Path $root "scripts\mcp_smoke.py")
        # 依赖清单：仓库根 requirements.txt（PyMuPDF/numpy/faiss-cpu/sentence-transformers）。
        # **不要**用 mcp-server\requirements.txt —— 那里只有 mcp 一条，正是 P0 的根因：
        # pip 退出码 0、包里只有 mcp，fitz/numpy/faiss/sentence_transformers 全缺。
        Requirements = $(if (Test-Path (Join-Path $root "requirements.txt")) { Join-Path $root "requirements.txt" } else { "" })
        # 下载器：引擎按 <引擎目录>\scripts|tools|./doi_pdf*.mjs 找；物化时随插件带上，
        # 否则 Codex/Claude 形态下 kb_fetch 会静默退化成 Python urllib（裸 arXiv ID 直接失败）。
        DoiPdf = $doiPdf
        DoiPdfBrowser = $doiBrowser
      }
    }
  }
  return $null
}

# ---------------------------------------------------------------- 探测（全部走共享层）
# Python 解析 / venv / 依赖探测 / 模型下载都在 scripts\lib\kbrag-common.ps1 里 —— 和 install.ps1
# 是**同一份实现**，所以两条安装链必然用同一个解释器、同一个 venv、同一套 pip 步骤
# （reports/round-1.9-contract.md §3；旧版这里另写一套，导致同一台机器上出现两个半装环境）。
# 本文件只保留 Codex 特有的部分：Codex CLI 定位、宿主缓存比对、物化与冒烟。
function Get-KbHomeBase() {
  if ($env:KB_RAG_AGENT_HOME) { return (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $env:KB_RAG_AGENT_HOME))) }
  if ($env:LOCALAPPDATA) { return (Join-Path $env:LOCALAPPDATA "kb-rag") }
  return (Join-Path $env:USERPROFILE ".kb-rag")
}

function Get-DepState([string]$pythonExe) { return (Get-KbragDepState $pythonExe) }

function Resolve-CodexExe() {
  $cands = @()
  if ($Codex) { $cands += $Codex }
  # npm shim 有三个同名文件（codex / codex.cmd / codex.ps1）：Get-Command 优先给 .ps1，
  # 而 .ps1 必须经 powershell 才能执行。这里显式把 .exe / .cmd 排在 .ps1 前面。
  $all = @(Get-Command codex -All -ErrorAction SilentlyContinue)
  foreach ($ext in @(".exe", ".cmd", ".bat")) {
    foreach ($c in $all) {
      if ($c.Source -and $c.Source.ToLower().EndsWith($ext)) { $cands += $c.Source }
    }
  }
  foreach ($c in $all) { $cands += $c.Source }
  $cands += (Join-Path $env:APPDATA "npm\codex.cmd")
  $cands += (Join-Path $env:LOCALAPPDATA "Programs\codex\codex.exe")
  foreach ($cand in $cands) {
    if (-not $cand) { continue }
    if (Test-Path $cand) {
      $ver = $null
      try { $ver = (& $cand --version 2>&1 | Out-String).Trim() } catch { }
      if ($ver) { return [pscustomobject]@{ Exe = $cand; Version = $ver } }
    }
  }
  return $null
}

function ConvertTo-VersionTuple([string]$text) {
  $m = [regex]::Match("$text", "(\d+)\.(\d+)\.(\d+)")
  if (-not $m.Success) { return $null }
  return @([int]$m.Groups[1].Value, [int]$m.Groups[2].Value, [int]$m.Groups[3].Value)
}

function Test-MinVersion([string]$text, [string]$min) {
  $a = ConvertTo-VersionTuple $text
  $b = ConvertTo-VersionTuple $min
  if (-not $a -or -not $b) { return $false }
  for ($i = 0; $i -lt 3; $i++) {
    if ($a[$i] -gt $b[$i]) { return $true }
    if ($a[$i] -lt $b[$i]) { return $false }
  }
  return $true
}

# 依赖探针：一次 python 进程里 import 完所有模块，输出 module=ok/miss。
#
# 结果走**文件**而不是 stdout：第三方包在 import 时会往 stdout 打印东西（实测 fitz 1.28 会打印
# "The `fitz` API is deprecated ..."），混进 stdout 后 ConvertFrom-Json 直接抛，被 catch 成 @{}，
# 于是所有依赖都被报成"缺失（空）"——装好的环境也会被误判（2026-11-17 真机复现）。
# 另外把异常摘要一并带出来，缺依赖时能直接看出是 ImportError 还是 OSError。
function Get-DepState([string]$pythonExe) {
  $probe = @'
import importlib, json, sys
from importlib import metadata as md
mods = ['mcp', 'fitz', 'numpy', 'faiss', 'sentence_transformers']
out = {}
for m in mods:
    try:
        importlib.import_module(m)
        out[m] = 'ok'
    except Exception as e:
        out[m] = 'miss:' + type(e).__name__ + ':' + ' '.join(str(e).split())[:120]
# mcp 还要看主版本：2.x 把 FastMCP 改名为 MCPServer，server.py 按 1.x 写会 import 失败。
# 这种情况不算"已装"，但也不能用 pip install -r 去降级系统环境（会波及用户别的 MCP 服务），
# 所以单独标成 miss2，让安装器把 mcp<2 装进插件自带运行时（<plugin>/mcp1）。
if out.get('mcp') == 'ok':
    try:
        ver = md.version('mcp')
        if int(str(ver).split('.')[0]) >= 2:
            out['mcp'] = 'miss2:' + str(ver) + ':FastMCP renamed to MCPServer in mcp 2.x'
    except Exception:
        pass
with open(sys.argv[1], 'w', encoding='utf-8') as f:
    json.dump(out, f)
print(json.dumps(out))
'@
  $stamp = [guid]::NewGuid().ToString("N")
  $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("kbrag-probe-$stamp.py")
  $outFile = Join-Path ([System.IO.Path]::GetTempPath()) ("kbrag-probe-$stamp.json")
  Set-Content -LiteralPath $tmp -Value $probe -Encoding UTF8
  try {
    & $pythonExe $tmp $outFile 2>$null | Out-Null
    $raw = if (Test-Path -LiteralPath $outFile) { (Get-Content -LiteralPath $outFile -Raw -Encoding UTF8).Trim() } else { "" }
  } catch { $raw = "" }
  finally {
    Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $outFile -ErrorAction SilentlyContinue
  }
  if (-not $raw) { return @{} }
  try { $obj = $raw | ConvertFrom-Json } catch { return @{} }
  $state = @{}
  foreach ($prop in $obj.PSObject.Properties) { $state[$prop.Name] = "$($prop.Value)" }
  return $state
}

# ---------------------------------------------------------------- 文件
$SkipDirs = @("__pycache__", "node_modules", ".git", ".svn", ".venv", "venv", ".tmp")
$TextExt = @(".json", ".jsonc", ".md", ".markdown", ".txt", ".toml", ".yaml", ".yml", ".js", ".mjs",
  ".cjs", ".ts", ".svg", ".css", ".html", ".htm", ".sh", ".bash", ".ps1", ".cmd", ".bat", ".py",
  ".ini", ".cfg", "")

function Copy-Tree([string]$From, [string]$To) {
  if (-not (Test-Path $From)) { throw "源目录不存在：$From" }
  New-Item -ItemType Directory -Force -Path $To | Out-Null
  foreach ($item in @(Get-ChildItem -LiteralPath $From -Force)) {
    $dest = Join-Path $To $item.Name
    if ($item.PSIsContainer) {
      if ($SkipDirs -contains $item.Name) { continue }
      Copy-Tree $item.FullName $dest
    } else {
      if ($item.Name -match '\.(pyc|pyo)$' -or $item.Name -match '^\.dsh-ops-update-.*\.lock$' -or $item.Name -like "*.tmp") { continue }
      Copy-Item -LiteralPath $item.FullName -Destination $dest -Force
    }
  }
}

# 占位符替换：JSON 文件必须先把值里的 \ 与 " 转义，否则 C:\Python\python.exe 会写出非法 JSON
# （这正是 Node 侧 materialize.mjs 走"解析→替换→重序列化"的原因；这里用等价但更轻的转义法，
# 好处是模板里的键序/注释键 "//" 原样保留，不会因为重新序列化被打乱）。
function ConvertTo-JsonLiteral([string]$value) {
  # 用 .NET 字符串方法而不是 -replace：后者是正则替换，替换串里的反斜杠不参与转义，
  # 写 '\\\\' 会真的插进 4 个反斜杠（.mcp.json 里就成了 C:\\\\...，宿主解出来是错的路径）。
  $v = $value.Replace('\', '\\').Replace('"', '\"')
  return $v.Replace("`r", '\r').Replace("`n", '\n')
}

function Set-Placeholders([string]$Root, [hashtable]$Map) {
  # 目录已被 Copy-Tree 过滤过（__pycache__ / node_modules 不进物化目录），这里只管扩展名。
  # 跳过 mcp1/：那是 pip --target 装进来的第三方运行时（click / jsonschema / pycparser 里
  # 本来就有 {{...}} 风格的字符串），既不该替换占位符，也不该参与"占位符残留"判定。
  $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction SilentlyContinue |
    Where-Object { $TextExt -contains $_.Extension.ToLower() -and $_.FullName -notlike "*\mcp1\*" })
  foreach ($file in $files) {
    $isJson = $file.Extension.ToLower() -in @(".json", ".jsonc")
    try { $text = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 } catch { continue }
    if ($null -eq $text -or $text -eq "") { continue }
    $orig = $text
    foreach ($key in $Map.Keys) {
      $needle = "{{" + $key + "}}"
      if ($text.IndexOf($needle) -lt 0) { continue }
      $value = "$($Map[$key])"
      if ($isJson) { $value = ConvertTo-JsonLiteral $value }
      $text = $text.Replace($needle, $value)
    }
    if ($text -ne $orig) {
      [System.IO.File]::WriteAllText($file.FullName, $text, (New-Object System.Text.UTF8Encoding($false)))
    }
  }
}

function Find-LeftoverPlaceholders([string]$Root) {
  $hits = @()
  foreach ($file in @(Get-ChildItem -LiteralPath $Root -Recurse -File -Force -ErrorAction SilentlyContinue)) {
    if ($TextExt -notcontains $file.Extension.ToLower()) { continue }
    if ($file.FullName -like "*\mcp1\*") { continue }   # 第三方运行时，不查占位符
    try { $text = Get-Content -LiteralPath $file.FullName -Raw -Encoding UTF8 } catch { continue }
    if ($text -and $text -match '\{\{[A-Z0-9_]+\}\}') { $hits += $file.FullName }
  }
  return $hits
}

function Test-Materialized([string]$Target) {
  $problems = @()
  $checks = @(
    @{ Path = ".agents\plugins\marketplace.json"; Name = "市场清单" },
    @{ Path = "plugins\$PluginName\.codex-plugin\plugin.json"; Name = "插件清单" },
    @{ Path = "plugins\$PluginName\.mcp.json"; Name = "MCP 配置" },
    @{ Path = "plugins\$PluginName\mcp\server.py"; Name = "MCP server" },
    @{ Path = "plugins\$PluginName\kb_engine.py"; Name = "引擎" },
    @{ Path = "plugins\$PluginName\skills\kb-rag\SKILL.md"; Name = "skill" },
    @{ Path = "plugins\$PluginName\skills\kb-fetch-browser\SKILL.md"; Name = "skill kb-fetch-browser" },
    @{ Path = "plugins\$PluginName\skills\kb-fetch-manual-curation\SKILL.md"; Name = "skill kb-fetch-manual-curation" },
    @{ Path = "plugins\$PluginName\skills\kb-download-worker\SKILL.md"; Name = "skill kb-download-worker" },
    @{ Path = "plugins\$PluginName\skills\kb-metadata-repair\SKILL.md"; Name = "skill kb-metadata-repair" },
    @{ Path = "plugins\$PluginName\skills\kb-library-diagnosis\SKILL.md"; Name = "skill kb-library-diagnosis" },
    @{ Path = "plugins\$PluginName\skills\kb-answer-quality\SKILL.md"; Name = "skill kb-answer-quality" },
    @{ Path = "plugins\$PluginName\scripts\doi_pdf.mjs"; Name = "下载器 doi_pdf.mjs" }
  )
  foreach ($c in $checks) {
    if (-not (Test-Path (Join-Path $Target $c.Path))) { $problems += ("缺少" + $c.Name + "：" + $c.Path) }
  }
  $mcpJson = Join-Path $Target ("plugins\$PluginName\.mcp.json")
  if (Test-Path $mcpJson) {
    try { $null = Get-Content -LiteralPath $mcpJson -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { $problems += ".mcp.json 不是合法 JSON（占位符转义失败？）" }
  }
  $mkJson = Join-Path $Target ".agents\plugins\marketplace.json"
  if (Test-Path $mkJson) {
    try { $null = Get-Content -LiteralPath $mkJson -Raw -Encoding UTF8 | ConvertFrom-Json }
    catch { $problems += "marketplace.json 不是合法 JSON" }
  }
  $leftover = Find-LeftoverPlaceholders $Target
  if ($leftover.Count -gt 0) { $problems += ("占位符没替换干净：" + (($leftover | Select-Object -First 3) -join ", ")) }
  return $problems
}

# ---------------------------------------------------------------- Codex CLI
# 所有宿主命令都带超时：codex 在坏网络 / 坏 config.toml 下会挂住，无人值守不许无限等待（§8.3）。
# 默认不回显输出：`codex plugin list` / `mcp list` 是"一行几 KB 的表格"，回显会把控制台和日志刷满。
# 真正会失败的变更命令（add / remove）用 -Echo 把输出带出来，便于排障。
function Invoke-Codex([string]$Exe, [string[]]$Arguments, [switch]$Echo) {
  $timeout = Get-KbragTimeout "verify"
  $nativeArgs = @{ Exe = $Exe; Arguments = $Arguments; TimeoutSec = $timeout; MaxEchoLines = 40 }
  if (-not $Echo) { $nativeArgs["NoEcho"] = $true }
  $r = Invoke-KbragNative @nativeArgs
  $text = "$($r.Text)".Trim()
  if (-not $text -and $r.TimedOut) { $text = "超时 " + $timeout + "s 未返回" }
  return [pscustomobject]@{ Code = $r.Code; Text = $text; Ms = $r.Ms; TimedOut = $r.TimedOut }
}

# 注意：`codex plugin list` 的市场段会把**未安装**的插件也列一行（STATUS = "not installed"）。
# 只按名字匹配就会把"目录里有、但没装"误判成"已装"，-Force 卸完直接跳过 plugin add，
# 最后插件其实不在（实测踩过）。所以这里必须看 STATUS 列。
function Get-PluginRow([string]$Exe) {
  $r = Invoke-Codex $Exe @("plugin", "list")
  foreach ($line in ($r.Text -split "`r?`n")) {
    if ($line -notmatch [regex]::Escape($Selector)) { continue }
    if ($line -match 'not\s+installed') { continue }
    if ($line -notmatch 'installed') { continue }
    return $line.Trim()
  }
  return $null
}

function Get-McpRow([string]$Exe) {
  $r = Invoke-Codex $Exe @("mcp", "list")
  foreach ($line in ($r.Text -split "`r?`n")) {
    if ($line -match '^\s*kb-rag\s') { return $line.Trim() }
  }
  return $null
}

function Get-MarketplaceListed([string]$Exe) {
  $r = Invoke-Codex $Exe @("plugin", "marketplace", "list")
  foreach ($line in ($r.Text -split "`r?`n")) {
    if ($line -match [regex]::Escape($MarketplaceName)) { return $true }
  }
  return $false
}

function Backup-CodexConfig() {
  $cfg = Join-Path (Join-Path $env:USERPROFILE ".codex") "config.toml"
  if (-not (Test-Path $cfg)) { return $null }
  $bak = $cfg + ".kbrag-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".bak"
  try { Copy-Item -LiteralPath $cfg -Destination $bak -Force; return $bak } catch { return $null }
}

# ---------------------------------------------------------------- 物化
function New-MaterializedPlugin($Layout, [string]$PythonExe, [string]$KbRootValue) {
  $target = Get-AgentHome $AgentId
  $parent = Split-Path -Parent $target
  New-Item -ItemType Directory -Force -Path $parent | Out-Null
  $staging = Join-Path $parent (".tmp-" + $PID + "-" + [guid]::NewGuid().ToString("N").Substring(0, 6))

  if (Test-Path $staging) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
  try {
    Copy-Tree $Layout.MarketplaceTemplate $staging
    Copy-Tree $Layout.PluginTemplate (Join-Path $staging ("plugins\" + $PluginName))
    $mcpDest = Join-Path $staging ("plugins\" + $PluginName + "\mcp")
    New-Item -ItemType Directory -Force -Path $mcpDest | Out-Null
    # 运行时注入：mcp-server 顶层 .py + requirements.txt，再带引擎本体（插件必须自包含，
    # 因为 codex plugin add 会把插件整目录拷进 ~\.codex\plugins\cache\... 再运行）。
    foreach ($f in @(Get-ChildItem -LiteralPath $Layout.McpDir -File -Force)) {
      if ($f.Extension.ToLower() -eq ".py" -or $f.Name -eq "requirements.txt") {
        Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $mcpDest $f.Name) -Force
      }
    }
    Copy-Item -LiteralPath $Layout.Engine -Destination (Join-Path $staging ("plugins\" + $PluginName + "\kb_engine.py")) -Force
    # 下载器随插件走：引擎按 <引擎目录>\scripts|tools|./doi_pdf*.mjs 找它。产物是
    # <plugin>\scripts\doi_pdf*.mjs，正好落在第一条候选路径上。漏拷不会报错，只会让
    # kb_fetch 静默退化成 Python urllib（裸 arXiv ID 直接失败、文件名丢标题）。
    $engineDir = Join-Path $staging ("plugins\" + $PluginName)
    $scriptsDest = Join-Path $engineDir "scripts"
    foreach ($pair in @(
        @{ Src = $Layout.DoiPdf; Name = "doi_pdf.mjs" },
        @{ Src = $Layout.DoiPdfBrowser; Name = "doi_pdf_browser.mjs" })) {
      if ($pair.Src -and (Test-Path -LiteralPath $pair.Src)) {
        New-Item -ItemType Directory -Force -Path $scriptsDest | Out-Null
        Copy-Item -LiteralPath $pair.Src -Destination (Join-Path $scriptsDest $pair.Name) -Force
        Write-Info ("注入下载器：" + $pair.Name)
      } else {
        Write-Warn2 ("缺下载器 " + $pair.Name + "（kb_fetch 会退化成 Python urllib）")
      }
    }

    # 宿主解释器是 mcp 2.x（或压根没装）时，把 mcp<2 装进插件自带的 mcp1/：
    # 插件本来就要自包含（codex plugin add 会把整目录拷进自己的缓存再跑），这样既不降级
    # 用户系统环境，也不受宿主 python 的 mcp 版本影响。server.py 启动时优先加载这个目录。
    $mcpState = "$($script:DepState['mcp'])"
    if ($mcpState -ne "ok" -and -not $SkipPip) {
      $vendor = Join-Path $staging ("plugins\" + $PluginName + "\mcp1")
      New-Item -ItemType Directory -Force -Path $vendor | Out-Null
      $pipArgs = @("-m", "pip", "install", "--target", $vendor, "--no-warn-script-location", "-q")
      if ($Mirror) { $pipArgs += @("-i", $Mirror) }
      $pipArgs += "mcp>=1.2,<2"
      Write-Info ("装插件自带 mcp 运行时：" + $py.Exe + " " + ($pipArgs -join " "))
      $r = Invoke-Codex $py.Exe $pipArgs
      if ($r.Code -ne 0 -or -not (Test-Path (Join-Path $vendor "mcp"))) {
        Write-Warn2 ("自带 mcp 运行时安装失败：" + (($r.Text -split "`r?`n" | Select-Object -Last 4) -join " / "))
        Write-Info "手工修：pip install --target `"" $vendor "`" 'mcp<2'（或改用 -Venv 装一个干净环境）"
        # 宿主解释器是 mcp 2.x 时，这份 vendor 运行时是插件能不能起来的唯一依靠 → 记 core
        Add-Problem "插件自带 mcp 运行时安装失败" "core"
      } else {
        Write-Ok ("插件自带 mcp 运行时就绪：" + $vendor)
      }
    } elseif ($mcpState -eq "ok") {
      Write-Ok "宿主解释器的 mcp 是 1.x，直接用"
    }

    Set-Placeholders $staging @{
      PYTHON = $PythonExe
      FORMAT = $Format
      KB_ROOT = $KbRootValue
      MARKETPLACE_NAME = $MarketplaceName
      PLUGIN_NAME = $PluginName
    }

    $manifest = [ordered]@{
      agent = $AgentId
      adapterVersion = 1
      pluginName = $PluginName
      marketplaceName = $MarketplaceName
      python = $PythonExe
      format = $Format
      kbRoot = $KbRootValue
      generatedAt = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.fffZ")
      generator = "dsh-kb-rag scripts/install-codex.ps1"
      tools = $ExpectTools
    }
    $manifestPath = Join-Path $staging ".kb-rag-install.json"
    [System.IO.File]::WriteAllText($manifestPath, ($manifest | ConvertTo-Json -Depth 6),
      (New-Object System.Text.UTF8Encoding($false)))

    $problems = Test-Materialized $staging
    if ($problems.Count -gt 0) {
      Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
      throw ("物化校验失败：" + ($problems -join "；"))
    }

    # 原子替换：旧目录先改名，新目录 rename 到位，再删旧（旧目录可能是 codex 正在用的缓存源，
    # 删不掉只警告——路径本身不变，下一次重装会覆盖）。
    $old = $null
    if (Test-Path $target) {
      $old = $target + ".old-" + [guid]::NewGuid().ToString("N").Substring(0, 6)
      Rename-Item -LiteralPath $target -NewName (Split-Path -Leaf $old) -ErrorAction Stop
    }
    try {
      Move-Item -LiteralPath $staging -Destination $target -ErrorAction Stop
    } catch {
      if ($old -and (Test-Path $old) -and -not (Test-Path $target)) { Rename-Item -LiteralPath $old -NewName (Split-Path -Leaf $target) }
      throw
    }
    if ($old -and (Test-Path $old)) {
      try { Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction Stop }
      catch { Write-Warn2 ("旧物化目录删不掉（可能有进程占用），已留在 " + $old) }
    }
    return $target
  } catch {
    if (Test-Path $staging) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
    throw
  }
}

# codex plugin add 会把插件整目录拷进 ~\.codex\plugins\cache\<market>\<plugin>\<version>\ 再运行。
# 同版本重复 add 是 no-op，所以"物化目录重建了、缓存还是旧的"是这里的默认状态：
# 改过 mcp\*.py 或 mcp1\ 之后，运行时会继续跑旧副本（实测：缓存里没有 mcp1，server.py 还是改前的版本）。
# 只比两件最关键的：server.py 的内容哈希、mcp1 目录的有无 —— 便宜且覆盖真正的行为差异。
function Test-CacheStale([string]$MarketplaceDir) {
  $cacheRoot = Join-Path $env:USERPROFILE (".codex\plugins\cache\" + $MarketplaceName + "\" + $PluginName)
  if (-not (Test-Path -LiteralPath $cacheRoot)) { return @{ Stale = $true; Why = "缓存不存在" } }
  $verDir = @(Get-ChildItem -LiteralPath $cacheRoot -Directory -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | Select-Object -First 1)
  if ($verDir.Count -eq 0) { return @{ Stale = $true; Why = "缓存无版本目录" } }
  $src = Join-Path $MarketplaceDir ("plugins\" + $PluginName)
  $dst = $verDir[0].FullName
  $srcServer = Join-Path $src "mcp\server.py"
  $dstServer = Join-Path $dst "mcp\server.py"
  if (-not (Test-Path -LiteralPath $dstServer)) { return @{ Stale = $true; Why = "缓存缺 mcp\server.py" } }
  try {
    $h1 = (Get-FileHash -LiteralPath $srcServer -Algorithm SHA256).Hash
    $h2 = (Get-FileHash -LiteralPath $dstServer -Algorithm SHA256).Hash
  } catch { return @{ Stale = $true; Why = "哈希比较失败" } }
  if ($h1 -ne $h2) { return @{ Stale = $true; Why = "server.py 与缓存不一致" } }
  if ((Test-Path (Join-Path $src "mcp1")) -and -not (Test-Path (Join-Path $dst "mcp1"))) {
    return @{ Stale = $true; Why = "自带 mcp 运行时没进缓存" }
  }
  # 解释器变了也要重装：.mcp.json 里 command 是绝对路径，换 venv / 换 python 后旧缓存仍指向旧解释器
  # （实测：缓存里写着半装 venv 的 python.exe，工具全在但一检索就 ImportError）。
  try {
    $srcMcp = Get-Content -LiteralPath (Join-Path $src ".mcp.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $dstMcp = Get-Content -LiteralPath (Join-Path $dst ".mcp.json") -Raw -Encoding UTF8 | ConvertFrom-Json
    $srcCmd = "$($srcMcp.mcpServers.'kb-rag'.command)"
    $dstCmd = "$($dstMcp.mcpServers.'kb-rag'.command)"
    if ($srcCmd -and $dstCmd -and $srcCmd.ToLower() -ne $dstCmd.ToLower()) {
      return @{ Stale = $true; Why = ("解释器变了：" + $dstCmd + " → " + $srcCmd) }
    }
  } catch { return @{ Stale = $true; Why = ".mcp.json 读不出来" } }
  return @{ Stale = $false; Why = "" }
}

function Invoke-Smoke([string]$PluginDir, [string]$PythonExe, [string]$KbRootValue) {
  $smoke = Join-Path $RepoDir "scripts\mcp_smoke.py"
  if (-not (Test-Path $smoke)) {
    return [pscustomobject]@{ Ok = $false; Error = "找不到冒烟脚本：$smoke"; Tools = @() }
  }
  $smokeArgs = @($smoke, "--server-dir", $PluginDir, "--python", $PythonExe,
                 "--expect-structural", "$ExpectTools", "--require", "$RequiredTools",
                 "--format", "markdown")
  if ($KbRootValue) { $smokeArgs += @("--kb-root", $KbRootValue) }
  # 冒烟是 stdio 握手：server 起不来时会一直等。给超时，超时按"可选步骤失败"处理（跳过 + 记录）。
  $smokeTimeout = Get-KbragTimeout "mcp-smoke"
  $rs = Invoke-KbragNative -Exe $PythonExe -Arguments $smokeArgs -TimeoutSec $smokeTimeout -MaxEchoLines 80 -EchoLabel ("MCP 冒烟（最多 " + $smokeTimeout + "s）")
  $raw = "$($rs.Text)".Trim()
  if ($rs.TimedOut) {
    return [pscustomobject]@{ Ok = $false; Error = ("冒烟超过 " + $smokeTimeout + "s 未返回"); Tools = @(); Count = 0;
      Structural = 0; StructuralExpected = $ExpectTools; Quarantined = @(); RequiredMissing = @(); Ms = $rs.Ms; Stderr = "" }
  }
  $line = ($raw -split "`r?`n" | Where-Object { $_.Trim().StartsWith("{") } | Select-Object -Last 1)
  if (-not $line) { return [pscustomobject]@{ Ok = $false; Error = ("冒烟无输出：" + $raw); Tools = @(); Count = 0; Structural = 0; StructuralExpected = $ExpectTools; Quarantined = @(); RequiredMissing = @(); Ms = $rs.Ms; Stderr = "" } }
  try { $obj = $line | ConvertFrom-Json } catch { return [pscustomobject]@{ Ok = $false; Error = ("冒烟输出不是 JSON：" + $line); Tools = @(); Count = 0; Structural = 0; StructuralExpected = $ExpectTools; Quarantined = @(); RequiredMissing = @(); Ms = $rs.Ms; Stderr = "" } }
  return [pscustomobject]@{
    Ok = [bool]$obj.ok
    Error = "$($obj.error)"
    Tools = @($obj.tools)
    Count = [int]$obj.toolCount
    Structural = $obj.structuralCount
    StructuralExpected = $obj.structuralExpected
    Quarantined = @($obj.quarantined | Where-Object { $_ })
    RequiredMissing = @($obj.requiredMissing | Where-Object { $_ })
    Ms = [int]$obj.elapsedMs
    Stderr = "$($obj.stderrTail)"
  }
}

# ---------------------------------------------------------------- 主流程
$Layout = Get-Layout
if (-not $Layout) {
  Write-Fail "找不到安装所需文件。请把整个发行目录（含 agents\、mcp-server\、scripts\、kb_engine.py）一起解压后再运行。"
  Write-Info ("当前脚本目录：" + $ScriptDir)
  exit 1
}
if (-not $KbRoot) {
  if ($env:KB_RAG_ROOT) {
    $KbRoot = $env:KB_RAG_ROOT
  } else {
    # 1.7.2: read the shared config first; real install resolves/creates it with Python below.
    $cfgPath = Get-KbragConfigPath
    $cfgObj = Read-KbragConfig
    if ($cfgObj) {
      $cfgDir = Split-Path -Parent $cfgPath
      if ($cfgObj.kb_root) {
        $pKb = [string]$cfgObj.kb_root
        if (-not [System.IO.Path]::IsPathRooted($pKb)) { $pKb = Join-Path $cfgDir $pKb }
        $KbRoot = [System.IO.Path]::GetFullPath($pKb)
      } elseif ($cfgObj.data_root) {
        $pData = [string]$cfgObj.data_root
        if (-not [System.IO.Path]::IsPathRooted($pData)) { $pData = Join-Path $cfgDir $pData }
        $KbRoot = Join-Path ([System.IO.Path]::GetFullPath($pData)) "kb"
      }
    }
  }
}
if (-not $Format) { if ($env:KB_MCP_FORMAT) { $Format = $env:KB_MCP_FORMAT } else { $Format = "terminal" } }
if (-not $Mirror -and $env:PIP_INDEX_URL) { $Mirror = $env:PIP_INDEX_URL }
if ($HfEndpoint) { $env:HF_ENDPOINT = $HfEndpoint }

$mode = "install"
if ($Doctor) { $mode = "doctor" }
elseif ($Uninstall) { $mode = "uninstall" }
if ($Doctor -and $Uninstall) { Write-Fail "-Doctor 与 -Uninstall 不能同时用"; exit 1 }
if ($DryRun -and $mode -ne "install") { Write-Fail "-DryRun 只用于安装预览"; exit 1 }

$TargetDir = Get-AgentHome $AgentId

# 账本只在 install 模式开：-Doctor 必须是**真只读**（连日志都不写），-Uninstall 只删不装。
if ($mode -eq "install") {
  $kbLogDir = Join-Path (Join-Path (Get-KbragDshHome) "kb-rag") "logs"
  $run = Start-KbragRun -LogDir $kbLogDir -Label "install-codex" -Unattended:$Unattended -DryRun:$DryRun
}

Out-Kbrag ""
Out-Kbrag "  dsh-kb-rag  ->  Codex 一键安装" "White"
Write-Info ("模式：" + $mode + $(if ($DryRun) { "（dry-run）" } else { "" }))
if ($Unattended -and $mode -eq "install") {
  Write-Info "无人值守：不提问；CORE（依赖 / 物化 / 插件注册）失败重试一次，仍失败最终 exit 1；MUST（模型）绝不许跳；可选步骤失败或超时 → [!!] 跳过并记录"
}
Write-Info ("仓库根：" + $Layout.Root)
Write-Info ("物化目录：" + $TargetDir)
Write-Info ("知识库：" + $(if ($KbRoot) { $KbRoot } else { "（定位 Python 后按共享 config.json 解析）" }))
Write-Info ("输出格式：" + $Format)

# ---------- 1. 解释器
Write-Step "[1/7] 定位 Python 解释器（需 >= $MinPython）"
$py = $null
if ($mode -eq "uninstall") {
  Write-Info "卸载不需要解释器，跳过"
} else {
  # 与 install.ps1 完全相同的解析顺序（KB_PYTHON → -Python → PATH → DSH 桌面运行时 → 常见目录）
  $basePyInfo = Resolve-KbragBasePython -Prefer $Python
  if (-not $basePyInfo) {
    Write-Fail "找不到 Python $MinPython+（试过 -Python / KB_PYTHON / PATH / DSH 桌面运行时 / 常见安装目录）"
    Write-Info "装一个再重跑：winget install -e --id Python.Python.3.12"
    Write-Info "或显式指定：install-codex.cmd -Python `"C:\Python312\python.exe`""
    # 没有解释器时后面的步骤全都做不了（物化要写 .mcp.json 的解释器路径、冒烟与模型都要 python），
    # 所以这里记录失败后直接收尾 —— 但无人值守也照样写 log/summary 再 exit 1。
    [void](Resolve-KbragFailure -Name "定位 Python" -Tier "core" -Reason "未找到 Python $MinPython+")
    [void](Skip-KbragStep -Name "后续步骤" -Tier "core" -Reason "没有可用解释器：依赖 / 物化 / 冒烟 / 模型都做不了")
    [void](Stop-KbragRun -ExitCode 1)
    exit 1
  }
  Write-Ok ("Python " + $basePyInfo.Version + "  " + $basePyInfo.Exe + "  （来源：" + $basePyInfo.Source + "）")
  $py = [pscustomobject]@{ Exe = $basePyInfo.Exe; Version = $basePyInfo.Version }
  Set-KbragRunPython $py.Exe
  if (-not $KbRoot) {
    # install: root ensure writes recommended default only when no config exists;
    # dry-run / doctor: root show is read-only and never creates the pointer.
    $rootAction = if ($mode -eq "install" -and -not $DryRun) { "ensure" } else { "show" }
    $rootRes = Invoke-KbragRootCommand -PythonExe $py.Exe -Engine $Layout.Engine -Action $rootAction
    if ($rootRes.Ok -and $rootRes.Json -and $rootRes.Json.kb_root) {
      $KbRoot = [string]$rootRes.Json.kb_root
    } else {
      Write-Warn2 ("共享数据根解析失败，退回旧默认 ~/.kb-rag：" + $rootRes.Error)
    }
  }
  # -Doctor 是真只读：不建 venv、不写 python.txt、不跑 pip。体检对象换成
  # "宿主实际会用的那个解释器"：物化 .mcp.json 的 command → python.txt → 共享 venv → 基础解释器。
  # （早先 doctor 会顺手建 venv 并写 python.txt，与文档写的"只读体检"不符。）
  if ($mode -eq "doctor") {
    $probeExe = ""
    $cachedMcpForProbe = Join-Path $TargetDir ("plugins\" + $PluginName + "\.mcp.json")
    if (Test-Path -LiteralPath $cachedMcpForProbe) {
      try {
        $probeJson = Get-Content -LiteralPath $cachedMcpForProbe -Raw -Encoding UTF8 | ConvertFrom-Json
        $probeExe = "$($probeJson.mcpServers.'kb-rag'.command)"
      } catch { $probeExe = "" }
    }
    if (-not $probeExe) { $probeExe = Get-KbragPythonTxt }
    if (-not $probeExe) {
      $venvPlanForProbe = Get-KbragVenvDir -Override $VenvDir
      $candVenv = Join-Path $venvPlanForProbe.Dir "Scripts\python.exe"
      if (Test-Path -LiteralPath $candVenv) { $probeExe = $candVenv }
    }
    if ($probeExe -and (Test-Path -LiteralPath $probeExe)) {
      $probeVer = Test-KbragPythonUsable $probeExe
      if ($probeVer) {
        $py = [pscustomobject]@{ Exe = $probeExe; Version = $probeVer }
        Write-Info ("体检对象（宿主实际会用）：" + $probeExe)
      }
    } else {
      Write-Warn2 "找不到插件实际使用的解释器（物化 .mcp.json / python.txt / venv 都没有）：按基础解释器体检"
    }
  }
  # 1.7.0 起 venv 是**默认**（旧版只在 -Venv 时建，于是默认路径把依赖装进系统 python，
  # 而系统 python 里 sentence-transformers 常因 numpy/scipy ABI 冲突 import 失败）。
  # venv 位置与 DSH 安装器共享：<DSH_HOME>\kb-rag\venv；兼容旧位置 %LOCALAPPDATA%\kb-rag\python。
  if ($mode -ne "install") {
    # doctor / uninstall：解释器解析到此为止（上面已按"宿主实际会用"定好 $py）
  } elseif ($NoVenv) {
    Write-Warn2 "-NoVenv：依赖直接装进 " + $basePyInfo.Exe + "（旧行为，可能影响该解释器里的其它项目）"
  } elseif ($DryRun) {
    $venvPlan = Get-KbragVenvDir -Override $VenvDir
    Write-Info ("dry-run：将建/复用 venv " + $venvPlan.Dir + $(if ($venvPlan.Legacy) { "（复用旧位置 %LOCALAPPDATA%\kb-rag\python）" } else { "" }) + " 并在其中装依赖")
    # venv 已存在就按**它**体检：否则会拿基础解释器的"依赖齐全"骗人（本机实测过：
    # anaconda 里 fitz/faiss/torch 齐，而注册到宿主的 venv 里只有 mcp）。
    $venvExe = Join-Path $venvPlan.Dir "Scripts\python.exe"
    if (Test-Path -LiteralPath $venvExe) {
      $venvVer = Test-KbragPythonUsable $venvExe
      if ($venvVer) {
        $py = [pscustomobject]@{ Exe = $venvExe; Version = $venvVer }
        Write-Info ("dry-run：venv 已存在，按其解释器体检：" + $venvExe)
      }
    } else {
      Write-Info "dry-run：venv 尚未创建 —— 依赖会装进它，而不是上面那个基础解释器"
    }
  } else {
    $venvErr = ""
    $venvInfo = $null
    $swStep = [System.Diagnostics.Stopwatch]::StartNew()
    # CORE 档：失败重试一次（磁盘抖动 / 杀软锁文件是一次性故障，重试常常就过了）
    for ($attempt = 1; $attempt -le 2; $attempt++) {
      try {
        $venvPlan = Get-KbragVenvDir -Override $VenvDir
        $venvInfo = New-KbragVenv -BasePython $basePyInfo.Exe -Dir $venvPlan.Dir
        $venvErr = ""
        break
      } catch {
        $venvErr = $_.Exception.Message
        if ($attempt -lt 2) {
          Write-Warn2 ("准备 venv 失败，重试一次：" + (Get-KbragShort $venvErr 200))
          Start-Sleep -Seconds 1
        }
      }
    }
    $swStep.Stop()
    if ($venvErr) {
      Write-Fail ("准备 venv 失败：" + $venvErr)
      Write-Info ("换一个目录重试：install-codex.cmd -VenvDir `"D:\kbpy`"")
      [void](Resolve-KbragFailure -Name "独立环境（venv）" -Tier "core" -Reason (Get-KbragShort $venvErr 300) -Ms $swStep.ElapsedMilliseconds)
      [void](Skip-KbragStep -Name "后续步骤" -Tier "core" -Reason "venv 没建起来：依赖 / 物化 / 冒烟 / 模型都做不了")
      [void](Stop-KbragRun -ExitCode 1)
      exit 1
    }
    if ($venvInfo.Created) { Write-Ok ("已创建 venv " + $venvInfo.Dir) }
    else { Write-Ok ("复用已有 venv " + $venvInfo.Dir + "（Python " + $venvInfo.Version + "）") }
    if ($venvPlan.Legacy) { Write-Warn2 "复用 1.7/1.8 的旧 venv（%LOCALAPPDATA%\kb-rag\python）；想换共享位置就删掉它再重跑" }
    $py = [pscustomobject]@{ Exe = $venvInfo.Exe; Version = $venvInfo.Version }
    Set-KbragRunPython $py.Exe
    # 解释器写进 <DSH_HOME>\kb-rag\python.txt：插件侧按它解析，DSH 与 Codex 因此用同一个 python
    $txtPath = Write-KbragPythonTxt $py.Exe
    Write-Ok ("解释器已写进 " + $txtPath)
    [void](Complete-KbragStep -Name "独立环境（venv）" -Tier "core" -Detail ($venvInfo.Dir + " · Python " + $venvInfo.Version) -Ms $swStep.ElapsedMilliseconds)
  }
}

# ---------- 2. Codex CLI
Write-Step "[2/7] 定位 Codex CLI（需 >= $MinCodex）"
$codexInfo = Resolve-CodexExe
if (-not $codexInfo) {
  if ($InstallCodex -and $mode -eq "install" -and -not $DryRun) {
    $npm = (Get-Command npm -ErrorAction SilentlyContinue)
    if (-not $npm) {
      Write-Fail "缺 codex CLI，且找不到 npm（Codex 本体需要 Node 18+）"
      Write-Info "先装 Node：winget install -e --id OpenJS.NodeJS.LTS；再重跑本脚本带 -InstallCodex"
      [void](Resolve-KbragFailure -Name "Codex CLI 安装" -Tier "optional" -Reason "缺 codex CLI 且找不到 npm（先装 Node 18+）")
    } else {
      Write-Warn2 "未检测到 codex，尝试 npm i -g @openai/codex（可能需要几分钟）"
      $cliTimeout = Get-KbragTimeout "cli-install"
      $ri = Invoke-KbragNative -Exe $npm.Source -Arguments @("i", "-g", "@openai/codex") `
        -TimeoutSec $cliTimeout -MaxEchoLines 60 -EchoLabel ("npm i -g @openai/codex（最多 " + $cliTimeout + "s）")
      if ($ri.Code -ne 0) {
        Write-Fail ("安装 codex 失败（退出码 " + $ri.Code + "）")
        [void](Resolve-KbragFailure -Name "Codex CLI 安装" -Tier "optional" -Reason ("npm i -g @openai/codex 退出码 " + $ri.Code) -Ms $ri.Ms)
      } else {
        $codexInfo = Resolve-CodexExe
        if ($codexInfo) {
          [void](Complete-KbragStep -Name "Codex CLI 安装" -Tier "optional" -Detail ("npm i -g @openai/codex 成功 · " + $codexInfo.Version) -Ms $ri.Ms)
        }
      }
    }
  }
  if (-not $codexInfo) {
    if ($mode -eq "doctor") {
      Write-Warn2 "未检测到 codex CLI（doctor 继续，其余项照查）"
    } elseif ($mode -eq "uninstall") {
      Write-Warn2 "未检测到 codex CLI：只清物化目录与市场登记文件"
    } else {
      Write-Fail "未检测到 codex CLI。先装 Codex 再来，或让本脚本代装：install-codex.cmd -InstallCodex"
      Write-Info "手动装：npm i -g @openai/codex"
      [void](Resolve-KbragFailure -Name "Codex CLI" -Tier "optional" -Reason "未检测到 codex CLI（插件注册做不了；手动：npm i -g @openai/codex）")
    }
  }
}
if ($codexInfo) {
  $verOk = Test-MinVersion $codexInfo.Version $MinCodex
  if ($verOk) { Write-Ok ("codex CLI " + (($codexInfo.Version -split "\s+")[-1]) + "  " + $codexInfo.Exe) }
  else {
    Write-Warn2 ("codex 版本偏低（" + $codexInfo.Version + " < " + $MinCodex + "）：插件/市场子命令可能不可用，先 npm i -g @openai/codex")
    Add-Problem "codex 版本偏低"
  }
}

# ---------- 3. 依赖（P0：分步装 + 每步日志 + 装完复检）
# 旧实现的三个真坑（docs/CODEX-ONECLICK-PLAN.md §2）：
#   1) `pip install -r mcp-server\requirements.txt` 只装了 mcp —— 那份文件里**只有** mcp 一条；
#      PyMuPDF/numpy/faiss-cpu/sentence-transformers 在仓库根的 requirements.txt 里。
#   2) pip 退出码是 0（确实成功了，只是装的不是想要的东西），安装器就当"依赖已就绪"。
#   3) 成功路径不落盘日志，事后没有任何证据。
# 现在：共享层按 requirements.txt 主装 → importlib 复检 → 缺什么补装什么（每项一步、单独日志）。
Write-Step "[3/7] 检查并安装 Python 依赖（PyMuPDF / numpy / faiss / sentence-transformers / mcp）"
if ($py) {
  $deps = Get-DepState $py.Exe
  $script:DepState = $deps
  # mcp 2.x 不靠 pip 降级环境：物化时把 mcp<2 装进 <plugin>\mcp1（server.py 启动时优先用它）
  $script:NeedVendorMcp = ("$($deps['mcp'])" -like "miss2:*")
  foreach ($name in @("mcp", "fitz", "numpy", "faiss", "sentence_transformers")) {
    $state = "$($deps[$name])"
    if ($state -eq "ok") { Write-Ok ("$name 已装") }
    elseif ($state -like "miss2:*") { Write-Warn2 ("mcp 版本不兼容（" + ($state -replace "^miss2:", "") + "）→ 装进插件自带运行时，不动解释器环境") }
    elseif ($state) { Write-Warn2 ("$name 缺失（" + $state + "）") }
    else { Write-Warn2 ("$name 未探测到") }
  }
  $needInstall = @(@("mcp", "fitz", "numpy", "faiss", "sentence_transformers") | Where-Object {
      "$($deps[$_])" -ne "ok" -and -not ($_ -eq "mcp" -and $script:NeedVendorMcp)
    })
  $req = $Requirements
  if (-not $req) { $req = $Layout.Requirements }
  if ($needInstall.Count -eq 0 -and -not $script:NeedVendorMcp) {
    Write-Ok "依赖齐全，跳过 pip"
  } elseif ($SkipPip -or $mode -eq "uninstall" -or $mode -eq "doctor") {
    # 体检模式必须只读：给修复命令，不替用户动环境（与 npx 那条的 --doctor 一致）
    $why = if ($mode -eq "doctor") { "体检模式不自动安装（只读）" } else { "按 -SkipPip 跳过依赖安装" }
    Write-Warn2 ($why + "；缺依赖时检索会失败")
    if ($req) { Write-Info ("手工修：" + $py.Exe + " -m pip install -r `"" + $req + "`"") }
    # doctor 的问题清单由第 7 步统一汇总（这里只报事实，避免同一件事报两遍）
    if ($mode -ne "doctor") {
      [void](Skip-KbragStep -Name "Python 依赖" -Tier "core" -Reason ("未装依赖（" + ($needInstall -join ", ") + "）：" + $why))
    }
  } elseif ($DryRun) {
    Write-Info ("dry-run：将执行 " + $py.Exe + " -m pip install -r " + $(if ($req) { $req } else { "<内置包列表>" }))
  } else {
    if (-not $req) {
      Write-Warn2 "找不到仓库根 requirements.txt（npm 包应带它）；改用内置包列表"
    } else {
      Write-Info ("依赖清单：" + $req + "（不要用 mcp-server\requirements.txt：那里只有 mcp）")
    }
    $logDir = Join-Path (Join-Path (Get-KbragDshHome) "kb-rag") "logs"
    # mcp 单独一步（它不在仓库根 requirements.txt 里，而在 mcp-server/requirements.txt）：
    # 已在依赖里就跳过；宿主解释器是 mcp 2.x 时不装进解释器，改走进插件自带 mcp1/。
    $extraSpecs = @()
    if (-not $script:NeedVendorMcp -and "$($script:DepState['mcp'])" -ne "ok") { $extraSpecs += "mcp>=1.2.0,<2" }
    $depResult = Install-KbragPythonDeps -PythonExe $py.Exe -Requirements $req `
      -ExtraSpecs $extraSpecs -Mirror $Mirror -LogDir $logDir -Paper:$WithPaper
    foreach ($s in $depResult.Steps) {
      if ($s.Ok) { Write-Info ("pip " + $s.Name + " ✓（日志 " + $s.Log + "）") }
      else { Write-Warn2 ("pip " + $s.Name + " 退出码 " + $s.Code + "（日志 " + $s.Log + "）") }
    }
    if (-not $depResult.Ok) {
      # CORE 档的"重试一次"：整轮再走一遍清华源（共享层内部也会对单个失败步骤换源重试）
      $tunaMirror = "https://pypi.tuna.tsinghua.edu.cn/simple"
      if ($Mirror -ne $tunaMirror) {
        Write-Warn2 "依赖复检未通过，换清华源整轮重试一次"
        $depResult = Install-KbragPythonDeps -PythonExe $py.Exe -Requirements $req `
          -ExtraSpecs $extraSpecs -Mirror $tunaMirror -LogDir $logDir -Paper:$WithPaper
        foreach ($s2 in $depResult.Steps) {
          if ($s2.Ok) { Write-Info ("pip " + $s2.Name + " ✓（日志 " + $s2.Log + "）") }
          else { Write-Warn2 ("pip " + $s2.Name + " 退出码 " + $s2.Code + "（日志 " + $s2.Log + "）") }
        }
      }
    }
    $script:DepState = $depResult.State
    # 可选：kb-paper 论文流水线依赖（PyYAML + python-docx）—— 缺了不影响检索，只提示
    if ($WithPaper) {
      $paperMissingList = @($depResult.PaperMissing)
      if ($paperMissingList.Count -eq 0) {
        Write-Ok "可选论文依赖已就绪：python-docx / PyYAML（kb-paper 用）"
      } else {
        Write-Warn2 ("可选论文依赖没装上（不影响检索）：" + ($paperMissingList -join "、"))
        Write-Info ("手工补：" + $py.Exe + " -m pip install -r requirements-paper.txt（包根那份）")
      }
    } else {
      Write-Info "未装论文流水线可选依赖（PyYAML + python-docx）。需要时：加 -WithPaper"
    }
    if ($depResult.Ok) {
      Write-Ok "依赖已就绪（复检通过：fitz / numpy / faiss / sentence_transformers / mcp）"
      [void](Complete-KbragStep -Name "Python 依赖" -Tier "core" -Detail "fitz / numpy / faiss / sentence_transformers / mcp 全部可导入")
    } else {
      Write-Fail ("依赖复检未通过：" + ($depResult.Missing -join "、"))
      foreach ($log in $depResult.Logs) { Write-Info ("日志：" + $log) }
      if ($req) { Write-Info ("手工修：" + $py.Exe + " -m pip install -r `"" + $req + "`"") }
      Write-Info "换镜像重试：install-codex.cmd -Mirror https://pypi.tuna.tsinghua.edu.cn/simple"
      [void](Resolve-KbragFailure -Name "Python 依赖" -Tier "core" -Reason ("依赖复检未通过：" + ($depResult.Missing -join "、")))    }
  }
} else {
  Write-Info "无解释器，跳过（卸载模式）"
}

if (-not $KbRoot) { $KbRoot = Join-Path $env:USERPROFILE ".kb-rag" }

# ---------- 4. 物化 + 冒烟
Write-Step "[4/7] 物化自包含插件（.mcp.json / skills / mcp\*.py / kb_engine.py）"
$pluginDir = $null
if ($mode -eq "uninstall") {
  Write-Info "跳过"
} elseif ($mode -eq "doctor") {
  $state = if (Test-Path $TargetDir) { "存在" } else { "不存在" }
  Write-Info ("体检模式：不写盘。物化目录" + $state + "（" + $TargetDir + "）")
  $vend = Join-Path $TargetDir ("plugins\" + $PluginName + "\mcp1")
  if (Test-Path $vend) { Write-Info ("自带 mcp 运行时：已安装（" + $vend + "）") }
  else { Write-Info "自带 mcp 运行时：无（宿主解释器的 mcp 需为 1.x）" }
} elseif ($DryRun) {
  Write-Info ("dry-run：将把 " + $Layout.PluginTemplate + " 物化到 " + $TargetDir)
  Write-Info ("dry-run：将注入 mcp-server\*.py + kb_engine.py + 下载器 " + $(if ($Layout.DoiPdf) { (Split-Path -Leaf $Layout.DoiPdf) } else { "(缺)" }) + " / " + $(if ($Layout.DoiPdfBrowser) { (Split-Path -Leaf $Layout.DoiPdfBrowser) } else { "(缺)" }))
  Write-Info ("dry-run：占位符 PYTHON -> " + $py.Exe + " / FORMAT -> " + $Format + " / KB_ROOT -> " + $KbRoot)
} elseif (-not $py) {
  Write-Info "无解释器，跳过物化"
  [void](Skip-KbragStep -Name "物化插件" -Tier "core" -Reason "没有可用解释器（物化要写 .mcp.json 的解释器路径）")
} else {
  try {
    $pluginDir = New-MaterializedPlugin $Layout $py.Exe $KbRoot
    Write-Ok ("物化完成：" + $pluginDir)
    [void](Complete-KbragStep -Name "物化插件" -Tier "core" -Detail $pluginDir)
  } catch {
    Write-Fail ("物化失败：" + $_.Exception.Message)
    [void](Resolve-KbragFailure -Name "物化插件" -Tier "core" -Reason (Get-KbragShort $_.Exception.Message 300))
  }
}

if ($mode -eq "install" -and $pluginDir -and -not $SkipSmoke) {
  Write-Step "[5/7] MCP 冒烟（结构集 $ExpectTools + 必需工具；本机能力隔离不算失败）"
  $smoke = Invoke-Smoke (Join-Path $pluginDir ("plugins\" + $PluginName)) $py.Exe $KbRoot
  if ($smoke.Ok) {
    Write-Ok ("冒烟通过：可用 " + $smoke.Count + " 个工具（结构集 " + $smoke.Structural + "/" + $smoke.StructuralExpected + "），耗时 " + $smoke.Ms + " ms")
    [void](Complete-KbragStep -Name "MCP 冒烟" -Tier "optional" -Detail ("可用 " + $smoke.Count + " 个工具 · 结构集 " + $smoke.Structural + "/" + $smoke.StructuralExpected) -Ms $smoke.Ms)
    if ($smoke.Quarantined.Count -gt 0) {
      foreach ($q in $smoke.Quarantined) { Write-Info ("已隔离 " + $q.name + "：" + $q.reason) }
      Write-Info "隔离是设计行为（本机缺对应能力），不影响安装；kb_mcp_status 可随时复查"
    } else {
      Write-Info (($smoke.Tools | Sort-Object) -join ", ")
    }
  } else {
    Write-Fail ("冒烟失败：" + $smoke.Error)
    if ($smoke.RequiredMissing.Count -gt 0) { Write-Info ("缺少必需工具：" + ($smoke.RequiredMissing -join ", ")) }
    if ($smoke.Stderr) { Write-Info ("python stderr 尾部：" + (($smoke.Stderr -split "`r?`n" | Select-Object -Last 6) -join " / ")) }
    # 冒烟是可选档（契约 §8.1）：失败 / 超时只跳过并记录，不改变退出码
    [void](Resolve-KbragFailure -Name "MCP 冒烟" -Tier "optional" -Reason ("MCP 冒烟失败：" + (Get-KbragShort $smoke.Error 200)) -Ms $smoke.Ms)
  }
} else {
  Write-Step "[5/7] MCP 冒烟"
  Write-Info ($(if ($SkipSmoke) { "按 -SkipSmoke 跳过" } elseif ($DryRun) { "dry-run：跳过真实 stdio 冒烟" } else { "非安装模式，跳过" }))
}

# ---------- 6. 引擎自检（冒烟只验 MCP 协议；这里验引擎真能跑）+ 可选模型预下载
if ($mode -eq "install" -and -not $DryRun) {
  Write-Step "[6/7] 引擎自检（真跑一次 kb_engine.py stats：验证引擎能起、依赖齐全）"
  $probeRoot = Join-Path $env:TEMP ("kbrag-selfcheck-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
  try {
    $payload = (@{ kb_root = $probeRoot } | ConvertTo-Json -Compress)
    $selfTimeout = Get-KbragTimeout "engine-smoke"
    $rn = Invoke-KbragNative -Exe $py.Exe -Arguments @($Layout.Engine, "stats") -StdInText $payload `
      -TimeoutSec $selfTimeout -MaxEchoLines 40 -EchoLabel ("引擎自检（最多 " + $selfTimeout + "s）")
    $raw = "$($rn.Text)".Trim()
    $jline = ($raw -split "`r?`n" | Where-Object { $_.Trim().StartsWith("{") } | Select-Object -Last 1)
    $engineOk = $false
    $engineDetail = $raw
    if ($jline) {
      try {
        $eobj = $jline | ConvertFrom-Json
        $engineOk = [bool]$eobj.ok
        $engineDetail = "$($eobj.error)"
        if ($engineOk) {
          Write-Ok ("引擎自检通过：schema " + $eobj.schema_version + " · parser_rev " + $eobj.parser_rev)
          [void](Complete-KbragStep -Name "引擎自检" -Tier "optional" -Detail ("schema " + $eobj.schema_version + " · parser_rev " + $eobj.parser_rev) -Ms $rn.Ms)
        }
      } catch {
        $engineOk = $false
        $engineDetail = "stats 输出不是 JSON：" + $jline
      }
    }
    if (-not $engineOk) {
      Write-Fail ("引擎自检失败：" + $engineDetail)
      # 可选档：引擎起不来不影响"插件已装好"，只记录（无人值守继续）
      [void](Resolve-KbragFailure -Name "引擎自检" -Tier "optional" -Reason ("引擎自检失败：" + (Get-KbragShort $engineDetail 200)) -Ms $rn.Ms)
    }
  } finally {
    Remove-Item -LiteralPath $probeRoot -Recurse -Force -ErrorAction SilentlyContinue
  }

  $cache = Get-KbragModelCacheState
  if ($cache.Ready) {
    Write-Ok ("模型已在本机缓存（" + $cache.Root + "），无需下载")
    Set-KbragModelsState -Ready $true -Source "cache"
    [void](Complete-KbragStep -Name "模型准备" -Tier "must" -Detail ("已缓存：" + $cache.Root))
  } elseif ($EnsureModels) {
    # roles 必须显式给 embed + rerank：引擎默认只下 embed，漏写会出现
    # "以为预下载完了、首次 deep 检索还要再下 1.1GB"。
    # MUST 档：直连 → 镜像 → 直连重试；未 ready 一律 exit 1（绝不 warning 后 exit 0）。
    Write-Info "量：embed bge-small-zh-v1.5 约 95MB + rerank bge-reranker-base 约 1.1GB"
    $dl = Install-KbragModelsEnsure -PythonExe $py.Exe -Engine $Layout.Engine -KbRoot $KbRoot `
      -LogDir (Join-Path (Join-Path (Get-KbragDshHome) "kb-rag") "logs")
    if ($dl.Ok) {
      Set-KbragModelsState -Ready $true -Attempts $dl.Attempts -Roles $dl.Roles -Source "download"
      Write-Ok "模型已就绪（embed + rerank）"
      [void](Complete-KbragStep -Name "模型准备" -Tier "must" -Detail ("通道 " + ($dl.Attempts -join "→")))
    } else {
      Set-KbragModelsState -Ready $false -Attempts $dl.Attempts -Roles $dl.Roles -Source "download" -Error $dl.Error
      Write-Fail ("模型未就绪：" + (Get-KbragShort $dl.Error 300))
      if ($dl.Log) { Write-Info ("日志：" + $dl.Log) }
      Write-Info "受限网络设 HF_ENDPOINT=https://hf-mirror.com 或 KB_HF_MIRROR_FIRST=1 后重跑"
      Write-Info "模型是 MUST 档：不许跳过 —— 装不成就 exit 1（否则用户以为能用、首次检索才炸）"
      [void](Resolve-KbragFailure -Name "模型准备" -Tier "must" -Reason (Get-KbragShort $dl.Error 300))
    }
  } else {
    Write-Info "未预下载模型：首次检索会自动下载（embed 95MB + rerank 1.1GB）；要现在下就加 -Models（或 -Unattended）"
    Set-KbragModelsState -Ready $false -Source "not-requested"
    [void](Skip-KbragStep -Name "模型准备" -Tier "must" -Reason "未加 -Models：首次检索时自动下载")
  }
} else {
  Write-Step "[6/7] 引擎自检"
  Write-Info ($(if ($DryRun) { "dry-run：跳过引擎自检（会写临时库）" } else { "非安装模式，跳过" }))
}

# ---------- 7. 注册市场 + 装插件 + 校验
if ($mode -eq "doctor") {
  Write-Step "[7/7] 只读检查市场 / 插件 / MCP 注册状态"
} else {
  Write-Step "[7/7] 注册 Codex 市场并安装插件（$Selector）"
}
if ($mode -eq "uninstall") {
  if ($codexInfo) {
    $r = Invoke-Codex $codexInfo.Exe @("plugin", "remove", $Selector)
    if ($r.Code -eq 0) { Write-Ok "已移除插件 $Selector" } else { Write-Warn2 ("移除插件返回：" + (($r.Text -split "`r?`n" | Select-Object -Last 2) -join " / ")) }
    $r = Invoke-Codex $codexInfo.Exe @("plugin", "marketplace", "remove", $MarketplaceName)
    if ($r.Code -eq 0) { Write-Ok "已移除市场 $MarketplaceName" } else { Write-Warn2 ("移除市场返回：" + (($r.Text -split "`r?`n" | Select-Object -Last 2) -join " / ")) }
  }
  # #66 宿主缓存也要 prune：codex 的 plugin remove 不保证清 ~/.codex/plugins/cache/dsh-kb-rag。
  # 不清的话“卸载后重装到旧版本”会静默跑旧引擎（实测踩过）。只删自己的插件目录，不碰宿主其它缓存。
  $cacheRoot = Join-Path $env:USERPROFILE ".codex\plugins\cache\dsh-kb-rag"
  if (Test-Path -LiteralPath $cacheRoot) {
    try { Remove-Item -LiteralPath $cacheRoot -Recurse -Force -ErrorAction Stop; Write-Ok ("已清理宿主缓存：" + $cacheRoot) }
    catch { Write-Warn2 ("宿主缓存清不掉（下次登记可能仍用旧副本）：" + $_.Exception.Message) }
  }
  if (Test-Path $TargetDir) {
    try { Remove-Item -LiteralPath $TargetDir -Recurse -Force -ErrorAction Stop; Write-Ok ("已删除物化目录：" + $TargetDir) }
    catch { Write-Warn2 ("物化目录删不掉：" + $_.Exception.Message) }
  } else { Write-Info "物化目录不存在，跳过" }
  # 顺手清掉因物化留下的空父目录（…\kb-rag\agents\codex），只删空的、只在自己的根下动手
  try {
    $agentRoot = Join-Path $env:LOCALAPPDATA "kb-rag"
    $prune = Split-Path -Parent $TargetDir
    while ($prune -and $prune.Length -gt $agentRoot.Length -and
           $prune.StartsWith($agentRoot, [StringComparison]::OrdinalIgnoreCase) -and
           (Test-Path -LiteralPath $prune) -and
           -not (Get-ChildItem -LiteralPath $prune -Force -ErrorAction SilentlyContinue)) {
      Remove-Item -LiteralPath $prune -Force -ErrorAction SilentlyContinue
      $prune = Split-Path -Parent $prune
    }
  } catch { Write-Info ("空目录清理跳过：" + $_.Exception.Message) }
  Out-Kbrag ""
  Write-Ok "卸载完成。知识库（$KbRoot）与模型缓存保持原样。"
  exit 0
}

if ($DryRun) {
  Write-Info ("dry-run：将执行 codex plugin marketplace add `"" + $TargetDir + "`"")
  Write-Info ("dry-run：将执行 codex plugin add " + $Selector)
  Out-Kbrag ""
  Write-Ok "dry-run 结束，没有改动任何文件。"
  $null = Stop-KbragRun -ExitCode 0
  exit 0
}

# -Doctor：只读。不登记市场、不装插件、不物化、不跑 pip —— 与 npx 那条的 --doctor 语义一致。
# （早先这里会接着走安装分支，结果是"体检"把插件装上了，与文档写的"只读体检"不符。）
if ($mode -eq "doctor") {
  if ($codexInfo) {
    if (Get-MarketplaceListed $codexInfo.Exe) { Write-Ok ("市场 " + $MarketplaceName + " 已登记") }
    else { Write-Warn2 ("市场 " + $MarketplaceName + " 未登记"); Add-Problem "市场未登记" }
    $row = Get-PluginRow $codexInfo.Exe
    if ($row) { Write-Ok ("codex plugin list -> " + $row) }
    else { Write-Warn2 ("codex plugin list 里没有 " + $Selector); Add-Problem "插件未安装" }
    if (Get-McpRow $codexInfo.Exe) { Write-Ok "codex mcp list -> kb-rag 已注册" }
    else { Write-Warn2 "codex mcp list 里没有 kb-rag（.mcp.json 未加载或插件未装）"; Add-Problem "MCP 未注册" }
    # #61 体检必须看**宿主实际加载的那份**：codex 跑的是 ~/.codex/plugins/cache 下的副本，
    # 物化目录改了但没重新登记时，源文件与运行时已经不一致——旧体检只看源，报“全部正常”。
    $stale = Test-CacheStale $TargetDir
    if ($stale.Stale) {
      Write-Warn2 ("宿主缓存落后（" + $stale.Why + "）")
      Add-Problem "宿主缓存过期（install-codex.cmd -Force 重装即刷新）"
    } else {
      Write-Ok "宿主缓存与物化目录一致"
    }
    # 解释器链：插件跑的是 .mcp.json 里那个 python，所以体检要看它 + python.txt
    $cachedMcp = Join-Path $TargetDir ("plugins\" + $PluginName + "\.mcp.json")
    if (Test-Path -LiteralPath $cachedMcp) {
      try {
        $mc = Get-Content -LiteralPath $cachedMcp -Raw -Encoding UTF8 | ConvertFrom-Json
        $cmd = "$($mc.mcpServers.'kb-rag'.command)"
        if ($cmd -and (Test-Path -LiteralPath $cmd)) { Write-Ok ("插件解释器：" + $cmd) }
        elseif ($cmd) { Write-Warn2 ("插件解释器不存在：" + $cmd); Add-Problem "插件解释器失效（重装即修：install-codex.cmd -Force）" }
      } catch { Write-Warn2 ("物化目录里的 .mcp.json 读不出来：" + $_.Exception.Message) }
    }
    $txtPy = Get-KbragPythonTxt
    if ($txtPy) { Write-Ok ("python.txt -> " + $txtPy) }
    else { Write-Warn2 ("python.txt 不存在（" + (Get-KbragPythonTxtPath) + "）：DSH 侧插件会退回 PATH 里的 python") }
  } else {
    Write-Warn2 "无 codex CLI：无法检查插件状态"
    Add-Problem "codex CLI 缺失"
  }
  # 依赖与模型（与 CLI 无关，照样查）
  if ($py) {
    $deps = Get-DepState $py.Exe
    $bad = @(@("fitz", "numpy", "faiss", "sentence_transformers", "mcp") | Where-Object { "$($deps[$_])" -ne "ok" })
    if ($bad.Count -eq 0) { Write-Ok ("依赖齐全（" + $py.Exe + "）") }
    else {
      Write-Warn2 ("依赖缺失（" + $py.Exe + "）：" + (($bad | ForEach-Object { $_ + "=" + "$($deps[$_])" }) -join " "))
      Add-Problem "依赖缺失（install-codex.cmd 重装即补）"
    }
  }
  $cacheState = Get-KbragModelCacheState
  if ($cacheState.Ready) { Write-Ok ("模型已缓存（" + $cacheState.Root + "）") }
  else {
    Write-Warn2 ("模型未全部缓存（embed=" + $cacheState.Embed + " rerank=" + $cacheState.Rerank + "）：-Models 可预下载")
  }
  Out-Kbrag ""
  if ($script:Problems.Count -eq 0) {
    Out-Kbrag "  体检通过 ✔" "Green"
  } else {
    Out-Kbrag ("  体检发现 " + $script:Problems.Count + " 项需要处理：") "Yellow"
    foreach ($p in $script:Problems) { Out-Kbrag ("   - " + $p.Msg) "Yellow" }
  }
  Out-Kbrag ""
  Write-Info "体检只读：不改动任何文件。要修就双击 install-codex.cmd，或 install-codex.cmd -Force 重装"
  if ($script:Problems.Count -gt 0) { exit 1 }
  exit 0
}

if ($codexInfo) {
  $bak = $null
  if ($Force) { $bak = Backup-CodexConfig; if ($bak) { Write-Info ("已备份 Codex 配置：" + $bak) } }

  if ($Force) {
    [void](Invoke-Codex $codexInfo.Exe @("plugin", "remove", $Selector) -Echo)
    [void](Invoke-Codex $codexInfo.Exe @("plugin", "marketplace", "remove", $MarketplaceName) -Echo)
    Write-Info "已按 -Force 先卸旧插件与市场"
  }

  if (Get-MarketplaceListed $codexInfo.Exe) {
    Write-Ok ("市场 " + $MarketplaceName + " 已登记，跳过 marketplace add")
  } else {
    $r = Invoke-Codex $codexInfo.Exe @("plugin", "marketplace", "add", $TargetDir) -Echo
    if ($r.Code -eq 0) { Write-Ok "市场已登记" }
    else {
      Write-Fail ("marketplace add 失败：" + $r.Text)
      Write-Info "若提示 already added from a different source：先 install-codex.cmd -Uninstall 再重装"
      [void](Resolve-KbragFailure -Name "注册市场" -Tier "core" -Reason ("marketplace add 退出码 " + $r.Code) -Ms $r.Ms)
    }
  }

  $row = Get-PluginRow $codexInfo.Exe
  if ($row) {
    Write-Ok ("插件已在位：" + $row)
    $stale = Test-CacheStale $TargetDir
    if ($stale.Stale) {
      # 同版本 plugin add 是 no-op，必须 remove 再 add 才会把新内容拷进缓存
      Write-Info ("codex 缓存副本落后（" + $stale.Why + "）→ 重新登记以刷新")
      [void](Invoke-Codex $codexInfo.Exe @("plugin", "remove", $Selector) -Echo)
      $r = Invoke-Codex $codexInfo.Exe @("plugin", "add", $Selector) -Echo
      if ($r.Code -eq 0) { Write-Ok ("缓存副本已刷新：" + $Selector) }
      else { Write-Warn2 ("plugin add 刷新失败：" + (($r.Text -split "`r?`n" | Select-Object -Last 2) -join " / ")); Add-Problem "缓存副本未刷新" "core" }
    } else {
      Write-Ok "codex 缓存副本与物化目录一致，跳过重装"
    }
  } else {
    $r = Invoke-Codex $codexInfo.Exe @("plugin", "add", $Selector) -Echo
    if ($r.Code -eq 0) {
      Write-Ok ("插件已安装：" + $Selector)
      [void](Complete-KbragStep -Name "注册插件" -Tier "core" -Detail $Selector -Ms $r.Ms)
    } else {
      Write-Fail ("plugin add 失败：" + $r.Text)
      [void](Resolve-KbragFailure -Name "注册插件" -Tier "core" -Reason ("plugin add 退出码 " + $r.Code) -Ms $r.Ms)
    }
  }

  # 校验：插件行 + MCP 行（Codex 不看 PATH，看 config.toml 里这两条）
  $row = Get-PluginRow $codexInfo.Exe
  $mcpRow = Get-McpRow $codexInfo.Exe
  # 校验是可选档（契约 §8.1）：列表里没有 ≠ 装失败，记录后不改退出码；
  # 但"无 codex CLI"意味着这次安装根本没生效 —— 那是 CORE 档。
  if ($row) {
    Write-Ok ("codex plugin list -> " + $row)
    [void](Complete-KbragStep -Name "校验插件登记" -Tier "optional" -Detail $row)
  } else {
    Write-Warn2 "codex plugin list 里没有 $Selector"
    [void](Resolve-KbragFailure -Name "校验插件登记" -Tier "optional" -Reason "codex plugin list 里没有 $Selector")
  }
  if ($mcpRow) {
    Write-Ok "codex mcp list -> kb-rag 已注册"
  } else {
    Write-Warn2 "codex mcp list 里没有 kb-rag（.mcp.json 未加载）"
    [void](Resolve-KbragFailure -Name "校验 MCP 注册" -Tier "optional" -Reason "codex mcp list 里没有 kb-rag（.mcp.json 未加载）")
  }
} else {
  Write-Warn2 "无 codex CLI：物化已完成，装好 Codex 后重跑本脚本即可（幂等）"
  [void](Resolve-KbragFailure -Name "注册插件" -Tier "core" -Reason "无 codex CLI：插件没注册上（物化已完成，装好 Codex 后重跑即可）")
}

# ---------------------------------------------------------------- 汇总
Out-Kbrag ""
if ($script:Problems.Count -eq 0) {
  Out-Kbrag "  安装完成 ✔" "Green"
} else {
  Out-Kbrag ("  安装完成，但有 " + $script:Problems.Count + " 项需要处理：") "Yellow"
  foreach ($p in $script:Problems) {
    $tierTag = ""
    if ($p.Tier -eq "core" -or $p.Tier -eq "must") { $tierTag = "（" + $p.Tier + "：计入退出码）" }
    else { $tierTag = "（可选：已记录，不改退出码）" }
    Out-Kbrag ("   - " + $p.Msg + $tierTag) "Yellow"
  }
}
Out-Kbrag ""
Out-Kbrag "  下一步：" "White"
Write-Info ("1) 校验：  codex plugin list     # 应看到 kb-rag@" + $MarketplaceName + "  installed, enabled")
Write-Info "2) 校验：  codex mcp list        # 应看到 kb-rag  enabled（Env 有 KB_MCP_FORMAT / KB_RAG_ROOT）"
Write-Info "3) 试跑：  codex exec `"用 kb_search 查你库里的主题，并按引用格式给出处`""
Write-Info "4) 空库先入库：让 Codex 调 kb_ingest(paths=[`"D:\your-papers`"])，或用 Zotero：kb_zotero()"
Write-Info "   首次检索会下载模型（bge-small-zh / bge-reranker）；慢就设 HF_ENDPOINT=https://hf-mirror.com 再跑一次"
Write-Info "   回滚：install-codex.cmd -Uninstall（知识库 $KbRoot 不动）"
Out-Kbrag ""
$code = Get-KbragRunExitCode
if ($code -eq 0) {
  # 账本之外的兜底：Problems 里 core/must 档也计入退出码（optional 不算）
  $fatalProblems = @($script:Problems | Where-Object { $_.Tier -eq "core" -or $_.Tier -eq "must" })
  if ($fatalProblems.Count -gt 0) { $code = 1 }
}
if ($code -eq 0) {
  if ($Unattended) { Out-Kbrag "[OK] 无人值守安装完成" "Green" }
} else {
  Out-Kbrag "[XX] 安装未完成（exit 1）：见上面失败的步骤与 install-summary.json" "Red"
}
$code = Stop-KbragRun -ExitCode $code
exit $code
