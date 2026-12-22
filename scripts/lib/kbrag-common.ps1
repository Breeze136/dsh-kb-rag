# dsh-kb-rag — 安装器共享层（Python 解析 / venv / pip 分步安装 / python.txt / HF 镜像探针 / 模型预下载）
#
# 谁在用：scripts/install.ps1（DSH 插件侧）与 scripts/install-codex.ps1（Codex 等宿主侧）
# 都点源引用本文件（. "$PSScriptRoot\lib\kbrag-common.ps1"）。为什么要抽出来：
#   1) 两条安装链必须**用同一个解释器、同一个 venv**（reports/round-1.9-contract.md §3）。
#      以前各写一份探测逻辑，DSH 侧装进系统 python、Codex 侧装进 %LOCALAPPDATA%\kb-rag\python，
#      结果同一台机器上两套半装环境、`python.txt` 不存在、插件各认各的 python。
#   2) pip 的「退出码 0 但其实没装」只能靠**分步 + 装完复检**发现（docs/CODEX-ONECLICK-PLAN.md §2 的 P0）。
#      每一步都落盘日志，失败时贴日志尾部，而不是只打一行"失败"。
#   3) 首次模型下载要按网络现实选通道：先 3 秒探针，不通就直接走镜像，别先撞 20 秒超时。
#
# 约定：
#   * 所有函数只做一件事，返回**证据**（exe / version / 退出码 / 日志路径 / 复检结果），不吞错；
#   * 兼容 Windows PowerShell 5.1（无 ?? / 无三元运算符 / 无 -AsHashtable），中文用 UTF-8 无 BOM 落盘；
#   * 不在系统 Python / DSH 运行时里 pip 安装 —— 依赖只进 venv（-NoVenv 时才回退到基础解释器，
#     并在输出里说明这是旧行为）。

$script:KbragMinPython = "3.9"
#: 依赖分步计划：每步单独 pip install + 单独判退出码 + 单独日志。
#: 顺序有讲究：numpy 先落地（faiss / torch 都依赖它的 ABI），mcp 最后（它和检索栈无关，
#: 但它错版本会让 MCP 服务起不来，单独一步便于定位）。
$script:KbragDepPlan = @(
  @{ Name = "numpy"; Specs = @("numpy>=1.24") },
  @{ Name = "pdf+faiss"; Specs = @("PyMuPDF>=1.24", "faiss-cpu>=1.8") },
  @{ Name = "embed-rerank"; Specs = @("sentence-transformers>=3.0") },
  @{ Name = "figures"; Specs = @("Pillow>=10") },
  @{ Name = "mcp"; Specs = @("mcp>=1.2.0,<2") }
)
#: 没有 requirements.txt 时的兜底包列表（与仓库根 requirements.txt 保持一致）。
$script:KbragDepPackages = @(
  "numpy>=1.24", "PyMuPDF>=1.24", "faiss-cpu>=1.8", "sentence-transformers>=3.0", "Pillow>=10", "mcp>=1.2.0,<2"
)
#: 复检用的模块名（importlib.find_spec，不 import，避免 torch 拖慢）。
#: 复检用的模块名（importlib.find_spec，不 import，避免 torch 拖慢）。
$script:KbragDepModules = @("fitz", "numpy", "faiss", "sentence_transformers", "torch", "PIL", "mcp")

#: kb-paper（论文流水线）的**可选**依赖。默认不装：只做检索/问答的用户不该为
#: PyYAML + python-docx（+ 传递依赖 lxml，约 4.3 MB 下载 / 11.7 MB 装完）付成本。
#: 装法：install.cmd -WithPaper（-WithDocx 是它的旧别名）；macOS/Linux：--with-paper。
#: 缺的时候**只警告不失败** —— 论文链路是可选能力，装不上不该让检索侧装不完。
$script:KbragPaperDepPlan = @(
  @{ Name = "paper-docx"; Specs = @("PyYAML>=6.0", "python-docx>=1.1") }
)
#: 模块名必须是 **import 名**：PyYAML -> yaml，python-docx -> docx。
#: 写成包名（pyyaml / python-docx）会让复检永远判"缺失"，怎么装都过不了。
$script:KbragPaperDepModules = @("docx", "yaml")
#: 复检缺哪个就按哪个补装（key 与上面的 import 名一致）。
$script:KbragPaperRemedies = @{
  "docx" = @("python-docx>=1.1")
  "yaml" = @("PyYAML>=6.0")
}

# ---------------------------------------------------------------- 输出 / 日志

function Write-KbragLog([string]$Path, [string]$Message) {
  if (-not $Path) { return }
  try {
    $dir = Split-Path -Parent $Path
    if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    $line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    [System.IO.File]::AppendAllText($Path, $line + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
  } catch { }
}

function Get-KbragTail([string[]]$Lines, [int]$Count = 6) {
  if (-not $Lines) { return "" }
  $pick = @($Lines | Where-Object { "$_".Trim() } | Select-Object -Last $Count)
  return ($pick -join " / ")
}

# ---------------------------------------------------------------- DSH 环境

function Get-KbragDshHome {
  if ($env:DSH_HOME) { return [System.IO.Path]::GetFullPath($env:DSH_HOME) }
  return (Join-Path $env:USERPROFILE ".dsh")
}

#: DSH 桌面安装目录候选。顺序 = 可靠性降序：
#:  1) 运行中的 DeepSeek Harness.exe 的可执行文件目录（用户可能装在任意盘，这是唯一准确来源）
#:  2) %LOCALAPPDATA%\Programs\DSH Desktop（安装器默认位置）
#:  3) %ProgramFiles%\DSH Desktop / %ProgramFiles(x86)%\DSH Desktop
#: 不硬编码任何个人路径（仓库隐私约定：tracked 文件里不能出现本机绝对路径）。
function Get-KbragDshDirs {
  $dirs = New-Object System.Collections.ArrayList
  $add = {
    param($p)
    if (-not $p) { return }
    try {
      $full = [System.IO.Path]::GetFullPath($p)
      if ((Test-Path -LiteralPath $full) -and -not ($dirs -contains $full)) { [void]$dirs.Add($full) }
    } catch { }
  }
  # 1) 运行中的进程
  try {
    $procs = @(Get-CimInstance Win32_Process -Filter "Name='DeepSeek Harness.exe'" -ErrorAction Stop)
    foreach ($proc in $procs) {
      if ($proc.ExecutablePath) { & $add (Split-Path -Parent $proc.ExecutablePath) }
    }
  } catch { }
  # 2) 默认安装位置
  if ($env:LOCALAPPDATA) { & $add (Join-Path $env:LOCALAPPDATA "Programs\DSH Desktop") }
  if ($env:ProgramFiles) { & $add (Join-Path $env:ProgramFiles "DSH Desktop") }
  if (${env:ProgramFiles(x86)}) { & $add (Join-Path ${env:ProgramFiles(x86)} "DSH Desktop") }
  return @($dirs)
}

#: DSH 桌面自带的 Python 解释器候选（契约 §3 的三条路径 + 运行时目录通配）。
function Get-KbragDshPythonCandidates {
  $out = New-Object System.Collections.ArrayList
  $rel = "resources\runtime\primary-runtime\dependencies\python\python.exe"
  foreach ($dir in (Get-KbragDshDirs)) {
    $cand = Join-Path $dir $rel
    if (Test-Path -LiteralPath $cand) { [void]$out.Add($cand) }
  }
  $dshHome = Get-KbragDshHome
  $runtimes = Join-Path $dshHome "dsh-runtimes"
  $fixed = Join-Path $runtimes "dsh-primary-runtime\dependencies\python\python.exe"
  if (Test-Path -LiteralPath $fixed) { [void]$out.Add($fixed) }
  if (Test-Path -LiteralPath $runtimes) {
    foreach ($dir in @(Get-ChildItem -LiteralPath $runtimes -Directory -ErrorAction SilentlyContinue)) {
      foreach ($sub in @("dependencies\python\python.exe", "python\python.exe")) {
        $cand = Join-Path $dir.FullName $sub
        if ((Test-Path -LiteralPath $cand) -and -not ($out -contains $cand)) { [void]$out.Add($cand) }
      }
    }
  }
  return @($out)
}

#: DSH CLI：PATH 优先，其次桌面安装目录里的 shim（"只有 DSH" 的机器上 PATH 里通常没有 dsh）。
function Resolve-KbragDshCli {
  # Get-Command dsh 在 PowerShell 里通常先命中 dsh.ps1（npm shim 的三胞胎里 .ps1 优先）。
  # .ps1 必须经 powershell 执行、.cmd 必须经 cmd 执行，所以这里优先挑 .exe → .cmd → .ps1，
  # 让"原生 exe"这条最短路径优先（Invoke-KbragNative 两种 shim 都能跑，但越少套壳越好）。
  $all = @(Get-Command dsh -All -ErrorAction SilentlyContinue)
  if ($all.Count -gt 0) {
    $preferred = $null
    foreach ($ext in @(".exe", ".cmd", ".bat", ".ps1")) {
      foreach ($c in $all) {
        if ($c.Source -and $c.Source.ToLower().EndsWith($ext)) { $preferred = $c.Source; break }
      }
      if ($preferred) { break }
    }
    if (-not $preferred) { $preferred = $all[0].Source }
    if ($preferred) { return [pscustomobject]@{ Exe = $preferred; Source = "PATH" } }
  }
  foreach ($dir in (Get-KbragDshDirs)) {
    foreach ($rel in @("resources\runtime\cli\bin\dsh.cmd", "resources\runtime\cli\bin\dsh.exe")) {
      $cand = Join-Path $dir $rel
      if (Test-Path -LiteralPath $cand) { return [pscustomobject]@{ Exe = $cand; Source = "DSH 桌面运行时" } }
    }
  }
  return $null
}

# ---------------------------------------------------------------- Python 解析

function Test-KbragPythonVersion([string]$Exe) {
  if (-not $Exe -or -not (Test-Path -LiteralPath $Exe)) { return $null }
  try {
    $v = & $Exe -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
  } catch { return $null }
  if (-not $v) { return $null }
  $parts = "$v".Trim() -split '\.'
  if ($parts.Count -lt 2) { return $null }
  $major = [int]$parts[0]; $minor = [int]$parts[1]
  if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 9)) { return "$major.$minor" }
  return "$major.$minor"
}

