"""1.7.1 补丁批回归：~ 路径 / 引文姓氏 / fetch 状态 / 队列与后台任务 stale / budget 透传。

全部免模型、免网络；队列与 job 用临时目录手写状态文件。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))
from _helpers import load_engine                                  # noqa: E402

SUITE = {"id": "patch-171", "title": "1.7.1 补丁批（路径 / 引文 / 队列与 job stale）",
         "tags": ["fast"], "needs_models": False}


def _path_check(ctx, eng):
    req = eng._expand_req_paths({"kb_root": "~/kb", "zotero_db": "~/zotero.sqlite", "query": "~/x"})
    ctx.check("~ 路径：kb_root 展开到 home",
              req["kb_root"] == os.path.expanduser("~/kb"), req["kb_root"])
    ctx.check("~ 路径：zotero_db 展开到 home",
              req["zotero_db"] == os.path.expanduser("~/zotero.sqlite"), req["zotero_db"])
    ctx.check("~ 路径：非路径字段保持原样", req["query"] == "~/x", req["query"])


def _citation_check(ctx, eng):
    cite = "Anderson, J. (2020)"
    docs = [{"id": 1, "title": "T", "authors": "Andersonx; Q", "year": 2020, "doi": None}]
    ctx.check("引文姓氏：Anderson 不再子串命中 Andersonx",
              eng._match_cite_lib(cite, docs) is None,
              eng._match_cite_lib(cite, docs))
    docs[0]["authors"] = "Wei Anderson"
    hit = eng._match_cite_lib(cite, docs)
    ctx.check("引文姓氏：词边界命中真实作者", bool(hit) and hit.get("id") == 1, hit)
    ctx.check("引文姓氏：CJK 仍按子串匹配（无空格语言）",
              eng._author_name_match("王小明", "王") and not eng._author_name_match("王明", "李"),
              (eng._author_name_match("王小明", "王"), eng._author_name_match("王明", "李")))


def _fetch_check(ctx, eng):
    target = ctx.tmpdir("patch171_fetch") / "dl"
    saved = (eng._node_doi_pdf_script, eng._browser_fetch_enabled,
             eng._local_proxy_ports, eng._policy_gate)
    real_budget = eng._BatchBudget

    class _AlreadyExpired(real_budget):
        def __init__(self, seconds, t0=None):
            super().__init__(seconds if seconds else 1.0, t0=time.time() - 10.0)

    eng._BatchBudget = _AlreadyExpired
    eng._node_doi_pdf_script = lambda: None
    eng._browser_fetch_enabled = lambda: True
    eng._local_proxy_ports = lambda: []
    eng._policy_gate = lambda *a, **k: 0
    try:
        r = eng.cmd_fetch({"target_dir": str(target), "identifiers": ["10.5555/patch171"],
                           "budget_s": 1e-9})
    finally:
        (eng._node_doi_pdf_script, eng._browser_fetch_enabled,
         eng._local_proxy_ports, eng._policy_gate) = saved
        eng._BatchBudget = real_budget
    bc = r.get("browser_channel") if isinstance(r.get("browser_channel"), dict) else {}
    ctx.check("fetch 超预算但无失败项：browser_channel=not_needed（不再假报 skipped_budget）",
              bc.get("state") == "not_needed", bc)
    ctx.check("fetch 超预算：响应仍有 stopped_reason=budget",
              r.get("stopped_reason") == "budget" and r.get("deferred") == 1,
              (r.get("stopped_reason"), r.get("deferred")))


def _queue_check(ctx, eng):
    saved_stale = eng._QUEUE_STALE_S
    eng._QUEUE_STALE_S = 3600.0
    try:
        qroot = ctx.tmpdir("patch171_queue")
        eng.cmd_queue_add({"kb_root": str(qroot),
                           "identifiers": ["10.5555/q-old", "10.5555/q-new"]})
        qp = qroot / "download-queue.json"
        data = json.loads(qp.read_text(encoding="utf-8"))
        now = datetime.now()
        data["items"][0].update({
            "status": "running",
            "started": (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S"),
        })
        data["items"][1].update({
            "status": "running",
            "started": now.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        qp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        st = eng.cmd_queue_status({"kb_root": str(qroot), "limit": 10})
        by_id = {it.get("doi"): it for it in st.get("items", [])}
        ctx.check("队列：running 超过阈值标 stale，刚启动的不误报",
                  by_id.get("10.5555/q-old", {}).get("stale") is True
                  and not by_id.get("10.5555/q-new", {}).get("stale"),
                  {k: (v.get("stale"), v.get("age_s")) for k, v in by_id.items()})
        ctx.check("队列：stale_running / stale_after_s / note 一起返回",
                  st.get("stale_running") == 1 and st.get("stale_after_s") == 3600.0
                  and "疑似僵死" in str(st.get("note") or ""),
                  (st.get("stale_running"), st.get("stale_after_s"), st.get("note")))

        # budget_s 透传：cmd_queue_run 把请求里的 budget_s 原样交给 fetch。
        qroot2 = ctx.tmpdir("patch171_queue_budget")
        eng.cmd_queue_add({"kb_root": str(qroot2), "identifiers": ["10.5555/q-budget"]})
        captured = {}
        orig_fetch = eng.cmd_fetch

        def _fake_fetch(req):
            captured.update(req)
            return {"ok": True, "downloaded": 0, "skipped": 1,
                    "files": [{"id": "10.5555/q-budget", "status": "skipped"}]}

        eng.cmd_fetch = _fake_fetch
        try:
            eng.cmd_queue_run({"kb_root": str(qroot2), "max": 1, "budget_s": 42})
        finally:
            eng.cmd_fetch = orig_fetch
        ctx.check("队列：cmd_queue_run 把 budget_s 透传给 fetch",
                  captured.get("budget_s") == 42, captured.get("budget_s"))
    finally:
        eng._QUEUE_STALE_S = saved_stale


def _job_check(ctx, eng):
    saved_stale = eng._JOB_STALE_S
    eng._JOB_STALE_S = 3600.0
    try:
        kb = ctx.tmpdir("patch171_job")
        jdir = eng._jobs_dir(str(kb))
        jdir.mkdir(parents=True, exist_ok=True)
        old = time.time() - 7200

        jid_old = "abcdef123456"
        jf = jdir / (jid_old + ".job.json")
        pp = jdir / (jid_old + ".progress.json")
        jf.write_text("{}", encoding="utf-8")
        pp.write_text(json.dumps({"status": "running", "processed": 0}), encoding="utf-8")
        os.utime(jf, (old, old))
        os.utime(pp, (old, old))
        r = eng.cmd_status({"job_id": jid_old, "kb_root": str(kb)})
        ctx.check("后台 job：1h 无进展标 stale，但状态仍是 running（不误删/不伪装终态）",
                  r.get("status") == "running" and r.get("stale") is True
                  and r.get("last_activity_age_s", 0) > 3600,
                  {k: r.get(k) for k in ("status", "stale", "last_activity_age_s", "note")})

        jid_fresh = "abcdef654321"
        jf2 = jdir / (jid_fresh + ".job.json")
        pp2 = jdir / (jid_fresh + ".progress.json")
        jf2.write_text("{}", encoding="utf-8")
        pp2.write_text(json.dumps({"status": "running", "processed": 1}), encoding="utf-8")
        os.utime(jf2, (old, old))
        r2 = eng.cmd_status({"job_id": jid_fresh, "kb_root": str(kb)})
        ctx.check("后台 job：job 文件旧但 progress 仍在更新 → 不误判 stale",
                  r2.get("status") == "running" and not r2.get("stale"),
                  {k: r2.get(k) for k in ("status", "stale", "note")})
    finally:
        eng._JOB_STALE_S = saved_stale


def run(ctx):
    eng = load_engine("kbe_patch_171")
    _path_check(ctx, eng)
    _citation_check(ctx, eng)
    _fetch_check(ctx, eng)
    _queue_check(ctx, eng)
    _job_check(ctx, eng)
    src = (REPO / "npm-package" / "lib" / "index.js").read_text(encoding="utf-8")
    at = src.find('name: "kb_queue"')
    block = src[at:at + 7000] if at >= 0 else ""
    tm = re.search(r"timeoutMs:\s*(\d+)", block)
    ctx.check("DSH kb_queue：schema 暴露 budget_s、透传，工具超时覆盖 30 分钟 queue_run",
              'budget_s: { type: "number"' in block and "budget_s: args.budget_s" in block
              and bool(tm) and int(tm.group(1)) >= 1800000,
              (bool(tm), tm.group(1) if tm else "", "budget_s" in block))
