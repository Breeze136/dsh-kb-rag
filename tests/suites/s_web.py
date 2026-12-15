"""关键词网络检索（kb_web 引擎侧：cmd_websearch / Crossref / OpenAlex / arXiv）。

**全离线**：所有 HTTP 都走引擎里的两个出口 `_web_http_json` / `_web_http_text`，本套件把它们
换成桩函数，因此不联网、不依赖 key、几百毫秒跑完（fast）。

覆盖契约 §10.2 的每一条：
  · 三源解析（Crossref JATS 摘要 / OpenAlex 倒排摘要 / arXiv Atom + pdf link）
  · DOI 去重（大小写归一）+ 标题去重（alnum 小写前 80 字）+ 重复条目字段互补
  · 部分源失败 → ok=true + errors；全部失败 → ok=false
  · KB_WEB_OFFLINE=1 / KB_RAG_OFFLINE=1 → 明确 error 且**一个请求都不发**
  · search_urls 五个入口 + URL 编码
  · limit 钳制 / year_min / open_access_only / 未知来源
  · 进程内 TTL 缓存命中、TTL=0 关闭、条数上限
  · main() 与 serve 两条分发路径都能到达 websearch（子进程验证，离线参数不联网）
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import ENGINE, load_engine                                # noqa: E402

SUITE = {"id": "web", "title": "关键词网络检索（三源解析/去重/失败/离线/缓存）",
         "tags": ["fast"], "needs_models": False, "needs_real_kb": False}

ITEM_KEYS = {"title", "authors", "year", "venue", "doi", "url", "abstract",
             "source", "oa_pdf", "citations"}

# ── 桩数据：题材沿用仓库约定（石墨烯），DOI 全部是 10.5555 / 10.48550 占位 ──────────────
CROSSREF_PAYLOAD = {"message": {"items": [
    {"DOI": "10.5555/ABC.001",                       # 大写 DOI → 必须归一成小写
     "title": ["CVD graphene nucleation on copper"],
     "author": [{"given": "Author", "family": "A"}, {"name": "Consortium X"}],
     "issued": {"date-parts": [[2021, 3, 1]]},
     "container-title": ["Carbon"],
     "abstract": "<jats:p>Graphene <jats:italic>nucleation</jats:italic> on copper is probed.</jats:p>",
     "URL": "https://doi.org/10.5555/ABC.001",
     "is-referenced-by-count": 42},
    {"DOI": "10.48550/arXiv.2401.00001",             # 与 arXiv 条目同一篇（跨源 DOI 去重）
     "title": ["Raman modes in twisted bilayer graphene"],
     "author": [{"given": "Author", "family": "A"}, {"given": "Author", "family": "B"}],
     "issued": {"date-parts": [[2024, 1, 15]]},
     "container-title": ["arXiv"],
     "URL": "https://doi.org/10.48550/arXiv.2401.00001",
     "is-referenced-by-count": 3},
    {"DOI": "10.5555/OLD.002",                       # 2010 → year_min 要能筛掉
     "title": ["Domain coalescence in monolayer graphene films"],
     "author": [{"given": "Author", "family": "C"}],
     "issued": {"date-parts": [[2010, 6, 1]]},
     "container-title": ["Example Journal"],
     "URL": "https://doi.org/10.5555/old.002",
     "is-referenced-by-count": 120},
    {"title": ["Copper grain-boundary evolution"],   # 无 DOI → 走标题键；与 OpenAlex 那条同篇
     "author": [{"given": "Author", "family": "D"}],
     "issued": {"date-parts": [[2019]]},
     "container-title": ["Example Journal"]},
]}}

OPENALEX_PAYLOAD = {"results": [
    {"id": "https://openalex.org/W1",                # 与 Crossref 第一条同 DOI（大小写不同）
     "display_name": "CVD graphene nucleation on copper",
     "doi": "https://doi.org/10.5555/abc.001",
     "publication_year": 2021,
     "cited_by_count": 55,
     "authorships": [{"author": {"display_name": "Author A"}}],
     "primary_location": {"source": {"display_name": "Carbon"}},
     "best_oa_location": {"pdf_url": "https://example.org/oa/abc001.pdf"},
     "open_access": {"is_oa": True, "oa_url": "https://example.org/oa/abc001"}},
    {"id": "https://openalex.org/W2",                # 标题只差标点/大小写 → 标题去重
     "display_name": "Copper grain boundary evolution.",
     "publication_year": 2019,
     "cited_by_count": 7,
     "authorships": [{"author": {"display_name": "Author D"}}],
     "primary_location": {"source": {"display_name": "Example Journal"}},
     "abstract_inverted_index": {"Graphene": [0], "domains": [1], "coalesce": [2],
                                 "on": [3], "copper": [4]}},
    {"id": "https://openalex.org/W3",
     "display_name": "Seed layer texturing",
     "publication_year": 2022,
     "cited_by_count": 0,
     "doi": "https://doi.org/10.5555/SEED.003",
     "authorships": [],
     "primary_location": {"source": {"display_name": "Example Journal"}},
     # oa_url 是落地页（不指向 .pdf）→ 契约要求 oa_pdf 只能是 PDF
     "open_access": {"is_oa": True, "oa_url": "https://example.org/oa/seed003"}},
]}

ARXIV_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title>ArXiv Query: search_query=all:graphene</title>
  <entry>
    <id>http://arxiv.org/abs/2401.00001v2</id>
    <published>2024-01-15T00:00:00Z</published>
    <updated>2024-02-02T00:00:00Z</updated>
    <title>Raman modes in
      twisted bilayer graphene</title>
    <summary>We observe layer-dependent Raman modes in twisted bilayer graphene.</summary>
    <author><name>Author A</name></author>
    <author><name>Author B</name></author>
    <link href="http://arxiv.org/abs/2401.00001v2" rel="alternate" type="text/html"/>
    <link title="pdf" href="http://arxiv.org/pdf/2401.00001v2" rel="related"
          type="application/pdf"/>
    <arxiv:doi>10.48550/arXiv.2401.00001</arxiv:doi>
    <arxiv:journal_ref>Example Journal 99, 1 (2024)</arxiv:journal_ref>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2305.12345v1</id>
    <published>2023-05-01T00:00:00Z</published>
    <title>Wafer-scale transfer of graphene films</title>
    <summary>Transfer of graphene films is demonstrated at wafer scale.</summary>
    <author><name>Author E</name></author>
    <link href="http://arxiv.org/abs/2305.12345v1" rel="alternate" type="text/html"/>
  </entry>
</feed>"""