function Test-KbragPythonUsable([string]$Exe) {
  $ver = Test-KbragPythonVersion $Exe
  if (-not $ver) { return $null }
  $parts = $ver -split '\.'
  $major = [int]$parts[0]; $minor = [int]$parts[1]
  if ($major -gt 3 -or ($major -eq 3 -and $minor -ge 9)) { return $ver }
  return $null
}

#: 基础解释器解析（契约 §3 顺序）：
#:   KB_PYTHON → -Prefer/PATH(py -3 / python / python3) → DSH 桌面运行时 → 常见安装目录通配。
#: 返回 @{ Exe; Version; Source } 或 $null。$Exe 一律是**绝对路径**（.mcp.json 里写死的就是它）。
function Resolve-KbragBasePython {
  param([string]$Prefer = "", [switch]$Offline312)

  $seen = @{}
  $candidates = New-Object System.Collections.ArrayList
  # 归一化：只有真正存在的文件才进候选表。$Exe 必须是绝对路径（.mcp.json 里写死的就是它），
  # 所以顺带把 `python` / `py` 这类命令名解析成真实文件。注意 WindowsApps 的 app execution alias
  # 会让 Get-Command 返回 Source 为空的条目 —— 空值必须挡在 Test-Path 之前（5.1 会抛参数绑定错误）。
  $add = {
    param($exe, $source)
    if (-not $exe) { return }
    $full = "$exe".Trim()
    if (-not $full) { return }
    if (-not (Test-Path -LiteralPath $full)) {
      $cmd = Get-Command $full -ErrorAction SilentlyContinue
      if (-not $cmd -or -not $cmd.Source) { return }
      $full = "$($cmd.Source)".Trim()
    }
    if (-not $full -or -not (Test-Path -LiteralPath $full)) { return }
    $key = $full.ToLower()
    if ($seen.ContainsKey($key)) { return }
    $seen[$key] = $true
    [void]$candidates.Add([pscustomobject]@{ Exe = $full; Source = $source })
  }

  if ($env:KB_PYTHON) { & $add $env:KB_PYTHON "KB_PYTHON" }
  if ($Prefer) { & $add $Prefer "-Python / -Python 参数" }
  foreach ($name in @("py", "python", "python3")) {
    $cmd = Get-Command $name -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    if ($name -eq "py") {
      $real = $null
      $pyVersion = if ($Offline312) { "-3.12" } else { "-3" }
      try { $real = (& py $pyVersion -c "import sys; print(sys.executable)" 2>$null) } catch { }
      if ($real) { & $add "$real".Trim() "PATH (py -3)" }
    } else {
      & $add $cmd.Source "PATH ($name)"
    }
  }
  foreach ($cand in (Get-KbragDshPythonCandidates)) { & $add $cand "DSH 运行时" }
  foreach ($globRoot in @(
      (Join-Path $env:LOCALAPPDATA "Programs\Python"),
      "C:\Python*",
      "C:\Program Files\Python*",
      (Join-Path $env:USERPROFILE "anaconda3"),
      (Join-Path $env:USERPROFILE "miniconda3"),
      "C:\ProgramData\anaconda3")) {
    if (-not $globRoot) { continue }
    foreach ($dir in @(Get-ChildItem -Path $globRoot -Directory -ErrorAction SilentlyContinue)) {
      foreach ($rel in @("python.exe", "envs\base\python.exe")) {
        & $add (Join-Path $dir.FullName $rel) "常见安装目录"
      }
    }
    foreach ($rel in @("python.exe")) {
      & $add (Join-Path $globRoot $rel) "常见安装目录"
    }
  }

  foreach ($cand in $candidates) {
    $ver = Test-KbragPythonUsable $cand.Exe
    if ($Offline312 -and $ver -notlike "3.12*") { continue }
    if ($ver) { return [pscustomobject]@{ Exe = $cand.Exe; Version = $ver; Source = $cand.Source } }
  }
  return $null
}

# ---------------------------------------------------------------- venv / python.txt

#: 共享 venv 位置：显式参数 → KB_RAG_VENV → <DSH_HOME>\kb-rag\venv。
#: 兼容旧位置 %LOCALAPPDATA%\kb-rag\python（1.7/1.8 的 Codex 一键安装器产物）：
#: 它存在且新位置不存在时**复用它**，避免同一台机器再下 1.2 GB 依赖。
function Get-KbragVenvDir {
  param([string]$Override = "")
  if ($Override) { return [pscustomobject]@{ Dir = [System.IO.Path]::GetFullPath($Override); Legacy = $false } }
  if ($env:KB_RAG_VENV) { return [pscustomobject]@{ Dir = [System.IO.Path]::GetFullPath($env:KB_RAG_VENV); Legacy = $false } }
  $shared = Join-Path (Join-Path (Get-KbragDshHome) "kb-rag") "venv"
  if (Test-Path -LiteralPath $shared) { return [pscustomobject]@{ Dir = $shared; Legacy = $false } }
  $legacy = $null
  if ($env:LOCALAPPDATA) { $legacy = Join-Path $env:LOCALAPPDATA "kb-rag\python" }
  if ($legacy -and (Test-Path -LiteralPath (Join-Path $legacy "Scripts\python.exe"))) {
    return [pscustomobject]@{ Dir = $legacy; Legacy = $true }
  }
  return [pscustomobject]@{ Dir = $shared; Legacy = $false }
}

#: 建/复用 venv（不继承 site-packages）。返回 @{ Exe; Dir; Version; Created }。
function New-KbragVenv {
  param([string]$BasePython, [string]$Dir)
  if (-not $Dir) { throw "venv 目录为空（用 -VenvDir <目录> 或 KB_RAG_VENV 指定）" }
  # 盘符 / 路径不存在时 Join-Path 只会甩一句"找不到驱动器"并把结果留成 $null，
  # 后面 Test-Path -LiteralPath $null 再报"参数绑定失败"——用户看到的两句都看不懂（真机踩过）。
  # 这里用不碰文件系统的 Path.Combine 先算出路径，再显式校验父目录。
  try {
    $venvPy = [System.IO.Path]::Combine($Dir, "Scripts", "python.exe")
  } catch {
    throw ("venv 目录不可用：" + $Dir + "（" + $_.Exception.Message + "）")
  }
  if (-not $venvPy) { throw ("venv 目录不可用：" + $Dir + "（盘符或路径不存在）") }
  $created = $false
  if (-not (Test-Path -LiteralPath $venvPy)) {
    $parent = Split-Path -Parent $Dir
    if ($parent -and -not (Test-Path -LiteralPath $parent)) {
      try { New-Item -ItemType Directory -Force -Path $parent -ErrorAction Stop | Out-Null }
      catch { throw ("建不了 venv 的父目录 " + $parent + "：" + $_.Exception.Message) }
    }
    $lines = New-Object System.Collections.ArrayList
    & $BasePython -m venv $Dir 2>&1 | ForEach-Object { [void]$lines.Add("$_") }
    $code = $LASTEXITCODE
    if ($code -ne 0 -or -not (Test-Path -LiteralPath $venvPy)) {
      $tail = Get-KbragTail $lines 4
      throw ("创建 venv 失败（退出码 $code）：$Dir" + $(if ($tail) { " · " + $tail } else { "" }))
    }
    $created = $true
  }
  $ver = Test-KbragPythonUsable $venvPy
  if (-not $ver) { throw ("venv 里的解释器不可用：$venvPy") }
  return [pscustomobject]@{ Exe = $venvPy; Dir = $Dir; Version = $ver; Created = $created }
}

function Get-KbragPythonTxtPath { return (Join-Path (Join-Path (Get-KbragDshHome) "kb-rag") "python.txt") }

