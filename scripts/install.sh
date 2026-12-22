#!/usr/bin/env bash
# dsh-kb-rag — one-click installer (macOS / Linux / Git Bash)
#
# 一条链：定位 Python（KB_PYTHON → PATH → DSH 运行时）→ 建共享 venv → 分步装依赖 → 写 python.txt
#         → 引擎冒烟 → Node/pnpm → dsh 插件安装激活 → 模型预下载（3 秒探针决定直连还是镜像）。
#
# 用法：./scripts/install.sh [--profile <name>] [--mirror <pip镜像>] [--models] [--no-models]
#                            [--with-paper] [--dry-run] [--skip-pip] [--skip-node] [--skip-dsh]
#                            [--venv-dir <dir>] [--no-venv] [--requirements <file>] [-y]
#                            [--force-skills] [--unattended | -u] [--data-root <dir>]
#
# --data-root <dir>：统一数据根（kb_root = <data_root>/kb，模型缓存 = <data_root>/models/huggingface/hub）。
#   · 只在尚未配置时写入共享 config.json（经引擎 `root init`，推荐盘算法由引擎计算）；
#   · 已有配置一律复用、不重复询问、不静默覆盖（要改：python kb_engine.py root set '{...}'）；
#   · 交互安装且未给 --data-root 时询问一次（回车接受推荐默认）；
#     --yes / --unattended / --from-dsh / --dry-run / CI / 非 TTY 不提问，用推荐默认（dry-run 不写配置）。
#
# --unattended（与 Windows 侧 -Unattended 等价）：无人值守
#   · 不提问（隐含 -y）；可选步骤失败 / 超时 → `[!!] 跳过：原因` + 记 summary + 继续，不改退出码；
#   · CORE（Python 依赖 / dsh 插件）失败重试一次，仍失败继续把能做的做完，最终 exit 1；
#   · MUST（模型）绝不许跳：--no-models 会被忽略，模型未就绪一律 exit 1（不会 warning 后 exit 0）；
#   · 记录面：<DSH_HOME>/kb-rag/logs/install-<yyyyMMdd-HHmmss>.log（全文 tee）
#            <DSH_HOME>/kb-rag/logs/install-summary.json（steps/skipped/failed/models_ready/duration_s）；
#   · --dry-run 一律零写入（不建目录、不建日志、不建总结）。
#
# 环境变量：KB_PYTHON（基础解释器）、KB_RAG_VENV（venv 目录）、DSH_HOME、
#           PIP_INDEX_URL（pip 镜像）、HF_ENDPOINT（模型镜像）、KB_HF_MIRROR_FIRST=1（模型直接走镜像）、
#           KB_EMBED_MODEL / KB_RERANK_MODEL、KB_INSTALL_TIMEOUT（覆盖单步超时秒数）、
#           HF_HUB_CACHE / HUGGINGFACE_HUB_CACHE / HF_HOME（显式设置时优先，安装器不覆盖）、
#           KB_RAG_CONFIG（覆盖共享 config.json 的路径，测试/便携用）。
#
# 与 Windows 侧（scripts/install.ps1）等价，能力差异只有三处，都如实写在输出里：
#   1) 没有 DSH 桌面安装目录可推导（Windows 从运行中的 DeepSeek Harness.exe 推），
#      Unix 只认 <DSH_HOME>/dsh-runtimes/*/dependencies/python/bin/python3 与 PATH；
#   2) dsh CLI 只从 PATH 与 DSH 运行时的 bin 找，找不到就跳过插件安装并说明；
#   3) pip 日志、venv 布局一致，但 PowerShell 专属的注册表/进程探测没有对应物。
set -u
set -o pipefail

BOLD=$'\033[1m'; DIM=$'\033[2m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RED=$'\033[31m'; CYAN=$'\033[36m'; RESET=$'\033[0m'
if [ ! -t 1 ]; then BOLD=""; DIM=""; GREEN=""; YELLOW=""; RED=""; CYAN=""; RESET=""; fi

ok()     { printf '%s[OK]%s %s\n'  "$GREEN"  "$RESET" "$*"; }
warn()   { printf '%s[!!]%s %s\n'  "$YELLOW" "$RESET" "$*"; }
fail()   { printf '%s[XX]%s %s\n'  "$RED"    "$RESET" "$*"; }
step()   { printf '\n%s== %s%s\n' "$BOLD$CYAN" "$*" "$RESET"; }
info()   { printf '%s     %s%s\n' "$DIM" "$*" "$RESET"; }
die()    { fail "$*"; exit 1; }

DRY_RUN=0; SKIP_PIP=0; SKIP_NODE=0; SKIP_DSH=0; WITH_PAPER=0; FROM_DSH=0; NO_MODELS=0; ASSUME_YES=0
NO_VENV=0; VENV_DIR=""; REQUIREMENTS=""; UNATTENDED=0; DATA_ROOT=""
DATA_ROOT_ACTIVE=""; KB_ROOT_ACTIVE=""; HF_CACHE_ACTIVE=""; HF_CACHE_SOURCE=""
FORCE_SKILLS="${FORCE_SKILLS:-0}"   # 1 = 覆盖 <DSH_HOME>/skills 里本地改过的同名技能（等价 --force-skills）
PROFILE=""; MIRROR="${PIP_INDEX_URL:-}"
EMBED_MODEL="${KB_EMBED_MODEL:-BAAI/bge-small-zh-v1.5}"
RERANK_MODEL="${KB_RERANK_MODEL:-BAAI/bge-reranker-base}"
EXPECT_TOOLS=15   # DSH 会话集：12 个基础工具 + kb_queue / kb_scope / kb_library（以 /kb status 为准）

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
REPO_DIR=$(cd -- "$SCRIPT_DIR/.." && pwd)
ENGINE="$REPO_DIR/kb_engine.py"
if [ -f "$REPO_DIR/requirements.txt" ]; then REQUIREMENTS="${REQUIREMENTS:-$REPO_DIR/requirements.txt}"; fi

usage() {
  cat <<'USAGE'
用法: ./scripts/install.sh [选项]

  --profile <name>      DSH profile（不传则自动检测 $DSH_HOME/profiles）
  --mirror <url>        pip 镜像（失败自动换清华源重试一次）
  --models              默认预下载嵌入 + 精排模型（embed 95MB + rerank 1.1GB）
  --no-models           跳过模型预下载（首次检索时再下；--unattended 下被忽略，模型是 MUST 档）
  --with-paper          一并装 kb-paper 论文流水线依赖（PyYAML + python-docx，约 4.3 MB；默认不装）
  --with-docx           --with-paper 的旧别名（早期只装 python-docx，现已并入同一组）
  --dry-run             只打印计划：不建 venv、不装依赖、不写文件（连日志/总结都不写）
  --skip-pip            跳过依赖安装
  --skip-node           跳过 Node/pnpm 检查
  --skip-dsh            跳过 dsh 插件安装
  --venv-dir <dir>      venv 目录（默认 <DSH_HOME>/kb-rag/venv）
  --no-venv             不建 venv，依赖装进基础解释器（旧行为）
  --requirements <file> 指定 requirements.txt
  --data-root <dir>     统一数据根（首次初始化时写入；已有配置复用、不静默覆盖）。
                        库 = <dir>/kb，模型缓存 = <dir>/models/huggingface/hub。
                        不给时：交互安装询问一次（回车接受推荐默认）；非交互用推荐默认。
  --force-skills        覆盖 <DSH_HOME>/skills 里本地改动过的同名技能（默认保留本地版本；等价 FORCE_SKILLS=1）
  -y, --yes             免交互（只管不提问；要"失败继续 + 写总结 + 模型必成"请用 --unattended）
  -u, --unattended      无人值守：可选步骤失败/超时跳过并记录、CORE 重试一次、模型必须就绪
  -h, --help            本帮助
USAGE
  exit 0
}

while [ $# -gt 0 ]; do
  case "$1" in
    --profile)      PROFILE="${2:-}"; shift 2 ;;
    --mirror)       MIRROR="${2:-}"; shift 2 ;;
    --models)       shift ;; # 默认完整安装，兼容旧入口
    --from-dsh)     FROM_DSH=1; UNATTENDED=1; ASSUME_YES=1; SKIP_DSH=1; SKIP_NODE=1; shift ;;
    --no-models)    NO_MODELS=1; shift ;;
    --with-paper|--with-docx) WITH_PAPER=1; shift ;;
    --dry-run)      DRY_RUN=1; shift ;;
    --skip-pip)     SKIP_PIP=1; shift ;;
    --skip-node)    SKIP_NODE=1; shift ;;
    --skip-dsh)     SKIP_DSH=1; shift ;;
    --venv-dir)     VENV_DIR="${2:-}"; shift 2 ;;
    --no-venv)      NO_VENV=1; shift ;;
    --venv)         : ;; # 兼容旧命令行：1.7.0 起 venv 默认就建
    --requirements) REQUIREMENTS="${2:-}"; shift 2 ;;
    --data-root)    DATA_ROOT="${2:-}"; shift 2 ;;
    --force-skills) FORCE_SKILLS=1; shift ;;
    -y|--yes)       ASSUME_YES=1; shift ;;
    -u|--unattended) UNATTENDED=1; ASSUME_YES=1; shift ;;
    -h|--help)      usage ;;
    *) die "unknown option: $1 (see --help)" ;;
  esac
