---
name: dsh-session-forensics
description: 从 DSH 会话转录里查"那次到底调了什么/为什么结果不一样"：zstd JSONL 的位置与事件类型、工具调用与返回配对、父子会话关联、GBK 控制台乱码坑；配 tools/dsh-session-dump.py
whenToUse: 复盘上一轮为什么卡住/为什么数字不对；怀疑工具被调了不同参数；要"刚才那个会话"的原始证据；写事故报告需要贴原话
role: tool-use
enabled: true
hosts: none
dsh: true
---

# 会话取证：先拿原始事件，再下结论

转录是唯一能"重放"的证据源。**别凭记忆复述上一轮发生了什么** —— 记忆会把两次会话混在一起，而转录不会。

## 1. 转录在哪

```
<DSH_HOME>/sessions/<编码后的工作区>/session-<uuid>/session.v4.jsonl.zstd
```

- `<DSH_HOME>` 默认 `~/.dsh`（Windows 下是 `%USERPROFILE%\.dsh`）；
- 文件名是 **zstd 压缩的 JSONL**，一行一个事件；
- 子代理会话是**独立会话**，头事件里带 `"parentSession": "session-…"`（用它把"主会话 + 子代理"串起来）；
- 工作区目录名是编码过的（`\`/`:` → `-`，中文被转成 `~XXXX~`），**别自己拼**，用工具按 `cwd` 过滤。

## 2. 用工具（不要手写解压）

```bash
python tools/dsh-session-dump.py --list                      # id / cwd / 时间 / 大小
python tools/dsh-session-dump.py --workspace . --latest       # 本工作区最近一个会话
python tools/dsh-session-dump.py --session session-b6afe460   # 按 id 前缀
python tools/dsh-session-dump.py --latest --types tool/call,tool/result --clip 2000
```

输出默认写 `reports/session-<id>.txt`（UTF-8，706 行那种规模），再用 read/grep 看。

## 3. 事件类型（按排查价值排序）

| type | 里面有什么 | 什么时候看 |
|---|---|---|
| `tool/call` | `data.name` + `data.arguments` | "它到底传了什么参数"（kb_root / paths / depth） |
| `tool/result` | 返回体（可能是 `null`，真结果在 `job/*` 或后续 message） | 数字对不上时先看返回 |
| `job/registered` / `job/settled` | 后台任务 id、状态、耗时 | 异步入库、`kb_queue run` 的真实结果 |
| `user/message` | 用户原话（含被系统注入的上下文块，要过滤） | 还原需求原话，别改写成"我理解的是…" |
| `turn/start` / `turn/end` / `step/start` | 轮次边界 | 判断"卡住"发生在哪一步 |
| `plugin:translator/*`、`session-log-*/delivery-accepted` | 噪音（与业务无关） | 一般跳过，别被行数吓到 |

## 4. 两个坑

1. **GBK 控制台**：直接 `print` 中文/`§`/`❝` 会 `UnicodeEncodeError: 'gbk' codec ...`。
   一律 `PYTHONIOENCODING=utf-8` + **写文件再读**（工具已这么做）。
2. **`tool/result` 可能是 `null`**：有些事件的返回体被拆到 `job/*` 或下一条 assistant 消息里。
   找不到结果时，按 `seq` 前后各看两条，别急着下"工具没返回"的结论。

## 5. 取证纪律（来自本仓库 AGENTS.md）

- 一个现象一个原因：两个异常分别验证，不合并归因。
- 结论写明「结论 = X，证据 = seq/N 里的原话，若该证据不成立则结论错」。
- 失败贴原文（报错串、返回值、日志），不美化；「已验证」与「推测」分开标。
- 会话 id 与路径写进报告（换机器/换人还能复核）。

## 边界

- 只读取证：**不改会话文件、不改知识库**。
- 不把别人的会话内容贴进公开 issue（里面有本机路径、库内容）。
- 取证结论用于定位与修复，不替代复现实验。
