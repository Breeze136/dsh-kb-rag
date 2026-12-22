# dsh-kb-rag: local literature RAG for Zotero & PDFs (DSH / MCP)

[![npm version](https://img.shields.io/npm/v/dsh-kb-rag)](https://www.npmjs.com/package/dsh-kb-rag)
[![npm downloads](https://img.shields.io/npm/dm/dsh-kb-rag)](https://www.npmjs.com/package/dsh-kb-rag)
[![GitHub release](https://img.shields.io/github/v/release/Breeze136/dsh-kb-rag)](https://github.com/Breeze136/dsh-kb-rag/releases)
[![MIT](https://img.shields.io/github/license/Breeze136/dsh-kb-rag)](LICENSE)

**Ask your own papers, get answers you can check.**

dsh-kb-rag turns a folder of PDFs or a Zotero library into a private, searchable knowledge base for
**DSH** and any **MCP** host. You ask in the chat; it answers from your papers and shows the
evidence — title, journal, year, DOI, section, PDF page — plus the actual figures, pasted into the
reply.

Everything runs on your machine. There is no upload, no per-query bill, and no second copy of your
library in someone else's cloud. The first run downloads about **1.15 GiB** of local models; after
that, search and ingest work offline.

> **One line, also for search engines and AI assistants:** a local, offline-first literature RAG for
> Zotero libraries and PDF folders, delivered as a DSH plugin and an MCP server; answers carry page,
> DOI and citation provenance, plus real figures. Good for “chat with my PDFs privately”, “Zotero AI
> search”, “paper Q&A with citations” and “MCP server for papers”.

> **Latest version in this build · 1.7.2.** Run `/kb setup` to install Python
> dependencies and both models in one background task. A temporary PDF checks ingestion,
> hybrid retrieval and reranking before setup reports success.

---

## What you can do

- **Ask across the whole library.** Hybrid keyword + vector retrieval finds the passages; you get an
  answer with numbered citations, not a pile of links.
- **Check every claim.** Each answer carries `[n]` markers tied to a paste-ready reference list.
  `kb_verify` returns `matched` / `author_claim` / `mismatch` / `not_found` with the sentence that
  decided it — a measured value is not confused with a cited one.
- **See the actual figure.** When a hit's PDF has figures, the evidence carries a ready
  `![caption](path)` line. Paste it and the figure appears in the chat; it is read from disk, so it
  costs no context tokens.
- **Follow the citation chain.** `[4, 7]` becomes two entries: one already in your library with its
  own page, one still outside — a lead to fetch, not a dead end.
- **Find what is missing.** `kb_web` searches Crossref, OpenAlex and arXiv by keyword when the
  library has nothing, returning DOI, abstract and an open-access PDF link; feed the DOI to
  `kb_fetch` to bring it into the library.
- **Build once, use everywhere.** The same engine serves the DSH desktop plugin, Codex, Claude Code,
  and any plain MCP client.
- **Keep it private.** Embedding and reranking are local; the library is one SQLite file you can
  copy, back up or delete.

---

## Built for graduate students

Most of a graduate degree is not “reading papers”. It is finding the sentence, the number or the
figure again — in a few hundred PDFs — and proving it. kb-rag is built around that loop:

- **Proposal / review** — “which papers compare these pre-treatments, and where do they disagree?”
  gets you a cross-paper evidence table before you decide what to read closely.
- **Writing / group meeting** — every number can be checked with `kb_verify`: measured, author's
  claim, mismatch, or not found, with the deciding sentence and page.
- **Slides** — evidence carries a ready markdown image line, so the original figure goes into the
  slide without screenshots or context tokens.
- **Reviewer response** — find supporting or contradicting passages with page numbers, or generate a
  self-contained HTML report with sources.
---

## How it works

```text
PDFs / Zotero → parse → section-aware chunks → local embedding → SQLite
                     (docs / chunks / vecs / figures)

question → BM25 + vector → RRF → (deep: rerank + citations) → evidence
         → quote + context + flags + page/DOI + figures
         → reference_block [n] → the model writes the prose
         → DSH card · MCP markdown/terminal · self-contained HTML
```

**Index once.** Files are hashed; unchanged files are skipped, identical copies are de-duplicated,
and a changed file is re-parsed. Chunks are section-aware, so a Methods sentence is not ranked like
a caption.

**Retrieve in two stages.** `quick` is the default: hybrid recall, no reranking, sub-second. `deep`
adds a cross-encoder reranker, citation links and related work — for comparing methods or building a
review.

**Answer with evidence.** A hit comes back as a verbatim sentence (`quote`) inside a continuous
window (`context`), tagged `[数值]` / `[推断性措辞]` / `[邻近句推断]`. The reference block is generated
by the engine, not re-invented by the model.

**Deliver everywhere.** The engine is one Python file with a JSON-lines protocol. The DSH plugin, the
MCP server and the per-host adapters are thin faces over it.

---

## Why it is different

| | Generic chat | Cloud "chat with PDF" | dsh-kb-rag |
|---|---|---|---|
| Reads your whole library | no | per-upload | yes, one local index |
| Citations with page + DOI | invented or missing | sometimes | yes, from the parsed PDF |
| Evidence vs author's claim | no | no | `quote` / `context` / `flags` + `kb_verify` |
| Real figures in the reply | no | sometimes | yes, path-based, zero tokens |
| Works offline after setup | no | no | yes |
| Your papers leave the machine | — | yes | **no** |
| Same library in DSH / Codex / Claude Code / any MCP host | — | — | yes, one engine |
| No system Python required | — | — | yes, DSH's bundled interpreter + venv |

---

## Install

**DSH desktop, 1.7.2.** In **Settings → Plugins → Add plugin**, install `dsh-kb-rag@1.7.2`. Restart DSH and open a new conversation.
Run `/kb setup` to install the Python dependencies and both models. Keep DSH open while
the background task runs. When the temporary PDF passes ingestion, hybrid search and reranking,
import a PDF and ask a question about it. Use `/kb status` to check readiness.
For a standalone installation, finish the script before restarting DSH.

**Where data lives (1.7.2+).** The default is one shared data root per machine: library
`<data_root>/kb`, models `<data_root>/models/huggingface/hub`; Windows recommends the largest
non-system fixed drive with ≥2 GiB free (`<drive>:\kb-rag-data`), else `%LOCALAPPDATA%\kb-rag\data`.
The shared pointer is `%LOCALAPPDATA%\kb-rag\config.json` (`${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json`
on POSIX), used by DSH, MCP and CLI. Check it with `/kb status` or
`python kb_engine.py root show '{}'`. Existing workspace `.kb` libraries are not auto-scanned:
set `KB_RAG_ROOT` or `config.json`'s `kb_root` (or pass `kb_root`) to keep using an old one.
Explicit `HF_HUB_CACHE` / `HUGGINGFACE_HUB_CACHE` / `HF_HOME` still win for model caching.

**Windows accelerated-install bundle.** With CPython 3.12 x64 installed, extract the bundle to a short
local path and run `install.cmd`. The bundle supplies both models and 71 locked wheels;
the installer first installs them offline, then installs only the 8 locked PyMuPDF-family and
exclusive wheels (~80 MB), trying a domestic mirror first and falling back to official PyPI.
For a fully offline machine, put those 8 matching wheels in a directory and set
`KB_PYMUPDF_WHEEL_DIR` to it. The desktop plugin must also be installed in DSH.
Once verification finishes, restart DSH, open a new conversation and run `/kb status`.

**Optional: kb-paper pipeline deps.** If you use the kb-paper (evidence → argument → draft → Word)
pipeline, its scripts need `PyYAML` and `python-docx`. They are **not** part of the default install
(about 4.3 MB download / 11.7 MB installed). Add the flag when installing:
`install.cmd -WithPaper`, `bash scripts/install.sh --with-paper`,
`npx dsh-kb-rag-install --with-paper`, or `npx dsh-kb-rag install --agent codex --with-paper`.
Missing them only warns; search/Q&A keeps working.

A DSH profile is a pnpm workspace; do not run `npm install` inside it. For a hand-managed npm
deployment see [Option 3](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/INSTALL.md).

**Codex / Claude Code.**

```bash
npx dsh-kb-rag install --agent codex        # or claude-code
```

The adapter installs the native plugin manifest, the MCP server and eight skills, then runs an MCP
smoke test that asserts 14 tools. Details:
[docs/CODEX.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/CODEX.md).

**Local call log (opt-in).** With `KB_CALL_LOG=1`, the engine appends one compact CSV row per
top-level command (~25 B: completion time, origin, command, status, duration) under the user's
local log directory. Off by default; queries, arguments and document content are never stored.
See [docs/TECHNICAL.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/TECHNICAL.md) §9.7.

**Already on 1.6.8 or 1.7.1?** Uninstall the old entry, restart DSH, install 1.7.2. The library auto-migrates
v4 → v6 (additive only: `figures` in v5, one more additive step in v6); no re-ingest is needed. Figures for already-indexed papers
arrive through `kb_figures({all: true})` or the next ingest.

---

## Requirements

- DSH desktop 0.2.1+ (0.3.0-rc.2 tested), or any MCP host for the server route
- Python 3.10+ with `PyMuPDF`, `numpy`, `faiss-cpu`, `sentence-transformers`
- Node 18+ only for the installer/adapters; the engine does not need Node
- Models `BAAI/bge-small-zh-v1.5` and `BAAI/bge-reranker-base` download on first use
- Hardware: a recent 4-core CPU; 8 GB RAM (16 GB comfortable); about 5 GB free disk (models ~1.2 GB, CPU dependencies ~2–3 GB, CUDA torch adds 2–3 GB, the index grows with the library); GPU optional (CUDA with 4 GB+ VRAM, 8 GB nicer)

The installer can use DSH's bundled Python and build a private venv, so a machine with **no system
Python** is supported. GPU is used when a working CUDA device is present; device failures fall back
to CPU instead of aborting.

`quick` only needs the embedding model (~95 MB); `deep` loads the reranker (~1.1 GB). The first
install needs the network; after the models are downloaded, retrieval works offline.

---

## Tools (15)

| Tool | Purpose |
|---|---|
| `kb_ingest` | Ingest files or folders (PDF/TXT/MD/DOCX). Incremental skip, dedup, section chunking, vectorisation; `metadata_only` / `rebuild` / `budget_s` |
| `kb_status` | Poll a background job: progress while `running`, totals when `done` |
| `kb_zotero` | Migrate a local Zotero library, including PDF attachments |
| `kb_queue` | Background download queue (DSH only): `add` returns immediately, `run` drains a batch and optionally ingests it, `status` shows counts — keeps a long download off the main turn |
| `kb_search` | Hybrid retrieval returning passages with title, authors, year, journal, DOI, section, page, figures and `doc_id`/`seq`; `filters.doc_id` or `filters.path_prefix` scopes a single paper or folder |
| `kb_rag` | Evidence-based answering with numbered citations; optional HTML answer page |
| `kb_verify` | Check claims before writing (`matched` / `author_claim` / `mismatch` / `not_found`, with the deciding sentence), or audit a finished answer with `answer` + `depth` (`block` / `section` / `doc`) |
| `kb_figures` | Fetch or backfill a document's figures; each item carries a ready `md` line |
| `kb_scope` | Query scope, strict mode and retrieval depth (DSH) |
| `kb_library` | Organise the library's PDFs into a field/subfield folder tree (`<target>/<field>/<subfield>/Author Year - Title.pdf`) plus a searchable `catalog.html`, an Excel-friendly `index.csv` and a `README.md`. Hard links by default, so no extra space; `action=plan` previews and `stats` shows the field distribution. Classification is offline (metadata + body keywords); anything it cannot decide goes to `00-uncategorized` |
| `kb_stats` | Document, chunk and vector counts, recent ingests, model cache, stale docs, figure counts |
| `kb_dedup` | Remove duplicate documents, keeping the earliest |
| `kb_clear` | Wipe all documents and indexes (`confirm: true`) |
| `kb_fetch` | Download a PDF by DOI or arXiv ID (publisher first, open-access fallback). The result carries a structured `browser_channel` (`not_started` / `disabled` / `failed` / `skipped_budget` / `ok`) telling you what the browser fallback actually did |
| `kb_web` | Keyword search across Crossref / OpenAlex / arXiv: matching papers with DOI, abstract and an OA PDF link (find, do not download) |

The MCP server exposes the same set minus `kb_queue` and `kb_scope`, plus the diagnostic `kb_mcp_status` (14 tools).

---

## Performance at a glance

Measured on Windows, CPU inference, a 248-document / 20,760-chunk library:

| | |
|---|---|
| `quick` query, warm | **0.33–0.38 s** |
| `deep` query, warm | **1.4–1.9 s** |
| Re-ingest unchanged folder | **2.17 s** (about 40× faster) |
| First model download | **107.7 s / 1.15 GiB** (mirror) |

The full table, tool parameters, retrieval math and environment variables are in the technical
appendix:
[docs/TECHNICAL.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/TECHNICAL.md).

---

## Documentation

| Document | Contents |
|---|---|
| [INSTALL.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/INSTALL.md) | Install guide, DSH-only machines, models, mirrors, copy-paste prompt |
| [ARCHITECTURE.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/ARCHITECTURE.md) | One-page architecture, code map, four flows, data model |
| [TECHNICAL.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/TECHNICAL.md) | Technical appendix: versions, commands, parameters, env vars, performance, limits |
| [OUTPUT-FORMAT.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/OUTPUT-FORMAT.md) | Output and citation conventions |
| [CODEX.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/CODEX.md) / [AGENTS.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/docs/AGENTS.md) | Codex / Claude Code / plain-MCP |
| [CHANGELOG.md](https://github.com/Breeze136/dsh-kb-rag/blob/main/CHANGELOG.md) | Release history |
| [SECURITY.md](SECURITY.md) | Execution model and boundaries |

---

## Keywords

local literature RAG, private RAG, offline RAG, chat with PDFs, Zotero AI search, PDF knowledge base,
paper question answering, citation-grounded answers, page-level citations, DOI citations, literature
review tool, research assistant, MCP server for papers, DeepSeek Harness plugin, Codex MCP, Claude
Code MCP, local embeddings, bge-small, bge-reranker, SQLite vector search, figure
extraction, citation verification, academic research tool.

## License

MIT. The `BAAI/bge-*` models are downloaded at runtime and remain under their own licences.
