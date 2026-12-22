# Technical appendix

This appendix documents the tool surface, installation procedure, performance measurements, design
rationale, output conventions, library schema, limitations and documentation index. It is intended as
a reference; normal use does not require it.

---

## Tool surface

| Face | Used by | What it adds |
|---|---|---|
| DSH plugin | DSH desktop | 15 tools, `/kb` commands, tool cards, live ingest progress, figures in chat; 15 session skills (13 rule skills + `00-index` + `kb-paper`) |
| MCP server | Codex, Claude Code, any MCP host | 14 tools (no `kb_queue` / `kb_scope`, plus `kb_mcp_status`); terminal rendering |
| Adapters | Codex / Claude Code | native manifests, skills, one-command install |

The adapter installs the native plugin manifest, the MCP server and the eight skills (router, depth
routing, fetch channels, manual curation, metadata repair, library diagnosis, answer quality,
download worker), then runs an MCP smoke test that asserts 14 tools.

The engine is one Python file with a JSON-lines protocol. It is byte-identical in the repo and in
the npm package; the two DSH halves are checked field-by-field in the test suite. There is no second
retrieval implementation to drift.

### Tool map

| Tool | What it does |
|---|---|
| `kb_ingest` | Parse, chunk and embed PDFs, folders or Zotero exports |
| `kb_status` | Poll a background ingest job |
| `kb_zotero` | Migrate a Zotero library (PDF attachments; missing files are skipped) |
| `kb_search` | Hybrid search with filters (authors / year / journal / section / title / kind / doc_id / path_prefix) |
| `kb_rag` | Answer a question from the library, with a numbered reference block |
| `kb_verify` | Check one claim against the library; four verdicts |
| `kb_figures` | Return cropped figures with captions; backfill an old library |
| `kb_library` | File the library into a domain folder tree + Excel index + catalog page |
| `kb_stats` | Library counts and index status |
| `kb_dedup` | Remove duplicate documents, keeping the earliest id |
| `kb_clear` | Clear the library (requires `confirm: true`) |
| `kb_fetch` | Download a DOI / arXiv paper (HTTP, publisher, browser channel) and optionally ingest |
| `kb_web` | Search Crossref / OpenAlex / arXiv for papers outside the library |
| `kb_queue` | Background ingest / download queue (DSH only) |
| `kb_scope` | Session-level retrieval scope (DSH only) |

The MCP surface is the same minus `kb_queue` / `kb_scope`, plus `kb_mcp_status` (14 tools).

---

## Install details

**DSH desktop (recommended).** Settings → Plugins → Add plugin → enter `dsh-kb-rag@1.7.2` (or the project URL) → install **1.7.2**; the session
skills land in `<DSH_HOME>/skills` (13 rule skills, `00-index` from the npm package, and the
`kb-paper/` directory); restart DSH; start a new conversation. The full walkthrough — dependencies, a
machine with no system Python, model mirrors — is [docs/INSTALL.md](INSTALL.md).

**One paste.** [docs/INSTALL-PROMPT.md](INSTALL-PROMPT.md) contains a prompt that detects the
DSH runtime, builds a private venv, installs the plugin, downloads the models, verifies the result,
and reports what it skipped.

**Codex / Claude Code.**

```bash
npx dsh-kb-rag install --agent codex        # or claude-code
```

**Already on 1.6.8?** Uninstall the old entry, restart DSH, install 1.7.2 (additive). The library
auto-migrates v4 → v6 (additive only); no re-ingest is needed. Figures for already-indexed papers
arrive through `kb_figures({all: true})` or the next ingest. See
[docs/UPGRADE-1.7.0.md](UPGRADE-1.7.0.md).

Install and batch runs are built to keep going: optional checks that fail or stall are skipped and
recorded; Python deps and the plugin are retried once; the model download is the one MUST — retried
through the mirror and never skipped.

### Writing pipeline

The `kb-paper` writing pipeline is installed with the plugin as a session skill at
`<DSH_HOME>/skills/kb-paper/`; it uses kb-rag as its evidence layer. Its Python dependencies —
`PyYAML>=6.0` for the gates and `python-docx>=1.1` for Word delivery, plus `lxml` — are not part of
the default installation (approximately 4.3 MB download / 11.7 MB installed). Add them with the
paper flag:

```bash
npx dsh-kb-rag install --agent codex --with-paper
# or: install.cmd -WithPaper / scripts/install.sh --with-paper
```

Without `PyYAML` the gate exits 2 with an install hint; retrieval and Q&A continue to work.

---

## Test suite and performance

