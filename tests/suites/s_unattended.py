"""无人值守运行期（1.7.0 整合轮 · task-7）。

用户口径（reports/round-1.9-contract.md §8）：「让整个系统流畅运行，可以完成无人运作；
实际运行哪个地方过不去或者超时严重，跳过并记录就行 —— 除了模型下载。」

本套件覆盖三块，全部离线、不加载模型、不联网：

  A. 批量总预算（`budget_s` / `KB_BATCH_BUDGET_S`）
     · 缺省 0 = 不限：行为与改造前完全一致（added/skipped 老口径不变）；
     · 超预算 → 剩余条目 `status="skipped"` + `reason="budget"` + path/id + `ms=0`，
       `totals.deferred` 计数，响应顶层 `stopped_reason="budget"` / `deferred` / `deferred_files`；
     · **已处理的结果必须保留**（逐条 commit 没被改掉）—— 预算停下 = 断点，不是回滚；
     · 逐条失败（坏 PDF / 不存在的路径）继续跑，每条带 path + error + ms；
     · `live_progress_path` 也带 deferred / stopped_reason（宿主卡片能说清为什么停）。

  B. 模型下载不读预算（MUST 档，唯一的"不许跳"）
     · 静态：`cmd_models` / `cmd_models_download` / `_download_model_role` / `get_embedder`
       的源码里没有任何预算读取点；
     · 行为：`budget_s` 与环境变量都给到极小值时，`models_download` 仍然调用下载器，
       响应里不出现 `stopped_reason` / `deferred`。

  C. guidance 两条规则（npm-package/lib/guidance.js，镜像到 plugin/host.js）
     · `unattended-skip`：seat=result，限定 ingest/fetch/figures/zotero/status；
       预算停下 / 失败 / 超时触发，正常增量（内容没变的 skipped）与检索工具不触发；
     · `model-must-complete`：seat=session 一次性 + 描述层同义短句（kb_ingest/kb_search/kb_rag）。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))

SUITE = {"id": "unattended", "title": "无人值守：批量预算 / 模型 MUST / guidance 跳过并记录",
         "tags": ["fast"], "needs_models": False}

ENV_KEYS = ("KB_BATCH_BUDGET_S", "HF_HOME", "HF_HUB_CACHE", "HF_HUB_OFFLINE",
            "KB_FETCH_LAYOUT", "KB_BROWSER_TIMEOUT", "KB_FETCH_BROWSER_PATHS",
            "KB_FETCH_POLICY", "KB_FETCH_MIN_GAP_MS", "KB_FETCH_GAP_JITTER_MS",
            "KB_FETCH_HOST_GAP_MS", "KB_FETCH_BURST", "KB_FETCH_LONG_PAUSE_MS",
            "KB_FETCH_MAX_PER_HOUR", "KB_FETCH_MAX_WAIT_MS", "KB_FETCH_MAX_BPS",
            "KB_FETCH_BPS_JITTER", "KB_FETCH_POLICY_STATE")

DOCS = {
    "graphene.txt": (
        "Graphene growth by chemical vapour deposition on copper foils\n\n"
        "Abstract\n\nMonolayer graphene domains nucleate on copper and coalesce into a "
        "continuous film; Raman mapping confirms the layer number across the wafer.\n\n"
        "Methods\n\nCopper foils were annealed at 1050 C in hydrogen before growth, and "
        "methane was introduced as the carbon source for 30 minutes.\n\n"
        "Results\n\nDomain coalescence reduces the sheet resistance of the transferred film.\n"),
    "transfer.txt": (
        "Transfer-free graphene transistors on sapphire\n\n"
        "Abstract\n\nGraphene field-effect transistors are fabricated on sapphire and the "
        "contact resistance is measured.\n\n"
        "Methods\n\nThe graphene channel was patterned by lithography before metal contacts "
        "were deposited.\n"),
    "foam.txt": (
        "Graphene foam electrodes for electrochemical storage\n\n"
        "Abstract\n\nThree-dimensional graphene foam is grown on nickel foam by chemical vapour "
        "deposition and used as a binder-free electrode.\n\n"
        "Methods\n\nThe foam was annealed at 1000 C in argon, then methane was flowed for "
        "20 minutes at ambient pressure before cooling to room temperature.\n\n"
        "Results\n\nThe foam electrode retains its specific capacitance after one thousand cycles.\n"),
}


def _already_expired(eng):
    """把 _BatchBudget 换成「一开始就已超时」的确定性版本（只用于接线断言）。

    为什么不直接传 1e-9 秒：Windows 的 time.time() 粒度约 15.6 ms，构造与首次检查可能落在
    同一个 tick 上 → elapsed == 0 → 第一条会先被真处理掉（实测：3 条只 deferred 2 条，
    fetch 还因此真的去联网试了一次）。类的语义本身另有用例覆盖，这里要验的是"循环里
    每一条之前都检查预算、停下就标 deferred"这条接线。
    """
    real = eng._BatchBudget

    class _AlreadyExpired(real):
        def __init__(self, seconds, t0=None):
            super().__init__(seconds if seconds else 1.0, t0=time.time() - 10.0)

    eng._BatchBudget = _AlreadyExpired
    return real


def _with_expired(eng):
    """with 语法糖：进出都恢复真类。"""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        real = _already_expired(eng)
        try:
            yield
        finally:
            eng._BatchBudget = real

    return _cm()


def _save_env():
    return {k: os.environ.get(k) for k in ENV_KEYS}


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


def _write_docs(dirpath):
    dirpath.mkdir(parents=True, exist_ok=True)
    out = []
    for name, text in DOCS.items():
        p = dirpath / name
        p.write_text(text, encoding="utf-8")
        out.append(p)
    return out


def _doc_count(kb_root):
    db_file = Path(kb_root) / "kb.sqlite"
    if not db_file.is_file():
        return 0
    db = sqlite3.connect("file:%s?mode=ro" % db_file.as_posix(), uri=True)
    try:
        return int(db.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
    finally:
        db.close()


def _by_path(resp):
    return {str(f.get("path")): f for f in (resp.get("files") or [])}


# ---------------------------------------------------------------- A. 批量预算

def _check_budget_units(ctx, eng):
    """预算口径的三个纯函数：# 0/缺省 = 不限、req 优先于 env、超时幂等。"""
    saved = _save_env()
    try:
        os.environ.pop("KB_BATCH_BUDGET_S", None)
        ctx.check("预算缺省 = 0（不限）", eng._batch_budget_s({}) == 0.0,
                  eng._batch_budget_s({}))
        os.environ["KB_BATCH_BUDGET_S"] = "7"
        ctx.check("KB_BATCH_BUDGET_S 生效（秒）", eng._batch_budget_s({}) == 7.0,
                  eng._batch_budget_s({}))
        ctx.check("req.budget_s 优先于环境变量", eng._batch_budget_s({"budget_s": 2}) == 2.0,
                  eng._batch_budget_s({"budget_s": 2}))
        ctx.check("负数/乱码按 0 处理（解析不了就回到「不限」，不产生 0 秒预算）",
                  eng._batch_budget_s({"budget_s": -5}) == 0.0
                  and eng._batch_budget_s({"budget_s": "abc"}) == 0.0,
                  [eng._batch_budget_s({"budget_s": v}) for v in (-5, "abc")])
        ctx.check("空串按「没传」处理：回落到环境变量（不偷偷变成不限）",
                  eng._batch_budget_s({"budget_s": ""}) == 7.0,
                  eng._batch_budget_s({"budget_s": ""}))
        ub = eng._BatchBudget(0)
        ctx.check("_BatchBudget(0)：永不超时、remaining=None（区分「没限制」与「刚好用完」）",
                  ub.expired() is False and ub.remaining() is None
                  and ub.envelope()["budget_s"] == 0.0, ub.envelope())
        tb = eng._BatchBudget(0.01)
        time.sleep(0.02)
        first = tb.expired()
        second = tb.expired()
        ctx.check("_BatchBudget：超时幂等，且记下真实停下时刻",
                  first is True and second is True and 0 < tb.stopped_elapsed < 5
                  and tb.envelope()["stopped_reason"] == "budget",
                  tb.envelope())
    finally:
        _restore_env(saved)


