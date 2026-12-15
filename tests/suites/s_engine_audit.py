"""引擎审计回归（1.7.0 整合轮 · task-1）。

覆盖这一轮改过的四块，全部离线、不加载真模型、不联网：

  A. 模型下载/镜像
     · `mirror=auto` 先用 3 s 探针决定线路（直连不可达就别先撞 20 s）；
     · 分母口径：清单里"这次真要下"的字节（有 safetensors 跳过 *.bin）；
     · 进度第一帧在问清单**之前**落盘（宿主立刻有东西可显示）；
     · 已就绪 → 幂等收尾（不再联网）；
     · snapshot_download 必须显式带 cache_dir（进度量的目录 = hub 写的目录）；
     · `roles=[]` / 未知角色 / 拼错的 mirror 的报错语义；
     · 残留 running 进度帧（写它的进程已死）不能被当成"正在下载"。

  B. 浏览器下载兜底
     · `.browser-results.jsonl` 陈旧记录不能翻成 downloaded（文件必须真的存在）；
     · source 归一（`arxiv-browser` / `browser` → arxiv|publisher，不再落 unknown/）；
     · 暂存目录清理；重复标识符去重；部分成功。

  C. figures 事务性
     · count 报"库内共几张"（不被 limit 截断）+ returned/truncated；
     · page 区间 / 非法 page 报错 / 越界页与图号没对上的文案分开；
     · Fig. S3 与 Fig 3 不坍缩；all 模式的 docs_missing_file；
     · 多篇里某篇文件丢了不吞掉后面的；force 打在坏 PDF 上保留旧索引。

  D. 引用块
     · 缓存命中写「耗时 0 ms（缓存命中）」；文档数进缓存 key；
     · 截断不切出假数字；速率/不确定度不按区间加粗。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import time
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))

SUITE = {"id": "engine_audit", "title": "引擎审计回归（模型镜像 / fetch 兜底 / figures / 引用块）",
         "tags": ["fast"], "needs_models": False}

ENV_RESTORE = ("HF_HUB_CACHE", "HF_HOME", "HF_ENDPOINT", "KB_EMBED_MODEL", "KB_RERANK_MODEL",
               "KB_HF_PROBE", "KB_HF_MIRROR_FIRST", "KB_FETCH_BROWSER_ATTEMPTS",
               "KB_BROWSER_TIMEOUT", "KB_FETCH_LAYOUT")


def _save_env():
    return {k: os.environ.get(k) for k in ENV_RESTORE}


def _restore_env(saved):
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


_PATCH_NAMES = ("_hf_direct_reachable", "_hf_probe_endpoint", "_model_cache_state",
                "_model_repo_files", "_snapshot_download_role", "_download_model_role",
                "_node_doi_pdf_script", "_browser_fetch_enabled", "_node_browser_script",
                "_candidate_sources")


def _snapshot_attrs(eng):
    return {n: getattr(eng, n) for n in _PATCH_NAMES}


def _restore_attrs(eng, saved):
    for n, fn in saved.items():
        setattr(eng, n, fn)


# ---------------------------------------------------------------- A. 模型下载

def _check_models(ctx, eng, tmp):
    saved = _save_env()
    orig_attrs = _snapshot_attrs(eng)
    os.environ["HF_HUB_CACHE"] = str(tmp / "hf_cache")
    os.environ["HF_HOME"] = ""
    os.environ.pop("HF_HOME", None)
    os.environ["KB_EMBED_MODEL"] = "BAAI/bge-small-zh-v1.5"
    os.environ["KB_RERANK_MODEL"] = "BAAI/bge-reranker-base"
    try:
        # —— 线路语义（探针结果用 stub 注入，不联网）——
        eng._hf_direct_reachable = lambda timeout=None: False
        attempts, note, probe = eng._hf_download_chain("auto")
        ctx.check("auto + 直连不可达 → 镜像优先、直连留作最后一手（不先撞直连）",
                  attempts == ["cn", "direct"], attempts)
        ctx.check("auto + 直连不可达 → 进度里写明 probe=direct-unreachable",
                  probe == "direct-unreachable", probe)
        eng._hf_direct_reachable = lambda timeout=None: True
        attempts, note, probe = eng._hf_download_chain("auto")
        ctx.check("auto + 直连可达 → 直连优先、镜像兜底", attempts == ["direct", "cn"], attempts)
        ctx.check("mirror=cn 只走镜像", eng._hf_download_chain("cn")[0] == ["cn"])
        ctx.check("mirror=hf 只走直连", eng._hf_download_chain("hf")[0] == ["direct"])
        attempts, note, probe = eng._hf_download_chain("weird")
        ctx.check("拼错的 mirror 按 auto 处理并且 note 说明", "无法识别" in note, note)

        # —— 探针只探一次（进程内缓存）——
        eng._hf_direct_reachable = orig_attrs["_hf_direct_reachable"]
        eng._hf_reset_probe()
        calls = {"n": 0}

        def _fake_probe(endpoint, timeout=3.0):
            calls["n"] += 1
            return False

        eng._hf_probe_endpoint = _fake_probe
        a = eng._hf_direct_reachable()
        b = eng._hf_direct_reachable()
        ctx.check("直连探针进程内只跑一次", calls["n"] == 1 and a is False and b is False, calls)
        eng._hf_reset_probe()
        os.environ["KB_HF_PROBE"] = "0"
        ctx.check("KB_HF_PROBE=0 关掉探针（强制直连优先）", eng._hf_direct_reachable() is True)
        os.environ.pop("KB_HF_PROBE", None)
        eng._hf_reset_probe()

        # —— 分母：清单里"这次真要下"的字节 ——
        files = [("model.safetensors", 100 * 1024 * 1024), ("pytorch_model.bin", 100 * 1024 * 1024),
                 ("onnx/model.onnx", 100 * 1024 * 1024), ("openvino/openvino_model.xml", 4096),
                 ("coreml/x.mlpackage", 4096), ("model.onnx", 2048), ("model.h5", 2048),
                 ("config.json", 1024), ("README.md", 4096), (".gitattributes", 16)]
        plan = eng._model_download_plan(files)
        ctx.check("有 safetensors → 跳过 *.bin（体积不翻倍）",
                  "pytorch_model.bin" in plan["skip"] and plan["safetensors"] is True, plan["skip"])
        ctx.check("有 safetensors → 跳过 onnx/ openvino/ coreml/ 与 .onnx/.h5（rerank 实测双份 1.1 GB）",
                  all(x in plan["skip"] for x in ("onnx/model.onnx", "openvino/openvino_model.xml",
                                                  "coreml/x.mlpackage", "model.onnx", "model.h5")),
                  plan["skip"])
        ctx.check("分母 = 真正会下的文件之和（不含其它权重格式/md/gitattributes）",
                  plan["total"] == 100 * 1024 * 1024 + 1024, plan["total"])
        plan2 = eng._model_download_plan([("pytorch_model.bin", 100 * 1024 * 1024),
                                          ("onnx/model.onnx", 2048)])
        ctx.check("没有 safetensors 时任何权重格式都不跳过（只有 onnx 的仓库不能跳空）",
                  plan2["skip"] == [] and plan2["total"] > 0, plan2)
        ctx.check("清单拿不到 → plan=None（退回提示值，不传 ignore）", eng._model_download_plan(None) is None)
        ctx.check("分母：有 plan 用 plan，没有退回提示值",
                  eng._model_total_bytes("embed", "x", {"total": 123}) == 123
                  and eng._model_total_bytes("embed", "x") == eng._MODEL_BYTES_HINT["embed"])

        # —— 仓库清单解析（假 urllib，不联网）——
        import urllib.request

        class _Resp:
            def __init__(self, payload):
                self._p = payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self._p

        real_urlopen = urllib.request.urlopen
        seen_url = []

        def _fake_urlopen(req, timeout=None):
            seen_url.append(getattr(req, "full_url", str(req)))
            return _Resp(json.dumps({"siblings": [
                {"rfilename": "model.safetensors", "size": 95},
                {"rfilename": "pytorch_model.bin", "size": 95},
                {"rfilename": "config.json", "size": 1}]}).encode("utf-8"))

        urllib.request.urlopen = _fake_urlopen
        try:
            got = eng._model_repo_files("BAAI/bge-small-zh-v1.5", "auto", timeout=0.1)
        finally:
            urllib.request.urlopen = real_urlopen
        ctx.check("清单解析：rfilename/size 逐条取出", got and got[0] == ("model.safetensors", 95), got)
        ctx.check("清单默认先问镜像（不先撞直连）", any("hf-mirror" in u for u in seen_url), seen_url)

        def _boom(req, timeout=None):
            raise OSError("no network")

        urllib.request.urlopen = _boom
        try:
            got2 = eng._model_repo_files("BAAI/x", "auto", timeout=0.05)
        finally:
            urllib.request.urlopen = real_urlopen
        ctx.check("清单拿不到 → None（不抛）", got2 is None, got2)

        # —— models_download：第一帧、幂等、失败信封 ——
        kb_root = tmp / "kb_models"
        progress_dir = tmp / "progress"
        progress_dir.mkdir(parents=True, exist_ok=True)
        pfile = progress_dir / "models-embed.progress.json"
        seen = {}

        def _repo_files(name, mirror=None, timeout=None):
            seen["phase_at_query"] = (json.loads(pfile.read_text(encoding="utf-8"))["phase"]
                                      if pfile.is_file() else "<missing>")
            return None

        eng._model_cache_state = lambda name: {"installed": False}
        eng._model_repo_files = _repo_files
        eng._snapshot_download_role = lambda *a, **k: "boom: unreachable"
        eng._hf_download_chain = lambda mirror=None: (["cn"], "test-chain", "direct-unreachable")
        res = eng._download_model_role("embed", str(kb_root), str(progress_dir), "auto")
        ctx.check("进度第一帧在「问清单」之前就落盘（phase=probe）",
                  seen.get("phase_at_query") == "probe", seen.get("phase_at_query"))
        ctx.check("下载失败：status=error / ready=false", res["status"] == "error" and res["ready"] is False, res)
        ctx.check("失败信封带镜像与 KB_HF_MIRROR_FIRST 的修复路径",
                  "hf-mirror" in (res.get("error") or "") and "KB_HF_MIRROR_FIRST=1" in (res.get("error") or ""),
                  res.get("error"))
        fin = json.loads(pfile.read_text(encoding="utf-8"))
        ctx.check("进度文件收尾为 error（宿主不会一直转圈）", fin.get("status") == "error", fin.get("status"))
        ctx.check("分母退回提示值（清单拿不到时）",
                  int(res.get("total_bytes") or 0) == eng._MODEL_BYTES_HINT["embed"], res.get("total_bytes"))

        # —— 已就绪 → 幂等收尾，不再联网 ——
        eng._model_cache_state = lambda name: {"installed": True, "cache_dir": str(tmp)}
        called = {"repo": 0, "snap": 0}

        def _must_not_call(*a, **k):
            called["repo"] += 1
            return None

        def _must_not_snap(*a, **k):
            called["snap"] += 1
            return "should not run"

        eng._model_repo_files = _must_not_call
        eng._snapshot_download_role = _must_not_snap
        res2 = eng._download_model_role("embed", str(kb_root), str(progress_dir), "auto")
        ctx.check("已就绪：直接 done，不再问清单/不再下载",
                  res2["ready"] is True and res2["status"] == "done" and called == {"repo": 0, "snap": 0}, called)
        fin2 = json.loads(pfile.read_text(encoding="utf-8"))
        ctx.check("已就绪：进度帧 percent=100", int(fin2.get("percent") or 0) == 100, fin2.get("percent"))

        # —— snapshot_download 的入参（cache_dir 必须显式）——
        # 前面几个用例把 repo/cache/snapshot 都换成了 stub：这里先换回真实现再测
        eng._model_repo_files = orig_attrs["_model_repo_files"]
        eng._model_cache_state = orig_attrs["_model_cache_state"]
        eng._snapshot_download_role = orig_attrs["_snapshot_download_role"]
        mod = types.ModuleType("huggingface_hub")
        kw_box = {}

        def _fake_snapshot_download(**kw):
            kw_box.update(kw)
            d = (Path(kw["cache_dir"]) / ("models--" + kw["repo_id"].replace("/", "--"))
                 / "snapshots" / "rev0")
            d.mkdir(parents=True, exist_ok=True)
            (d / "config.json").write_text("{}", encoding="utf-8")
            (d / "model.safetensors").write_bytes(b"\0" * 4096)
            return str(d)

        mod.snapshot_download = _fake_snapshot_download
        sys.modules["huggingface_hub"] = mod
        repo_dir = eng._hf_cache_root() / "models--BAAI--x"
        frames = []
        try:
            err = eng._snapshot_download_role("BAAI/x", repo_dir, 4096, lambda **kw: frames.append(kw),
                                              ignore=["pytorch_model.bin"])
        finally:
            sys.modules.pop("huggingface_hub", None)
        ctx.check("snapshot_download 显式带 cache_dir（与进度量的目录一致）",
                  kw_box.get("cache_dir") == str(eng._hf_cache_root()), kw_box.get("cache_dir"))
        ctx.check("snapshot_download 收到 ignore_patterns（跳过 *.bin）",
                  kw_box.get("ignore_patterns") == ["pytorch_model.bin"], kw_box.get("ignore_patterns"))
        ctx.check("下载成功返回 None 并落到 verify 帧",
                  err is None and any(f.get("phase") == "verify" for f in frames), frames[-1:])

        # —— 字节不动也要写心跳（否则长下载看起来像卡死）——
        def _slow_snapshot_download(**kw):
            time.sleep(2.3)                       # 期间一个字节都不写
            return ""

        mod2 = types.ModuleType("huggingface_hub")
        mod2.snapshot_download = _slow_snapshot_download
        sys.modules["huggingface_hub"] = mod2
        beats = []
        try:
            eng._snapshot_download_role("BAAI/slow", repo_dir, 1024, lambda **kw: beats.append(kw))
        finally:
            sys.modules.pop("huggingface_hub", None)
        ctx.check("字节不变时仍按心跳续写进度（≥2 帧，不是一次都不写）", len(beats) >= 2, len(beats))

        # —— cmd_models_download 入参语义 ——
        eng._download_model_role = lambda role, kb, pd, mirror: {"role": role, "ready": True,
                                                                "status": "done", "model": role}
        bad = eng.cmd_models_download({"roles": [], "kb_root": str(kb_root)})
        ctx.check("roles=[] 显式空 → ok=false 且说明原因",
                  bad.get("ok") is False and "为空" in (bad.get("error") or ""), bad.get("error"))
        bad2 = eng.cmd_models_download({"roles": ["bogus"], "kb_root": str(kb_root)})
        ctx.check("未知角色 → 报错里点名",
                  bad2.get("ok") is False and "bogus" in (bad2.get("error") or ""), bad2.get("error"))
        many = eng.cmd_models_download({"roles": ["embed", "embed", "rerank"],
                                        "kb_root": str(kb_root), "mirror": "CN"})
        ctx.check("roles 去重保序（embed 只下一次）",
                  sorted(many["roles"]) == ["embed", "rerank"] and len(many["roles"]) == 2, many["roles"])
        ctx.check("mirror 大小写归一（CN → cn 语义）", many.get("mirror") == "cn", many.get("mirror"))
        weird = eng.cmd_models_download({"roles": ["embed"], "kb_root": str(kb_root), "mirror": "huggingface-mirror"})
        ctx.check("拼错的 mirror 仍按 auto 走，并且在响应里回显",
                  weird.get("ok") is True and weird.get("mirror") == "huggingface-mirror", weird.get("mirror_note"))

        # —— 残留 running 帧：不能永远显示「正在下载」——
        prog_dir = tmp / "progress_stale"
        prog_dir.mkdir(parents=True, exist_ok=True)
        stale = {"status": "running", "role": "embed", "bytes": 1024,
                 "total_bytes": 10 ** 8, "percent": 1, "updated_at": time.time() - 3600}
        (prog_dir / "models-embed.progress.json").write_text(json.dumps(stale), encoding="utf-8")
        eng._model_cache_state = lambda name: {"installed": False}
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(prog_dir)})
        ctx.check("一小时没更新的 running 帧 → progress_stale=true，不算 downloading",
                  r["roles"]["embed"].get("progress_stale") is True
                  and "embed" not in (r.get("downloading") or []), r["roles"]["embed"].get("state"))
        fresh = dict(stale, updated_at=time.time())
        (prog_dir / "models-embed.progress.json").write_text(json.dumps(fresh), encoding="utf-8")
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(prog_dir)})
        ctx.check("刚写的 running 帧仍算下载中",
                  r["roles"]["embed"].get("progress_stale") is False
                  and r.get("downloading") == ["embed"], r["roles"]["embed"].get("state"))
    finally:
        _restore_attrs(eng, orig_attrs)
        _restore_env(saved)


# ---------------------------------------------------------------- B. fetch

def _pdf(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n")
    return path


def _check_fetch(ctx, eng, tmp):
    saved = _save_env()
    orig_attrs = _snapshot_attrs(eng)
    os.environ["KB_FETCH_BROWSER_ATTEMPTS"] = "1"      # 关掉重试轮（否则要 sleep 3–8 s）
    os.environ["KB_BROWSER_TIMEOUT"] = "5"
    os.environ.pop("KB_FETCH_LAYOUT", None)
    try:
        # —— source 归一 ——
        ctx.check("source: arxiv-browser → arxiv", eng._browser_source_kind({"source": "arxiv-browser"}, "10.5555/example") == "arxiv")
        ctx.check("source: browser + arXiv 号 → arxiv", eng._browser_source_kind({"source": "browser"}, "2401.00001") == "arxiv")
        ctx.check("source: browser + DOI → publisher", eng._browser_source_kind({"source": "browser"}, "10.5555/12345678") == "publisher")
        ctx.check("source: unpaywall 原样保留", eng._browser_source_kind({"source": "unpaywall"}, "10.5555/example") == "unpaywall")
        ctx.check("source: 缺 source → 按标识符推断", eng._browser_source_kind({}, "10.5555/87654321") == "publisher")

        # —— 陈旧结果：文件不存在不能翻成 downloaded ——
        target = tmp / "dl_stale"
        target.mkdir(parents=True, exist_ok=True)
        entry = {"id": "10.5555/stale", "status": "failed", "path": None}
        ok = eng._browser_result_apply(entry, {"doi": entry["id"], "ok": True,
                                               "file": str(target / "gone.pdf")})
        ctx.check("陈旧结果（文件不存在）不会被当成下载成功", ok is False and entry["status"] == "failed", entry)

        real = _pdf(target / "real.pdf")
        entry2 = {"id": "10.5555/real", "status": "failed", "path": None}
        ok2 = eng._browser_result_apply(entry2, {"doi": entry2["id"], "ok": True,
                                                 "file": str(real), "source": "arxiv-browser"})
        ctx.check("真实结果：状态/路径/source/sha256 齐全",
                  ok2 is True and entry2["status"] == "downloaded" and entry2["source"] == "arxiv"
                  and len(entry2.get("sha256") or "") == 64, entry2.get("source"))

        # —— 暂存清理 ——
        root = tmp / "dl_clean"
        stage = root / ".staging"
        stage.mkdir(parents=True, exist_ok=True)
        (stage / ".browser-results.jsonl").write_text("{}\n", encoding="utf-8")
        eng._fetch_stage_cleanup(stage, root)
        ctx.check("暂存清理：结果文件删掉、空目录一并收掉",
                  not (stage / ".browser-results.jsonl").exists() and not stage.exists())
        stage2 = root / ".staging2"
        stage2.mkdir(parents=True, exist_ok=True)
        (stage2 / "leftover.pdf").write_bytes(b"%PDF")
        eng._fetch_stage_cleanup(stage2, root)
        ctx.check("暂存清理：还有别的文件时保留目录（不误删）", stage2.is_dir())
        before = set(os.listdir(root))
        eng._fetch_stage_cleanup(root, root)
        ctx.check("flat 布局（stage==root）不整目录收拾", set(os.listdir(root)) == before)

        # —— cmd_fetch 端到端（假浏览器，不联网）——
        import subprocess
        real_run = subprocess.run
        calls = {"n": 0}

        def _fake_run(argv, **kw):
            calls["n"] += 1
            out = Path(argv[argv.index("--out") + 1])
            res = Path(argv[argv.index("--results") + 1])
            ids = [a for a in argv if a.startswith("10.")]
            recs = []
            for ident in ids:
                if ident == "10.5555/good":
                    f = _pdf(out / "good.pdf")
                    recs.append({"doi": ident, "ok": True, "file": str(f),
                                 "source": "browser", "title": "Good paper"})
                else:
                    recs.append({"doi": ident, "ok": False, "file": None,
                                 "source": "browser", "error": "cloudflare"})
            res.parent.mkdir(parents=True, exist_ok=True)
            res.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        eng._node_doi_pdf_script = lambda: None
        eng._browser_fetch_enabled = lambda: True
        eng._node_browser_script = lambda: str(tmp / "fake-browser.mjs")
        eng._candidate_sources = lambda ident: []
        subprocess.run = _fake_run
        try:
            target1 = tmp / "dl_browser"
            # 预置一份"上一轮"的结果文件：里面的文件早被搬走，只能靠"文件存在"判据挡住
            stage1 = target1 / ".staging"
            stage1.mkdir(parents=True, exist_ok=True)
            (stage1 / ".browser-results.jsonl").write_text(
                json.dumps({"doi": "10.5555/good", "ok": True,
                            "file": str(target1 / ".staging" / "old.pdf")}) + "\n", encoding="utf-8")
            r = eng.cmd_fetch({"identifiers": ["10.5555/good", "10.5555/bad"],
                               "target_dir": str(target1), "kb_root": str(tmp / "kb_fetch")})
            got = {f["id"]: f for f in r["files"]}
            ctx.check("部分成功：好的下载、坏的留 failed", r["downloaded"] == 1 and got["10.5555/bad"]["status"] == "failed",
                      {k: v["status"] for k, v in got.items()})
            ctx.check("下载成功那条落位到 publisher/ 下且带 sha256",
                      got["10.5555/good"]["status"] == "downloaded"
                      and Path(got["10.5555/good"]["path"]).parent.parent.name == "publisher"
                      and len(got["10.5555/good"].get("sha256") or "") == 64,
                      got["10.5555/good"].get("path"))
            ctx.check("manifest 记录了落位后的文件",
                      (target1 / "manifest.json").is_file()
                      and any(e.get("sha256") == got["10.5555/good"].get("sha256")
                              for e in json.loads((target1 / "manifest.json").read_text(encoding="utf-8"))["entries"]))
            ctx.check("暂存目录收掉了（.staging 不再残留）", not (target1 / ".staging").exists())
            skips = json.loads((target1 / ".fetch-skips.json").read_text(encoding="utf-8"))
            ctx.check("失败项进跳过硬表（下次不再白花时间）", "10.5555/bad" in skips, list(skips))

            # 重复标识符：只下一次
            target2 = tmp / "dl_dup"
            r2 = eng.cmd_fetch({"identifiers": ["10.5555/good", "10.5555/good"],
                                "target_dir": str(target2), "kb_root": str(tmp / "kb_fetch")})
            ctx.check("重复标识符去重（files 只一条、total=1）",
                      len([f for f in r2["files"] if f["id"] == "10.5555/good"]) == 1
                      and r2["total"] == 1, (r2["total"], len(r2["files"])))
        finally:
            subprocess.run = real_run
    finally:
        _restore_attrs(eng, orig_attrs)
        _restore_env(saved)


# ---------------------------------------------------------------- C. figures

def _fig_db(eng, kb):
    db = eng.connect(str(kb))
    pdf = kb / "fig-paper.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% placeholder\n")
    db.execute("INSERT INTO docs(path,title,kind,year,journal,chunk_count) VALUES(?,?,?,?,?,?)",
               (str(pdf), "graphene figures", "pdf", 2024, "Carbon", 0))
    for i in range(1, 15):
        db.execute("INSERT INTO figures(doc_id,page,idx,path,w,h,bytes,label,caption,created) "
                   "VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (1, ((i - 1) // 4) + 1, i, "figures/1/p%03d-f1.png" % i, 100, 80, 1000,
                    "Fig %d" % i, "caption %d" % i, time.time()))
    db.execute("INSERT INTO figures(doc_id,page,idx,path,w,h,bytes,label,caption,created) "
               "VALUES(?,?,?,?,?,?,?,?,?,?)",
               (1, 9, 99, "figures/1/p009-f9.png", 100, 80, 1000, "Fig. S3", "supp", time.time()))
    db.execute("INSERT INTO docs(path,title,kind) VALUES(?,?,?)", (str(kb / "gone.pdf"), "gone", "pdf"))
    broken = kb / "broken.pdf"
    broken.write_bytes(b"not a pdf at all")
    db.execute("INSERT INTO docs(path,title,kind) VALUES(?,?,?)", (str(broken), "broken", "pdf"))
    db.execute("INSERT INTO figures(doc_id,page,idx,path,w,h,bytes,label,caption,created) "
               "VALUES(3,1,1,'figures/3/p001-f1.png',100,80,1000,'Fig 1','c',?)", (time.time(),))
    db.commit()
    db.close()
    return pdf, broken


def _check_figures(ctx, eng, tmp):
    kb = tmp / "kb 图 库（空间+中文）"
    _fig_db(eng, kb)
    t0 = time.time()

    r = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "limit": 8})
    ctx.check("单篇 count = 库内总数（不被 limit 截断）", r.get("count") == 15, r.get("count"))
    ctx.check("单篇 returned = 本次返回张数，并标 truncated",
              r.get("returned") == 8 and len(r.get("figures") or []) == 8 and r.get("truncated") is True,
              (r.get("returned"), r.get("truncated")))
    ctx.check("截断时 note 说明 limit 与总数", "limit=8" in (r.get("note") or ""), r.get("note"))

    r = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "page": "3-5"})
    pages = sorted({f["page"] for f in r.get("figures") or []})
    ctx.check("page 区间 '3-5' 真按区间筛（不再是静默返回全篇）",
              r.get("ok") is True and pages and max(pages) <= 5 and min(pages) >= 3, pages)

    r0 = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "page": 0})
    ctx.check("page=0 报错（不再当没传）", r0.get("ok") is False and "1 基" in (r0.get("error") or ""), r0.get("error"))
    rb = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "page": "abc"})
    ctx.check("非法 page 报错", rb.get("ok") is False and "page" in (rb.get("error") or ""), rb.get("error"))
    rr = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "page": "5-3"})
    ctx.check("反向区间报错", rr.get("ok") is False, rr.get("error"))

    r = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "page": 99})
    ctx.check("越界页：count 仍是库内总数、返回 0 张",
              r.get("count") == 15 and r.get("figures") == [], (r.get("count"), r.get("figures")))
    ctx.check("越界页的 note 说「这一页没有配图」，不诱导 force 重抽",
              "没有落在第 99" in (r.get("note") or "") and "force" not in (r.get("note") or ""), r.get("note"))

    r = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "label": "Fig 42"})
    ctx.check("图号没对上：note 提图号（不是「这篇没有插图」）",
              "图号" in (r.get("note") or "") and "这篇没有可用" not in (r.get("note") or ""), r.get("note"))

    r = eng.cmd_figures({"kb_root": str(kb), "doc": 1, "label": "Fig. S3"})
    labels = [f.get("label") for f in r.get("figures") or []]
    ctx.check("Fig. S3 与 Fig 3 不坍缩（只返回补充材料那张）", labels == ["Fig. S3"], labels)
    ctx.check("_fig_num 保留 S 前缀", eng._fig_num("Fig. S3") == "s3" and eng._fig_num("Fig 3") == "3")

    r = eng.cmd_figures({"kb_root": str(kb), "all": True})
    ctx.check("all 模式 docs_missing_file 如实计数", r.get("docs_missing_file") == 1, r.get("docs_missing_file"))

    r = eng.cmd_figures({"kb_root": str(kb), "doc": "1,2"})
    ids = [d["doc"]["id"] for d in (r.get("docs") or [])]
    ctx.check("多篇里某篇源文件丢了，不吞掉后面的文档", r.get("mode") == "batch" and ids == [1, 2], ids)

    before = _count_figs(kb, 3)
    r = eng.cmd_figures({"kb_root": str(kb), "doc": 3, "force": True})
    after = _count_figs(kb, 3)
    ctx.check("force 打在坏 PDF 上：旧索引保留（不再被 DELETE 清空）",
              before == 1 and after == 1, (before, after))
    ctx.check("force 失败如实进 extract.errors", bool((r.get("extract") or {}).get("errors")), r.get("extract"))
    ctx.check("figures 全流程 < 10 s（无模型依赖）", time.time() - t0 < 10, round(time.time() - t0, 2))


def _count_figs(kb, doc_id):
    db = sqlite3.connect("file:%s?mode=ro" % (kb / "kb.sqlite").as_posix(), uri=True)
    try:
        return int(db.execute("SELECT COUNT(*) FROM figures WHERE doc_id = ?", (doc_id,)).fetchone()[0])
    finally:
        db.close()


# ---------------------------------------------------------------- D. 引用块

def _check_refs(ctx, eng, tmp):
    saved = _save_env()
    os.environ["HF_HUB_CACHE"] = str(tmp / "hf_refs")
    try:
        # —— B3：截断不切出假数字 ——
        s = "x" * 400 + " annealed at 852–934 °C"
        out = eng._ref_oneline(s, 420)
        ctx.check("截断不把 852–934 °C 切成 852–93…（不造不存在的数值）",
                  "852–93…" not in out and out.endswith("…"), out[-30:])
        ctx.check("截断后的长度不超上限太多", len(out) <= 436, len(out))

        # —— B4：速率 / 不确定度 / 区间 ——
        ctx.check("速率 1–10 °C/h 不加粗（与 _unit_measures 同口径）",
                  eng._ref_hl("cooled at 1–10 °C/h") == "cooled at 1–10 °C/h",
                  eng._ref_hl("cooled at 1–10 °C/h"))
        ctx.check("区间 852–934 °C 照旧加粗", eng._ref_hl("852–934 °C") == "**852–934 °C**",
                  eng._ref_hl("852–934 °C"))
        ctx.check("不确定度 825 ± 5 °C 整段加粗（不把 5 当独立值）",
                  eng._ref_hl("825 ± 5 °C") == "**825 ± 5 °C**", eng._ref_hl("825 ± 5 °C"))
        ctx.check("单值+单位照旧加粗", eng._ref_hl("grown at 620 °C for 4 h") ==
                  "grown at **620 °C** for **4 h**", eng._ref_hl("grown at 620 °C for 4 h"))

        # —— B1：缓存命中的来源声明 ——
        note = eng._source_note(318, 12, 3, 3, total_ms=4)
        ctx.check("非命中路径的 note 带真实耗时", "耗时 4 ms。" in note, note)
        hit = eng._cached_note(note)
        ctx.check("缓存命中改写为「耗时 0 ms（缓存命中）」",
                  "耗时 0 ms（缓存命中）。" in hit and "耗时 4 ms" not in hit, hit)
        ctx.check("缓存命中改写幂等（不会写两遍）", eng._cached_note(hit) == hit, eng._cached_note(hit))
        ctx.check("没有耗时尾巴时也能标出缓存命中",
                  "（缓存命中）" in eng._cached_note("以上内容……本次未命中。"),
                  eng._cached_note("以上内容……本次未命中。"))

        # —— B1/B2：真检索的缓存路径 ——
        kb = tmp / "kb refs"
        db = eng.connect(str(kb))
        doc = kb / "a.txt"
        doc.write_text("graphene CVD growth on copper", encoding="utf-8")
        db.execute("INSERT INTO docs(path,title,kind,chunk_count) VALUES(?,?,?,?)",
                   (str(doc), "paper A", "txt", 2))
        db.execute("INSERT INTO chunks(doc_id,section,weight,seq,text) VALUES(1,'Methods',1.0,1,?)",
                   ("graphene growth by chemical vapour deposition on copper foils",))
        db.execute("INSERT INTO chunks(doc_id,section,weight,seq,text) VALUES(1,'Methods',1.0,2,?)",
                   ("copper foils were annealed in hydrogen before growth",))
        db.commit()
        db.close()
        q = {"kb_root": str(kb), "query": "graphene copper growth", "mode": "keyword",
             "cache": "disk", "top_k": 2}
        r1 = eng.cmd_search(dict(q))
        r2 = eng.cmd_search(dict(q))
        ctx.check("第二次完全相同查询命中缓存", r2.get("cached") is True, r2.get("cached"))
        ctx.check("缓存命中的 source_note 不再回放上一轮耗时",
                  "（缓存命中）" in (r2.get("source_note") or "")
                  and "耗时 0 ms" in (r2.get("source_note") or ""), r2.get("source_note"))
        ctx.check("缓存命中时 ms/timing 一起归零",
                  r2.get("ms") == 0 and (r2.get("timing") or {}).get("total_ms") == 0, r2.get("timing"))

        db = eng.connect(str(kb))
        db.execute("INSERT INTO docs(path,title,kind,chunk_count) VALUES(?,?,?,?)",
                   (str(kb / "scan.pdf"), "scan", "pdf", 0))     # 0 分块：vec_n 不变
        db.commit()
        db.close()
        r3 = eng.cmd_search(dict(q))
        ctx.check("加一篇 0 分块文档后缓存失效（文档数进 key）", r3.get("cached") is False, r3.get("cached"))
        ctx.check("source_note 报新的库规模（2 篇）", r3.get("library_docs") == 2
                  and "2 篇文献" in (r3.get("source_note") or ""),
                  (r3.get("library_docs"), r3.get("source_note")))
    finally:
        _restore_env(saved)


# ---------------------------------------------------------------- 入口

def run(ctx):
    from _helpers import load_engine
    eng = load_engine("kbe_engine_audit")
    tmp = ctx.tmpdir("engine_audit")

    _check_models(ctx, eng, tmp)
    _check_fetch(ctx, eng, tmp)
    _check_figures(ctx, eng, tmp)
    _check_refs(ctx, eng, tmp)