done

# --unattended 语义：= -y + 失败继续 + 写总结 + 模型必须就绪（MUST 档绝不许跳）
if [ "$UNATTENDED" -eq 1 ]; then
  # 日志要干净：无人值守的输出会被写进 install-<ts>.log，不塞 ANSI 颜色码
  BOLD=""; DIM=""; GREEN=""; YELLOW=""; RED=""; CYAN=""; RESET=""
  if [ "$NO_MODELS" -eq 1 ]; then
    warn "--no-models 与 --unattended 冲突：无人值守要求模型就绪，已忽略 --no-models（模型是 MUST 档）"
    NO_MODELS=0
  fi
fi

[ -f "$ENGINE" ] || die "kb_engine.py not found at: $ENGINE"

DSH_HOME_DIR="${DSH_HOME:-$HOME/.dsh}"
KB_HOME="$DSH_HOME_DIR/kb-rag"
LOG_DIR="$KB_HOME/logs"
PYTHON_TXT="$KB_HOME/python.txt"
STAMP=$(date +%Y%m%d-%H%M%S)
LOG_FILE=""
SUMMARY_FILE=""
if [ "$DRY_RUN" -eq 0 ]; then
  LOG_FILE="$LOG_DIR/install-$STAMP.log"
  SUMMARY_FILE="$LOG_DIR/install-summary.json"
fi

# ---------------------------------------------------------------- 运行账本（无人值守的三档）
# tier: core（缺了跑不起来 → 重试一次，仍失败最终 exit 1）
#       must（模型就绪 → 绝不许跳，未就绪 exit 1）
#       optional（体检类 → 失败/超时跳过并记录，不改退出码）
STEPS=(); FATAL=0; MODELS_READY=0; MODEL_ERROR=""; MODELS_ATTEMPTS=""
START_SECONDS=$SECONDS

rec() { # rec <name> <tier> <status> <detail> <ms>
  local detail="${4:-}"
  detail="${detail//|//}"
  STEPS+=("${1:-}|${2:-optional}|${3:-ok}|$detail|${5:-0}")
}
step_ok()   { rec "$1" "$2" "ok" "${3:-}" "${4:-0}"; }
step_skip() { rec "$1" "$2" "skipped" "${3:-}" "${4:-0}"; warn "跳过：${3:-$1}"; }
step_fail() { rec "$1" "$2" "failed" "${3:-}" "${4:-0}"; fail "$1 失败：${3:-}"; }

# CORE 失败：记录 + 决定控制流（无人值守继续，交互立即收尾 exit 1）
core_fail() { # core_fail <name> <reason> [ms]
  step_fail "$1" "core" "${2:-}" "${3:-0}"
  FATAL=1
  if [ "$UNATTENDED" -eq 1 ]; then
    warn "无人值守：失败已记录，继续执行剩余步骤（最终 exit 1）"
  else
    finish_and_exit 1
  fi
}

write_summary() { # write_summary <exit_code>
  local rc="${1:-0}" dur=$((SECONDS - START_SECONDS)) tsv i
  # -DryRun 零写入：连目录都不建（契约 §8.4）
  [ "$DRY_RUN" -eq 0 ] || return 0
  [ -n "${SUMMARY_FILE:-}" ] || return 0
  mkdir -p "$LOG_DIR" 2>/dev/null || return 0
  tsv="$LOG_DIR/.steps-$STAMP.txt"
  : > "$tsv" 2>/dev/null || return 0
  for i in ${STEPS[@]+"${STEPS[@]}"}; do printf '%s\n' "$i" >> "$tsv"; done
  if [ -n "${PY_BIN:-}" ] && [ -x "${PY_BIN:-}" ]; then
    "$PY_BIN" - "$tsv" "$SUMMARY_FILE" "$rc" "$dur" "$UNATTENDED" "${LOG_FILE:-}" "$MODELS_READY" "${MODEL_ERROR:-}" "${MODELS_ATTEMPTS:-}" \
      "${DATA_ROOT_ACTIVE:-}" "${KB_ROOT_ACTIVE:-}" "${HF_CACHE_ACTIVE:-}" "${HF_CACHE_SOURCE:-}" <<'PYEOF' || true
import json, sys
tsv, out, rc, dur, unattended, log, models_ready, model_error, attempts, data_root, kb_root, hf_cache, hf_source = sys.argv[1:14]
steps = []
with open(tsv, encoding="utf-8") as fh:
    for line in fh:
        line = line.rstrip("\n")
        if not line:
            continue
        parts = line.split("|")
        while len(parts) < 5:
            parts.append("")
        try:
            ms = int(parts[4] or 0)
        except ValueError:
            ms = 0
        steps.append({"name": parts[0], "tier": parts[1], "status": parts[2],
                      "detail": parts[3], "ms": ms})
doc = {
    "label": "install.sh",
    "unattended": unattended == "1",
    "dry_run": False,
    "duration_s": int(dur),
    "exit_code": int(rc),
    "ok": int(rc) == 0,
    "python": "",
    "log": log,
    "models_ready": models_ready == "1",
    "models": {"ready": models_ready == "1", "attempts": [a for a in attempts.split(",") if a],
               "error": model_error, "source": "download"},
    "steps": steps,
    "skipped": [{"name": s["name"], "tier": s["tier"], "reason": s["detail"], "ms": s["ms"]}
                for s in steps if s["status"] == "skipped"],
    "failed": [{"name": s["name"], "tier": s["tier"], "reason": s["detail"], "ms": s["ms"]}
               for s in steps if s["status"] == "failed"],
    "notes": ([("数据根：" + data_root + " · kb_root：" + kb_root + " · 模型缓存：" + hf_cache + "（来源：" + hf_source + "）")]
              if data_root else []),
}
with open(out, "w", encoding="utf-8") as fh:
    json.dump(doc, fh, ensure_ascii=False, indent=1)
PYEOF
  else
    printf '{"exit_code": %s, "steps": %d, "models_ready": %s}\n' \
      "$rc" "${#STEPS[@]}" "$([ "$MODELS_READY" -eq 1 ] && echo true || echo false)" > "$SUMMARY_FILE" 2>/dev/null || true
  fi
  rm -f "$tsv" 2>/dev/null || true
}

finish_and_exit() { # finish_and_exit <exit_code>
  local rc="${1:-0}"
  if [ "$DRY_RUN" -eq 0 ]; then
    if [ "$rc" -eq 0 ]; then
      if [ "$UNATTENDED" -eq 1 ] && [ "${#STEPS[@]}" -gt 0 ]; then
        ok "无人值守安装完成（可选步骤的跳过明细见 install-summary.json）"
      fi
    else
      fail "安装未完成（exit 1）：见上面失败的步骤与 install-summary.json"
    fi
  fi
  write_summary "$rc"
  if [ "$DRY_RUN" -eq 0 ] && [ -n "${LOG_FILE:-}" ]; then
    info "日志：$LOG_FILE"
    [ -n "${SUMMARY_FILE:-}" ] && info "总结：$SUMMARY_FILE"
  fi
  exit "$rc"
}

write_setup_state() {
  mkdir -p "$KB_HOME" || return 1
  printf '{"status":"%s","at":%s}\n' "$1" "$2" > "$KB_HOME/setup-state.json.$$.tmp" &&
    mv -f "$KB_HOME/setup-state.json.$$.tmp" "$KB_HOME/setup-state.json"
}
if [ "$DRY_RUN" -eq 0 ]; then
  write_setup_state pending 0 || die "无法记录安装状态"