#: 写 <DSH_HOME>\kb-rag\python.txt（单行：解释器绝对路径）。
#: 插件侧（plugin/host.js）按 KB_PYTHON → python.txt → venv 顺序解析，所以这一步是
#: "安装器与插件用同一个 python" 的落地点；不写的话插件只能猜 PATH 里的 python。
function Write-KbragPythonTxt([string]$PythonExe) {
  $file = Get-KbragPythonTxtPath
  $dir = Split-Path -Parent $file
  if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
  [System.IO.File]::WriteAllText($file, $PythonExe + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
  return $file
}

function Get-KbragPythonTxt {
  $file = Get-KbragPythonTxtPath
  if (-not (Test-Path -LiteralPath $file)) { return $null }
  try {
    $line = (Get-Content -LiteralPath $file -TotalCount 1 -Encoding UTF8)
    if ($line) { $line = "$line".Trim() }
    if ($line -and (Test-Path -LiteralPath $line)) { return $line }
  } catch { }
  return $null
}

# ---------------------------------------------------------------- 依赖（pip 分步）

#: 依赖状态：每个模块一行 "ok" / "miss:异常摘要" / "miss2:版本（mcp 2.x 与 server.py 不兼容）"。
#: 结果走**文件**而不是 stdout —— 第三方包 import 时会往 stdout 打印东西（fitz 1.28 会打印 deprecation），
#: 混进 stdout 后 JSON 解析直接失败，会把已装好的环境误判成"缺失（空）"（2026-11-17 真机复现）。
#: -Modules 可覆盖要探测的模块（见 kb-paper 可选依赖）；-FindSpec 只查存在性、不 import。
function Get-KbragDepState([string]$PythonExe, [string[]]$Modules = @(), [switch]$FindSpec) {
  $mods = if ($Modules -and $Modules.Count -gt 0) { $Modules } else { $script:KbragDepModules }
  $probe = @'
import importlib, importlib.util, json, sys
from importlib import metadata as md
mods = [m for m in sys.argv[2].split(',') if m]
use_find = (len(sys.argv) > 3 and sys.argv[3] == '1')
out = {}
for m in mods:
    try:
        if use_find:
            out[m] = 'ok' if importlib.util.find_spec(m) else 'miss:not installed (find_spec)'
        else:
            importlib.import_module(m)
            out[m] = 'ok'
    except Exception as e:
        out[m] = 'miss:' + type(e).__name__ + ':' + ' '.join(str(e).split())[:120]
if out.get('mcp') == 'ok':
    try:
        ver = md.version('mcp')
        if int(str(ver).split('.')[0]) >= 2:
            out['mcp'] = 'miss2:' + str(ver) + ':FastMCP renamed to MCPServer in mcp 2.x'
    except Exception:
        pass
with open(sys.argv[1], 'w', encoding='utf-8') as f:
    json.dump(out, f)
'@
  $stamp = [guid]::NewGuid().ToString("N")
  $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("kbrag-dep-$stamp.py")
  $outFile = Join-Path ([System.IO.Path]::GetTempPath()) ("kbrag-dep-$stamp.json")
  Set-Content -LiteralPath $tmp -Value $probe -Encoding UTF8
  $state = @{}
  try {
    $findFlag = if ($FindSpec) { "1" } else { "0" }
    & $PythonExe $tmp $outFile ($mods -join ',') $findFlag 2>$null | Out-Null
    $raw = if (Test-Path -LiteralPath $outFile) { (Get-Content -LiteralPath $outFile -Raw -Encoding UTF8).Trim() } else { "" }
    if ($raw) {
      $obj = $raw | ConvertFrom-Json
      foreach ($prop in $obj.PSObject.Properties) { $state[$prop.Name] = "$($prop.Value)" }
    }
  } catch { } finally {
    Remove-Item -LiteralPath $tmp, $outFile -ErrorAction SilentlyContinue
  }
  return $state
}

#: 一步 pip：实时回显 + 落盘日志 + 退出码。返回 @{ Ok; Code; Log; Tail }。
function Invoke-KbragPipStep {
  param(
    [string]$PythonExe,
    [string]$Name,
    [string[]]$Specs,
    [string]$Mirror = "",
    [string]$LogDir = "",
    [switch]$DryRun
  )
  $args = @("-m", "pip", "install", "--disable-pip-version-check", "--no-input", "--timeout", "60", "--retries", "4", "--progress-bar", "off", "--no-compile")
  $args += $Specs
  if ($Mirror) { $args += @("-i", $Mirror) }
  $log = ""
  if ($LogDir) {
    if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Force -Path $LogDir | Out-Null }
    $log = Join-Path $LogDir ("pip-" + ($Name -replace '[^A-Za-z0-9_.-]', '_') + ".log")
  }
  $display = "$PythonExe " + ($args -join " ")
  if ($DryRun) {
    Out-Kbrag ("    [dry-run] " + $display) "DarkGray"
    return [pscustomobject]@{ Ok = $true; Code = 0; Log = $log; Tail = "dry-run 未执行"; Command = $display }
  }
  Out-Kbrag ("    " + $display) "DarkGray"
  $lines = New-Object System.Collections.ArrayList
  & $PythonExe @args 2>&1 | ForEach-Object {
    $text = "$_"
    [void]$lines.Add($text)
    Out-Kbrag ("    " + $text) "DarkGray"
  }
  $code = $LASTEXITCODE
  if ($log) {
    $header = "# {0} · exit={1} · {2}" -f $display, $code, (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
    $body = @($header) + @($lines)
    try { [System.IO.File]::WriteAllLines($log, $body, (New-Object System.Text.UTF8Encoding($false))) } catch { }
  }
  return [pscustomobject]@{
    Ok = ($code -eq 0); Code = $code; Log = $log; Tail = (Get-KbragTail $lines 8); Command = $display
  }
}

#: 依赖安装总入口（P0 修法的落点，docs/CODEX-ONECLICK-PLAN.md §2）：
#:   1) 有 requirements.txt → 先按文件装一次（用户版本约束优先），每步落盘日志 + 判退出码；
#:   2) 装完**逐模块复检**（importlib.find_spec，不 import）；
#:   3) 有模块仍缺失 → 按缺失项补装（PyMuPDF / faiss-cpu / sentence-transformers / mcp 各自一步），
#:      每步单独日志、单独退出码 —— 这就是"pip 退出 0 但包没落地"能定位到具体包的地方；
#:   4) 补装后再复检一次，仍缺就返回 Missing（调用方据此报失败，而不是打一句"装好了"）。
#: 镜像策略：先走 -Mirror / PIP_INDEX_URL，某步失败自动换清华源重试一次。
#: 返回 @{ Ok; Steps; Failed; Missing; Logs; State; Interpreter }。
function Install-KbragPythonDeps {
  param(
    [string]$PythonExe,
    [string]$Requirements = "",
    [string[]]$ExtraSpecs = @(),
    [string]$Mirror = "",
    [string]$LogDir = "",
    [switch]$DryRun,
    [switch]$Paper
  )
  $steps = New-Object System.Collections.ArrayList
  $logs = New-Object System.Collections.ArrayList
  $tuna = "https://pypi.tuna.tsinghua.edu.cn/simple"
  $haveReq = ($Requirements -and (Test-Path -LiteralPath $Requirements))

  # 模块 → 该模块的安装规格（复检失败时按它补装）。torch 单独一步：
  # 它由 sentence-transformers 拖进来，体积最大、失败最常见（网络/磁盘），必须能单独重试。
  $remedies = [ordered]@{
    "numpy"                = @("numpy>=1.24")
    "fitz"                 = @("PyMuPDF>=1.24")
    "faiss"                = @("faiss-cpu>=1.8")
    "sentence_transformers" = @("sentence-transformers>=3.0")
    "PIL"                  = @("Pillow>=10")
    "torch"                = @("torch")
    "mcp"                  = @("mcp>=1.2.0,<2")
  }

  if ($DryRun) {
    if ($haveReq) {
      Out-Kbrag ("    [dry-run] " + $PythonExe + " -m pip install --disable-pip-version-check --no-input -r " + $Requirements) "DarkGray"
    } else {
      foreach ($entry in $script:KbragDepPlan) {
        Out-Kbrag ("    [dry-run] " + $PythonExe + " -m pip install --disable-pip-version-check --no-input " + ($entry.Specs -join " ")) "DarkGray"
      }
    }
    foreach ($spec in $ExtraSpecs) {
      if ($spec) { Out-Kbrag ("    [dry-run] " + $PythonExe + " -m pip install " + $spec) "DarkGray" }
    }
    Out-Kbrag "    [dry-run] 装完复检：importlib.find_spec(fitz / numpy / faiss / sentence_transformers / torch / PIL / mcp)" "DarkGray"
    if ($Paper) {
      foreach ($entry in $script:KbragPaperDepPlan) {
        Out-Kbrag ("    [dry-run] 可选论文依赖：" + $PythonExe + " -m pip install --disable-pip-version-check --no-input " + ($entry.Specs -join " ")) "DarkGray"
      }
      Out-Kbrag ("    [dry-run] 复检 import 名：" + ($script:KbragPaperDepModules -join " / ") + "（缺了只警告，不影响检索）") "DarkGray"
    }
    return [pscustomobject]@{
      Ok = $true; Steps = @(); Failed = @(); Missing = @(); Logs = @(); State = @{}
      Interpreter = $PythonExe; DryRun = $true
      Paper = [bool]$Paper; PaperMissing = @(); PaperState = @{}
    }
  }

  # 1) 主安装：requirements.txt 一步（或兜底包列表分步）
  if ($haveReq) {
    $main = Invoke-KbragPipStep -PythonExe $PythonExe -Name "requirements" -Specs @("-r", $Requirements) `
      -Mirror $Mirror -LogDir $LogDir
    [void]$steps.Add([pscustomobject]@{ Name = "requirements.txt"; Ok = $main.Ok; Code = $main.Code; Log = $main.Log })
    if ($main.Log) { [void]$logs.Add($main.Log) }
    if (-not $main.Ok -and $Mirror -ne $tuna) {
      Out-Kbrag "    首次失败，换清华源重试一次" "Yellow"
      $retry = Invoke-KbragPipStep -PythonExe $PythonExe -Name "requirements-cn" -Specs @("-r", $Requirements) `
        -Mirror $tuna -LogDir $LogDir
      [void]$steps.Add([pscustomobject]@{ Name = "requirements.txt（清华源）"; Ok = $retry.Ok; Code = $retry.Code; Log = $retry.Log })
      if ($retry.Log) { [void]$logs.Add($retry.Log) }
    }
  } else {
    Out-Kbrag ("    没有 requirements.txt，用内置包列表（" + ($script:KbragDepPackages -join " ") + "）") "DarkGray"
    foreach ($entry in $script:KbragDepPlan) {
      $res = Invoke-KbragPipStep -PythonExe $PythonExe -Name $entry.Name -Specs $entry.Specs -Mirror $Mirror -LogDir $LogDir
      [void]$steps.Add([pscustomobject]@{ Name = $entry.Name; Ok = $res.Ok; Code = $res.Code; Log = $res.Log })
      if ($res.Log) { [void]$logs.Add($res.Log) }
      if (-not $res.Ok -and $Mirror -ne $tuna) {
        $res2 = Invoke-KbragPipStep -PythonExe $PythonExe -Name ($entry.Name + "-cn") -Specs $entry.Specs -Mirror $tuna -LogDir $LogDir
        [void]$steps.Add([pscustomobject]@{ Name = $entry.Name + "（清华源）"; Ok = $res2.Ok; Code = $res2.Code; Log = $res2.Log })
        if ($res2.Log) { [void]$logs.Add($res2.Log) }
      }
    }
  }
  foreach ($spec in $ExtraSpecs) {
    if (-not $spec) { continue }
    $res = Invoke-KbragPipStep -PythonExe $PythonExe -Name ("extra-" + ($spec -split '[><=]')[0]) -Specs @($spec) `
      -Mirror $Mirror -LogDir $LogDir
    [void]$steps.Add([pscustomobject]@{ Name = $spec; Ok = $res.Ok; Code = $res.Code; Log = $res.Log })
    if ($res.Log) { [void]$logs.Add($res.Log) }
  }

  # 2) 复检 → 3) 按缺失项补装（每项一步、单独日志）→ 4) 再复检
  $state = Get-KbragDepState $PythonExe
  $missingModules = @($script:KbragDepModules | Where-Object { "$($state[$_])" -ne "ok" })
  if ($missingModules.Count -gt 0) {
    Out-Kbrag ("    复检发现缺失：" + ($missingModules -join "、") + " → 逐项补装") "Yellow"
    foreach ($mod in $missingModules) {
      $specs = $remedies[$mod]
      if (-not $specs) { continue }
      $name = "remedy-" + $mod
      $res = Invoke-KbragPipStep -PythonExe $PythonExe -Name $name -Specs $specs -Mirror $Mirror -LogDir $LogDir
      [void]$steps.Add([pscustomobject]@{ Name = $name; Ok = $res.Ok; Code = $res.Code; Log = $res.Log })
      if ($res.Log) { [void]$logs.Add($res.Log) }
      if (-not $res.Ok -and $Mirror -ne $tuna) {
        $res2 = Invoke-KbragPipStep -PythonExe $PythonExe -Name ($name + "-cn") -Specs $specs -Mirror $tuna -LogDir $LogDir
        [void]$steps.Add([pscustomobject]@{ Name = $name + "（清华源）"; Ok = $res2.Ok; Code = $res2.Code; Log = $res2.Log })
        if ($res2.Log) { [void]$logs.Add($res2.Log) }
      }
    }
    $state = Get-KbragDepState $PythonExe
  }

  $missing = @()
  foreach ($mod in $script:KbragDepModules) {
    $value = "$($state[$mod])"
    if ($value -ne "ok") { $missing += ("$mod" + $(if ($value) { "（$value）" } else { "（未探测到）" })) }
  }
  # 5) 可选：kb-paper 论文流水线依赖（PyYAML + python-docx）。默认不装。
  #    与上面的核心依赖**分开算账**：缺了只警告，不影响 Ok —— 检索侧装成功就算成功，
  #    论文链路是可选用途，不该因为 pip 没下到 lxml 让整个安装返回失败。
  $paperState = @{}
  $paperMissing = @()
  if ($Paper) {
    $paperState = Get-KbragDepState $PythonExe -Modules $script:KbragPaperDepModules -FindSpec
    $paperMissing = @($script:KbragPaperDepModules | Where-Object { "$($paperState[$_])" -ne "ok" })
    if ($paperMissing.Count -gt 0) {
      Out-Kbrag ("    可选论文依赖缺失：" + ($paperMissing -join "、") + " -> 逐项补装") "Yellow"
      foreach ($mod in $paperMissing) {
        $specs = $script:KbragPaperRemedies[$mod]
        if (-not $specs) { continue }
        $name = "paper-" + $mod
        $res = Invoke-KbragPipStep -PythonExe $PythonExe -Name $name -Specs $specs -Mirror $Mirror -LogDir $LogDir
        [void]$steps.Add([pscustomobject]@{ Name = $name; Ok = $res.Ok; Code = $res.Code; Log = $res.Log })
        if ($res.Log) { [void]$logs.Add($res.Log) }
        if (-not $res.Ok -and $Mirror -ne $tuna) {
          $res2 = Invoke-KbragPipStep -PythonExe $PythonExe -Name ($name + "-cn") -Specs $specs -Mirror $tuna -LogDir $LogDir
          [void]$steps.Add([pscustomobject]@{ Name = $name + "（清华源）"; Ok = $res2.Ok; Code = $res2.Code; Log = $res2.Log })
          if ($res2.Log) { [void]$logs.Add($res2.Log) }
        }
      }
      $paperState = Get-KbragDepState $PythonExe -Modules $script:KbragPaperDepModules -FindSpec
      $paperMissing = @($script:KbragPaperDepModules | Where-Object { "$($paperState[$_])" -ne "ok" })
    }
  }

  $failedSteps = @($steps | Where-Object { -not $_.Ok })
  return [pscustomobject]@{
    Ok = ($missing.Count -eq 0)
    Steps = @($steps)
    Failed = $failedSteps
    Missing = $missing
    Logs = @($logs)
    State = $state
    Interpreter = $PythonExe
    Requirements = $Requirements
    Paper = [bool]$Paper
    PaperMissing = $paperMissing
    PaperState = $paperState
  }
}

# ---------------------------------------------------------------- 网络 / HF 镜像

#: 3 秒 TCP 探针（DNS + connect 都算在预算内）：判断直连 huggingface.co 是否可行。
#: 为什么要探针：直连失败在 huggingface_hub 上要撞到第一个超时才回落镜像（默认 60s），
#: 首装用户看到的是"卡住不动"。3 秒判定直接把通道选对。
function Test-KbragTcp {
  param([string]$HostName = "huggingface.co", [int]$Port = 443, [int]$TimeoutMs = 3000)
  $client = New-Object System.Net.Sockets.TcpClient
  try {
    $iar = $client.BeginConnect($HostName, $Port, $null, $null)
    if (-not $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)) { return $false }
    $client.EndConnect($iar)
    return $true
  } catch {
    return $false
  } finally {
    try { $client.Close() } catch { }
  }
}

#: 模型下载通道决策：KB_HF_MIRROR_FIRST=1 直接 cn；否则 3 秒探针失败也直接 cn；否则 auto（直连→镜像）。
#: 返回 @{ Mirror = "auto"|"cn"; Reason = "..." }。
function Get-KbragMirrorDecision {
  param([int]$TimeoutMs = 3000)
  $flag = "$($env:KB_HF_MIRROR_FIRST)".ToLower()
  if ($flag -in @("1", "true", "yes")) {
    return [pscustomobject]@{ Mirror = "cn"; Reason = "KB_HF_MIRROR_FIRST 已开启：直接走镜像（hf-mirror.com）" }
  }
  if ($env:HF_ENDPOINT) {
    return [pscustomobject]@{ Mirror = "cn"; Reason = "已设 HF_ENDPOINT=$($env:HF_ENDPOINT)：按镜像通道下载" }
  }
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $ok = Test-KbragTcp -HostName "huggingface.co" -Port 443 -TimeoutMs $TimeoutMs
  $sw.Stop()
  if ($ok) {
    return [pscustomobject]@{ Mirror = "auto"; Reason = ("huggingface.co 可达（{0} ms）：直连优先，失败自动转镜像" -f $sw.ElapsedMilliseconds) }
  }
  return [pscustomobject]@{ Mirror = "cn"; Reason = ("huggingface.co 在 {0} ms 内不可达：直接走镜像，不再撞直连超时" -f $TimeoutMs) }
}

#: 用指定解释器预下载嵌入 + 精排模型（走引擎的 models_download，argv 传 JSON）。
#: 注意 roles 必须显式给两个：引擎默认只下 embed（BAAI/bge-small-zh-v1.5），
#: 漏写 roles 会出现"以为预下载完了、首次 deep 检索还要再下 1.1 GB"。
function Invoke-KbragModelsDownload {
  param(
    [string]$PythonExe,
    [string]$Engine,
    [string]$KbRoot = "",
    [string]$Mirror = "auto",
    [string]$LogDir = "",
    [string]$Tag = "",
    [switch]$DryRun
  )
  if (-not (Test-Path -LiteralPath $Engine)) {
    return [pscustomobject]@{ Ok = $false; Error = "找不到引擎：$Engine"; Json = $null; Log = "" }
  }
  if (-not $KbRoot) { $KbRoot = Join-Path $env:USERPROFILE ".kb-rag" }
  $payload = @{ kb_root = $KbRoot; roles = @("embed", "rerank"); mirror = $Mirror } | ConvertTo-Json -Compress
  $log = ""
  if ($LogDir) {
    if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Force -Path $LogDir | Out-Null }
    $log = Join-Path $LogDir ("models-download" + $Tag + ".log")
  }
  if ($DryRun) {
    Out-Kbrag ("    [dry-run] " + $PythonExe + " " + $Engine + " models_download " + $payload) "DarkGray"
    return [pscustomobject]@{ Ok = $true; Error = ""; Json = $null; Log = $log; Payload = $payload }
  }
  # 必须把 JSON 里的双引号转义成 \"：PowerShell 5.1 调原生 exe 时会把它当引号吃掉。
  # 实测 `& $py $engine models_download $payload` 传给引擎的是
  # {kb_root:C:\x,mirror:cn,roles:[embed,rerank]} → 引擎报 "bad argv JSON"。
  # 也就是说 1.7.0 之前 PowerShell 侧的模型预下载一次都没真正成功过（只走过"已缓存"分支）。
  # （bash 侧没有这个问题，install.sh 里照原样传。）
  $payloadArg = $payload
  if ($PSVersionTable.PSVersion.Major -lt 7 -or $PSNativeCommandArgumentPassing -notin @('Standard','Windows')) {
    $payloadArg = $payload -replace '"', '\"'
  }
  $lines = New-Object System.Collections.ArrayList
  & $PythonExe $Engine "models_download" $payloadArg 2>&1 | ForEach-Object {
    $text = "$_"
    [void]$lines.Add($text)
    Out-Kbrag ("    " + $text) "DarkGray"
  }
  $code = $LASTEXITCODE
  $jline = ($lines | Where-Object { "$_".Trim().StartsWith("{") } | Select-Object -Last 1)
  $obj = $null
  if ($jline) { try { $obj = $jline | ConvertFrom-Json } catch { $obj = $null } }
  if ($log) {
    $body = @("# $PythonExe $Engine models_download $payload · exit=$code") + @($lines)
    try { [System.IO.File]::WriteAllLines($log, $body, (New-Object System.Text.UTF8Encoding($false))) } catch { }
    # 多通道重试时每次一条 models-download-<i>-<mirror>.log；同时把最近一次镜像到
    # models-download.log —— 文档与排障命令引用的就是这个名字，不能因为加了 Tag 就消失。
    if ($Tag) {
      try {
        $latest = Join-Path $LogDir "models-download.log"
        [System.IO.File]::WriteAllLines($latest, $body, (New-Object System.Text.UTF8Encoding($false)))
      } catch { }
    }
  }
  return [pscustomobject]@{
    Ok = ($code -eq 0 -and $obj -and $obj.ok -eq $true -and
          $obj.roles.embed.ready -eq $true -and $obj.roles.rerank.ready -eq $true)
    Error = $(if ($obj -and $obj.error) { "$($obj.error)" } else { Get-KbragTail $lines 4 })
    Json = $obj
    Log = $log
    Payload = $payload
    Code = $code
  }
}

# ---------------------------------------------------------------- 统一数据根（引擎 root 命令）

#: 调用引擎 `root` 命令：`python kb_engine.py root <show|init> '<JSON>'`。
#: 推荐盘 / 配置路径 / kb_root / 模型缓存的解析全部由引擎完成，安装器不重写一套算法。
#: 注意：root 命令即使业务失败也可能退出码为 0（JSON 里 ok=false），必须同时判 ok。
#: 返回 @{ Ok; Json; Error; Raw; Code; TimedOut }。
function Invoke-KbragRootCommand {
  param(
    [string]$PythonExe,
    [string]$Engine,
    [string]$Action = "show",
    [string]$DataRoot = "",
    [int]$TimeoutSec = 0
  )
  if (-not $TimeoutSec) { $TimeoutSec = Get-KbragTimeout "root" }
  $payload = '{"action":"show"}'
  if ($Action -ne "show") {
    $fields = @{ action = $Action }
    if ($DataRoot) { $fields["data_root"] = $DataRoot }
    $payload = $fields | ConvertTo-Json -Compress
  }
  $r = Invoke-KbragNative -Exe $PythonExe -Arguments @($Engine, "root", $Action, $payload) `
    -TimeoutSec $TimeoutSec -NoEcho
  $raw = "$($r.StdOut)"
  $obj = $null
  $jline = @($raw -split "`r?`n" | Where-Object { "$_".Trim().StartsWith("{") } | Select-Object -Last 1)
  if ($jline.Count -gt 0) {
    try { $obj = ("$($jline[0])" | ConvertFrom-Json) } catch { $obj = $null }
  }
  $ok = ($r.Code -eq 0 -and $obj -and $obj.ok -eq $true)
  $err = ""
  if (-not $ok) {
    if ($r.TimedOut) { $err = "root " + $Action + " 超过 " + $TimeoutSec + "s 未返回" }
    elseif ($obj -and $obj.error) { $err = "$($obj.error)" }
    else { $err = Get-KbragShort ("$($r.StdOut) $($r.StdErr)".Trim()) 300 }
    if (-not $err) { $err = "root " + $Action + " 退出码 " + $r.Code }
  }
  return [pscustomobject]@{ Ok = [bool]$ok; Json = $obj; Error = $err; Raw = $raw; Code = $r.Code; TimedOut = $r.TimedOut }
}

#: 读取共享数据根配置状态（只读；root show 不写任何文件）。失败返回 $null。
function Get-KbragRootState {
  param([string]$PythonExe = "", [string]$Engine = "")
  if (-not $PythonExe -or -not $Engine) { return $null }
  if (-not (Test-Path -LiteralPath $Engine)) { return $null }
  $r = Invoke-KbragRootCommand -PythonExe $PythonExe -Engine $Engine -Action "show"
  if ($r.Ok -and $r.Json) { return $r.Json }
  return $null
}

#: 共享配置文件路径：KB_RAG_CONFIG → Windows %LOCALAPPDATA%\kb-rag\config.json
#: → POSIX ${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json（与引擎 _root_config_path 一致）。
function Get-KbragConfigPath {
  if ($env:KB_RAG_CONFIG) { return [System.IO.Path]::GetFullPath($env:KB_RAG_CONFIG) }
  if ($env:LOCALAPPDATA) { return [System.IO.Path]::Combine($env:LOCALAPPDATA, "kb-rag", "config.json") }
  $xdg = $env:XDG_CONFIG_HOME
  if (-not $xdg) { $xdg = [System.IO.Path]::Combine($env:USERPROFILE, ".config") }
  return [System.IO.Path]::Combine($xdg, "kb-rag", "config.json")
}

#: 读 config.json（不存在 / 坏 JSON → $null，不抛错）。只读，不写。
function Read-KbragConfig {
  $path = Get-KbragConfigPath
  if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
  try {
    $raw = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
    if (-not "$raw".Trim()) { return $null }
    return ($raw | ConvertFrom-Json)
  } catch {
    return $null
  }
}

#: 模型缓存根的解析（只读）：HF_HUB_CACHE → HUGGINGFACE_HUB_CACHE → HF_HOME\hub
#: → （给了解释器时）引擎 root show 的 hf_hub_cache → config.json 的 hf_hub_cache
#: → <data_root>\models\huggingface\hub → 旧默认 ~/.cache/huggingface/hub。
#: 显式环境变量永远优先，绝不被配置覆盖。
function Get-KbragHfCacheRoot {
  param([string]$PythonExe = "", [string]$Engine = "")
  if ($env:HF_HUB_CACHE) { return $env:HF_HUB_CACHE }
  if ($env:HUGGINGFACE_HUB_CACHE) { return $env:HUGGINGFACE_HUB_CACHE }
  if ($env:HF_HOME) { return (Join-Path $env:HF_HOME "hub") }
  if ($PythonExe -and $Engine) {
    $state = Get-KbragRootState -PythonExe $PythonExe -Engine $Engine
    if ($state -and $state.hf_hub_cache) { return [string]$state.hf_hub_cache }
  }
  $cfg = Read-KbragConfig
  if ($cfg) {
    if ($cfg.hf_hub_cache) { return [string]$cfg.hf_hub_cache }
    if ($cfg.data_root) {
      return [System.IO.Path]::Combine([string]$cfg.data_root, "models", "huggingface", "hub")
    }
  }
  if ($env:XDG_CACHE_HOME) { return (Join-Path $env:XDG_CACHE_HOME "huggingface\hub") }
  return (Join-Path $env:USERPROFILE ".cache\huggingface\hub")
}

#: 模型缓存状态（只 stat，不联网）：返回 @{ Embed; Rerank; Ready }。
#: 缓存根与引擎共用同一套解析（见 Get-KbragHfCacheRoot）；-PythonExe/-Engine 给出时
#: 直接用引擎 root show 的结果，避免 PowerShell 与引擎各算各的。
function Get-KbragModelCacheState {
  param([string]$EmbedModel = "", [string]$RerankModel = "", [string]$PythonExe = "", [string]$Engine = "")
  if (-not $EmbedModel) { $EmbedModel = if ($env:KB_EMBED_MODEL) { $env:KB_EMBED_MODEL } else { "BAAI/bge-small-zh-v1.5" } }
  if (-not $RerankModel) { $RerankModel = if ($env:KB_RERANK_MODEL) { $env:KB_RERANK_MODEL } else { "BAAI/bge-reranker-base" } }
  $root = Get-KbragHfCacheRoot -PythonExe $PythonExe -Engine $Engine
  $check = {
    param($model)
    if (Test-Path -LiteralPath $model -PathType Container) {
      $dirs = @(Get-Item -LiteralPath $model)
    } else {
      $dir = Join-Path $root ("models--" + ($model -replace '/', '--') + "\snapshots")
      $dirs = @(Get-ChildItem -Directory -LiteralPath $dir -ErrorAction SilentlyContinue)
    }
    foreach ($snapshot in $dirs) {
      $files = @(Get-ChildItem -File -LiteralPath $snapshot.FullName -ErrorAction SilentlyContinue)
      # HF 的链接在 Windows 上 Length 可能为零。打开文件以检查实际目标。
      $cfg = $false
      $weights = $false
      foreach ($file in $files) {
        if ($file.Name -notmatch '^(config|modules)\.json$|\.(safetensors|bin|onnx|pt|pth|ckpt)$') { continue }
        $stream = $null
        try {
          $stream = [IO.File]::OpenRead($file.FullName)
          if ($stream.Length -gt 0) {
            if ($file.Extension -eq '.json') { $cfg = $true } else { $weights = $true }
          }
        } catch { continue } finally { if ($stream) { $stream.Dispose() } }
        if ($cfg -and $weights) { return $true }
      }
    }
    return $false
  }
  $embed = & $check $EmbedModel
  $rerank = & $check $RerankModel
  return [pscustomobject]@{ Embed = [bool]$embed; Rerank = [bool]$rerank; Ready = ([bool]$embed -and [bool]$rerank); Root = $root; EmbedModel = $EmbedModel; RerankModel = $RerankModel }
}

# ================================================================ 无人值守运行账本
#
# 用户口径（reports/round-1.9-contract.md §8）：
#   「让整个系统流畅运行，可以完成无人运作；实际运行哪个地方过不去或者超时严重，
#     跳过并记录就行 —— 除了模型下载。」
#
# 三档（§8.1）：
#   core     缺了系统跑不起来（Python 依赖、插件安装）→ 失败重试一次，仍失败最终 exit 1
#   must     模型就绪（roles=embed+rerank）→ **绝不许跳**；未 ready 一律 exit 1，
#            **不许**把模型失败降级成 warning 后 exit 0
#   optional 体检类（引擎冒烟 / MCP 冒烟 / Node/pnpm / Codex CLI 安装 / doctor 校验）
#            → 失败或超时打 `[!!] 跳过：原因`，记 summary，继续，不影响退出码
#
# 记录面（§8.2）：
#   <DSH_HOME>\kb-rag\logs\install-<yyyyMMdd-HHmmss>.log   全文 tee（含子命令回显）
#   <DSH_HOME>\kb-rag\logs\install-summary.json            steps[]/skipped[]/failed[]/models_ready/duration_s
# -DryRun 零写入：不建目录、不建 log/summary（Start-KbragRun / Write-KbragRunSummary 都判 -DryRun）。
#
# 为什么放在共享层：两条安装链（install.ps1 / install-codex.ps1）必须用**同一套分级、
# 同一份总结格式**，否则「哪一步算可选」会在两处漂移。

#: 步骤档位常量（写错档位是本模块唯一的"静默失效"风险，所以只用这三个字符串）。
$script:KbragTierCore = "core"
$script:KbragTierMust = "must"
$script:KbragTierOptional = "optional"
$script:KbragRun = $null
$script:KbragLogWriter = $null

#: 外部命令超时（秒）。可选步骤不许无限等待（§8.3）；超时按失败处理 → 跳过 + 记录。
#: 名字 = 步骤 id（install.ps1 / install-codex.ps1 里调用 Invoke-KbragNative/Invoke-Smoke 时传）。
#: KB_INSTALL_TIMEOUT 可整体覆盖（调时序、压测、CI 缩短等待用）。
$script:KbragTimeouts = @{
  "root"         = 60
  "engine-smoke" = 240
  "mcp-smoke"    = 240
  "node-check"   = 90
  "pnpm-install" = 600
  "cli-install"  = 900
  "plugin-add"   = 900
  "verify"       = 180
}

function Get-KbragTimeout([string]$Name, [int]$Default = 180) {
  $override = "$($env:KB_INSTALL_TIMEOUT)"
  if ($override -and $override -match '^[0-9]+$') {
    try { return [int]$override } catch { }
  }
  if ($script:KbragTimeouts.ContainsKey($Name)) { return [int]$script:KbragTimeouts[$Name] }
  return $Default
}

function Get-KbragRun { return $script:KbragRun }

function Test-KbragUnattended {
  if ($script:KbragRun) { return [bool]$script:KbragRun.Unattended }
  return $false
}

#: 统一的输出出口：控制台 + 日志文件（"全文 tee"）。所有 Write-* 都经过它，
#: 子命令回显也走它 —— 这样日志就是用户看到的全文，不需要再看别的文件。
function Out-Kbrag {
  param([string]$Text = "", [string]$Color = "")
  try {
    if ($Color) { Write-Host $Text -ForegroundColor $Color } else { Write-Host $Text }
  } catch { }
  $w = $script:KbragLogWriter
  if ($w) { try { $w.WriteLine($Text) } catch { } }
}

#: 把子命令输出逐行回显（并进日志）。$MaxLines 兜底：npm/pip 之类可能几千行。
function Write-KbragChildOutput([string]$Text, [int]$MaxLines = 200) {
  if (-not $Text) { return }
  $lines = @("$Text" -split "`r?`n")
  $n = 0
  foreach ($line in $lines) {
    $t = "$line"
    if (-not $t.Trim()) { continue }
    $n++
    if ($MaxLines -gt 0 -and $n -gt $MaxLines) {
      Out-Kbrag ("    …（输出超过 " + $MaxLines + " 行，其余见日志）") "DarkGray"
      break
    }
    Out-Kbrag ("    " + $t) "DarkGray"
  }
}

function Get-KbragShort([string]$Text, [int]$Max = 200) {
  if (-not $Text) { return "" }
  $t = ("$Text".Trim() -replace '\s+', ' ')
  if ($t.Length -le $Max) { return $t }
  return $t.Substring(0, $Max) + "…"
}

#: 开一轮运行：建账本、开日志（-DryRun 时两者都不建）。返回账本对象。
function Start-KbragRun {
  param(
    [switch]$Unattended,
    [switch]$DryRun,
    [string]$LogDir = "",
    [string]$Label = "install"
  )
  $now = Get-Date
  $stamp = $now.ToString("yyyyMMdd-HHmmss")
  $log = ""
  $summary = ""
  # -DryRun 一律零写入：目录都不建（要能直接比对 mtime / 目录清单，见 §8.4）。
  if ($LogDir -and -not $DryRun) {
    try {
      if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Force -Path $LogDir | Out-Null }
      $log = Join-Path $LogDir ("install-" + $stamp + ".log")
      $summary = Join-Path $LogDir "install-summary.json"
      $script:KbragLogWriter = New-Object System.IO.StreamWriter($log, $true, (New-Object System.Text.UTF8Encoding($false)))
      $script:KbragLogWriter.AutoFlush = $true
    } catch {
      $script:KbragLogWriter = $null
      $log = ""
      $summary = ""
    }
  }
  $modeText = "交互"
  if ($Unattended) { $modeText = "无人值守" }
  $run = [pscustomobject]@{
    Label      = $Label
    Unattended = [bool]$Unattended
    DryRun     = [bool]$DryRun
    Log        = $log
    Summary    = $summary
    LogDir     = $LogDir
    StartedAt  = $now
    Python     = ""
    Steps      = (New-Object System.Collections.ArrayList)
    Skipped    = (New-Object System.Collections.ArrayList)
    Failed     = (New-Object System.Collections.ArrayList)
    Notes      = (New-Object System.Collections.ArrayList)
    ModelsReady = $false
    Models     = $null
  }
  $script:KbragRun = $run
  Out-Kbrag ("=== " + $Label + " · " + $now.ToString("yyyy-MM-dd HH:mm:ss") + " · 模式=" + $modeText + $(if ($DryRun) { " · dry-run（零写入）" } else { "" })) "DarkGray"
  if ($log) { Out-Kbrag ("=== 日志：" + $log) "DarkGray" }
  return $run
}