def _check_ingest_budget(ctx, eng, tmp):
    root = tmp / "ingest"
    docs = _write_docs(root / "docs")
    kb_a = root / "kb_unlimited"
    kb_b = root / "kb_tiny"
    kb_c = root / "kb_partial"
    kb_d = root / "kb_errors"

    # ① 不限（默认）：老行为必须一字不变
    r = eng.cmd_ingest({"kb_root": str(kb_a), "paths": [str(root / "docs")]})
    ctx.check("不限预算：3 篇全入库，deferred=0 / stopped_reason=None",
              r["totals"]["added"] == 3 and r["totals"]["deferred"] == 0
              and r["deferred"] == 0 and r["stopped_reason"] is None and r["budget_s"] == 0,
              (r["totals"], r["stopped_reason"], r["deferred"]))
    ctx.check("不限预算：库里真有 3 篇", _doc_count(kb_a) == 3, _doc_count(kb_a))

    # ② 预算一开始就用尽：全部标 deferred，一条都不处理，也不建库里的行
    live = root / "live.json"
    with _with_expired(eng):
        r = eng.cmd_ingest({"kb_root": str(kb_b), "paths": [str(root / "docs")],
                            "budget_s": 1e-9, "live_progress_path": str(live)})
    entries = r["files"]
    ctx.check("超预算：每条都是 skipped + reason=budget",
              len(entries) == 3 and all(e["status"] == "skipped" and e.get("reason") == "budget"
                                        for e in entries),
              [(e["status"], e.get("reason")) for e in entries])
    ctx.check("超预算：每条带 path 与 ms（不是静默丢）",
              all(e.get("path") and e.get("ms") == 0 for e in entries),
              [e.get("path") for e in entries])
    ctx.check("超预算：totals.deferred / 顶层 deferred / stopped_reason 三处一致",
              r["totals"]["deferred"] == 3 and r["deferred"] == 3
              and r["stopped_reason"] == "budget" and r["budget_s"] == 1e-9
              and r["budget_elapsed_s"] is not None,
              (r["totals"]["deferred"], r["deferred"], r["stopped_reason"]))
    ctx.check("超预算：deferred_files 逐条可读（含 path）",
              len(r["deferred_files"]) == 3
              and all(d.get("path") for d in r["deferred_files"]),
              len(r["deferred_files"]))
    ctx.check("超预算：一条没处理 → 库里 0 篇（不用 commit 半截）",
              _doc_count(kb_b) == 0, _doc_count(kb_b))
    prog = json.loads(live.read_text(encoding="utf-8"))
    ctx.check("进度文件也带 deferred / stopped_reason（卡片能说清为什么停）",
              prog.get("deferred") == 3 and prog.get("stopped_reason") == "budget"
              and prog.get("status") == "done",
              {k: prog.get(k) for k in ("status", "processed", "deferred", "stopped_reason")})

    # ③ 中途超预算：第一篇跑完（慢 80 ms，预算 50 ms）→ 已处理结果必须留下
    original = eng._ingest_file

    def _slow_ingest(db_, f, force, files, totals, meta=None):
        time.sleep(0.08)
        return original(db_, f, force, files, totals, meta)

    eng._ingest_file = _slow_ingest
    try:
        r = eng.cmd_ingest({"kb_root": str(kb_c), "paths": [str(root / "docs")],
                            "budget_s": 0.05})
    finally:
        eng._ingest_file = original
    statuses = [f["status"] for f in r["files"]]
    ctx.check("中途超预算：第一篇入库、其余 deferred（不是整批失败）",
              r["totals"]["added"] == 1 and r["deferred"] == 2
              and statuses == ["added", "skipped", "skipped"],
              (r["totals"]["added"], r["deferred"], statuses))
    ctx.check("中途超预算：已处理的那篇真的 commit 了（断点语义，不是回滚）",
              _doc_count(kb_c) == 1, _doc_count(kb_c))
    ctx.check("中途超预算：停下时带真实耗时（stopped_elapsed 有值）",
              isinstance(r["budget_elapsed_s"], float) and r["budget_elapsed_s"] >= 0.05,
              r["budget_elapsed_s"])

    # ④ 单条失败继续 + 每条带 path/error/ms（坏 PDF 与不存在的路径各一条）
    # 坏 PDF 要 >4 KB：入库垃圾闸门（KB_JUNK_MIN_BYTES）会把几十字节的 .pdf 直接判成空壳
    # 并标 rejected（那是另一条路径，见 s_junk）。这里要验的是**解析失败**那条路，
    # 所以喂一个体积正常、内容损坏的 PDF。
    bad_pdf = root / "broken.pdf"
    bad_pdf.write_bytes(b"%PDF-1.4\n" + b"garbage not a real pdf body " * 400)
    r = eng.cmd_ingest({"kb_root": str(kb_d),
                        "paths": [str(docs[0]), str(root / "nope.txt"), str(bad_pdf)]})
    by = _by_path(r)
    missing = by.get(str(root / "nope.txt")) or {}
    broken = by.get(str(bad_pdf)) or {}
    ctx.check("单条失败：不存在的路径记 error + path + ms，整批继续",
              missing.get("status") == "error" and missing.get("ms") == 0
              and "not found" in str(missing.get("error")),
              missing)
    ctx.check("单条失败：坏 PDF 记 error + path + 原因 + ms（不吞异常、不中断）",
              broken.get("status") == "error" and broken.get("path") == str(bad_pdf)
              and len(str(broken.get("error") or "")) > 5
              and isinstance(broken.get("ms"), int),
              {k: broken.get(k) for k in ("status", "error", "ms")})
    ctx.check("单条失败：同批里好的那篇照常入库",
              r["totals"]["added"] == 1 and r["totals"]["errors"] == 2,
              (r["totals"]["added"], r["totals"]["errors"]))

    # ⑤ 环境变量那条路也要通（脚本/无人值守用 env 传预算）
    saved = _save_env()
    try:
        os.environ["KB_BATCH_BUDGET_S"] = "0.000001"
        with _with_expired(eng):
            r = eng.cmd_ingest({"kb_root": str(root / "kb_env"), "paths": [str(root / "docs")]})
    finally:
        _restore_env(saved)
    ctx.check("KB_BATCH_BUDGET_S 环境变量同样能让整批停下",
              r["stopped_reason"] == "budget" and r["deferred"] == 3
              and r["budget_s"] == 0.000001, (r["stopped_reason"], r["deferred"], r["budget_s"]))


