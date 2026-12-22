<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/cover-en-dark.png">
    <img src="docs/assets/brand/cover-en-light.png" width="880"
         alt="kb-rag: local literature RAG with passage-level provenance">
  </picture>
</p>

# kb-rag: local literature RAG — section, page and DOI citations, original figures when available

[![npm version](https://img.shields.io/npm/v/dsh-kb-rag)](https://www.npmjs.com/package/dsh-kb-rag)
[![npm downloads](https://img.shields.io/npm/dm/dsh-kb-rag)](https://www.npmjs.com/package/dsh-kb-rag)
[![GitHub release](https://img.shields.io/github/v/release/Breeze136/dsh-kb-rag)](https://github.com/Breeze136/dsh-kb-rag/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**English** | [Chinese](./README_CN.md)

kb-rag is a local, offline-first literature retrieval-augmented generation (RAG) system.

It converts a PDF collection or a Zotero library into a private, searchable knowledge base for
**DSH** and any **MCP** host. Every answer reports the source publication, journal, year, DOI,
section and PDF page, together with the source sentence and its surrounding context. When the
source has figures, the answer includes the original images (use `kb_figures` to
retrieve all figures for a document).

Everything runs on your machine: documents are not uploaded, retrieval does not call a model API,
and no copy of the library is stored remotely. The initial model download is
approximately **1.15 GiB**; subsequent retrieval and ingestion operate offline.

---

## Demonstration

Below are three typical workflows. The sample corpus is graphene literature; the values shown in
the interface are illustrative.

<p align="center">
  <img src="docs/assets/promo/motion/quick-deep-en.svg" width="1000"
       alt="Animated demo: the same question answered by quick search in one sentence and by deep search with reranking, the citation chain and related papers.">
</p>
<p align="center"><sub><b>Figure 1.</b> Two depths for one query. <code>quick</code> returns a one-sentence answer; <code>deep</code> adds reranking, the citation chain and related papers; the two can alternate, with each round's result determining the next question and search terms (the answers and values shown are illustrative; timings measured locally with CPU, warm models and a library of 248 papers / 20,760 chunks).</sub></p>

<p align="center">
  <img src="docs/assets/promo/motion/evidence-quote-en.svg" width="1000"
       alt="Animated demo: the number in the answer and its source sentence, context, section and page.">
</p>
<p align="center"><sub><b>Figure 2.</b> Provenance of a numerical answer. The reported value can be traced to the source sentence, together with its surrounding context, section, page and DOI.</sub></p>

<p align="center">
  <img src="docs/assets/promo/motion/gap-fill-en.svg" width="1000"
       alt="Animated demo: a library miss leads to a web search, a download and ingest, then a successful search and answer.">
</p>
<p align="center"><sub><b>Figure 3.</b> Library expansion. Documents absent from the library are found in public bibliographic sources, retrieved and ingested, and then take part in retrieval.</sub></p>

---

## Why kb-rag

While drafting a review you remember a specific number from a paper, but not which paper, which page, or whether the authors measured it or inferred it. When the sentence enters the manuscript, should the qualifier be “about”, “up to” or “on average”? These boundaries are where general-purpose models turn vague.

General-purpose models have not indexed your library and do not retain it across sessions; cloud PDF assistants send your documents to a remote service. In kb-rag the library stays on your machine, retrieval calls no model API, and citations, pages, DOIs and figures come from the source documents. The model writes the prose.

---

## Capabilities

kb-rag has a three-step workflow. Each step works on its own, and they chain together:

| Workflow | What you do | What you get |
|---|---|---|
| **01 Build a local library** | Import a PDF folder or Zotero attachments; update incrementally | A searchable index on your machine |
| **02 Check the evidence in the source** | Compare values, units, conditions and qualifiers across papers | Source sentences and a comparison table of studies |
| **03 Put the evidence into the draft** | Fill gaps, organise the literature, link claims to evidence with `kb-paper` where needed | Evidence cards, an outline and auditable section drafts |

It also does a few other things:

- **Library-wide retrieval**: a single query searches the whole index, not just one document.
- **Claim verification**: every answer keeps the source sentence it is based on; a separate check returns one of four verdicts: matched, author claim, mismatch or not found.
- **Figure retrieval**: when the source document contains figures, the answer includes the original images and their captions.
- **Library expansion**: papers missing from the library can be found in public sources, downloaded, ingested and used in later queries.
- **Local storage**: the library is a local folder on your machine (a SQLite index plus figure files); you can copy, back it up or delete it.

---

## System overview

<p align="center">
  <img src="docs/assets/promo/github/pipeline-en.svg" width="1000"
       alt="kb-rag pipeline: PDFs and Zotero are indexed locally, hybrid retrieval pulls evidence, the model answers from it, and delivery goes to DSH, MCP or a self-contained HTML page.">
</p>
<p align="center"><sub><b>Figure 4.</b> Indexing and retrieval pipeline. Documents are parsed and embedded locally; retrieval combines lexical and dense representations; answers are generated from the retrieved passages.</sub></p>

Indexing runs once; queries are then answered locally. Retrieval combines lexical and dense representations, a reranking stage orders the candidate passages, and the language model writes the answer from those passages.

The cost of `deep` sits in local reranking and grows with the number of reranked candidates; the
timings above come from one fixed library size measured on this machine and should not be
extrapolated to a larger library.

---

## What it does automatically

Just say what you want, for example: “fill in the literature for this direction, check the numbers,
and write it into the proposal.” In DSH, Codex or Claude Code, the model takes it from there: it
checks the library, finds and ingests the missing papers, verifies the numbers, and drafts. It
chooses the `kb_*` tools itself.

| It does automatically | Tools used | What happens when it is stuck |
|---|---|---|
| Decide whether the library has it | `kb_search` / `kb_rag` | says “not in the library” and moves on |
| Find candidates outside | `kb_web` | metadata only; a failed source is named |
| Fetch the full text | `kb_fetch` | paywall, no OA copy or bot protection → reason reported, step skipped |
| Ingest | `kb_ingest` | parse failures are recorded as `error`, empty shells as `rejected`; an ingest above the threshold (25 files by default, 1 on first ingest) moves to the background with a `job_id` |
| Search again | `kb_search` / `kb_rag` | still nothing → “not in the library”, no answer borrowed from neighbouring papers |
| Verify numbers | `kb_verify` | `author_claim` is re-worded, `mismatch` lists both values |
| Draft | `kb_rag` (`answer`) / `kb-paper` | claims with too little evidence are left in the draft, marked “to be filled” |

> `kb-paper` is a session skill installed with the plugin, not a `kb_*` tool.

---

## Evidence verification

<p align="center">
  <img src="docs/assets/promo/github/verify-en.svg" width="1000"
       alt="One claim checked against four verdicts: matched, author claim, mismatch or not found; below it, the source sentence and where it is.">
</p>
<p align="center"><sub><b>Figure 5.</b> Evidence verification. A claim is assigned one of four verdicts, together with the source sentence it is based on.</sub></p>

Give a claim to `kb_verify` and it returns one of four verdicts: matched, author claim, mismatch or not found, plus the source sentence the verdict is based on. Run it before a value goes into a manuscript, grant application or presentation.

Here are three examples:

| Claim given to `kb_verify` | Verdict | What the verdict says |
|---|---|---|
| Graphene film size `up to 10 µm` | `matched` | the number matches; qualifiers are not judged |
| Graphene film size `averaged 10 µm` | `matched` | the source gives no average |
| Graphene film size `up to 11 µm` | `mismatch` | the value disagrees |

`matched` only means the number was found; it does not establish that the whole sentence holds — the
verdict does not judge qualifiers, conditions or context. Before a value goes into a manuscript,
check the page, the section and the qualifiers in the PDF itself.

<sub>Illustrative · placeholder data (`Author A; Author B · Carbon · 2024 · 10.5555/12345678`).</sub>

---

## Library organisation

<p align="center">
  <img src="docs/assets/promo/motion/library-tree-en.svg" width="1000"
       alt="Animated demo: unfiled papers fly into four domain folders while index.csv and a searchable catalog page appear on the right.">
</p>
<p align="center"><sub><b>Figure 6.</b> Library organisation. Documents are assigned to field-specific directories; a CSV index and a searchable catalogue are generated.</sub></p>

A single command organises the collection into field-specific directories and generates a
CSV index and a searchable catalogue.

---

## How to ask for better answers

When you ask, mention these three things:

1. **What you need**: a method query, a survey of an unfamiliar field, a proposal, or preparation for a group meeting.
2. **Scope**: the whole library, one folder or a single paper; and whether to go outside the library when it falls short. If you already know the library lacks the information, say so.
3. **Criterion**: what makes an answer acceptable, for example “only `matched` numbers”, “page numbers required”, “include the source sentence and its context”, “compare across papers”.

In tool terms, one folder or one paper maps to `filters.path_prefix` / `filters.doc_id` on
`kb_search` and `kb_rag`; search results now expose `doc_id` and `seq` so a follow-up can stay
inside those key papers.

> You do not have to name `kb_search` or `kb_verify`: with the skill installed, the model picks the
> right tool for the task; naming them just saves a step.

---

## Use cases

kb-rag is built for common research tasks: finding a passage, a value or a figure in a large collection, and checking where it came from.

| Task | You can ask | You get |
|---|---|---|
| Literature review | “Which studies in the library compare pre-treatments for graphene CVD on copper?” | Relevant passages and reported disagreements, to decide what to read in full. |
| Manuscript preparation | “Trace each of the three numbers in this paragraph and say whether the paper measured or inferred it.” | Every number with a verdict, section, page and DOI. |
| Figure reuse | “Provide the original Fig. 2 from this paper, with its caption.” | The original image and caption, ready to reuse. |
| Peer-review response | “Find three passages that support or contradict this claim.” | Citations with page numbers and source sentences. |

Four tasks that take a bit longer:

- **Library expansion (fetch first, then answer):** first try `kb_search` / `kb_rag`; if the library has nothing, say “not in the library”, then use `kb_web` for candidates, `kb_fetch` for the full text and `kb_ingest` to add them, and search again. Use `kb_library` afterwards if you want the new papers filed.
- **Plan and parameters (turn conditions into a table you can schedule experiments from):** use `kb_rag(depth="deep", template="compare")` for the comparison and `kb_verify` to check each number. Put a value in “recommended starting point” only if it is `matched` and its qualifiers and conditions have been checked; list `author_claim` separately as reference. If values conflict, list them side by side instead of averaging them; mark conditions the literature does not cover as “to be verified”.
- **Proposal (a defensible plan when time is short):** start with a cited outline of the current state (the `review` template), then add a technical route, a key-parameter table and a gap list. Mark preliminary results and cross-system extrapolations “to be verified”; do not cite papers that are not in the library.
- **Group meeting (rehearse the likely questions in half an hour):** use `review` for the main line, `kb_verify` to check the numbers you will report, and `dispute` to find disagreements; then write down three likely questions and the gaps you cannot answer.

---

## Comparison

| Criterion | General-purpose chat | Cloud PDF assistant | kb-rag |
|---|---|---|---|
| Library-wide retrieval | no | per upload | yes, single local index |
| Citation with page and DOI | absent or fabricated | partial | derived from the parsed PDF |
| Evidence vs. author claim | no | no | verdict plus the source sentence |
| Original figures in response | no | partial | read from local storage |
| Documents remain local | — | no | **yes** |

---

## Writing pipeline

The `kb-paper` skill, installed with kb-rag at `<DSH_HOME>/skills/kb-paper/`, covers the stages below:

| Stage | Output |
|---|---|
| Evidence | Claim-level evidence cards, each with a verification verdict |
| Argument | A claim map and a section-by-section outline |
| Draft | Section drafts restricted to claims present in the map |
| Audit | Reference, statistic, review and consistency checks |
| Delivery | A Word manuscript with Zotero fields |

The pipeline and its gates are documented in [docs/PAPER.md](docs/PAPER.md). Its Python
dependencies (`PyYAML` for the gates, `python-docx` for Word delivery) are installed with
`--with-paper`:

```bash
npx dsh-kb-rag install --agent codex --with-paper
```

The default installation omits these dependencies; retrieval and Q&A are unaffected.

---

## Requirements

There is no hard floor: anything that can run Python can run kb-rag; the difference is speed. The table gives practical guidance.

| Item | Minimum / practical | Comfortable |
|---|---|---|
| OS | Windows 10/11 x64 | — |
| Host | DSH desktop 0.2.1+ (0.3.0-rc.2 tested); the MCP or CLI route only needs Python | — |
| CPU | a recent 4-core CPU | — |
| RAM | 8 GB (the installer warns below 8 GB but continues) | 16 GB |
| Disk | about 5 GB free (models ~1.2 GB; CPU dependencies ~2–3 GB; CUDA torch adds 2–3 GB; the index grows with the library, ~90 MB per 20k chunks) | extra for your library |
| GPU | not required | CUDA with 4 GB+ VRAM (8 GB is nicer) |

- Python 3.10+; Node 18+ is only needed for the installer, not the engine. DSH is not needed for the MCP or CLI route.
- `quick` only needs the embedding model (~95 MB); `deep` loads the reranker (~1.1 GB).
- The first install needs the network; once the models are downloaded, retrieval works offline.

---

## Installation

**DSH desktop.** Install the `dsh-kb-rag@1.7.2` plugin, restart DSH, and open a new conversation.
Run `/kb setup` and keep DSH open. The background job installs the dependencies and both models,
then checks PDF ingestion, hybrid search and reranking in a temporary library. Once it passes,
import your first PDF in the same session. See [Quickstart](QUICKSTART.md) for the Windows
accelerated-install bundle (models and 71 wheels are bundled; PyMuPDF and its exclusive dependencies
are downloaded on first install) and
[Installation](docs/INSTALL.md) for full installation, upgrade and troubleshooting steps.

**Where data lives (1.7.2+).** One shared data root per machine: the library is at
`<data_root>/kb` and models at `<data_root>/models/huggingface/hub`. On Windows the recommended
default is `<free non-system fixed drive>:\kb-rag-data` (largest remaining space, at least 2 GiB),
else `%LOCALAPPDATA%\kb-rag\data`; POSIX uses `~/kb-rag-data`. The pointer is
`%LOCALAPPDATA%\kb-rag\config.json` (`${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json` on POSIX),
shared by DSH, MCP and CLI. Inspect it with `python kb_engine.py root show '{}'` or `/kb status` in DSH.
Existing workspace `.kb` / `~/.kb-rag` libraries are **not scanned or merged**; point back explicitly
with `KB_RAG_ROOT`, a config `kb_root`, or a per-call `kb_root`. Explicit `HF_HUB_CACHE` /
`HUGGINGFACE_HUB_CACHE` / `HF_HOME` still override the configured model cache.
Read [Upgrading to 1.7.2](docs/UPGRADE-1.7.2.md) before upgrading: old libraries and model caches are not adopted automatically.

**Codex / Claude Code.**

```bash
npx dsh-kb-rag install --agent codex        # or claude-code
```

**Automated installation.** Give the prompt in [docs/INSTALL-PROMPT.md](docs/INSTALL-PROMPT.md) to your host; it runs the steps and tells you what it skipped. Existing 1.6.8 libraries do not require
re-ingestion (the upgrade is schema-additive); figures are not extracted during the upgrade — use
`kb_figures({all: true})` or re-run `kb_ingest` on the same path to backfill them; see
[docs/UPGRADE-1.7.0.md](docs/UPGRADE-1.7.0.md) §5.

---

## Usage

Day to day, just describe the task. When you want to try something new and do not know where to start, state the project background and current progress, then say what you need:

> [I am working on <topic>; the project covers …, and my approach is …. I want to try a new
> method and have no leads: tell me which conditions are reliable, with the specific experimental
> parameters and relevant figures; I will check the source paper myself before finalising the parameters.]

- **Record current progress**: put non-confidential experimental progress in a Markdown file you
  create in the workspace (any name, e.g. `PROGRESS.md`), and point the model to that file when
  you want it to pick up the latest progress.
- **Commands**: `/kb setup` installs dependencies and verifies both models, and `/kb status` shows the status;
  `/kb on`, `/kb off`, `/kb policy`, `/kb format`, `/kb scope`, `/kb strict`, `/kb thorough` and
  `/kb save` are rarely needed day to day.
- **Local call log (opt-in)**: with `KB_CALL_LOG=1`, the engine appends one compact CSV row per
  top-level command (~25 B: completion time, origin, command, status, duration) under the user's
  local log directory. Off by default; no queries, arguments or document content are stored.
  Paths, size caps and privacy rules: [docs/TECHNICAL.md](docs/TECHNICAL.md) §9.7.

---

## Technical appendix

Tool surface, test suite, performance measurements, library schema, limitations, output conventions
and search terms are documented in [docs/APPENDIX.md](docs/APPENDIX.md). Installation, architecture
and troubleshooting: [docs/INSTALL.md](docs/INSTALL.md) ·
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

Measured setup: Windows 10/11 x64, DSH desktop 0.2.1+ (0.3.0-rc.2 tested), CPU inference (GPU optional); 248 papers / 20,760 chunks, quick 0.33–0.38 s, deep 1.4–1.9 s. Keyword matching is in memory and needs extension beyond a few hundred thousand chunks (see [docs/TECHNICAL.md](docs/TECHNICAL.md) §14).

---

## Contact and licence

Bug reports and feature requests: [GitHub Issues](https://github.com/Breeze136/dsh-kb-rag/issues).
Security: see [SECURITY.md](SECURITY.md).

[MIT](LICENSE). The `BAAI/bge-*` models are downloaded at runtime and remain subject to their
respective licences.
