# Promo assets（样张 v0）

宣传素材：GitHub README / Release 用的技术示意与界面示意，以及小红书 3:4 图。
全部由 [`tools/promo/`](../../../tools/promo/) 生成——改文案改脚本，不手改 SVG/PNG。

> 状态：**v2（2026-12-12）**。首批静态 3 版式 × 中英；动画在原有四条（回答流 / 入库流 / 核对 / 插图）之外，
> 新增 P0 四条（原句证据 / 引文链 / 补库闭环 / 目录树）与三条备选（quick-deep / 本地优先 / 一条命令安装），
> 均出 SVG / GIF / MP4 / poster × 中英。文案与数字仍是占位，换 `tokens.COPY` 后重跑即可。

## 文件

| 文件 | 画布 | 用途 |
| --- | --- | --- |
| `github/pipeline-{zh,en}.svg` / `.png` | 1600×900 | 四段流程：建库 → 检索 → 作答 → 交付 |
| `github/verify-{zh,en}.svg` / `.png` | 1600×900 | `kb_verify` 四种判定 + 决定结论的原句 |
| `xiaohongshu/xhs-01-cover-{zh,en}.svg` / `.png` | 1080×1440 | 小红书封面（3:4，中央 1080×1080 安全区） |
| `motion/answer-flow-{zh,en}.svg` / `.gif` / `.mp4` / `-poster.png` | 1600×900 | 回答流：检索 → 来源 → 答案逐字写出 → 核对，10s 循环 |
| `motion/ingest-demo-{zh,en}.svg` / `.gif` / `.mp4` / `-poster.png` | 1600×900 | 入库流：输入提示词 → 发送 → 进度 → 统计，12s 循环 |
| `motion/verify-demo-{zh,en}.svg` / `.gif` / `.mp4` / `-poster.png` | 1600×900 | 核对：claim → 四种判定 → author_claim 高亮 → 原句，10s 循环 |
| `motion/figures-demo-{zh,en}.svg` / `.gif` / `.mp4` / `-poster.png` | 1600×900 | 插图：命中 Fig. 2 → 原图 + 图注 → markdown 行，10s 循环 |
| `_preview/` | — | 本地预览与缩略图（`.gitignore` 排除，不入库） |

## 口径

- **色板**：与 [`docs/assets/brand/README.md`](../brand/README.md) 的 light token 一致
  （paper `#FBF9F4`、accent `#1F5FA8`、ink `#191C1E`…），判定色 `warn/err` 只用于图内语义。
- **字体**：标题 Noto Serif SC（OFL），正文 Noto Sans SC（OFL），等宽标签
  Source Code Pro（OFL）。展示级文字（标题、K、引言）用 fontTools 转轮廓，保证在
  GitHub 等查看环境里版式不漂；标签保留 `<text>` + 回退字体栈。Consolas 只留在旧 PNG 里。
- **显示宽度**：GitHub 图按 1600 宽设计、README 里以 `width="1000"` 显示（现有图是 880）；
  正文 19.5px → 显示约 12px。
- **数字**：248 篇 / 20,760 块、quick 0.33–0.38 s、deep 1.4–1.9 s、1.15 GiB 模型，
  统一标「本机实测」，版本号由脚本读，不手抄。
- **示例数据**：只用石墨烯占位；DOI 只允许 `10.5555/*` 与 `10.0000/*`；
  界面类图脚注「示意 · 占位数据」。

## 生成

```bash
python tools/promo/make_promo_assets.py --set samples --lang both   # 写 SVG + PNG
python tools/promo/make_promo_assets.py --check                     # 只校验
python tools/promo/make_promo_assets.py --sheet                     # 只重拼预览
```

PNG 走 Edge/Chrome 无头模式：按画布尺寸 ×2 渲染，再 Lanczos 下采样到目标尺寸；
找不到浏览器时只写 SVG 并提示。生成器依赖 Pillow + fontTools。

## 动画（手搓时间线）

两条动画都不是录屏，是手写时间线上的 SMIL 动画。

`motion/answer-flow-*` 是 10 秒的回答流：

| 时间 | 动作 |
| --- | --- |
| 0.3s | 问题气泡滑入 |
| 1.0–2.8s | 检索卡出现，进度条走完 |
| 3.0s | 检索卡淡出，结果卡出现 |
| 3.2–3.6s | 三条来源逐条进入 |
| 4.1–5.0s | 答案句逐字写出（每个字一个 `<animate>`，不是遮罩假打字） |
| 4.7s | 高亮条扫过关键词 |
| 5.2s | `[1]` 出现 |
| 5.4s | 第一条来源高亮，和 `[1]` 对上 |
| 6.2s | `kb_verify` 核对行出现 |
| 9.5–10s | 整段淡出，循环 |

`motion/ingest-demo-*` 是 12 秒的入库流：

| 时间 | 动作 |
| --- | --- |
| 0.5–2.3s | 在输入框里逐字打出提示词，光标跟着闪 |
| 2.5s | 发送：输入框清空，提示词变成用户气泡 |
| 2.9s | 助手一句「开始入库」 |
| 3.2–7.2s | `kb_ingest` 卡片出现，进度条走完，解析 → 嵌入两段 |
| 5.2s / 7.2s | 统计数字两次刷新（60 → 84 篇） |
| 7.3s | 状态从「运行中」切到「完成」 |
| 7.4s | 汇总行：库内 318 篇 · 20,760 块 · 2 分 17 秒 |
| 11.3–12s | 淡出，循环 |