def _check_zotero_budget(ctx, eng, tmp):
    """cmd_zotero 的预算接线（Zotero 库用桩，验证的是循环里的检查点与响应字段）。"""
    root = tmp / "zotero"
    docs = _write_docs(root / "attachments")
    saved = (_save_env(), eng._find_zotero_db, eng._zotero_entries)
    try:
        eng._find_zotero_db = lambda explicit=None: "stub-zotero.sqlite"
        eng._zotero_entries = lambda zdb: [(str(p), {"title": p.stem, "year": 2024}, "pdf")
                                           for p in docs]
        with _with_expired(eng):
            r = eng.cmd_zotero({"kb_root": str(root / "kb_tiny"), "budget_s": 1e-9})
        ctx.check("zotero 超预算：候选全部 deferred，响应带 stopped_reason/deferred",
                  r["candidates"] == 3 and r["deferred"] == 3
                  and r["stopped_reason"] == "budget"
                  and r["totals"]["deferred"] == 3
                  and all(f["status"] == "skipped" and f.get("reason") == "budget"
                          for f in r["files"]),
                  (r["candidates"], r["deferred"], r["stopped_reason"]))
        ctx.check("zotero 超预算：库里 0 篇（没处理的别写）",
                  _doc_count(root / "kb_tiny") == 0, _doc_count(root / "kb_tiny"))
        r = eng.cmd_zotero({"kb_root": str(root / "kb_all")})
        ctx.check("zotero 不限预算：3 篇入库、deferred=0（老口径不变）",
                  r["totals"]["added"] == 3 and r["deferred"] == 0
                  and r["stopped_reason"] is None, (r["totals"]["added"], r["deferred"]))
    finally:
        _restore_env(saved[0])
        eng._find_zotero_db = saved[1]
        eng._zotero_entries = saved[2]


