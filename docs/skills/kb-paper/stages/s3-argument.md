# S3 · 论证结构（argument）

**目的**：把一堆证据卡排成**读者会信的顺序**。证据顺序 ≠ 论证顺序，这一步就是把两者错开再对齐。

## 前置

G-EVID pass。

## 动作

### 1. 一句话主线（先写，再排章节）

```
本文主张：______________________________________
最强的反证：____________________________________
我们为什么不成立：________________________________
```

第二、三行是给 S6 的审稿预演的弹药；写不出来说明主线还没成形，回 S2 看缺哪块证据。

### 2. 排章节 = 排「读者要解决的问题」，不是排「我们做了几件事」

推荐骨架（research 类；其余见 `routes/paper-type/*`）：

| 节 | 本节唯一任务 | 允许的 claim 类型 |
|---|---|---|
| intro | 让读者接受「这个问题值得解、且现有解释不够」 | background / comparison |
| results | 给出一条自洽的证据链（现象 → 控制变量 → 边界） | measurement / comparison |
| discussion | 把结果收束成有边界的机制陈述 | mechanism（strength 只能到 inference） |
| methods | 让别人能复现 | method |
| conclusion | 只回收已证内容，不加新 claim | — |

### 3. 写每节契约 `section-<name>.md`

字段见 `core/artifact-contract.md §7`。三条判定：

- `thesis` 必须**恰好一句**（两句 = 这节其实要拆）；
- `claims` 是白名单，只许写这里列的 claim（S4 的 G-LANG 拿它比对）；
- `budget` 给段落数与图号，超预算就先删，不是先加。

### 4. 图与表先定位

每个核心 claim 指定「靠哪张图证明」。S4 里凡是没有图/表支撑的 `measurement` claim，一律降级为文字描述并标注。
（图的做法交给 `office` / 画图脚本 / 你惯用的绘图 skill；本 step 只决定「哪张图承担哪个 claim」。）

### 5. 审稿预演（10 分钟，必做）

按目标刊虚拟 3 个审稿人，各写最可能的一条 Major，然后检查：**outline 里有没有一节专门回答它**。
答不上来 → 回 S2 补证据 或 缩 claim_scope。把三条写进 `03-argument/outline.md` 末尾。

## 产出

`03-argument/outline.md`、`claim-map.yaml`（补 `section` 归属）、`section-*.md`

## 退出条件（G-STRUCT）

每节有且仅有一句 thesis；`claims` 白名单里的 claim 全部 `to_write: true` 且已有卡；
outline 末尾有三条预演 Major。

## 禁止

- 不按「实验做的先后」排章节（那是实验记录，不是论文）。
- 不在 S3 写正文句子（写出来就会带着结构错误一路到 S5）。
- 不为凑结构把 claim 拆成两条（拆 claim 会稀释证据责任，见 E1）。
