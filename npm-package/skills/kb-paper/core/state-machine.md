# 状态机（state machine）· 常驻

> 目的只有一个：**任何一次进入都知道「现在在哪、能不能动手、退回去要付出什么」**。
> 状态唯一的真相是 `<paper-id>/state.yaml`，不是对话历史。

---

## 1. 状态与合法转移

```
S0 ──► S1 ──► S2 ──► S3 ──► S4 ──► S5 ──► S6 ──► S7
  │      │      │      │      │      │      │      │
  └──────┴──────┴──────┴──────┴──────┴──────┴──────┘
        回退：只允许「退到最小充分状态」（见 §4）
```

| 转移 | 条件（入口门） |
|---|---|
| S0→S1 | G0 pass |
| S1→S2 | G1 pass（corpus 三层非空 + gaps 有过结论） |
| S2→S3 | G-EVID pass（`to_write: true` 的 claim 全部有卡） |
| S3→S4 | G-STRUCT pass（每节有 thesis + claim 白名单） |
| S4→S5 | G-LANG pass（草案未出现 claim-map 外的论断） |
| S5→S6 | G-TERM pass（术语账本一致 + 数字/引文集合无净增） |
| S6→S7 | G-REF pass（refs 报告 `critical: 0`） |
| S7→完结 | G-DELIVER pass（HANDOFF 四节 + 成品可打开） |

**跳阶段的唯一方式**：用户在对话里显式说「跳过 X」。执行时在 `state.yaml: waivers` 记一条
（`rule: <编号>, reason: 用户要求跳过 S3, at: <时间>`），并在后续审计报告里标为已知风险。**不许自己跳。**

---

## 2. 门的判定（唯一命令）

```bash
python <skill-dir>/scripts/gate.py <paper-dir> --stage S2    # 判该阶段的出口门
python <skill-dir>/scripts/gate.py <paper-dir> --all         # 全量体检（交付前必跑）
python <skill-dir>/scripts/gate.py <paper-dir> --stage S2 --json
```

退出码 `0` = pass，`1` = fail（每条 fail 打印 `规则编号 · 文件:行号 · 原因`），`2` = 用法/环境错误。

| 门 | 规则来源 | 判定内容 |
|---|---|---|
| G0 | C2 / A1 | brief 8 字段齐全且非 TBD；profile 关键 4 字段齐全 |
| G1 | E3 | corpus 三层表格可解析、每行有 doc_id/title；gaps 每条有结论字段 |
| G-EVID | E1 / E2 | claim ↔ 卡双向引用闭合；measurement 类 claim 有 verify 判决 |
| G-STRUCT | E1 | 每节 thesis 恰好一句；白名单 claim 都存在且 `to_write: true` |
| G-LANG | E1 / E2 | draft 的 `<!--C-###-->` 集合 ⊆ 本节白名单；正文数字 ⊆ 允许数字集合 |
| G-TERM | E4 / E5 | 术语变体未出现；模糊归因词命中段落含证据引用 |
| G-REF | E3 | refs 报告 `critical: 0` |
| G-DELIVER | T1 / A1 | HANDOFF 四节；成品文件存在（docx/pdf 校验交给 office 或人工） |
| G-DELIVER-SHA | T1 | `state.yaml.artifacts` 里登记过的 `07-deliver/*` 必须字节不变；只在登记过时才判（`--rehash` 登记） |

---

## 3. 一次典型的续跑

1. `cat state.yaml` → `stage: S3`、`gates: {G-EVID: pass}`；
2. 加载 `stages/s3-argument.md` + `routes/journal/<刊>.md`；
3. 输出横幅（SKILL.md 规定的那一行）；
4. 只动 S3 的产物；结束写回 `state.yaml`（stage 不变、artifacts 更新哈希）；
5. 跑 `gate.py --stage S3`，pass 才把 stage 推到 S4。

---

## 4. 回退规则（最小充分回退）

审计失败时**不要整篇重来**，按失败类型回退：

| 失败类型 | 回退到 | 只重做 |
|---|---|---|
| 引文对不上（G-REF） | S2 | 受影响的 EV 卡 + 该 claim；正文只改引用句 |
| 数字不可核（E2） | S2 | 该 claim 的 verify + 正文该句 |
| 论断越界（E1/E4） | S3 | 该节契约 + 该节草案；证据卡复用 |
| 术语/语言（G-TERM） | S5 | 只改受影响章节 |
| 结构整体不成立（审稿人提 Major 涉及主线） | S3 | 重排 outline；S2 全保留 |

回退要写进 `state.yaml: history`：

```yaml
history:
  - {from: S6, to: S2, why: "refs critical 2（DOI 与条目对不上）", at: 2026-12-02T11:00}
```

---

## 5. 产物过期判定

gate 用 `state.yaml: artifacts` 里的 sha256 比对当前文件：

- 产物被手改过 → 哈希不符 → 标记 `stale`，**下游所有门自动 fail**，提示「要么回填 state，要么重跑该阶段」；
- 这是允许你手工矫正而不破坏流水线的机制：改完跑
  `python <skill-dir>/scripts/gate.py <paper-dir> --rehash` 刷新基线。

---

## 6. 与对话的关系

- 对话里说的「就这样吧/先这样」→ 记 waiver，不改阶段；
- 用户说「重开立项」→ stage 直接回 S0，`history` 记一条，旧产物移入 `_archive/<时间戳>/`（不删）。
- 一个 `paper-id` 对应一稿；要并行多稿就用不同 `paper-id`，不要在同一目录里用版本号分叉。

---

## 7. 并发与锁

同一 `paper-id` 只允许一个写者。多个 agent/会话同时推进时，先在 `state.yaml` 里记 `lock: {owner, at}`，
写完释放；发现锁未释放时先问用户，不要抢写。