fi

# --unattended 的"全文 tee"：脚本自己的输出 + 所有子命令输出都进 install-<ts>.log。
# 用进程替换而不是把每条命令都接 tee：代码不用为日志改形状，子命令输出也自动进日志。
if [ "$UNATTENDED" -eq 1 ] && [ "$DRY_RUN" -eq 0 ]; then
  if mkdir -p "$LOG_DIR" 2>/dev/null && : > "$LOG_FILE" 2>/dev/null; then
    exec > >(tee -a "$LOG_FILE") 2>&1
  else
    warn "建不了日志目录 $LOG_DIR：本次不写日志"
  fi
fi

printf '%s' "$BOLD"
cat <<'BANNER'
  ┌─────────────────────────────────────────────┐
  │  dsh-kb-rag · one-click installer           │
  │  local literature knowledge-base RAG (DSH)  │
  └─────────────────────────────────────────────┘
BANNER
printf '%s' "$RESET"

[ "$DRY_RUN" -eq 1 ] && warn "--dry-run: 只打印将执行的动作（不建 venv、不装依赖、不写文件；连日志/总结都不写）"
if [ "$NO_MODELS" -eq 0 ]; then
  info "包含 Python 依赖和两个模型（共约 1.2 GB）。请保持 DSH 打开，等临时 PDF 验收成功后再入库。"
fi
info "DSH_HOME：$DSH_HOME_DIR"
info "python.txt：$PYTHON_TXT"
info "依赖清单：${REQUIREMENTS:-内置包列表（没找到 requirements.txt）}"
info "日志：${LOG_FILE:-（dry-run 不写日志）}"
if [ "$UNATTENDED" -eq 1 ]; then
  info "无人值守：不提问；CORE（依赖 / 插件）失败重试一次，仍失败最终 exit 1；MUST（模型）绝不许跳；可选步骤失败或超时 → [!!] 跳过并记录"
fi

# ---------------------------------------------------------------- 内存检查
ram_gb() {
  case "$(uname -s)" in
    Darwin) sysctl -n hw.memsize 2>/dev/null | awk '{printf "%.1f", $1/1073741824}' ;;
    *) awk '/^MemTotal:/{printf "%.1f", $2/1048576; exit}' /proc/meminfo 2>/dev/null ;;
  esac
}
RAM_GB=$(ram_gb)
if [ -n "${RAM_GB:-}" ]; then
  ram_verdict=$(awk -v g="$RAM_GB" 'BEGIN{print (g>=8)?"ok":(g>=4)?"warn":"low"}')
  case "$ram_verdict" in
    ok)   ok "本机内存: $RAM_GB GB"; step_ok "内存检查" optional "$RAM_GB GB" ;;
    warn) warn "本机内存: $RAM_GB GB，低于建议的 8GB —— 运行重排模型（约 1.1GB）时内存偏紧"
          step_ok "内存检查" optional "$RAM_GB GB（低于建议 8GB）" ;;
    low)  warn "本机内存: $RAM_GB GB，远低于建议的 8GB —— 跑 torch + 重排模型很可能内存不足"
          step_ok "内存检查" optional "$RAM_GB GB（远低于建议）" ;;
  esac
else
  warn "无法读取本机内存大小（不影响安装）"
  step_ok "内存检查" optional "读不到（不影响安装）"
fi

# ---------------------------------------------------------------- 1/6 Python

