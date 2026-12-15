# S5 · 润色（polish）

**目的**：只改语言，不改事实。这一阶段最大的风险是「润色顺手改了科学」。

## 前置

G-LANG(draft) pass。

## 冻结清单（交给润色前，逐条写进文件头）

```yaml
frozen:
  numbers: ["1050 °C", "10 µm", "1–2 orders"]     # 一个字符都不许变（含有效数字与 ±）
  units:   ["°C", "µm", "sccm"]                   # 不许换单位、不许换算
  citations: ["EV-0007", "EV-0012"]               # 不许增删、不许换位置
  terms:   ["预处理=pre-treatment", "成核密度=nucleation density"]
```

## 动作

### 1. 润色方式（外部写作 skill 可选）

如果装了 `nature-polishing` 一类润色 skill，可以交接：

```
draft = 04-drafts/SEC-<name>.md,
language = routes/language/<zh-to-en|en>.md,
journal = routes/journal/<刊>.md,
frozen = 上面那份冻结清单
```

没装就按下面的内置清单人工润色。**外部 skill 不是前置条件。**

### 2. 内置润色清单

- 一句一意：拆开用分号/逗号硬连的两个论断。
- 动词降级：`author_claim` 的句子保留 `reported / expected / proposed`，不得改成 `is / shows`。
- 数字与单位：保持冻结清单原样；不补「约/左右」，不改有效数字。
- 时态：results / methods 用过去时；已确立事实用现在时。
- 主语：中文的无主句补出主语与手段，不要写成「通过退火获得…」。
- 禁用词：`novel`（除非真新）、`significantly`（无检验时）、`it is well known that`。
- 删「我们很努力」的过程叙述，保留承重句。

### 3. 分段润色，不整篇丢进去

按段落批（每批 ≤1200 词），因为整篇进去必然触发「顺手重构」，而重构会动结构（S3 的产物被绕过）。

### 4. 回来后做集合差（脚本，不靠眼睛）

```bash
python <skill-dir>/scripts/gate.py <paper-id> --stage S5        # G-TERM
```

判三件事：

- `numbers` / `citations` 集合**无净增**（净增 = 润色阶段偷偷加了事实）；
- 术语账本：禁用变体未出现（`前处理` vs `预处理` 这类）；
- 模糊归因词（「一般认为/大量研究表明」）命中的段落必须有 `<!--C-###-->` 或 `EV-` 引用。

有净增 → 两条路：删掉，或回 S2 补证据卡再写。**没有第三条路。**

### 5. 术语账本回写

润色里若发现更准确的术语（例如 `single domain` → `monodomain`），要一次性全局替换并回写
`profile/research-profile.md` 的 `terminology`，禁止一处改一处不改。

## 产出

`05-polished/SEC-<name>.md`

## 退出条件（G-TERM）

上面三条全过。

## 禁止

- 不许在润色里「补一句过渡」来让逻辑通——过渡句常带着新论断（E1 的漏洞都从这里进）。
- 不许把 `author_claim` 的句子润色成断言（`was expected to` → `is` 是典型事故）。