function Set-KbragRunPython([string]$Path) {
  if ($script:KbragRun) { $script:KbragRun.Python = "$Path" }
}

#: 记一步成功。
function Complete-KbragStep {
  param([string]$Name, [string]$Tier = "optional", [string]$Detail = "", [int]$Ms = 0)
  $run = $script:KbragRun
  if (-not $run) { return $null }
  $rec = [pscustomobject]@{ name = $Name; tier = $Tier; status = "ok"; detail = (Get-KbragShort $Detail); ms = $Ms }
  [void]$run.Steps.Add($rec)
  return $rec
}

#: 记一步跳过，并按契约 §8.1 打印 `[!!] 跳过：原因`。
function Skip-KbragStep {
  param([string]$Name, [string]$Reason = "", [string]$Tier = "optional", [int]$Ms = 0)
  $why = $Reason
  if (-not $why) { $why = $Name + " 跳过" }
  Out-Kbrag ("[!!] 跳过：" + $why) "Yellow"
  $run = $script:KbragRun
  if (-not $run) { return $null }
  $rec = [pscustomobject]@{ name = $Name; tier = $Tier; status = "skipped"; detail = (Get-KbragShort $why); ms = $Ms }
  [void]$run.Steps.Add($rec)
  [void]$run.Skipped.Add([pscustomobject]@{ name = $Name; tier = $Tier; reason = (Get-KbragShort $why); ms = $Ms })
  return $rec
}

