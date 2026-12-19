"""引用块 + 参考文献（引用格式 v3）：编号、元数据、上下文、数值高亮的端到端校验。

这一层要守的不是"能跑"，而是三件事：
  ① **编号同源**：正文引用块 [n] / 参考文献 [n] / HTML 上标 [n] 都等于 evidence 的 1 基下标；
  ② **元数据齐全**：题目 · 期刊 · 年份 · 作者，缺项写「未记录」而不是留空或猜；
  ③ **关键信息可见**：来源段落里的数值+单位必须加粗（markdown）/`<span class="hl">`（HTML），
     复用冲突检测的同一套正则 —— 标了 A 没标 B 会让读者以为只有一个数重要。

夹具是两篇合成石墨烯文献（论文 A 的 620 °C 原句 + 一篇期刊/年份/作者全缺的），
不需要模型：走 mode=keyword 直接读库。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import Engine, load_engine                         # noqa: E402

SUITE = {"id": "cite-block", "title": "引用块 + 参考文献（编号/元数据/上下文/数值高亮）",
         "tags": ["fast"], "needs_models": False}

PAPER_A = ("This allowed us to use an initial growth temperature of 620 °C, i.e. well below the "
           "decomposition temperature, Tc. As a consequence, the growth of graphene domains "
           "is expected to be favoured.")
PAPER_B_TEXT = ("The flux was copper powder mixed with graphene (4% wt.) to reduce the "
                "melting point to under 622 °C.")


def _build_kb(eng, kb: Path):
    """按引擎自己的 schema 建库写 docs/chunks（不走向量：套件走 mode=keyword）。"""
    db = eng.connect(str(kb))
    try:
        docs = [
            (1, "paper_a.txt", "Graphene growth from a carbon-rich flux",
             "Author A; Author B", 2024, "Carbon", "10.5555/12345678",
             [("Experimental", PAPER_A, 517)]),
            (2, "anon.txt", "Untitled flux note", None, None, None, None,
             [("Body", PAPER_B_TEXT, 3)]),
        ]
        for did, fname, title, authors, year, journal, doi, chunks in docs:
            db.execute(
                "INSERT INTO docs(id, path, title, authors, year, journal, doi, kind, sha256, "
                "size, mtime, chunk_count, indexed_at, zotero_key, indexed_with) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (did, str(kb / fname), title, authors, year, journal, doi, "txt", "f" * 16,
                 1024, 1.0, len(chunks), eng.time.time(), None, eng.PARSER_TOKEN))
            for seq, (section, text, page) in enumerate(chunks, 1):
                db.execute(
                    "INSERT INTO chunks(doc_id, section, weight, seq, text, para_start, para_end, "
                    "page_start, page_end) VALUES(?,?,?,?,?,?,?,?,?)",
                    (did, section, 1.0, seq, text, seq, seq, page, page))
        db.commit()
    finally:
        db.close()


def run(ctx):
    eng = load_engine("kbe_cite_block")
    kb = ctx.tmpdir("kb_cite_block")
    _build_kb(eng, kb)

    # —— 0. 纯函数层：正则复用、转义、作者收口 ——
    ctx.check("数值+单位加粗", eng._ref_hl("grown at 620 °C for 4 h") ==
              "grown at **620 °C** for **4 h**", eng._ref_hl("grown at 620 °C for 4 h"))
    ctx.check("区间整体加粗（不拆成两端）",
              eng._ref_hl("852–934 °C") == "**852–934 °C**", eng._ref_hl("852–934 °C"))
    ctx.check("没有数值时一个 ** 都不加", eng._ref_hl("no numbers here") == "no numbers here")
    ctx.check("标题里的 * / [ 被转义", eng._ref_md_escape("a*b[c]") == "a\\*b\\[c\\]",
              eng._ref_md_escape("a*b[c]"))
    ctx.check("作者 >6 位收成 et al.",
              eng._ref_authors("A; B; C; D; E; F; G").endswith("et al."),
              eng._ref_authors("A; B; C; D; E; F; G"))
    ctx.check("作者缺失写「作者未记录」", eng._ref_authors(None) == "作者未记录")
    _cite_full = eng._cite_short({"authors": "Author A, Author B", "year": 2024,
                                 "journal": "Carbon"})
    _cite_no_j = eng._cite_short({"authors": "Author C; Author D", "year": 2025})
    _cite_bare = eng._cite_short({"year": 2019})
    ctx.check("引用标签：首作者 · 年份 · 期刊（缺项省略、无作者写「未署名」）",
              (_cite_full, _cite_no_j, _cite_bare) ==
              ("A · 2024 · Carbon", "C · 2025", "未署名 · 2019"),
              (_cite_full, _cite_no_j, _cite_bare))

    # —— 0b. 期刊名：入库抽取（三条高置信线索）+ Crossref 回填（纯函数层）——
    _j_subject = eng._journal_from_meta(
        {"subject": "Carbon, doi:10.5555/12345678"})
    _j_xmp = eng._journal_from_meta(
        {"_xmp": "<prism:publicationName>Example Reports</prism:publicationName>"})
    _j_line = eng._journal_from_text(
        "J. Example Phys. 58, 095504 (2024). DOI 10.5555/12345678")
    ctx.check("期刊抽取：/Subject 的「刊名, doi:…」前缀", _j_subject == "Carbon", _j_subject)
    ctx.check("期刊抽取：XMP 的 prism:publicationName", _j_xmp == "Example Reports", _j_xmp)
    ctx.check("期刊抽取：首页引证行「刊名 卷, 页 (年). DOI」", _j_line == "J. Example Phys", _j_line)
    ctx.check("期刊闸门：URL / 占位词 / 摘要都不当刊名",
              eng._journal_sane("https://doi.org/10.5555/12345678") is None
              and eng._journal_sane("untitled") is None
              and eng._journal_from_meta({"subject": "Graphene is one of the most promising"}) is None
              and eng._journal_from_text("see https://doi.org/10.5555/12345678 for details") is None,
              (eng._journal_sane("untitled"), eng._journal_sane("Vol. 12")))
    ctx.check("权威元数据不被空值洗掉（rebuild 重解析时的合并规则）",
              (eng._keep_nonempty(None, "Carbon"), eng._keep_nonempty("", "Example Journal"),
               eng._keep_nonempty("  ", 2022), eng._keep_nonempty("Carbon", "Old"),
               eng._keep_nonempty(1999, 2022)) == ("Carbon", "Example Journal", 2022, "Carbon", 1999),
              None)
    _meta_tuple = eng.extract_meta("demo.pdf", "text",
                                   {"subject": "Carbon, doi:10.5555/12345678"})
    ctx.check("extract_meta 落地 journal（以前恒为 None）", _meta_tuple[3] == "Carbon", _meta_tuple[3])
    ctx.check("参考文献只在期刊为空时写「期刊未记录」",
              "期刊未记录" in eng._ref_entry_md({"title": "T", "year": 2020, "context": "x"}, 1)
              and "期刊未记录" not in eng._ref_entry_md(
                  {"title": "T", "journal": "Carbon", "year": 2020, "context": "x"}, 1))
    _cr = eng._crossref_meta({
        "title": ["Graphene growth by chemical vapour deposition"],
        "container-title": ["Carbon"], "short-container-title": ["Carbon"],
        "author": [{"given": "Author", "family": "A"}, {"given": "Author", "family": "B"}],
        "issued": {"date-parts": [[2024, 3, 31]]}})
    ctx.check("Crossref message → {期刊, 标题, 作者, 年份, 出版社, 类型}",
              _cr == {"journal": "Carbon", "authors": "Author A; Author B",
                      "year": 2024, "publisher": None, "doc_type": None,
                      "title": "Graphene growth by chemical vapour deposition"},
              _cr)
    _cr_bad = eng._crossref_meta({"container-title": ["https://example.invalid/x"],
                                  "issued": {"date-parts": [["unknown"]]}})
    ctx.check("Crossref 异常值不污染（URL 不当刊名、坏年份留空）",
              _cr_bad["journal"] is None and _cr_bad["year"] is None, _cr_bad)

    # —— 0d. 书：书没有刊名，不能把书名当刊名、也不能写「期刊未记录」——
    _cr_book = eng._crossref_meta({
        "type": "book", "title": ["Graphene CVD: A Synthetic Handbook"],
        "container-title": ["Graphene CVD: A Synthetic Handbook"],
        "publisher": "Wiley-VCH Verlag GmbH & Co. KGaA", "author": [{"given": "Author", "family": "H"}],
        "issued": {"date-parts": [[2024]]}})
    ctx.check("Crossref book：书名不进 journal 槽，改给 publisher + doc_type",
              _cr_book["journal"] is None and _cr_book["doc_type"] == "book"
              and _cr_book["publisher"] == "Wiley-VCH Verlag GmbH & Co. KGaA", _cr_book)
    _cr_ch = eng._crossref_meta({"type": "book-chapter", "publisher": "Springer",
                                 "container-title": ["Graphene Heterostructures: A Synthetic Volume"]})
    ctx.check("Crossref book-chapter：章节的书名也不进 journal",
              _cr_ch["journal"] is None and _cr_ch["doc_type"] == "book_chapter", _cr_ch)
    _dt, _pub = eng._book_meta("Graphene CVD Handbook (Author H) (Z-Library).pdf",
                               "© 2024 Wiley-VCH Verlag GmbH & Co. KGaA, Example Street 12")
    ctx.check("书的识别：Z-Library 文件名 + 版权页取出版社",
              _dt == "book" and _pub == "Wiley-VCH", (_dt, _pub))
    _dt2, _pub2 = eng._book_meta("paper.pdf", "Print ISBN: 978-0-00-000000-0\nePDF ISBN: 978-0-00-000001-7")
    ctx.check("书的识别：版权页 ISBN（即使文件名普通）", _dt2 == "book", (_dt2, _pub2))
    _dt3, _ = eng._book_meta("graphene-CVD.pdf", "This allowed us to use an initial growth "
                                                    "temperature of 620 °C, doi:10.5555/12345678")
    ctx.check("论文不会被误判成书", _dt3 is None, _dt3)
    ctx.check("venue：书 → 出版社 / 无出版社 → 「图书」；论文 → 刊名",
              (eng._venue_label("book", None, "Springer"), eng._venue_label("book", None, None),
               eng._venue_label(None, "Carbon", None)) == ("Springer", "图书", "Carbon"),
              (eng._venue_label("book", None, "Springer"), eng._venue_label("book", None, None)))
    _book_md = eng._ref_entry_md({"title": "Graphene Heterostructures: A Synthetic Volume",
                                 "doc_type": "book", "publisher": "Springer", "year": 2024,
                                 "authors": "Author H", "context": "x"}, 5)
    ctx.check("参考文献：书的刊名槽位写出版社，且条目只有一行、不写「期刊未记录」",
              "*Springer*, 2024." in _book_md and "期刊未记录" not in _book_md
              and len(_book_md.splitlines()) == 1, _book_md)
    ctx.check("引用标签：书用出版社（H · 2024 · Springer）",
              eng._cite_short({"authors": "Author H", "year": 2024, "doc_type": "book",
                               "publisher": "Springer"}) == "H · 2024 · Springer",
              eng._cite_short({"authors": "Author H", "year": 2024, "doc_type": "book",
                               "publisher": "Springer"}))
    ctx.check("Zotero 条目类型 → doc_type",
              (eng._zotero_doctype("book"), eng._zotero_doctype("bookSection"),
               eng._zotero_doctype("journalArticle")) == ("book", "book_chapter", None), None)

    # —— 0e. 老库（原 PDF 已搬走）：按库里分块文本补书的身份 ——
    _ykb = ctx.tmpdir("kb_books")
    _ydb = eng.connect(str(_ykb))
    try:
        _ydb.execute(
            "INSERT INTO docs(id, path, title, authors, year, journal, doi, kind, sha256, "
            "size, mtime, chunk_count, indexed_at, zotero_key, indexed_with) "
            "VALUES(1,?,?,?,NULL,NULL,NULL,'pdf','f1',1024,1.0,3,1.0,NULL,?)",
            (str(_ykb / "book.pdf"), "Principles of Graphene CVD", "Author H", eng.PARSER_TOKEN))
        _chunks = [
            (0, "Front matter", 1, 1, "Principles of Graphene CVD  Author H"),
            (1, "Front matter", 2, 2, "© 2024 Wiley-VCH Verlag GmbH & Co. KGaA, Example Street 12"),
            (2, "Front matter", 3, 200, "Print ISBN: 978-0-00-000000-0  ePDF ISBN: 978-0-00-000001-7"),
        ]
        for seq, sec, ps, pe, txt in _chunks:
            _ydb.execute(
                "INSERT INTO chunks(doc_id, section, weight, seq, text, para_start, para_end, "
                "page_start, page_end) VALUES(1,?,1.0,?,?,NULL,NULL,?,?)",
                (sec, seq, txt, ps, pe))
        _ydb.commit()
    finally:
        _ydb.close()
    _cls_dry = eng.cmd_classify({"kb_root": str(_ykb), "dry_run": True})
    ctx.check("classify（dry-run）：识别成书 + 出版社 + 版权页年份，但不写库",
              _cls_dry.get("ok") is True and _cls_dry.get("updated") == 1
              and _cls_dry["records"][0]["doc_type"] == "book"
              and _cls_dry["records"][0]["publisher"] == "Wiley-VCH", _cls_dry.get("records"))
    _cls = eng.cmd_classify({"kb_root": str(_ykb)})
    _row = eng.connect(str(_ykb))
    try:
        _d = _row.execute("SELECT doc_type, publisher, year FROM docs WHERE id=1").fetchone()
    finally:
        _row.close()
    ctx.check("classify 落库：doc_type=book / publisher / 年份取 © 2024",
              _cls.get("updated") == 1 and (_d["doc_type"], _d["publisher"], _d["year"])
              == ("book", "Wiley-VCH", 2024), (_cls.get("updated"), dict(_d)))
    _cls2 = eng.cmd_classify({"kb_root": str(_ykb)})
    ctx.check("classify 幂等：已有 doc_type 的行不再重复写",
              _cls2.get("updated") == 0, _cls2.get("updated"))

    # —— 0f. stats 要能分清“源文件搬走”与“解析误判”（实测：前者 rebuild 修不了）——
    _sdb = eng.connect(str(_ykb))
    try:
        # 再塞一篇“整篇被当成参考文献列表”（所有分块 weight=0）且路径不存在的文档
        _sdb.execute(
            "INSERT INTO docs(id, path, title, authors, year, journal, doi, kind, sha256, "
            "size, mtime, chunk_count, indexed_at, zotero_key, indexed_with) "
            "VALUES(2,?,?,'?',NULL,NULL,NULL,'pdf','f2',1,1.0,1,1.0,NULL,?)",
            (str(_ykb / "gone.pdf"), "Blind doc", eng.PARSER_TOKEN))
        _sdb.execute(
            "INSERT INTO chunks(doc_id, section, weight, seq, text, para_start, para_end, "
            "page_start, page_end) VALUES(2,'References',0.0,0,'[1] A. Author, 2020.',NULL,NULL,1,1)")
        _sdb.commit()
    finally:
        _sdb.close()
    _st = eng.cmd_stats({"kb_root": str(_ykb)})
    ctx.check("stats 报「记录路径已不存在」的篇数与样本",
              int(_st.get("missing_files") or 0) >= 2
              and "gone.pdf" in (_st.get("missing_sample") or []),
              (_st.get("missing_files"), _st.get("missing_sample")))
    _st_health = _st.get("health") or {}
    ctx.check("stats 区分零可检索分块里的「源文件已搬走」（health.blind_docs_missing）",
              int(_st_health.get("docs_without_retrievable_chunks") or 0) == 1
              and int(_st_health.get("blind_docs_missing") or 0) == 1,
              _st_health)

    # —— 0g. 图抽取失败不得回滚整篇入库（3.7.5 修的真事故）——
    # 事故形态（2026-12-07）：`kb_ingest` 返回 added=2 / chunks=61，库里一行没有。
    # 原因：`extract_figures` 的 except 里直接 `db.rollback()`，把调用方（入库）未提交的
    # 正文/chunks/向量一起回滚了。现在改成 savepoint，失败只回滚图。
    try:
        import pymupdf as _fitz
    except Exception:
        _fitz = None
    if _fitz is None:
        ctx.skip("无 pymupdf，跳过图抽取回滚回归")
    else:
        _fkb = ctx.tmpdir("kb_fig_rollback")
        _pdf = _fkb / "one_page.pdf"
        _d = _fitz.open()
        _d.new_page().insert_text((72, 72), "A one page note on graphene growth on copper.", fontsize=12)
        _d.save(str(_pdf))
        _d.close()
        _fdb = eng.connect(str(_fkb))
        _files, _real_regions, _real_embed = [], eng._fig_regions, eng.get_embedder
        # 本用例只回归"图抽取失败不得把正文一起回滚"，夹具是 1 页小 PDF（<4 KB）。
        # 入库垃圾闸门会把那种体积判成空壳、连解析都不做，于是正文根本没机会落库 ——
        # 与图抽取无关，故此处显式关掉闸门（判据本身由 s_junk 覆盖）。
        _real_gate = getattr(eng, "KB_JUNK_GATE", True)
        _tot = {k: 0 for k in ("added", "updated", "skipped", "errors", "duplicates", "chunks",
                               "vectors", "figures", "meta_updated", "meta_changed", "changed",
                               "not_indexed", "deferred")}
        try:
            def _boom(*a, **k):
                raise RuntimeError("simulated figure extraction failure")
            eng._fig_regions = _boom        # 在 savepoint 之后失败
            eng.get_embedder = lambda: None  # 不加载模型，保持套件快
            eng.KB_JUNK_GATE = False         # 见上面：夹具是小 PDF，本用例不测闸门
            try:
                eng._ingest_file(_fdb, _pdf, True, _files, _tot)
            finally:
                eng._fig_regions, eng.get_embedder = _real_regions, _real_embed
                eng.KB_JUNK_GATE = _real_gate
            _n_docs = _fdb.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
            _n_chunks = _fdb.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
            _n_figs = _fdb.execute("SELECT COUNT(*) FROM figures").fetchone()[0]
            _fig_err = (_files[-1] if _files else {}).get("figures_error")
        finally:
            _fdb.close()
        ctx.check("图抽取失败时正文与 chunks 照样落库（不再整篇回滚）",
                  _n_docs == 1 and _n_chunks > 0, "docs=%s chunks=%s" % (_n_docs, _n_chunks))
        ctx.check("图抽取失败不留下部分 figures 行（savepoint 回滚到位）", _n_figs == 0, _n_figs)
        ctx.check("图抽取失败写进 figures_error（不再静默）", bool(_fig_err), _fig_err)
    ctx.check("页跨度 ≥120 且无刊名/DOI 也当书（PDF 不在时的强信号）",
              eng._looks_like_book("x.pdf", "no isbn here", page_span=249) is True
              and eng._looks_like_book("x.pdf", "no isbn here", page_span=8) is False
              and eng._looks_like_book("x.pdf", "no isbn", page_span=249, journal="Carbon") is False,
              None)
    ctx.check("化学式数字转下标（CH4 → CH₄），别碰普通数字/图号",
              eng._chem_subscripts("CH4 and C2H4/H2O, 620 °C, Fig. 2, Cu(111)") ==
              "CH₄ and C₂H₄/H₂O, 620 °C, Fig. 2, Cu(111)",
              eng._chem_subscripts("CH4 and C2H4/H2O, 620 °C, Fig. 2, Cu(111)"))
    ctx.check("物理量斜体、角标正体（Tc → *T*c / <i>T</i><sub>c</sub>），不误伤常用词",
              eng._quant_md("below Tc, and It was In At We") == "below *T*c, and It was In At We"
              and eng._quant_html("Tc") == "<i>T</i><sub>c</sub>",
              (eng._quant_md("below Tc, and It was In At We"), eng._quant_html("Tc")))
    _ctx_md = eng._ref_entry_md({"title": "T", "journal": "J", "year": 2020,
                                 "authors": "A", "context": "adding CH4 to the copper flux"}, 1)
    ctx.check("参考文献只放条目：context 不再拼进引用行（原句留在正文引用块里）",
              "CH4" not in _ctx_md and len(_ctx_md.splitlines()) == 1, _ctx_md)
    ctx.check("缺项按槽位分别标注（作者/期刊/年份各一个方括号，不是「未记录」占位词堆前面）",
              _ctx_md.count("〔") == 0
              and eng._ref_entry_md({"title": "T"}, 2).endswith("〔作者未记录〕〔期刊未记录〕〔年份未记录〕"),
              eng._ref_entry_md({"title": "T"}, 2))
    ctx.check("深度检索时 source_note 拆「主题相关 / 高度相关」",
              eng._source_note(318, 12, 3, 3).endswith("主题相关 12 篇（高度相关 3 篇）。"),
              eng._source_note(318, 12, 3, 3))
    ctx.check("无命中时 source_note 明说没命中",
              "本次未命中" in eng._source_note(318, 0, None, 0),
              eng._source_note(318, 0, None, 0))

    # —— 0c. meta_fix：离线不报错、不写库；默认只看 journal 为空的行 ——
    import os as _os
    _bak = _os.environ.get("KB_WEB_OFFLINE")
    _os.environ["KB_WEB_OFFLINE"] = "1"
    try:
        _mf = eng.cmd_meta_fix({"kb_root": str(kb), "docs": [1], "dry_run": True})
    finally:
        if _bak is None:
            _os.environ.pop("KB_WEB_OFFLINE", None)
        else:
            _os.environ["KB_WEB_OFFLINE"] = _bak
    ctx.check("meta_fix 离线：ok=True 且逐条记 offline（不把没网当失败）",
              _mf.get("ok") is True and _mf.get("updated") == 0
              and any(s.get("reason") == "offline" for s in (_mf.get("skipped") or [])),
              _mf)
    _mf_missing = eng.cmd_meta_fix({"kb_root": str(kb), "dry_run": True})
    ctx.check("meta_fix 默认只看 journal 为空的行（有期刊的不重复打网络）",
              _mf_missing.get("ok") is True
              and any(s.get("reason") == "no_doi" for s in (_mf_missing.get("skipped") or [])),
              _mf_missing)

    # —— 1. 检索响应自带可粘贴的参考文献块 ——
    with Engine() as e:
        r = e.call("search", {"kb_root": str(kb), "query": "initial growth temperature 620",
                              "mode": "keyword", "depth": "quick", "cache": False})
        block = r.get("reference_block") or ""
        ctx.check("search 响应带 reference_block", block.startswith("## 参考文献"), block[:40])
        ctx.check("编号 1 基且格式 **[n]**", "**[1]**" in block, block[:200])
        ctx.check("题目 · 期刊 · 年份 · 作者齐全",
                  all(x in block for x in ("Graphene growth from a carbon-rich flux", "Carbon",
                                           "2024", "Author A")),
                  block[:200])
        _lines = block.splitlines()
        _entry_ln = next((l for l in _lines if l.startswith("**[1]**")), "")
        ctx.check("一条参考文献 = 一行（题目/刊名/年份/作者同段，不再靠行尾空格硬换行）",
                  "Carbon" in _entry_ln and "Author A" in _entry_ln
                  and _entry_ln.count("**[1]**") == 1 and not _entry_ln.endswith("  "),
                  _entry_ln[:200])
        ctx.check("字段之间是句点不是间隔号（条目能整段复制进论文）",
                  "flux. *Carbon*, 2024." in _entry_ln and " · " not in _entry_ln,
                  _entry_ln[:220])
        ctx.check("刊名斜体、年份不加粗（粗体只留给 [n]）",
                  "*Carbon*" in _entry_ln and "**2024**" not in _entry_ln,
                  _entry_ln[:200])
        ctx.check("参考文献不贴原句（原句只在正文引用块；数值加粗留在 HTML 页）",
                  "620 °C" not in block and "↳" not in block and chr(10) + "> " not in block,
                  block[:200])
        ctx.check("有推断标记时行尾标〔原文推断表述〕，且与 DOI 之间有空格（不粘连）",
                  " 〔原文推断表述〕" in block, block[-80:])
        ctx.check("evidence 带 cite（正文引用块就地写出处，不必翻末尾）",
                  (r.get("results") or [{}])[0].get("cite") ==
                  "A · 2024 · Carbon",
                  (r.get("results") or [{}])[0].get("cite"))
        ctx.check("条目之间靠空行分段（markdown 段落，不靠尾随空格）",
                  block.startswith("## 参考文献\n\n**[1]**"), block[:60])
        ctx.check("编号与 evidence 下标一致（1 条 → 只有 [1]）",
                  ("**[2]**" not in block) and (len(r.get("results") or []) == 1),
                  len(r.get("results") or []))

        r2 = e.call("rag", {"kb_root": str(kb), "query": "flux melting point 622",
                            "mode": "keyword", "depth": "quick", "cache": False})
        b2 = r2.get("reference_block") or ""
        ctx.check("rag 响应同样带 reference_block", b2.startswith("## 参考文献"), b2[:40])
        ctx.check("缺期刊/年份/作者时写「未记录」",
                  ("期刊未记录" in b2 or "年份未记录" in b2 or "作者未记录" in b2), b2[:240])

        # 空结果：没有证据就不该造一个空的「参考文献」标题
        r3 = e.call("search", {"kb_root": str(kb), "query": "zzzz-not-in-library",
                               "mode": "keyword", "depth": "quick", "cache": False})
        ctx.check("无命中时 reference_block 为空",
                  not (r3.get("reference_block") or "").strip(),
                  repr(r3.get("reference_block"))[:80])
        # 来源声明：引擎给的数字（库内多少篇 / 命中多少），模型只许照抄
        note = r.get("source_note") or ""
        ctx.check("source_note 带库规模与命中数",
                  note.startswith("以上内容全部由 [kb-rag]") and "2 篇文献" in note
                  and "主题相关 1 篇" in note, note)
        ctx.check("source_note 里的 kb-rag 是仓库链接（可点）",
                  "[kb-rag](https://github.com/Breeze136/dsh-kb-rag)" in note, note[:120])
        ctx.check("检索耗时与「多少篇相关」同一句（回答最后一行）",
                  "，耗时 " in note and (" ms" in note or " s" in note), note)
        _st = r.get("stats") or {}
        ctx.check("响应带检索规模（通道 / 扫描 / 精排池 / 是否精排）",
                  all(k in _st for k in ("channels", "channel_label", "scanned", "pool", "reranked")),
                  _st)
        ctx.check("来源声明写清扫描规模与精排与否（凝练版）",
                  "扫描 " in note and "未精排" in note and "召回" not in note, note)
        _r3 = e.call("search", {"kb_root": str(kb), "query": "initial growth temperature 620",
                                "mode": "keyword", "depth": "quick", "cache": False, "query_no": 3})
        ctx.check("宿主传 query_no 时写「本轮第 N 次检索」",
                  "本轮第 3 次检索" in (_r3.get("source_note") or ""),
                  _r3.get("source_note"))
        ctx.check("quick（无精排）不拆「高度相关」，句子如实写未精排",
                  "高度相关" not in note and "未精排" in note, note)
        tim = r.get("timing") or {}
        ctx.check("响应带耗时拆分（加载 / 召回 / 精排 / 总计）",
                  all(k in tim for k in ("load_ms", "recall_ms", "rerank_ms", "total_ms"))
                  and isinstance(tim.get("recall_ms"), int) and isinstance(tim.get("total_ms"), int),
                  tim)
        ctx.check("keyword 路径没有精排 → rerank_ms 为 null（不编 0）",
                  tim.get("rerank_ms") is None, tim)
        # 缓存命中：这一轮没跑召回/精排，耗时字段必须一起归零
        _q = {"kb_root": str(kb), "query": "initial growth temperature 620",
              "mode": "keyword", "depth": "quick"}
        e.call("search", dict(_q))
        _cached = e.call("search", dict(_q))
        _ct = _cached.get("timing") or {}
        ctx.check("缓存命中时耗时归零并标 cached",
                  _cached.get("cached") is True and _ct.get("cached") is True
                  and _ct.get("total_ms") == 0 and _ct.get("rerank_ms") is None, _ct)

    # —— 2. HTML 答案页：参考文献小节 + 上标同号 + 数值高亮 ——
    resp = eng.cmd_search({"kb_root": str(kb), "query": "initial growth temperature 620",
                           "mode": "keyword", "depth": "quick", "cache": False})
    out = eng.cmd_answer({
        "kb_root": str(kb), "query": "生长温度是多少", "template": "review",
        "fields": {"bottom_line": {"text": "620 °C 是慢冷程序里的起始生长温度。", "refs": [1]}},
        "evidence": resp.get("results") or [], "depth": "quick",
        "source_note": resp.get("source_note"), "answer_dir": str(ctx.tmpdir("answers")),
    })
    page = Path(out["path"]).read_text(encoding="utf-8")
    ctx.check("HTML 有 <section id=\"refs\">", '<section id="refs">' in page)
    ctx.check("HTML 小节标题是「参考文献」", "<h2><span class=\"num\">R</span>参考文献</h2>" in page,
              page[page.find('<section id="refs">'):][:160])
    ctx.check("HTML 条目编号 ref-1 与正文上标 [1] 同号",
              'id="ref-1"' in page and '<sup class="c">[1]</sup>' in page)
    ctx.check("HTML 条目里显式写出 [1]（不靠 CSS 计数器）",
              '<span class="refn">[1]</span>' in page)
    ctx.check("参考文献专用 CSS 排在最后（压过 compat 层的 .hl / ol.ev 内边距）",
              "#refs .hl" in page and "#refs ol.ev > li::before{content:none}" in page)
    ctx.check("HTML 上下文数值高亮", '<span class="hl">620 °C</span>' in page)
    ctx.check("HTML 物理量斜体、角标正体（Tc）", "<i>T</i><sub>c</sub>" in page)
    # 引用格式 v4 起，markdown 侧不再有原句上下文（参考文献只放条目），`_quant_md` 仅保留能力，
    # 断言改成纯函数层 —— 不能让它靠"上下文还在参考文献里"蒙过去。
    ctx.check("物理量的 markdown 形态仍可用（*T*c；正式排版在 HTML 页）",
              eng._quant_md("below Tc") == "below *T*c", eng._quant_md("below Tc"))
    ctx.check("HTML 原文段落走排版令牌（serif 字体栈 + 令牌字号）",
              "--kb-serif" in page and "font-family:var(--kb-serif)" in page
              and "var(--kb-quote-size)" in page
              and eng._ANS_TYPE.get("serif", "").startswith('"Times New Roman"'),
              eng._ANS_TYPE.get("serif"))
    ctx.check("HTML 期刊斜体、年份加粗",
              "<i>Carbon</i>" in page and "<b>2024</b>" in page)
    ctx.check("HTML 有推断标记 chip", 'class="evflag"' in page)
    ctx.check("HTML 来源声明里 kb-rag 是仓库链接",
              '<a href="https://github.com/Breeze136/dsh-kb-rag"' in page and ">kb-rag</a>" in page)

    # —— 3. 三层渲染器都必须把 reference_block 打出来（漂移守卫）——
    idx = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    _host_src = (REPO / "plugin" / "host.js").read_text(encoding="utf-8")
    # 动态半边已退役（2026-12-06）：那份文件只剩空壳，相关断言跳过。
    host = _host_src if "动态半边已退役" not in _host_src else ""
    mcp = (REPO / "mcp-server" / "engine_client.py").read_text(encoding="utf-8")
    ctx.check("DSH 静态半边打印 reference_block", "pushRefBlock" in idx and "reference_block" in idx)
    if host:
        ctx.check("DSH 动态半边打印 reference_block", "withRefs" in host and "reference_block" in host)
    # 退役后规则文本在 guidance.js（单实现直接 import），不再是内嵌镜像块
    gsrc = (REPO / "npm-package" / "lib" / "guidance.js").read_text(encoding="utf-8")
    _rule_src = host or gsrc
    ctx.check("提示层要求正文引注用上标数字（¹ 而不是 [1]）",
              "上标数字" in _rule_src and "¹ ² ³" in _rule_src)
    ctx.check("提示层要求引用块带 cite（不再只写 [n] 与章节）",
              "<cite>" in _rule_src and "cite` 字段" in _rule_src)
    ctx.check("MCP 渲染打印 reference_block", "_push_refs" in mcp and "reference_block" in mcp)

    # —— 4. 工具调用卡片：用户要看得见「这次在查哪个库、碰到哪几篇」 ——
    ctx.check("search 响应带库规模（卡片/文本显示「库内 N 篇」）",
              r.get("library_docs") == 2, r.get("library_docs"))
    _pairs = [("静态半边 index.js", idx)]
    if host:
        _pairs.insert(0, ("动态半边 host.js", host))
    for label, text in _pairs:
        ctx.check("%s：sourcesMeta 投影 query / library_docs / n_docs" % label,
                  all(k in text for k in ("library_docs", "n_docs", "query:")))
        ctx.check("%s：来源条目带期刊与页码" % label, "journal" in text and "page:" in text)
        ctx.check("%s：来源条目带本地 PDF 路径（侧栏打开用）" % label,
                  "path: r && typeof r.path" in text)
    dyn_cli = (REPO / "plugin" / "client.js").read_text(encoding="utf-8")
    npm_cli = (REPO / "npm-package" / "lib" / "client.js").read_text(encoding="utf-8")
    for label, text in (("动态 client.js", dyn_cli), ("静态 client.js", npm_cli)):
        ctx.check("%s：卡片标题写「访问 N 篇」" % label, "kb-rag 访问文献" in text)
        ctx.check("%s：始终内置固定蓝引用块卡片，且没有「字」开关/localStorage" % label,
                  "QUOTE_CARD_CSS" in text and "applyQuoteCardCss" in text
                  and '[class*="_markdown"] blockquote{' in text
                  and "rgba(74,140,247,.055)!important" in text
                  and "border-left:4px solid #4a8cf7!important" in text
                  and "border-radius:0 9px 9px 0!important" in text
                  and "blockquote>p:first-child>strong:first-child" in text
                  and all(bad not in text for bad in (
                      "FONT_PREF_KEY", "FontToggle", "applyFontCss", "kb-rag-font",
                      "kb-rag.chatFont", "localStorage.getItem", "localStorage.setItem",
                      'data-kb-rag="type"')))
        ctx.check("%s：卡片显示检索词与库规模" % label,
                  "structured.query" in text and "structured.library_docs" in text)
    ctx.check("MCP 文本元信息带库规模", "库内 %d 篇" in (REPO / "mcp-server" / "engine_client.py")
              .read_text(encoding="utf-8"))
    # 来源声明要让三层渲染器都打出来（否则模型只能自己编数字）
    ctx.check("DSH 打印 source_note（退役后单实现）",
              "source_note" in idx and "pushLastLineNote" in idx
              and (not host or ("pushSourceNote" in host and "source_note" in host)))
    ctx.check("MCP 打印 source_note", "_push_source_note" in mcp)
    # 耗时拆分也要三层都打出来（卡片「检索 / 精排」、文本「召回 / 精排」）
    ctx.check("DSH 投影 timing（退役后单实现）", "timing: value.timing" in idx and (not host or "timing: value.timing" in host))
    ctx.check("MCP 文本报召回与精排耗时",
              "召回 %dms" in mcp and "精排 %dms" in mcp)
    for label, text in (("动态 client.js", dyn_cli), ("静态 client.js", npm_cli)):
        ctx.check("%s：卡片显示「检索 X · 精排 Y」" % label,
                  '"检索 " + ms' in text and '"精排 " + fmtMs' in text)
    # kb_verify 也要能被"看见"：算出来的核对结论涉及哪几篇原文
    for label, text in ([("静态半边", idx)] + ([("动态半边", host)] if host else [])):
        ctx.check("%s：kb_verify 有卡片投影（按 locator 去重成文献）" % label,
                  "verifyMeta" in text and "presentationMeta: verifyMeta" in text)
        ctx.check("%s：verifyMeta 会解析 locator 的年份与章节" % label,
                  "locator" in text and "year = Number(p)" in text)
    for label, text in (("动态 client.js", dyn_cli), ("静态 client.js", npm_cli)):
        ctx.check("%s：核对类卡片换标题与说明" % label,
                  'structured.kind === "verify"' in text and "kb-rag 核对原文" in text)
        ctx.check("%s：期刊斜体、年份加粗（styles.journal / styles.strong）" % label,
                  "styles.journal" in text and "fontStyle: \"italic\"" in text and "styles.strong" in text)
        ctx.check("%s：本地 PDF 用宿主 openFile 开侧栏，DOI 退成兜底链接" % label,
                  "props.openFile" in text and "canOpenPdf" in text and "styles.pdfLink" in text)