python_ok() {
  local exe="$1" ver major minor
  [ -x "$exe" ] || return 1
  ver=$("$exe" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo "0.0")
  [ "$ver" = "0.0" ] && return 1
  major=${ver%%.*}; minor=${ver#*.}
  { [ "$major" -ge 4 ] || { [ "$major" -eq 3 ] && [ "${minor:-0}" -ge 9 ]; }; } 2>/dev/null
}

dsh_runtime_pythons() {
  # DSH 运行时的 python：Windows 布局是 Scripts/python.exe，Unix 布局是 bin/python3。
  # 只 glob <DSH_HOME>/dsh-runtimes/*/dependencies/python/(bin/python3|python.exe)。
  local base="$DSH_HOME_DIR/dsh-runtimes"
  [ -d "$base" ] || return 0
  find "$base" -maxdepth 4 -type f \( -name python3 -o -name python \) -path "*/dependencies/python/bin/*" 2>/dev/null | head -5
}

step "1/6 定位 Python (>= 3.9)"
T0=$SECONDS
BASE_PY=""
if [ -n "${KB_PYTHON:-}" ] && python_ok "$KB_PYTHON"; then BASE_PY="$KB_PYTHON"; ok "found: KB_PYTHON ($BASE_PY)"; fi
if [ -z "$BASE_PY" ]; then
  for cand in python3 python py; do
    if command -v "$cand" >/dev/null 2>&1; then
      resolved=$(command -v "$cand")
      if python_ok "$resolved"; then BASE_PY="$resolved"; ok "found: $cand ($resolved)"; break; fi
      warn "$cand version < 3.9 或无法运行，跳过"
    fi
  done
fi
if [ -z "$BASE_PY" ]; then
  while IFS= read -r cand; do
    [ -n "$cand" ] || continue
    if python_ok "$cand"; then BASE_PY="$cand"; ok "found: DSH 运行时 ($cand)"; break; fi
  done <<EOF
$(dsh_runtime_pythons)
EOF
fi
if [ -z "$BASE_PY" ]; then
  fail "未找到 Python >= 3.9。装一个后重跑：macOS brew install python / Debian apt install python3（或设 KB_PYTHON）"
  core_fail "定位 Python" "未找到 Python >= 3.9" "$(( (SECONDS - T0) * 1000 ))"
  finish_and_exit 1
fi
step_ok "定位 Python" core "$BASE_PY" "$(( (SECONDS - T0) * 1000 ))"
info "Unix 侧不推导 DSH 桌面安装目录（那是 Windows 的进程/注册表路径）；只认 PATH 与 \$DSH_HOME/dsh-runtimes"

# ---------------------------------------------------------------- 1.5/6 统一数据根

# 解析与推荐盘算法全部交给引擎 root 命令（不在 bash 里重写一套）：
#   python kb_engine.py root show '{"action":"show"}'
#   python kb_engine.py root init '<JSON>'   （payload: {"action":"init","data_root":"..."}）
root_parse_json() {
  # stdin（引擎输出，可能混有日志行）→ 单行 JSON；取整段或最后一条可解析的 JSON 对象。
  "$BASE_PY" -c 'import json,sys
raw = sys.stdin.read()
obj = None
try:
    obj = json.loads(raw)
except Exception:
    for line in reversed(raw.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            obj = json.loads(s)
            break
        except Exception:
            continue
if obj is None:
    sys.exit(2)
sys.stdout.write(json.dumps(obj, ensure_ascii=False))' 2>/dev/null
}

ROOT_JSON=""; ROOT_RAW=""; ROOT_RC=1
root_call() {
  # root_call <show|init> [data_root]：结果放 ROOT_JSON / ROOT_RAW / ROOT_RC。
  local action="$1" droot="${2:-}" payload out rc parsed
  if [ "$action" = "init" ]; then
    payload=$("$BASE_PY" -c 'import json,sys
sys.stdout.write(json.dumps({"action": "init", "data_root": sys.argv[1]}))' "$droot") || payload=""
    if [ -z "$payload" ]; then ROOT_JSON=""; ROOT_RAW=""; ROOT_RC=1; return 1; fi
    out=$("$BASE_PY" -B "$ENGINE" root init "$payload" 2>&1); rc=$?
  else
    out=$("$BASE_PY" -B "$ENGINE" root show '{"action":"show"}' 2>&1); rc=$?
  fi
  ROOT_RAW="$out"; ROOT_RC="$rc"
  parsed=$(printf '%s' "$out" | root_parse_json)
  if [ -z "$parsed" ]; then ROOT_JSON=""; ROOT_RC=1; return 1; fi
  ROOT_JSON="$parsed"
  return 0
}

root_get() {
  # root_get <顶层字段>：从 ROOT_JSON 取值；布尔输出 true/false，缺失输出空行。
  printf '%s' "$ROOT_JSON" | KBRAG_ROOT_KEY="$1" "$BASE_PY" -c 'import json,os,sys
try:
    obj = json.loads(sys.stdin.read())
except Exception:
    sys.exit(0)
cur = obj
for part in os.environ.get("KBRAG_ROOT_KEY", "").split("."):
    cur = cur.get(part) if isinstance(cur, dict) else None
if cur is None:
    print("")
elif isinstance(cur, bool):
    print("true" if cur else "false")
elif isinstance(cur, (dict, list)):
    print(json.dumps(cur, ensure_ascii=False))
else:
    print(str(cur))'
}

step "1.5/6 数据根配置（kb_root 与模型缓存共用一个数据根）"
T0=$SECONDS
ROOT_CONFIG_PATH=""
if ! root_call show; then
  _why="读取数据根配置失败：$(root_get error)$(printf '%s' "$ROOT_RAW" | tail -c 300)"
  fail "$_why"
  core_fail "数据根配置" "$_why" "$(( (SECONDS - T0) * 1000 ))"
elif [ "$(root_get ok)" != "true" ]; then
  _why="读取数据根配置失败：$(root_get error)"
  fail "$_why"
  core_fail "数据根配置" "$_why" "$(( (SECONDS - T0) * 1000 ))"
else
  # 注意：第一次 root show 在 export HF_HUB_CACHE 之前调用，来源不会被误报成 env。
  ROOT_CONFIG_PATH=$(root_get config_path)
  _root_warnings=$(root_get warnings)
  if [ -n "$_root_warnings" ] && [ "$_root_warnings" != "[]" ] && [ "$_root_warnings" != "null" ]; then
    warn "数据根配置提示：$_root_warnings"
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ -n "$DATA_ROOT" ]; then
      _plan_root="$DATA_ROOT"
    elif [ "$(root_get config_exists)" = "true" ]; then
      _plan_root=$(root_get data_root)
    else
      _plan_root=$(root_get recommended_data_root)
    fi
    info "dry-run：数据根将使用 $_plan_root（未写配置；config=$ROOT_CONFIG_PATH）"
    step_skip "数据根配置" core "dry-run：未写配置（计划 $_plan_root）"
  elif [ "$(root_get config_exists)" = "true" ]; then
    # 已有配置：一律复用，不重复询问、不静默覆盖。
    _active=$(root_get data_root)
    ok "复用已有数据根配置：$_active（$ROOT_CONFIG_PATH）"
    if [ -n "$DATA_ROOT" ]; then
      _want="$DATA_ROOT"; while [ "${_want%/}" != "$_want" ]; do _want="${_want%/}"; done
      while [ "${_want%\\}" != "$_want" ]; do _want="${_want%\\}"; done
      _have="$_active"; while [ "${_have%/}" != "$_have" ]; do _have="${_have%/}"; done
      while [ "${_have%\\}" != "$_have" ]; do _have="${_have%\\}"; done
      if [ "$_want" != "$_have" ]; then
        warn "--data-root 指定了 $DATA_ROOT，但已有配置是 $_active：复用已有配置、不静默覆盖。要改请运行 python kb_engine.py root set '{\"data_root\":\"...\"}'"
      fi
    fi
    step_ok "数据根配置" core "复用 $_active" "$(( (SECONDS - T0) * 1000 ))"
  else
    _target=""; _how=""
    if [ -n "$DATA_ROOT" ]; then
      _target="$DATA_ROOT"; _how="--data-root"
    elif [ "$UNATTENDED" -eq 0 ] && [ "$ASSUME_YES" -eq 0 ] && [ "$FROM_DSH" -eq 0 ] && [ -t 0 ] && [ -z "${CI:-}" ]; then
      _rec=$(root_get recommended_data_root)
      info "推荐数据根：$_rec"
      info "kb_root 将是 $_rec/kb；模型缓存将是 $_rec/models/huggingface/hub"
      info "直接回车接受推荐值，或输入一个绝对路径（以后可用 root set 修改）。"
      printf '  数据根路径: '
      _ans=""
      IFS= read -r _ans || true
      _ans=$(printf '%s' "$_ans" | sed 's/^[[:space:]]*//;s/[[:space:]]*$//')
      if [ -n "$_ans" ]; then _target="$_ans"; else _target="$_rec"; fi
      _how="交互选择"
    else
      _target=$(root_get recommended_data_root); _how="推荐默认（非交互）"
    fi
    info "初始化数据根：$_target（$_how）"
    ROOT_JSON=""   # 防止 init 失败时误读上一次 show 的 ok
    if ! root_call init "$_target" || [ "$(root_get ok)" != "true" ]; then
      _why="初始化数据根配置失败：$(root_get error)$(printf '%s' "$ROOT_RAW" | tail -c 300)"
      fail "$_why"
      core_fail "数据根配置" "$_why" "$(( (SECONDS - T0) * 1000 ))"
    else
      if [ "$(root_get created)" = "false" ]; then
        warn "写入时发现已有配置（未修改）：$(root_get data_root)；复用已有配置"
      else
        ok "已写入数据根配置：$(root_get data_root)（$(root_get config_path)）"
      fi
      # 重新 show 一次，以引擎最终解析出的 kb_root / hf_hub_cache 为准。
      if ! root_call show || [ "$(root_get ok)" != "true" ]; then
        warn "初始化后重新读取数据根状态失败：$(root_get error)$(printf '%s' "$ROOT_RAW" | tail -c 300)"
      fi
      step_ok "数据根配置" core "初始化 $(root_get data_root)" "$(( (SECONDS - T0) * 1000 ))"
    fi
  fi
fi

if [ -n "${ROOT_JSON:-}" ] && [ "$(root_get ok)" = "true" ] && [ -n "$(root_get data_root)" ]; then
  DATA_ROOT_ACTIVE=$(root_get data_root)
  KB_ROOT_ACTIVE=$(root_get kb_root)
  HF_CACHE_ACTIVE=$(root_get hf_hub_cache)
  KB_ROOT_SOURCE=$(root_get kb_root_source)
  HF_CACHE_SOURCE=$(root_get hf_hub_cache_source)
  HF_EXPLICIT=0
  if [ -n "${HF_HUB_CACHE:-}" ] || [ -n "${HUGGINGFACE_HUB_CACHE:-}" ] || [ -n "${HF_HOME:-}" ]; then HF_EXPLICIT=1; fi
  # 只在三个环境变量都没显式设置时导出 HF_HUB_CACHE：模型下载 / 校验 / 验收 / offline_setup
  # 的 Python 子进程（含 huggingface_hub.constants）都读到同一个缓存根。
  if [ "$HF_EXPLICIT" -eq 0 ] && [ -n "$HF_CACHE_ACTIVE" ]; then
    export HF_HUB_CACHE="$HF_CACHE_ACTIVE"
  fi
  info "数据根：$DATA_ROOT_ACTIVE（config=$ROOT_CONFIG_PATH）"
  info "kb_root：$KB_ROOT_ACTIVE（来源：$KB_ROOT_SOURCE）"
  if [ "$HF_EXPLICIT" -eq 1 ]; then
    info "模型缓存：$HF_CACHE_ACTIVE（来源：$HF_CACHE_SOURCE；沿用显式环境变量，不覆盖）"
  elif [ "$DRY_RUN" -eq 0 ]; then
    info "模型缓存：$HF_CACHE_ACTIVE（来源：$HF_CACHE_SOURCE；已为本安装进程 export HF_HUB_CACHE，子进程同步生效）"
  else
    info "模型缓存：$HF_CACHE_ACTIVE（来源：$HF_CACHE_SOURCE）"
  fi
fi

# ---------------------------------------------------------------- 2/6 venv + 依赖

resolve_venv_dir() {
  if [ -n "$VENV_DIR" ]; then printf '%s' "$VENV_DIR"; return; fi
  if [ -n "${KB_RAG_VENV:-}" ]; then printf '%s' "$KB_RAG_VENV"; return; fi
  if [ -x "$KB_HOME/venv/bin/python" ] || [ -x "$KB_HOME/venv/Scripts/python.exe" ]; then printf '%s' "$KB_HOME/venv"; return; fi
  printf '%s' "$KB_HOME/venv"
}

venv_python() {
  local dir="$1"
  if [ -x "$dir/bin/python" ]; then printf '%s' "$dir/bin/python"; return; fi
  if [ -x "$dir/Scripts/python.exe" ]; then printf '%s' "$dir/Scripts/python.exe"; return; fi
  printf ''
}

native_path() {
  # Git Bash 下 `command -v python` 给的是 /c/... 形式；python.txt 是给**宿主**（DSH 进程，
  # Windows 语义）读的解释器路径，必须转成 C:\... 并补 .exe（CreateProcess 才找得到）。
  # macOS / Linux 没有 cygpath，原样返回。
  local p="$1"
  if command -v cygpath >/dev/null 2>&1; then
    p=$(cygpath -w "$1" 2>/dev/null) || p="$1"
    case "$p" in
      *.*) : ;;
      *) if [ -f "$1.exe" ]; then p="$p.exe"; fi ;;
    esac
  fi
  printf '%s' "$p"
}