def _check_fetch_budget(ctx, eng, tmp):
    """cmd_fetch：预算控整批（网络/Node/浏览器三条通道都必须被拦住）。"""
    root = tmp / "fetch"
    target = root / "downloads"
    saved_attrs = (eng._node_doi_pdf_script, eng._browser_fetch_enabled,
                   eng._local_proxy_ports, eng._policy_gate)
    eng._node_doi_pdf_script = lambda: None          # 不跑 Node 下载器
    eng._browser_fetch_enabled = lambda: False       # 不跑浏览器兜底
    eng._local_proxy_ports = lambda: []              # 不探本机代理端口（省 3 s）
    eng._policy_gate = lambda *a, **k: 0             # 预算用例不测限速，别真 sleep
    try:
        with _with_expired(eng):
            r = eng.cmd_fetch({"target_dir": str(target),
                               "identifiers": ["10.5555/12345678", "arXiv:2401.00001"],
                               "budget_s": 1e-9})
        got = {f["id"]: f for f in r["files"]}
        ctx.check("fetch 超预算：两条都 skipped + reason=budget（不是 failed）",
                  len(got) == 2 and all(f["status"] == "skipped"
                                        and f.get("reason") == "budget" for f in got.values()),
                  [(k, f["status"], f.get("reason")) for k, f in got.items()])
        ctx.check("fetch 超预算：响应带 stopped_reason / deferred / downloaded=0",
                  r["stopped_reason"] == "budget" and r["deferred"] == 2
                  and r["downloaded"] == 0 and r["total"] == 2,
                  (r["stopped_reason"], r["deferred"], r["downloaded"], r["total"]))
        ctx.check("fetch 超预算：note 里写清「没试过」（区别于「拿不到」）",
                  "预算" in r["note"] and "未尝试" in r["note"], r["note"][-120:])
        ctx.check("fetch 超预算：不写 .fetch-skips.json（下次还得再试，不能永久跳过）",
                  not (target / ".fetch-skips.json").is_file(),
                  sorted(p.name for p in target.glob("*")))
        r = eng.cmd_fetch({"target_dir": str(target), "identifiers": []})
        ctx.check("fetch 缺 identifiers 仍然先报错（预算不影响入参校验）",
                  r["ok"] is False and "identifiers" in str(r.get("error")), r.get("error"))

        # ② 下载完一篇、预算刚好用尽 → ingest=true 的**子调用**不能拿回无限预算。
        #    0 秒在引擎里是"不限"的意思，所以这里必须断言传下去的是一个**小正数**。
        #    用慢下载桩（80 ms > 预算 50 ms）而不是 1e-9，避免时钟粒度带来的抖动。
        captured = {}
        saved2 = (eng._candidate_sources, eng._download_bytes, eng.cmd_ingest,
                  eng.FETCH_LAYOUT, eng._node_doi_pdf_script)
        eng._node_doi_pdf_script = lambda: None
        eng._candidate_sources = lambda ident: [("https://stub.invalid/x.pdf", "stub", "publisher")]
        eng.FETCH_LAYOUT = "flat"          # 不落位/不写 manifest：只验预算与子调用

        def _slow_download(url):
            time.sleep(0.08)
            return b"%PDF-1.4 stub"

        def _fake_ingest(payload):
            captured["payload"] = payload
            return {"ok": True, "stopped_reason": "budget", "deferred": 1,
                    "totals": {"added": 0, "deferred": 1}, "files": []}

        eng._download_bytes = _slow_download
        eng.cmd_ingest = _fake_ingest
        try:
            r = eng.cmd_fetch({"target_dir": str(root / "dl2"),
                               "identifiers": ["10.5555/aaa", "10.5555/bbb"],
                               "budget_s": 0.05, "ingest": True})
        finally:
            (eng._candidate_sources, eng._download_bytes, eng.cmd_ingest,
             eng.FETCH_LAYOUT, eng._node_doi_pdf_script) = saved2
        got = {f["id"]: f for f in r["files"]}
        ctx.check("fetch 中途超预算：下载成功的那篇保留、后面的 deferred",
                  r["downloaded"] == 1 and r["deferred"] == 1 and r["stopped_reason"] == "budget"
                  and got["10.5555/aaa"]["status"] == "downloaded"
                  and got["10.5555/bbb"]["status"] == "skipped",
                  (r["downloaded"], r["deferred"], r["stopped_reason"],
                   {k: v["status"] for k, v in got.items()}))
        payload = captured.get("payload") or {}
        ctx.check("fetch→ingest 子调用只拿剩余预算（小正数，绝不能是 0=不限）",
                  isinstance(payload.get("budget_s"), float) and 0 < payload["budget_s"] < 1
                  and payload.get("paths") == [got["10.5555/aaa"]["path"]],
                  {k: payload.get(k) for k in ("budget_s", "paths")})
        ctx.check("fetch→ingest 子调用被预算停下时，note 如实说明（不写「已直接入库 N 篇」）",
                  "因预算停下" in r["note"], r["note"][-140:])
    finally:
        (eng._node_doi_pdf_script, eng._browser_fetch_enabled,
         eng._local_proxy_ports, eng._policy_gate) = saved_attrs



