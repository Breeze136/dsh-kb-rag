"""Offline first-use check. Exercise a real PDF and both models in a disposable library."""

import os
import sys
import tempfile
from pathlib import Path


def verify():
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", KB_HF_PROBE="0",
                      KB_FIGURES_INGEST="0", KB_BATCH_BUDGET_S="0")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    import kb_engine as engine
    if sys.argv[1:] == ["--cache"]:
        sys.exit(0 if all(engine._model_cache_state(engine._model_role_name(role))["installed"]
                          for role in ("embed", "rerank")) else 1)
    import pymupdf as fitz

    def _scratch_parent():
        """Prefer <DSH_HOME>/kb-rag/tmp; restricted sessions may deny system TEMP.

        Returns a path string, or None to let tempfile fall back to its default.
        """
        candidates = []
        dsh_home = os.environ.get("DSH_HOME")
        if dsh_home:
            candidates.append(Path(dsh_home) / "kb-rag" / "tmp")
        try:
            candidates.append(Path.home() / ".dsh" / "kb-rag" / "tmp")
        except Exception:
            pass
        candidates.append(Path.cwd() / ".kb-rag-verify-tmp")
        for cand in candidates:
            try:
                cand.mkdir(parents=True, exist_ok=True)
                probe = cand / (".probe-%d" % os.getpid())
                probe.write_bytes(b"")
                probe.unlink()
                return str(cand)
            except OSError:
                continue
        return None

    with tempfile.TemporaryDirectory(prefix="kb-rag-check-", dir=_scratch_parent()) as scratch:
        pdf = Path(scratch, "graphene.pdf")
        root = str(Path(scratch, "index"))
        with fitz.open() as doc:
            for heading, text in (
                ("Methods", "Graphene growth on copper foil was performed at 1000 degrees Celsius. "
                 "The copper substrate was annealed before the graphene growth experiment."),
                ("Results", "Raman spectra of graphene were recorded at several positions. "
                 "The peak shape was used to compare the thickness of the graphene domains."),
            ):
                page = doc.new_page()
                page.insert_text((72, 72), heading)
                for row in range(6):
                    top = 108 + row * 98
                    page.insert_textbox(fitz.Rect(72, top, 490, top + 90), text)
            doc.save(str(pdf))

        print("Checking PDF ingestion and embeddings...", flush=True)
        ingest = engine.cmd_ingest({"paths": [str(pdf)], "kb_root": root})
        totals = ingest.get("totals") or {}
        if totals.get("added") != 1 or totals.get("vectors", 0) < 2 or ingest.get("vectors_missing"):
            raise RuntimeError(ingest.get("error") or getattr(engine, "_EMBED_ERR", "")
                               or f"PDF or embedding failed: {totals}")
        print("Checking hybrid search and reranking...", flush=True)
        result = engine.cmd_search({"query": "graphene growth on copper foil temperature",
                                    "kb_root": root, "top_k": 1, "depth": "deep",
                                    "mode": "hybrid", "rerank": True, "related": False})
        hit = (result.get("results") or [{}])[0]
        if (result.get("mode_used") != "hybrid" or result.get("embedding_error")
                or result.get("reranker") != engine._model_role_name("rerank")
                or hit.get("file") != pdf.name or "1000" not in hit.get("snippet", "")):
            raise RuntimeError(result.get("error") or result.get("embedding_error")
                               or getattr(engine, "_RERANK_ERR", "")
                               or "hybrid retrieval, reranking or PDF evidence check failed")
        print("PDF + embeddings + hybrid search + reranking OK", flush=True)


if __name__ == "__main__":
    try:
        verify()
    except Exception as exc:
        print(f"Verification failed: {type(exc).__name__}: {str(exc)[:500]}", file=sys.stderr)
        sys.exit(1)
