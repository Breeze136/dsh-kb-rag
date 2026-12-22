# dsh-kb-rag — one-click installer (Windows PowerShell 5.1+)
#
# 一条链：定位 Python（含 DSH 桌面运行时）→ 建共享 venv → 分步装依赖 → 写 python.txt
#         → 引擎冒烟 → Node/pnpm → dsh 插件安装激活 → 模型预下载（3 秒探针决定直连还是镜像）。
#
# 用法：
#   install.cmd                          # 双击即装（= powershell -File scripts\install.ps1）
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install.ps1 [-Profile web] [-Models]
#   ... -Unattended                      # 【无人值守】不提问 + 可选步骤失败/超时跳过并记录 + 写 log/summary
#                                        #   CORE（依赖 / 插件）失败重试一次，仍失败 → 最终 exit 1
#                                        #   MUST（模型）绝不许跳：未 ready 一律 exit 1（不会 warning 后 exit 0）
#   ... -DryRun                          # 只打印计划，不建 venv、不装依赖、不写任何文件（含日志/总结）
#   ... -NoVenv                          # 不建 venv，直接用基础解释器（旧行为；会污染该解释器环境）
#   ... -VenvDir "D:\kbpy"               # 指定 venv 目录（默认 <DSH_HOME>\kb-rag\venv）
#   ... -Mirror https://pypi.tuna.tsinghua.edu.cn/simple
#   ... -Requirements <path>             # 用指定 requirements.txt 装依赖
#   ... -WithPaper                       # 【可选】装 kb-paper 论文流水线依赖（PyYAML + python-docx，
#                                        #   下载约 4.3 MB / 装完约 11.7 MB）。默认**不装** ——
#                                        #   只做检索/问答的人不需要。旧别名 -WithDocx 等价。
#                                        #   装不上只警告，不会让检索侧安装失败。
#   ... -DataRoot "D:\kb-rag-data"       # 【可选】统一数据根：库（<data_root>\kb）与两个模型
#                                        #   （<data_root>\models\huggingface\hub）都放这里。
#                                        #   只在尚未配置时生效；已有配置一律复用、不静默覆盖
#                                        #   （要改请跑：python kb_engine.py root set '{...}'）。
#                                        #   交互安装且没给 -DataRoot 时会询问一次（回车接受推荐）；
#                                        #   -Yes / -Unattended / -FromDsh / -DryRun 不提问，用推荐默认
#                                        #   （-DryRun 不写配置）。
#   ... -Yes                             # 只表示"不提问"（不含失败继续；要无人值守请用 -Unattended）
#
# 环境变量：KB_PYTHON（指定基础解释器）、KB_RAG_VENV（指定 venv 目录）、HF_ENDPOINT（模型镜像）、
#           KB_HF_MIRROR_FIRST=1（模型直接走镜像）、PIP_INDEX_URL（pip 镜像）、
#           KB_EMBED_MODEL / KB_RERANK_MODEL、DSH_HOME、KB_INSTALL_TIMEOUT（覆盖单步超时秒数）、
#           HF_HUB_CACHE / HUGGINGFACE_HUB_CACHE / HF_HOME（显式设置时优先，安装器不覆盖）、
#           KB_RAG_CONFIG（覆盖共享配置文件 config.json 的路径，测试/便携用）。
#
# 记录面（reports/round-1.9-contract.md §8.2）：
#   <DSH_HOME>\kb-rag\logs\install-<yyyyMMdd-HHmmss>.log    全文 tee（含 pip / 冒烟 / 插件输出）
#   <DSH_HOME>\kb-rag\logs\install-summary.json             steps[]/skipped[]/failed[]/models_ready/duration_s
#
# 依赖只装进 venv（<DSH_HOME>\kb-rag\venv）：不在系统 Python / DSH 运行时里 pip 安装。
# 解释器路径写进 <DSH_HOME>\kb-rag\python.txt，插件侧（plugin/host.js）按它解析，两边因此用同一个 python。
[CmdletBinding()]
param(
  [string]$Profile = "",
  [string]$Mirror = "",
  [switch]$Models,
  [switch]$NoModels,
  [switch]$WithDocx,
  [switch]$WithPaper,
  [switch]$DryRun,
  [switch]$SkipPip,
  [switch]$SkipNode,
  [switch]$SkipDsh,
  [switch]$FromDsh,
  [string]$OfflineDir = "",
  [switch]$Yes,
  [switch]$Unattended,
  [switch]$ForceSkills,
  [switch]$Venv,
  [switch]$NoVenv,
  [string]$VenvDir = "",
  [string]$Requirements = "",
  [string]$DataRoot = ""
)

$ErrorActionPreference = "Continue"
# [kb-rag-fix] Windows PowerShell 5.1 的 $OutputEncoding 默认是 ASCII：路径里的非 ASCII 字符
# （例如中文用户名 C:\Users\<用户>\AppData\Local\Temp）写进原生进程的 stdin 时会变成 "?"，
# 引擎因此拿到非法路径，报 OSError [WinError 123]。这里统一强制 UTF-8（不带 BOM：
# 引擎用 raw.decode("utf-8") 解析 stdin），覆盖本脚本所有通向 python 的管道。
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoDir = Split-Path -Parent $ScriptDir
$Engine = Join-Path $RepoDir "kb_engine.py"

# 共享层：Python 解析 / venv / pip 分步 / python.txt / 模型下载 / 无人值守账本
# （与 install-codex.ps1 同一份；缺了它整个发行包就是不完整的）
$CommonLib = Join-Path $ScriptDir "lib\kbrag-common.ps1"
if (-not (Test-Path -LiteralPath $CommonLib)) {
  Write-Host ("[XX] 缺少安装器共享层：" + $CommonLib + "（发行包不完整：lib\kbrag-common.ps1 必须随 scripts\ 一起分发）") -ForegroundColor Red
  exit 1
}
. $CommonLib

$DshHome = Get-KbragDshHome
# 兼容旧参数：-WithDocx 在 1.7 只声明没实现（install.sh 侧实现的是 python-docx）。
# 1.8.0 起统一按「论文流水线可选依赖」处理 = python-docx + PyYAML（kb-paper 的闸门读 YAML）。
if ($WithDocx) { $WithPaper = $true }
$KbHome = Join-Path $DshHome "kb-rag"
$LogDir = Join-Path $KbHome "logs"
# 加速安装版（兼容旧称“离线包”）自带 offline/。面板安装也可复用 DSH_HOME 下预先放置的 offline/。
if (-not $OfflineDir) {
  foreach ($dir in @((Join-Path $RepoDir "offline"), (Join-Path $KbHome "offline"))) {
    if (Test-Path -LiteralPath (Join-Path $dir "wheelhouse") -PathType Container) { $OfflineDir = $dir; break }
  }
}
if ($OfflineDir) {
  if (-not $VenvDir) { $VenvDir = Join-Path $KbHome "venv-offline-py312" }
  $env:HF_HUB_OFFLINE = "1"
  $env:TRANSFORMERS_OFFLINE = "1"
  $env:KB_HF_PROBE = "0"
  $SkipNode = $true
  $SkipDsh = $true
  # 加速安装版自带两个模型（offline_setup.py 无条件复制并校验），不存在"跳过模型"的物理路径。
  # -NoModels 若继续生效会出现「模型已装好，却报已跳过、不验收、状态停在 pending」的矛盾，
  # 因此 -OfflineDir 模式忽略 -NoModels，强制走后续的缓存检查 + 真实 PDF 离线验收。
  if ($NoModels) {
    Write-Host "[!!] -NoModels 与加速安装版模式冲突：包内已包含两个模型，已忽略 -NoModels（强制验收；模型是 MUST 档）" -ForegroundColor Yellow
    $NoModels = $false
  }
}
$ExpectTools = 15          # DSH 会话集：12 个基础工具 + kb_queue / kb_scope / kb_library（实际以 /kb status 为准）
$DefaultRequirements = Join-Path $RepoDir "requirements.txt"
if (-not $Requirements -and (Test-Path -LiteralPath $DefaultRequirements)) { $Requirements = $DefaultRequirements }
if (-not $Mirror -and $env:PIP_INDEX_URL) { $Mirror = $env:PIP_INDEX_URL }

