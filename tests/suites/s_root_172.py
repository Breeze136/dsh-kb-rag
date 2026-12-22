"""1.7.2 续做回归：共享数据根、根路径解析、taxonomy 校验、抽图续抽与进度/重建修复。

全程只写 ctx 沙箱与临时 KB_RAG_CONFIG，不触碰真实用户配置/知识库。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _helpers import ENGINE, REPO, load_engine                           # noqa: E402

SUITE = {"id": "root-172", "title": "1.7.2 数据根 / 续抽 / P3 回归", "tags": ["fast"], "needs_models": False}


class _Env:
    """临时改环境变量，退出时原样恢复（包括原本不存在）。"""
    def __init__(self, **values):
        self.values = values
        self.old = {}

    def __enter__(self):
        for key, value in self.values.items():
            self.old[key] = os.environ.get(key)
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(value)
        return self

    def __exit__(self, *exc):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _run(ctx):
    k = load_engine("kbe_root_172")
    tmp = ctx.tmpdir("root172")
    saved_rec = k._recommended_data_root
    saved_drives = k._windows_fixed_drives
    try:
        # ── A. 推荐数据根：排除系统盘、≥2GB、选剩余最大；无候选回退 LOCALAPPDATA ──
        if sys.platform == "win32":
            k._windows_fixed_drives = lambda: [("C:\\", 900 * 1024 ** 3), ("D:\\", 1 * 1024 ** 3),
                                                ("E:\\", 8 * 1024 ** 3), ("F:\\", 4 * 1024 ** 3)]
            with _Env(SystemDrive="C:"):
                picked = k._recommended_data_root()
            ctx.check("推荐数据根选非系统固定盘中剩余最大的盘（并跳过不足 2GB 的 D）",
                      picked == Path("E:\\") / "kb-rag-data", str(picked))
            k._windows_fixed_drives = lambda: []
            with _Env(SystemDrive="C:", LOCALAPPDATA=str(tmp / "lad")):
                fallback = k._recommended_data_root()
            ctx.check("没有合格数据盘 → 回退 %LOCALAPPDATA%/kb-rag/data",
                      fallback == tmp / "lad" / "kb-rag" / "data", str(fallback))
        k._windows_fixed_drives = saved_drives
        k._recommended_data_root = lambda: str(tmp / "rec")

        cfg = tmp / "cfg" / "config.json"
        base_env = {key: None for key in ("KB_RAG_ROOT", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME")}
        base_env["KB_RAG_CONFIG"] = str(cfg)
        with _Env(**base_env):
            # ── B. show 只读；自动初始化写 config.data_root；解析优先级 ──
            before = k._root_settings(auto_init=False)
            ctx.check("无配置时 root show 不创建文件，kb_root 指向推荐 data_root/kb",
                      before["config_exists"] is False and not cfg.exists()
                      and before["kb_root"] == str(tmp / "rec" / "kb")
                      and before["kb_root_source"] == "recommended", before["kb_root_source"])
            resolved = k.resolve_kb_root(None)
            cfg_json = json.loads(cfg.read_text(encoding="utf-8"))
            ctx.check("首次真实调用自动写入版本 1 的共享配置并解析到 <data_root>/kb",
                      resolved == str(tmp / "rec" / "kb") and cfg_json.get("version") == 1
                      and cfg_json.get("data_root") == str(tmp / "rec"),
                      (resolved, cfg_json))
            ctx.check("配置存在后 _root_settings 报 config:data_root（不是 env 假来源）",
                      k._root_settings()["kb_root_source"] == "config:data_root"
                      and k._root_settings()["hf_hub_cache_source"] == "config:data_root")
            with _Env(KB_RAG_ROOT=str(tmp / "envkb")):
                ctx.check("KB_RAG_ROOT 优先于 config 的 data_root",
                          k.resolve_kb_root(None, auto_init=False) == str(tmp / "envkb"))
                ctx.check("单次显式 kb_root 优先于 KB_RAG_ROOT",
                          k.resolve_kb_root(str(tmp / "argkb"), auto_init=False) == str(tmp / "argkb"))
            rc = k.cmd_root({"action": "ensure"})
            ctx.check("root ensure 复用已有配置、不重写",
                      rc.get("ok") is True and rc.get("created") is False
                      and rc.get("data_root") == str(tmp / "rec"))
            init2 = k.cmd_root({"action": "init", "data_root": str(tmp / "other")})
            ctx.check("root init 对已有配置不静默覆盖",
                      init2.get("ok") is True and init2.get("created") is False
                      and json.loads(cfg.read_text(encoding="utf-8"))["data_root"] == str(tmp / "rec"))
            st = k.cmd_root({"action": "set", "kb_root": str(tmp / "oldkb"),
                             "hf_hub_cache": str(tmp / "hfcfg")})
            ctx.check("root set 写显式 kb_root / hf_hub_cache 并回报 config 来源",
                      st.get("ok") is True and st.get("kb_root") == str(tmp / "oldkb")
                      and st.get("kb_root_source") == "config:kb_root"
                      and st.get("hf_hub_cache") == str(tmp / "hfcfg")
                      and st.get("hf_hub_cache_source") == "config:hf_hub_cache",
                      {x: st.get(x) for x in ("kb_root_source", "hf_hub_cache_source")})
            with _Env(HF_HUB_CACHE=str(tmp / "envhf")):
                ctx.check("HF_HUB_CACHE 优先于 config.hf_hub_cache",
                          k._root_settings()["hf_hub_cache_source"] == "env:HF_HUB_CACHE")
            with _Env(HUGGINGFACE_HUB_CACHE=str(tmp / "envhf2")):
                ctx.check("HUGGINGFACE_HUB_CACHE 优先于 config.hf_hub_cache",
                          k._root_settings()["hf_hub_cache_source"] == "env:HUGGINGFACE_HUB_CACHE")
            with _Env(HF_HOME=str(tmp / "hfhome")):
                hh = k._root_settings()
                ctx.check("HF_HOME/hub 优先于 config.hf_hub_cache",
                          hh["hf_hub_cache"] == str(tmp / "hfhome" / "hub")
                          and hh["hf_hub_cache_source"] == "env:HF_HOME", hh["hf_hub_cache"])
            cleared = k.cmd_root({"action": "set", "kb_root": None, "hf_hub_cache": None})
            ctx.check("root set 传 null 清除显式覆盖，回到 data_root 推导",
                      cleared.get("ok") is True and cleared.get("kb_root_source") == "config:data_root"
                      and cleared.get("hf_hub_cache_source") == "config:data_root")
        # 子进程复现 import 期不得污染来源（此前 root show 把 config 误报成 env:HF_HUB_CACHE）
        env = dict(os.environ)
        env["KB_RAG_CONFIG"] = str(cfg)
        for key in ("KB_RAG_ROOT", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME"):
            env.pop(key, None)
        proc = subprocess.run([sys.executable, str(ENGINE), "root", "show", "{}"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=env, cwd=str(tmp), timeout=60)
        show = json.loads(proc.stdout)
        ctx.check("CLI root show 的 hf source 如实报 config:data_root（无 import 期 env 污染）",
                  proc.returncode == 0 and show.get("ok") is True
                  and show.get("kb_root_source") == "config:data_root"
                  and show.get("hf_hub_cache_source") == "config:data_root",
                  {x: show.get(x) for x in ("kb_root_source", "hf_hub_cache_source")})
        mcp_code = ("import sys; sys.path.insert(0, %r); import engine_client as ec; "
                    "print(ec.default_kb_root())" % str(REPO / "mcp-server"))
        mcp_proc = subprocess.run([sys.executable, "-c", mcp_code], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", env=env, cwd=str(tmp), timeout=60)
        ctx.check("MCP 默认根通过同一 config.json 解析（不再是 ~/.kb-rag）",
                  mcp_proc.returncode == 0
                  and Path(mcp_proc.stdout.strip().splitlines()[-1]) == tmp / "rec" / "kb",
                  mcp_proc.stdout.strip()[-200:] + mcp_proc.stderr.strip()[-200:])
        # 坏配置不覆盖、有 warning
        bad_cfg = tmp / "badcfg" / "config.json"
        bad_cfg.parent.mkdir(parents=True, exist_ok=True)
        bad_cfg.write_text("{ bad json", encoding="utf-8")
        with _Env(KB_RAG_CONFIG=str(bad_cfg)):
            bad_info = k._root_settings(auto_init=False)
            bad_init = k.cmd_root({"action": "ensure"})
            ctx.check("损坏 config.json：warning 可见、root ensure 不覆盖原文件",
                      bool(bad_info["warnings"]) and bad_init.get("ok") is False
                      and bad_cfg.read_text(encoding="utf-8") == "{ bad json")
        ctx.check("connect() 设置 SQLite busy timeout（KB_SQLITE_TIMEOUT=7 → 7000ms）",
                  _busy_timeout_ok(k, tmp / "busy", ctx))

        # ── C. taxonomy.json 结构错误可见且不逐字符拆关键词 ──
        tdir = tmp / "tax"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "taxonomy.json").write_text("{ 这不是合法 JSON", encoding="utf-8")
        empty, warn = k._library_taxonomy_checked(str(tdir))
        ctx.check("坏 taxonomy.json：返回空表 + warning（不再静默）",
                  empty == {} and any("无法解析" in w for w in warn), warn)
        (tdir / "taxonomy.json").write_text(json.dumps({
            "Demo": {"label": "示例", "keywords": "alpha beta",
                     "subdomains": {"good": ["alpha"], "bad": "abcdef"}},
            "broken": "not an object",
        }), encoding="utf-8")
        tax, warn2 = k._library_taxonomy_checked(str(tdir))
        joined = "；".join(warn2)
        ctx.check("taxonomy.json：subdomains 值不是 list 时忽略该子领域 + warning（不拆成单字符）",
                  "bad" not in tax.get("demo", {}).get("subdomains", {})
                  and tax.get("demo", {}).get("subdomains", {}).get("good") == ["alpha"]
                  and "bad" in joined and "数组" in joined, (tax, warn2))
        ctx.check("taxonomy.json：keywords 非 list / 领域配置非对象都不崩且有 warning",
                  tax.get("demo", {}).get("keywords") == []
                  and "keywords" in joined and "broken" in joined, joined)

        # ── D. 文件命名 / slug 边界 ──
        ctx.check("空标题不再留下悬空的 ' - '",
                  " - " not in k._lib_filename({"authors": "Author A", "year": 2024, "title": ""}))
        long_name = k._lib_filename({"authors": "Author A", "year": 2024, "title": "x" * 300})
        ctx.check("超长单词标题也硬截断到总长 ≤150（含 .pdf）",
                  len(long_name) <= 150 and long_name.endswith(".pdf"), len(long_name))
        ctx.check("_lib_slug 对 ASCII 统一小写（2D-MATERIALS == 2d-materials）",
                  k._lib_slug("2D-MATERIALS") == k._lib_slug("2d-materials") == "2d-materials",
                  (k._lib_slug("2D-MATERIALS"), k._lib_slug("2d-materials")))

        # ── E. 入库进度：处理前就写入 current（单文件不再显示空 current）──
        pdir = tmp / "prog"
        pdir.mkdir(parents=True, exist_ok=True)
        txt = pdir / "single.txt"
        txt.write_text("Graphene growth on copper. Raman spectra confirm the film.\n", encoding="utf-8")
        live = pdir / "live.json"
        seen_current = []
        orig_ingest_file = k._ingest_file
        try:
            def fake_ingest(db, f, force, files, totals, meta=None):
                seen_current.append(json.loads(live.read_text(encoding="utf-8")).get("current"))
                files.append({"path": str(f), "status": "added"})
                totals["added"] += 1
            k._ingest_file = fake_ingest
            r = k.cmd_ingest({"kb_root": str(tmp / "kbprog"), "paths": [str(txt)],
                              "live_progress_path": str(live)})
        finally:
            k._ingest_file = orig_ingest_file
        ctx.check("单文件入库处理前 live progress 已带上当前文件名",
                  r.get("totals", {}).get("added") == 1 and seen_current == ["single.txt"],
                  seen_current)

        # ── F. 抽图：失败前不丢；按 next_page 续抽；rebuild 未变文档不强制重抽 ──
        try:
            import pymupdf as fitz
        except Exception:
            ctx.skip("无 pymupdf，跳过抽图续抽回归")
        figtmp = tmp / "fig"
        figtmp.mkdir(parents=True, exist_ok=True)
        pdf = figtmp / "multi.pdf"
        doc = fitz.open()
        for i in range(3):
            page = doc.new_page()
            page.insert_text((50, 50), "Page %d of a synthetic graphene figure document." % (i + 1))
        doc.save(str(pdf))
        doc.close()
        kb = figtmp / "kb"
        db = k.connect(kb)
        try:
            sha = k.hashlib.sha256(pdf.read_bytes()).hexdigest()
            db.execute("INSERT INTO docs(path,title,authors,year,kind,sha256,size,mtime,chunk_count,indexed_at,indexed_with) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (str(pdf), "Doc", "A", 2024, "pdf", sha, pdf.stat().st_size,
                        pdf.stat().st_mtime, 1, time.time(), k.PARSER_TOKEN))
            db.commit()
            doc_id = db.execute("SELECT id FROM docs").fetchone()[0]
            orig = (k._fig_regions, k._fig_blocks, k._fig_caption, k._fig_refine, k._fig_render)
            def fake_regions(page):
                return [("bitmap", fitz.Rect(50, 100, 250, 250))], 100000.0
            def fake_render(page, rect, dest, stem):
                Path(dest).mkdir(parents=True, exist_ok=True)
                out = Path(dest) / (stem + ".png")
                out.write_bytes(b"fake")
                return {"path": out, "w": 100, "h": 100, "bytes": 4}
            try:
                k._fig_regions = fake_regions
                k._fig_blocks = lambda page: []
                k._fig_caption = lambda blocks, rect: ("Fig", "caption")
                k._fig_refine = lambda rect, blocks: rect
                k._fig_render = fake_render
                s1 = k.extract_figures(db, doc_id, pdf, max_doc=1)
                n1 = db.execute("SELECT COUNT(*) FROM figures WHERE doc_id=?", (doc_id,)).fetchone()[0]
                incomplete1 = k._figures_incomplete(db, doc_id, pdf)
                s2 = k.extract_figures(db, doc_id, pdf, max_doc=2)
                s3 = k.extract_figures(db, doc_id, pdf, max_doc=3)
                n3 = db.execute("SELECT COUNT(*) FROM figures WHERE doc_id=?", (doc_id,)).fetchone()[0]
                pages = [r[0] for r in db.execute("SELECT page FROM figures WHERE doc_id=? ORDER BY id", (doc_id,))]
                s4 = k.extract_figures(db, doc_id, pdf)
                state = json.loads((kb / "figures" / str(doc_id) / ".state.json").read_text(encoding="utf-8"))
            finally:
                k._fig_regions, k._fig_blocks, k._fig_caption, k._fig_refine, k._fig_render = orig
            ctx.check("抽图被每篇上限截断后写 state.next_page，第二次按页续抽并最终完成",
                      s1.get("added") == 1 and s1.get("truncated") is True and s1.get("next_page") == 1
                      and incomplete1 is True and s2.get("resumed") is True and s2.get("added") == 1
                      and s3.get("added") == 1 and s3.get("truncated") is False
                      and n1 == 1 and n3 == 3 and pages == [1, 2, 3],
                      (s1, s2, s3, pages))
            ctx.check("抽图完成后 state.done=true；再次调用走 skipped 不重复插入",
                      state.get("done") is True and state.get("count") == 3
                      and s4.get("added") == 0 and s4.get("skipped") == 3, (state, s4))
            # 预算截断 → 下一次续抽；用慢渲染让第 1 页完成、预算在第 2 页耗尽
            pdf2 = figtmp / "budget.pdf"
            doc = fitz.open()
            for i in range(2):
                page = doc.new_page()
                page.insert_text((50, 50), "Budget resume page %d." % (i + 1))
            doc.save(str(pdf2)); doc.close()
            db.execute("INSERT INTO docs(path,title,authors,year,kind,sha256,size,mtime,chunk_count,indexed_at,indexed_with) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (str(pdf2), "Budget", "A", 2024, "pdf", k.hashlib.sha256(pdf2.read_bytes()).hexdigest(),
                        pdf2.stat().st_size, pdf2.stat().st_mtime, 1, time.time(), k.PARSER_TOKEN))
            db.commit()
            doc2 = db.execute("SELECT id FROM docs WHERE path=?", (str(pdf2),)).fetchone()[0]
            orig_render = k._fig_render
            first = [True]
            def slow_first(page, rect, dest, stem):
                if first[0]:
                    first[0] = False
                    time.sleep(0.08)
                return fake_render(page, rect, dest, stem)
            try:
                k._fig_regions, k._fig_blocks, k._fig_caption, k._fig_refine = fake_regions, lambda page: [], lambda blocks, rect: ("Fig", "caption"), lambda rect, blocks: rect
                k._fig_render = slow_first
                b1 = k.extract_figures(db, doc2, pdf2, budget_s=0.05, max_doc=10)
                k._fig_render = fake_render
                b2 = k.extract_figures(db, doc2, pdf2, max_doc=10)
                nb = db.execute("SELECT COUNT(*) FROM figures WHERE doc_id=?", (doc2,)).fetchone()[0]
            finally:
                k._fig_regions, k._fig_blocks, k._fig_caption, k._fig_refine, k._fig_render = orig
            ctx.check("预算截断后 next_page>0，下一次 force=false 调用续抽补齐剩余页",
                      b1.get("truncated") is True and b1.get("reason") == "budget"
                      and int(b1.get("next_page") or 0) >= 1 and b2.get("resumed") is True
                      and b2.get("truncated") is False and nb == 2, (b1, b2, nb))
        finally:
            db.close()

        # rebuild 未变文档（force=True 但 sha 相同）不得强制重抽图
        rb = tmp / "rebuild"
        rb.mkdir(parents=True, exist_ok=True)
        pdf3 = figtmp / "unchanged.pdf"
        doc = fitz.open()
        doc.new_page().insert_text((50, 50), "Unchanged graphene document for rebuild figure check.")
        doc.save(str(pdf3)); doc.close()
        db = k.connect(rb / "kb")
        orig_extract, orig_get_emb = k.extract_figures, k.get_embedder
        calls = []
        try:
            k.extract_figures = lambda db, doc_id, f, force=False, **kw: (calls.append(bool(force)) or
                {"added": 0, "skipped": 0, "truncated": False, "pages": 0, "ms": 0})
            k.get_embedder = lambda: None
            gate = getattr(k, "KB_JUNK_GATE", True)
            k.KB_JUNK_GATE = False
            try:
                files, totals = [], {key: 0 for key in ("added", "updated", "skipped", "errors", "duplicates",
                                                       "chunks", "vectors", "figures", "meta_updated",
                                                       "meta_changed", "changed", "not_indexed", "deferred", "rejected")}
                k._ingest_file(db, pdf3, False, files, totals)
                k._ingest_file(db, pdf3, True, files, totals)
            finally:
                k.KB_JUNK_GATE = gate
        finally:
            k.extract_figures, k.get_embedder = orig_extract, orig_get_emb
            db.close()
        ctx.check("rebuild(force=true) 对 sha256 未变的 PDF 不强制重抽图（force=false）",
                  len(calls) == 2 and calls == [False, False], calls)

        # ── G. 安装器收尾：冒烟临时目录回退 & 旧 Codex PS 脚本接入共享数据根 ──
        ps_install = (REPO / "scripts" / "install.ps1").read_text(encoding="utf-8-sig")
        sh_install = (REPO / "scripts" / "install.sh").read_text(encoding="utf-8")
        verify_py = (REPO / "scripts" / "lib" / "verify_install.py").read_text(encoding="utf-8")
        ctx.check("引擎冒烟优先在 <DSH_HOME>/kb-rag/tmp 建目录（受限 TEMP 时仍可跑）",
                  '$smokeBase = Join-Path $KbHome "tmp"' in ps_install
                  and 'SMOKE_BASE="$KB_HOME/tmp"' in sh_install
                  and ".kb-rag-verify-tmp" in verify_py)
        codex_ps = (REPO / "scripts" / "install-codex.ps1").read_text(encoding="utf-8-sig")
        ctx.check("旧 install-codex.ps1 未传 -KbRoot 时接共享 config / root ensure（不是无条件 ~/.kb-rag）",
                  "Read-KbragConfig" in codex_ps and "Invoke-KbragRootCommand" in codex_ps
                  and 'Invoke-KbragRootCommand -PythonExe $py.Exe -Engine $Layout.Engine -Action $rootAction' in codex_ps)
    finally:
        k._recommended_data_root = saved_rec
        k._windows_fixed_drives = saved_drives


def _busy_timeout_ok(k, root, ctx):
    old = os.environ.get("KB_SQLITE_TIMEOUT")
    try:
        os.environ["KB_SQLITE_TIMEOUT"] = "7"
        db = k.connect(str(root))
        try:
            got = db.execute("PRAGMA busy_timeout").fetchone()[0]
        finally:
            db.close()
        return int(got) == 7000
    finally:
        if old is None:
            os.environ.pop("KB_SQLITE_TIMEOUT", None)
        else:
            os.environ["KB_SQLITE_TIMEOUT"] = old


def run(ctx):
    _run(ctx)