ARXIV_ERROR_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/api/errors#incorrect_id_format_for_bad</id>
    <title>Error</title>
    <summary>incorrect id format for bad</summary>
  </entry>
</feed>"""


def _by_title(results):
    return {r.get("title"): r for r in results or []}


@contextlib.contextmanager
def stubs(eng, crossref=None, openalex=None, arxiv=None):
    """把两个网络出口换成桩；返回调用记录供断言「发了几个请求」。

    crossref/openalex/arxiv 传 Exception 实例即让该源抛错（测部分失败）。"""
    calls = {"json": [], "text": []}

    def _json(url, timeout=None, headers=None):
        calls["json"].append(url)
        if "api.crossref.org" in url:
            if isinstance(crossref, Exception):
                raise crossref
            return CROSSREF_PAYLOAD if crossref is None else crossref
        if "api.openalex.org" in url:
            if isinstance(openalex, Exception):
                raise openalex
            return OPENALEX_PAYLOAD if openalex is None else openalex
        raise AssertionError("unexpected json url: %s" % url)

    def _text(url, timeout=None, headers=None):
        calls["text"].append(url)
        if "export.arxiv.org" in url:
            if isinstance(arxiv, Exception):
                raise arxiv
            return ARXIV_FEED if arxiv is None else arxiv
        raise AssertionError("unexpected text url: %s" % url)

    old_j, old_t = eng._web_http_json, eng._web_http_text
    eng._web_http_json, eng._web_http_text = _json, _text
    try:
        yield calls
    finally:
        eng._web_http_json, eng._web_http_text = old_j, old_t


@contextlib.contextmanager
def no_net(eng):
    """任何网络访问都算失败：用于只该走参数校验/缓存的用例。"""
    def _boom(url, timeout=None, headers=None):
        raise AssertionError("这次调用不该发起网络请求：%s" % url)

    old_j, old_t = eng._web_http_json, eng._web_http_text
    eng._web_http_json, eng._web_http_text = _boom, _boom
    try:
        yield
    finally:
        eng._web_http_json, eng._web_http_text = old_j, old_t


@contextlib.contextmanager
def env(**kv):
    old = {k: os.environ.get(k) for k in kv}
    for k, v in kv.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = str(v)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _clean_env():
    return env(KB_WEB_OFFLINE=None, KB_RAG_OFFLINE=None, KB_WEB_TIMEOUT=None,
               KB_WEB_CACHE_TTL=None, KB_WEB_CACHE_MAX=None,
               KB_WEB_EMAIL=None, UNPAYWALL_EMAIL=None)


def run(ctx):
    eng = load_engine("kbe_web")
    eng._WEB_CACHE.clear()

    # ── ① 三源解析 + 归一 + 跨源去重（limit=20，六条唯一结果全都要在）───────────
    with _clean_env():
        eng._WEB_CACHE.clear()
        with stubs(eng) as calls:
            r = eng.cmd_websearch({"query": "graphene copper nucleation", "limit": 20})
            res = r.get("results") or []
            by = _by_title(res)
            ctx.check("三源全成功：ok=true（调用执行了）+ web_ok=true（确实查到了）",
                      r.get("ok") is True and r.get("web_ok") is True and r.get("errors") == [],
                      (r.get("ok"), r.get("web_ok"), r.get("errors")))
            ctx.check("三个源都真的发起了请求（2 个 JSON 源 + 1 个 XML 源）",
                      len(calls["json"]) == 2 and len(calls["text"]) == 1, calls)
            ctx.check("sources 回显请求的三源", r.get("sources") == ["crossref", "openalex", "arxiv"],
                      r.get("sources"))
            ctx.check("六条唯一结果（4 crossref + 3 openalex + 2 arxiv，跨源重复已合并）",
                      len(res) == 6, [x.get("title") for x in res])
            ctx.check("每条结果字段集合与契约完全一致（多了/少了都不行）",
                      all(set(x) == ITEM_KEYS for x in res),
                      [sorted(set(x) ^ ITEM_KEYS) for x in res if set(x) != ITEM_KEYS][:2])
            ctx.check("ms 是非负整数、首次 cached=false",
                      isinstance(r.get("ms"), int) and r["ms"] >= 0 and r.get("cached") is False,
                      (r.get("ms"), r.get("cached")))

            a = by.get("CVD graphene nucleation on copper") or {}
            ctx.check("Crossref：DOI 归一成小写", a.get("doi") == "10.5555/abc.001", a.get("doi"))
            ctx.check("url 里的 DOI 也跟着归一（同一响应不出现大小写两种写法）",
                      a.get("url") == "https://doi.org/10.5555/abc.001", a.get("url"))
            ctx.check("Crossref：JATS 摘要去标签且可读",
                      "<" not in (a.get("abstract") or "")
                      and "Graphene nucleation on copper" in (a.get("abstract") or ""),
                      a.get("abstract"))
            ctx.check("Crossref：authors/venue/year 解析正确",
                      a.get("authors") == ["Author A", "Consortium X"]
                      and a.get("venue") == "Carbon" and a.get("year") == 2021,
                      (a.get("authors"), a.get("venue"), a.get("year")))
            ctx.check("Crossref：引用数取 is-referenced-by-count", a.get("citations") == 42,
                      a.get("citations"))
            ctx.check("跨源重复条目互补字段：OpenAlex 的 OA PDF 挂到了同一篇上",
                      a.get("oa_pdf") == "https://example.org/oa/abc001.pdf", a.get("oa_pdf"))
            ctx.check("同一 DOI（大小写不同）只保留一条",
                      sum(1 for x in res if (x.get("doi") or "") == "10.5555/abc.001") == 1,
                      sum(1 for x in res if (x.get("doi") or "") == "10.5555/abc.001"))

            d = by.get("Copper grain-boundary evolution") or {}
            ctx.check("标题去重（标点/大小写不同也算同一篇）",
                      len([x for x in res if "grain" in (x.get("title") or "")]) == 1,
                      [x.get("title") for x in res if "grain" in (x.get("title") or "")])
            ctx.check("标题去重时把 OpenAlex 的倒排摘要还原后补进条目",
                      d.get("abstract") == "Graphene domains coalesce on copper", d.get("abstract"))
            ctx.check("标题去重时补年份/引用数（Crossref 那条本来是空的）",
                      d.get("year") == 2019 and d.get("citations") == 7,
                      (d.get("year"), d.get("citations")))

            b = by.get("Raman modes in twisted bilayer graphene") or {}
            ctx.check("arXiv：标题里的换行被压成单空格",
                      b.get("title") == "Raman modes in twisted bilayer graphene",
                      repr(b.get("title")))
            ctx.check("arXiv：pdf 取 link[title=pdf]",
                      b.get("oa_pdf") == "http://arxiv.org/pdf/2401.00001v2", b.get("oa_pdf"))
            ctx.check("arXiv：与 Crossref 同 DOI 合并且保留引用数",
                      b.get("citations") == 3 and b.get("year") == 2024,
                      (b.get("citations"), b.get("year")))
            ctx.check("arXiv：作者解析", b.get("authors") == ["Author A", "Author B"],
                      b.get("authors"))

            w = by.get("Wafer-scale transfer of graphene films") or {}
            ctx.check("arXiv：没有 pdf link 时用 abs→pdf 兜底",
                      w.get("oa_pdf") == "http://arxiv.org/pdf/2305.12345v1", w.get("oa_pdf"))
            ctx.check("arXiv：无期刊时 venue=arXiv、无引用数时 citations=null",
                      w.get("venue") == "arXiv" and w.get("citations") is None,
                      (w.get("venue"), w.get("citations")))

            s = by.get("Seed layer texturing") or {}
            ctx.check("OpenAlex：oa_url 不是 .pdf 时不冒充 oa_pdf",
                      s.get("oa_pdf") is None, s.get("oa_pdf"))
            ctx.check("OpenAlex：citations=0 原样保留（不当成缺失）", s.get("citations") == 0,
                      s.get("citations"))
            ctx.check("摘要一律 ≤400 字", all(len(x.get("abstract") or "") <= 400 for x in res),
                      max(len(x.get("abstract") or "") for x in res))

        # ── ② search_urls：五个入口 + URL 编码 ────────────────────────────────
        eng._WEB_CACHE.clear()
        with stubs(eng):
            r = eng.cmd_websearch({"query": "graphene CVD", "limit": 3})
        urls = r.get("search_urls") or {}
        ctx.check("search_urls 五个入口齐全",
                  set(urls) == {"scholar", "pubmed", "arxiv", "crossref", "openalex"}, sorted(urls))
        ctx.check("search_urls 的 query 已 URL 编码（空格 → +）",
                  all("graphene+CVD" in v for v in urls.values()), urls)
        ctx.check("search_urls 全是 https 绝对地址",
                  all(v.startswith("https://") for v in urls.values()), urls)
        u = eng._web_search_urls('a b&c="d"')
        ctx.check("search_urls 对 & 与引号也做了编码", "a+b%26c%3D%22d%22" in u["scholar"],
                  u["scholar"])
        ctx.check("search_urls 空查询也能构造（离线时仍要能显示入口）",
                  all(v.startswith("https://") for v in eng._web_search_urls("").values()),
                  eng._web_search_urls(""))

        # ── ③ limit 钳制 ─────────────────────────────────────────────────────
        ctx.check("limit 上限 20（99 也不会取 99 条）", eng._web_limit(99) == 20, eng._web_limit(99))
        ctx.check("limit 接受字符串并容错坏值",
                  eng._web_limit("3") == 3 and eng._web_limit("abc") == 5
                  and eng._web_limit(None) == 5,
                  (eng._web_limit("3"), eng._web_limit("abc"), eng._web_limit(None)))
        eng._WEB_CACHE.clear()
        with stubs(eng):
            n2 = len(eng.cmd_websearch({"query": "q limit2", "limit": 2}).get("results") or [])
            n0 = len(eng.cmd_websearch({"query": "q limit0", "limit": 0}).get("results") or [])
        ctx.check("limit=2 只回 2 条", n2 == 2, n2)
        ctx.check("limit=0 钳到 1", n0 == 1, n0)

        # ── ④ year_min ───────────────────────────────────────────────────────
        eng._WEB_CACHE.clear()
        with stubs(eng):
            r = eng.cmd_websearch({"query": "q year", "limit": 20, "year_min": 2020})
            years = [x.get("year") for x in (r.get("results") or [])]
            r_s = eng.cmd_websearch({"query": "q year-str", "limit": 20, "year_min": "2020"})
        ctx.check("year_min=2020 筛掉 2010 与 2019 两条", all((y or 0) >= 2020 for y in years),
                  years)
        ctx.check("year_min=2020 后剩 4 条（2021/2022/2023/2024）", len(years) == 4, years)
        ctx.check("year_min 接受字符串（别因类型不同就静默失效）",
                  len(r_s.get("results") or []) == 4, len(r_s.get("results") or []))

        # ── ⑤ open_access_only ───────────────────────────────────────────────
        eng._WEB_CACHE.clear()
        with stubs(eng):
            r = eng.cmd_websearch({"query": "q oa", "limit": 20, "open_access_only": True})
            r_s = eng.cmd_websearch({"query": "q oa-str", "limit": 20, "open_access_only": "1"})
        res = r.get("results") or []
        ctx.check("open_access_only：每条都有 oa_pdf 或本身是 arXiv 条目",
                  all(x.get("oa_pdf") or x.get("source") == "arxiv" for x in res),
                  [(x.get("title"), x.get("oa_pdf"), x.get("source")) for x in res])
        ctx.check("open_access_only：无 OA PDF 的两条被筛掉",
                  "Domain coalescence in monolayer graphene films" not in _by_title(res)
                  and "Seed layer texturing" not in _by_title(res),
                  [x.get("title") for x in res])
        ctx.check("open_access_only：合并后仍保留 Crossref 那份的引用数（先合并再过滤）",
                  (_by_title(res).get("CVD graphene nucleation on copper") or {}).get("citations") == 42,
                  (_by_title(res).get("CVD graphene nucleation on copper") or {}).get("citations"))
        ctx.check("open_access_only 接受 \"1\"", len(r_s.get("results") or []) == 3,
                  len(r_s.get("results") or []))

        # ── ⑥ 部分源失败：ok=true + errors，其它源照常 ─────────────────────────
        eng._WEB_CACHE.clear()
        with stubs(eng, openalex=TimeoutError("timed out")):
            r = eng.cmd_websearch({"query": "q partial", "limit": 20, "sources": ["crossref", "openalex", "arxiv"]})
        ctx.check("单源超时：ok 与 web_ok 都为 true（至少一个源成功）",
                  r.get("ok") is True and r.get("web_ok") is True,
                  (r.get("ok"), r.get("web_ok")))
        ctx.check("单源超时：errors 记下 {source, error:'timed out'}",
                  r.get("errors") == [{"source": "openalex", "error": "timed out"}], r.get("errors"))
        ctx.check("单源超时：另外两个源的结果照常返回",
                  len(r.get("results") or []) >= 4
                  and any(x.get("source") == "crossref" for x in r.get("results") or []),
                  len(r.get("results") or []))
        ctx.check("单源超时：sources 仍回显请求的三源（不是成功的那两个）",
                  r.get("sources") == ["crossref", "openalex", "arxiv"], r.get("sources"))

        eng._WEB_CACHE.clear()
        with stubs(eng, crossref={"foo": 1}):          # 结构不对 → 解析抛错，不是静默空结果
            r = eng.cmd_websearch({"query": "q badshape"})
        ctx.check("响应结构不对也算该源失败（不静默返回 0 条）",
                  r.get("ok") is True
                  and any(e.get("source") == "crossref" for e in r.get("errors") or []),
                  r.get("errors"))

        eng._WEB_CACHE.clear()
        with stubs(eng, arxiv=ARXIV_ERROR_FEED):
            r = eng.cmd_websearch({"query": "q arxiverr"})
        err = [e for e in (r.get("errors") or []) if e.get("source") == "arxiv"]
        ctx.check("arXiv 返回错误 feed 时识别为失败（不是当成 0 条结果）",
                  bool(err) and "错误" in (err[0].get("error") or ""), err)

        eng._WEB_CACHE.clear()
        with stubs(eng, arxiv="<html><body>blocked by proxy</body></html>"):
            r = eng.cmd_websearch({"query": "q arxivhtml"})
        err = [e for e in (r.get("errors") or []) if e.get("source") == "arxiv"]
        ctx.check("arXiv 返回 HTML（合法 XML 但不是 feed）也算失败，不当 0 条结果",
                  bool(err) and "feed" in (err[0].get("error") or ""), err)
        eng._WEB_CACHE.clear()
        with stubs(eng, arxiv='<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"/>'):
            r = eng.cmd_websearch({"query": "q arxivempty", "sources": ["arxiv"]})
        ctx.check("arXiv 合法空 feed：ok=true、results 为空、无 errors（真的是 0 条）",
                  r.get("ok") is True and r.get("results") == [] and r.get("errors") == [],
                  (r.get("ok"), r.get("errors")))

        # ── ⑦ 全部失败：ok=false ─────────────────────────────────────────────
        eng._WEB_CACHE.clear()
        with stubs(eng, crossref=TimeoutError("timed out"),
                   openalex=RuntimeError("503 Service Unavailable"),
                   arxiv=TimeoutError("timed out")):
            r = eng.cmd_websearch({"query": "q alldead"})
        ctx.check("三源全失败：ok=true（调用本身执行了，不靠 ok 传达「网上没东西」）",
                  r.get("ok") is True, r.get("ok"))
        ctx.check("三源全失败：web_ok=false（这才是「没查到」的信号）",
                  r.get("web_ok") is False, r.get("web_ok"))
        ctx.check("三源全失败：error 明说所有来源都失败",
                  "所有来源都失败" in str(r.get("error")), str(r.get("error"))[:120])
        ctx.check("三源全失败：errors 三条、results 为空",
                  len(r.get("errors") or []) == 3 and (r.get("results") or []) == [],
                  (len(r.get("errors") or []), r.get("results")))
        ctx.check("三源全失败：仍给 search_urls 兜底（让用户能手工检索）",
                  len(r.get("search_urls") or {}) == 5, sorted(r.get("search_urls") or {}))
        ctx.check("三源全失败不入缓存（下一次还能重试）",
                  len(eng._WEB_CACHE) == 0, len(eng._WEB_CACHE))

        # ── ⑧ 离线开关：明确 error，且一个请求都不发 ───────────────────────────
        eng._WEB_CACHE.clear()
        with _clean_env():
            with env(KB_WEB_OFFLINE="1"), stubs(eng) as calls:
                r = eng.cmd_websearch({"query": "q offline"})
                ctx.check("KB_WEB_OFFLINE=1：ok=true + web_ok=false（离线是策略，不是调用失败）",
                          r.get("ok") is True and r.get("web_ok") is False,
                          (r.get("ok"), r.get("web_ok")))
                ctx.check("KB_WEB_OFFLINE=1：error 提到离线并点名 KB_WEB_OFFLINE",
                          "离线模式" in str(r.get("error"))
                          and "KB_WEB_OFFLINE" in str(r.get("error")),
                          str(r.get("error"))[:120])
                ctx.check("KB_WEB_OFFLINE=1：没有发出任何请求",
                          not calls["json"] and not calls["text"], calls)
                ctx.check("KB_WEB_OFFLINE=1：每个请求源都有一条 error 说明",
                          [e.get("source") for e in r.get("errors") or []]
                          == ["crossref", "openalex", "arxiv"], r.get("errors"))
                ctx.check("KB_WEB_OFFLINE=1：results 为空（不能拿缓存或旧结果冒充）",
                          (r.get("results") or []) == [], r.get("results"))
                ctx.check("KB_WEB_OFFLINE=1：仍给 search_urls",
                          len(r.get("search_urls") or {}) == 5, r.get("search_urls"))

            eng._WEB_CACHE.clear()
            with env(KB_RAG_OFFLINE="1"), stubs(eng) as calls:
                r = eng.cmd_websearch({"query": "q offline2"})
                ctx.check("KB_RAG_OFFLINE=1 同样生效，且文案点名是哪个变量",
                          r.get("ok") is True and r.get("web_ok") is False
                          and "KB_RAG_OFFLINE" in str(r.get("error"))
                          and not calls["json"] and not calls["text"],
                          str(r.get("error"))[:140])

            with env(KB_WEB_OFFLINE="true"):
                on = eng._web_offline()
            with env(KB_WEB_OFFLINE="0", KB_RAG_OFFLINE=None):
                off = eng._web_offline()
            ctx.check("离线判定：true 算真、显式 0 不算", on is True and off is False, (on, off))

        # ── ⑨ 缓存：命中 / key 含各维度 / TTL=0 关闭 / 条数上限 ────────────────
        with _clean_env():
            eng._WEB_CACHE.clear()
            with stubs(eng) as calls:
                first = eng.cmd_websearch({"query": "cache q", "limit": 4})
                n1 = len(calls["json"]) + len(calls["text"])
                second = eng.cmd_websearch({"query": "cache q", "limit": 4})
                n2 = len(calls["json"]) + len(calls["text"])
                ctx.check("缓存命中：第二次 cached=true", second.get("cached") is True,
                          second.get("cached"))
                ctx.check("缓存命中：第二次不再发起任何请求", n2 == n1, (n1, n2))
                ctx.check("缓存命中：结果与第一次一致", first.get("results") == second.get("results"),
                          len(second.get("results") or []))
                ctx.check("缓存 key 含 limit：换 limit 必须重新请求",
                          eng.cmd_websearch({"query": "cache q", "limit": 5}).get("cached") is False,
                          None)
                ctx.check("缓存 key 含 sources：换来源必须重新请求",
                          eng.cmd_websearch({"query": "cache q", "limit": 4,
                                             "sources": ["arxiv"]}).get("cached") is False, None)
                ctx.check("缓存 key 含 year_min：换年份必须重新请求",
                          eng.cmd_websearch({"query": "cache q", "limit": 4,
                                             "year_min": 2020}).get("cached") is False, None)
                ctx.check("缓存 key 含 open_access：换开关必须重新请求",
                          eng.cmd_websearch({"query": "cache q", "limit": 4,
                                             "open_access_only": True}).get("cached") is False, None)
                ctx.check("缓存 key 大小写/空白不敏感（同一查询只算一个键）",
                          eng.cmd_websearch({"query": "  CACHE   Q ", "limit": 4}).get("cached") is True,
                          None)

            eng._WEB_CACHE.clear()
            with env(KB_WEB_CACHE_TTL="0"), stubs(eng) as calls:
                eng.cmd_websearch({"query": "ttl-off", "limit": 2})
                n1 = len(calls["json"]) + len(calls["text"])
                r = eng.cmd_websearch({"query": "ttl-off", "limit": 2})
                n2 = len(calls["json"]) + len(calls["text"])
                ctx.check("KB_WEB_CACHE_TTL=0 关闭缓存（第二次仍发请求）",
                          r.get("cached") is False and n2 == n1 * 2, (r.get("cached"), n1, n2))

            eng._WEB_CACHE.clear()
            with env(KB_WEB_CACHE_MAX="2"), stubs(eng):
                for i in range(4):
                    eng.cmd_websearch({"query": "cap-%d" % i, "limit": 2})
                ctx.check("KB_WEB_CACHE_MAX=2 时缓存条数不超过 2", len(eng._WEB_CACHE) <= 2,
                          len(eng._WEB_CACHE))

        # ── ⑩ 参数/来源容错 ──────────────────────────────────────────────────
        with _clean_env():
            eng._WEB_CACHE.clear()
            with no_net(eng):
                empty = eng.cmd_websearch({"query": "   "})
                empty2 = eng.cmd_websearch({})
                unk = eng.cmd_websearch({"query": "q", "sources": ["nope"]})
            ctx.check("query 为空：ok=false（参数错）+ web_ok=false、明说必填、不发请求",
                      empty.get("ok") is False and empty.get("web_ok") is False
                      and "query 必填" in str(empty.get("error"))
                      and empty2.get("ok") is False, str(empty.get("error"))[:100])
            ctx.check("来源全都不认识：ok=false + web_ok=false + 明确原因",
                      unk.get("ok") is False and unk.get("web_ok") is False
                      and "没有可用来源" in str(unk.get("error")),
                      str(unk.get("error"))[:100])

            eng._WEB_CACHE.clear()
            with stubs(eng) as calls:
                r = eng.cmd_websearch({"query": "q unk", "sources": ["crossref", "nope"]})
                ctx.check("未知来源：不致命，进 errors 且只查已知源",
                          r.get("ok") is True
                          and any(e.get("source") == "nope" for e in r.get("errors") or [])
                          and len(calls["json"]) == 1 and not calls["text"], r.get("errors"))
                ctx.check("未知来源：响应 sources 只列真正查过的源",
                          r.get("sources") == ["crossref"], r.get("sources"))
            eng._WEB_CACHE.clear()
            with stubs(eng) as calls:
                r = eng.cmd_websearch({"query": "q strsrc", "sources": "arxiv"})
                ctx.check("sources 也接受逗号/空格分隔的字符串",
                          r.get("sources") == ["arxiv"] and len(calls["text"]) == 1
                          and not calls["json"], r.get("sources"))
            ctx.check("_web_sources 去重保序、忽略空项",
                      eng._web_sources(["arxiv", "ARXIV", "", "crossref"])[0] == ["arxiv", "crossref"],
                      eng._web_sources(["arxiv", "ARXIV", "", "crossref"]))

        # ── ⑪ 归一函数单测（纯函数）────────────────────────────────────────
        with _clean_env():
            ctx.check("_web_doi：剥 doi.org / doi: 前缀并转小写",
                      eng._web_doi("https://doi.org/10.5555/ABC.001") == "10.5555/abc.001"
                      and eng._web_doi("doi:10.5555/ABC.001.") == "10.5555/abc.001",
                      eng._web_doi("https://doi.org/10.5555/ABC.001"))
            ctx.check("_web_doi：非 DOI 一律空（不把 arXiv id 当 DOI）",
                      eng._web_doi("arXiv:2401.00001") == "" and eng._web_doi(None) == "",
                      eng._web_doi("arXiv:2401.00001"))
            ctx.check("_web_year：只接受四位可信年份",
                      eng._web_year("2024-01-15T00:00:00Z") == 2024
                      and eng._web_year("n/a") is None and eng._web_year(None) is None
                      and eng._web_year(999) is None,
                      eng._web_year("2024-01-15T00:00:00Z"))
            ctx.check("_web_error_text：超时统一写成 timed out",
                      eng._web_error_text(TimeoutError("read operation timed out")) == "timed out"
                      and eng._web_error_text(OSError("timed out")) == "timed out",
                      eng._web_error_text(OSError("timed out")))
            ctx.check("_web_clean：长摘要截到 400 字",
                      len(eng._web_clean("x " * 600, eng.WEB_ABSTRACT_CHARS)) == 400,
                      len(eng._web_clean("x " * 600, eng.WEB_ABSTRACT_CHARS)))
            ctx.check("_web_timeout 默认 8 s", eng._web_timeout() == 8.0, eng._web_timeout())
            with env(KB_WEB_TIMEOUT="3"):
                ctx.check("_web_timeout 读 KB_WEB_TIMEOUT", eng._web_timeout() == 3.0,
                          eng._web_timeout())
            with env(KB_WEB_TIMEOUT="-1"):
                ctx.check("_web_timeout 负数回落 8（urlopen(timeout<=0) 会立刻抛）",
                          eng._web_timeout() == 8.0, eng._web_timeout())
            ctx.check("_web_cache_ttl 默认 300、_web_cache_max 默认 64",
                      eng._web_cache_ttl() == 300.0 and eng._web_cache_max() == 64,
                      (eng._web_cache_ttl(), eng._web_cache_max()))
            with env(UNPAYWALL_EMAIL="pool@example.org", KB_WEB_EMAIL=None):
                ctx.check("_web_email 优先 UNPAYWALL_EMAIL", eng._web_email() == "pool@example.org",
                          eng._web_email())
            with env(KB_WEB_EMAIL="kb@example.org", UNPAYWALL_EMAIL="pool@example.org"):
                ctx.check("_web_email 里 KB_WEB_EMAIL 优先于 UNPAYWALL_EMAIL",
                          eng._web_email() == "kb@example.org", eng._web_email())
            with env(KB_WEB_EMAIL=None, UNPAYWALL_EMAIL=None):
                ctx.check("_web_email 都没有时给占位地址（礼貌池不至于空白）",
                          "@" in eng._web_email(), eng._web_email())
            ctx.check("URL 里带上了 mailto（礼貌池）",
                      "mailto=" in eng._web_crossref_url("q", 5)
                      and "mailto=" in eng._web_openalex_url("q", 5),
                      eng._web_openalex_url("q", 5))
            ctx.check("Crossref URL 带 query.bibliographic / select / filter",
                      "query.bibliographic=" in eng._web_crossref_url("q", 5, 2020)
                      and "select=" in eng._web_crossref_url("q", 5, 2020)
                      and "filter=from-pub-date%3A2020-01-01" in eng._web_crossref_url("q", 5, 2020),
                      eng._web_crossref_url("q", 5, 2020))
            ctx.check("OpenAlex URL 带 search / per-page / from_publication_date",
                      "search=" in eng._web_openalex_url("q", 5, 2020)
                      and "per-page=" in eng._web_openalex_url("q", 5, 2020)
                      and "filter=from_publication_date%3A2020-01-01"
                      in eng._web_openalex_url("q", 5, 2020),
                      eng._web_openalex_url("q", 5, 2020))
            ctx.check("arXiv URL 用 all: 前缀 + max_results",
                      "export.arxiv.org/api/query" in eng._web_arxiv_url("q", 5)
                      and "search_query=all:q" in eng._web_arxiv_url("q", 5)
                      and "max_results=" in eng._web_arxiv_url("q", 5),
                      eng._web_arxiv_url("q", 5))
            ctx.check("arXiv URL 多词用 AND 连接（裸多词会被当 OR 召回噪音）",
                      "all:graphene+AND+all:CVD" in eng._web_arxiv_url("graphene CVD", 5),
                      eng._web_arxiv_url("graphene CVD", 5))

        # ── ⑫ 非 JSON 响应必须报错（真 _web_http_json + 假的 text 出口）──────────
        eng._WEB_CACHE.clear()
        real_j, real_t = eng._web_http_json, eng._web_http_text
        eng._web_http_text = lambda url, timeout=None, headers=None: "<html>blocked</html>"
        try:
            err = None
            try:
                eng._web_http_json("https://api.crossref.org/works?q=x")
            except Exception as e:                                # noqa: BLE001
                err = e
            ctx.check("网络出口：返回 HTML（反爬/维护页）时报错而不是当成空结果",
                      isinstance(err, RuntimeError) and "非 JSON" in str(err), str(err)[:100])
        finally:
            eng._web_http_json, eng._web_http_text = real_j, real_t

        # ── ⑬ 分发：main() 与 serve 两条路径都能到达 websearch ─────────────────
        src = ENGINE.read_text(encoding="utf-8")
        ctx.check("引擎命令表里登记了 websearch（main 与 serve 各一处）",
                  len(re.findall(r'"websearch":\s*cmd_websearch', src)) == 2,
                  len(re.findall(r'"websearch":\s*cmd_websearch', src)))
        p = subprocess.run([sys.executable, str(ENGINE), "websearch"],
                           input=json.dumps({"query": "graphene copper"}).encode("utf-8"),
                           capture_output=True, timeout=180,
                           env=dict(os.environ, KB_WEB_OFFLINE="1", PYTHONIOENCODING="utf-8"))
        try:
            out = json.loads(p.stdout.decode("utf-8", "replace"))
        except Exception:                                         # noqa: BLE001
            out = {}
        ctx.check("python kb_engine.py websearch 走通（离线：ok=true / web_ok=false / 退出码 0）",
                  out.get("ok") is True and out.get("web_ok") is False
                  and "离线模式" in str(out.get("error"))
                  and out.get("engine") == eng.VERSION and p.returncode == 0,
                  p.stdout.decode("utf-8", "replace")[:200])
        p2 = subprocess.run([sys.executable, str(ENGINE), "serve"],
                            input=(json.dumps({"id": 7, "command": "websearch",
                                               "payload": {"query": ""}}) + "\n").encode("utf-8"),
                            capture_output=True, timeout=180,
                            env=dict(os.environ, KB_WEB_OFFLINE="1", PYTHONIOENCODING="utf-8"))
        try:
            line = json.loads(p2.stdout.decode("utf-8", "replace").splitlines()[0])
        except Exception:                                         # noqa: BLE001
            line = {}
        ctx.check("serve 分发能到 websearch（插件守护进程用的就是这条路径）",
                  line.get("id") == 7 and (line.get("response") or {}).get("ok") is False
                  and (line.get("response") or {}).get("web_ok") is False,
                  p2.stdout.decode("utf-8", "replace")[:200])

        # ── ⑭ manifest 协同提醒（Lead 负责改 manifest；这里只提示不判失败）──────
        try:
            man = json.loads((REPO / "plugin" / "kbrag.plugin.json").read_text(encoding="utf-8"))
            cmds = (man.get("engine") or {}).get("commands") or []
            if "websearch" not in cmds:
                ctx.info("提醒：manifest 的 engine.commands 还没有 websearch（Lead 负责）——"
                         "在那之前 s_static 的「命令表 ↔ manifest 双向一致」会失败")
        except Exception as e:                                    # noqa: BLE001
            ctx.info("manifest 读取失败：%s" % e)

        eng._WEB_CACHE.clear()