#: 只记账（不改控制流）。用于"已经知道失败、但旧行为本来就是继续"的场合
#: （例：插件自带 mcp 运行时装不上时，旧版只 Add-Problem 不中断）。
function Register-KbragFailure {
  param([string]$Name, [string]$Tier = "core", [string]$Reason = "", [int]$Ms = 0)
  $run = $script:KbragRun
  if (-not $run) { return $null }
  $rec = [pscustomobject]@{ name = $Name; tier = $Tier; status = "failed"; detail = (Get-KbragShort $Reason); ms = $Ms }
  [void]$run.Steps.Add($rec)
  [void]$run.Failed.Add([pscustomobject]@{ name = $Name; tier = $Tier; reason = (Get-KbragShort $Reason); ms = $Ms })
  return $rec
}

#: 失败 + 决定控制流：返回 $true = 已记录、调用方继续；$false = 调用方应立即收尾 exit 1。
#:  - optional：一律返回 $true（跳过不改退出码，§8.1）
#:  - core/must：无人值守返回 $true（把能做的做完，最终 exit 1）；交互返回 $false（保持旧 fail-fast）
function Resolve-KbragFailure {
  param([string]$Name, [string]$Tier = "core", [string]$Reason = "", [int]$Ms = 0)
  if ($Tier -eq $script:KbragTierOptional) {
    $why = $Name + " 失败"
    if ($Reason) { $why = $Name + " 失败：" + $Reason }
    [void](Skip-KbragStep -Name $Name -Reason $why -Tier $Tier -Ms $Ms)
    return $true
  }
  if ($Tier -eq $script:KbragTierMust) {
    Out-Kbrag ("[XX] 模型未就绪（MUST 档，不许跳过）：" + $Reason) "Red"
  } else {
    Out-Kbrag ("[XX] 核心步骤失败：" + $Name + " · " + $Reason) "Red"
  }
  [void](Register-KbragFailure -Name $Name -Tier $Tier -Reason $Reason -Ms $Ms)
  if (Test-KbragUnattended) {
    Out-Kbrag "[!!] 无人值守：失败已记录，继续执行剩余步骤（最终 exit 1）" "Yellow"
    return $true
  }
  return $false
}

