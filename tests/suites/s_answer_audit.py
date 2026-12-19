"""答案级审计（kb_verify 的 answer 模式）：查表 → 文档内定位 → 回读 → 规则判定。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import load_engine                                  # noqa: E402

SUITE = {"id": "answer-audit", "title": "回答级回读审计（kb_verify answer）",
         "tags": ["fast"], "needs_models": False}

ENTRY1 = {"title": "Graphene growth on copper", "authors": "Author A; Author B",
          "year": 2024, "journal": "Carbon", "doi": "10.5555/11111111"}
ENTRY2 = {"title": "Silver nanowire electrodes", "authors": "Author C",
          "year": 2022, "journal": "Nano Letters", "doi": "10.5555/22222222"}
Q0 = "Graphene monolayers were grown on copper foils at 1050 °C under a methane and hydrogen atmosphere."
Q1 = "A growth temperature of 1050 °C is expected to be optimal for monolayer growth."
Q2 = "Raman mapping shows a monolayer coverage of 98% across the copper foil."
Q3 = "The films showed no significant degradation after 30 days in air."
Q4 = "Annealing at 620 °C in air for 2 h produced silver nanowires."


def _build_kb(ctx, eng):
    kb = ctx.tmpdir("answer_audit_kb")
    db = eng.connect(str(kb))
    try:
        for did, title, authors, year, journal, doi, rel in [
            (1, "Graphene growth on copper", "Author A; Author B", 2024, "Carbon",
             "10.5555/11111111", "papers/a.pdf"),
            (2, "Silver nanowire electrodes", "Author C", 2022, "Nano Letters",
             "10.5555/22222222", "papers/b.pdf"),
        ]:
            p = kb / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"%PDF-1.4 stub")
            db.execute(
                "INSERT INTO docs(id,path,title,authors,year,journal,doi,kind,chunk_count,indexed_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)",
                (did, str(p), title, authors, year, journal, doi, "pdf", 5, 1.0),
            )
        for did, sec, seq, text in [
            (1, "Abstract", 0, Q0),
            (1, "Abstract", 1, Q1),
            (1, "Results", 2, Q2),
            (1, "Results", 3, Q3),
            (1, "Methods", 4, "Copper foils were annealed at 1050 °C in hydrogen for 30 min."),
            (2, "Results", 0, Q4),
        ]:
            db.execute(
                "INSERT INTO chunks(doc_id,section,weight,seq,text,page_start,page_end) "
                "VALUES(?,?,?,?,?,?,?)",
                (did, sec, 1.0, seq, text, 1, 1),
            )
        db.commit()
    finally:
        db.close()
    return kb


def _answer(eng, body, quote, meta="Author A · 2024 · Carbon · §Abstract · p.1",
            refs=None, stats=True, extra=""):
    block = eng._refs_block_md(refs if refs is not None else [ENTRY1])
    parts = [body, ""]
    if quote is not None:
        tail = ("（%s）" % meta) if meta else ""
        parts += ["> **[1]** ❝ %s%s" % (quote, tail), ""]
    if block:
        parts += [block, ""]
    if extra:
        parts += [extra, ""]
    parts.append("以上内容全部由 [kb-rag](https://github.com/Breeze136/dsh-kb-rag) 查询本地文献库中 2 篇文献整理。")
    if stats:
        parts.append("深度检索 · 混合检索 · 检索 1 ms · 库内 2 篇 · 本次访问 1 篇")
    return "\n".join(parts)


def _audit(eng, kb, answer, **kwargs):
    req = {"answer": answer, "kb_root": str(kb)}
    req.update(kwargs)
    return eng.cmd_verify(req)


def _codes(resp, group="checks"):
    out = {}
    if group == "checks":
        for c in resp.get("checks") or []:
            for f in c.get("findings") or []:
                out[f["code"]] = out.get(f["code"], 0) + 1
    else:
        for f in resp.get(group) or []:
            out[f["code"]] = out.get(f["code"], 0) + 1
    return out


def run(ctx):
    eng = load_engine("kbe_answer_audit")
    kb = _build_kb(ctx, eng)

    clean = _answer(eng, "Graphene monolayers are grown on copper at 1050 °C under methane and hydrogen¹.", Q0)
    r = _audit(eng, kb, clean)
    ctx.check("合规答案：audit 模式 + 0 fail / PASS",
              r.get("mode") == "answer" and r.get("summary", {}).get("verdict") == "pass"
              and r.get("summary", {}).get("fail") == 0
              and any(c.get("locate", {}).get("kind") == "exact" for c in r.get("checks", [])),
              r.get("summary"))
    ctx.check("合规答案：section 深度读到同节两块、字段齐全",
              r["checks"][0]["context"]["blocks"] == 2
              and r["checks"][0]["resolved"]["doc_id"] == 1
              and r["checks"][0]["locate"]["seq"] == 0,
              r["checks"][0])
    ctx.check("report_md 可读（表格 + 结论 + 逐字命中）",
              "## 信息验证" in r.get("report_md", "") and "逐字命中" in r.get("report_md", "")
              and "（PASS）" in r.get("report_md", ""))

    rd = _audit(eng, kb, clean, depth="doc")
    ctx.check("depth=doc 读到该篇全部 5 块", rd["checks"][0]["context"]["blocks"] == 5,
              rd["checks"][0]["context"])

    edited = _answer(eng, "Graphene monolayers were grown on copper at 1050 °C¹.",
                     "Graphene monolayers was grown on copper foils at 1050 °C under a methane and hydrogen atmosphere.")
    r = _audit(eng, kb, edited)
    c = _codes(r)
    ctx.check("quote_edited：改一个词被抓到，且不重复报 quote_absent",
              c.get("quote_edited") == 1 and not c.get("quote_absent"),
              (c, r["checks"][0]["locate"]))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers were grown at 650 °C¹.", Q0))
    ctx.check("number_absent：650 °C 不在本篇", _codes(r).get("number_absent") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "The films showed significant degradation after 30 days in air¹.", Q3,
                                meta="Author A · 2024 · Carbon · §Results · p.1"))
    ctx.check("polarity_flip：原文 no significant degradation 被写成肯定",
              _codes(r).get("polarity_flip") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "A growth temperature of 1050 °C is optimal for monolayer growth¹.", Q1))
    ctx.check("inference_leak：原文 expected 推断被写成实测",
              _codes(r).get("inference_leak") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Graphene was grown at 1050 °C¹.", Q0))
    ctx.check("condition_dropped：回答丢了气氛与衬底两个条件槽",
              _codes(r).get("condition_dropped") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C, which is the best method¹.",
                                Q0))
    ctx.check("claim_overreach：回答用最优/必须类措辞但原文没有",
              _codes(r).get("claim_overreach") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.", Q0,
                                meta=""))
    ctx.check("cite_missing：引用块缺作者与年份（info）",
              _codes(r, "format").get("cite_missing") == 1, _codes(r, "format"))

    no_ref_quote = "> **[1]** ❝ %s（Author A · 2024 · Carbon · §Abstract）" % Q0
    no_ref_ans = ("Graphene monolayers are grown on copper at 1050 °C¹.\n\n" + no_ref_quote +
                  "\n\n以上内容全部由 [kb-rag](https://github.com/Breeze136/dsh-kb-rag) 查询本地文献库中 2 篇文献整理。\n"
                  "深度检索 · 混合检索 · 检索 1 ms · 库内 2 篇 · 本次访问 1 篇")
    r = _audit(eng, kb, no_ref_ans)
    ctx.check("no_ref_block：有引用块但缺参考文献块",
              _codes(r, "format").get("no_ref_block") == 1, _codes(r, "format"))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C [1].", Q0))
    ctx.check("bracket_citation：正文使用 [n] 而非上标",
              _codes(r, "format").get("bracket_citation") == 1, _codes(r, "format"))

    unknown = dict(ENTRY1)
    unknown["doi"] = "10.5555/99999999"
    unknown["title"] = "Unknown reference not in library"
    unknown["authors"] = "Nobody X"
    unknown["year"] = 1999
    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.", Q0,
                                refs=[unknown]))
    ctx.check("ref_unresolved：参考文献 DOI/题名在库内查不到",
              _codes(r, "integrity").get("ref_unresolved") == 1, _codes(r, "integrity"))

    no_data = ("根据现有资料无法回答：库内无相关资料。\n\n"
               "以上内容全部由 [kb-rag](https://github.com/Breeze136/dsh-kb-rag) 查询本地文献库中 2 篇文献整理。\n"
               "深度检索 · 混合检索 · 检索 1 ms · 库内 2 篇 · 本次访问 1 篇")
    r = _audit(eng, kb, no_data)
    ctx.check("无资料声明：不因缺参考文献块判 fail，记 no_data_declared(info)",
              _codes(r, "format").get("no_data_declared") == 1
              and _codes(r, "format").get("no_ref_block", 0) == 0
              and r.get("summary", {}).get("verdict") == "pass",
              (r.get("summary"), _codes(r, "format")))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.", Q0,
                                meta="Author A · 2024 · Carbon · §Methods · p.1"))
    ctx.check("section_drift：引用块写 Methods、实际在 Abstract",
              _codes(r).get("section_drift") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Silver nanowires form¹.", Q4, refs=[ENTRY1],
                                meta="Author A · 2024 · Carbon · §Results"))
    ctx.check("misattributed：引文来自 doc2、编号指向 doc1",
              _codes(r).get("misattributed") == 1, _codes(r))

    graft_quote = Q0[:-1] + ", and annealing at 620 °C in air for 2 h produced silver nanowires."
    r = _audit(eng, kb, _answer(eng, "Graphene was grown on copper at 1050 °C¹.", graft_quote))
    ctx.check("quote_grafted：18 字符片段来自他篇",
              _codes(r).get("quote_grafted") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.",
                                Q0 + " " + Q2))
    ctx.check("quote_spliced：同一篇的 Abstract 与 Results 被拼成一句",
              _codes(r).get("quote_spliced") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.",
                                "Diamond films were grown at 2000 °C in a microwave plasma."))
    ctx.check("quote_absent：库内任何一篇都没有这条原句",
              _codes(r).get("quote_absent") == 1, _codes(r))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C².", Q0))
    ctx.check("sup_without_ref：正文上标 2 没有参考文献条目",
              _codes(r, "integrity").get("sup_without_ref") == 1, _codes(r, "integrity"))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.", Q0, stats=False))
    ctx.check("no_stats_line：缺 stats_line 记 warn", _codes(r, "format").get("no_stats_line") == 1,
              _codes(r, "format"))

    r = _audit(eng, kb, _answer(eng, "Graphene monolayers are grown on copper at 1050 °C¹.", Q0),
               refs={"1": {"doc_id": 2, "seq": 0}})
    ctx.check("refs 硬校验：evidence 指向 doc2 与查表 doc1 不符 → ref_mismatch",
              _codes(r, "integrity").get("ref_mismatch") == 1, _codes(r, "integrity"))

    both = _audit(eng, kb, clean, claims=["x"])
    ctx.check("answer 与 claims 互斥", both.get("ok") is False and "互斥" in both.get("error", ""),
              both.get("error"))
    bad_depth = _audit(eng, kb, clean, depth="paragraph")
    ctx.check("depth 非法值明确报错", bad_depth.get("ok") is False and "depth" in bad_depth.get("error", ""),
              bad_depth.get("error"))

    # 宿主接线守卫
    src = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    ctx.check("DSH kb_verify schema 暴露 answer/depth/refs，claims 不再 required",
              'answer: { type: "string"' in src and 'depth: { type: "string", enum: ["block", "section", "doc"]' in src
              and "claims: { type: \"array\", required: true" not in src
              and 'value.mode === "answer"' in src)
    srv = (REPO / "mcp-server" / "server.py").read_text(encoding="utf-8")
    ctx.check("MCP kb_verify 接受 answer/depth/refs 并返回 report_md",
              "answer: str = \"\", depth: str = \"section\"" in srv
              and 'payload["answer"] = answer' in srv and 'resp.get("report_md")' in srv)