write_python_txt() {
  # 返回 0/1：调用方按真实结果记账（旧版忽略返回值，写失败也打 [OK]）。
  local exe
  exe=$(native_path "$1")
  mkdir -p "$KB_HOME" 2>/dev/null || return 1
  printf '%s\n' "$exe" > "$PYTHON_TXT" 2>/dev/null || return 1
  ok "已写 $PYTHON_TXT（插件侧按它解析解释器）：$exe"
  return 0
}

pip_step() {
  # pip_step <name> <spec...>：实时回显 + 落盘日志 + 退出码。返回 0/1。
  local name="$1"; shift
  local log="$LOG_DIR/pip-$name.log" rc
  local -a args=(-m pip install --disable-pip-version-check --no-input --timeout 60 --retries 4 --progress-bar off --no-compile "$@")
  [ -n "$MIRROR" ] && args+=(-i "$MIRROR")
  if [ "$DRY_RUN" -eq 1 ]; then
    info "[dry-run] $PY_BIN ${args[*]}"
    return 0
  fi
  mkdir -p "$LOG_DIR"
  info "$PY_BIN ${args[*]}"
  {
    printf '# %s %s\n' "$PY_BIN" "${args[*]}"
    "$PY_BIN" "${args[@]}" 2>&1
  } | tee "$log"
  rc=${PIPESTATUS[0]}
  [ "$rc" -eq 0 ] || warn "pip $name 退出码 $rc（日志 $log）"
  return "$rc"
}

dep_state() {
  # 逐模块 importlib.find_spec（不 import，避免 torch 拖慢）；输出 "mod=ok|miss:..." 每行一条。
  "$PY_BIN" - <<'PY' 2>/dev/null
import importlib.util as u
for m in ("fitz", "numpy", "faiss", "sentence_transformers", "PIL", "torch", "mcp"):
    print(m + "=" + ("ok" if u.find_spec(m) else "miss"))
PY
}

step "2/6 独立环境与 Python 依赖（PyMuPDF / numpy / faiss / sentence-transformers / mcp）"
T0=$SECONDS
PY_BIN="$BASE_PY"
VENV_FAILED=0
if [ "$NO_VENV" -eq 1 ]; then
  warn "--no-venv：依赖装进基础解释器（$BASE_PY）—— 旧行为，可能影响该解释器里的其它项目"
elif [ "$DRY_RUN" -eq 1 ]; then
  vdir=$(resolve_venv_dir)
  info "dry-run：将建/复用 venv $vdir 并在其中装依赖"
  step_skip "独立环境（venv）" core "dry-run：未创建（计划见上一行）"
  vpy=$(venv_python "$vdir")
  if [ -n "$vpy" ] && python_ok "$vpy"; then PY_BIN="$vpy"; info "dry-run：venv 已存在，按其解释器体检：$vpy"; fi
else
  vdir=$(resolve_venv_dir)
  vpy=$(venv_python "$vdir")
  if [ -z "$vpy" ]; then
    mkdir -p "$(dirname "$vdir")"
    info "创建 venv：$vdir"
    venv_err=""
    for attempt in 1 2; do
      # CORE 档：失败重试一次（磁盘抖动 / 并发锁是一次性故障）
      if "$BASE_PY" -m venv "$vdir" 2>&1 | tail -5; then venv_err=""; break; fi
      venv_err="venv 创建命令返回非 0"
      if [ "$attempt" -lt 2 ]; then warn "创建 venv 失败，重试一次"; sleep 1; fi
    done
    vpy=$(venv_python "$vdir")
    if [ -n "$venv_err" ] || [ -z "$vpy" ]; then
      fail "创建 venv 失败：$vdir（换目录重试：--venv-dir <dir>）"
      core_fail "独立环境（venv）" "创建 venv 失败：$vdir" "$(( (SECONDS - T0) * 1000 ))"
      VENV_FAILED=1
      PY_BIN=""   # 后续需要解释器的步骤会被跳过
    else
      ok "已创建 venv $vdir"
      PY_BIN="$vpy"
    fi
  else
    ok "复用已有 venv $vdir"
    PY_BIN="$vpy"
  fi
  if [ "$VENV_FAILED" -eq 0 ]; then
    step_ok "独立环境（venv）" core "$vdir" "$(( (SECONDS - T0) * 1000 ))"
  else
    step_skip "写 python.txt" core "venv 没建起来：不写指向它的 python.txt"
  fi
fi

if [ "$SKIP_PIP" -eq 1 ]; then
  warn "--skip-pip：跳过依赖安装（依赖没装时检索会失败）"
  step_skip "Python 依赖" core "按 --skip-pip 跳过（用户显式要求；检索会失败）"
elif [ -z "${PY_BIN:-}" ]; then
  step_skip "Python 依赖" core "没有可用解释器（venv 失败）"
