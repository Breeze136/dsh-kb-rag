"""文献目录树 `library` 命令的行为契约（按领域分类的 PDF 目录树）。

守什么（每条断言都是一句可判真伪的话，失败时有具体数值）：
  · 树形态 `<target>/<领域>/<子领域>/<作者 年 - 标题>.pdf`，落位篇数与 docs 对得上；
  · `index.csv` 是 UTF-8-sig、14 列固定表头、一行一篇；
  · `catalog.html` 自包含（无外链 CSS/JS、无 http://），每篇标题在内，`doi.org` 只对有 DOI 的篇目出现；
  · 硬链接落位（同 inode + nlink≥2）与 `mode=copy`（不同 inode、字节相同）；
  · 连续两次 build 幂等；改标题/删一篇后 prune 只清自己 `.library-state.json` 记录过的路径
    （用户自己放进 target 的文件不动）；`prune=false` 时确实不清，源文件已不在的旧落位
    默认保留、只有 `prune="force"` 才清；
  · `plan` / `stats` 只读不落盘（库不存在就报错，不替你建空库）；`min_score=999` 时全部进
    `00-uncategorized`；
  · `include_non_pdf` 默认把 .txt/.md 记进 skipped 并给原因，开了才纳入；
  · 源文件缺失 → 进 skipped 且不影响其他篇落位；
  · 标题里带 `../`、`..\\`、`<`、`:` 等字符时落位路径仍留在 target 内（`os.path.commonpath` 校验）；
  · 引擎不内置任何领域分类表或关键词：没有 `<kb_root>/taxonomy.json` 时全部进
    `00-uncategorized`；只有用户提供 taxonomy.json 后才按关键词归类；
  · `taxonomy.json` 是唯一分类来源（文件里的领域 label/keywords 生效；坏文件按“无分类表”处理）；
    CLI 一次性调用输出单行 JSON。

夹具：fitz 生成 5 篇单页合成 PDF（石墨烯 CVD、石墨烯器件、占位领域甲的 alpha 样张、占位领域乙的
gamma 样张、会议记录）+ 2 篇 .txt/.md；题材以石墨烯与占位词（alpha/beta/gamma/delta）为主。
分类测试使用测试专用 `TEST_TAXONOMY`（运行时写入临时库根的 taxonomy.json，不是引擎内置表）。
元数据（标题/作者/年份/期刊/DOI）入库后用 SQL 钉死，因此每篇的归类得分是确定的数值，
不会随 PDF 元数据启发式漂移。
无模型依赖（`needs_models: False`）：分类只读标题/期刊/正文关键词，不调模型；嵌入模型不可用时
入库只建 0 向量，全部断言照旧成立（实测 vectors=0 同样全绿），全程不联网。
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import load_engine                                       # noqa: E402

SUITE = {"id": "library", "title": "文献目录树（按领域分类 / 硬链接 / prune）", "tags": ["fast"],
         "needs_models": False}

CSV_HEADER = ["领域", "领域ID", "子领域", "标题", "作者", "年份", "期刊", "DOI",
              "文件", "相对路径", "大小MB", "分块", "命中关键词", "归类得分"]
META_FILES = {"index.csv", "catalog.html", "README.md", ".library-state.json"}
UNCATEGORIZED = "00-uncategorized"

# 每篇写成"标题 + 摘要/方法"两段：正文关键词足够把子领域分开，同时每篇再补 26 行填充文本把
# 文件撑到 ~7.7 KB（<4096 B 会被 KB_JUNK_GATE 当空壳 PDF 拒掉）。
PAPERS = {
    "graphene_cvd.pdf": [
        "Graphene growth by chemical vapour deposition on copper foils", "",
        "Abstract",
        "Monolayer graphene domains nucleate on copper foils and coalesce into a continuous film.",
        "Copper foils were annealed at 1050 C in hydrogen before the methane was introduced.",
    ],
    "graphene_transfer.pdf": [
        "Transfer-free graphene transistors on sapphire", "",
        "Abstract",
        "We fabricate graphene field effect transistors and measure the contact resistance.",
        "The channel was transferred with a polymer support and patterned by lithography.",
    ],
    "alpha.pdf": [
        "Alpha response in a synthetic taxonomy sample", "",
        "Abstract",
        "The alpha response is compared with a beta dosage in every trial.",
        "A second line records only the synthetic control values.",
    ],
    "beta.pdf": [
        "Gamma pattern in a synthetic taxonomy sample", "",
        "Abstract",
        "The gamma pattern is recorded together with a delta level in every trial.",
        "A second line records only the synthetic control values.",
    ],
    "meeting.pdf": [
        "Weekly group meeting notes", "",
        "Attendance was complete and the chair summarised the schedule for next term.",
        "Nobody volunteered for the journal club summary, so the topic moves to next month.",
        "The room booking for the seminar series is unchanged.",
    ],
}
FILLER = "Filler line %d keeps the file above the empty-shell gate of four kilobytes."

# 钉死的元数据：(title, authors, year, journal, doi)
META = {
    "graphene_cvd.pdf": ("Graphene growth by chemical vapour deposition on copper foils",
                         "Author A; Author B", 2024, "Carbon", "10.5555/12345678"),
    "graphene_transfer.pdf": ("Transfer-free graphene transistors on sapphire",
                              "Author C", 2022, "Example Journal", None),
    "alpha.pdf": ("Alpha response in a synthetic taxonomy sample",
                  "Author D; Author E", 2020, "Example Journal", None),
    "beta.pdf": ("Gamma pattern in a synthetic taxonomy sample",
                 "Author F", 2021, "Example Journal", "10.5555/87654321"),
    "meeting.pdf": ("Weekly group meeting notes", None, None, None, None),
}

# 由「作者姓氏 + 年 + 标题」拼出的确定性落位路径（`_lib_filename` 的契约）
REL_EXPECTED = {
    "graphene_cvd.pdf":
        "graphene-example/growth/A 2024 - Graphene growth by chemical vapour deposition on copper foils.pdf",
    "graphene_transfer.pdf":
        "graphene-example/devices/C 2022 - Transfer-free graphene transistors on sapphire.pdf",
    "alpha.pdf":
        "alpha-example/s1/D 2020 - Alpha response in a synthetic taxonomy sample.pdf",
    "beta.pdf":
        "beta-example/first/F 2021 - Gamma pattern in a synthetic taxonomy sample.pdf",
    "meeting.pdf":
        "00-uncategorized/general/Unknown n.d. - Weekly group meeting notes.pdf",
}
# 测试专用分类表（只在临时库根写 taxonomy.json；引擎 DEFAULT_TAXONOMY 为空）。
TEST_TAXONOMY = {
    "graphene-example": {
        "label": "石墨烯示例",
        "keywords": ["graphene", "monolayer"],
        "subdomains": {
            "growth": ["chemical vapour deposition", "nucleate", "monolayer"],
            "devices": ["transistor", "transfer", "contact"],
        },
    },
    "alpha-example": {
        "label": "占位领域甲",
        "keywords": ["alpha", "beta"],
        "subdomains": {"s1": ["alpha"], "s2": ["beta"]},
    },
    "beta-example": {
        "label": "占位领域乙",
        "keywords": ["gamma", "delta"],
        "subdomains": {"first": ["gamma"], "second": ["delta"]},
    },
}
# 同一批夹具的确定得分：标题命中 ×3 + 正文命中 ×1（同一关键词只计一次），按 TEST_TAXONOMY 算出；
# 改分类表或匹配规则时这里要跟着更新。
SCORE_EXPECTED = {"graphene_cvd.pdf": 4, "graphene_transfer.pdf": 3, "alpha.pdf": 4,
                  "beta.pdf": 4}


# ------------------------------------------------------------------ 小工具

def _make_pdf(path, lines):
    """单页合成 PDF（文本层可读、体积 > 空壳闸门 4096 B）。"""
    import fitz
    doc = fitz.open()
    page = doc.new_page()
    y = 50.0
    for line in list(lines) + [FILLER % i for i in range(26)]:
        page.insert_textbox(fitz.Rect(36, y, 560, y + 14), line, fontsize=8)
        y += 14
    doc.save(str(path))
    doc.close()


def _files(root):
    """root 下所有普通文件的相对 posix 路径。"""
    return {p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file()}


def _placed_files(root):
    """只数"落了文献"的文件：去掉 index.csv / catalog.html / README.md / .library-state.json。"""
    return {rel for rel in _files(root) if Path(rel).name not in META_FILES}


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _inside(path, root):
    """落位路径是否仍在 target 内（Windows 大小写不敏感，用 normcase 对齐）。"""
    try:
        a = os.path.normcase(str(Path(path).resolve()))
        b = os.path.normcase(str(Path(root).resolve()))
        return os.path.commonpath([a, b]) == b
    except ValueError:                       # 不同盘符 → 必然不在 target 内
        return False


def _csv_rows(path):
    with Path(path).open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    return rows[0], rows[1:]


def _state(target):
    return json.loads((Path(target) / ".library-state.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------------ 用例

def run(ctx):
    try:
        import fitz  # noqa: F401
    except Exception:                                             # noqa: BLE001
        ctx.skip("没有 PyMuPDF（fitz），生不出合成 PDF：目录树落位链路要真实 PDF 文件")

    k = load_engine("kbe_library")
    keep_fig = k.KB_FIG_INGEST
    k.KB_FIG_INGEST = False                                       # 只验目录树，不抽图
    t0 = time.time()
    try:
        _run(ctx, k)
    finally:
        k.KB_FIG_INGEST = keep_fig
        ctx.info("library 套件耗时 %.1f s" % (time.time() - t0))


def _run(ctx, k):
    # —— A. 分类表与打分（纯函数层，先钉判据）——
    ctx.info("—— A. 分类表 / 打分公式（纯函数）——")
    tax = k.DEFAULT_TAXONOMY
    ctx.check("UNCATEGORIZED 常量就是 00-uncategorized", k.UNCATEGORIZED == UNCATEGORIZED,
              k.UNCATEGORIZED)
    ctx.check("DEFAULT_TAXONOMY 为空：引擎不内置任何领域分类表或关键词",
              tax == {}, sorted(tax))

    mini = {"d1": {"label": "D1", "keywords": ["alpha", "beta"],
                   "subdomains": {"s1": ["alpha"], "s2": ["beta"]}}}
    row = {"title": "Alpha study", "journal": "beta journal"}
    got = k._library_classify(row, "alpha beta gamma", mini, 3)
    ctx.check("打分：标题命中 ×3 + 期刊命中 ×2 = 5，子领域取标题命中的 s1",
              got == ("d1", "s1", 5, ["alpha", "beta"]), got)
    got6 = k._library_classify(row, "alpha beta", mini, 6)
    ctx.check("min_score=6 时同一篇进 00-uncategorized（得分仍如实报 5）",
              got6 == (UNCATEGORIZED, "general", 5, ["alpha", "beta"]), got6)
    got0 = k._library_classify({"title": "nothing here", "journal": ""}, "", mini, 3)
    ctx.check("一个关键词都不命中 → 得分 0 且进 00-uncategorized",
              got0 == (UNCATEGORIZED, "general", 0, []), got0)
    got_no_tax = k._library_classify(row, "alpha beta gamma", {}, 3)
    ctx.check("分类表为空 → 正文全是关键词也不归类（00-uncategorized，得分 0）",
              got_no_tax == (UNCATEGORIZED, "general", 0, []), got_no_tax)

    tdir = ctx.tmpdir("taxonomy_pure")
    none_yet = k._library_taxonomy(str(tdir))
    (tdir / "taxonomy.json").write_text(json.dumps({
        "d1": {"label": "示例领域", "keywords": ["alpha"],
               "subdomains": {"s1": ["alpha"]}},
        "d2": {"label": "另一个示例", "keywords": ["qqq"]}}, ensure_ascii=False), encoding="utf-8")
    loaded = k._library_taxonomy(str(tdir))
    (tdir / "taxonomy.json").write_text("{ 这不是合法 JSON", encoding="utf-8")
    broken = k._library_taxonomy(str(tdir))
    (tdir / "taxonomy.json").unlink()
    ctx.check("没有 taxonomy.json → 空分类表（没有可回落的默认领域）",
              none_yet == {}, sorted(none_yet))
    ctx.check("taxonomy.json 是唯一分类表来源：读到 d1/d2 的 label、keywords 与子领域",
              len(loaded) == 2 and loaded["d1"]["label"] == "示例领域"
              and loaded["d1"]["keywords"] == ["alpha"]
              and loaded["d1"]["subdomains"] == {"s1": ["alpha"]}
              and loaded["d2"]["label"] == "另一个示例",
              loaded)
    ctx.check("坏 taxonomy.json 不阻断构建，也不回落到任何内置表（按空表处理）",
              broken == {}, sorted(broken))

    ctx.check("无作者无年份 → 'Unknown n.d. - 标题.pdf'",
              k._lib_filename({"authors": None, "year": None, "title": "untitled thing"})
              == "Unknown n.d. - untitled thing.pdf",
              k._lib_filename({"authors": None, "year": None, "title": "untitled thing"}))
    long_fn = k._lib_filename({"authors": "Author G", "year": 2019,
                               "title": "A very long synthetic title " * 12})
    ctx.check("长标题在词边界截断（≤155 字符、仍以 .pdf 结尾、不切词）",
              len(long_fn) <= 155 and long_fn.endswith(".pdf") and "  " not in long_fn
              and not long_fn[:-4].endswith(" "),
              "len=%d tail=%r" % (len(long_fn), long_fn[-26:]))
    unsafe = k._lib_filename({"authors": "A", "year": 2020,
                              "title": "../../etc/passwd <x>:y|z"})
    ctx.check("标题里的 <>:\"/\\|?* 在文件名里被替换掉（不留路径分隔符）",
              not any(c in unsafe for c in '<>:"/\\|?*') and Path(unsafe).name == unsafe,
              unsafe)

    # —— B. 夹具：5 篇合成 PDF + 2 篇文本 ——
    ctx.info("—— B. 夹具入库（5 PDF + 2 文本）——")
    src = ctx.tmpdir("src")
    pdfs = {}
    for name, lines in PAPERS.items():
        pdfs[name] = src / name
        _make_pdf(pdfs[name], lines)
    texts = {"notes.txt": "Weekly group meeting notes\n\nAttendance was complete.\n",
             "reading.md": "# Reading list\n\nThree papers were suggested.\n"}
    for name, body in texts.items():
        (src / name).write_text(body, encoding="utf-8")

    kb = ctx.tmpdir("kb")
    ingest = k.cmd_ingest({"paths": [str(p) for p in pdfs.values()]
                           + [str(src / n) for n in texts], "kb_root": str(kb)})
    tot = ingest["totals"]
    ctx.check("入库夹具：7 篇全部 added，0 error / 0 rejected（垃圾闸门没误杀合成 PDF）",
              tot["added"] == 7 and tot["errors"] == 0 and tot["rejected"] == 0,
              {kk: tot[kk] for kk in ("added", "errors", "rejected", "chunks", "vectors")})

    db = k.connect(str(kb))
    for name, (title, authors, year, journal, doi) in META.items():
        db.execute("UPDATE docs SET title=?, authors=?, year=?, journal=?, doi=? WHERE path=?",
                   (title, authors, year, journal, doi, str((src / name).resolve())))
    db.commit()
    kinds = {r["kind"]: r["n"] for r in db.execute(
        "SELECT kind, COUNT(*) AS n FROM docs GROUP BY kind").fetchall()}
    db.close()
    ctx.check("库内 kind 分布：pdf=5、txt=1、md=1（非 PDF 走 include_non_pdf 分支）",
              kinds == {"pdf": 5, "txt": 1, "md": 1}, kinds)

    # —— C. plan / stats 只读；无 taxonomy.json 时不做自动归类 ——
    ctx.info("—— C. plan / stats 只读；无 taxonomy.json 不做自动归类 ——")
    empty_plan = k.cmd_library({"action": "plan", "kb_root": str(kb)})
    ctx.check("未提供 taxonomy.json：5 篇全部 00-uncategorized/general，configured=false",
              empty_plan["uncategorized"] == 5
              and empty_plan.get("taxonomy") == {"configured": False, "domains": 0}
              and all(f["rel"].startswith(UNCATEGORIZED + "/general/")
                      for f in empty_plan["files"])
              and "未配置分类表" in str(empty_plan.get("note") or ""),
              (empty_plan.get("taxonomy"), empty_plan.get("files", [])[:1]))
    # 从这里开始写入测试专用分类表（真实用户自己的 taxonomy.json 才驱动分类；不是引擎内置）
    (kb / "taxonomy.json").write_text(
        json.dumps(TEST_TAXONOMY, ensure_ascii=False, indent=2), encoding="utf-8")
    plan_holder = ctx.tmpdir("plan_holder")
    plan_target = plan_holder / "lib-not-created"
    stats_target = ctx.sandbox / "stats-not-created"
    before = _files(ctx.sandbox)
    plan = k.cmd_library({"action": "plan", "kb_root": str(kb), "target": str(plan_target)})
    stats = k.cmd_library({"action": "stats", "kb_root": str(kb), "target": str(stats_target)})
    after = _files(ctx.sandbox)
    ctx.check("plan/stats 都不创建目标目录",
              not plan_target.exists() and not stats_target.exists(),
              "plan_exists=%s stats_exists=%s" % (plan_target.exists(), stats_target.exists()))
    ctx.check("plan/stats 期间沙箱里没有任何新增文件", before == after, sorted(after - before)[:5])
    ctx.check("plan 回 docs=5 / files=5 且只有只读字段（没有 placed/pruned）",
              plan["docs"] == 5 and len(plan["files"]) == 5
              and "placed" not in plan and "pruned" not in plan,
              "docs=%s files=%d" % (plan["docs"], len(plan["files"])))
    ctx.check("写入 taxonomy.json 后生效：taxonomy.configured=true、domains=3",
              plan.get("taxonomy") == {"configured": True, "domains": 3},
              plan.get("taxonomy"))
    ctx.check("stats 的 action 原样回显、docs 与 plan 一致",
              stats["action"] == "stats" and stats["docs"] == 5, (stats["action"], stats["docs"]))
    missing_kb = ctx.sandbox / "no-such-kb"
    refused = k.cmd_library({"action": "plan", "kb_root": str(missing_kb)})
    err = str(refused.get("error") or "")
    ctx.check("plan 指向不存在的库：ok=false 并报找不到库，而且不随手建一个空库",
              refused.get("ok") is False and ("找不到知识库" in err or "kb.sqlite" in err)
              and not missing_kb.exists(),
              (refused.get("ok"), err[:70], missing_kb.exists()))
    bad_mode = k.cmd_library({"action": "build", "kb_root": str(kb),
                              "target": str(ctx.sandbox / "lib-bad"), "mode": "bogus"})
    bad_min = k.cmd_library({"action": "plan", "kb_root": str(kb), "min_score": "abc"})
    ctx.check("非法 mode / 非整数 min_score 都返回 ok=false（不静默按默认值跑）",
              bad_mode.get("ok") is False and bad_min.get("ok") is False
              and not (ctx.sandbox / "lib-bad").exists(),
              (bad_mode.get("ok"), bad_min.get("ok")))
    plan_map = {f["rel"]: f["score"] for f in plan["files"]}
    four = tuple(SCORE_EXPECTED)
    ctx.check("plan 预览的 5 条落位路径正确，4 篇能归类的得分 == 预期（会议记录得分 < min_score 3）",
              set(plan_map) == set(REL_EXPECTED.values())
              and all(plan_map[REL_EXPECTED[n]] == SCORE_EXPECTED[n] for n in four)
              and plan_map[REL_EXPECTED["meeting.pdf"]] < 3,
              plan_map)

    # —— D. 落位主路径 ——
    ctx.info("—— D. build：树形态 / index.csv / catalog.html / 硬链接 ——")
    lib = ctx.sandbox / "lib"
    b = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lib)})
    rels = {f["rel"] for f in b["files"]}
    ctx.check("build 自己创建目标目录", lib.is_dir(), str(lib))
    ctx.check("5 篇全部落位，skipped 只有 2 篇非 PDF 文本",
              b["placed"] == 5 and len(b["skipped"]) == 2
              and all("非 PDF" in s["reason"] for s in b["skipped"]),
              "placed=%s skipped=%s" % (b["placed"], [s["reason"] for s in b["skipped"]]))
    ctx.check("默认 mode=hardlink，5 篇都走硬链接", b["place_mode"] == {"hardlink": 5}, b["place_mode"])
    ctx.check("树形态 == 预期 5 条 <领域>/<子领域>/<文件名>", rels == set(REL_EXPECTED.values()),
              sorted(rels))
    absent = sorted(r for r in rels if not (lib / r).is_file())
    ctx.check("每条 rel 在磁盘上真实存在", not absent, absent)
    ctx.check("磁盘落位文件数 == placed（5），4 个元数据文件齐",
              len(_placed_files(lib)) == 5 and META_FILES <= _files(lib),
              "files=%d meta=%s" % (len(_placed_files(lib)),
                                    sorted(META_FILES & _files(lib))))
    ctx.check("00-uncategorized 只装低分那篇（会议记录，得分 0）",
              b["uncategorized"] == 1
              and [r for r in rels if r.startswith(UNCATEGORIZED + "/")]
              == [REL_EXPECTED["meeting.pdf"]],
              [r for r in rels if r.startswith(UNCATEGORIZED + "/")])
    ctx.check("其余 4 篇都进了领域目录（不在 00-uncategorized）",
              sum(1 for r in rels if not r.startswith(UNCATEGORIZED + "/")) == 4,
              sorted({r.split("/")[0] for r in rels}))
    counts = {d: v["count"] for d, v in b["domains"].items()}
    ctx.check("domains 汇总：graphene-example 2 篇、alpha-example/beta-example/uncategorized 各 1 篇",
              counts == {"graphene-example": 2, "alpha-example": 1, "beta-example": 1,
                         UNCATEGORIZED: 1}, counts)

    header, rows = _csv_rows(lib / "index.csv")
    raw = (lib / "index.csv").read_bytes()
    ctx.check("index.csv 带 UTF-8 BOM（Excel 双击不乱码）", raw[:3] == b"\xef\xbb\xbf", raw[:3])
    ctx.check("index.csv 表头 14 列且与契约逐字一致", header == CSV_HEADER, header)
    ctx.check("index.csv 行数 == 落位篇数 5", len(rows) == 5, len(rows))
    ctx.check("每行列数都是 14", {len(r) for r in rows} == {14}, sorted({len(r) for r in rows}))
    by_doi = {r[7]: r for r in rows if r[7]}
    grow = by_doi.get("10.5555/12345678")
    ctx.check("石墨烯 CVD 行：领域/领域ID/子领域/年份/期刊/得分都对",
              bool(grow) and grow[0] == "石墨烯示例" and grow[1] == "graphene-example"
              and grow[2] == "growth" and grow[5] == "2024" and grow[6] == "Carbon"
              and grow[13] == str(SCORE_EXPECTED["graphene_cvd.pdf"]),
              (grow[:7] + [grow[13]]) if grow else None)
    ctx.check("同一行：文件==相对路径末段、大小MB 为 1 位小数、分块为整数、命中关键词含 graphene",
              bool(grow) and grow[8] == grow[9].split("/")[-1]
              and grow[10] == "%.1f" % ((lib / grow[9]).stat().st_size / 1048576.0)
              and grow[11].isdigit() and "graphene" in grow[12].split(","),
              (grow[8][:40], grow[10], grow[11], grow[12]) if grow else None)
    transfer = next((r for r in rows if r[3].startswith("Transfer-free")), None)
    ctx.check("无 DOI 的篇目在 CSV 里 DOI 列为空（不是 None/—）",
              bool(transfer) and transfer[7] == "" and transfer[6] == "Example Journal",
              (transfer[6], transfer[7]) if transfer else None)

    html = (lib / "catalog.html").read_text(encoding="utf-8")
    ctx.check("catalog.html 自包含：无 <link> / 无 src= / 无 @import / 无 http://",
              not any(t in html for t in ("<link", "src=", "@import", "http://")),
              [t for t in ("<link", "src=", "@import", "http://") if t in html])
    ctx.check("除 doi.org 跳转外没有任何外部 URL",
              "https://" not in html.replace("https://doi.org/", ""),
              html.count("https://"))
    ctx.check("页面只有一个内联 <script>（过滤脚本自带，不引外部 JS）",
              html.count("<script") == 1, html.count("<script"))
    titles = [m[0] for m in META.values()]
    ctx.check("5 篇标题都在 catalog.html 里",
              all(t in html for t in titles), [t for t in titles if t not in html])
    ctx.check("doi.org 链接只出现 2 次（只有 2 篇有 DOI）",
              html.count('href="https://doi.org/') == 2, html.count('href="https://doi.org/'))
    ctx.check("两篇有 DOI 的各带自己的 doi.org 链接",
              'href="https://doi.org/10.5555/12345678"' in html
              and 'href="https://doi.org/10.5555/87654321"' in html,
              [d for d in ("10.5555/12345678", "10.5555/87654321")
               if 'href="https://doi.org/%s"' % d not in html])
    seg = (html.split('<li data-k="transfer-free', 1)[1].split("</li>", 1)[0]
           if '<li data-k="transfer-free' in html else "")
    ctx.check("无 DOI 的篇目（Transfer-free…）所在条目里没有 doi.org 链接",
              bool(seg) and "doi.org" not in seg, seg[:90])

    state = _state(lib)
    by_name = {Path(v["src"]).name: rel for rel, v in state["files"].items()}
    hard_bad, ino_mode = [], "st_ino"
    for name, rel in sorted(by_name.items()):
        dst_stat = (lib / rel).stat()
        src_stat = (src / name).stat()
        if dst_stat.st_nlink < 2:
            hard_bad.append("%s nlink=%d" % (name, dst_stat.st_nlink))
        if src_stat.st_ino and dst_stat.st_ino:
            if dst_stat.st_ino != src_stat.st_ino:
                hard_bad.append("%s ino %s≠%s" % (name, dst_stat.st_ino, src_stat.st_ino))
        else:                                  # 文件系统不给 inode → 只按 nlink 判（契约允许）
            ino_mode = "st_nlink-only"
    ctx.check("硬链接：5 个落位文件 nlink≥2 且与源同 inode",
              len(by_name) == 5 and not hard_bad,
              "%s %s" % (ino_mode, hard_bad or "5/5"))

    # —— E. 幂等 ——
    ctx.info("—— E. 连续 build 幂等 ——")
    snapshot = _files(lib)
    b2 = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lib)})
    ctx.check("再 build 一次：rel 集合完全相同、文件数不增、pruned 为空",
              {f["rel"] for f in b2["files"]} == rels and _files(lib) == snapshot
              and b2["pruned"] == [],
              "files=%d pruned=%s" % (len(_files(lib)), b2["pruned"]))

    # —— F. copy 模式 ——
    ctx.info("—— F. mode=copy ——")
    lcopy = ctx.sandbox / "lib-copy"
    bc = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lcopy), "mode": "copy"})
    copy_bad = []
    for rel, v in _state(lcopy)["files"].items():
        name = Path(v["src"]).name
        dstat = (lcopy / rel).stat()
        sstat = (src / name).stat()
        if sstat.st_ino and dstat.st_ino and dstat.st_ino == sstat.st_ino:
            copy_bad.append("%s 与源同 inode" % name)
        if _sha(lcopy / rel) != _sha(src / name):
            copy_bad.append("%s 字节不同" % name)
    ctx.check("mode=copy：5 篇落位且 place_mode 记为 copy",
              bc["placed"] == 5 and bc["place_mode"] == {"copy": 5}, bc["place_mode"])
    ctx.check("mode=copy：目标与源不同 inode、字节完全相同",
              len(_state(lcopy)["files"]) == 5 and not copy_bad, copy_bad or "5/5")

    # —— G. min_score 边界 ——
    ctx.info("—— G. min_score=999 ——")
    l999 = ctx.sandbox / "lib-999"
    b9 = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(l999),
                        "min_score": 999})
    top9 = {f["rel"].split("/")[0] for f in b9["files"]}
    ctx.check("min_score=999：5 篇全进 00-uncategorized，顶层只剩这一个目录",
              b9["uncategorized"] == 5 and b9["placed"] == 5 and top9 == {UNCATEGORIZED},
              "%d/%d dirs=%s" % (b9["uncategorized"], b9["placed"], sorted(top9)))
    ctx.check("阈值提高后 00-uncategorized 从 1 篇变 5 篇、领域目录消失",
              b["uncategorized"] == 1 and b9["uncategorized"] == 5
              and not (l999 / "graphene-example").exists(),
              (b["uncategorized"], b9["uncategorized"]))
    scores999 = sorted(int(r[13]) for r in _csv_rows(l999 / "index.csv")[1])
    ctx.check("min_score=999 的 index.csv 仍是 5 行，得分列写的是 plan 报的原始分（未被阈值裁剪）",
              len(scores999) == 5 and scores999 == sorted(plan_map.values()), scores999)

    # —— H. include_non_pdf ——
    ctx.info("—— H. include_non_pdf ——")
    ctx.check("默认 build：skipped 里 .txt/.md 各 1 条，原因以 kind= 开头并说明非 PDF",
              {Path(s["path"]).suffix for s in b["skipped"]} == {".txt", ".md"}
              and all(s["reason"].startswith("kind=") and "非 PDF" in s["reason"]
                      for s in b["skipped"]),
              [(Path(s["path"]).name, s["reason"]) for s in b["skipped"]])
    ltxt = ctx.sandbox / "lib-text"
    bt = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(ltxt),
                        "include_non_pdf": True})
    text_rels = {UNCATEGORIZED + "/general/notes.txt", UNCATEGORIZED + "/general/reading.md"}
    trels = {f["rel"] for f in bt["files"]}
    ctx.check("include_non_pdf=True：7 篇全落位、skipped 为空",
              bt["placed"] == 7 and bt["skipped"] == [], (bt["placed"], bt["skipped"]))
    ctx.check("两个文本文件按源文件名落进 <领域>/<子领域>/ 且真实存在",
              trels == rels | text_rels and all((ltxt / r).is_file() for r in text_rels),
              sorted(trels - rels))

    # —— I. 源文件缺失 ——
    ctx.info("—— I. 源文件缺失 ——")
    walls = src / "alpha.pdf"
    bak = src / "alpha.pdf.bak"
    walls.rename(bak)
    lmiss = ctx.sandbox / "lib-missing"
    try:
        bm = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lmiss)})
    finally:
        bak.rename(walls)
    miss = [s for s in bm["skipped"] if Path(s["path"]).name == "alpha.pdf"]
    ctx.check("源文件缺失：alpha.pdf 进 skipped，原因是「源文件不存在」",
              len(miss) == 1 and miss[0]["reason"] == "源文件不存在", miss)
    mrels = {f["rel"] for f in bm["files"]}
    ctx.check("源文件缺失不影响其他 4 篇落位（rel == 预期去掉那一篇）",
              bm["placed"] == 4 and mrels == set(REL_EXPECTED.values()) - {REL_EXPECTED["alpha.pdf"]},
              sorted(mrels))

    # —— J. 路径安全 ——
    ctx.info("—— J. 标题里的路径字符不得逃出 target ——")
    nasty = '../../escape <script> C:\\temp 100% :: we|rd? name*'
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET title=? WHERE path=?", (nasty, str(walls.resolve())))
    db.commit()
    db.close()
    lsafe = ctx.sandbox / "lib-safe"
    before_top = {p.name for p in ctx.sandbox.iterdir()}
    try:
        bs = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lsafe)})
    finally:
        db = k.connect(str(kb))
        db.execute("UPDATE docs SET title=? WHERE path=?",
                   (META["alpha.pdf"][0], str(walls.resolve())))
        db.commit()
        db.close()
    after_top = {p.name for p in ctx.sandbox.iterdir()}
    safe_rels = [f["rel"] for f in bs["files"]]
    parts = [PurePosixPath(r).parts for r in safe_rels]
    ctx.check("所有落位 rel 都是 3 段（领域/子领域/文件），没有 . / .. 段",
              all(len(p) == 3 and ".." not in p and "." not in p for p in parts),
              [p for p in parts if len(p) != 3 or ".." in p][:3])
    outside = [r for r in safe_rels if not _inside(lsafe / r, lsafe)]
    ctx.check("落位路径全部留在 target 内（os.path.commonpath 校验）", not outside, outside[:3])
    ctx.check("落位没在 target 之外新建目录（沙箱顶层只多出 lib-safe）",
              after_top - before_top == {"lib-safe"}, sorted(after_top - before_top))
    evil = [f["rel"] for f in bs["files"] if "escape" in f["rel"]]
    ctx.check("恶意标题被压成一个扁平文件名（<>:\\ ?* 换成下划线，无 ../ 逃逸）",
              len(evil) == 1 and "<" not in evil[0] and ">" not in evil[0]
              and ":" not in evil[0] and "\\" not in evil[0] and "?" not in evil[0]
              and "_script_" in evil[0] and "C__temp" in evil[0],
              evil)

    # —— K. 用户 taxonomy.json 是唯一分类来源；删掉后不再自动归类 ——
    ctx.info("—— K. taxonomy.json 覆盖 / 删除后的行为 ——")
    taxfile = kb / "taxonomy.json"
    taxfile.write_text(json.dumps({
        "graphene-example": {"keywords": []},          # 同键清空关键词 → 该领域不再命中
        "my-domain": {"label": "自建领域",
                      "keywords": ["alpha", "synthetic"],
                      "subdomains": {"special": ["alpha"]}},
    }, ensure_ascii=False), encoding="utf-8")
    ltax = ctx.sandbox / "lib-tax"
    try:
        btax = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(ltax)})
        tax_state = _state(ltax)
    finally:
        taxfile.write_text(json.dumps(TEST_TAXONOMY, ensure_ascii=False), encoding="utf-8")
    walls_rel = [r for r, v in tax_state["files"].items() if Path(v["src"]).name == "alpha.pdf"]
    ctx.check("用户分类表生效：alpha.pdf 归入自建领域 my-domain/special",
              len(walls_rel) == 1 and walls_rel[0].startswith("my-domain/special/"), walls_rel)
    trow = next((r for r in _csv_rows(ltax / "index.csv")[1]
                 if r[3].startswith("Alpha response")), None)
    ctx.check("index.csv 的领域列写自建 label「自建领域」、领域ID 写 my-domain",
              bool(trow) and trow[0] == "自建领域" and trow[1] == "my-domain",
              trow[:3] if trow else None)
    ctx.check("graphene-example 关键词被清空后不再产出该领域目录",
              not (ltax / "graphene-example").exists() and "graphene-example" not in btax["domains"],
              sorted(btax["domains"]))
    taxfile.unlink()
    try:
        back = k.cmd_library({"action": "plan", "kb_root": str(kb)})
        back_empty = k.cmd_library({"action": "build", "kb_root": str(kb),
                                    "target": str(ctx.sandbox / "lib-no-tax")})
    finally:
        taxfile.write_text(json.dumps(TEST_TAXONOMY, ensure_ascii=False), encoding="utf-8")
    ctx.check("删掉 taxonomy.json 后不回落任何内置分类：5 篇全进 00-uncategorized",
              back["uncategorized"] == 5 and back["taxonomy"]["configured"] is False
              and all(f["rel"].startswith(UNCATEGORIZED + "/") for f in back["files"]),
              (back["uncategorized"], back.get("taxonomy")))
    ctx.check("无 taxonomy.json 的 build 只产出 00-uncategorized 目录",
              {f["rel"].split("/")[0] for f in back_empty["files"]} == {UNCATEGORIZED},
              sorted({f["rel"].split("/")[0] for f in back_empty["files"]}))

    # —— L. prune ——
    ctx.info("—— L. prune 只删自己记录过的路径 ——")
    lprune = ctx.sandbox / "lib-prune"
    k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lprune)})
    user_file = lprune / "my-own-notes.pdf"
    user_file.write_bytes(b"user file, not created by kb_library")
    old_walls = REL_EXPECTED["alpha.pdf"]
    old_meeting = REL_EXPECTED["meeting.pdf"]
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET title=? WHERE path=?",
               ("Taxonomy sample renamed", str(walls.resolve())))
    db.execute("DELETE FROM docs WHERE path=?", (str((src / "meeting.pdf").resolve()),))
    db.commit()
    db.close()
    bp = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lprune)})
    new_walls = [f["rel"] for f in bp["files"] if "Taxonomy sample renamed" in f["rel"]]
    ctx.check("改标题 + 删一篇后：placed=4、pruned 正好 2 条旧路径",
              bp["placed"] == 4 and len(bp["pruned"]) == 2,
              (bp["placed"], sorted(Path(p).name for p in bp["pruned"])))
    ctx.check("旧标题的落位被清掉、新标题的落位出现",
              not (lprune / old_walls).exists() and len(new_walls) == 1
              and (lprune / new_walls[0]).is_file(), new_walls)
    ctx.check("被删文档的落位被清掉", not (lprune / old_meeting).exists(), old_meeting)
    ctx.check("用户自己放进 target 的文件不被 prune 删除",
              user_file.is_file(), sorted(_files(lprune)))
    ctx.check("index.csv 与 .library-state.json 都只剩 4 篇",
              len(_csv_rows(lprune / "index.csv")[1]) == 4
              and len(_state(lprune)["files"]) == 4,
              (len(_csv_rows(lprune / "index.csv")[1]), len(_state(lprune)["files"])))

    magnet = src / "beta.pdf"
    keep_rel = REL_EXPECTED["beta.pdf"]
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET title=? WHERE path=?",
               ("Taxonomy sample B renamed", str(magnet.resolve())))
    db.commit()
    db.close()
    try:
        bp2 = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lprune),
                             "prune": False})
        ctx.check("prune=false：pruned 空，旧落位保留、新落位同时存在",
                  bp2["pruned"] == [] and (lprune / keep_rel).is_file()
                  and len([f for f in bp2["files"] if "Taxonomy sample B renamed" in f["rel"]]) == 1,
                  (bp2["pruned"], bp2["placed"]))
    finally:
        db = k.connect(str(kb))
        db.execute("UPDATE docs SET title=? WHERE path=?",
                   (META["beta.pdf"][0], str(magnet.resolve())))
        db.commit()
        db.close()

    # —— L2. 源已不在的旧落位：默认保留（kept_for_safety），prune="force" 才删 ——
    ctx.info("—— L2. 源不在时保命 vs prune=force ——")
    lkeep = ctx.sandbox / "lib-keep"
    lforce = ctx.sandbox / "lib-force"
    k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lkeep)})
    k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lforce)})
    magnet_rel = REL_EXPECTED["beta.pdf"]
    moved = src / "beta.pdf.moved"
    magnet.rename(moved)
    try:
        bl = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lkeep)})
        bf = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lforce),
                            "prune": "force"})
    finally:
        moved.rename(magnet)
    kept = [Path(p).name for p in bl.get("kept_for_safety") or []]
    ctx.check("源文件不在了：旧落位默认保留（kept_for_safety），不删可能是最后一 copy 的那份",
              bl["pruned"] == [] and kept == [Path(magnet_rel).name]
              and (lkeep / magnet_rel).is_file(), (bl["pruned"], kept))
    ctx.check("prune=\"force\" 时这类残留才被清掉",
              [Path(p).name for p in bf["pruned"]] == [Path(magnet_rel).name]
              and not (lforce / magnet_rel).exists(), bf["pruned"])

    # —— M. 同名同年的两篇不能互相覆盖 ——
    ctx.info("—— M. 路径唯一性（同名同年加序号）——")
    cvd = src / "graphene_cvd.pdf"
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET title=?, authors=?, year=? WHERE path=?",
               (META["graphene_transfer.pdf"][0], "Author C", 2022, str(cvd.resolve())))
    db.commit()
    db.close()
    ldup = ctx.sandbox / "lib-dup"
    try:
        bdup = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(ldup)})
    finally:
        db = k.connect(str(kb))
        db.execute("UPDATE docs SET title=?, authors=?, year=? WHERE path=?",
                   (META["graphene_cvd.pdf"][0], META["graphene_cvd.pdf"][1],
                    META["graphene_cvd.pdf"][2], str(cvd.resolve())))
        db.commit()
        db.close()
    dup = sorted(f["rel"] for f in bdup["files"] if "Transfer-free" in f["rel"])
    base_name = REL_EXPECTED["graphene_transfer.pdf"].split("/")[-1]
    extra = [n for n in (r.split("/")[-1] for r in dup) if n != base_name]
    ctx.check("同名同年的两篇在同一子领域里加序号，树里路径唯一、两个文件都在",
              len(dup) == 2 and len(set(dup)) == 2 and len(extra) == 1
              and extra[0].startswith(base_name[:-4]) and extra[0].endswith(").pdf")
              and len(extra[0]) > len(base_name) and all((ldup / r).is_file() for r in dup),
              dup)

    # —— N. CLI 契约 ——
    ctx.info("—— N. CLI 一次性调用 ——")
    cli = ctx.tmpdir("cli")
    cli_cfg = cli / "config.json"
    cli_data = cli / "data root"
    cli_cfg.write_text(json.dumps({"version": 1, "data_root": str(cli_data)}), encoding="utf-8")
    cli_kb = cli_data / "kb"
    k.cmd_ingest({"paths": [str(cvd)], "kb_root": str(cli_kb)})
    cli_env = dict(os.environ, PYTHONIOENCODING="utf-8", KB_RAG_CONFIG=str(cli_cfg))
    cli_env.pop("KB_RAG_ROOT", None)
    proc = subprocess.run([sys.executable, str(REPO / "kb_engine.py"), "library",
                           '{"action":"plan"}'],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          cwd=str(cli), timeout=180,
                          env=cli_env)
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    try:
        payload = json.loads(proc.stdout.strip())
    except Exception:                                             # noqa: BLE001
        payload = None
    last_err = proc.stderr.strip().splitlines()[-1][:120] if proc.stderr.strip() else ""
    ctx.check("CLI `library '{\"action\":\"plan\"}'`：rc=0、stdout 恰好一行合法 JSON",
              proc.returncode == 0 and len(lines) == 1 and payload is not None,
              "rc=%s lines=%d err=%s" % (proc.returncode, len(lines), last_err))
    ctx.check("CLI 输出 ok=true / action=plan / docs=1（默认按共享 config.json 的 data_root/kb）",
              bool(payload) and payload.get("ok") is True and payload.get("action") == "plan"
              and payload.get("docs") == 1,
              payload and {kk: payload.get(kk) for kk in ("ok", "action", "docs")})
    ctx.check("CLI plan 不落盘（<data_root>/kb/library 未被创建）",
              not (cli_kb / "library").exists(), sorted(_files(cli_kb)))

    # —— O. 发布前评审修复回归：落位失败可见 / 旧副本不误删 / 空库不清索引 / copy 幂等 ——
    ctx.info("—— O. 发布前评审修复回归（失败可见 / 幂等 / 不误删）——")

    # O1. copy 模式连续 rebuild 必须幂等（旧实现每次改名 (conflict N)）
    lcopy2 = ctx.sandbox / "lib-copy-idem"
    c1 = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lcopy2), "mode": "copy"})
    tree1 = _placed_files(lcopy2)
    c2 = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lcopy2), "mode": "copy"})
    tree2 = _placed_files(lcopy2)
    ctx.check("copy 模式连续 build 幂等：rel 集合不变、pruned 为空、不出现 (conflict N)",
              c1["placed"] == c2["placed"] and tree1 == tree2 and c2["pruned"] == []
              and not any("conflict" in x for x in tree2),
              sorted(tree2))

    # O2. 落位失败必须出现在 skipped/failed_place 里（旧实现被提前快照吞掉）
    lfail = ctx.sandbox / "lib-fail"
    lfail.mkdir(parents=True, exist_ok=True)
    (lfail / "graphene-example").write_text("occupied", encoding="utf-8")
    bf = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lfail)})
    reasons = " ".join(str(x.get("reason") or "") for x in (bf.get("skipped") or []))
    ctx.check("落位失败进入响应：failed_place≥1 且 skipped 带原因（不再静默丢）",
              int(bf.get("failed_place") or 0) >= 1
              and ("落位失败" in reasons or "落位冲突" in reasons),
              {"placed": bf.get("placed"), "failed_place": bf.get("failed_place"),
               "skipped_total": bf.get("skipped_total"), "reasons": reasons[:120]})
    ctx.check("placed + failed_place == docs（审计口径可对账）",
              int(bf.get("placed") or 0) + int(bf.get("failed_place") or 0) == int(bf.get("docs") or 0),
              (bf.get("placed"), bf.get("failed_place"), bf.get("docs")))

    # O3. 本次落位失败时，旧副本不得被 prune 掉
    lkeep2 = ctx.sandbox / "lib-keep-failure"
    k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lkeep2)})
    old_walls_rel = [r for r in _placed_files(lkeep2) if "D 2020 -" in r]  # L 段把 alpha 这块样张的标题改过，用文件名前缀定位
    # 标题改到占位领域 alpha-example（当前不在 lkeep2 里），用同名文件占住它，制造"新落位失败"。
    (lkeep2 / "alpha-example").write_text("occupied", encoding="utf-8")
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET title=? WHERE path=?",
               ("Alpha response relocated for failure test", str(walls.resolve())))
    db.commit()
    db.close()
    try:
        bkf = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lkeep2)})
        kept = [Path(x).name for x in (bkf.get("pruned") or [])]
        still = [r for r in _placed_files(lkeep2) if "D 2020 -" in r]
        ctx.check("落位失败篇目的旧副本保留（不被当改名 prune）",
                  len(old_walls_rel) == 1 and len(still) == 1
                  and Path(old_walls_rel[0]).name not in kept,
                  {"old": old_walls_rel, "pruned_names": kept, "still": still})
    finally:
        db = k.connect(str(kb))
        db.execute("UPDATE docs SET title=? WHERE path=?", (META["alpha.pdf"][0], str(walls.resolve())))
        db.commit()
        db.close()

    # O4. build 指向不存在的库：拒绝且不建空库
    missing = ctx.sandbox / "lib-missing-kb"
    bm2 = k.cmd_library({"action": "build", "kb_root": str(missing)})
    ctx.check("build 缺库：ok=false、不创建 kb.sqlite", bm2.get("ok") is False
              and not (missing / "kb.sqlite").exists(), bm2.get("error"))

    # O5. 空库覆盖已有目录树：拒绝（旧实现会把 index/state 清空）
    lexist = ctx.sandbox / "lib-empty-guard"
    k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lexist)})
    before_csv = (lexist / "index.csv").read_bytes()
    empty_kb = ctx.tmpdir("kb_empty_guard")
    k.connect(str(empty_kb)).close()
    be = k.cmd_library({"action": "build", "kb_root": str(empty_kb), "target": str(lexist)})
    ctx.check("空库 build 不覆盖已有目录树索引（index.csv 字节不变）",
              be.get("ok") is False and (lexist / "index.csv").read_bytes() == before_csv,
              be.get("error"))

    # O6. 作者字段 / 标题特殊字符：树恒为 3 段、catalog href URL 编码、CSV DOI 防注入
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET authors=?, title=?, doi=? WHERE path=?",
               ("Author G/Author H", "Sample #1 in 100% films", "=1+1", str(cvd.resolve())))
    db.commit()
    db.close()
    lhard = ctx.sandbox / "lib-hardchars"
    try:
        bh = k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lhard)})
        hrels = [f["rel"] for f in bh["files"] if "Sample #1" in f["rel"]]
        html2 = (lhard / "catalog.html").read_text(encoding="utf-8")
        csv2 = (lhard / "index.csv").read_text(encoding="utf-8-sig")
        ctx.check("作者含 / 时树仍是 3 段（不再压成 4 段目录）",
                  len(hrels) == 1 and len(PurePosixPath(hrels[0]).parts) == 3, hrels)
        ctx.check("catalog.html 的 PDF 链接做了 URL 编码（# / %）",
                  "%23" in html2 and "%25" in html2, "")
        ctx.check("index.csv 的 DOI 列做了公式注入防护（'= 开头）", "'=1+1" in csv2, "")
    finally:
        db = k.connect(str(kb))
        db.execute("UPDATE docs SET authors=?, title=?, doi=? WHERE path=?",
                   (META["graphene_cvd.pdf"][1], META["graphene_cvd.pdf"][0],
                    META["graphene_cvd.pdf"][4], str(cvd.resolve())))
        db.commit()
        db.close()

    # O7. prune 字符串 "false" 不得被当成"要清理"
    lprune2 = ctx.sandbox / "lib-prune-string"
    k.cmd_library({"action": "build", "kb_root": str(kb), "target": str(lprune2)})
    db = k.connect(str(kb))
    db.execute("UPDATE docs SET title=? WHERE path=?", ("Graphene CVD renamed", str(cvd.resolve())))
    db.commit()
    db.close()
    try:
        bpstr = k.cmd_library({"action": "build", "kb_root": str(kb),
                               "target": str(lprune2), "prune": "false"})
        ctx.check('prune="false" 字符串 == 布尔 false（不清理）', bpstr.get("pruned") == [],
                  bpstr.get("pruned"))
    finally:
        db = k.connect(str(kb))
        db.execute("UPDATE docs SET title=? WHERE path=?",
                   (META["graphene_cvd.pdf"][0], str(cvd.resolve())))
        db.commit()
        db.close()

    # O8. 队列 identifier 归一化：带 URL / arXiv: 前缀的条目不得永久卡 running
    qroot = ctx.tmpdir("queue_norm")
    orig_fetch = k.cmd_fetch

    def _fake_fetch(_req):
        return {"ok": True, "downloaded": 0, "skipped": 2,
                "files": [{"id": "10.5555/plain", "status": "failed", "error": "x"},
                          {"id": "10.5555/urlform", "status": "failed", "error": "y"},
                          {"id": "2410.00001", "status": "failed", "error": "z"}]}

    k.cmd_fetch = _fake_fetch
    try:
        k.cmd_queue_add({"kb_root": str(qroot),
                         "identifiers": ["10.5555/plain",
                                         "https://doi.org/10.5555/urlform",
                                         "arXiv:2410.00001"]})
        k.cmd_queue_run({"kb_root": str(qroot), "max": 5})
        qst = k.cmd_queue_status({"kb_root": str(qroot), "limit": 10})
    finally:
        k.cmd_fetch = orig_fetch
    ctx.check("队列带前缀 id 跑完不卡 running（归一化回填）",
              qst["counts"].get("running", 0) == 0, qst["counts"])
