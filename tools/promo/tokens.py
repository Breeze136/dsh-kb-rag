#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""promo 素材的色板、字体、画布与文案常量。

色板与 docs/assets/brand/README.md 的 light/dark token 保持一致；等宽标签改用
Source Code Pro（OFL），因为展示级文字要转成轮廓随 SVG 分发，不能把只做过栅格化的
Consolas 字库嵌进文件。
"""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from pathlib import Path

FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

# ------------------------------------------------------------------ 色板
# 基础 token 来自品牌说明；ok / warn / err / miss 是图内状态色，只用于判定卡。
LIGHT = dict(
    bg="#FBF9F4", card="#FFFDF8", ink="#191C1E", ink2="#3B4144", muted="#757065",
    line="#DDD5C6", edge="#EDE6D8", accent="#1F5FA8", accent_deep="#174A83",
    tint="#E8F0FA", tint2="#DCE8F8", tint3="#C9DBF2", bar="#C7D1DF",
    plate_line="#C9DBF2", shadow="#1F2D46",
    ok="#1F5FA8", warn="#C98B2E", err="#A64B3C", miss="#8A8378",
)
DARK = dict(
    bg="#0F1218", card="#171B22", ink="#EEF2F8", ink2="#C9D2DE", muted="#93A0B0",
    line="#262C36", edge="#222831", accent="#9CC3F0", accent_deep="#C9E0FF",
    tint="#1E3350", tint2="#1B2C44", tint3="#15243A", bar="#2E3947",
    plate_line="#2E4463", shadow="#000000",
    ok="#9CC3F0", warn="#E0B45E", err="#E08A78", miss="#93A0B0",
)
PALETTES = {"light": LIGHT, "dark": DARK}

# ------------------------------------------------------------------ 字体
WEIGHTS = {"regular": 400, "medium": 500, "semibold": 600, "bold": 700}
PILLOW_WEIGHT_NAME = {
    "regular": "Regular", "medium": "Medium", "semibold": "SemiBold", "bold": "Bold",
}

# 每个字体族的候选文件；可用 KB_PROMO_SERIF / KB_PROMO_SANS / KB_PROMO_MONO 覆盖。
FONT_CANDIDATES = {
    "serif": ["NotoSerifSC-VF.ttf", "NotoSerifSC-Regular.otf",
              "SourceHanSerifSC-Regular.otf", "simsunb.ttf"],
    "sans": ["NotoSansSC-VF.ttf", "Noto Sans SC (TrueType).otf",
             "NotoSansSC-Regular.otf", "msyh.ttc"],
    "mono": ["SourceCodePro-Regular.ttf", "SourceCodePro-Medium.ttf"],
}
FONT_ENV = {"serif": "KB_PROMO_SERIF", "sans": "KB_PROMO_SANS", "mono": "KB_PROMO_MONO"}
# 静态等宽字体按字重分别取文件（Source Code Pro 是 OFL，可嵌入轮廓）。
MONO_WEIGHT_FILES = {
    "regular": "SourceCodePro-Regular.ttf",
    "medium": "SourceCodePro-Medium.ttf",
    "semibold": "SourceCodePro-Semibold.ttf",
    "bold": "SourceCodePro-Bold.ttf",
}
FONT_FAMILY = {
    "serif": "'Noto Serif SC','Source Han Serif SC','Songti SC',SimSun,serif",
    "sans": "'Noto Sans SC','Source Han Sans SC','Microsoft YaHei',sans-serif",
    "mono": "'Source Code Pro',Consolas,Menlo,monospace",
}

# ------------------------------------------------------------------ 画布
CANVAS = {
    "github-wide": (1600, 900),
    "github-page": (1600, 1000),
    "github-explainer": (1600, 760),
    "github-banner": (1600, 800),
    "xhs": (1080, 1440),
}

# ------------------------------------------------------------------ 文案
# 公共规矩：只用石墨烯/通用占位数据；不出现真实论文、作者、期刊、DOI。
# 中英文字句分开写死，不机器翻译——两种语言的断行本来就不一样。
COPY = {
    "pipeline": {
        "zh": dict(
            eyebrow="它怎么工作 · HOW IT WORKS",
            title="数据不出本机，检索 0 token。",
            sub="建库一次；之后每次提问都在本机完成，不调用模型 API。",
            stages=[
                dict(num="01", tag="INGEST", title="建库", icon="doc",
                     items=[("PyMuPDF 解析", "body"), ("章节感知切块", "body"),
                            ("bge-small 本地嵌入", "body"), ("SQLite 四张表", "body"),
                            ("docs · chunks · vecs · figures", "mono")],
                     note="只做一次"),
                dict(num="02", tag="RETRIEVE", title="检索", icon="search", focus=True,
                     items=[("BM25 + 向量混合召回", "body"), ("RRF 融合排序", "body"),
                            ("deep：精排 + 引文链", "body"), ("quick 0.33–0.38 s", "mono"),
                            ("deep 1.4–1.9 s", "mono")],
                     note="每次提问"),
                dict(num="03", tag="ANSWER", title="作答", icon="quote",
                     items=[("逐字 quote + context", "body"), ("flags：数值 / 推断 / 邻句", "body"),
                            ("§章节 · p.页码 · DOI", "body"), ("命中插图 → 路径", "body")],
                     note="证据优先"),
                dict(num="04", tag="DELIVER", title="交付", icon="page",
                     items=[("DSH 对话卡片", "body"), ("MCP markdown / terminal", "body"),
                            ("自包含 HTML 报告", "body")],
                     note="同一份证据"),
            ],
            foot1="248 篇 · 20,760 块 · 1.15 GiB 本地模型 · quick 0.33–0.38 s / deep 1.4–1.9 s（本机实测）",
            foot2="一个 SQLite 文件 · 无上传 · 无 API 费用",
            alt="kb-rag 流程示意：PDF 与 Zotero 在本机建库，混合检索取证据，模型据证据作答，"
                "最后交付到 DSH、MCP 或自包含 HTML。",
        ),
        "en": dict(
            eyebrow="HOW IT WORKS",
            title="Data stays local. Retrieval costs no tokens.",
            sub="Index once; every question is answered on your machine — no model API.",
            stages=[
                dict(num="01", tag="INGEST", title="Ingest", icon="doc",
                     items=[("PyMuPDF parsing", "body"), ("chapter-aware chunks", "body"),
                            ("local bge-small embeddings", "body"), ("four SQLite tables", "body"),
                            ("docs · chunks · vecs · figures", "mono")],
                     note="once"),
                dict(num="02", tag="RETRIEVE", title="Retrieve", icon="search", focus=True,
                     items=[("BM25 + vector recall", "body"), ("RRF fusion", "body"),
                            ("deep: rerank + citations", "body"), ("quick 0.33–0.38 s", "mono"),
                            ("deep 1.4–1.9 s", "mono")],
                     note="every question"),
                dict(num="03", tag="ANSWER", title="Answer", icon="quote",
                     items=[("verbatim quote + context", "body"),
                            ("flags: numbers / inference", "body"),
                            ("§section · p.page · DOI", "body"), ("hit figures → path", "body")],
                     note="evidence first"),
                dict(num="04", tag="DELIVER", title="Deliver", icon="page",
                     items=[("DSH chat cards", "body"), ("MCP markdown / terminal", "body"),
                            ("self-contained HTML report", "body")],
                     note="one evidence set"),
            ],
            foot1="248 papers · 20,760 chunks · 1.15 GiB local models · quick 0.33–0.38 s / deep 1.4–1.9 s (measured on this machine)",
            foot2="one SQLite file · nothing uploaded · no API cost",
            alt="kb-rag pipeline: PDFs and Zotero are indexed locally, hybrid retrieval pulls "
                "evidence, the model answers from it, and delivery goes to DSH, MCP or a "
                "self-contained HTML page.",
        ),
    },
    "verify": {
        "zh": dict(
            eyebrow="证据核对 · KB_VERIFY",
            title="是实测，还是转引？",
            sub="喂进一句话，返回四种判定，和决定它的那句原句。",
            claim_label="CLAIM · 待核对",
            claim_lines=["氧等离子体预处理把成核密度", "降低 1–2 个数量级"],
            claim_meta="428 ms · 3 条 claim · 2 篇原文",
            verdicts=[
                ("matched", "原句直接支持这个数"),
                ("author_claim", "只是作者推断，不是实测"),
                ("mismatch", "同单位数值对不上"),
                ("not_found", "库里没有这句话"),
            ],
            evidence_label="[1] EVIDENCE · 决定结论的原句",
            evidence_lines=["Nucleation is dominated by grain", "boundaries and surface defects."],
            evidence_meta="Author A · 2024 · Carbon · §Results · p.4 · DOI 10.5555/12345678",
            foot="kb_verify · 四种判定 · 每条附决定结论的原句与一行 locator",
            note="示意 · 数据为占位",
            alt="kb_verify 示意：一句 claim 对照四种判定 matched、author_claim、mismatch、"
                "not_found，下面给出决定结论的原句和 locator。",
        ),
        "en": dict(
            eyebrow="EVIDENCE CHECK · KB_VERIFY",
            title="Measured, or quoted?",
            sub="Give it one claim; get a verdict and the sentence that decides it.",
            claim_label="CLAIM",
            claim_lines=["Oxygen plasma pre-treatment lowers", "nucleation density by 1–2 orders"],
            claim_meta="428 ms · 3 claims · 2 passages",
            verdicts=[
                ("matched", "The sentence states it."),
                ("author_claim", "Author's inference, not a measurement."),
                ("mismatch", "Numbers disagree in the same unit."),
                ("not_found", "Not in the library."),
            ],
            evidence_label="[1] EVIDENCE · the sentence that decides it",
            evidence_lines=["Nucleation is dominated by grain", "boundaries and surface defects."],
            evidence_meta="Author A · 2024 · Carbon · §Results · p.4 · DOI 10.5555/12345678",
            foot="kb_verify · four verdicts · the sentence that decides each one, plus a one-line locator",
            note="sample data · graphene placeholder",
            alt="kb_verify: one claim against four verdicts — matched, author_claim, mismatch and "
                "not_found — with the deciding sentence and a locator line.",
        ),
    },
    "xhs_cover": {
        "zh": dict(
            eyebrow="本地文献知识库",
            wordmark="kb-rag",
            badge="开源 · MIT",
            title=["论文里那句话，", "到底在哪一页？"],
            sub=["问自己的 PDF，答案带章节、", "页码和 DOI。"],
            card_label="答案 · ANSWER",
            quote=["Nucleation is dominated by grain", "boundaries and surface defects."],
            meta1="Author A; Author B · 2024 · Carbon",
            meta2="§Results · p.4 · DOI 10.5555/12345678",
            tags=["本机运行 · 不上传", "页码 + DOI", "开源 MIT"],
            foot="248 篇 · 20,760 块 · 检索 0.33 秒（本机实测）",
            note="示意 · 占位数据",
            alt="小红书封面：论文里那句话，到底在哪一页？kb-rag 问自己的 PDF，答案带章节、页码和 DOI。",
        ),
        "en": dict(
            eyebrow="LOCAL LITERATURE RAG",
            wordmark="kb-rag",
            badge="open source · MIT",
            title=["Which paper?", "Which page?"],
            sub=["Ask your own PDFs. Every answer", "keeps its section, page and DOI."],
            card_label="ANSWER",
            quote=["Nucleation is dominated by grain", "boundaries and surface defects."],
            meta1="Author A; Author B · 2024 · Carbon",
            meta2="§Results · p.4 · DOI 10.5555/12345678",
            tags=["runs locally", "page + DOI", "open source"],
            foot="248 papers · 20,760 chunks · 0.33 s search (measured)",
            note="illustrative data",
            alt="Xiaohongshu cover: Which paper? Which page? kb-rag answers from your own PDFs "
                "with section, page and DOI.",
        ),
    },
}


# ------------------------------------------------------------------ 第二批文案
# 发布 banner / 界面示意 / 小红书套图 02–08。
COPY.update({
    "release": {
        "zh": dict(
            eyebrow="RELEASE · {version}",
            title="本地文献 RAG，{version}。",
            sub="真实插图、引用块 v3、入库实时进度与 kb_library。",
            items=[
                ("真实插图进回复", "figures 表 · 按路径取图，不占上下文 token"),
                ("输出格式 v3", "引用块 + [n] 参考文献，元数据一条一行"),
                ("入库进度 + kb_library", "按领域分目录树，catalog.html 里 DOI 可点"),
            ],
            plate_top="RELEASE",
            plate_label="kb-rag",
            foot="老库免重灌 · npx dsh-kb-rag install · MIT",
            alt="kb-rag {version} 发布：真实插图、引用块 v3、入库实时进度与 kb_library。",
        ),
        "en": dict(
            eyebrow="RELEASE · {version}",
            title="Local literature RAG, {version}.",
            sub="Real figures, citation blocks v3, live ingest progress and kb_library.",
            items=[
                ("Figures in the reply", "figures table · read from a path, zero context tokens"),
                ("Output format v3", "citation blocks + [n] references, one entry per line"),
                ("Live progress + kb_library", "domain folder tree with a clickable DOI catalog"),
            ],
            plate_top="RELEASE",
            plate_label="kb-rag",
            foot="existing libraries need no rebuild · npx dsh-kb-rag install · MIT",
            alt="kb-rag {version} release: real figures, citation blocks v3, live ingest "
                "progress and kb_library.",
        ),
    },
    "ui_chat": {
        "zh": dict(
            eyebrow="DSH · 工具卡片",
            title="对话里，证据是长这样的。",
            sub="调用中的进度、返回的来源卡、核对卡——同一套视觉。",
            window="DSH · 会话",
            card1_tag="kb_search · 调用中",
            card1_query="检索中：graphene nucleation on copper surface treatment",
            card1_status="深度检索：精排 + 引文链… 已等待 3s",
            card2_tag="kb_search · 返回",
            card2_head="kb-rag 访问文献 · 3 篇",
            card2_sub="深度检索 · 混合检索 · 检索 412 ms · 精排 280 ms · 缓存命中",
            sources=[
                ("[1]", "Chemical vapour deposition of graphene on copper substrates",
                 "Carbon 2024 · Author A · §Results · p.4"),
                ("[2]", "Raman spectroscopy of graphene layers",
                 "Phys. Rev. B 2005 · Author E · §Body · p.2"),
                ("[3]", "Nucleation and growth of graphene on transition metals",
                 "Carbon 2010 · Author C · §Introduction · p.1"),
            ],
            card3_tag="kb_verify · 返回",
            card3_head="kb-rag 核对原文 · 2 篇",
            card3_sub="428 ms · 核对 3 条 claim · 涉及 2 篇原文",
            claims=[
                ("[1]", "Growth, twinning and etch figures of graphene", "1993 · §Methods"),
                ("[2]", "Surface treatment and nucleation density in CVD graphene",
                 "2025 · §Abstract"),
            ],
            callouts=[
                ("01", "调用中", "淡蓝底 + 左侧蓝条：显示检索阶段和实际等待。"),
                ("02", "返回", "来源卡：标题、作者·年·刊、章节、页码、DOI。"),
                ("03", "核对", "kb_verify 走同一张卡：claim 数、原文篇数、耗时。"),
            ],
            foot="示意 · 数据为占位（石墨烯示例）",
            alt="DSH 对话里的三张 kb-rag 工具卡：调用中的进度、返回的来源卡、kb_verify 核对卡。",
        ),
        "en": dict(
            eyebrow="DSH · TOOL CARDS",
            title="What evidence looks like in the chat.",
            sub="A progress card, a source card and a verify card — one visual language.",
            window="DSH · chat",
            card1_tag="kb_search · running",
            card1_query="Searching: graphene nucleation on copper surface treatment",
            card1_status="Deep search: rerank + citation chain… 3s elapsed",
            card2_tag="kb_search · result",
            card2_head="kb-rag · 3 papers",
            card2_sub="deep · hybrid · retrieve 412 ms · rerank 280 ms · cache hit",
            sources=[
                ("[1]", "Chemical vapour deposition of graphene on copper substrates",
                 "Carbon 2024 · Author A · §Results · p.4"),
                ("[2]", "Raman spectroscopy of graphene layers",
                 "Phys. Rev. B 2005 · Author E · §Body · p.2"),
                ("[3]", "Nucleation and growth of graphene on transition metals",
                 "Carbon 2010 · Author C · §Introduction · p.1"),
            ],
            card3_tag="kb_verify · result",
            card3_head="kb-rag verify · 2 passages",
            card3_sub="428 ms · 3 claims · 2 passages",
            claims=[
                ("[1]", "Growth, twinning and etch figures of graphene", "1993 · §Methods"),
                ("[2]", "Surface treatment and nucleation density in CVD graphene",
                 "2025 · §Abstract"),
            ],
            callouts=[
                ("01", "Progress", "Blue tint and a left bar: the stage and the wait time."),
                ("02", "Sources", "Title, author · year · journal, section, page, DOI."),
                ("03", "Verify", "kb_verify uses the same card: claims, passages, timing."),
            ],
            foot="illustrative · graphene placeholder data",
            alt="Three kb-rag tool cards in a DSH conversation: progress, source card and "
                "kb_verify card.",
        ),
    },
    "ui_answer": {
        "zh": dict(
            eyebrow="HTML · 答案页",
            title="打开浏览器，就是一份能打印的报告。",
            sub="compare 模板：结论、对比表、数值条、来源区在同一份自包含 HTML 里。",
            window="kb-answer · 自包含 HTML",
            rail_title="知识库答案页",
            nav=["01 对比表", "02 数值对比", "03 读表说明"],
            meta=[("检索", "deep"), ("耗时", "1480 ms"), ("渲染", "静态 HTML")],
            page_eyebrow="文献检索汇总 · COMPARISON",
            page_title="表面处理对铜箔石墨烯成核的影响",
            page_sub="横向对比：主要结论 → 对比表 → 数值对比 → 读表说明",
            tags=["命中 3 块", "1480 ms", "精排 bge-reranker-base"],
            summary_title="00 结论摘要",
            summary_text="文献报道表面处理能把成核密度改变约一到两个数量级；电抛光与氧气预处理都倾向于更少、更大的畴，两者合用通常最低。",
            table_title="01 对比表",
            table_head=["预处理方式", "成核密度 (cm^{-2})", "双层占比", "单层覆盖率"],
            table_rows=[
                ["机械抛光", "10^{5}–10^{6}", "较高", "80–90%"],
                ["电抛光", "10^{4}–10^{5}", "中等", "90–95%"],
                ["氧气预处理", "10^{4}–10^{5}", "较低", "95–97%"],
                ["氧气 + 电抛光", "10^{3}–10^{4}", "最低", "可达约 99%（文献）"],
            ],
            foot="由 kb-rag 引擎确定性渲染 · 检索 1.5 s · 渲染 2 ms · 示意占位数据",
            alt="kb-rag 生成的 compare 模板 HTML 报告页：左侧目录，右侧结论摘要、对比表、数值条与来源。",
        ),
        "en": dict(
            eyebrow="HTML · ANSWER PAGE",
            title="Open it in a browser. Print it like a report.",
            sub="Compare template: takeaway, table, value bars and sources in one "
                "self-contained HTML file.",
            window="kb-answer · self-contained HTML",
            rail_title="KB answer page",
            nav=["01 Comparison", "02 Value bars", "03 Reading notes"],
            meta=[("retrieval", "deep"), ("time", "1480 ms"), ("render", "static HTML")],
            page_eyebrow="RETRIEVAL SUMMARY · COMPARISON",
            page_title="Surface treatment and graphene nucleation on copper",
            page_sub="Comparison: takeaway → table → value bars → reading notes",
            tags=["3 chunks", "1480 ms", "rerank bge-reranker-base"],
            summary_title="00 Summary",
            summary_text="Reported treatments shift nucleation density by about one to two "
                         "orders of magnitude; electropolishing and oxygen pre-treatment both "
                         "favour fewer, larger domains.",
            table_title="01 Comparison",
            table_head=["Pre-treatment", "Nucleation density (cm^{-2})", "Bilayer share",
                        "Monolayer coverage"],
            table_rows=[
                ["Mechanical polish", "10^{5}–10^{6}", "high", "80–90%"],
                ["Electropolish", "10^{4}–10^{5}", "medium", "90–95%"],
                ["Oxygen pre-treatment", "10^{4}–10^{5}", "low", "95–97%"],
                ["Oxygen + electropolish", "10^{3}–10^{4}", "lowest", "up to ~99% (reported)"],
            ],
            foot="rendered deterministically by the kb-rag engine · 1.5 s retrieval · "
                 "2 ms render · sample data",
            alt="A compare-template HTML answer page generated by kb-rag: a rail with contents, "
                "a summary, a comparison table, value bars and sources.",
        ),
    },
    "xhs_pain": {
        "zh": dict(
            no="02 / 08", tag="痛点 · WHY", title=["综述卡壳，", "多半是这三个问题"],
            problems=[
                ("记得那个数，不记得哪篇哪页", "翻半天 PDF，最后靠印象写。"),
                ("想和 PDF 聊天，得先上传", "云端工具把便利建立在“把论文传出去”。"),
                ("引用链一断，只能重搜", "这篇引了谁、谁引了它，接不上。"),
            ],
            punch="这不是记性问题，是检索问题。",
            alt="小红书第二张：综述卡壳的三个问题——记不住页码、上传云端、引用链断裂。",
        ),
        "en": dict(
            no="02 / 08", tag="WHY", title=["Review writing stalls", "for three reasons"],
            problems=[
                ("You remember the number, not the page",
                 "Half an hour of scrolling, then you write from memory."),
                ("Chatting with a PDF means uploading it",
                 "Cloud tools trade convenience for your library."),
                ("When the chain breaks, you search again",
                 "Who did this paper cite — and who cites it?"),
            ],
            punch="It's not a memory problem. It's a retrieval problem.",
            alt="Xiaohongshu card 2: three reasons review writing stalls — lost pages, uploads, "
                "broken citation chains.",
        ),
    },
    "xhs_what": {
        "zh": dict(
            no="03 / 08", tag="它是什么 · WHAT", title=["把 PDF 文件夹，", "变成能追问的知识库"],
            steps=[
                ("PDF · Zotero", "你的文库"),
                ("解析 + 切块", "章节感知，不是字符窗口"),
                ("SQLite + 本地向量", "一个文件，可备份可删"),
                ("带出处的答案", "章节 · 页码 · DOI"),
            ],
            foot="第一次下载约 1.15 GiB 本地模型；之后检索和入库都能离线。",
            alt="小红书第三张：PDF 文件夹变成可追问的本地知识库的四步流程。",
        ),
        "en": dict(
            no="03 / 08", tag="WHAT", title=["Turn a folder of PDFs", "into a library you can ask"],
            steps=[
                ("PDF · Zotero", "your library"),
                ("Parse + chunk", "section-aware, not character windows"),
                ("SQLite + local vectors", "one file, easy to back up"),
                ("Answers with sources", "section · page · DOI"),
            ],
            foot="One 1.15 GiB local model download; offline after that.",
            alt="Xiaohongshu card 3: a four-step flow turning a PDF folder into a local "
                "library you can ask.",
        ),
    },
    "xhs_ask": {
        "zh": dict(
            no="04 / 08", tag="功能 01 · ASK", title=["一句话，", "问遍整个文库"],
            query="铜基底 CVD 石墨烯，做了哪些预处理？",
            card_head="kb-rag 访问文献 · 3 篇",
            card_sub="深度检索 · 混合检索 · 检索 412 ms · 精排 280 ms",
            sources=[
                ("[1]", "Chemical vapour deposition of graphene on copper substrates",
                 "Carbon 2024 · Author A · §Results · p.4"),
                ("[2]", "Raman spectroscopy of graphene layers",
                 "Phys. Rev. B 2005 · Author E · §Body · p.2"),
                ("[3]", "Nucleation and growth of graphene on transition metals",
                 "Carbon 2010 · Author C · §Introduction · p.1"),
            ],
            foot="quick 0.33–0.38 s · deep 1.4–1.9 s（本机实测）",
            alt="小红书第四张：一句话问遍文库，返回三篇带章节、页码和 DOI 的来源卡。",
        ),
        "en": dict(
            no="04 / 08", tag="01 · ASK", title=["One question,", "the whole library"],
            query="What pre-treatments were used for CVD graphene on copper?",
            card_head="kb-rag · 3 papers",
            card_sub="deep · hybrid · retrieve 412 ms · rerank 280 ms",
            sources=[
                ("[1]", "Chemical vapour deposition of graphene on copper substrates",
                 "Carbon 2024 · Author A · §Results · p.4"),
                ("[2]", "Raman spectroscopy of graphene layers",
                 "Phys. Rev. B 2005 · Author E · §Body · p.2"),
                ("[3]", "Nucleation and growth of graphene on transition metals",
                 "Carbon 2010 · Author C · §Introduction · p.1"),
            ],
            foot="quick 0.33–0.38 s · deep 1.4–1.9 s (measured)",
            alt="Xiaohongshu card 4: one question across the whole library, three source cards "
                "with section, page and DOI.",
        ),
    },
    "xhs_verify": {
        "zh": dict(
            no="05 / 08", tag="功能 02 · VERIFY", title=["是实测，", "还是转引？"],
            claim_label="CLAIM · 待核对",
            claim=["氧等离子体预处理把成核密度", "降低 1–2 个数量级"],
            verdicts=[
                ("matched", "原句直接支持这个数"),
                ("author_claim", "只是作者推断，不是实测"),
                ("mismatch", "同单位数值对不上"),
                ("not_found", "库里没有这句话"),
            ],
            punch="写进论文、标书、组会的数字，先过这一道。",
            alt="小红书第五张：kb_verify 的四种判定——matched、author_claim、mismatch、not_found。",
        ),
        "en": dict(
            no="05 / 08", tag="02 · VERIFY", title=["Measured,", "or quoted?"],
            claim_label="CLAIM",
            claim=["Oxygen plasma pre-treatment lowers", "nucleation density by 1–2 orders"],
            verdicts=[
                ("matched", "The sentence states it."),
                ("author_claim", "Author's inference, not a measurement."),
                ("mismatch", "Numbers disagree in the same unit."),
                ("not_found", "Not in the library."),
            ],
            punch="Check every number before it goes into a paper or a slide.",
            alt="Xiaohongshu card 5: the four kb_verify verdicts — matched, author_claim, "
                "mismatch, not_found.",
        ),
    },
    "xhs_chain": {
        "zh": dict(
            no="06 / 08", tag="功能 03 · CITATIONS", title=["顺着参考文献，", "把库补全"],
            evidence_label="证据段落 · 论文 A",
            evidence=["Nucleation is dominated by grain", "boundaries and surface defects."],
            markers=["4", "7"],
            rows=[
                ("Ref 4", "库内 · p.4", "已经在库里，带自己的页码"),
                ("Ref 7", "库外 · 补库线索", "kb_fetch 补进来，下一轮可查"),
            ],
            loop="每一轮补进来的文献，都会把它的参考文献带进下一轮。",
            foot="引文链 · 循环补库",
            alt="小红书第六张：证据段落引用 [4] 与 [7]，库内直接打开、库外补库后进入下一轮。",
        ),
        "en": dict(
            no="06 / 08", tag="03 · CITATIONS", title=["Follow the references,", "and fill the gaps"],
            evidence_label="EVIDENCE · paper A",
            evidence=["Nucleation is dominated by grain", "boundaries and surface defects."],
            markers=["4", "7"],
            rows=[
                ("Ref 4", "in library · p.4", "Open it with its own page number"),
                ("Ref 7", "not in library", "Fetch it, then search again"),
            ],
            loop="Every paper you add brings its own reference list into the next round.",
            foot="citation chain · fetch and grow",
            alt="Xiaohongshu card 6: an evidence passage cites [4] and [7]; one is local, the "
                "other becomes a fetch-and-search-again loop.",
        ),
    },
    "xhs_output": {
        "zh": dict(
            no="07 / 08", tag="功能 04 · FIGURES", title=["组会要的图，", "别截图"],
            fig_label="Fig. 2 · 原图 + 图注",
            fig_caption="Graphene domains on copper after oxygen pre-treatment",
            report_label="compare · 自包含 HTML",
            report_lines=["结论摘要", "对比表", "数值条", "来源区"],
            foot="图按路径读盘，不占上下文 token。",
            alt="小红书第七张：命中论文插图时直接返回原图和图注，答案还能变成自包含 HTML 报告。",
        ),
        "en": dict(
            no="07 / 08", tag="04 · FIGURES", title=["Don't screenshot.", "Pull the figure."],
            fig_label="Fig. 2 · original + caption",
            fig_caption="Graphene domains on copper after oxygen pre-treatment",
            report_label="compare · self-contained HTML",
            report_lines=["Summary", "Comparison", "Value bars", "Sources"],
            foot="Figures are read from disk — zero context tokens.",
            alt="Xiaohongshu card 7: figures come back as originals with captions, and answers "
                "become self-contained HTML reports.",
        ),
    },
    "xhs_cta": {
        "zh": dict(
            no="08 / 08", tag="开始用 · INSTALL", title=["装一次，", "论文不上传"],
            steps=[
                ("DSH", "设置 → 插件 → 搜索 kb-rag → 安装 1.7.2"),
                ("Codex / Claude Code", "npx dsh-kb-rag install --agent codex|claude-code"),
                ("你的库", "一个 SQLite 文件，可备份、可复制、可删除"),
            ],
            punch="本地运行 · 不上传 · 无 API 费用",
            repo="github.com/Breeze136/dsh-kb-rag",
            foot="MIT · 开源",
            alt="小红书第八张：安装入口三步——DSH 插件、npx 命令、一个 SQLite 文件结束。",
        ),
        "en": dict(
            no="08 / 08", tag="INSTALL", title=["Install once.", "Nothing uploaded."],
            steps=[
                ("DSH", "Settings → Plugins → search kb-rag → install 1.7.2"),
                ("Codex / Claude Code", "npx dsh-kb-rag install --agent codex|claude-code"),
                ("Your library", "one SQLite file — back it up, copy it, delete it"),
            ],
            punch="runs locally · nothing uploaded · no API cost",
            repo="github.com/Breeze136/dsh-kb-rag",
            foot="MIT · open source",
            alt="Xiaohongshu card 8: three ways to install — DSH plugin, npx command, one "
                "SQLite library file.",
        ),
    },
    "motion": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="回答是怎么长出来的。",
            sub="一次检索 → 证据 → 带页码的答案",
            window="DSH · 会话",
            query="铜基底 CVD 石墨烯，做了哪些预处理？",
            progress_tag="kb_search · 调用中",
            progress_query="检索中：graphene nucleation on copper surface treatment",
            progress_status="深度检索：精排 + 引文链… 已等待 3s",
            card_tag="kb_search · 返回",
            card_time="1.9 s",
            answer_label="答案",
            answer_prefix="氧等离子体预处理能",
            answer_hi="显著降低成核密度",
            answer_suffix="。",
            sources_head="知识库来源 Top-3",
            sources=[
                ("[1]", "Chemical vapour deposition of graphene on copper substrates",
                 "Carbon 2024 · Author A · §Results · p.4"),
                ("[2]", "Raman spectroscopy of graphene layers",
                 "Phys. Rev. B 2005 · Author E · §Body · p.2"),
                ("[3]", "Nucleation and growth of graphene on transition metals",
                 "Carbon 2010 · Author C · §Introduction · p.1"),
            ],
            verify_tag="kb_verify · matched",
            verify_text="428 ms · 3 条 claim · 2 篇原文",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画示意：一句话检索，进度条走完，来源卡逐条出现，答案句逐字写出并挂上 [1]，最后出现核对行。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="How an answer takes shape.",
            sub="one search → evidence → an answer with a page",
            window="DSH · chat",
            query="Pre-treatments used for CVD graphene on copper?",
            progress_tag="kb_search · running",
            progress_query="Searching: graphene nucleation on copper surface treatment",
            progress_status="Deep search: rerank + citation chain… 3s elapsed",
            card_tag="kb_search · result",
            card_time="1.9 s",
            answer_label="ANSWER",
            answer_prefix="Oxygen plasma pre-treatment ",
            answer_hi="lowers nucleation density",
            answer_suffix=".",
            sources_head="Top-3 sources",
            sources=[
                ("[1]", "Chemical vapour deposition of graphene on copper substrates",
                 "Carbon 2024 · Author A · §Results · p.4"),
                ("[2]", "Raman spectroscopy of graphene layers",
                 "Phys. Rev. B 2005 · Author E · §Body · p.2"),
                ("[3]", "Nucleation and growth of graphene on transition metals",
                 "Carbon 2010 · Author C · §Introduction · p.1"),
            ],
            verify_tag="kb_verify · matched",
            verify_text="428 ms · 3 claims · 2 passages",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: one question, the progress bar completes, source cards appear "
                "one by one, the answer sentence is written out with [1], then the verify line.",
        ),
    },
    "motion_ingest": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="把一整个文件夹，丢进对话。",
            sub="一句入库指令 → 解析切块 → 本地嵌入 → 完成",
            window="DSH · 会话",
            placeholder="输入消息…",
            send_hint="Enter 发送",
            prompt="把 D:/your-papers 里新增的 PDF 入库，重复的跳过，坏的记下来，别中断。",
            prompt_v="把 D:/your-papers 里的 PDF 入库，重复跳过，坏的记下。",
            prompt_v_lines=["把 D:/your-papers 里的 PDF 入库，", "重复跳过，坏的记下。"],
            assistant1="开始入库：解析 → 切块 → 本地嵌入。",
            card_tag="kb_ingest · 入库",
            status_running="运行中",
            status_done="完成",
            stage1="解析 + 切块",
            stage2="本地嵌入",
            stage3="入库完成",
            counts=["54 / 120", "108 / 120", "120 / 120"],
            files=[
                "正在处理：Author A 2024 - CVD graphene on copper.pdf",
                "正在处理：Author C 2010 - Nucleation and growth on transition metals.pdf",
                "写入 SQLite · 提交完成",
            ],
            stats1=[("新增", "60"), ("分块", "1,540"), ("跳过重复", "8"), ("坏文件", "1")],
            stats2=[("新增", "84"), ("分块", "2,160"), ("跳过重复", "12"), ("坏文件", "1")],
            summary="库内 318 篇 · 20,760 块 · 耗时 2 分 17 秒（示意）",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画演示：在对话输入入库提示词，kb_ingest 卡片显示解析、切块、本地嵌入的进度，"
                "最后给出新增、分块、跳过重复与坏文件统计。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="Drop a whole folder into the chat.",
            sub="one ingest prompt → parse → chunk → embed → done",
            window="DSH · chat",
            placeholder="Message…",
            send_hint="Enter to send",
            prompt="Ingest the new PDFs in D:/your-papers; skip duplicates, log broken files, don't stop.",
            prompt_v="Ingest D:/your-papers; skip duplicates, log broken files.",
            prompt_v_lines=["Ingest D:/your-papers; skip duplicates,", "log broken files."],
            assistant1="Starting: parse → chunk → embed locally.",
            card_tag="kb_ingest · ingest",
            status_running="running",
            status_done="done",
            stage1="Parse + chunk",
            stage2="Local embeddings",
            stage3="Ingest done",
            counts=["54 / 120", "108 / 120", "120 / 120"],
            files=[
                "Processing: Author A 2024 - CVD graphene on copper.pdf",
                "Processing: Author C 2010 - Nucleation and growth on transition metals.pdf",
                "Writing SQLite · commit done",
            ],
            stats1=[("added", "60"), ("chunks", "1,540"), ("duplicates", "8"), ("broken", "1")],
            stats2=[("added", "84"), ("chunks", "2,160"), ("duplicates", "12"), ("broken", "1")],
            summary="library now 318 papers · 20,760 chunks · 2 min 17 s (sample)",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: an ingest prompt in the chat; a kb_ingest card shows parse, chunk "
                "and local embedding progress, then added, chunks, duplicates and broken-file counts.",
        ),
    },
    "motion_verify": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="这句话，是实测还是转引？",
            sub="喂进一句 claim → 四种判定 → 决定结论的原句",
            window="DSH · 会话",
            prompt="这句话是作者实测，还是转引？",
            assistant="核对一下：喂进 claim，返回判定和原句。",
            card_tag="kb_verify · 核对",
            card_status="428 ms",
            claim_label="CLAIM · 待核对",
            claim="氧等离子体预处理把成核密度降低 1–2 个数量级",
            verdicts=[
                ("matched", "原句直接支持这个数"),
                ("author_claim", "只是作者推断，不是实测"),
                ("mismatch", "同单位数值对不上"),
                ("not_found", "库里没有这句话"),
            ],
            evidence_label="[1] EVIDENCE · 决定结论的原句",
            evidence="Nucleation is dominated by grain boundaries and surface defects.",
            locator="Author A · 2024 · Carbon · §Results · p.4",
            result="结论：author_claim · 作者推断，不是实测",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画演示：把一句 claim 喂给 kb_verify，四种判定依次出现，author_claim 被高亮，"
                "并给出决定结论的原句与 locator。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="Measured, or quoted?",
            sub="one claim → four verdicts → the sentence that decides it",
            window="DSH · chat",
            prompt="Was this measured by the authors, or quoted?",
            assistant="Checking the claim against the library.",
            card_tag="kb_verify · verify",
            card_status="428 ms",
            claim_label="CLAIM",
            claim="Oxygen plasma pre-treatment lowers nucleation density by 1–2 orders",
            verdicts=[
                ("matched", "The sentence states it."),
                ("author_claim", "Author's inference, not a measurement."),
                ("mismatch", "Numbers disagree in the same unit."),
                ("not_found", "Not in the library."),
            ],
            evidence_label="[1] EVIDENCE · the sentence that decides it",
            evidence="Nucleation is dominated by grain boundaries and surface defects.",
            locator="Author A · 2024 · Carbon · §Results · p.4",
            result="Verdict: author_claim — the author's inference, not a measurement",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: a claim is passed to kb_verify; the four verdicts appear, "
                "author_claim is highlighted, and the deciding sentence and locator are shown.",
        ),
    },
    "motion_figures": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="组会要的图，别截图。",
            sub="命中插图 → 原图 + 图注 → 直接贴进回复",
            window="DSH · 会话",
            prompt="把 Fig. 2 的原图给我，连同图注。",
            assistant="命中这篇论文的 Fig. 2，原图按路径取。",
            card_tag="kb_figures · 插图",
            card_status="1 张",
            fig_label="[1] FIGURE · 原图",
            fig_title_lines=["Graphene domains on copper", "after oxygen pre-treatment"],
            fig_meta="Author A · 2024 · Carbon · Fig. 2 · p.7",
            fig_caption="Fig. 2 · Graphene domains on copper after oxygen pre-treatment",
            md="![Fig. 2 · graphene domains](figures/12/fig-2.png)",
            note="图在入库时裁好；回复里只传路径，不占上下文 token。",
            result="图注跟着图走，不截图、不糊。",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画演示：命中论文插图后，原图与图注一起返回，并给出现成的 markdown 行。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="Figures, not screenshots.",
            sub="hit a figure → original + caption → paste into the reply",
            window="DSH · chat",
            prompt="Give me the original Fig. 2, with its caption.",
            assistant="Hit Fig. 2 in this paper; the original is read from a path.",
            card_tag="kb_figures · figures",
            card_status="1 figure",
            fig_label="[1] FIGURE · original",
            fig_title_lines=["Graphene domains on copper", "after oxygen pre-treatment"],
            fig_meta="Author A · 2024 · Carbon · Fig. 2 · p.7",
            fig_caption="Fig. 2 · Graphene domains on copper after oxygen pre-treatment",
            md="![Fig. 2 · graphene domains](figures/12/fig-2.png)",
            note="Figures are cropped at ingest; the reply only carries a path, not bytes.",
            result="The caption travels with the figure — no screenshots.",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: a figure query returns the original image with its caption and a "
                "ready-to-paste markdown line.",
        ),
    },
})


# ------------------------------------------------------------------ P0 动画（v2）
# 四条：原句证据 / 引文链 / 补库闭环 / 目录树。数字只作示意，发布前统一从 DATA 取。
COPY.update({
    "motion_evidence": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="答案里的数字，能回到原句。",
            sub="答案 → 原句 → 章节与页码",
            window="DSH · 会话",
            query="氧等离子体预处理把成核密度降低了多少？",
            card_tag="答案 · ANSWER",
            card_time="1.9 s",
            answer_prefix="降低约 ",
            answer_hi="1–2 个数量级",
            answer_suffix="，归因于表面缺陷密度下降。",
            ev_tag="[1] 原句 · EVIDENCE",
            context="上下文：成核由晶界与表面缺陷主导，预处理降低缺陷密度。",
            locator="Author A · 2024 · Carbon · §Results · p.4",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：答案里的数字高亮，点开 [1] 展开原句、上下文与章节页码。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="The sentence behind the number.",
            sub="answer → quote → section & page",
            window="DSH · chat",
            query="How much does oxygen plasma lower nucleation density?",
            card_tag="ANSWER",
            card_time="1.9 s",
            answer_prefix="About ",
            answer_hi="1–2 orders of magnitude",
            answer_suffix=", attributed to fewer surface defects.",
            ev_tag="[1] QUOTE · EVIDENCE",
            context="Context: nucleation is dominated by grain boundaries and surface defects.",
            locator="Author A · 2024 · Carbon · §Results · p.4",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: the number in the answer is highlighted; [1] opens the quote, "
                "its context and the section/page locator.",
        ),
    },
    "motion_chain": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="这篇引用了谁，又被谁引用。",
            sub="引文链两跳 → 关联文献",
            window="DSH · 会话",
            query="顺着这篇往下找。",
            seed_tag="种子文献 · SEED",
            seed_title="CVD graphene on copper",
            seed_meta="Author A · 2024 · Carbon",
            left_head="它引用 · 3 篇",
            left=[
                ("Surface pre-treatment of copper foils", "Author B · 2018 · Carbon"),
                ("Nucleation theory for 2D materials", "Author C · 2015 · Phys. Rev. B"),
                ("Layer-number mapping by Raman", "Author E · 2012 · ACS Nano"),
            ],
            right_head="引用它 · 2 篇",
            right=[
                ("Domain coalescence in monolayer films", "Author D · 2026 · Carbon"),
                ("Low-temperature growth on copper", "Author F · 2025 · J. Cryst. Growth"),
            ],
            related="主题相关 12 篇 · 高度相关 3 篇",
            cta="继续检索这一篇 →",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：种子文献向左展开它引用的三篇、向右展开引用它的两篇，并给出关联文献统计。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="Who it cites, and who cites it.",
            sub="two hops of citation chain → related papers",
            window="DSH · chat",
            query="Follow this one.",
            seed_tag="SEED PAPER",
            seed_title="CVD graphene on copper",
            seed_meta="Author A · 2024 · Carbon",
            left_head="Cites · 3",
            left=[
                ("Surface pre-treatment of copper foils", "Author B · 2018 · Carbon"),
                ("Nucleation theory for 2D materials", "Author C · 2015 · Phys. Rev. B"),
                ("Layer-number mapping by Raman", "Author E · 2012 · ACS Nano"),
            ],
            right_head="Cited by · 2",
            right=[
                ("Domain coalescence in monolayer films", "Author D · 2026 · Carbon"),
                ("Low-temperature growth on copper", "Author F · 2025 · J. Cryst. Growth"),
            ],
            related="12 related · 3 highly relevant",
            cta="Search this one →",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: a seed paper fans out to three papers it cites and two that cite "
                "it, with related-paper counts.",
        ),
    },
    "motion_gap": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="库里没有，不等于答不了。",
            sub="库内无 → 库外找 → 下载 → 入库 → 再查",
            window="DSH · 会话",
            query="2023 年以后，h-BN 衬底上长石墨烯有哪些工作？",
            steps=["库里没有", "库外找", "下载入库", "再查命中"],
            nohit_tag="kb_search · 检索",
            nohit="库内无相关资料",
            nohit_sub="最高相似度 0.21 · 低于阈值",
            nohit_hint="下一步：kb_web 找库外文献",
            web_tag="kb_web · 库外检索",
            web_sub="Crossref / OpenAlex / arXiv · 3 条候选",
            candidates=[
                ("h-BN templated epitaxy of graphene", "Author G · 2024 · Carbon", "crossref"),
                ("Remote epitaxy on h-BN", "Author H · 2025 · arXiv", "openalex"),
                ("Wafer-scale transfer of graphene", "Author I · 2023 · Carbon", "arxiv"),
            ],
            fetch_tag="kb_fetch · 下载并入库",
            fetch_size="4.2 MB",
            fetch_done="已入库 1 篇",
            retry_tag="kb_search · 再查",
            retry="命中 2 块 · 高度相关 1 篇",
            answer="2024 年那篇报告了 h-BN 上的单晶畴生长。",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：库内无命中，转去 kb_web 找库外候选，下载并入库一篇，再检索命中并作答。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="A gap in the library is not a dead end.",
            sub="no hit → web → fetch → ingest → search again",
            window="DSH · chat",
            query="Graphene on h-BN since 2023 — what has been reported?",
            steps=["No match", "Search wider", "Fetch + ingest", "Hit"],
            nohit_tag="kb_search · search",
            nohit="No match in the library",
            nohit_sub="top score 0.21 · below threshold",
            nohit_hint="Next: kb_web for outside papers",
            web_tag="kb_web · outside the library",
            web_sub="Crossref / OpenAlex / arXiv · 3 candidates",
            candidates=[
                ("h-BN templated epitaxy of graphene", "Author G · 2024 · Carbon", "crossref"),
                ("Remote epitaxy on h-BN", "Author H · 2025 · arXiv", "openalex"),
                ("Wafer-scale transfer of graphene", "Author I · 2023 · Carbon", "arxiv"),
            ],
            fetch_tag="kb_fetch · download + ingest",
            fetch_size="4.2 MB",
            fetch_done="1 paper ingested",
            retry_tag="kb_search · search again",
            retry="2 chunks hit · 1 highly relevant",
            answer="The 2024 paper reports single-domain growth on h-BN.",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: a library miss leads to kb_web candidates, a fetch and ingest, "
                "then a successful search and answer.",
        ),
    },
    "motion_tree": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="483 篇文献，自己长成一棵树。",
            sub="按领域分目录 → index.csv → 可搜索的目录页",
            window="DSH · 会话",
            pile_head="00-uncategorized",
            pile_count="未归类 17",
            tree_head="kb_library · 领域",
            domains=[("示例领域 A", "120"), ("示例领域 B", "150"),
                     ("示例领域 C", "120"), ("示例领域 D", "93")],
            index_head="index.csv",
            index_rows=["示例领域 A · growth · A 2024",
                        "示例领域 B · domains · D 2020",
                        "示例领域 C · thin-films · F 2021"],
            catalog_head="catalog.html",
            stats="落位 483 · 跳过 12 · 失败 0",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：未归类文献飞进四个领域目录，右侧生成 index.csv 与可搜索的 catalog 页面。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="483 papers, filed into a tree.",
            sub="domain folders → index.csv → searchable catalog",
            window="DSH · chat",
            pile_head="00-uncategorized",
            pile_count="17 unfiled",
            tree_head="kb_library · domains",
            domains=[("Sample field A", "120"), ("Sample field B", "150"),
                     ("Sample field C", "120"), ("Sample field D", "93")],
            index_head="index.csv",
            index_rows=["Sample A · growth · A 2024",
                        "Sample B · domains · D 2020",
                        "Sample C · thin-films · F 2021"],
            catalog_head="catalog.html",
            stats="placed 483 · skipped 12 · failed 0",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: unfiled papers fly into four domain folders while index.csv and "
                "a searchable catalog page appear on the right.",
        ),
    },
    "motion_quickdeep": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="同一个问题，两种深度。",
            sub="quick 0.3 s 给结论 · deep 1.8 s 带引文链",
            window="DSH · 会话",
            query="氧预处理怎么影响成核？",
            quick_tag="quick · 快速检索",
            quick_time="0.35 s",
            quick_answer="氧预处理降低成核密度，畴也更大。",
            quick_note="无精排 · 无引文链",
            deep_tag="deep · 深度检索",
            deep_time="1.8 s",
            deep_note="精排 + 引文链 + 关联文献",
            deep_rows=["成核密度 ↓ 1–2 个数量级", "畴尺寸 ↑ 约 2 倍", "与电抛光叠加最优"],
            conclusion="先快后深：一句话够用就别跑精排。",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：同一个问题，左侧 quick 0.35 秒给一句话，右侧 deep 1.8 秒给精排与引文链，最后收束到同一句结论。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="One question, two depths.",
            sub="quick 0.3 s · deep 1.8 s with citation chain",
            window="DSH · chat",
            query="How does pre-treatment affect nucleation?",
            quick_tag="quick · fast search",
            quick_time="0.35 s",
            quick_answer="Pre-treatment lowers nucleation density and enlarges domains.",
            quick_note="no rerank · no citation chain",
            deep_tag="deep · deep search",
            deep_time="1.8 s",
            deep_note="rerank + citation chain + related papers",
            deep_rows=["nucleation density ↓ 1–2 orders", "domain size ↑ about 2×",
                       "best with electropolishing"],
            conclusion="Fast first, deep when it matters.",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: the same question answered by quick search in 0.35 s and by "
                "deep search in 1.8 s with reranking and citation chain, converging on one answer.",
        ),
    },
    "motion_local": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="论文没有离开这台机器。",
            sub="断网也能查 · 0 上传 · 0 API 费用",
            window="DSH · 会话",
            online="在线",
            offline="离线",
            query="铜箔上 CVD 石墨烯的预处理？",
            hit1="Surface pre-treatment of copper foils",
            hit1_meta="Author B · 2018 · Carbon",
            hit2="Nucleation theory for 2D materials",
            hit2_meta="Author C · 2015 · Phys. Rev. B",
            kpis=["0 上传", "0 API 费用", "1.15 GiB 一次"],
            note="模型只下一次；之后检索、作答都在本机。",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：网络被断开后仍然检索命中，底部给出 0 上传、0 API 费用、模型只下一次三个数字。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="Your papers never leave this machine.",
            sub="works offline · 0 upload · 0 API cost",
            window="DSH · chat",
            online="online",
            offline="offline",
            query="Pre-treatment for CVD graphene on copper?",
            hit1="Surface pre-treatment of copper foils",
            hit1_meta="Author B · 2018 · Carbon",
            hit2="Nucleation theory for 2D materials",
            hit2_meta="Author C · 2015 · Phys. Rev. B",
            kpis=["0 upload", "0 API cost", "1.15 GiB once"],
            note="Models download once; every search and answer stays local.",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: with the network disconnected, search still returns hits; three "
                "figures show zero upload, zero API cost and a one-time model download.",
        ),
    },
    "motion_install": {
        "zh": dict(
            eyebrow="DSH · 实机演示",
            title="一条命令，装进你的宿主。",
            sub="DSH 插件 / Codex / Claude Code / 任意 MCP 宿主",
            window="终端 · install",
            cmd="npx dsh-kb-rag install --agent codex",
            steps=["Python 依赖", "插件注册", "会话技能", "本地模型"],
            states=["installed", "installed", "14 files", "ready"],
            result_head="codex mcp list",
            result="kb-rag … connected",
            tools="14 tools · 8 skills",
            note="哪一步失败就停在哪一步；模型没就绪不会报成功。",
            foot="示意 · 占位数据 · 手搓时间线",
            alt="动画：终端里一条安装命令，依赖、插件、技能、模型四步依次完成，最后宿主里显示 connected 与工具数。",
        ),
        "en": dict(
            eyebrow="DSH · LIVE DEMO",
            title="One command, into your host.",
            sub="DSH plugin / Codex / Claude Code / any MCP host",
            window="terminal · install",
            cmd="npx dsh-kb-rag install --agent codex",
            steps=["Python deps", "Plugin", "Skills", "Local models"],
            states=["installed", "installed", "14 files", "ready"],
            result_head="codex mcp list",
            result="kb-rag … connected",
            tools="14 tools · 8 skills",
            note="A failure stops at its step; models are never reported ready when they are not.",
            foot="illustrative · placeholder data · hand-built timeline",
            alt="Animated demo: one install command completes deps, plugin, skills and models, "
                "then the host lists kb-rag as connected with its tool count.",
        ),
    },
})


@lru_cache(maxsize=1)
def release_info():
    """当前包版本 + CHANGELOG 里的发布日期。版本只信 npm-package/package.json。"""
    root = Path(__file__).resolve().parents[2]
    version = "0.0.0"
    try:
        with open(root / "npm-package" / "package.json", encoding="utf-8") as fh:
            version = json.load(fh).get("version", version)
    except OSError:
        pass
    date = ""
    try:
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
        m = re.search(r"##\s*\[%s\]\s*—\s*(\d{4}-\d{2}-\d{2})" % re.escape(version), text)
        if m:
            date = m.group(1)
    except OSError:
        pass
    return version, date