else
  dep_failed=0
  T0=$SECONDS
  if [ "$DRY_RUN" -eq 0 ]; then
    if [ -n "$REQUIREMENTS" ] && [ -f "$REQUIREMENTS" ]; then
      info "依赖清单：$REQUIREMENTS（不要用 mcp-server/requirements.txt：那里只有 mcp）"
      if ! pip_step requirements -r "$REQUIREMENTS"; then
        warn "换清华源重试一次"
        MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"
        pip_step requirements-cn -r "$REQUIREMENTS" || dep_failed=1
      fi
    else
      warn "没有 requirements.txt，用内置包列表"
      for pair in "numpy:numpy>=1.24" "pdf+faiss:PyMuPDF>=1.24,faiss-cpu>=1.8" "embed:sentence-transformers>=3.0" "figures:Pillow>=10" "mcp:mcp>=1.2.0,<2"; do
        name="${pair%%:*}"; spec="${pair#*:}"
        oldifs=$IFS; IFS=','
        for one in $spec; do pip_step "$name" "$one" || dep_failed=1; done
        IFS=$oldifs
      done
    fi
    # 可选：kb-paper 论文流水线依赖（PyYAML + python-docx）。与核心依赖分开算账：
    # 失败只警告（|| true），不影响"依赖齐全"的结论 —— 检索侧装成功就算成功。
    if [ "$WITH_PAPER" -eq 1 ]; then pip_step paper-deps "PyYAML>=6.0" "python-docx>=1.1" || true; fi
    state=$(dep_state)
    missing=$(printf '%s\n' "$state" | grep -v '=ok$' | cut -d= -f1 | tr '\n' ' ')
    if [ -z "${missing// /}" ]; then
      ok "依赖齐全（$PY_BIN）：fitz / numpy / faiss / sentence_transformers / torch / PIL / mcp"
    else
      warn "复检缺失：$missing→ 逐项补装"
      for mod in $missing; do
        case "$mod" in
          fitz) specs=("PyMuPDF>=1.24") ;;
          faiss) specs=("faiss-cpu>=1.8") ;;
          sentence_transformers) specs=("sentence-transformers>=3.0") ;;
          PIL) specs=("Pillow>=10") ;;
          torch) specs=("torch") ;;
          numpy) specs=("numpy>=1.24") ;;
          mcp) specs=("mcp>=1.2.0,<2") ;;
          *) specs=() ;;
        esac
        [ ${#specs[@]} -gt 0 ] && { pip_step "remedy-$mod" "${specs[@]}" || dep_failed=1; }
      done
      state=$(dep_state)
      missing=$(printf '%s\n' "$state" | grep -v '=ok$' | cut -d= -f1 | tr '\n' ' ')
      if [ -z "${missing// /}" ]; then ok "补装后依赖齐全"; else fail "依赖仍缺：$missing"; dep_failed=1; fi
    fi
    if [ "$dep_failed" -ne 0 ]; then
      fail "依赖安装未完成（日志在 $LOG_DIR）"
      info "手工修：$PY_BIN -m pip install -r ${REQUIREMENTS:-<包列表>}"
      info "换镜像：./scripts/install.sh --mirror https://pypi.tuna.tsinghua.edu.cn/simple"
      core_fail "Python 依赖" "pip / 复检未通过（日志 $LOG_DIR）" "$(( (SECONDS - T0) * 1000 ))"
    else
      step_ok "Python 依赖" core "fitz / numpy / faiss / sentence_transformers / mcp 全部可导入" "$(( (SECONDS - T0) * 1000 ))"
    fi
  else
    step_skip "Python 依赖" core "dry-run：未执行 pip"
  fi
fi

# ---------------------------------------------------------------- 3/6 引擎冒烟（可选，带超时）

# 可选步骤不许无限等待：有 GNU timeout 就用它兜住（macOS 需要 coreutils 的 gtimeout，
# 都没有时退化成"直接跑 + 如实说明没有超时保护"）。
run_with_timeout() { # run_with_timeout <seconds> <cmd...>
  local secs="$1"; shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$secs" "$@"
    return $?
  fi
  if command -v gtimeout >/dev/null 2>&1; then
    gtimeout "$secs" "$@"
    return $?
  fi
  info "（本机没有 timeout / gtimeout：这一步没有超时保护，只能靠命令自己退出）"
  "$@"
  return $?
}

step "3/6 引擎冒烟测试 (kb_engine.py stats)"
T0=$SECONDS
SMOKE_TIMEOUT="${KB_INSTALL_TIMEOUT:-240}"
if [ "$DRY_RUN" -eq 1 ]; then
  warn "dry-run：跳过"
  step_skip "引擎冒烟" optional "dry-run：未执行"
elif [ -z "${PY_BIN:-}" ]; then
  step_skip "引擎冒烟" optional "没有可用解释器"
else
  SMOKE_BASE="$KB_HOME/tmp"
  if mkdir -p "$SMOKE_BASE" 2>/dev/null; then SMOKE_TMP=$(mktemp -d "$SMOKE_BASE/kbrag-smoke.XXXXXX" 2>/dev/null || mktemp -d); else SMOKE_TMP=$(mktemp -d); fi
  out=$(printf '{"kb_root":"%s"}' "$SMOKE_TMP/kb" | run_with_timeout "$SMOKE_TIMEOUT" "$PY_BIN" "$ENGINE" stats 2>&1)
  smoke_rc=$?
  if [ "$smoke_rc" -eq 124 ]; then
    warn "引擎冒烟超时（${SMOKE_TIMEOUT}s）"
    step_skip "引擎冒烟" optional "引擎自检超过 ${SMOKE_TIMEOUT}s 未返回" "$(( (SECONDS - T0) * 1000 ))"
  else
    case "$out" in
      *'"ok": true'*|*'"ok":true'*)
        # 不能用 python 二次 json.load 整个 stdout：引擎会往 stdout 混一行
        # "[kb-rag] 知识库已创建…"，整段就不是合法 JSON（旧写法在这里会静默拿到空版本号）。
        eng_ver=$(printf '%s' "$out" | grep -o '"engine"[[:space:]]*:[[:space:]]*"[^"]*"' | head -1 | sed 's/.*"\([^"]*\)"$/\1/')
        [ -n "${eng_ver:-}" ] || eng_ver="?"
        ok "engine v${eng_ver} 自检通过"
        step_ok "引擎冒烟" optional "engine v${eng_ver}" "$(( (SECONDS - T0) * 1000 ))" ;;
      *)
        fail "$out"
        # 可选档：引擎起不来不阻塞安装（依赖 / 插件已经装好），记录 + 继续
        step_skip "引擎冒烟" optional "引擎自检失败（exit $smoke_rc）" "$(( (SECONDS - T0) * 1000 ))" ;;
    esac
  fi
  rm -rf "$SMOKE_TMP"
fi

# ---------------------------------------------------------------- 4/6 node / pnpm（可选）

step "4/6 检查 Node.js / pnpm"
T0=$SECONDS
if [ "$SKIP_NODE" -eq 1 ]; then
  warn "--skip-node：跳过"
  step_skip "Node/pnpm 检查" optional "按 --skip-node 跳过"
elif ! command -v node >/dev/null 2>&1; then
  warn "Node.js 未找到（dsh 插件安装步骤需要；可 --skip-node 跳过本步）"
  step_skip "Node/pnpm 检查" optional "Node.js 未找到（dsh 插件安装需要 pnpm）"
elif command -v pnpm >/dev/null 2>&1; then
  ok "node $(node --version)"
  ok "pnpm $(pnpm --version)"
  step_ok "Node/pnpm 检查" optional "node $(node --version) · pnpm $(pnpm --version)" "$(( (SECONDS - T0) * 1000 ))"
else
  ok "node $(node --version)"
  warn "pnpm 未找到（DSH 官方插件流程需要 pnpm）"
  if [ "$DRY_RUN" -eq 1 ]; then
    warn "dry-run：将执行 npm install -g pnpm"
    step_skip "pnpm" optional "dry-run：未执行 npm install -g pnpm"
  elif [ "$ASSUME_YES" -eq 1 ] && command -v npm >/dev/null 2>&1; then
    pnpm_timeout="${KB_INSTALL_TIMEOUT:-600}"
    if run_with_timeout "$pnpm_timeout" npm install -g pnpm && command -v pnpm >/dev/null 2>&1; then
      ok "pnpm $(pnpm --version) 已安装"
      step_ok "pnpm" optional "npm install -g pnpm 成功" "$(( (SECONDS - T0) * 1000 ))"
    else
      warn "npm 全局安装失败，尝试 corepack 启用…"
      corepack enable pnpm 2>/dev/null || true
      if command -v pnpm >/dev/null 2>&1; then
        ok "pnpm 已经 corepack 启用"
        step_ok "pnpm" optional "corepack enable pnpm 成功"
      else
        warn "pnpm 安装失败，请手动：npm install -g pnpm（或 corepack enable pnpm）"
        step_skip "pnpm" optional "pnpm 安装失败（手动：npm install -g pnpm）" "$(( (SECONDS - T0) * 1000 ))"
      fi
    fi
  elif ! command -v npm >/dev/null 2>&1; then
    warn "npm 未找到，无法自动装 pnpm；请手动：npm install -g pnpm"
    step_skip "pnpm" optional "npm 未找到，无法自动装 pnpm（手动：npm install -g pnpm）"
  else
    printf '  现在自动安装 pnpm？[y/N] '
    read -r ans
    case "$ans" in
      y|Y|yes|YES)
        if npm install -g pnpm && command -v pnpm >/dev/null 2>&1; then
          ok "pnpm $(pnpm --version) 已安装"
          step_ok "pnpm" optional "npm install -g pnpm 成功"
        else
          warn "pnpm 安装失败，请手动：npm install -g pnpm"
          step_skip "pnpm" optional "pnpm 安装失败（手动：npm install -g pnpm）"
        fi ;;
      *) warn "跳过（可稍后手动：npm install -g pnpm）"
         step_skip "pnpm" optional "未安装 pnpm（可稍后手动：npm install -g pnpm）" ;;
    esac
  fi
fi

# ---------------------------------------------------------------- 5/6 dsh plugin add（CORE）