Measured on Windows, CPU inference, a 248-document / 20,760-chunk library:

| | |
|---|---|
| `quick` query, warm | **0.33–0.38 s** |
| `deep` query, warm | **1.4–1.9 s** |
| Re-ingest unchanged folder | **2.17 s** (about 40× faster) |
| First model download | **107.7 s / 1.15 GiB** (mirror) |
| Test suite | **35 suites / 1254 assertions / ~180 s** (fast; `--all`: 38 suites / 1264 assertions) |

The full table, device handling and per-stage numbers are in
[docs/TECHNICAL.md](TECHNICAL.md#12-实测性能). Device failures degrade to CPU instead of
aborting the batch; the engine uses CUDA when it works.

---

## Design choices

### Evidence is a sentence, not a snippet

A fixed character window can start and end mid-clause and still read like a clean measurement.
kb-rag returns the sentence, the continuous context around it, and flags that separate a measured
value from an author's inference or a neighbouring sentence. That is what makes `kb_verify`
possible.

### Figures are paths, not bytes

A 150 KB figure base64-encoded is ~200k characters — the whole context budget for one image. kb-rag
crops figures at ingest, stores them under `<library>/figures/<doc_id>/`, and returns a relative path
plus a ready markdown line. The client reads the file lazily; the model only pastes a short path.

### Two retrieval stages, because most questions are cheap

`quick` avoids the reranker and the citation chain, so a “where is this mentioned?” question stays
under half a second. `deep` pays ~1.9 s for cross-paper comparison. The default is `quick`; the
session default and per-call `depth` let you choose.

### Small local models, lazy loading

Embedding is `bge-small-zh-v1.5` (512-dim); reranking is `bge-reranker-base`, used only in `deep`.
The engine is a resident daemon: models load once, a crashed daemon is replaced, and a missing
reranker only turns reranking off for that call.

### Incremental by content, not by timestamp

Every file is identified by SHA-256. Unchanged files are skipped; the same content in another folder
is marked `duplicate` and reuses the original document; a file whose content changed is re-parsed
and re-embedded. Re-running an ingest after adding ten papers touches ten papers, not the library.

### One engine, three faces

The DSH plugin, the MCP server and the per-host adapters are thin faces over the same engine — they
do not re-implement retrieval.

---

## Output format

A hit comes back as a verbatim sentence (`quote`) inside a continuous window (`context`), tagged
`[数值]` / `[推断性措辞]` / `[邻近句推断]`. The model is told to write the prose and copy the numbers
from the evidence; the reference block is generated by the engine, not re-invented by the model.

Abbreviated example:

```text
**Knowledge base sources Top-2**
deep · reranked with BAAI/bge-reranker-base

1. [Chemical vapour deposition of graphene on copper substrates](https://doi.org/10.5555/12345678)
   — Author A; Author B · 2024 · Carbon · Results · p.4
> graphene domains nucleate on the copper surface and coalesce into a continuous film ...
  at a growth rate of ~2 um/min

## References

**[1]** Author A; Author B. Chemical vapour deposition of graphene on copper substrates. *Carbon*, 2024. DOI: [10.5555/12345678](https://doi.org/10.5555/12345678)
```

The body sentence would carry `¹`; the block header and the reference entry carry the same `[1]`.
Metadata lives in the reference entry, not in the prose: one entry is one line, entries separated by
a blank line — a blank line is the only line break Markdown keeps when a model copies the block
verbatim, whereas three lines held together by trailing double spaces collapse into one welded line.
The quoted sentence and its section stay in the body citation block. Authors, journals and DOIs above
are placeholders; the format is real. Conventions: [docs/OUTPUT-FORMAT.md](OUTPUT-FORMAT.md).

---

## Schema and upgrade

- `SCHEMA_VERSION`: v4 → **v6** (v5 adds the `figures` table; v6 is a later additive step).
- `PARSER_REV`: **5**.
- Old libraries need no re-ingest; figures for already-indexed papers arrive through
  `kb_figures({all: true})` or the next ingest.
- Migration history: [docs/MIGRATION.md](MIGRATION.md).

---

## Limits

- **Scanned PDFs are not supported.** No text layer means no indexing; run OCR first.
- **Page anchors are PDF-only.** TXT/MD/DOCX fall back to section-level location.
- **Citation linking needs a re-ingest.** Superscript detection and reference splitting happen at
  parse time.
- **Metadata is only as good as the PDF.** Zotero fields are preferred; missing values are inferred
  from the cover page.
- **Batch budgets are checked between items**, not inside one long file. Model downloads have no
  overall cap (they resume).
- **The UI chrome is Chinese in 1.7.0**; English chrome is planned.

More: [docs/TECHNICAL.md](TECHNICAL.md#14-已知限制) and [docs/BACKLOG.md](BACKLOG.md).

---

## Library tree command and environment

```bash
python kb_engine.py library '{"kb_root": "<kb-root>", "target": "<library-dir>"}'
```

- **No field taxonomy or keywords are built in**: without `<kb-root>/taxonomy.json` nothing is
  auto-classified and every document goes to `00-uncategorized`. A taxonomy is opt-in and
  user-supplied (domain labels, keywords and subdomains are yours).
- When a taxonomy is supplied, classification scores title / journal / body keywords
  (title ×3, journal ×2, body ×1); anything below the threshold goes to `00-uncategorized`.
- Hard links by default; same volume costs no extra space and deleting a file in the tree never
  touches the library PDF. Cross-volume falls back to copy.
- Drop your own `taxonomy.json` in the kb root to enable classification for your fields.
- Set `KB_LIBRARY_DIR=<library-dir>` once and every finished `kb_fetch` / queue run rebuilds it.
- `budget_s` (or `KB_BATCH_BUDGET_S`) caps a batch; unfinished items come back as `skipped` with a
  reason, and the model download ignores the cap.

---

## Documentation index

| Document | Contents |
|---|---|
| [docs/INSTALL.md](INSTALL.md) | Install guide: dependencies, DSH-only machines, models, mirrors, the copy-paste prompt |
| [docs/INSTALL-PROMPT.md](INSTALL-PROMPT.md) | The lazy prompt on its own |
| [docs/PAPER.md](PAPER.md) / [docs/PAPER_CN.md](PAPER_CN.md) | kb-paper writing pipeline: stages, gates, install, quick start |
| [docs/ARCHITECTURE.md](ARCHITECTURE.md) | One-page architecture: layers, code map, four flows, data model, tool map |
| [docs/TECHNICAL.md](TECHNICAL.md) | Technical appendix: versions, commands, tool parameters, retrieval math, env vars, performance, limits |
| [docs/DESIGN.md](DESIGN.md) | Storage model, chunking, retrieval pipeline, engine protocol |
| [docs/OUTPUT-FORMAT.md](OUTPUT-FORMAT.md) | Output and citation conventions |
| [docs/CODEX.md](CODEX.md) / [docs/AGENTS.md](AGENTS.md) | Codex / Claude Code / plain-MCP install and behaviour |
| [docs/UPGRADE-1.7.0.md](UPGRADE-1.7.0.md) | Upgrading from 1.6.8 (schema v4 → v6, figures, output format v3, progress, kb_library, skills, optional paper deps) |
| [docs/MIGRATION.md](MIGRATION.md) | Schema migration, v1 through v5 |
| [docs/TROUBLESHOOTING.md](TROUBLESHOOTING.md) | Symptom-to-fix table and the before-report checklist |
| [mcp-server/README.md](../mcp-server/README.md) | MCP configuration, tool mapping, timeouts |
| [CHANGELOG.md](../CHANGELOG.md) | Release history |
| [SECURITY.md](../SECURITY.md) / [UNINSTALL.md](../UNINSTALL.md) | Execution model / removal |

---

## Search terms

kb-rag is a **local, offline-first literature RAG** for **Zotero libraries and PDF folders**,
delivered as a **DSH plugin / MCP server**; answers carry **page, DOI and citation provenance** plus
**real figures**, and it can tell an author's measurement from a cited one.

If you are looking for “local literature knowledge base”, “Zotero AI search”, “chat with PDFs
without uploading”, “paper Q&A with citations”, “literature review tool”, “MCP server for papers” or
“DeepSeek Harness plugin”, this is it.

**English:** local literature RAG, private RAG, offline RAG, chat with PDFs, Zotero AI search, PDF
knowledge base, paper question answering, citation-grounded answers, page-level citations, DOI
citations, literature review tool, research assistant, MCP server for papers, DeepSeek Harness
plugin, Codex MCP, Claude Code MCP, local embeddings, bge-small, bge-reranker, SQLite
vector search, figure extraction, citation verification, academic research tool.

**中文**：本地文献知识库、文献 RAG、Zotero 本地检索、PDF 论文问答、论文引用溯源、页码级引用、DOI
引用、文献综述工具、离线 RAG、私有知识库、MCP 文献服务器、DeepSeek Harness 插件、论文插图提取、
引文核对、研究生文献管理。
