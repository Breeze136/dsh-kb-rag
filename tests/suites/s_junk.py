"""入库垃圾闸门（KB_JUNK_GATE）：空壳 PDF / 错误页 / 拦截页不得进库。

为什么单独一套：实测 `papers/` 8 个文件里 **2 个**是「文件在、正文不在」——
404 壳（`Access Denied`，211 字符 / 1 页）与 Anubis/Cloudflare 拦截页
（`Making sure you're not a bot!`，1399 字符 / **2 页**）。它们都有文本层，走不到
`no text extracted` 那条分支，于是被当成正常文献入库：进 docs、进分块、进检索语料，
最后被 top-k 捞出来当成"库内证据"。

两条判据（都可回退）：
  · 空壳：PDF < KB_JUNK_MIN_BYTES（默认 4096 B）只是进一步检查的条件，先解析：
    有正文、有图像/矢量内容或加密都不判空壳；只有小且确实没正文（或根本打不开）才拒；
  · 错误页：正文短 + 命中强/弱特征串；强特征还要求全文 ≤ 6000 字符、页数 ≤ 3
    （只靠"短"判不出来——Anubis 页会排成 2 页、1399 字符）。
关掉：`KB_INGEST_JUNK=0`；调阈值：`KB_JUNK_MIN_BYTES` / `KB_JUNK_MIN_CHARS` / `KB_JUNK_MAX_CHARS`。

无模型依赖：嵌入模型不可用时 `_ingest_file` 只建 0 向量，入库判定照常走完。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import load_engine                                      # noqa: E402

SUITE = {"id": "junk", "title": "入库垃圾闸门（空壳/错误页/拦截页）", "tags": ["fast"],
         "needs_models": False}

GOOD_LINES = [
    "Graphene growth on copper by chemical vapour deposition",
    "Monolayer graphene domains nucleate on copper foils and coalesce into a continuous film;",
    "Raman mapping confirms the layer number across the wafer in every sample we measured.",
    "Copper foils were annealed at 1050 C in hydrogen before growth, and methane was introduced",
    "as the carbon source for 30 minutes at a partial pressure of 20 mTorr in the tube.",
    "Domain coalescence reduces the sheet resistance of the transferred film substantially,",
    "and the 2D/G ratio tracks the layer number across the whole wafer in our Raman maps.",
]

BOT_PAGE = [
    "Making sure you're not a bot!",
    "You are seeing this because the administrator of this website has set up",
    "Anubis to protect the server against the scourge of AI companies aggressively",
    "scraping websites. This can and does cause downtime for the websites, which",
    "makes their resources inaccessible for everyone. Anubis is a compromise.",
    "Anubis uses a Proof-of-Work scheme in the vein of Hashcash, a proposed",
    "proof-of-work system for spam reduction. You must wait for the challenge",
    "to be solved before you are granted access to the website.",
]


def _make_pdf(path, lines, pages=1):
    """用 PyMuPDF 造一个合成长度的 PDF（文本层可读）。"""
    import fitz
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page()
        y = 50
        for ln in lines:
            page.insert_textbox(fitz.Rect(36, y, 560, y + 40), ln, fontsize=7)
            y += 18
    doc.save(str(path))
    doc.close()


def run(ctx):
    k = load_engine("kbe_junk")
    gate, min_bytes, min_chars, max_chars = (
        k.KB_JUNK_GATE, k.KB_JUNK_MIN_BYTES, k.KB_JUNK_MIN_CHARS, k.KB_JUNK_MAX_CHARS)
    try:
        # —— A. 纯函数级：两条判据的边界 ——
        ctx.check("小体积 PDF 仅凭体积不拒（尚未解析时放行）", k._shell_reason("a.pdf", 404) is None)
        ctx.check("小体积且确认无正文 → 空壳", "空壳" in (k._shell_reason("a.pdf", 404, "", {}) or ""))
        ctx.check("小体积但有正文 → 放行（不再按体积误杀）",
                  k._shell_reason("a.pdf", 404, "Graphene films on copper.", {}) is None)
        ctx.check("小体积但含图像/矢量或加密 → 不判空壳",
                  k._shell_reason("a.pdf", 404, "", {"_has_nontext": True}) is None
                  and k._shell_reason("a.pdf", 404, "", {"_encrypted": True}) is None)
        ctx.check("小体积且无法打开 → 空壳（无法解析出正文）",
                  "无法解析" in (k._shell_reason("a.pdf", 404, "", {"_unopenable": True}) or ""))
        ctx.check("空壳：1 MB 不判", k._shell_reason("a.pdf", 1048576) is None)
        ctx.check("空壳：非 PDF 不看体积（短 md 得放行）", k._shell_reason("a.md", 200) is None)

        bot_text = " ".join(BOT_PAGE)
        ctx.check("强特征 + 2 页 + %d 字符 → 拦截页" % len(bot_text),
                  bool(k._junk_reason(bot_text, None, {"_pages": 2})))
        ctx.check("短正文但无错误特征 → 放行（补充材料/短讯不得误杀）",
                  k._junk_reason("Supplementary note 1: sample preparation and transfer details.",
                                 None, {"_pages": 1}) is None)
        long_normal = "\n\n".join(GOOD_LINES) * 4
        ctx.check("正常长正文 → 放行", k._junk_reason(long_normal, None, {"_pages": 4}) is None)
        ctx.check("弱特征词出现在长正文里 → 放行（不靠单词误杀）",
                  k._junk_reason("forbidden transitions were measured in the alloy. " * 60,
                                 None, {"_pages": 9}) is None)
        ctx.check("标题命中强特征 → 拒（Access Denied 就是标题本身）",
                  bool(k._junk_reason("short body", "Access Denied", {"_pages": 1})))

        # —— B. 端到端：走真 _ingest_file ——
        try:
            import fitz  # noqa: F401
        except Exception:
            ctx.skip("无 pymupdf，跳过端到端入库判定")
            return

        src = ctx.tmpdir("junk_docs")
        good = src / "good.pdf"
        _make_pdf(good, GOOD_LINES, pages=3)
        shell = src / "shell.pdf"                       # 404 壳：小且打不开 → 解析失败后判空壳
        shell.write_bytes(b"%PDF-1.4\n" + b"Access Denied " * 28 + b"\n%%EOF\n")
        small_valid = src / "small_valid.pdf"           # 小体积但正文可读：先解析，不误杀
        _make_pdf(small_valid, ["Graphene films on copper."], pages=1)
        bot = src / "bot.pdf"                           # 拦截页：文本闸门
        _make_pdf(bot, BOT_PAGE, pages=2)
        scan = src / "scan.pdf"                         # 扫描件：有体积、无文本层 → no text extracted
        import fitz as _fitz
        _doc = _fitz.open()
        _page = _doc.new_page()
        for _i in range(400):                           # 画满矢量形状：文件 ~60 KB，仍无文本层
            _page.draw_rect(_fitz.Rect(10 + (_i % 100), 10 + (_i % 100), 560, 780),
                            color=(0.6, 0.6, 0.6), fill=(0.9, 0.9, 0.95))
        _doc.save(str(scan))
        _doc.close()

        tiny = src / "tiny.pdf"                         # 小空白页：解析后无正文、无图文 → 空壳
        _doc = _fitz.open()
        _doc.new_page()
        _doc.save(str(tiny))
        _doc.close()

        kb = ctx.tmpdir("kb_junk")
        db = k.connect(str(kb))
        files, totals = [], {"added": 0, "updated": 0, "skipped": 0, "errors": 0,
                             "duplicates": 0, "chunks": 0, "vectors": 0, "deferred": 0,
                             "rejected": 0}
        saved_fig = k.KB_FIG_INGEST
        k.KB_FIG_INGEST = False                         # 测试只关心入库判定，不抽图
        try:
            for p in (good, small_valid, shell, bot, scan, tiny):
                k._ingest_file(db, Path(p), False, files, totals)
            db.commit()
        finally:
            k.KB_FIG_INGEST = saved_fig

        by_name = {Path(f["path"]).name: f for f in files}
        ctx.check("正常论文 → added", by_name["good.pdf"]["status"] == "added",
                  by_name["good.pdf"])
        ctx.check("小体积但正文可读的 PDF（<4 KB）→ added（不再被体积闸门误杀）",
                  small_valid.stat().st_size < min_bytes and by_name["small_valid.pdf"]["status"] == "added",
                  (small_valid.stat().st_size, by_name["small_valid.pdf"]["status"]))
        ctx.check("404 壳 → rejected（理由含空壳）",
                  by_name["shell.pdf"]["status"] == "rejected"
                  and "空壳" in (by_name["shell.pdf"].get("reason") or ""), by_name["shell.pdf"])
        ctx.check("拦截页 → rejected（理由含错误页）",
                  by_name["bot.pdf"]["status"] == "rejected"
                  and "错误页" in (by_name["bot.pdf"].get("reason") or ""), by_name["bot.pdf"])
        ctx.check("扫描件（60 KB、无文本层）仍是 error（no text extracted，语义不变）",
                  by_name["scan.pdf"]["status"] == "error"
                  and "no text extracted" in (by_name["scan.pdf"].get("error") or ""),
                  by_name["scan.pdf"])
        ctx.check("小空白 PDF（<4 KB）解析后确认无正文 → rejected（空壳）",
                  by_name["tiny.pdf"]["status"] == "rejected"
                  and "空壳" in (by_name["tiny.pdf"].get("reason") or ""), by_name["tiny.pdf"])
        ctx.check("totals.rejected=3 / added=2 / errors=1",
                  totals["rejected"] == 3 and totals["added"] == 2 and totals["errors"] == 1,
                  {kk: totals[kk] for kk in ("added", "rejected", "errors")})

        rows = db.execute("SELECT title FROM docs").fetchall() if db else []
        titles = [str(r["title"] or "") for r in rows]
        ctx.check("库里只有 2 篇（正常论文 + 小体积有效 PDF；垃圾没进 docs）", len(titles) == 2, titles)
        ctx.check("小体积有效 PDF 的正文进了 docs（标题可读）",
                  any("Graphene films on copper" in t for t in titles), titles)
        ctx.check("库里没有 bot/Denied 标题",
                  not any(("bot" in t) or ("Denied" in t) for t in titles), titles)
        db.close()

        # —— C. force 重灌历史垃圾：旧行要被清掉（否则"报告说拒绝、库里还在"）——
        kb2 = ctx.tmpdir("kb_junk_force")
        db2 = k.connect(str(kb2))
        t2 = {"added": 0, "updated": 0, "skipped": 0, "errors": 0, "duplicates": 0,
              "chunks": 0, "vectors": 0, "deferred": 0, "rejected": 0}
        k.KB_JUNK_GATE = False                       # 模拟"历史版本没有闸门时把它放进库"
        k._ingest_file(db2, Path(bot), False, [], t2)
        db2.commit()
        n_before = db2.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        k.KB_JUNK_GATE = gate
        f3, t3 = [], {"added": 0, "updated": 0, "skipped": 0, "errors": 0, "duplicates": 0,
                      "chunks": 0, "vectors": 0, "deferred": 0, "rejected": 0}
        k._ingest_file(db2, Path(bot), True, f3, t3)  # force 重灌 → 判垃圾 + 清旧行
        db2.commit()
        n_after = db2.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
        ctx.check("force 重灌历史垃圾：报 rejected 且旧行被清掉（removed=true）",
                  bool(f3) and f3[-1].get("status") == "rejected"
                  and f3[-1].get("removed") is True and n_before == 1 and n_after == 0,
                  (n_before, n_after, f3[-1].get("status") if f3 else None))
        db2.close()

        # —— D. 可回退与可调阈值 ——
        k.KB_JUNK_GATE = False
        ctx.check("KB_INGEST_JUNK=0 时两条判据都放行",
                  k._shell_reason("a.pdf", 404, "", {}) is None
                  and k._junk_reason(bot_text, None, {"_pages": 2}) is None)
        k.KB_JUNK_GATE = gate
        k.KB_JUNK_MIN_BYTES = 100
        ctx.check("阈值可调：MIN_BYTES=100 时 404 B 不再判空壳",
                  k._shell_reason("a.pdf", 404, "", {}) is None)
    finally:
        k.KB_JUNK_GATE = gate
        k.KB_JUNK_MIN_BYTES = min_bytes
        k.KB_JUNK_MIN_CHARS = min_chars
        k.KB_JUNK_MAX_CHARS = max_chars
