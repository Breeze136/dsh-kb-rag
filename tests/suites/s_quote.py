"""证据层（1.7.0）：原句 / 上下文 / 措辞标记 / 原文段落 / 相邻块 / 数值分歧 / verify。

夹具是两组合成文献，用来复现一种典型误读：
  · 论文 A（Author A; Author B, Carbon · 2024）—— 620 °C 是慢冷程序终点，
    原文那句 "This allowed us to use an initial growth temperature of 620 °C …" 后面紧跟
    "… is expected to be favoured"（作者预期），方法段还有 "soaking temperature (850 °C …)
    down to 620 °C"；
  · 论文 B（Author C, Carbon · 2025）—— 622 °C 是**熔剂熔点**。
要防的误读：snippet 只给窗口内的半句，模型把 620 °C 读成"析出温度"，并与 622 °C 拼成因果链。

本套件**不需要模型**：直接建库写 docs/chunks，再走 `serve` 协议调用，与插件真实用法一致。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import Engine, load_engine                         # noqa: E402

SUITE = {"id": "quote", "title": "证据层：原句/上下文/措辞标记/原文段落/数值分歧/verify",
         "tags": ["fast"], "needs_models": False}

# —— 夹具原文（合成文本；数值边界是测试判据，勿"顺手改顺"）——————————————
PAPER_A_INTRO = (
    "By adding methane to the carbon-rich melt, the liquidus temperature can be substantially "
    "decreased as can be presumed from the C–Cu phase diagram [7]. In the present work, "
    "methane was added to the carbon-rich melt."
)
PAPER_A_INITIAL = (
    "This allowed us to use an initial growth temperature of 620 °C, i.e. well below the "
    "decomposition temperature, Tc. As a consequence, the growth of graphene domains "
    "is expected to be favoured."
)
PAPER_A_PROGRAM = (
    "For different runs the cooling rate was varied between about 1 and 10 °C/h, starting from "
    "the soaking temperature (850 °C for approximately 4 h) down to 620 °C. Thereafter the "
    "sample was allowed to cool to room temperature."
)
PAPER_B_FLUX = ("The growth flux was copper powder mixed with graphene (4% wt.) to reduce the "
                "melting point to under 622 °C.")


def _build_kb(eng, kb: Path, docs):
    """按引擎自己的 schema 建库并写入 docs/chunks（不走向量：套件走 mode=keyword）。"""
    db = eng.connect(str(kb))
    try:
        for i, d in enumerate(docs, 1):
            db.execute(
                "INSERT INTO docs(id, path, title, authors, year, journal, doi, kind, sha256, "
                "size, mtime, chunk_count, indexed_at, zotero_key, indexed_with) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (i, str(kb / d["file"]), d["title"], d.get("authors"), d.get("year"),
                 d.get("journal"), d.get("doi"), "txt", "f" * 16, 1024, 1.0,
                 len(d["chunks"]), eng.time.time(), None, eng.PARSER_TOKEN))
            for seq, (section, text, page) in enumerate(d["chunks"], 1):
                db.execute(
                    "INSERT INTO chunks(doc_id, section, weight, seq, text, para_start, para_end, "
                    "page_start, page_end) VALUES(?,?,?,?,?,?,?,?,?)",
                    (i, section, 1.0, seq, text, seq, seq, page, page))
        db.commit()
    finally:
        db.close()


def _hits(resp):
    return resp.get("results") or resp.get("evidence") or []


def run(ctx):
    eng = load_engine("kbe_quote")
    kb = ctx.tmpdir("kb_quote")
    _build_kb(eng, kb, [
        {"file": "paper_a.txt", "title": "Graphene growth from a carbon-rich flux",
         "authors": "Author A; Author B", "year": 2024, "journal": "Carbon",
         "doi": "10.5555/12345678",
         "chunks": [("Experimental", PAPER_A_INTRO, 517),
                    ("Experimental", PAPER_A_INITIAL, 517),
                    ("Experimental", PAPER_A_PROGRAM, 517)]},
        {"file": "paper_b.txt", "title": "Flux-assisted graphene growth at low temperature",
         "authors": "Author C", "year": 2025, "journal": "Carbon",
         "doi": "10.5555/87654321",
         "chunks": [("Methods", PAPER_B_FLUX, 3)]},
        {"file": "melting_a.txt", "title": "Copper melting behaviour (A)", "year": 2007,
         "chunks": [("Results", "The melting point of copper was measured as 825 °C by DTA "
                                 "on heating at 10 K/min.", 4)]},
        {"file": "melting_b.txt", "title": "Copper melting behaviour (B)", "year": 2020,
         "chunks": [("Results", "Differential thermal analysis gave a melting point of 704 °C "
                                 "for the same powder batch.", 2)]},
    ])

    with Engine() as e:
        # —— 1. quick：原句 + 上下文 + 标记，仍然只给 snippet 长度的正文（没有整段）——
        r = e.call("search", {"kb_root": str(kb), "query": "initial growth temperature",
                              "mode": "keyword", "depth": "quick", "cache": False})
        rows = _hits(r)
        first = rows[0] if rows else {}
        q = first.get("quote") or ""
        ctx.check("命中论文 A 的方法段", first.get("file") == "paper_a.txt", first.get("file"))
        ctx.check("quote 是整句原句（首尾不是省略号）",
                  q.startswith("This allowed us to use an initial growth temperature") and not q.startswith("…"),
                  q[:90])
        ctx.check("quote 含 620 °C 原字面", "620 °C" in q, q[-60:])
        _nb_text = " ".join((n.get("text") or "") for n in (rows[0].get("neighbors") or [])) if rows else ""
        ctx.check("数字命中自动回填相邻段，带回 850 °C 程序（旧 snippet 丢掉的正是它）",
                  "soaking temperature" in _nb_text, _nb_text[:100])
        ctx.check("flags 标 [数值]", "[数值]" in (first.get("flags") or []), first.get("flags"))
        ctx.check("flags 标 [邻近句推断]（expected 在下一句）",
                  "[邻近句推断]" in (first.get("flags") or []), first.get("flags"))
        ctx.check("locator 带章节与块序号",
                  "§Experimental" in (first.get("locator") or "")
                  and "seq=" in (first.get("locator") or ""), first.get("locator"))
        ctx.check("snippet 仍在（旧调用方兼容）", isinstance(first.get("snippet"), str)
                  and len(first.get("snippet") or "") > 0, str(first.get("snippet"))[:60])
        ctx.check("quick 不塞原文整段", "paragraph" not in first, sorted(first.keys())[:12])
        ctx.check("quick 也带短版相邻段（因为命中句含 [数值]）",
                  isinstance(first.get("neighbors"), list) and len(first["neighbors"]) >= 1,
                  sorted(first.keys())[:14])
        ctx.check("顶层 detail=false", r.get("detail") is False, r.get("detail"))

        # —— 2. detail=true：同一 query 要能拿到原文整段与相邻块 ——
        d = e.call("search", {"kb_root": str(kb), "query": "initial growth temperature",
                              "mode": "keyword", "depth": "quick", "detail": True,
                              "cache": False})
        drow = _hits(d)[0] if _hits(d) else {}
        ctx.check("detail=true 顶层 detail 为真", d.get("detail") is True, d.get("detail"))
        ctx.check("detail 带 paragraph（命中块整段，含 expected 那句）",
                  "is expected to be favoured" in (drow.get("paragraph") or ""),
                  (drow.get("paragraph") or "")[:80])
        _dnb = " ".join((n.get("text") or "") for n in (drow.get("neighbors") or []))
        ctx.check("detail 的相邻段带 850 °C 程序句",
                  "soaking temperature" in _dnb, _dnb[:100])
        ctx.check("detail 带 neighbors（seq±1）",
                  isinstance(drow.get("neighbors"), list) and len(drow["neighbors"]) >= 1,
                  [n.get("seq") for n in (drow.get("neighbors") or [])])
        ctx.check("neighbors 的 seq 与命中块相邻",
                  all(abs(int(n["seq"]) - 2) == 1 for n in (drow.get("neighbors") or [])),
                  [n.get("seq") for n in (drow.get("neighbors") or [])])

        # —— 3. verify：把"620 °C 开始析出"这类 claim 在写作前拦下来 ——
        v = e.call("verify", {"kb_root": str(kb),
                              "claims": ["620 °C 开始生长 graphene", "the liquidus temperature is 700 °C"]})
        vc = {c["claim"]: c for c in (v.get("claims") or [])}
        c1 = vc.get("620 °C 开始生长 graphene") or {}
        ctx.check("620 的 claim 判 author_claim（不是 matched）",
                  c1.get("verdict") == "author_claim", c1.get("verdict"))
        ctx.check("author_claim 的证据里带 620 与推断措辞",
                  "620" in ((c1.get("best_quote") or "") + (c1.get("context") or "")),
                  (c1.get("best_quote") or "")[:80])
        c2 = vc.get("the liquidus temperature is 700 °C") or {}
        ctx.check("库内没有的数值判 mismatch（语境词在、数不在）",
                  c2.get("verdict") == "mismatch", c2.get("verdict"))
        v2 = e.call("verify", {"kb_root": str(kb), "claims": ["quantum gravity renormalisation"]})
        ctx.check("完全无关的 claim 判 not_found",
                  (v2.get("claims") or [{}])[0].get("verdict") == "not_found",
                  (v2.get("claims") or [{}])[0].get("verdict"))
        v3 = e.call("verify", {"kb_root": str(kb),
                               "claims": ["the flux melting point is under 622 °C"]})
        c3 = (v3.get("claims") or [{}])[0]
        ctx.check("622 的 claim 不会串到 620 那条证据（论文 A 2024）",
                  (c3.get("locator") or "").find("2024") < 0
                  and "622" in (c3.get("best_quote") or ""),
                  (c3.get("locator") or "") + " | " + (c3.get("best_quote") or "")[:60])
        v4 = e.call("verify", {"kb_root": str(kb), "claims": ["量子引力重整化"]})
        c4 = (v4.get("claims") or [{}])[0]
        ctx.check("无数字的纯中文 claim：not_found 且 term_match=false",
                  c4.get("verdict") == "not_found" and c4.get("term_match") is False,
                  (c4.get("verdict"), c4.get("term_match")))

        # —— 4. conflicts：同单位、跨来源、区间不重叠才报 ——
        cf = e.call("search", {"kb_root": str(kb), "query": "melting point of copper",
                               "mode": "keyword", "depth": "quick", "detail": True,
                               "cache": False})
        conflicts = cf.get("conflicts") or []
        ctx.check("同单位跨来源分歧进 conflicts", bool(conflicts), conflicts[:2])
        deg = [c for c in conflicts if c.get("unit") == "°C"]
        ctx.check("conflicts 的单位与来源齐备",
                  bool(deg) and len(deg[0].get("sources") or []) >= 2
                  and "825" in " ".join(deg[0].get("values") or [])
                  and "704" in " ".join(deg[0].get("values") or []),
                  deg[:1])

    # —— 5. 纯函数：make_quote 的边界与确定性 ————————————————————————————
    quote = eng.make_quote("As shown in Fig. 2 et al. work. The value is 5 mm.", ["value"])
    ctx.check("缩写点不切句（Fig. 2 / et al.）",
              quote["quote"] == "The value is 5 mm.", quote["quote"])
    a1 = eng.make_quote(PAPER_A_INITIAL, ["initial", "growth", "temperature"], 2)
    a2 = eng.make_quote(PAPER_A_INITIAL, ["initial", "growth", "temperature"], 2)
    ctx.check("make_quote 确定性（同输入同输出）", a1 == a2, a1["sent"])
    ctx.check("make_quote 的 quote 逐字出现在原文里",
              a1["quote"] in PAPER_A_INITIAL, a1["quote"][:60])

    # —— 6. 纯函数：冲突判定不能把"同一篇的升温程序"报成分歧 ————————————————
    same_src = [{"title": "论文 A 2024", "quote": PAPER_A_PROGRAM}]
    ctx.check("单一来源内部的 850/620 不算分歧",
              eng.find_numeric_conflicts(same_src) == [], eng.find_numeric_conflicts(same_src))
    range_vs_value = [
        {"title": "Source A", "quote": "The transition temperature is 852–934 °C."},
        {"title": "Source B", "quote": "The transition temperature is 920 °C."},
    ]
    ctx.check("区间内的点值不算分歧（920 落在 852–934 内）",
              eng.find_numeric_conflicts(range_vs_value) == [], eng.find_numeric_conflicts(range_vs_value))
    disjoint = [
        {"title": "Source A", "quote": "The copper melting point is 825 °C."},
        {"title": "Source B", "quote": "The copper melting point is 704 °C."},
    ]
    got = eng.find_numeric_conflicts(disjoint)
    ctx.check("不重叠的同单位数值报分歧", len(got) == 1 and got[0]["unit"] == "°C", got)
    ctx.check("分歧条目带 spread_pct 且为正",
              bool(got) and got[0]["spread_pct"] > 0, got[0] if got else None)

    # —— 8. 查询缓存三档（1.7.0：默认 memory，不落盘）——
    def cache_rows(path):
        import sqlite3 as _s
        c = _s.connect(str(Path(path) / "kb.sqlite"))
        try:
            return c.execute("SELECT COUNT(*) FROM cache").fetchone()[0]
        finally:
            c.close()

    base_q = {"kb_root": str(kb), "query": "initial growth temperature",
              "mode": "keyword", "depth": "quick"}
    with Engine() as e:
        n0 = cache_rows(kb)
        e.call("search", dict(base_q, cache="off"))
        b = e.call("search", dict(base_q, cache="off"))
        n1 = cache_rows(kb)
        ctx.check("cache=off 不命中缓存", b.get("cached") is not True, b.get("cached"))
        ctx.check("cache=off 不写 cache 表", n1 == n0, (n0, n1))
    with Engine() as e:
        e.call("search", dict(base_q))                       # 默认档（不传 cache）
        c2 = e.call("search", dict(base_q))
        n2 = cache_rows(kb)
        ctx.check("默认档第二次命中进程内缓存",
                  c2.get("cached") is True and c2.get("cache_layer") == "mem",
                  (c2.get("cached"), c2.get("cache_layer")))
        ctx.check("默认档命中时引擎自报 0 ms", c2.get("ms") == 0, c2.get("ms"))
        ctx.check("默认档不落盘（cache 表行数不变）", n2 == n1, (n1, n2))
    with Engine() as e:
        d1 = e.call("search", dict(base_q, query="flux melting 622", cache="disk"))
        n3 = cache_rows(kb)
        d2 = e.call("search", dict(base_q, query="flux melting 622", cache="disk"))
        ctx.check("cache=disk 才落盘（新增一行）", n3 == n2 + 1, (n2, n3))
        ctx.check("cache=disk 第二次命中", d2.get("cached") is True, d2.get("cache_layer"))

    # —— 7. 单位近亲：出版商文本层的 "852◦C"（U+25E6）必须与 °C 等价 ——————————
    ctx.check("_canon_unit 把 ◦C / ˚C / ºC 归到 °C",
              all(eng._canon_unit(u) == "°C" for u in ("°C", "℃", "˚C", "ºC", "◦C", "◦ C")),
              [eng._canon_unit(u) for u in ("°C", "℃", "˚C", "ºC", "◦C")])
    ctx.check("852◦C 能被打上 [数值]",
              "[数值]" in eng.quote_flags("The transition temperature is 852◦C [23]."),
              eng.quote_flags("The transition temperature is 852◦C [23]."))
    ctx.check("852◦C to 934◦C 解析成 852–934 °C 区间",
              eng._unit_intervals("from 852◦C to 934◦C [23]") == [("°C", 852.0, 934.0)],
              eng._unit_intervals("from 852◦C to 934◦C [23]"))