#: 记录模型就绪状态（MUST 档的唯一事实源）。roles 直接放引擎返回体，便于总结里看到
#: roles.embed.error / roles.rerank.error（§8.1「在总结里写 roles.*.error」）。
function Set-KbragModelsState {
  param([bool]$Ready = $false, [string[]]$Attempts = @(), [object]$Roles = $null,
        [string]$Error = "", [string]$Source = "")
  $run = $script:KbragRun
  if (-not $run) { return }
  $run.ModelsReady = $Ready
  $run.Models = [pscustomobject]@{
    ready    = $Ready
    source   = $Source
    attempts = @($Attempts)
    error    = (Get-KbragShort $Error 400)
    roles    = $Roles
  }
}

#: 最终退出码：core/must 有失败 → 1；无人值守但模型未 ready → 1（双保险，绝不"warning 后 exit 0"）。
function Get-KbragRunExitCode {
  $run = $script:KbragRun
  if (-not $run) { return 0 }
  $fatal = @($run.Failed | Where-Object { $_.tier -eq $script:KbragTierCore -or $_.tier -eq $script:KbragTierMust })
  if ($fatal.Count -gt 0) { return 1 }
  # 无人值守还要求模型就绪（MUST 档）：否则会出现"装完了、首次检索才炸"。
  # -DryRun 例外：演练不下载，models_ready 必然 false，不该因此失败。
  if ($run.Unattended -and -not $run.ModelsReady -and -not $run.DryRun) { return 1 }
  return 0
}

