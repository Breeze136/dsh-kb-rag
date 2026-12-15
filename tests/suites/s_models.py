"""首次准备：模型体检 `models` 与进度文件（不需要模型、不联网、不建库）。

覆盖的是宿主"首次下载/入库进度条"所依赖的那部分引擎契约：
  · models 只读：不加载模型、不建库，能给出现在缺什么、多大、有没有在下载；
  · 缓存根优先级与"半截下载"识别（B19 回归）；
  · 进度文件按调用方给的目录读写（.kb-rag 而不是会被 kb_clear 清掉的 .kb-jobs）；
  · models_download 的入参校验（真下载另属 slow 用例，这里不联网）。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tests" / "suites"))

SUITE = {"id": "models", "title": "首次准备：模型体检 / 进度文件 / 下载入参",
         "tags": ["fast"], "needs_models": False}

EMBED_REPO = "models--BAAI--bge-small-zh-v1.5"


def _fake_cache(root: Path, *, with_weights: bool) -> None:
    """造一份 HF 缓存外形：snapshots/<rev>/ 下有 config + 权重（可选）。

    with_weights=False 时**真的删掉**权重文件：只"不写"是不够的，上一轮写的还在，
    体检会照旧判成就绪（踩过）。
    """
    snap = root / EMBED_REPO / "snapshots" / "rev0000"
    snap.mkdir(parents=True, exist_ok=True)
    (snap / "config.json").write_text("{}", encoding="utf-8")
    (snap / "modules.json").write_text("[]", encoding="utf-8")
    (snap / "tokenizer.json").write_text("{}", encoding="utf-8")
    weights = snap / "model.safetensors"
    if with_weights:
        weights.write_bytes(b"\0" * 4096)
    else:
        weights.unlink(missing_ok=True)


def run(ctx):
    from _helpers import load_engine                       # noqa: E402

    cache = ctx.tmpdir("hf_cache")
    progress_dir = ctx.tmpdir("progress")
    kb_root = ctx.tmpdir("kb_models")

    saved = {k: os.environ.get(k) for k in ("HF_HUB_CACHE", "HF_HOME", "KB_EMBED_MODEL", "KB_RERANK_MODEL")}
    os.environ["HF_HUB_CACHE"] = str(cache)
    os.environ.pop("HF_HOME", None)
    os.environ["KB_EMBED_MODEL"] = "BAAI/bge-small-zh-v1.5"
    os.environ["KB_RERANK_MODEL"] = "BAAI/bge-reranker-base"
    try:
        eng = load_engine("kbe_models")
        ctx.check("引擎暴露 cmd_models / cmd_models_download",
                  callable(getattr(eng, "cmd_models", None)) and callable(getattr(eng, "cmd_models_download", None)))

        # —— 空缓存：两个角色都缺，且不建库 ——
        t0 = time.time()
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(progress_dir)})
        ms = (time.time() - t0) * 1000
        ctx.check("models 返回双角色", isinstance(r.get("roles"), dict) and set(r["roles"]) == {"embed", "rerank"},
                  sorted((r.get("roles") or {}).keys()))
        ctx.check("空缓存 → embed 未就绪", r["roles"]["embed"]["ready"] is False, r["roles"]["embed"].get("state"))
        ctx.check("空缓存 → first_run=true", r.get("first_run") is True)
        ctx.check("missing_bytes 是正数（进度条分母有值）", int(r.get("missing_bytes") or 0) > 0, r.get("missing_bytes"))
        ctx.check("models 不建库（kb.sqlite 不存在）", not (kb_root / "kb.sqlite").exists())
        ctx.check("models 是廉价只读命令（< 3 s）", ms < 3000, round(ms))

        # —— 半截下载：有 config 没权重 → partial，且不算就绪（B19 回归）——
        _fake_cache(cache, with_weights=False)
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(progress_dir)})
        embed = r["roles"]["embed"]
        ctx.check("只有 config 没有权重 → partial", embed.get("partial") is True, embed)
        ctx.check("半截下载不算就绪", embed.get("ready") is False, embed.get("state"))

        # —— 权重齐全：就绪 ——
        _fake_cache(cache, with_weights=True)
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(progress_dir)})
        embed = r["roles"]["embed"]
        ctx.check("config + 权重齐全 → ready", embed.get("ready") is True, embed.get("state"))
        ctx.check("ready 后 first_run=false", r.get("first_run") is False)
        ctx.check("bytes 是目录真实字节（>0）", int(embed.get("bytes") or 0) > 0, embed.get("bytes"))

        # —— 进度文件：按调用方给的目录读，进行中要能被看到 ——
        prog = {"status": "running", "role": "embed", "bytes": 40 * 1024 * 1024,
                "total_bytes": 96 * 1024 * 1024, "percent": 41, "phase": "download"}
        (progress_dir / "models-embed.progress.json").write_text(
            json.dumps(prog, ensure_ascii=False), encoding="utf-8")
        # 先把"就绪"打掉，才能走到 downloading 分支（进度只对未就绪的角色有意义）
        _fake_cache(cache, with_weights=False)
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(progress_dir)})
        embed = r["roles"]["embed"]
        ctx.check("进度文件被原样带回", (embed.get("progress") or {}).get("percent") == 41,
                  (embed.get("progress") or {}).get("percent"))
        ctx.check("进行中的下载进 downloading 列表", r.get("downloading") == ["embed"], r.get("downloading"))
        ctx.check("state=downloading", embed.get("state") == "downloading", embed.get("state"))

        # —— 进度文件写坏也不能让体检崩 ——
        (progress_dir / "models-embed.progress.json").write_text("{not json", encoding="utf-8")
        r = eng.cmd_models({"kb_root": str(kb_root), "progress_dir": str(progress_dir)})
        ctx.check("坏进度文件不崩、返回 progress=null",
                  r["roles"]["embed"].get("progress") is None, r["roles"]["embed"].get("progress"))

        # —— models_download 入参校验（不联网：roles 为空直接拒绝）——
        bad = eng.cmd_models_download({"roles": [], "kb_root": str(kb_root)})
        ctx.check("roles 为空 → ok=false 且给出原因",
                  bad.get("ok") is False and isinstance(bad.get("error"), str) and len(bad["error"]) > 0,
                  bad.get("error"))

        # —— 命令表：serve 与 main 都要登记（宿主与 CLI 两条入口）——
        import inspect
        src = inspect.getsource(eng)
        ctx.check("serve 命令表登记 models", '"models": cmd_models' in src)
        ctx.check("main 命令表登记 models_download", '"models_download": cmd_models_download' in src)
        ctx.check("models_download 有 argv 入口（子进程不该依赖 stdin）",
                  'command == "models_download"' in src)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