# -Yes 只表示"不提问"；-Unattended 才是"无人值守"（= 不提问 + 失败继续 + 写总结 + 模型必须就绪）。
# 两个开关故意分开：CI 里可能只想免交互、仍希望出错就停。
# 面板已加载本插件，无需再安装插件或修改用户的技能目录。
if ($FromDsh) { $Unattended = $true; $SkipDsh = $true; $SkipNode = $true }
$NoPrompt = ([bool]$Yes -or [bool]$Unattended)
if ($Unattended -and $NoModels) {
  Write-Host "[!!] -NoModels 与 -Unattended 冲突：无人值守要求模型就绪，已忽略 -NoModels（模型是 MUST 档，不许跳过）" -ForegroundColor Yellow
}

function Write-Step($msg)  { Out-Kbrag ""; Out-Kbrag ("== " + $msg) "Cyan" }
function Write-Ok($msg)    { Out-Kbrag ("[OK] " + $msg) "Green" }
function Write-Warn2($msg) { Out-Kbrag ("[!!] " + $msg) "Yellow" }
function Write-Fail($msg)  { Out-Kbrag ("[XX] " + $msg) "Red" }
function Write-Info($msg)  { Out-Kbrag ("     " + $msg) "Gray" }

# 独立安装和面板安装共用一个环境。进程退出即释放文件锁，中断后可以直接重试。
function Write-SetupState([string]$status) {
  $ErrorActionPreference = "Stop"
  $state = @{ status = $status; at = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() }
  $file = Join-Path $KbHome "setup-state.json"
  $tmp = "$file.$PID.tmp"
  [IO.File]::WriteAllText($tmp, ($state | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
  if ([IO.File]::Exists($file)) { [IO.File]::Replace($tmp, $file, "$file.bak") }
  else { [IO.File]::Move($tmp, $file) }
}

if (-not $DryRun) {
  try {
    [void][IO.Directory]::CreateDirectory($KbHome)
    $setupLock = [IO.File]::Open((Join-Path $KbHome "install.lock"), "OpenOrCreate", "ReadWrite", "None")
  } catch {
    Write-Fail "无法锁定安装目录，请检查写入权限或等待另一个安装任务结束。"
    exit 1
  }
}

try {
if (-not $DryRun) { Write-SetupState "pending" }
# 开账本：日志 + 步骤记录。$DryRun 时 Start-KbragRun 不建目录、不建文件（零写入）。
$run = Start-KbragRun -LogDir $LogDir -Label "install" -Unattended:$Unattended -DryRun:$DryRun

Out-Kbrag "  dsh-kb-rag - one-click installer (local literature knowledge-base RAG)" "White"
if (-not $NoModels -or $Unattended) {
  Write-Info "首次安装包含 Python 依赖、向量模型和重排模型（模型共约 1.2 GB），最后用临时 PDF 验收。"
  Write-Info "安装期间请保持 DSH 打开，等验收成功后再入库。中断后可重新运行，复用已下载的缓存。"
}
if ($DryRun) { Write-Warn2 "dry-run: 只打印将执行的动作，不建 venv、不装依赖、不写文件（连日志/总结都不写）" }
if ($Unattended) {
  Write-Info "无人值守：不提问；CORE（依赖 / 插件）失败重试一次，仍失败最终 exit 1；MUST（模型）绝不许跳；可选步骤失败或超时 → [!!] 跳过并记录"
}
if (-not (Test-Path $Engine)) {
  Write-Fail "kb_engine.py not found at: $Engine"
  if (-not (Resolve-KbragFailure -Name "定位引擎" -Tier "core" -Reason ("缺少 kb_engine.py：" + $Engine))) {
    [void](Stop-KbragRun -ExitCode 1)
    exit 1
  }
}
Write-Info ("DSH_HOME：" + $DshHome)
Write-Info ("venv：" + $(if ($NoVenv) { "不使用（-NoVenv）" } else { (Get-KbragVenvDir -Override $VenvDir).Dir }))
Write-Info ("python.txt：" + (Get-KbragPythonTxtPath))
Write-Info ("依赖清单：" + $(if ($Requirements) { $Requirements } else { "内置包列表（未找到 requirements.txt）" }))
Write-Info ("日志：" + $(if ($run.Log) { $run.Log } else { "（dry-run 不写日志）" }))

# ---------------------------------------------------------------- 内存检查
# torch + bge-reranker-base（约 1.1GB）实际运行建议 8GB 以上内存，装前先告知。
# -ErrorAction Stop 是必须的：CIM 的"拒绝访问"等是非终止错误，不加则 $ramGb 会留空/归零
# 并被下面的分支误报成"本机内存 0 GB，很可能内存不足"。
$ramGb = 0
try {
  $cs = Get-CimInstance Win32_ComputerSystem -Property TotalPhysicalMemory -ErrorAction Stop
  $ramGb = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
} catch { $ramGb = 0 }
if ($ramGb -le 0) {
  Write-Warn2 "无法读取本机内存大小（不影响安装）"
  [void](Complete-KbragStep -Name "内存检查" -Tier "optional" -Detail "读不到（不影响安装）")
} elseif ($ramGb -ge 8) {
  Write-Ok ("本机内存: $ramGb GB")
  [void](Complete-KbragStep -Name "内存检查" -Tier "optional" -Detail ("$ramGb GB"))
} elseif ($ramGb -ge 4) {
  Write-Warn2 ("本机内存: $ramGb GB，低于建议的 8GB —— 安装可继续，但运行重排模型（约 1.1GB）时内存偏紧")
  [void](Complete-KbragStep -Name "内存检查" -Tier "optional" -Detail ("$ramGb GB（低于建议 8GB）"))
} else {
  Write-Warn2 ("本机内存: $ramGb GB，远低于建议的 8GB —— 安装可继续，但运行 torch + 重排模型时很可能内存不足/极慢")
  [void](Complete-KbragStep -Name "内存检查" -Tier "optional" -Detail ("$ramGb GB（远低于建议）"))
}

# dry-run 一律不落盘（连旧的滚动日志都不写）：计划阶段"零写入"要能直接验证（-DryRun 后 mtime 不变）。
if (-not $DryRun) { Write-KbragLog (Join-Path $LogDir "install.log") ("=== install.ps1 开始 · DSH_HOME=" + $DshHome) }

# ---------------------------------------------------------------- 1/6 基础解释器

Write-Step "1/6 定位 Python（KB_PYTHON → PATH → DSH 桌面运行时 → 常见安装目录）"
# 探测只跑 `python -c "print(ver)"`（纯读，不写文件），所以 dry-run 也照常解析：
# 不解析就不知道"这台机器有没有能用的 python"，计划也就没法判断可行性。
$swStep = [System.Diagnostics.Stopwatch]::StartNew()
$basePython = Resolve-KbragBasePython -Offline312:([bool]$OfflineDir)
$swStep.Stop()
$msPy = [int]$swStep.ElapsedMilliseconds
$pyExe = $null
if (-not $basePython) {
  $why = if ($OfflineDir) { "加速安装版需要 Windows x64 版 Python 3.12。其他版本请使用在线安装。" } else { "未找到 Python >= 3.9（已检查 PATH、DSH 运行时和常见安装目录）" }
  Write-Fail $why
  Write-Info "装一个再重跑：winget install -e --id Python.Python.3.12"
  Write-Info "只有 DSH 的机器：确认 DSH 桌面已安装（运行时 python 在 <安装目录>\resources\runtime\primary-runtime\dependencies\python\python.exe）"
  if (-not (Resolve-KbragFailure -Name "定位 Python" -Tier "core" -Reason $why -Ms $msPy)) {
    [void](Stop-KbragRun -ExitCode 1)
    exit 1
  }
} else {
  $pyExe = $basePython.Exe
  Set-KbragRunPython $pyExe
  Write-Ok ("Python " + $basePython.Version + "  " + $basePython.Exe + "  （来源：" + $basePython.Source + "）")
  foreach ($dshPy in (Get-KbragDshPythonCandidates)) { Write-Info ("DSH 运行时候选：" + $dshPy) }
  [void](Complete-KbragStep -Name "定位 Python" -Tier "core" -Detail ("Python " + $basePython.Version + " · " + $basePython.Source) -Ms $msPy)
}

# ---------------------------------------------------------------- 1.5/6 统一数据根

Write-Step "1.5/6 数据根配置（kb_root 与模型缓存共用一个数据根）"
$rootState = $null
if (-not $pyExe) {
  [void](Skip-KbragStep -Name "数据根配置" -Tier "core" -Reason "没有可用解释器（上一步失败）")
} else {
  $swRoot = [System.Diagnostics.Stopwatch]::StartNew()
  # 第一次 root show 必须在设置 HF_HUB_CACHE 之前调用，否则来源会被误报成 env:HF_HUB_CACHE。
  $showRes = Invoke-KbragRootCommand -PythonExe $pyExe -Engine $Engine -Action "show"
  if (-not $showRes.Ok -or -not $showRes.Json) {
    $swRoot.Stop()
    $why = "读取数据根配置失败：" + $showRes.Error
    Write-Fail $why
    if (-not (Resolve-KbragFailure -Name "数据根配置" -Tier "core" -Reason (Get-KbragShort $why 300) -Ms $swRoot.ElapsedMilliseconds)) {
      [void](Stop-KbragRun -ExitCode 1)
      exit 1
    }
  } else {
    $rootState = $showRes.Json
    if ($rootState.warnings -and @($rootState.warnings).Count -gt 0) {
      foreach ($w in @($rootState.warnings)) { Write-Warn2 ("数据根配置提示：" + $w) }
    }
    $configExists = ($rootState.config_exists -eq $true)
    if ($configExists) {
      # 已有配置：一律复用，不重复询问、不静默覆盖。
      $activeData = [string]$rootState.data_root
      Write-Ok ("复用已有数据根配置：" + $activeData + "（" + $rootState.config_path + "）")
      if ($DataRoot) {
        $want = $DataRoot.TrimEnd([char[]]@('\', '/'))
        $have = $activeData.TrimEnd([char[]]@('\', '/'))
        if ($want -ne $have) {
          Write-Warn2 ("-DataRoot 指定了 " + $DataRoot + "，但已有配置是 " + $activeData + "：复用已有配置、不静默覆盖。要改请运行：python kb_engine.py root set '{`"data_root`":`"...`"}'")
        }
      }
      [void](Complete-KbragStep -Name "数据根配置" -Tier "core" -Detail ("复用 " + $activeData) -Ms $swRoot.ElapsedMilliseconds)
    } elseif ($DryRun) {
      $planRoot = [string]$rootState.recommended_data_root
      if ($DataRoot) { $planRoot = $DataRoot }
      Write-Info ("dry-run：数据根将初始化为 " + $planRoot + "（未写配置；config=" + $rootState.config_path + "）")
      [void](Skip-KbragStep -Name "数据根配置" -Tier "core" -Reason ("dry-run：未写配置（计划 " + $planRoot + "）"))
    } else {
      $ciEnv = ($env:CI -and $env:CI -ne "0") -or $env:GITHUB_ACTIONS -or $env:TF_BUILD -or $env:BUILDKITE -or $env:GITLAB_CI -or $env:APPVEYOR -or $env:JENKINS_URL
      $inputRedirected = $false
      try { $inputRedirected = [Console]::IsInputRedirected } catch { $inputRedirected = $false }
      $target = ""
      $how = ""
      if ($DataRoot) {
        $target = $DataRoot
        $how = "-DataRoot"
      } elseif (-not $NoPrompt -and -not $ciEnv -and -not $inputRedirected) {
        Write-Info ("推荐数据根：" + $rootState.recommended_data_root)
        Write-Info ("kb_root 将是 " + $rootState.recommended_data_root + "\kb；模型缓存将是 " + $rootState.recommended_data_root + "\models\huggingface\hub")
        Write-Info "直接回车接受推荐值，或输入一个绝对路径（以后可用 root set 修改）。"
        $ans = Read-Host "  数据根路径"
        if ($ans -and $ans.Trim()) { $target = $ans.Trim() } else { $target = [string]$rootState.recommended_data_root }
        $how = "交互选择"
      } else {
        $target = [string]$rootState.recommended_data_root
        $how = "推荐默认（非交互）"
      }
      try { $target = [System.IO.Path]::GetFullPath($target) } catch { }
      Write-Info ("初始化数据根：" + $target + "（" + $how + "）")
      $initRes = Invoke-KbragRootCommand -PythonExe $pyExe -Engine $Engine -Action "init" -DataRoot $target
      if (-not $initRes.Ok -or -not $initRes.Json) {
        $why = "初始化数据根配置失败：" + $initRes.Error
        Write-Fail $why
        if (-not (Resolve-KbragFailure -Name "数据根配置" -Tier "core" -Reason (Get-KbragShort $why 300) -Ms $swRoot.ElapsedMilliseconds)) {
          [void](Stop-KbragRun -ExitCode 1)
          exit 1
        }
      } else {
        if ($initRes.Json.created -eq $false) {
          Write-Warn2 ("写入时发现已有配置（未修改）：" + [string]$initRes.Json.data_root + "；复用已有配置")
        } else {
          Write-Ok ("已写入数据根配置：" + [string]$initRes.Json.data_root + "（" + [string]$initRes.Json.config_path + "）")
        }
        $again = Invoke-KbragRootCommand -PythonExe $pyExe -Engine $Engine -Action "show"
        if ($again.Ok -and $again.Json) {
          $rootState = $again.Json
        } else {
          Write-Warn2 ("初始化后重新读取数据根状态失败：" + $again.Error)
          $rootState = $initRes.Json
        }
        [void](Complete-KbragStep -Name "数据根配置" -Tier "core" -Detail ("初始化 " + [string]$rootState.data_root) -Ms $swRoot.ElapsedMilliseconds)
      }
    }
    $swRoot.Stop()
  }
  if ($rootState -and $rootState.data_root) {
    $KbragDataRoot = [string]$rootState.data_root
    $KbragKbRoot = [string]$rootState.kb_root
    $KbragHfCache = [string]$rootState.hf_hub_cache
    $hfExplicit = [bool]($env:HF_HUB_CACHE -or $env:HUGGINGFACE_HUB_CACHE -or $env:HF_HOME)
    # 只在三个环境变量都没显式设置时注入 HF_HUB_CACHE：让模型下载 / 离线安装 / 冒烟 /
    # 验收（verify_install.py）与 Get-KbragModelCacheState 读同一个缓存根。
    if (-not $hfExplicit -and $KbragHfCache) { $env:HF_HUB_CACHE = $KbragHfCache }
    Write-Info ("数据根：" + $KbragDataRoot)
    Write-Info ("kb_root：" + $KbragKbRoot + "（来源：" + [string]$rootState.kb_root_source + "）")
    if ($hfExplicit) {
      Write-Info ("模型缓存：" + $KbragHfCache + "（来源：" + [string]$rootState.hf_hub_cache_source + "；沿用显式环境变量，不覆盖）")
    } elseif (-not $DryRun) {
      Write-Info ("模型缓存：" + $KbragHfCache + "（来源：" + [string]$rootState.hf_hub_cache_source + "；已为本安装进程设置 HF_HUB_CACHE，子进程同步生效）")
    } else {
      Write-Info ("模型缓存：" + $KbragHfCache + "（来源：" + [string]$rootState.hf_hub_cache_source + "）")
    }
    # 记账：写进 install-summary.json 的 notes（路径可追溯，不含任何密钥）。
    if (Get-KbragRun) {
      [void](Get-KbragRun).Notes.Add("数据根：" + $KbragDataRoot + " · kb_root：" + $KbragKbRoot + "（" + [string]$rootState.kb_root_source + "） · 模型缓存：" + $KbragHfCache + "（" + [string]$rootState.hf_hub_cache_source + "）")
    }
  }
}

# ---------------------------------------------------------------- 2/6 venv + 依赖

Write-Step "2/6 独立环境与 Python 依赖（PyMuPDF / numpy / faiss-cpu / sentence-transformers / mcp）"
if (-not $basePython) {
  [void](Skip-KbragStep -Name "Python 依赖" -Tier "core" -Reason "没有可用解释器（上一步失败）：依赖装不了")
  [void](Skip-KbragStep -Name "写 python.txt" -Tier "core" -Reason "没有可用解释器")
} else {
  $venvFailed = $false
  if ($NoVenv) {
    Write-Warn2 ("-NoVenv：依赖会装进基础解释器（" + $basePython.Exe + "）—— 这是旧行为，可能影响该解释器里的其它项目")
  } elseif ($DryRun) {
    $venvPlan = Get-KbragVenvDir -Override $VenvDir
    Write-Info ("dry-run：将建/复用 venv " + $venvPlan.Dir + $(if ($venvPlan.Legacy) { "（复用旧位置 %LOCALAPPDATA%\kb-rag\python）" } else { "" }))
    # 具体 pip 命令行由共享层按 requirements.txt / 内置包列表打印（见下面 Install-KbragPythonDeps -DryRun）
    [void](Skip-KbragStep -Name "独立环境（venv）" -Tier "core" -Reason "dry-run：未创建（计划见上一行）")
  } else {
    $venvPlan = Get-KbragVenvDir -Override $VenvDir
    $venvErr = ""
    $venvInfo = $null
    $swStep = [System.Diagnostics.Stopwatch]::StartNew()
    # CORE 档：失败重试一次（磁盘抖动 / 杀毒软件锁文件是真实存在的一次性故障）
    for ($attempt = 1; $attempt -le 2; $attempt++) {
      try {
        $venvInfo = New-KbragVenv -BasePython $basePython.Exe -Dir $venvPlan.Dir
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
    $msVenv = [int]$swStep.ElapsedMilliseconds
    if ($venvErr) {
      Write-Fail ("准备 venv 失败：" + $venvErr)
      Write-Info "换一个目录重试：install.cmd -VenvDir `"D:\kbpy`""
      $venvFailed = $true
      # 关键：venv 失败后不能"顺手"把依赖装进基础解释器（那正是 -NoVenv 才允许的旧行为，
      # 而 -NoVenv 是用户显式选择）。后续需要解释器的步骤一律跳过，只留证据。
      $pyExe = $null
      if (-not (Resolve-KbragFailure -Name "独立环境（venv）" -Tier "core" -Reason (Get-KbragShort $venvErr 300) -Ms $msVenv)) {
        [void](Stop-KbragRun -ExitCode 1)
        exit 1
      }
    } else {
      if ($venvInfo.Created) { Write-Ok ("已创建 venv " + $venvInfo.Dir) }
      else { Write-Ok ("复用已有 venv " + $venvInfo.Dir + "（Python " + $venvInfo.Version + "）") }
      if ($venvPlan.Legacy) { Write-Warn2 "复用 1.7/1.8 的旧 venv（%LOCALAPPDATA%\kb-rag\python）；想换到共享位置：-VenvDir `"$($venvPlan.Dir)`" 或删掉旧目录后重跑" }
      $pyExe = $venvInfo.Exe
      Set-KbragRunPython $pyExe
      [void](Complete-KbragStep -Name "独立环境（venv）" -Tier "core" -Detail ($venvInfo.Dir + " · Python " + $venvInfo.Version) -Ms $msVenv)
    }
  }

  if ($OfflineDir) {
    if ($Mirror) { $env:KB_PYMUPDF_INDEX_URL = $Mirror }
    Write-Info "使用 Windows x64 / Python 3.12 加速安装版（或完整离线包）：本地安装 71 个随包 wheel 与两个模型；PyMuPDF 系 8 个 wheel 优先清华镜像、失败回退官方 PyPI（可用 KB_PYMUPDF_WHEEL_DIR 提供本地 wheel）。"
    if ($DryRun) {
      [void](Skip-KbragStep -Name "加速安装版依赖安装" -Tier "core" -Reason "dry-run")
    } elseif (-not $venvFailed -and $pyExe) {
      & $pyExe -B (Join-Path $ScriptDir "lib\offline_setup.py") $OfflineDir 2>&1 | ForEach-Object { Out-Kbrag ("    " + $_) "DarkGray" }
      if ($LASTEXITCODE -ne 0) {
        $why = "加速安装版依赖安装失败，请检查 Python 3.12 x64、包校验、PyMuPDF 联网安装/镜像回退（或 KB_PYMUPDF_WHEEL_DIR）及模型缓存。"
        Write-Fail $why
        [void](Register-KbragFailure -Name "加速安装版依赖安装" -Tier "core" -Reason $why)
        [void](Stop-KbragRun -ExitCode 1)
        exit 1
      }
      [void](Complete-KbragStep -Name "加速安装版依赖安装" -Tier "core" -Detail "Windows x64 / CPython 3.12 / PyMuPDF 系 8 wheel：清华镜像→官方 PyPI 或本地 wheel 目录")
    }
  } elseif ($SkipPip) {
    Write-Warn2 "-SkipPip：跳过依赖安装（依赖没装时检索会失败）"
    [void](Skip-KbragStep -Name "Python 依赖" -Tier "core" -Reason "按 -SkipPip 跳过（用户显式要求；检索会失败）")
  } else {
    $swStep = [System.Diagnostics.Stopwatch]::StartNew()
    $deps = Install-KbragPythonDeps -PythonExe $pyExe -Requirements $Requirements `
      -Mirror $Mirror -LogDir $LogDir -DryRun:$DryRun -Paper:$WithPaper
    $swStep.Stop()
    $msDeps = [int]$swStep.ElapsedMilliseconds
    foreach ($stepInfo in $deps.Steps) {
      if ($stepInfo.Ok) { Write-Ok ("pip " + $stepInfo.Name + " 完成" + $(if ($stepInfo.Log) { "（日志 " + $stepInfo.Log + "）" } else { "" })) }
      else { Write-Warn2 ("pip " + $stepInfo.Name + " 退出码 " + $stepInfo.Code + "（日志 " + $stepInfo.Log + "）") }
    }
    if ($DryRun) {
      Write-Info "dry-run：未真正安装"
      if (-not $WithPaper) {
        Write-Info "dry-run：本次不含论文流水线可选依赖（PyYAML + python-docx）；要装加 -WithPaper"
      }
      [void](Skip-KbragStep -Name "Python 依赖" -Tier "core" -Reason "dry-run：未执行 pip")
    } else {
      $tuna = "https://pypi.tuna.tsinghua.edu.cn/simple"
      if (-not $deps.Ok -and $Mirror -ne $tuna) {
        # CORE 档的"重试一次"：整轮再走一遍清华源（共享层内部也会对单个失败步骤换源重试）
        Write-Warn2 "依赖复检未通过，换清华源整轮重试一次"
        $deps = Install-KbragPythonDeps -PythonExe $pyExe -Requirements $Requirements `
          -Mirror $tuna -LogDir $LogDir -Paper:$WithPaper
        foreach ($stepInfo in $deps.Steps) {
          if ($stepInfo.Ok) { Write-Ok ("pip " + $stepInfo.Name + " 完成（重试）") }
          else { Write-Warn2 ("pip " + $stepInfo.Name + " 退出码 " + $stepInfo.Code + "（日志 " + $stepInfo.Log + "）") }
        }
      }
      if ($deps.Ok) {
        Write-Ok ("依赖齐全（" + $pyExe + "）：fitz / numpy / faiss / sentence_transformers / torch / PIL / mcp")
        [void](Complete-KbragStep -Name "Python 依赖" -Tier "core" -Detail "fitz / numpy / faiss / sentence_transformers / torch / PIL / mcp 全部可导入" -Ms $msDeps)
      } else {
        $why = "依赖复检未通过"
        if ($deps.Missing.Count -gt 0) {
          $why = "依赖复检未通过：" + ($deps.Missing -join "、")
          Write-Fail ("依赖复检未通过：" + ($deps.Missing -join "、"))
          Write-Info "pip 退出码可能是 0 但包没装进这个解释器 —— 上面每步的日志里有真实原因"
        } else {
          $why = "有 pip 步骤失败：" + (($deps.Failed | ForEach-Object { $_.Name + "(exit " + $_.Code + ")" }) -join "、")
          Write-Fail ("有 pip 步骤失败：" + (($deps.Failed | ForEach-Object { $_.Name + "(exit " + $_.Code + ")" }) -join "、"))
        }
        foreach ($log in $deps.Logs) { Write-Info ("日志：" + $log) }
        Write-Info ("手工修：" + $pyExe + " -m pip install -r `"" + $Requirements + "`"")
        Write-Info "换镜像重试：install.cmd -Mirror https://pypi.tuna.tsinghua.edu.cn/simple"
        if (-not (Resolve-KbragFailure -Name "Python 依赖" -Tier "core" -Reason $why -Ms $msDeps)) {
          [void](Stop-KbragRun -ExitCode 1)
          exit 1
        }
      }
      # 可选：kb-paper 论文流水线依赖（PyYAML + python-docx）。
      # 刻意放在"依赖齐全"结论之外：它装没装都不改变检索侧能不能用。
      if ($WithPaper) {
        $paperMissingList = @($deps.PaperMissing)
        if ($paperMissingList.Count -eq 0) {
          Write-Ok "可选论文依赖已就绪：python-docx / PyYAML（kb-paper 用；缺省不装，只有 -WithPaper 才装）"
        } else {
          Write-Warn2 ("可选论文依赖没装上（不影响检索）：" + ($paperMissingList -join "、"))
          Write-Info ("手工补：" + $pyExe + " -m pip install -r " + (Join-Path $RepoDir "requirements-paper.txt"))
        }
      } else {
        Write-Info "未装论文流水线可选依赖（PyYAML + python-docx，约 4.3 MB 下载）。需要时：install.cmd -WithPaper"
      }
    }
  }
}

# ---------------------------------------------------------------- 3/6 引擎冒烟（可选）

Write-Step "3/6 引擎冒烟测试 (kb_engine.py stats)"
# 可选档：冒烟失败只说明"这台机器现在跑不起来"，不阻塞安装（依赖 / 插件已经装好了）。
# 但它有超时：stats 要起 torch 的导入链，坏环境下会卡住 —— 无人值守不许无限等待。
if ($DryRun) {
  Write-Warn2 "dry-run：跳过"
  [void](Skip-KbragStep -Name "引擎冒烟" -Tier "optional" -Reason "dry-run：未执行")
} elseif (-not $pyExe) {
  [void](Skip-KbragStep -Name "引擎冒烟" -Tier "optional" -Reason "没有可用解释器")
} else {
  # Prefer the user's kb-rag directory over system TEMP: restricted Windows
  # sessions may deny mkdir under %TEMP%, which made this optional smoke fail.
  $smokeBase = Join-Path $KbHome "tmp"
  try { [void][IO.Directory]::CreateDirectory($smokeBase) } catch { }
  if (-not (Test-Path -LiteralPath $smokeBase)) { $smokeBase = [System.IO.Path]::GetTempPath() }
  $smokeDir = Join-Path $smokeBase ("kbrag-smoke-" + [guid]::NewGuid().ToString("N").Substring(0, 8))
  $req = '{"kb_root":"' + ($smokeDir -replace '\\', '/') + '"}'
  $smokeTimeout = Get-KbragTimeout "engine-smoke"
  $r = Invoke-KbragNative -Exe $pyExe -Arguments @($Engine, "stats") -StdInText $req `
    -TimeoutSec $smokeTimeout -MaxEchoLines 40 -EchoLabel ("引擎自检（最多 " + $smokeTimeout + "s）")
  $outText = "$($r.StdOut)"
  if ($r.Code -eq 0 -and $outText -match '"ok"\s*:\s*true') {
    $ver = "?"
    if ($outText -match '"engine"\s*:\s*"([^"]+)"') { $ver = $Matches[1] }
    $schema = "?"
    if ($outText -match '"schema_version"\s*:\s*(\d+)') { $schema = $Matches[1] }
    Write-Ok "engine v$ver 自检通过（schema $schema）"
    [void](Complete-KbragStep -Name "引擎冒烟" -Tier "optional" -Detail ("engine v" + $ver + " · schema " + $schema) -Ms $r.Ms)
  } else {
    Write-Fail (Get-KbragShort $outText 400)
    Write-Fail ("引擎冒烟测试失败（解释器：" + $pyExe + "）")
    if (-not $DryRun) { Write-KbragLog (Join-Path $LogDir "install.log") ("engine smoke failed: " + (Get-KbragShort $outText 400)) }
    $why = "退出码 " + $r.Code
    if ($r.TimedOut) { $why = "超过 " + $smokeTimeout + "s 未返回" }
    [void](Resolve-KbragFailure -Name "引擎冒烟" -Tier "optional" -Reason ("引擎自检失败（" + $why + "）") -Ms $r.Ms)
  }
  if (Test-Path $smokeDir) { Remove-Item -Recurse -Force $smokeDir -ErrorAction SilentlyContinue }
}

# ---------------------------------------------------------------- 4/6 node / pnpm（可选）

Write-Step "4/6 检查 Node.js / pnpm"
if ($SkipNode) {
  Write-Warn2 "-SkipNode：跳过"
  [void](Skip-KbragStep -Name "Node/pnpm 检查" -Tier "optional" -Reason "按 -SkipNode 跳过")
} else {
  $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
  $pnpmCmd = Get-Command pnpm -ErrorAction SilentlyContinue
  $npmCmd = Get-Command npm -ErrorAction SilentlyContinue
  if (-not $nodeCmd) {
    Write-Warn2 "Node.js 未找到（dsh 插件安装步骤需要；可 -SkipNode 跳过本步）"
    [void](Skip-KbragStep -Name "Node/pnpm 检查" -Tier "optional" -Reason "Node.js 未找到（dsh 插件安装需要 pnpm）")
  } else {
    $nodeTimeout = Get-KbragTimeout "node-check"
    $rn = Invoke-KbragNative -Exe $nodeCmd.Source -Arguments @("--version") -TimeoutSec $nodeTimeout -MaxEchoLines 5
    $nodeVer = "$($rn.StdOut)".Trim()
    if ($rn.Code -eq 0) { Write-Ok ("node " + $nodeVer) } else { Write-Warn2 ("node --version 失败（退出码 " + $rn.Code + "）") }
    if ($pnpmCmd) {
      $rp = Invoke-KbragNative -Exe $pnpmCmd.Source -Arguments @("--version") -TimeoutSec $nodeTimeout -MaxEchoLines 5
      $pnpmVer = "$($rp.StdOut)".Trim()
      if ($rp.Code -eq 0) { Write-Ok ("pnpm " + $pnpmVer) } else { Write-Warn2 ("pnpm --version 失败（退出码 " + $rp.Code + "）") }
      [void](Complete-KbragStep -Name "Node/pnpm 检查" -Tier "optional" -Detail ("node " + $nodeVer + " · pnpm " + $pnpmVer) -Ms $rn.Ms)
    } elseif (-not $npmCmd) {
      Write-Warn2 "npm 未找到，无法自动装 pnpm；请手动：npm install -g pnpm"
      [void](Skip-KbragStep -Name "pnpm" -Tier "optional" -Reason "npm 未找到，无法自动装 pnpm（手动：npm install -g pnpm）")
    } else {
      Write-Warn2 "pnpm 未找到（DSH 官方插件流程需要 pnpm）"
      $doInstall = $NoPrompt
      if (-not $doInstall -and -not $DryRun) {
        $ans = Read-Host "  现在自动安装 pnpm？[y/N]"
        $doInstall = ($ans -match '^(y|Y|yes|YES)$')
      }
      if (-not $doInstall) {
        Write-Warn2 "跳过（可稍后手动：npm install -g pnpm）"
        [void](Skip-KbragStep -Name "pnpm" -Tier "optional" -Reason "未安装 pnpm（可稍后手动：npm install -g pnpm）")
      } elseif ($DryRun) {
        Write-Warn2 "dry-run：将执行 npm install -g pnpm"
        [void](Skip-KbragStep -Name "pnpm" -Tier "optional" -Reason "dry-run：未执行 npm install -g pnpm")
      } else {
        $pnpmTimeout = Get-KbragTimeout "pnpm-install"
        $ri = Invoke-KbragNative -Exe $npmCmd.Source -Arguments @("install", "-g", "pnpm") `
          -TimeoutSec $pnpmTimeout -MaxEchoLines 60 -EchoLabel ("npm install -g pnpm（最多 " + $pnpmTimeout + "s）")
        $pnpmCmd = Get-Command pnpm -ErrorAction SilentlyContinue
        if ($ri.Code -eq 0 -and $pnpmCmd) {
          $rp2 = Invoke-KbragNative -Exe $pnpmCmd.Source -Arguments @("--version") -TimeoutSec $nodeTimeout -MaxEchoLines 5
          Write-Ok ("pnpm " + ("$($rp2.StdOut)".Trim()) + " 已安装")
          [void](Complete-KbragStep -Name "pnpm" -Tier "optional" -Detail "npm install -g pnpm 成功" -Ms $ri.Ms)
        } else {
          Write-Warn2 "npm 全局安装失败，尝试 corepack 启用…"
          $corepack = Get-Command corepack -ErrorAction SilentlyContinue
          if ($corepack) { [void](Invoke-KbragNative -Exe $corepack.Source -Arguments @("enable", "pnpm") -TimeoutSec 120 -MaxEchoLines 20) }
          $pnpmCmd = Get-Command pnpm -ErrorAction SilentlyContinue
          if ($pnpmCmd) {
            Write-Ok "pnpm 已经 corepack 启用"
            [void](Complete-KbragStep -Name "pnpm" -Tier "optional" -Detail "corepack enable pnpm 成功")
          } else {
            Write-Warn2 "pnpm 安装失败，请手动：npm install -g pnpm（或 corepack enable pnpm）"
            [void](Resolve-KbragFailure -Name "pnpm" -Tier "optional" -Reason ("pnpm 安装失败（退出码 " + $ri.Code + "；手动：npm install -g pnpm）") -Ms $ri.Ms)
          }
        }
      }
    }
  }
}

# ---------------------------------------------------------------- 5/6 dsh plugin add（CORE）

Write-Step "5/6 安装并激活 DSH 插件 (dsh plugin add)"
$dshCli = Resolve-KbragDshCli
if ($dshCli) {
  Write-Info ("dsh：" + $dshCli.Exe + "（来源：" + $dshCli.Source + "）")
} else {
  Write-Warn2 "dsh CLI 未找到（PATH 与 DSH 桌面运行时都没有）—— 插件市场路线：装 dsh-plugin-registry 后在设置面板一键安装"
}
# profile 自动检测：未指定时扫 $DSH_HOME/profiles —— 唯一即用；多个时交互选择（非交互必须显式指定）；
# 一个都没有则用 web（DSH 首次使用会自动创建）。`dsh plugin` 的 --profile 是必填项。
# 只有"真要装插件"时才解析 profile：-SkipDsh 时多 profile + 非交互不该把整个安装拦下来
# （实测：-SkipDsh -Yes 在有 6 个 profile 的机器上直接 exit 1，前面装好的依赖白装）。
$profileBlocked = ""
if (-not $SkipDsh -and -not $Profile -and $dshCli) {
  $profilesDir = Join-Path $DshHome "profiles"
  $candidates = @()
  if (Test-Path $profilesDir) {
    # 真实 profile 含 cordis.yml / package.json（DSH 部署目录）；node_modules 等杂物排除
    $candidates = @(Get-ChildItem $profilesDir -Directory -ErrorAction SilentlyContinue | Where-Object {
      (Test-Path (Join-Path $_.FullName "cordis.yml")) -or
      (Test-Path (Join-Path $_.FullName "package.json"))
    } | ForEach-Object { $_.Name })
  }
  if ($candidates.Count -eq 1) {
    $Profile = $candidates[0]
    Write-Ok ("profile 自动检测: $Profile（$profilesDir 下唯一）")
  } elseif ($candidates.Count -gt 1) {
    if (-not $NoPrompt -and -not $DryRun) {
      Write-Warn2 ("检测到多个 profile: " + ($candidates -join ", "))
      $ans = Read-Host "  用哪个？输入名称后回车"
      if ($ans -and ($candidates -contains $ans)) { $Profile = $ans }
      else {
        Write-Fail "未选择有效 profile，已中止（dsh plugin 的 --profile 为必填项）"
        $profileBlocked = "未选择有效 profile（多个 profile：" + ($candidates -join ", ") + "）"
      }
    } elseif ($DryRun) {
      $Profile = $candidates[0]
      Write-Warn2 ("dry-run：检测到多个 profile（" + ($candidates -join ", ") + "），演练暂用 " + $Profile + "；实际安装请带 -Profile <名称>")
    } else {
      Write-Fail ("检测到多个 profile（" + ($candidates -join ", ") + "）但当前是非交互模式：请带 -Profile <名称> 重跑")
      $profileBlocked = "多个 profile 无法自动选择：" + ($candidates -join ", ") + "（请带 -Profile <名称>）"
    }
  } else {
    $Profile = "web"
    Write-Warn2 "未检测到已有 profile，使用默认 web（DSH 首次使用会自动创建该 profile）"
  }
}

if ($profileBlocked) {
  if (-not (Resolve-KbragFailure -Name "DSH 插件安装" -Tier "core" -Reason $profileBlocked)) {
    [void](Stop-KbragRun -ExitCode 1)
    exit 1
  }
} elseif ($SkipDsh) {
  Write-Warn2 "-SkipDsh：跳过"
  [void](Skip-KbragStep -Name "DSH 插件安装" -Tier "core" -Reason "按 -SkipDsh 跳过（用户显式要求）")
} elseif ($Profile -eq "desktop") {
  # DSH 桌面的 desktop profile 由 Electron 应用独占管理：外部 dsh CLI 执行
  # `plugin --profile desktop ...` 会直接报 "managed exclusively by the Electron application"。
  # 0.3.x 桌面也不再随包提供 resources\runtime\cli\bin\dsh.cmd。插件必须走面板安装。
  Write-Warn2 "DSH 桌面插件需在应用内安装（desktop profile 不允许外部 CLI 修改）"
  Write-Info "请等安装器验收完成，再到设置 → 插件中安装并启用对应版本的 dsh-kb-rag，随后重启 DSH。"
  [void](Skip-KbragStep -Name "DSH 插件安装" -Tier "core" -Reason "desktop profile 由 DSH 桌面独占管理，需在 设置 → 插件 → 添加插件 中安装")
} elseif (-not $dshCli) {
  Write-Warn2 "跳过插件安装（无 dsh CLI）"
  [void](Skip-KbragStep -Name "DSH 插件安装" -Tier "core" -Reason "未找到 dsh CLI（PATH 与 DSH 桌面运行时都没有）")
} elseif ($DryRun) {
  Write-Info ("dry-run：将执行 " + $dshCli.Exe + " plugin --profile " + $Profile + " add dsh-kb-rag")
  [void](Skip-KbragStep -Name "DSH 插件安装" -Tier "core" -Reason "dry-run：未执行")
} else {
  $pluginTimeout = Get-KbragTimeout "plugin-add"
  $r = Invoke-KbragNative -Exe $dshCli.Exe -Arguments @("plugin", "--profile", $Profile, "add", "dsh-kb-rag") `
    -TimeoutSec $pluginTimeout -MaxEchoLines 80 -EchoLabel ("dsh plugin add（最多 " + $pluginTimeout + "s）")
  if ($r.Code -eq 0) {
    Write-Ok "插件已安装并自动激活（dsh.bundle 声明）"
    [void](Complete-KbragStep -Name "DSH 插件安装" -Tier "core" -Detail ("profile " + $Profile) -Ms $r.Ms)
  } else {
    Write-Warn2 ("插件安装失败（退出码 " + $r.Code + "），重试一次…")
    $r2 = Invoke-KbragNative -Exe $dshCli.Exe -Arguments @("plugin", "--profile", $Profile, "add", "dsh-kb-rag") `
      -TimeoutSec $pluginTimeout -MaxEchoLines 80 -EchoLabel ("dsh plugin add 重试（最多 " + $pluginTimeout + "s）")
    if ($r2.Code -eq 0) {
      Write-Ok "插件已安装并自动激活（第二次尝试成功）"
      [void](Complete-KbragStep -Name "DSH 插件安装" -Tier "core" -Detail ("profile " + $Profile + " · 第二次尝试成功") -Ms $r2.Ms)
    } else {
      Write-Fail ("dsh 插件安装失败（退出码 " + $r2.Code + "）—— 请检查上方输出（网络 / pnpm / profile 名）")
      $why = "dsh plugin add 退出码 " + $r2.Code
      if ($r2.TimedOut) { $why = "dsh plugin add 超过 " + $pluginTimeout + "s 未返回" }
      if (-not (Resolve-KbragFailure -Name "DSH 插件安装" -Tier "core" -Reason $why -Ms $r2.Ms)) {
        [void](Stop-KbragRun -ExitCode 1)
        exit 1
      }
    }
  }
}

# ---------------------------------------------------------------- 5.5/6 会话级技能
Write-Step "5.5/6 安装会话级技能（<DSH_HOME>\skills）"
# 为什么不能省：插件只提供工具，"什么时候该用哪个工具"写在技能里。
# 旧版安装器一字不提 skills，新用户 <DSH_HOME>\skills 是空的 → catalog 里没有条目 →
# 下载协议 / 引用契约 / 排障决策树永远不会被读到（实测：装了 18 份的机器上前 7 轮也没触发）。
#
# 记账口径（发布前评审 P2-2/P2-3）：技能是可选档 —— 写失败**不阻断**安装，但也不许报成功。
# 计数以"真的落地"为准：Copy-Item 加 -ErrorAction Stop，失败逐份计数并 Register-KbragFailure
# （进 failed[]，但 tier=optional 不改退出码）；成功/跳过同样进 steps[]，于是
# install-summary.json 里能查到「会话级技能」。旧版不判返回值，14 份全没写上也报 "14 新增"。
$skillSrc = Join-Path $RepoDir "skills"
if (-not (Test-Path $skillSrc)) { $skillSrc = Join-Path $RepoDir "docs\skills" }   # 仓库态（未打包）
$skillDst = Join-Path $DshHome "skills"
if ($FromDsh) {
  [void](Skip-KbragStep -Name "会话级技能" -Tier "optional" -Reason "由已加载的插件提供")
} elseif (-not (Test-Path $skillSrc)) {
  $skillWhy = "包内缺 skills/ 目录（" + $skillSrc + "）—— 跳过技能安装；用最新版重装可修复"
  Write-Warn2 $skillWhy
  [void](Skip-KbragStep -Name "会话级技能" -Tier "optional" -Reason $skillWhy)
} else {
  $srcFiles = @(Get-ChildItem $skillSrc -Filter *.md -ErrorAction SilentlyContinue)
  $srcDirs = @(Get-ChildItem $skillSrc -Directory -ErrorAction SilentlyContinue | Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName "SKILL.md") })
  if (($srcFiles.Count + $srcDirs.Count) -eq 0) {
    $skillWhy = "skills/ 目录为空 —— 跳过技能安装"
    Write-Warn2 $skillWhy
    [void](Skip-KbragStep -Name "会话级技能" -Tier "optional" -Reason $skillWhy)
  } elseif ($DryRun) {
    $skillCount = $srcFiles.Count + $srcDirs.Count
    Write-Info ("dry-run：将把 " + $skillCount + " 份技能写入 " + $skillDst + "（" + $srcFiles.Count + " 单文件 + " + $srcDirs.Count + " 目录）")
    [void](Skip-KbragStep -Name "会话级技能" -Tier "optional" -Reason ("dry-run：未写（会写 " + $skillCount + " 份到 " + $skillDst + "）"))
  } else {
    $swSkill = [System.Diagnostics.Stopwatch]::StartNew()
    $added = 0; $same = 0; $kept = 0; $failed = 0
    $skillErrs = New-Object System.Collections.ArrayList
    try {
      if (-not (Test-Path -LiteralPath $skillDst -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $skillDst -ErrorAction Stop | Out-Null
      }
    } catch {
      [void]$skillErrs.Add("建目录失败：" + $_.Exception.Message)
    }
    foreach ($f in $srcFiles) {
      $dst = Join-Path $skillDst $f.Name
      try {
        if (Test-Path -LiteralPath $dst -PathType Container) {
          throw ("目标位置是同名目录：" + $dst)
        }
        if (Test-Path -LiteralPath $dst -PathType Leaf) {
          $h1 = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256 -ErrorAction Stop).Hash
          $h2 = (Get-FileHash -LiteralPath $dst -Algorithm SHA256 -ErrorAction Stop).Hash
          if ($h1 -eq $h2) { $same++; continue }
          if (-not $ForceSkills) {
            $kept++
            Write-Info ("保留本地已改动的 " + $f.Name + "（要覆盖加 -ForceSkills）")
            continue
          }
        }
        Copy-Item -LiteralPath $f.FullName -Destination $dst -Force -ErrorAction Stop
        $added++
      } catch {
        $failed++
        [void]$skillErrs.Add($f.Name + "：" + $_.Exception.Message)
      }
    }
    # 目录型 skill（多文件、带 scripts/ 与 references/）：整棵树复制，逐文件比对/保留。
    foreach ($d in $srcDirs) {
      $dstRoot = Join-Path $skillDst $d.Name
      if (Test-Path -LiteralPath $dstRoot -PathType Leaf) {
        $failed++
        [void]$skillErrs.Add($d.Name + "：目标位置是同名文件：" + $dstRoot)
        continue
      }
      $dirFiles = @(Get-ChildItem -LiteralPath $d.FullName -Recurse -File -ErrorAction SilentlyContinue |
                    Where-Object { $_.FullName -notmatch '__pycache__|\.pyc$|\.lock$' })
      foreach ($sf in $dirFiles) {
        $rel = $sf.FullName.Substring($d.FullName.Length).TrimStart([char[]]@('\', '/'))
        $dst = Join-Path $dstRoot $rel
        try {
          $dstParent = Split-Path -Parent $dst
          if (-not (Test-Path -LiteralPath $dstParent -PathType Container)) {
            New-Item -ItemType Directory -Force -Path $dstParent -ErrorAction Stop | Out-Null
          }
          if (Test-Path -LiteralPath $dst -PathType Leaf) {
            $h1 = (Get-FileHash -LiteralPath $sf.FullName -Algorithm SHA256 -ErrorAction Stop).Hash
            $h2 = (Get-FileHash -LiteralPath $dst -Algorithm SHA256 -ErrorAction Stop).Hash
            if ($h1 -eq $h2) { $same++; continue }
            if (-not $ForceSkills) {
              $kept++
              continue
            }
          }
          Copy-Item -LiteralPath $sf.FullName -Destination $dst -Force -ErrorAction Stop
          $added++
        } catch {
          $failed++
          [void]$skillErrs.Add($d.Name + "/" + $rel + "：" + $_.Exception.Message)
        }
      }
    }
    $swSkill.Stop()
    $msSkill = [int]$swSkill.ElapsedMilliseconds
    $skillDetail = ("" + $added + " 新增 · " + $same + " 已最新 · " + $kept + " 保留 · " + $failed + " 失败")
    if ($failed -gt 0) {
      Write-Fail ("技能就位：" + $skillDetail)
      Write-Fail ("技能写入失败（技能是可选档：不阻断安装，但装上后模型读不到技能）：" + (Get-KbragShort ($skillErrs -join "；") 400))
      [void](Register-KbragFailure -Name "会话级技能" -Tier "optional" -Reason $skillDetail -Ms $msSkill)
      Write-Info ("修法：修好 " + $skillDst + " 的权限/同名文件后重跑安装器（已就位的会按「已最新」跳过）")
    } else {
      Write-Ok ("技能就位：" + $skillDetail)
      Write-Info ("目录：" + $skillDst + "（重启 DSH 后新会话生效）")
      [void](Complete-KbragStep -Name "会话级技能" -Tier "optional" -Detail $skillDetail -Ms $msSkill)
    }
  }
}

# ---------------------------------------------------------------- 6/6 模型（MUST，绝不许跳）

Write-Step "6/6 嵌入 / 精排模型"
$ModelsCache = Get-KbragModelCacheState -PythonExe $pyExe -Engine $Engine
if ((Get-KbragRun).Failed | Where-Object { $_.tier -eq "core" }) {
  Set-KbragModelsState -Ready $false -Source "blocked"
  [void](Skip-KbragStep -Name "模型准备" -Tier "must" -Reason "先修复核心安装步骤后重试")
} elseif ($ModelsCache.Ready) {
  Write-Ok ("模型已在本机缓存（" + $ModelsCache.Root + "），无需下载")
  Set-KbragModelsState -Ready $true -Source "cache"
  [void](Complete-KbragStep -Name "模型准备" -Tier "must" -Detail ("已缓存：" + $ModelsCache.Root))
} elseif ($DryRun) {
  Write-Warn2 "dry-run：跳过模型下载"
  Set-KbragModelsState -Ready $false -Source "dry-run"
  [void](Skip-KbragStep -Name "模型准备" -Tier "must" -Reason "dry-run：未执行下载（dry-run 的 models_ready 不计入退出码）")
} elseif ($NoModels -and -not $Unattended) {
  Write-Warn2 "-NoModels：跳过预下载，首次入库前请运行 /kb setup 完成安装"
  Set-KbragModelsState -Ready $false -Source "no-models"
  [void](Skip-KbragStep -Name "模型准备" -Tier "must" -Reason "按 -NoModels 跳过（仅交互模式允许；无人值守不允许）")
} elseif ($OfflineDir) {
  $why = "加速安装版模型缓存不完整。请检查 HF_HUB_CACHE 及 offline/models。"
  Write-Fail $why
  [void](Register-KbragFailure -Name "模型准备" -Tier "must" -Reason $why)
} elseif (-not $pyExe) {
  $why = "没有可用解释器，无法下载模型"
  Set-KbragModelsState -Ready $false -Source "download" -Error $why
  if (-not (Resolve-KbragFailure -Name "模型准备" -Tier "must" -Reason $why)) {
    [void](Stop-KbragRun -ExitCode 1)
    exit 1
  }
} else {
  $dl = Install-KbragModelsEnsure -PythonExe $pyExe -Engine $Engine -KbRoot (Join-Path $KbHome "setup-kb") -LogDir $LogDir
  if ($dl.Ok) {
    Set-KbragModelsState -Ready $true -Attempts $dl.Attempts -Roles $dl.Roles -Source "download" -Error ""
    Write-Ok "模型已就绪（embed bge-small-zh-v1.5 · rerank bge-reranker-base）"
    [void](Complete-KbragStep -Name "模型准备" -Tier "must" -Detail ("通道 " + ($dl.Attempts -join "→")))
  } else {
    Set-KbragModelsState -Ready $false -Attempts $dl.Attempts -Roles $dl.Roles -Source "download" -Error $dl.Error
    Write-Fail ("模型未就绪：" + (Get-KbragShort $dl.Error 300))
    if ($dl.Log) { Write-Info ("日志：" + $dl.Log) }
    Write-Info "受限网络：KB_HF_MIRROR_FIRST=1 或 HF_ENDPOINT=https://hf-mirror.com 后重跑"
    Write-Info "模型是 MUST 档：不许跳过 —— 装不成就 exit 1（否则用户以为能用、首次检索才炸）"
    if (-not (Resolve-KbragFailure -Name "模型准备" -Tier "must" -Reason (Get-KbragShort $dl.Error 300))) {
      [void](Stop-KbragRun -ExitCode 1)
      exit 1
    }
  }
}

# 仅当真实的离线检索通过时才发布解释器，失败后保留上次可用的 python.txt。
if (-not $DryRun -and (Get-KbragRunExitCode) -eq 0 -and $run.ModelsReady) {
  Write-Step "验收 PDF 入库、向量检索和重排"
  $check = Invoke-KbragNative -Exe $pyExe -Arguments @("-B", (Join-Path $ScriptDir "lib\verify_install.py")) -TimeoutSec 300 -MaxEchoLines 10
  if ($check.Code -ne 0 -or $check.StdOut -notmatch 'reranking OK') {
    $why = if ($check.TimedOut) { "离线验收超时，请检查可用内存" } else { Get-KbragShort $check.StdErr 600 }
    Write-Fail ("离线检索验收失败：" + $why)
    Set-KbragModelsState -Ready $false -Source "verification" -Error $why
    [void](Register-KbragFailure -Name "离线检索验收" -Tier "core" -Reason $why)
  } else {
    [void](Complete-KbragStep -Name "离线检索验收" -Tier "core" -Detail "PDF / 向量 / 混合检索 / 重排" -Ms $check.Ms)
  }
}

if ((Get-KbragRunExitCode) -eq 0 -and $pyExe) {
  if ($venvFailed) {
    [void](Skip-KbragStep -Name "写 python.txt" -Tier "core" -Reason "venv 没建起来：不写指向它的 python.txt")
  } elseif ($DryRun) {
    [void](Skip-KbragStep -Name "写 python.txt" -Tier "core" -Reason ("dry-run：未写（会写 " + (Get-KbragPythonTxtPath) + "）"))
  } else {
    # 解释器写进 python.txt：插件侧按 KB_PYTHON → python.txt → venv 解析，两边同一个 python。
    try {
      $txt = Write-KbragPythonTxt $pyExe
      Write-Ok ("已写 " + $txt + $(if ($NoVenv) { "（指向基础解释器）" } else { "" }))
      [void](Complete-KbragStep -Name "写 python.txt" -Tier "core" -Detail $txt)
    } catch {
      Write-Fail ("写 python.txt 失败：" + $_.Exception.Message)
      if (-not (Resolve-KbragFailure -Name "写 python.txt" -Tier "core" -Reason $_.Exception.Message)) {
        [void](Stop-KbragRun -ExitCode 1)
        exit 1
      }
    }
  }
}

$code = Get-KbragRunExitCode
Out-Kbrag ""
if ($DryRun) {
  Write-Info "演练结束，未做任何变更"
} elseif ($code -ne 0) {
  Write-Fail ("安装未完成，请修复后重试。明细见 " + (Join-Path $LogDir "install-summary.json"))
} elseif (-not $run.ModelsReady) {
  Write-Warn2 "已跳过模型和验收。首次入库前请运行 /kb setup 完成安装。"
} else {
  if ($FromDsh) { Write-SetupState "verified" } else { Write-SetupState "restart" }
  Write-Ok "安装完成，临时 PDF 入库、混合检索和重排均已通过"
  if ($FromDsh) { Out-Kbrag "KB_RAG_SETUP_OK" } else {
    if ($Profile -eq "desktop" -or -not $dshCli -or $SkipDsh) {
      Write-Info "请先在 DSH 设置 → 插件中确认已安装并启用 dsh-kb-rag。"
    }
    Write-Info "请完全退出并重开 DSH，在新会话输入 /kb status 确认已加载 $ExpectTools 个 kb_* 工具，再入库。"
    Write-Info "可先导入一篇带文字的 PDF，再问一个能回到原文核对的问题。"
  }
}
if (-not $DryRun) {
  Write-Info ("安装日志目录：" + $LogDir)
  Write-KbragLog (Join-Path $LogDir "install.log") ("=== install.ps1 结束 · py=" + $pyExe + " · exit=" + $code)
}
$code = Stop-KbragRun -ExitCode $code
exit $code
} catch {
  Write-Fail ("安装中断：" + $_.Exception.Message)
  if ($run) {
    [void](Register-KbragFailure -Name "安装中断" -Tier "core" -Reason $_.Exception.Message)
    [void](Stop-KbragRun -ExitCode 1)
  }
  exit 1
} finally {
  if ($setupLock) { $setupLock.Dispose() }
}
