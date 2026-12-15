# S4 · 起草（draft）

**目的**：**只把已有的 claim 写成句子**。这一阶段的纪律比才华重要。

## 前置

G-STRUCT pass。

## 输入

`section-<name>.md` 白名单 + `02-evidence/index.yaml` + `routes/paper-type/*` + 术语账本。

## 动作

### 1. 起草方式（外部写作 skill 可选）

如果装了 `nature-writing`、`research-paper-writing` 一类写作 skill，可以交接；交接时一次给全：

```
目标刊 route + 本节 thesis + claim 白名单（含每条的证据一句话）+ 术语账本 + 禁改清单（数值/单位/引文冻结）
```

没装就自己写，按下面的三条纪律。**外部 skill 不是前置条件**，闸门也不依赖它。

### 2. 每句挂 claim 号

```
… domain size reaches about 10 µm at 1050 °C <!--C-014--> …
… nucleation is dominated by grain boundaries and surface defects <!--C-001--> …
```

若 LaTeX 流程里 HTML 注释不好用，改成 `\kbclaim{C-014}` 宏（模板里定义一次）。

### 3. 三条写作纪律

1. **一段一意**，段首句就是这段的结论。
2. **数字三件套**：数值 + 单位 + 条件（温度/气氛/取向/样品批号）。
3. **动词强度受 `strength` 约束**：`observation` 用「观察到/测得」；`inference` 用「这表明/与…一致」；
   `hypothesis` 只能用「我们推测/有待验证」（E4）。

### 4. 越界即回填（这一步不交给模型判断，用脚本）

写完一节，跑：

```bash
python <skill-dir>/scripts/gate.py <paper-id> --stage S4        # G-LANG（draft）
```

它做三件事：① `<!--C-###-->` 集合 ⊆ 本节白名单；② 正文出现的数字集合 ⊆ claim / 证据卡里的数字集合；
③（若已配 refs）正文引用的证据卡 ⊆ 本节 claims。任一条不满足，**要么回填 claim（回 S2），要么删句子**——
不许「先放着」。

### 5. 每节收尾自检 5 问（写在文件末尾的注释块里）

1. 这节第一段能不能被否掉？否不掉说明没信息量。
2. 有没有一句是「我们很努力」而不是「我们发现了什么」？
3. 每个 `comparison` claim 有没有给对比基准（条件、样本、方法）？
4. 有没有把 adjacent 层的文献当成 core 层的支撑？（分层串味是最常见错误）
5. 读者读完这节，会提出什么下一个问题？——把它交给 S6 的审稿预演。

## 产出

`04-drafts/SEC-<name>.md`（frontmatter 见契约 §8）

## 退出条件（G-LANG）

三个集合关系全部成立；每节末尾有 5 问自检块。

## 失败处理

某节写不出来 → 先看契约：多半是 `thesis` 太宽或 claim 白名单里缺一条「承重」证据。
不要靠形容词把空白填过去（那会在 S6 全部还回来）。