resolve_dsh_cli() {
  if command -v dsh >/dev/null 2>&1; then printf '%s' "dsh"; return; fi
  local cand
  for cand in "$DSH_HOME_DIR/dsh-runtimes/dsh-primary-runtime/bin/dsh" \
              "$DSH_HOME_DIR/dsh-runtimes"/*/bin/dsh; do
    [ -x "$cand" ] && { printf '%s' "$cand"; return; }
  done
  printf ''
}

step "5/6 安装并激活 DSH 插件 (dsh plugin add)"
T0=$SECONDS
DSH_BIN=$(resolve_dsh_cli)
if [ -z "$DSH_BIN" ]; then
  warn "dsh CLI 未找到（PATH 与 DSH 运行时都没有）—— 插件市场路线：装 dsh-plugin-registry 后在设置面板一键安装"
else
  info "dsh：$DSH_BIN"
fi
# profile 自动检测：未指定时扫 $DSH_HOME/profiles —— 唯一即用；多个时交互选择（非交互必须显式指定）；
# 一个都没有则用 web（DSH 首次使用会自动创建）。`dsh plugin` 的 --profile 是必填项。
# 只有"真要装插件"时才解析 profile：--skip-dsh 时多 profile + 非交互不该把整个安装拦下来。
PROFILE_BLOCKED=""
if [ "$SKIP_DSH" -eq 0 ] && [ -z "$PROFILE" ] && [ -n "$DSH_BIN" ]; then
  PROFILES_DIR="$DSH_HOME_DIR/profiles"
  CANDIDATES=""
  if [ -d "$PROFILES_DIR" ]; then
    CANDIDATES=$(cd "$PROFILES_DIR" 2>/dev/null && for d in */; do
      d="${d%/}"
      { [ -f "$d/cordis.yml" ] || [ -f "$d/package.json" ]; } && echo "$d"
    done)
  fi
  CAND_N=$(printf '%s' "$CANDIDATES" | grep -c . || true)
  if [ "$CAND_N" -eq 1 ]; then
    PROFILE=$(printf '%s' "$CANDIDATES" | head -1)
    ok "profile 自动检测: $PROFILE（$PROFILES_DIR 下唯一）"
  elif [ "$CAND_N" -gt 1 ]; then
    if [ "$ASSUME_YES" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
      warn "检测到多个 profile: $(printf '%s' "$CANDIDATES" | tr '\n' ' ')"
      printf '  用哪个？输入名称后回车: '
      read -r ANS
      if [ -n "$ANS" ] && printf '%s\n' "$CANDIDATES" | grep -Fqx -- "$ANS"; then
        PROFILE="$ANS"
      else
        PROFILE_BLOCKED="未选择有效 profile（dsh plugin 的 --profile 为必填项）"
      fi
    elif [ "$DRY_RUN" -eq 1 ]; then
      PROFILE=$(printf '%s' "$CANDIDATES" | head -1)
      warn "dry-run：检测到多个 profile（$(printf '%s' "$CANDIDATES" | tr '\n' ' ')），演练暂用 $PROFILE；实际安装请带 --profile <名称>"
    else
      PROFILE_BLOCKED="多个 profile（$(printf '%s' "$CANDIDATES" | tr '\n' ' ')）无法自动选择：请带 --profile <名称>"
    fi
  else
    PROFILE="web"
    warn "未检测到已有 profile，使用默认 web（DSH 首次使用会自动创建该 profile）"
  fi
fi

if [ -n "$PROFILE_BLOCKED" ]; then
  fail "$PROFILE_BLOCKED"
  core_fail "DSH 插件安装" "$PROFILE_BLOCKED"
elif [ "$SKIP_DSH" -eq 1 ]; then
  warn "--skip-dsh：跳过"
  step_skip "DSH 插件安装" core "按 --skip-dsh 跳过（用户显式要求）"
elif [ "$PROFILE" = "desktop" ]; then
  # DSH 桌面的 desktop profile 由 Electron 应用独占管理，外部 dsh CLI 会报
  # "managed exclusively by the Electron application"；插件必须从面板安装。
  warn "DSH 桌面插件需在应用内安装（desktop profile 不允许外部 CLI 修改）"
  info "请等安装器验收完成，再到设置 → 插件中安装并启用对应版本的 dsh-kb-rag，随后重启 DSH。"
  step_skip "DSH 插件安装" core "desktop profile 由 DSH 桌面独占管理，需在 设置 → 插件 → 添加插件 中安装"
elif [ -z "$DSH_BIN" ]; then
  warn "跳过插件安装（无 dsh CLI）"
  step_skip "DSH 插件安装" core "未找到 dsh CLI（PATH 与 DSH 运行时都没有）"
else
  info "$DSH_BIN plugin --profile $PROFILE add dsh-kb-rag"
  if [ "$DRY_RUN" -eq 1 ]; then
    warn "dry-run：未执行"
    step_skip "DSH 插件安装" core "dry-run：未执行"
  elif "$DSH_BIN" plugin --profile "$PROFILE" add dsh-kb-rag; then
    ok "插件已安装并自动激活（dsh.bundle 声明）"
    step_ok "DSH 插件安装" core "profile $PROFILE" "$(( (SECONDS - T0) * 1000 ))"
  elif warn "插件安装失败，重试一次…" && "$DSH_BIN" plugin --profile "$PROFILE" add dsh-kb-rag; then
    ok "插件已安装并自动激活（第二次尝试成功）"
    step_ok "DSH 插件安装" core "profile $PROFILE · 第二次尝试成功" "$(( (SECONDS - T0) * 1000 ))"
  else
    fail "dsh 插件安装失败 —— 请检查上方输出（网络 / pnpm / profile 名）"
    core_fail "DSH 插件安装" "dsh plugin add 两次都失败（profile $PROFILE）" "$(( (SECONDS - T0) * 1000 ))"
  fi
fi

# ---------------------------------------------------------------- 5.5/6 会话级技能
step "5.5/6 安装会话级技能（<DSH_HOME>/skills）"
# 插件只提供工具，"什么时候该用哪个工具"写在技能里；旧版安装器一字不提 skills，
# 新用户 catalog 里没有条目 → 下载协议/引用契约永远不会被读到。
#
# 记账口径（发布前评审 P2-2/P2-3）：技能是可选档 —— 写失败不阻断（step_fail 不置 FATAL），
# 但也不许报成功：计数以 cp 的真实退出码为准，失败进 failed[]；成功/跳过同样进 steps[]。
SKILL_SRC="$REPO_DIR/skills"
[ -d "$SKILL_SRC" ] || SKILL_SRC="$REPO_DIR/docs/skills"
SKILL_DST="$DSH_HOME_DIR/skills"
if [ "$FROM_DSH" -eq 1 ]; then
  step_skip "会话级技能" optional "由已加载的插件提供"
elif [ ! -d "$SKILL_SRC" ]; then
  _why="包内缺 skills/ 目录（$SKILL_SRC）—— 跳过技能安装；用最新版重装可修复"
  warn "$_why"
  step_skip "会话级技能" optional "$_why"
elif [ "$DRY_RUN" -eq 1 ]; then
  _n=$(ls -1 "$SKILL_SRC"/*.md 2>/dev/null | wc -l | tr -d ' ')
  _nd=$(find "$SKILL_SRC" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | wc -l | tr -d ' ')
  _n=$((_n + _nd))
  info "dry-run：将把 $_n 份技能写入 $SKILL_DST（$_nd 个目录）"
  step_skip "会话级技能" optional "dry-run：未写（会写 $_n 份到 $SKILL_DST）"
else
  T_SKILL=$SECONDS
  _added=0; _same=0; _kept=0; _failed=0; _errs=""
  if ! mkdir -p "$SKILL_DST" 2>/dev/null; then
    _errs="建不了 $SKILL_DST（同名文件 / 无权限）"
  fi
  for _f in "$SKILL_SRC"/*.md; do
    [ -e "$_f" ] || continue
    _dst="$SKILL_DST/$(basename "$_f")"
    if [ -n "$_errs" ]; then _failed=$((_failed+1)); continue; fi
    if [ -d "$_dst" ]; then
      _failed=$((_failed+1)); _errs="${_errs:+$_errs；}$(basename "$_f")（目标是同名目录）"; continue
    fi
    if [ -f "$_dst" ]; then
      if cmp -s "$_f" "$_dst"; then _same=$((_same+1)); continue; fi
      if [ "$FORCE_SKILLS" != "1" ]; then
        _kept=$((_kept+1)); info "保留本地已改动的 $(basename "$_f")（要覆盖加 --force-skills / FORCE_SKILLS=1）"; continue
      fi
    fi
    if cp -f "$_f" "$_dst" 2>/dev/null; then
      _added=$((_added+1))
    else
      _failed=$((_failed+1)); _errs="${_errs:+$_errs；}$(basename "$_f")"
    fi
  done
  # 目录型 skill（多文件、带 scripts/ 与 references/）：整棵树复制，逐文件比对/保留。
  for _d in "$SKILL_SRC"/*/; do
    [ -f "${_d}SKILL.md" ] || continue
    _d="${_d%/}"
    _base=$(basename "$_d")
    while IFS= read -r _sf; do
      [ -n "$_errs" ] && { _failed=$((_failed+1)); continue; }
      _rel="${_sf#$_d/}"
      _dst="$SKILL_DST/$_base/$_rel"
      if [ -f "$_dst" ]; then
        if cmp -s "$_sf" "$_dst"; then _same=$((_same+1)); continue; fi
        if [ "$FORCE_SKILLS" != "1" ]; then
          _kept=$((_kept+1)); continue
        fi
      fi
      mkdir -p "$(dirname "$_dst")" 2>/dev/null || { _failed=$((_failed+1)); _errs="${_errs:+$_errs；}$_base/$_rel（建目录失败）"; continue; }
      if cp -f "$_sf" "$_dst" 2>/dev/null; then
        _added=$((_added+1))
      else
        _failed=$((_failed+1)); _errs="${_errs:+$_errs；}$_base/$_rel"
      fi
    done < <(find "$_d" -type f ! -path '*/__pycache__/*' ! -name '*.pyc' ! -name '*.lock')
  done
  _ms=$(( (SECONDS - T_SKILL) * 1000 ))
  _detail="$_added 新增 · $_same 已最新 · $_kept 保留 · $_failed 失败"
  if [ "$_failed" -gt 0 ]; then
    fail "技能就位：$_detail"
    fail "技能写入失败（技能是可选档：不阻断安装，但装上后模型读不到技能）：$_errs"
    info "修法：修好 $SKILL_DST 的权限/同名文件后重跑安装器（已就位的会按「已最新」跳过）"
    step_fail "会话级技能" optional "$_detail（$_errs）" "$_ms"
  else
    ok "技能就位：$_detail"
    info "目录：$SKILL_DST（重启 DSH 后新会话生效）"
    step_ok "会话级技能" optional "$_detail" "$_ms"
  fi
fi

# ---------------------------------------------------------------- 6/6 模型（MUST，绝不许跳）

hf_reachable() {
  # 3 秒探针：用当前解释器做 TCP connect（curl 未必装；python 一定有）
  "$PY_BIN" - <<'PY' >/dev/null 2>&1
import socket
s = socket.socket()
s.settimeout(3)
try:
    s.connect(("huggingface.co", 443))
except Exception:
    raise SystemExit(1)
finally:
    s.close()
raise SystemExit(0)
PY
}

step "6/6 嵌入 / 精排模型"
T0=$SECONDS
if [ "$FATAL" -ne 0 ]; then
  finish_and_exit 1
elif [ "$DRY_RUN" -eq 0 ] && [ -n "$PY_BIN" ] && "$PY_BIN" -B "$SCRIPT_DIR/lib/verify_install.py" --cache; then
  ok "模型已在本机缓存，无需下载"
  MODELS_READY=1
  step_ok "模型准备" must "已缓存" "$(( (SECONDS - T0) * 1000 ))"
elif [ "$DRY_RUN" -eq 1 ]; then
  warn "dry-run：跳过模型下载"
  step_skip "模型准备" must "dry-run：未执行下载（dry-run 的 models_ready 不计入退出码）"
elif [ "$NO_MODELS" -eq 1 ]; then
  warn "--no-models：跳过预下载，首次入库前请运行 /kb setup 完成安装"
  step_skip "模型准备" must "按 --no-models 跳过（仅交互模式允许；无人值守不允许）"
elif [ -z "${PY_BIN:-}" ]; then
  MODEL_ERROR="没有可用解释器，无法下载模型"
  fail "$MODEL_ERROR"
  step_fail "模型准备" must "$MODEL_ERROR"
  FATAL=1
  finish_and_exit 1
else
  # 直连 → 镜像 → 直连重试（MUST 档：任何一次成功即可；全失败必须 exit 1）
  MIRROR_MODE="auto"
  case "${KB_HF_MIRROR_FIRST:-}" in
    1|true|yes|TRUE|YES) MIRROR_MODE="cn"; info "KB_HF_MIRROR_FIRST 已开启：直接走镜像" ;;
    *) if [ -n "${HF_ENDPOINT:-}" ]; then MIRROR_MODE="cn"; info "已设 HF_ENDPOINT=$HF_ENDPOINT：按镜像通道下载"
       elif hf_reachable; then MIRROR_MODE="auto"; info "huggingface.co 可达（3s 探针）：直连优先，失败自动转镜像"
       else MIRROR_MODE="cn"; warn "huggingface.co 在 3s 内不可达：直接走镜像，不再撞直连超时"; fi ;;
  esac
  # roles 必须显式给 embed + rerank：引擎默认只下 embed，漏写会出现"以为下完了、deep 检索还要再下 1.1GB"
  ATTEMPT_LIST="$MIRROR_MODE cn auto"
  MODELS_OK=0
  LAST_MODE=""
  for mode in $ATTEMPT_LIST; do
    [ "$mode" = "$LAST_MODE" ] && continue
    LAST_MODE="$mode"
    MODELS_ATTEMPTS="${MODELS_ATTEMPTS:+$MODELS_ATTEMPTS,}$mode"
    info "模型通道 $mode"
    payload=$("$PY_BIN" -c 'import json,sys;print(json.dumps({"kb_root":sys.argv[1],"roles":["embed","rerank"],"mirror":sys.argv[2]}))' "$KB_HOME/setup-kb" "$mode") || finish_and_exit 1
    mkdir -p "$LOG_DIR"
    if "$PY_BIN" "$ENGINE" models_download "$payload" 2>&1 | tee "$LOG_DIR/models-download-$mode.log"; then
      MODELS_OK=1
      break
    fi
    MODEL_ERROR="通道 $mode 下载失败（日志 $LOG_DIR/models-download-$mode.log）"
    warn "$MODEL_ERROR"
  done
  if [ "$MODELS_OK" -eq 1 ]; then
    ok "模型已就绪（embed $EMBED_MODEL · rerank $RERANK_MODEL）"
    MODELS_READY=1; MODEL_ERROR=""
    step_ok "模型准备" must "通道 $MODELS_ATTEMPTS" "$(( (SECONDS - T0) * 1000 ))"
  else
    fail "模型未就绪：$MODEL_ERROR"
    info "受限网络：export KB_HF_MIRROR_FIRST=1 或 HF_ENDPOINT=https://hf-mirror.com 后重跑"
    info "模型是 MUST 档：不许跳过 —— 装不成就 exit 1（否则用户以为能用、首次检索才炸）"
    step_fail "模型准备" must "$MODEL_ERROR" "$(( (SECONDS - T0) * 1000 ))"
    FATAL=1
  fi
