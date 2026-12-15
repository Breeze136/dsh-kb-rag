---
name: kb-onboarding-only-dsh
description: 只有 DSH、没有现成 Python 环境的机器上把 kb-rag 跑起来：解释器解析顺序、专用 venv、python.txt、模型下载（1.15 GiB，镜像优先）、/kb status 验收；含"别装进 DSH 运行时"的原因
whenToUse: 新机器第一次装 kb-rag；`kb_rag` 报缺 Python 依赖；模型没下载导致首问卡几分钟；怀疑插件用错了 python 解释器
role: tool-use
enabled: true
hosts: none
dsh: true
---

# 从零到能用：只有 DSH 的机器

目标不是"装上"，而是**`/kb status` 全绿 + 一次真实检索不报错**。

## 1. 判定现状（30 秒）

```bash
# 会话里
/kb status

# 命令行侧（<DSH_HOME> 默认 ~/.dsh）
cat "$HOME/.dsh/kb-rag/python.txt" 2>/dev/null          # 插件实际用的解释器
ls -d "$HOME/.dsh/kb-rag/venv" 2>/dev/null              # 专用环境在不在
```

`/kb status` 里看三样：**工具注册数满格**（分母 = 本机可用工具）、`models` 的 embed/rerank 都 `ready`、
库路径指向**当前工作区**的 `.kb`。任何一项不对，往下走对应的那一步。

## 2. 解释器：按固定顺序找，别猜

插件与安装器用的是**同一套**解析（契约 §3）：

1. `KB_PYTHON`（显式指定，优先级最高）
2. `<DSH_HOME>/kb-rag/python.txt` 的首行（安装器写这里）
3. `<DSH_HOME>/kb-rag/venv/Scripts/python.exe`（POSIX: `bin/python`）
4. PATH 上的 `python` / `py -3` / `python3`
5. DSH 桌面运行时自带解释器（三处探测：
   `%LOCALAPPDATA%\Programs\DSH Desktop\resources\runtime\primary-runtime\dependencies\python\python.exe`、
   `<DSH 安装目录>\resources\runtime\...`、`<DSH_HOME>\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe`）

读文件失败/目录不存在一律**静默降级**到下一项 —— 所以"它到底用了哪个"只能看 `python.txt` 或 `/kb status` 的信封。

## 3. 建专用 venv（装依赖）

```bash
DSH_HOME_DIR="${DSH_HOME:-$HOME/.dsh}"
BASE="<第 2 步找到的 python>"
VENV="$DSH_HOME_DIR/kb-rag/venv"
"$BASE" -m venv "$VENV"
PY="$VENV/Scripts/python.exe"          # POSIX: $VENV/bin/python
"$PY" -m pip install --disable-pip-version-check PyMuPDF numpy faiss-cpu sentence-transformers
# 慢就换源： -i https://pypi.tuna.tsinghua.edu.cn/simple
printf '%s\n' "$PY" > "$DSH_HOME_DIR/kb-rag/python.txt"      # 让插件下次直接用
```

- **不要**装进 DSH 自带运行时：会跟 Office 技能抢 `numpy` 版本（实测踩过）。
- 依赖缺失时插件的错误信封会给出四条修法（装依赖 / `KB_AUTO_PIP=1` / 一键安装器 / 只-DSH 的 venv 路径）——
  按信封里写的那个**解释器**装，不要另找一个 python 装上然后纳闷为什么没生效。

### 3b. CPU 还是 GPU：看 `python.txt` 指向的**那个**解释器

插件跑在 `python.txt`（第 3 步写进去的）那个 venv 里，**不是你 bash 里的 python**。
两边 torch 可以完全不同 —— 实测：插件侧 `torch 2.15.0+cpu`（`kb_stats` 报 `嵌入=cpu`），
bash 里那个系统 Python 装的是 `2.14.1+cu130` + 一块可用的 CUDA 显卡（引擎直调时 `embed_device: cuda:0`）。

```bash
PY="$(head -1 "$DSH_HOME/kb-rag/python.txt")"
"$PY" -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

`kb_stats` 的「计算设备」行是权威判据：`嵌入=cuda:0` 才是真在用 GPU；
出现 `CUDA 不可用（torch …）→ 装 CUDA 版 torch 可加速` 说明该 venv 里是 CPU 版。

> **先掂量体积**：cu13x 轮子约 2.5–3 GB，日常检索 / 小库入库不装也完全够用（用户实测选择不装）。
> 只有批量入库、深挖、批量重排才值得。

```bash
"$PY" -m pip install --force-reinstall torch --index-url https://download.pytorch.org/whl/cu130
# 装完重启 DSH，再 kb_stats → 计算设备应变成 嵌入=cuda:0
```

代价参考：CPU 版首次冷启动嵌入约 11 s，热路径 0.6 s 级；只有**批量入库 / 深挖**才明显吃 GPU。
不装也能跑 —— 别把"CPU"当故障。

## 4. 模型（首次会卡几分钟，先下好）

```bash
ENGINE="$DSH_HOME_DIR/profiles/<profile>/node_modules/dsh-kb-rag/kb_engine.py"
KB="$DSH_HOME_DIR/kb-rag/setup-kb"

export HF_ENDPOINT="https://hf-mirror.com"      # 直连 huggingface.co 不通时
export KB_HF_MIRROR_FIRST=1

"$PY" "$ENGINE" models_download '{"roles":["embed","rerank"],"kb_root":"<KB>","mirror":"auto"}'
"$PY" "$ENGINE" models '{"kb_root":"<KB>"}'      # embed/rerank 都 ready 才算完成
```

实测体量：embed `bge-small-zh-v1.5` 96.4 MB + rerank `bge-reranker-base` 1.13 GB ≈ **1.15 GiB**，
全新 `HF_HOME` 下两角色合计 **107.7 s**（镜像）。下完可离线复用；中断重跑会续传（`blobs/*.incomplete`）。

## 5. 插件装到哪个 profile

```bash
# 普通 profile（web/tui/自定义）
dsh plugin --profile <profile> add dsh-kb-rag@<显式版本>
dsh plugin --profile <profile> why dsh-kb-rag        # 版本要对，别只看退出码

# desktop profile：不接受 plugin add（归 Electron 管）
# → 用文件级替换 + 备份，见 docs/skills/kb-release.md §7
```

pnpm 11 的 `minimumReleaseAge` 会拒绝"刚发布几分钟"的版本：**必须写显式版本**，否则命令成功但装的是旧版。

## 6. 验收（不通过就不算装好）

```text
/kb status        → 工具满格 / models ready / 库路径 = <工作区>/.kb
kb_search 任一词   → 有 evidence 或明确「库内无资料」，且不报依赖错误
kb_rag 一问        → 引用块带 <cite>，末尾有参考文献与来源说明
```

## 边界

- 不代用户装系统级依赖、不改 PATH、不动 DSH 自带的运行时目录。
- 不替你选 profile；`desktop` 与其它 profile 的安装方式**不同**（见 §5）。
- 模型下载是网络行为：失败先走镜像，仍失败就把错误信封原文贴出来，不要重试到天亮。