#: 写 <DSH_HOME>\kb-rag\logs\install-summary.json（-DryRun / 无目录时不写）。返回路径。
function Write-KbragRunSummary {
  param([int]$ExitCode = 0)
  $run = $script:KbragRun
  if (-not $run) { return "" }
  if ($run.DryRun -or -not $run.Summary) { return "" }
  $now = Get-Date
  $dur = [math]::Round(($now - $run.StartedAt).TotalSeconds, 2)
  $doc = [ordered]@{
    label        = $run.Label
    unattended   = $run.Unattended
    dry_run      = $run.DryRun
    started_at   = $run.StartedAt.ToString("yyyy-MM-ddTHH:mm:ssK")
    finished_at  = $now.ToString("yyyy-MM-ddTHH:mm:ssK")
    duration_s   = $dur
    exit_code    = $ExitCode
    ok           = ($ExitCode -eq 0)
    python       = $run.Python
    log          = $run.Log
    models_ready = [bool]$run.ModelsReady
    models       = $run.Models
    steps        = @($run.Steps)
    skipped      = @($run.Skipped)
    failed       = @($run.Failed)
    notes        = @($run.Notes)
  }
  $json = $doc | ConvertTo-Json -Depth 8
  try {
    [System.IO.File]::WriteAllText($run.Summary, $json, (New-Object System.Text.UTF8Encoding($false)))
    return $run.Summary
  } catch {
    return ""
  }
}

#: 收尾：写总结、打总结路径、关日志。返回退出码（调用方 `exit (Stop-KbragRun -ExitCode $c)`）。
function Stop-KbragRun {
  param([int]$ExitCode = 0, [string]$Note = "")
  $run = $script:KbragRun
  if ($run -and $Note) { [void]$run.Notes.Add($Note) }
  $file = Write-KbragRunSummary -ExitCode $ExitCode
  if ($run) {
    if (-not $run.DryRun) {
      Out-Kbrag ""
      Out-Kbrag ("=== 结束 · exit=" + $ExitCode + " · 步骤=" + $run.Steps.Count + " · 跳过=" + $run.Skipped.Count + " · 失败=" + $run.Failed.Count + " · models_ready=" + $run.ModelsReady) "DarkGray"
      if ($run.Log) { Out-Kbrag ("=== 日志：" + $run.Log) "DarkGray" }
      if ($file) { Out-Kbrag ("=== 总结：" + $file) "DarkGray" }
    }
  }
  if ($script:KbragLogWriter) {
    try { $script:KbragLogWriter.Flush(); $script:KbragLogWriter.Close() } catch { }
    $script:KbragLogWriter = $null
  }
  return $ExitCode
}

# ---------------------------------------------------------------- 外部命令（带超时）

