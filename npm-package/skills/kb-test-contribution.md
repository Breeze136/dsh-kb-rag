---
name: kb-test-contribution
description: 给 kb-rag 加断言/加套件的规矩：SUITE 元信息、ctx API、免模型夹具、五条守卫、跑法与报告落点；含 EOL/联网/改工作树三个实测坑
whenToUse: 修完 bug 要补断言；新增行为（工具/命令/字段）；某个套件红了要看懂它在守什么
role: tool-use
enabled: true
hosts: none
dsh: true
---

# 加断言，不是加"能跑"

这个仓库的测试是**行为契约**，不是冒烟：33 个套件、1174 条断言，一条断言 = 一句可判真伪的话。
写新断言时先问：**它失败的样子是什么？** 如果你想象不出失败形态，这条断言大概没价值。

## 1. 一个套件长什么样

```
tests/suites/s_<name>.py     # Python 套件（多数）
tests/suites/s_<name>.mjs    # Node 套件（client/host 半边、guidance）
```

Python 套件的骨架（照抄 `s_cite_block.py`）：

```python
"""一句话说明这层守什么 + 夹具有什么来历（真实事故优先，别用假数据糊）。"""
from __future__ import annotations
import sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import Engine, load_engine        # noqa: E402

SUITE = {"id": "cite-block", "title": "引用块 + 参考文献", "tags": ["fast"], "needs_models": False}

def run(ctx):
    eng = load_engine("kbe_cite_block")          # 进程内导入引擎（纯函数层）
    ctx.check("说明这条守什么", eng._cite_short({...}) == "Author A · 2024 · Carbon",
              eng._cite_short({...}))            # 第三个参数是失败时要打印的实况
    with Engine() as e:                          # 需要真协议时：起 serve 子进程
        r = e.call("search", {"kb_root": str(kb), "query": "...", "mode": "keyword"})
```

- `ctx.check(label, ok, detail)` / `ctx.skip(reason)` / `ctx.tmpdir(name)`；
- **免模型**：夹具用 `eng.connect()` 手写 `docs/chunks`，检索走 `mode="keyword"`（`needs_models: False`）；
- 真实知识库只读：不要对 `.kb` 写操作（有守卫会比对指纹）。

## 2. 跑法

```bash
python tests/run.py --list                  # 看套件清单（fast / slow / mjs）
python tests/run.py --only cite_block       # 开发时只跑一个
python tests/run.py                         # 快速档（全量闸门，约 2 min）
python tests/run.py --all                   # 含 slow（真库数据驱动，发版前至少一次）
python tests/run.py --json /tmp/r.json      # 机器可读
```

报告落 `tests/_reports/<ts>/report.json`，沙箱 `tests/_sandbox/<ts>/`（都 gitignore，可随时删）。

## 3. 五条守卫（红了先看是不是自己踩了）

| 守卫 | 含义 | 常见触发 |
|---|---|---|
| npm 包生成物同步 | `kb_engine.py` / `scripts/` 等由 `sync-agents.mjs` 生成，副本不入库；测试前置自动同步 | 改了 `npm-package/` 里的副本而不是真源（同步会覆盖） |
| 工作树未被测试改动 | 测试期间不许改 tracked 文件 | 边跑测试边改文件 / 测试写了仓库路径 |
| 两个分发表一致 | serve 循环与一次性 main 的命令集一致（仅允 `answer`/`models_download`） | 加命令只加了一边 |
| skill 副本与真源一致 | `docs/skills/*.md` ↔ `agents/<host>/plugin/skills/` | 改了 skill 没跑 `tools/sync-skills.mjs` |
| 生成物逐字节 | 同步后的 `npm-package/scripts/`、`install*.cmd` 等与仓库源一致 | 改了真源但没跑 `sync-agents.mjs`（测试前置也会同步） |

## 4. 三个坑（都真踩过）

1. **EOL**：仓库 `core.autocrlf=true`，但 `ops_edit_file` 的 `oldText` 是字面匹配 —— CRLF 文件要写 `\r\n`。
   不要用 `Path.write_text()` 整文件重写（默认会把全文改成 CRLF；中文路径/编码还会引入 BOM 差异）。
2. **别联网**：套件必须能离线跑（Crossref / 下载 / 模型都要 fake 或跳过）。需要网络的放 `slow` 或显式 `skip`。
3. **别依赖本机**：不要读 `~/.dsh`、`~/.kb-rag`、真实用户名路径（换机器必红）。用 `ctx.tmpdir()`。

## 5. 加断言的顺序（省时间）

1. 纯函数层（正则/格式化/合并规则）—— 最快、最稳，先覆盖；
2. 协议层（`Engine().call(...)`）—— 验字段形状与渲染；
3. 夹具级端到端（建库 → 入一个文件 → 查）—— 只给"行为真的串起来了"的场景；
4. 不要为了绿而放宽断言：断言失败说明契约被破坏，先确认是不是**故意的行为变更**。

## 边界

- 不写"调用不抛异常"这种空断言；至少断言一个字段值。
- 不把 `--fix-twin`、`--no-cache` 这类开关当成修法。
- 不在套件里改仓库文件、不写真实知识库。