`motion/verify-demo-*` / `motion/figures-demo-*` 是 10 秒的功能演示：

| 演示 | 时间线 |
| --- | --- |
| 核对 | 提问 → `kb_verify` 卡 → 四种判定逐条出现 → `author_claim` 高亮 → 原句 + locator → 结论 |
| 插图 | 提问 → 命中 Fig. 2 → 原图逐块出现 → 图注 → 现成 markdown 行 → 说明 |

导出与查看：

```bash
python tools/promo/make_promo_assets.py --set motion --lang both --fps 12    # 回答流
python tools/promo/make_promo_assets.py --set ingest --lang both --fps 12    # 入库流
python tools/promo/make_promo_assets.py --set features --lang both --fps 12  # 核对 + 插图
```

- `answer-flow-*.svg`：直接拖进浏览器就是循环动画；GitHub README 里以 `<img>` 加载也能动。
- `answer-flow-*.gif`：800×450，给 README / 公众号做兜底。
- `answer-flow-*.mp4`：1600×900 / 10s / H.264，可直接拖进演示或视频号。
- `answer-flow-*-poster.png`：8s 的终帧，做静态封面/缩略图。

帧导出没有第二套“静态帧”代码：把同一份 SVG 内联进临时 HTML，调用
`svg.pauseAnimations(); svg.setCurrentTime(t)`，再用无头 Edge 截图；GIF 用 Pillow，
MP4 用 ffmpeg。这样动画源、GIF、MP4 永远对得上。

> 现在这条是 16:9。小红书要竖版的话，时间线不用改，只换 1080×1440 的版式（下一步）。

## 自检（`--check`）

XML / 尺寸 / viewBox；禁 `script`、`foreignObject`、外链（`href`、`url(http…)`、
`@import`、`@font-face`）；颜色必须在色板内；字号下限（GitHub ≥11、小红书 ≥18）；
SVG ≤400 KB、PNG ≤900 KB / ≤1.6 MB；真实 DOI 形态与本机绝对路径扫描。
当前 6/6 通过。

## 平台用法

- **GitHub README**：
  `<img src="docs/assets/promo/github/pipeline-zh.svg" width="1000" alt="…">`；
  深色版后续用 `<picture>` + `prefers-color-scheme`。
- **GitHub Release**：发版 banner 尚未生成（A1）；release 正文用打了 tag 的 raw URL，
  或把 PNG 作为 release 附件上传。
- **小红书**：只上传 PNG（1080×1440），SVG 不要上传；标题与关键信息留在中央
  1080×1080 安全区，底部避免贴边（个人主页会方裁）。

## v2 · P0 四条 + 备选三条（2026-12-12）

| 文件 | 画布 / 时长 | 讲什么 |
| --- | --- | --- |
| `motion/evidence-quote-*` | 1600×900 / 10 s | 答案里的数字 → 原句 + 章节页码 |
| `motion/chain-*` | 1600×900 / 12 s | 它引用谁、谁引用它 → 关联文献 |
| `motion/gap-fill-*` | 1600×900 / 14 s | 库内无 → kb_web → kb_fetch → 入库 → 再查 |
| `motion/library-tree-*` | 1600×900 / 10 s | 未归类文件飞进领域目录 + index.csv + catalog |
| `motion/quick-deep-*` | 1600×900 / 8 s | quick 0.35 s vs deep 1.8 s（同题对照） |
| `motion/local-first-*` | 1600×900 / 6 s | 断网仍可查 · 0 上传 · 0 API 费用 |
| `motion/install-60s-*` | 1600×900 / 8 s | 一条命令 → 四步 → 宿主 connected |

每条都出 `SVG` / `GIF`（800×450、10 fps、128 色）/ `MP4`（1600×900、12 fps、H.264）/ `-poster.png`，中英各一。
换文案或数字只改 `tools/promo/tokens.py` 的 `COPY["motion_*"]`，然后重跑对应 `--set`。

> 本机生成时缺 Source Code Pro，用 `KB_PROMO_MONO` 指向 Consolas 取度量；装好字体后可原样重跑恢复原字体栈。

## 字体许可

Noto Serif SC / Noto Sans SC / Source Code Pro 均为 SIL OFL，允许把字形轮廓嵌进 SVG 分发。
生成脚本 `tools/promo/svgkit.py` 的 `--editable` 路径（后续加）会另出保留文本的可编辑版。

## 下一步

1. 更多功能演示：引文链 + 补库（`kb_web` / `kb_fetch`）、目录树（`kb_library`）、Zotero 导入。
2. A1 release banner、A4 对话卡、A5 报告页（中英）。
3. 小红书 B2–B8 七张 + `文案.md`（标题 / 正文 / 话题标签）。
4. 真实截图入口：重绘（默认）或截图嵌进品牌框 + 矢量标注，两条都走同一套 tokens。
5. 3:4 竖版动画（1080×1440 MP4），给小红书视频笔记。
6. README 接线（显示宽 1000、alt、深色配对）。
7. P1：封面 SVG 矢量化、英文镜像、quick/deep、surfaces、privacy。