#: Windows 命令行参数转义：含空白/引号的参数必须整体加引号，内部引号用 \"（MSVCRT 规则）。
function ConvertTo-KbragQuotedArg {
  param([string]$Arg)
  if ($null -eq $Arg) { return '""' }
  $a = "$Arg"
  if ($a -eq "") { return '""' }
  if ($a -notmatch '[\s"]') { return $a }
  # MSVCRT/CommandLineToArgvW 规则：反斜杠只在引号前有特殊含义。
  # 必须把「引号前的 N 个反斜杠」写成 2N 个，末尾的反斜杠也要成对，
  # 否则 JSON 参数里的 "C:\\path\\"（结尾反斜杠）会被吃掉一个反斜杠。
  $sb = New-Object System.Text.StringBuilder
  [void]$sb.Append('"')
  $bs = 0
  foreach ($ch in $a.ToCharArray()) {
    if ($ch -eq [char]'\') { $bs++; continue }
    if ($ch -eq [char]'"') {
      if ($bs -gt 0) { [void]$sb.Append([char]'\', $bs * 2) }
      [void]$sb.Append([char]'\')
      [void]$sb.Append([char]'"')
      $bs = 0
      continue
    }
    if ($bs -gt 0) {
      [void]$sb.Append([char]'\', $bs)
      $bs = 0
    }
    [void]$sb.Append($ch)
  }
  if ($bs -gt 0) { [void]$sb.Append([char]'\', $bs * 2) }
  [void]$sb.Append('"')
  return $sb.ToString()
}

#: 跑一个外部命令：捕获 stdout/stderr 到临时文件 → 回显 + 落日志 → 返回证据。
#: 为什么要它：可选步骤不许无限等待（§8.3）。pip / 模型下载走原来的流式管道（要进度），
#: 其余（node/pnpm/codex/dsh/冒烟）走这里，超时直接 kill 掉并按跳过处理。
#: .cmd/.bat 用 cmd.exe /d /c "…" 包一层（Node 的 shim 全是 .cmd）。
#: 返回 @{ Code; TimedOut; StdOut; StdErr; Text; Ms; Command }；Code=124 表示超时被杀。
function Invoke-KbragNative {
  param(
    [string]$Exe,
    [string[]]$Arguments = @(),
    [int]$TimeoutSec = 0,
    [string]$WorkDir = "",
    [string]$StdInText = "",
    [string]$EchoLabel = "",
    [int]$MaxEchoLines = 200,
    [switch]$NoEcho,
    [switch]$DryRun
  )
  $display = ("$Exe " + ($Arguments -join " ")).Trim()
  if ($EchoLabel) { Out-Kbrag ("    " + $EchoLabel) "DarkGray" }
  if ($DryRun) {
    Out-Kbrag ("    [dry-run] " + $display) "DarkGray"
    return [pscustomobject]@{ Code = 0; TimedOut = $false; StdOut = ""; StdErr = ""; Text = ""; Ms = 0; Command = $display; DryRun = $true }
  }
  if (-not $Exe) {
    return [pscustomobject]@{ Code = 127; TimedOut = $false; StdOut = ""; StdErr = "无法定位可执行文件"; Text = "无法定位可执行文件"; Ms = 0; Command = $display }
  }
  Out-Kbrag ("    " + $display) "DarkGray"
  $stamp = [guid]::NewGuid().ToString("N")
  $tmpDir = [System.IO.Path]::GetTempPath()
  $oFile = Join-Path $tmpDir ("kbrag-out-" + $stamp + ".log")
  $eFile = Join-Path $tmpDir ("kbrag-err-" + $stamp + ".log")
  $iFile = ""
  $file = $Exe
  $argLine = ""
  $lower = "$Exe".ToLower()
  if ($lower.EndsWith(".cmd") -or $lower.EndsWith(".bat")) {
    $cmdExe = Join-Path $env:SystemRoot "System32\cmd.exe"
    if (-not (Test-Path -LiteralPath $cmdExe)) { $cmdExe = "cmd.exe" }
    $file = $cmdExe
    # cmd /c ""C:\path with space\x.cmd" a b" —— 外层多余的一对引号是 cmd 的官方写法，
    # 少了它 cmd 会把 "C:\path 当成命令名（含空格路径必炸）。
    $inner = ConvertTo-KbragQuotedArg $Exe
    foreach ($a in $Arguments) { $inner = $inner + " " + (ConvertTo-KbragQuotedArg $a) }
    $argLine = '/d /c "' + $inner + '"'
  } elseif ($lower.EndsWith(".ps1")) {
    # npm 装的 CLI 在 PATH 里常常先命中 .ps1 shim（Get-Command codex → codex.ps1）。
    # Start-Process 不能直接执行 .ps1（会走到文件关联 / 直接失败），必须显式交给 powershell。
    $psExe = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
    if (-not (Test-Path -LiteralPath $psExe)) { $psExe = "powershell.exe" }
    $file = $psExe
    $argLine = '-NoProfile -ExecutionPolicy Bypass -File ' + (ConvertTo-KbragQuotedArg $Exe)
    foreach ($a in $Arguments) { $argLine = $argLine + " " + (ConvertTo-KbragQuotedArg $a) }
  } else {
    foreach ($a in $Arguments) {
      if ($argLine) { $argLine = $argLine + " " + (ConvertTo-KbragQuotedArg $a) }
      else { $argLine = ConvertTo-KbragQuotedArg $a }
    }
  }
  $proc = $null
  $timedOut = $false
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  try {
    $startArgs = @{
      FilePath               = $file
      ArgumentList           = $argLine
      NoNewWindow            = $true
      PassThru               = $true
      RedirectStandardOutput = $oFile
      RedirectStandardError  = $eFile
    }
    if ($WorkDir) { $startArgs["WorkingDirectory"] = $WorkDir }
    if ($StdInText) {
      $iFile = Join-Path $tmpDir ("kbrag-in-" + $stamp + ".txt")
      [System.IO.File]::WriteAllText($iFile, $StdInText, (New-Object System.Text.UTF8Encoding($false)))
      $startArgs["RedirectStandardInput"] = $iFile
    }
    $proc = Start-Process @startArgs -ErrorAction Stop
  } catch {
    if ($iFile) { Remove-Item -LiteralPath $iFile -ErrorAction SilentlyContinue }
    Remove-Item -LiteralPath $oFile, $eFile -ErrorAction SilentlyContinue
    $msg = "启动失败：" + $_.Exception.Message
    return [pscustomobject]@{ Code = 126; TimedOut = $false; StdOut = ""; StdErr = $msg; Text = $msg; Ms = 0; Command = $display }
  }
  if ($TimeoutSec -gt 0) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ($true) {
      $done = $false
      try { $done = [bool]$proc.HasExited } catch { $done = $true }
      if ($done) { break }
      if ((Get-Date) -ge $deadline) { $timedOut = $true; break }
      Start-Sleep -Milliseconds 200
    }
    if ($timedOut) {
      # 连子进程一起杀：pnpm / pip 会 fork 出 node / python，只杀父进程会留下孤儿
      try { & "$env:SystemRoot\System32\taskkill.exe" /F /T /PID $proc.Id 2>$null | Out-Null } catch { }
      try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
      try { [void]$proc.WaitForExit(5000) } catch { }
    }
  }
  try { $proc.WaitForExit() } catch { }
  $sw.Stop()
  $code = 0
  try { $code = [int]$proc.ExitCode } catch { $code = -1 }
  if ($timedOut) { $code = 124 }
  $stdout = ""
  $stderr = ""
  try { if (Test-Path -LiteralPath $oFile) { $stdout = [string](Get-Content -LiteralPath $oFile -Raw -Encoding UTF8) } } catch { }
  try { if (Test-Path -LiteralPath $eFile) { $stderr = [string](Get-Content -LiteralPath $eFile -Raw -Encoding UTF8) } } catch { }
  Remove-Item -LiteralPath $oFile, $eFile -ErrorAction SilentlyContinue
  if ($iFile) { Remove-Item -LiteralPath $iFile -ErrorAction SilentlyContinue }
  if ($timedOut) { Out-Kbrag ("    [!!] 超时 " + $TimeoutSec + "s，已终止：" + $display) "Yellow" }
  if (-not $NoEcho) {
    Write-KbragChildOutput $stdout $MaxEchoLines
    Write-KbragChildOutput $stderr $MaxEchoLines
  }
  $text = $stdout
  if ($stderr) { $text = $text + "`r`n" + $stderr }
  return [pscustomobject]@{
    Code     = $code
    TimedOut = $timedOut
    StdOut   = $stdout
    StdErr   = $stderr
    Text     = $text
    Ms       = [int]$sw.ElapsedMilliseconds
    Command  = $display
  }
}

#: 模型就绪（MUST 档）：直连 → 镜像 → 直连重试；任何一次成功即返回。
#: 不许由调用方"跳过"——失败必须带着 roles.*.error 回到调用方，由它 exit 1。
#: 尝试序列：探针决定的通道路由 → cn（强制镜像）→ auto（再来一次直连优先）。
#: 相邻重复的通道会被去掉（探针已判"直连不可达"时不会连撞两次同样的通道）。
function Install-KbragModelsEnsure {
  param(
    [string]$PythonExe,
    [string]$Engine,
    [string]$KbRoot = "",
    [string]$LogDir = "",
    [string]$FirstMirror = "",
    [switch]$DryRun
  )
  $decision = Get-KbragMirrorDecision
  $first = $decision.Mirror
  if ($FirstMirror) { $first = $FirstMirror }
  Out-Kbrag ("    下载通道决策：" + $first + "（" + $decision.Reason + "）") "Gray"
  $plan = @($first, "cn", "auto")
  $attempts = New-Object System.Collections.ArrayList
  $last = ""
  foreach ($m in $plan) {
    if ($m -eq $last) { continue }
    [void]$attempts.Add($m)
    $last = $m
    if ($attempts.Count -ge 3) { break }
  }
  if ($DryRun) {
    $display = @()
    foreach ($m in $attempts) { $display += $m }
    $null = Invoke-KbragModelsDownload -PythonExe $PythonExe -Engine $Engine -KbRoot $KbRoot `
      -Mirror $display[0] -LogDir $LogDir -DryRun
    return [pscustomobject]@{ Ok = $true; Attempts = $display; Roles = $null; Error = ""; Json = $null; Log = ""; DryRun = $true }
  }
  $errors = New-Object System.Collections.ArrayList
  $lastJson = $null
  $lastLog = ""
  $idx = 0
  foreach ($m in $attempts) {
    $idx++
    Out-Kbrag ("    模型通道 " + $m + "（第 " + $idx + "/" + $attempts.Count + " 次）") "Gray"
    $dl = Invoke-KbragModelsDownload -PythonExe $PythonExe -Engine $Engine -KbRoot $KbRoot `
      -Mirror $m -LogDir $LogDir -Tag ("-" + $idx + "-" + $m)
    if ($dl.Log) { $lastLog = $dl.Log }
    if ($dl.Json) { $lastJson = $dl.Json }
    if ($dl.Ok) {
      return [pscustomobject]@{ Ok = $true; Attempts = @($attempts); Roles = $(if ($dl.Json) { $dl.Json.roles } else { $null }); Error = ""; Json = $dl.Json; Log = $dl.Log }
    }
    # 失败原因优先取 roles.<role>.error（引擎的 models_download 不在顶层给 error，
    # 顶层只有 roles 明细；直接把整段 JSON 塞进 summary 会看不出到底哪个角色为什么失败）。
    $why = ""
    if ($dl.Json -and $dl.Json.roles) {
      foreach ($roleName in @("embed", "rerank")) {
        $one = $dl.Json.roles.$roleName
        if ($one -and "$($one.status)" -eq "error" -and $one.error) {
          if ($why) { $why = $why + "；" }
          $why = $why + $roleName + ": " + (Get-KbragShort "$($one.error)" 200)
        }
      }
    }
    if (-not $why) { $why = "$($dl.Error)" }
    if (-not $why) { $why = "退出码 $($dl.Code)" }
    [void]$errors.Add(("[" + $m + "] " + (Get-KbragShort $why 300)))
    Out-Kbrag ("    [!!] 通道 " + $m + " 失败：" + (Get-KbragShort $why 300)) "Yellow"
  }
  return [pscustomobject]@{
    Ok       = $false
    Attempts = @($attempts)
    Roles    = $(if ($lastJson) { $lastJson.roles } else { $null })
    Error    = (@($errors) -join " | ")
    Json     = $lastJson
    Log      = $lastLog
  }
}
