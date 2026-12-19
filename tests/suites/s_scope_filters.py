"""1.8.0 检索范围过滤：doc_id / path_prefix。

用临时库手写 docs/chunks，只走 keyword 检索（不加载嵌入模型）。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import load_engine                                  # noqa: E402

SUITE = {"id": "scope-filters", "title": "检索范围过滤（doc_id / path_prefix）",
         "tags": ["fast"], "needs_models": False}


def _build_kb(ctx, eng):
    kb = ctx.tmpdir("scope_filters_kb")
    papers = kb / "papers"
    paths = [
        papers / "sub" / "a.pdf",
        papers / "sub" / "b.pdf",
        papers / "sub2" / "c.pdf",
        papers / "other.pdf",
    ]
    for p in paths:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1.4 stub")
    db = eng.connect(str(kb))
    try:
        for i, p in enumerate(paths, 1):
            db.execute(
                "INSERT INTO docs(id,path,title,kind,chunk_count,indexed_at) VALUES(?,?,?,?,?,?)",
                (i, str(p), "Scope paper %d" % i, "pdf", 1, 1.0),
            )
            db.execute(
                "INSERT INTO chunks(doc_id,section,weight,seq,text) VALUES(?,?,?,?,?)",
                (i, "Methods", 1.0, 0, "graphene growth scope test paper %d" % i),
            )
        db.commit()
    finally:
        db.close()
    return kb, paths


def _search_ids(eng, kb, filters):
    r = eng.cmd_search({"kb_root": str(kb), "query": "graphene scope test",
                        "mode": "keyword", "cache": "off", "depth": "quick",
                        "filters": filters})
    return sorted(int(x["doc_id"]) for x in (r.get("results") or []))


def run(ctx):
    eng = load_engine("kbe_scope_filters")
    kb, paths = _build_kb(ctx, eng)

    got = _search_ids(eng, kb, {"doc_id": 2})
    ctx.check("filters.doc_id 只返回指定单篇", got == [2], got)

    got = _search_ids(eng, kb, {"path_prefix": str(paths[0].parent)})
    ctx.check("filters.path_prefix（目录）只命中该目录下文档", got == [1, 2], got)

    got = _search_ids(eng, kb, {"path_prefix": str(paths[0])})
    ctx.check("filters.path_prefix（文件）只命中该文件", got == [1], got)

    got = _search_ids(eng, kb, {"path_prefix": str(paths[0].parent) + "2"})
    ctx.check("path_prefix 不误伤同前缀兄弟目录（sub 不匹配 sub2）", got == [3], got)

    r = eng.cmd_search({"kb_root": str(kb), "query": "graphene scope test",
                        "mode": "keyword", "cache": "off", "depth": "quick",
                        "filters": {"doc_id": 1}})
    first = (r.get("results") or [{}])[0]
    ctx.check("检索结果带 doc_id / seq，可供下一轮范围过滤与审计引用",
              first.get("doc_id") == 1 and isinstance(first.get("seq"), int),
              {"doc_id": first.get("doc_id"), "seq": first.get("seq")})

    bad = None
    try:
        eng.build_where({"doc_id": "not-an-id"})
    except ValueError as e:
        bad = str(e)
    ctx.check("非法 doc_id 明确报错，而非静默全库检索",
              bad is not None and "doc_id" in bad, bad)

    # 宿主侧把两个范围字段接到 schema/参数里（静态守卫，避免只在引擎可用）
    src = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    ctx.check("DSH filterSchema 暴露 doc_id / path_prefix",
              'doc_id: { type: "integer"' in src and 'path_prefix: { type: "string"' in src)
    ctx.check("DSH 渲染结果给出 doc_id / seq 索引行",
              'idBits.push("doc_id=" + r.doc_id)' in src
              and 'idBits.push("seq=" + r.seq)' in src)
    srv = (REPO / "mcp-server" / "server.py").read_text(encoding="utf-8")
    ctx.check("MCP kb_search / kb_rag 签名与 filters 接住 doc_id / path_prefix",
              srv.count("doc_id: int | None = None") >= 2
              and srv.count('("doc_id", doc_id)') >= 2
              and srv.count('("path_prefix", path_prefix)') >= 2)