def _node_eval(script):
    """跑一段 Node ESM 代码并取最后一行 JSON（Node 不在/超时就跳过，不让套件红）。"""
    import json as _json
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        return None
    try:
        p = subprocess.run([node, "--input-type=module", "-e", script],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=40)
    except Exception as e:                                        # noqa: BLE001
        return {"ok": False, "error": str(e)[:160]}
    for line in reversed((p.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return _json.loads(line)
            except ValueError:
                continue
    return {"ok": False, "stderr": (p.stderr or "")[-300:]}


def _check_fetch_policy(ctx, eng, tmp):
    """下载策略器：严格限速 + 随机抖动（Python 纯函数 / Node 同源 / 事件驱动下载）。

    这条守的是 2026-12-11 的实测：同一出口 IP 连续下 16 篇出版商 PDF，把 Cloudflare 风险评分
    拉高到 AM 重新弹验证。策略器与下载事件是防止"为了下得快而把 IP 刷坏"的两道闸门。
    """
    keys = ("KB_FETCH_POLICY", "KB_FETCH_MIN_GAP_MS", "KB_FETCH_GAP_JITTER_MS",
            "KB_FETCH_HOST_GAP_MS", "KB_FETCH_BURST", "KB_FETCH_LONG_PAUSE_MS",
            "KB_FETCH_MAX_PER_HOUR", "KB_FETCH_MAX_WAIT_MS", "KB_FETCH_MAX_BPS",
            "KB_FETCH_BPS_JITTER", "KB_FETCH_POLICY_STATE")
    saved = {k: os.environ.get(k) for k in keys}
    try:
        for k in keys:
            os.environ.pop(k, None)
        os.environ["KB_FETCH_POLICY"] = "on"
        os.environ["KB_FETCH_MIN_GAP_MS"] = "8000"
        os.environ["KB_FETCH_GAP_JITTER_MS"] = "12000"
        os.environ["KB_FETCH_HOST_GAP_MS"] = "20000"
        os.environ["KB_FETCH_BURST"] = "4"
        os.environ["KB_FETCH_LONG_PAUSE_MS"] = "60000"
        os.environ["KB_FETCH_MAX_PER_HOUR"] = "30"
        os.environ["KB_FETCH_MAX_WAIT_MS"] = "90000"
        os.environ["KB_FETCH_MAX_BPS"] = "1200000"
        os.environ["KB_FETCH_BPS_JITTER"] = "0.35"
        os.environ["KB_FETCH_POLICY_STATE"] = str(tmp / "fetch-policy.json")

        cfg = eng._policy_config()
        ctx.check("策略器：默认开启且关键参数可读（minGap=8000）",
                  isinstance(cfg, dict) and cfg.get("min_gap_ms") == 8000, cfg)
        p1 = eng._policy_plan({"v": 1, "lastAt": 0, "burst": 0, "hosts": {}},
                              cfg, "example.org", 1000000, lambda: 0.5)
        p2 = eng._policy_plan(p1["state"], cfg, "example.org", 1001000, lambda: 0.5)
        ctx.check("策略器：首次请求等待 = 抖动 6000ms", p1["wait_ms"] == 6000, p1["wait_ms"])
        ctx.check("策略器：同 host 间隔叠加 = 31000ms（按实际请求时刻算）",
                  p2["wait_ms"] == 31000, p2["wait_ms"])
        ctx.check("策略器：状态记录实际请求时刻（计划 + 等待）",
                  p2["state"]["hosts"]["example.org"]["times"] == [1006000, 1032000],
                  p2["state"]["hosts"]["example.org"]["times"])
        cap_state = {"v": 1, "lastAt": 1000000, "burst": 0,
                     "hosts": {"cap.example.org": {"lastAt": 1000000,
                                                   "times": [1000000 - i * 1000 for i in range(30)]}}}
        cap_ok = False
        try:
            eng._policy_plan(cap_state, dict(cfg, max_wait_ms=1000), "cap.example.org",
                             1000000, lambda: 0.5)
        except eng._FetchPolicyError as e:
            cap_ok = ("策略器" in str(e)) and e.retry_after_ms > 0
        ctx.check("策略器：小时配额用尽 → 严格拒绝（不无限等）", cap_ok, "未抛 _FetchPolicyError")

        os.environ["KB_FETCH_MAX_BPS"] = "100000"
        os.environ["KB_FETCH_BPS_JITTER"] = "0"
        ctx.check("策略器：带宽上限可读（100000 B/s）", eng._policy_bps() == 100000, eng._policy_bps())

        # Node 模块同源：同样的状态/时间/随机数必须给同样的等待
        uri = (REPO / "tools" / "fetch_policy.mjs").as_uri()
        node_plan = _node_eval(
            "import { planDelay } from %r;\n"
            "const cfg = {minGapMs:8000,jitterMs:12000,hostGapMs:20000,burst:4,"
            "longPauseMs:60000,maxPerHour:30,maxWaitMs:90000};\n"
            "const r = () => 0.5;\n"
            "const a = planDelay({v:1,lastAt:0,burst:0,hosts:{}}, cfg, 'example.org', 1000000, r);\n"
            "const c = planDelay(a.state, cfg, 'example.org', 1001000, r);\n"
            "console.log(JSON.stringify({p1:a.waitMs,p2:c.waitMs,times:c.state.hosts['example.org'].times}));\n"
            % uri)
        ctx.check("策略器：Node 与 Python 的等待时间一致（6000 / 31000 / [1006000,1032000]）",
                  isinstance(node_plan, dict) and node_plan.get("p1") == 6000
                  and node_plan.get("p2") == 31000
                  and node_plan.get("times") == [1006000, 1032000], node_plan)

        node_ctor = _node_eval(
            """import { FetchPacer } from %r;
const p = new FetchPacer({ log: () => {} });
console.log(JSON.stringify({minGapMs: p.policy.minGapMs, hasState: !!p.policy.statePath, disabled: p.policy.disabled}));
""" % uri)
        ctx.check("策略器：new FetchPacer({log}) 不会把选项当成 policy（否则限速静默失效）",
                  isinstance(node_ctor, dict) and node_ctor.get("minGapMs") == 8000
                  and node_ctor.get("hasState") is True and node_ctor.get("disabled") is False,
                  node_ctor)

        fb = eng._fetch_fallback_meta([
            {"id": "10.5555/12345678", "status": "failed",
             "needs_human": True, "error": "人机验证未通过"},
            {"id": "10.5555/87654321", "status": "downloaded"},
        ])
        ctx.check("人工兜底：needs_human 条目带 profile / helper / DOI 链接",
                  isinstance(fb, dict) and "open_kb_profile.mjs" in fb.get("hint", "")
                  and "https://doi.org/10.5555/12345678" in fb.get("hint", "")
                  and str(fb.get("profile") or "").endswith("browser-profile"), fb)
        ctx.check("人工兜底：没有 needs_human 时不误报",
                  eng._fetch_fallback_meta([{"id": "x", "status": "downloaded"}]) is None, "")
        fb_generic = eng._fetch_fallback_meta([
            {"id": "10.1/x", "status": "failed", "error": "HTTP 403（可能需要订阅）"},
            {"id": "10.1/y", "status": "skipped", "reason": "budget"},
        ])
        ctx.check("人工兜底：任何 failed 都提醒（不止 needs_human），skipped/budget 不算",
                  isinstance(fb_generic, dict) and fb_generic.get("failed") == ["10.1/x"]
                  and fb_generic.get("needs_human") == [], fb_generic)

        # 下载事件：completed 事件 + 落盘文件解析
        uri_ev = (REPO / "tools" / "download_events.mjs").as_uri()
        ev = _node_eval(
            "import { createDownloadTracker, resolveDownloadedFile } from %r;\n"
            "import { mkdtempSync, writeFileSync } from 'node:fs';\n"
            "import { tmpdir } from 'node:os';\n"
            "import { join } from 'node:path';\n"
            "const t = createDownloadTracker('OUT');\n"
            "t.handle('Browser.downloadWillBegin', {guid:'g1', suggestedFilename:'a.pdf'}, 1000);\n"
            "t.handle('Browser.downloadProgress', {guid:'g1', state:'inProgress', receivedBytes:5}, 1100);\n"
            "t.handle('Browser.downloadProgress', {guid:'g1', state:'completed', receivedBytes:20000}, 1200);\n"
            "const done = t.completedSince(900);\n"
            "const dir = mkdtempSync(join(tmpdir(), 'dl-ev-'));\n"
            "writeFileSync(join(dir, 'a.pdf'), Buffer.alloc(20000, 1));\n"
            "const file = await resolveDownloadedFile(dir, new Set(['old.pdf']), done, {timeoutMs: 800});\n"
            "console.log(JSON.stringify({completed: !!done && done.state === 'completed',"
            "file: !!(file && file.endsWith('a.pdf'))}));\n"
            % uri_ev)
        ctx.check("下载事件：completed 事件能被 completedSince 命中",
                  isinstance(ev, dict) and ev.get("completed") is True, ev)
        ctx.check("下载事件：完成事件能解析出真实落盘文件",
                  isinstance(ev, dict) and ev.get("file") is True, ev)

        # 静态契约：两条下载通道与引擎都真的接上了策略器/事件
        browser_src = (REPO / "tools" / "doi_pdf_browser.mjs").read_text(encoding="utf-8", errors="replace")
        http_src = (REPO / "tools" / "doi_pdf.mjs").read_text(encoding="utf-8", errors="replace")
        eng_src = (REPO / "kb_engine.py").read_text(encoding="utf-8", errors="replace")
        ctx.check("浏览器下载器：监听 Browser.downloadWillBegin/downloadProgress",
                  "createDownloadTracker" in browser_src and "downloadTracker.handle" in browser_src, "")
        ctx.check("浏览器下载器：每个 DOI 过策略器闸门",
                  "PACER.beforeRequest" in browser_src, "")
        ctx.check("HTTP 下载器：正文按策略器限速",
                  "fetch_policy.mjs" in http_src and "PACER.readBody" in http_src, "")
        ctx.check("引擎兜底：Python 下载过闸门并按 bps 限速",
                  "_policy_gate(cands[0][0])" in eng_src and "_policy_bps()" in eng_src, "")
        ctx.check("引擎响应带 policy 摘要",
                  '"policy": _policy_summary()' in eng_src, "")
        pairs = [("tools/fetch_policy.mjs", "npm-package/scripts/fetch_policy.mjs"),
                 ("tools/download_events.mjs", "npm-package/scripts/download_events.mjs"),
                 ("tools/doi_pdf.mjs", "npm-package/scripts/doi_pdf.mjs"),
                 ("tools/doi_pdf_browser.mjs", "npm-package/scripts/doi_pdf_browser.mjs"),
                 ("kb_engine.py", "npm-package/kb_engine.py")]
        bad = [dst for src, dst in pairs
               if not (REPO / dst).is_file() or (REPO / src).read_bytes() != (REPO / dst).read_bytes()]
        ctx.check("下载器/策略器/引擎的 npm 副本逐字节一致", not bad, bad)

        os.environ["KB_FETCH_POLICY"] = "off"
        ctx.check("策略器：KB_FETCH_POLICY=off 可关闭（只留给测试/紧急）",
                  eng._policy_config() is None and eng._policy_summary() == {"enabled": False},
                  eng._policy_summary())
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _check_figures_budget(ctx, eng, tmp):
    """cmd_figures：批量预算（单篇预算 KB_FIG_BUDGET_S 之外的那层乘法）。"""
    root = tmp / "figures"
    docs = _write_docs(root / "src")
    kb = root / "kb"
    eng.cmd_ingest({"kb_root": str(kb), "paths": [str(docs[0])]})
    db = sqlite3.connect("file:%s?mode=ro" % (kb / "kb.sqlite").as_posix(), uri=True)
    try:
        doc_id = int(db.execute("SELECT id FROM docs").fetchone()[0])
    finally:
        db.close()
    with _with_expired(eng):
        r = eng.cmd_figures({"kb_root": str(kb), "doc": doc_id, "budget_s": 1e-9})
    ctx.check("figures 超预算：单篇被 deferred（stopped_reason=budget，不假装「没图」）",
              r["ok"] is True and r["stopped_reason"] == "budget" and r["deferred"] == 1
              and "预算" in str(r.get("note")),
              (r["stopped_reason"], r["deferred"], str(r.get("note"))[:80]))
    r = eng.cmd_figures({"kb_root": str(kb), "doc": doc_id})
    ctx.check("figures 不限预算：非 PDF 的抽取失败如实进 extract.errors（不是整批抛异常）",
              r["ok"] is True and r["stopped_reason"] is None
              and len((r.get("extract") or {}).get("errors") or []) == 1,
              (r["stopped_reason"], r.get("extract")))


# ---------------------------------------------------------------- B. 模型 MUST

def _check_model_path_ignores_budget(ctx, eng, tmp):
    """模型准备是唯一的"不许跳"档：源码里没有预算读取点 + 行为上照跑。"""
    import inspect
    names = ("cmd_models", "cmd_models_download", "_download_model_role", "get_embedder",
             "get_reranker", "_snapshot_download_role")
    offenders = []
    for n in names:
        fn = getattr(eng, n, None)
        if fn is None:
            continue
        src = inspect.getsource(fn)
        for token in ("_batch_budget_s", "_BatchBudget", "KB_BATCH_BUDGET_S", "budget_s"):
            if token in src:
                offenders.append(n + ":" + token)
    ctx.check("静态：模型准备链路上没有任何预算读取点（MUST 档不参与跳过）",
              not offenders, offenders)

    # 行为：预算极小也要真去下载（下载器桩），响应里不许出现 stopped_reason/deferred
    saved = (_save_env(), eng._hf_download_chain, eng._download_model_role)
    calls = []
    os.environ["KB_BATCH_BUDGET_S"] = "0.000001"
    os.environ["HF_HUB_CACHE"] = str(tmp / "hf_cache")
    try:
        eng._hf_download_chain = lambda mirror: (["cn"], "stub", "stub")
        eng._download_model_role = lambda role, kb_root, progress_dir, mirror: (
            calls.append(role) or {"role": role, "model": "stub", "ready": True,
                                   "status": "done", "bytes": 1})
        r = eng.cmd_models_download({"roles": ["embed", "rerank"], "kb_root": str(tmp / "kb_model"),
                                     "budget_s": 0.000001, "mirror": "auto"})
        ctx.check("行为：预算用尽也照样调下载器（roles 逐个真跑）",
                  calls == ["embed", "rerank"], calls)
        ctx.check("行为：models_download 响应里没有 stopped_reason / deferred（不属于跳过档）",
                  "stopped_reason" not in r and "deferred" not in r and r.get("ok") is True,
                  sorted(r.keys()))
        rm = eng.cmd_models({"kb_root": str(tmp / "kb_model")})
        ctx.check("行为：models 体检也不读预算（照常给就绪状态）",
                  rm.get("ok") is True and "stopped_reason" not in rm
                  and "deferred" not in rm and set(rm.get("roles") or {}) == {"embed", "rerank"},
                  sorted((rm.get("roles") or {}).keys()))
    finally:
        _restore_env(saved[0])
        eng._hf_download_chain = saved[1]
        eng._download_model_role = saved[2]


# ---------------------------------------------------------------- C. guidance

GUIDANCE_NODE = r"""
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
const repo = process.env.KB_REPO;
const g = await import(pathToFileURL(join(repo, 'npm-package', 'lib', 'guidance.js')).href);
const out = [];
const push = (label, ok, detail) => out.push({ label, ok: !!ok, detail: String(detail || '') });
const fired = (tool, resp) => g.resultNotes(tool, resp, null, {}).fired;
const mkThrottle = () => {
  const store = new Map();
  return g.makeThrottle((id) => store.get(id), (id, v) => store.set(id, v));
};

const budgetResp = { ok: true, stopped_reason: 'budget', deferred: 2, totals: { deferred: 2, errors: 0 },
  files: [{ path: 'A.pdf', status: 'skipped', reason: 'budget' }, { path: 'B.pdf', status: 'skipped', reason: 'budget' }] };
push('预算停下 → unattended-skip 触发', fired('kb_ingest', budgetResp).includes('unattended-skip'), fired('kb_ingest', budgetResp));
push('触发文案含"不要整批重跑"与逐条记录要求',
  /不要整批重跑/.test(g.resultNotes('kb_ingest', budgetResp, null, {}).lines.join('\n'))
  && /路径或 ID/.test(g.resultNotes('kb_ingest', budgetResp, null, {}).lines.join('\n')));
push('失败项（totals.errors>0）也触发', fired('kb_zotero', { ok: true, totals: { errors: 2 } }).includes('unattended-skip'),
  fired('kb_zotero', { ok: true, totals: { errors: 2 } }));
push('单条 failed（files[].status=failed）也触发',
  fired('kb_fetch', { ok: true, files: [{ id: '10.1/x', status: 'failed', error: 'paywall' }] }).includes('unattended-skip'),
  fired('kb_fetch', { ok: true, files: [{ id: '10.1/x', status: 'failed', error: 'paywall' }] }));
push('超时（progress_stale）也触发',
  fired('kb_status', { ok: true, status: 'running', progress_stale: true }).includes('unattended-skip'),
  fired('kb_status', { ok: true, status: 'running', progress_stale: true }));
push('正常增量（status=skipped 但没有 reason）不触发（不能把"内容没变"当跳过）',
  !fired('kb_ingest', { ok: true, totals: { errors: 0 }, files: [{ path: 'a.txt', status: 'skipped' }] })
    .includes('unattended-skip'));
push('干净结果不触发', fired('kb_ingest', { ok: true, totals: { errors: 0, deferred: 0 } }).length === 0,
  fired('kb_ingest', { ok: true, totals: { errors: 0, deferred: 0 } }));
push('首次准备（setup_required + deferred:true）不触发（那是另一档语义）',
  !fired('kb_ingest', { ok: true, setup_required: true, deferred: true, job_id: 'x' }).includes('unattended-skip'),
  fired('kb_ingest', { ok: true, setup_required: true, deferred: true, job_id: 'x' }));
push('检索工具不受影响（规则限定 tools）',
  fired('kb_search', budgetResp).length === 0 && fired('kb_rag', budgetResp).length === 0,
  fired('kb_search', budgetResp));
push('figures 也在规则范围内',
  fired('kb_figures', { ok: true, stopped_reason: 'budget', deferred: 1 }).includes('unattended-skip'));

const fbResp = { ok: true, downloaded: 0, total: 1,
  fallback: { profile: 'C:/p/browser-profile', open_script: 'C:/s/open_kb_profile.mjs',
              doi_urls: ['https://doi.org/10.5555/12345678'] },
  files: [{ id: '10.5555/12345678', status: 'failed', needs_human: true, error: '人机验证未通过' }] };
const fbNotes = g.resultNotes('kb_fetch', fbResp, null, {});
push('fetch-needs-human：needs_human 结果触发并转达三条兜底操作',
  fbNotes.fired.includes('fetch-needs-human') && /open_kb_profile/.test(fbNotes.lines.join('\n'))
  && /retry_skipped=true/.test(fbNotes.lines.join('\n')) && /kb_ingest/.test(fbNotes.lines.join('\n')),
  fbNotes.fired.join(','));
push('fetch-needs-human：只对 kb_fetch 生效（别把检索结果也带偏）',
  !g.resultNotes('kb_search', fbResp, null, {}).fired.includes('fetch-needs-human'));
push('fetch-needs-human：userHints 里给用户的是可执行的两步',
  fbNotes.userHints.some((t) => /持久浏览器 profile/.test(t) && /kb_ingest/.test(t)),
  fbNotes.userHints.join('|').slice(0, 120));
push('fetch-needs-human：普通 failed（无 needs_human）也触发兜底提醒',
  fired('kb_fetch', { ok: true, files: [{ id: '10.1/x', status: 'failed', error: 'HTTP 403' }] })
    .includes('fetch-needs-human'));

const inv = g.policyInventory();
const skipRule = inv.find((p) => p.id === 'unattended-skip') || {};
const modelRule = inv.find((p) => p.id === 'model-must-complete') || {};
const modelDesc = inv.find((p) => p.id === 'model-must-complete-desc') || {};
push('unattended-skip：带「先答后补」两轮口径（后台仍在跑的 → 补增量、不重发全文）',
  g.UNATTENDED_SKIP.includes('后台下载中') && g.UNATTENDED_SKIP.includes('不要重发第一轮全文'),
  g.UNATTENDED_SKIP.slice(-160));
push('unattended-skip：seat=result 且限定 ingest/fetch/figures/zotero/status',
  skipRule.seat === 'result'
  && JSON.stringify(skipRule.tools) === JSON.stringify(['kb_ingest', 'kb_fetch', 'kb_figures', 'kb_zotero', 'kb_status']),
  JSON.stringify(skipRule));
push('model-must-complete：seat=session 且 throttle.once',
  modelRule.seat === 'session' && modelRule.throttle && modelRule.throttle.once === true,
  JSON.stringify(modelRule));
push('model-must-complete-desc：seat=description 且限定三个会触发首装的工具',
  modelDesc.seat === 'description'
  && JSON.stringify(modelDesc.tools) === JSON.stringify(['kb_ingest', 'kb_search', 'kb_rag']),
  JSON.stringify(modelDesc));

const s1 = g.sessionNotes(mkThrottle());
push('会话层一次性提示里带"模型准备不许跳过"',
  s1.some((s) => s.id === 'model-must-complete' && /模型准备不许跳过/.test(s.text)),
  s1.map((s) => s.id).join(','));
const t2 = mkThrottle();
g.sessionNotes(t2);
push('会话层提示只发一次（第二次为空）', g.sessionNotes(t2).length === 0, g.sessionNotes(t2).length);

const descIngest = g.guidedDescription('kb_ingest', 'X');
push('kb_ingest 描述里带镜像重试与"如实报错"',
  /KB_HF_MIRROR_FIRST/.test(descIngest) && /模型准备不许跳过/.test(descIngest), descIngest.slice(-120));
push('kb_stats 描述不被注入（避免两半描述漂移）', g.guidedDescription('kb_stats', 'X') === 'X');
console.log(JSON.stringify(out));
"""


_TOOL_RE = re.compile(r"name:\s*['\"](kb_[a-z_]+)['\"]")
BUDGET_TOOLS = ("kb_ingest", "kb_figures", "kb_zotero", "kb_fetch")
BUDGET_SENTENCE = "budget_s：本批总墙钟上限（秒，0=不限）"


def _tool_blocks(src):
    """按 `name: 'kb_x'` 把源码切成每个工具的块（到下一个工具名之前）。"""
    out = {}
    hits = list(_TOOL_RE.finditer(src))
    for i, m in enumerate(hits):
        end = hits[i + 1].start() if i + 1 < len(hits) else len(src)
        out.setdefault(m.group(1), src[m.start():end])
    return out


def _check_budget_schema(ctx):
    """静态（不跑引擎、不跑 node）：4 个批量工具在**两半**都暴露 `budget_s` 并原样透传给引擎。

    为什么需要这条：引擎侧的预算断言全绿只证明"引擎会按 req.budget_s 停"，**不能**证明模型
    真的能把这个参数传进来 —— 少一个 schema 字段，模型就永远传不到，越预算时它只会重跑整批。
    两半必须一致（s_host_half 的逐字段比对会兜底，这里补的是"这四个工具确实有它、检索工具确实没有"）。
    """
    for rel in ("npm-package/lib/index.js",):
        src = (REPO / rel).read_text(encoding="utf-8")
        blocks = _tool_blocks(src)
        missing = [t for t in BUDGET_TOOLS if t not in blocks]
        ctx.check("%s：4 个批量工具都在（工具名可定位）" % rel, not missing, ",".join(missing))
        declared = []
        passed = []
        described = []
        for t in BUDGET_TOOLS:
            b = blocks.get(t, "")
            declared.append(bool(re.search(r"budget_s[\"']?\s*:\s*\{", b)) and ("number" in b))
            passed.append("budget_s: args.budget_s" in b)
            described.append(BUDGET_SENTENCE in b)
        ctx.check("%s：4 个批量工具都声明了 budget_s（inputSchema 有它）" % rel, all(declared),
                  ",".join("%s=%s" % (t, ok) for t, ok in zip(BUDGET_TOOLS, declared)))
        ctx.check("%s：4 个批量工具都把 budget_s 原样透传（payload 里有 budget_s: args.budget_s）" % rel,
                  all(passed), ",".join("%s=%s" % (t, ok) for t, ok in zip(BUDGET_TOOLS, passed)))
        ctx.check("%s：4 个批量工具的工具描述里都有一句 budget_s 说明" % rel, all(described),
                  ",".join("%s=%s" % (t, ok) for t, ok in zip(BUDGET_TOOLS, described)))
        # 检索工具不在批量预算范围：它们的块里不许出现 budget_s 参数声明（描述里由 guidance 注入的不算）
        search_decl = [t for t in ("kb_search", "kb_rag")
                       if re.search(r"budget_s[\"']?\s*:\s*\{", blocks.get(t, ""))]
        ctx.check("%s：kb_search / kb_rag 没有 budget_s 参数（检索不在批量预算范围）" % rel,
                  not search_decl, ",".join(search_decl))


def _check_guidance(ctx):
    gpath = REPO / "npm-package" / "lib" / "guidance.js"
    hpath = REPO / "npm-package" / "lib" / "index.js"   # 动态半边已退役
    gsrc = gpath.read_text(encoding="utf-8")
    hsrc = hpath.read_text(encoding="utf-8")
    ctx.check("guidance.js 里有两条新规则与描述层短句",
              "id: 'unattended-skip'" in gsrc and "id: 'model-must-complete'" in gsrc
              and "id: 'model-must-complete-desc'" in gsrc
              and "MODEL_MUST_COMPLETE_BRIEF" in gsrc)
    # 动态半边退役后不再有"镜像块"：单实现直接 import guidance.js，规则天然同源。
    ctx.check("lib/index.js 直接 import guidance.js（退役后无镜像可漂移）",
              'from "./guidance.js"' in hsrc or "from './guidance.js'" in hsrc)

    script = ctx.tmpdir("node") / "guidance_check.mjs"
    script.write_text(GUIDANCE_NODE, encoding="utf-8")
    env = dict(os.environ)
    env["KB_REPO"] = str(REPO)
    try:
        p = subprocess.run(["node", str(script)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120,
                           cwd=str(ctx.sandbox), env=env)
    except FileNotFoundError:
        ctx.info("没有 node：只做了静态检查（guidance 行为断言需要 node）")
        return
    except subprocess.TimeoutExpired:
        ctx.check("node 跑 guidance 行为断言（120 s）", False, "TIMEOUT")
        return
    line = ""
    for ln in reversed(p.stdout.splitlines()):
        if ln.strip().startswith("["):
            line = ln.strip()
            break
    if not line:
        ctx.check("node 跑 guidance 行为断言", False,
                  (p.stdout[-300:] + p.stderr[-300:]).replace("\n", " "))
        return
    for item in json.loads(line):
        ctx.check(item["label"], item["ok"], item.get("detail", ""))


# ---------------------------------------------------------------- 入口

def run(ctx):
    from _helpers import load_engine                          # noqa: E402

    tmp = ctx.tmpdir("unattended")
    saved = _save_env()
    os.environ.pop("KB_BATCH_BUDGET_S", None)
    os.environ["HF_HUB_OFFLINE"] = "1"        # 双保险：本套件绝不联网下模型
    try:
        eng = load_engine("kbe_unattended")
        # 桩：不加载/不下载模型（本套件必须是 fast + 离线）
        eng.get_embedder = lambda: None
        eng.get_reranker = lambda: None

        _check_budget_units(ctx, eng)
        _check_ingest_budget(ctx, eng, tmp)
        _check_zotero_budget(ctx, eng, tmp)
        _check_fetch_budget(ctx, eng, tmp)
        _check_fetch_policy(ctx, eng, tmp)
        _check_figures_budget(ctx, eng, tmp)
        _check_model_path_ignores_budget(ctx, eng, tmp)
        _check_guidance(ctx)
        _check_budget_schema(ctx)
    finally:
        _restore_env(saved)