fi

if [ "$FATAL" -ne 0 ]; then finish_and_exit 1; fi
if [ "$DRY_RUN" -eq 1 ]; then
  info "演练结束，未做任何变更"
  finish_and_exit 0
fi
if [ "$MODELS_READY" -eq 1 ]; then
  step "验收 PDF 入库、向量检索和重排"
  T0=$SECONDS
  if ! "$PY_BIN" -B "$SCRIPT_DIR/lib/verify_install.py"; then
    MODELS_READY=0
    MODEL_ERROR="临时 PDF 离线检索验收失败"
    step_fail "离线检索验收" core "$MODEL_ERROR"
    finish_and_exit 1
  fi
  step_ok "离线检索验收" core "PDF / 向量 / 混合检索 / 重排" "$(( (SECONDS - T0) * 1000 ))"
elif [ "$UNATTENDED" -eq 1 ]; then
  finish_and_exit 1
fi
if write_python_txt "$PY_BIN"; then
  step_ok "写 python.txt" core "$PYTHON_TXT"
else
  step_fail "写 python.txt" core "写不了 $PYTHON_TXT"
  finish_and_exit 1
fi
if [ "$MODELS_READY" -eq 0 ]; then
  warn "已跳过模型和验收。首次入库前请运行 /kb setup 完成安装。"
else
  state=restart
  if [ "$FROM_DSH" -eq 1 ]; then state=verified; fi
  finished_ms=$("$PY_BIN" -c 'import time;print(time.time_ns()//1000000)') || finish_and_exit 1
  write_setup_state "$state" "$finished_ms" || finish_and_exit 1
  ok "安装完成，临时 PDF 入库、混合检索和重排均已通过"
  if [ "$FROM_DSH" -eq 1 ]; then
    printf "KB_RAG_SETUP_OK\n"
  else
    info "请确认插件已安装并启用。完全退出并重开 DSH，在新会话输入 /kb status 确认已加载 $EXPECT_TOOLS 个 kb_* 工具后再入库。"
  fi
fi
finish_and_exit "$FATAL"
