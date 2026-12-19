# Upgrading from 1.6.8 to 1.7.1

> **This is the only upgrade guide for 1.7.1.** npm published 1.6.8 and then nothing until 1.7.1: the
> work in between was developed as four internal batches — `1.7.0` (evidence layer), `1.8.0` (real
> figures + citation blocks), `1.8.1` (live ingest progress) and `1.9.0` (installation and
> consolidation) — and **none of them was ever released on its own**. Everything below therefore
> arrives in one step. The 1.7.1 release includes the 1.7.0 feature baseline (kb_library, packaged skills, browser_channel,
> kb-paper optional deps and the pre-release review fixes) and the 1.7.1 fixes described in §7.
> `UPGRADE-1.8.0.md` is kept only as a redirect stub.
> Install commands live in [INSTALL.md](INSTALL.md).

## Versions in this release

| Item | Value | Was (1.6.8) |
|---|---|---|
| npm package / DSH plugin | **1.7.1** | 1.6.8 |
| Engine `VERSION` | **3.7.6** | 3.5.0 |
| Library schema (`user_version`) | **6** | 4 |
| `PARSER_REV` | **5** | 5 |
| Tools | **15** (DSH) / **14** (MCP) | 10 |

## 1. One migration, and it is additive — schema v4 → v6

`SCHEMA_VERSION` 4 → 6 is purely additive: v5 adds the `figures` table, v6 is a later additive
step. The first time 1.7.1 opens an existing `.kb`, `_migrate()` applies both in order. Chunking,
vectors and metadata are untouched, and `kb_stats` does **not** report the library as stale —
there is nothing to re-ingest.

The evidence layer inside this release adds **no columns at all**: `quote` / `context` / `flags` /
`paragraph` / `neighbors` / `locator` are computed from the chunk text at retrieval time.

Rolling back is safe too: a 1.6.8 engine simply ignores the extra table and keeps working — it just
never shows figures.

## 2. Evidence blocks are longer

The evidence fields are additive: `snippet` is still there (the HTML answer page, cards and old
caches read it). Measured on the same three-document fixture and the same queries:

| Mode | Bytes per evidence item |
|---|---|
| `quick` (default) | 718–900 characters, of which `snippet` 229–301, `quote` 94–179, `context` 286–302 |
| `detail=true` / `depth=deep` | 1 004–2 155 characters, of which `paragraph` 286–943, `neighbors` 109–168 |

If you pay for tokens by the character, turn the new fields down rather than tolerating them:
`snippet=100` (the floor), `quote=false`, `context=0`.

## 3. Query cache moved into the process (behaviour change)

The default for the query response cache changed from "write ~10 KB to the `cache` table and
commit" to an in-process LRU (`cache="memory"`, 256 entries, zero disk writes). Measured with
8 concurrent sessions on a 318-document / 23 680-chunk library:

| Setting | Throughput | p95 |
|---|---|---|
| `memory` (new default) | 9.68 QPS | 0.99 s |
| `disk` (old default, `cache=true`) | 2.45 QPS | 7.58 s |

The regression came entirely from the SQLite write lock, not from retrieval — a single-session
repeat query is still 0 ms from memory. Pass `cache="disk"` (or the legacy `cache=true`) if you
need answers to survive a restart or be shared between processes. `kb_stats` now reports
`query_cache` with `hit / miss / put / evict / disk_rows`.

## 4. Answer format v3 — citation blocks and a reference list

Every `kb_search` / `kb_rag` response now carries `reference_block`: one entry per evidence item,
numbered from 1 in evidence order, with title, journal, year, authors, DOI and the surrounding
sentences (numbers bolded). The three renderers print it verbatim at the end of the tool result, so
the model does not have to rebuild it.

This costs characters. Measured on a 483-document library with `top_k=3`:

| Depth | `reference_block` | Lines | Tool result (total) | Share |
|---|---|---|---|---|
| `quick` | 1 611 chars | 13 | 11 249 chars | 14% |
| `deep` | 1 760 chars | 13 | 21 713 chars | 8% |

Also new in the same response: `source_note` (the final "以上内容全部由 kb-rag 查询…" line, now with
counts) and `stats` / `timing` (`scanned`, `pool`, `reranked`, `load_ms`, `recall_ms`, `rerank_ms`,
`total_ms`). Nothing is written to the library.

## 5. Real figures — extracted lazily, not on upgrade

Nothing is extracted while you upgrade. Figures appear when one of these happens:

- a PDF is **added or updated** by `kb_ingest` (`KB_FIGURES_INGEST=0` turns this off);
- an existing PDF is re-ingested from the **same path** — the `skipped` branch backfills figures for
  documents that have none (one `COUNT` for documents that already do), and re-ingesting the same
  content from a **different path** backfills through the `duplicate` branch onto the original `doc_id`;
- you call `kb_figures({all: true})`, or `kb_figures({doc: "12,210"})` / `{path: "<dir>"}` for a slice.

Measured on a synthetic two-page fixture (one raster figure, one vector figure, both captioned):
`extract_figures()` produced **2 rows in 333 ms** for that document. The per-document budget is
`KB_FIG_BUDGET_S` (90 s) and the per-document cap is `KB_FIG_PER_DOC` (60); a document that hits
either records `truncated` and keeps whatever it already extracted.

Knobs (all optional):

| Variable | Default | Meaning |
|---|---|---|
| `KB_FIGURES_INGEST` | `1` | extract during ingest |
| `KB_FIG_DPI` | `150` | crop render resolution |
| `KB_FIG_MAX_PX` | `1400` | long-edge cap before LANCZOS downscale |
| `KB_FIG_PNG_MAX` | `260000` | PNG larger than this becomes JPEG |
| `KB_FIG_JPEG_Q` | `86` | JPEG quality |
| `KB_FIG_PER_PAGE` | `4` | figures kept per page |
| `KB_FIG_PER_DOC` | `60` | figures kept per document |
| `KB_FIG_BUDGET_S` | `90` | extraction budget per document |
| `KB_FIG_LIMIT` | `2` | figures attached to one evidence item |
| `KB_FIG_CAPTION_GAP` | `26` | caption distance threshold (pt) |

Figures are stored under `<kb>/figures/<doc_id>/pNNN-fN.png` and referenced by **relative** path, so
moving or syncing the `.kb` directory keeps them valid.

## 6. Live ingest progress

`kb_ingest` / `kb_zotero` cards subscribe to the session job that the host now starts for **every**
real ingest, not only the async path. The engine writes the host-supplied `live_progress_path` in both
the synchronous and the forked path, and the card draws a determinate bar:

```
[██████░░░░] 37% · 45/120 篇 · 3.4 篇/分 · 剩 22m · 当前：xxx.pdf
```

Requirements and degradation:

- the agent preset must provide the `jobs` service; without it the card falls back to a timer and
  never fabricates a percentage, and the ingest itself is unaffected;
- `metadata_only` / `dry_run` do not start a job (they finish in milliseconds);
- async ingests still return `progress_job`, and the card that carries it shows terminal totals once
  `<kb>/.kb-jobs/<id>.result.json` appears.

No configuration is needed; there is no new environment variable.

## What else is new

- **`kb_verify`** — one of the fifteen DSH tools. Feed it claims (up to 10 per call); each comes back as
  `matched` / `author_claim` / `mismatch` / `not_found` with the sentence that decided it, its
  context, flags and a one-line locator. Use it before writing any number into a report.
- **`kb_figures`** — fetch or backfill a document's figures; each item carries a
  ready `md` line to paste into the reply.
- **`conflicts`** — same unit, different sources, numbers that cannot substitute for each
  other. It is a hint, not a verdict; read the cited sentences before concluding.
- **`format`** on the MCP side — `auto | markdown | terminal | json`. Codex and other TUI hosts
  get box-drawn cards (`KB_MCP_WIDTH`, 40–200) instead of raw markdown.
- **`kb_library`** — organise the whole library into `<target>/<field>/<subfield>/Author Year - Title.pdf`,
  plus a searchable `catalog.html`, an Excel-friendly `index.csv` and a `README.md`. `plan` / `stats`
  are read-only; classification is offline and deterministic.
- **The download queue and scope tools** — `kb_queue` (add returns immediately, run drains a batch,
  status shows counts; DSH only) and `kb_scope` (session scope/strict/diligence; DSH only). MCP keeps
  the same business tools minus those two and adds `kb_mcp_status`.
- **15 skill entries ship in the package** — 14 single files plus the `kb-paper/` directory; the
  installer writes them to `<DSH_HOME>/skills`; a file you edited locally is kept unless you force it
  (`-ForceSkills` / `FORCE_SKILLS=1`).
- **`browser_channel`** — `kb_fetch` now reports what the browser fallback actually did
  (`not_started` / `disabled` / `failed` / `skipped_budget` / `ok`), so a slow or missing browser is
  no longer collapsed into one vague error.
- **Optional kb-paper pipeline deps** — `requirements-paper.txt` (`PyYAML` + `python-docx`) is only
  installed with `-WithPaper` / `--with-paper`; failure only warns and does not change `Ok`/exit code.
- **Agent adapters** — `npx dsh-kb-rag install --agent codex | claude-code`, plus
  `node agents/print-mcp-config.mjs` for plain MCP hosts (Cherry Studio, ChatWise, LM Studio,
  Jan, Windsurf, Trae, Qoder, Cline). Eight skills travel with them.
- **Installing on a machine with no system Python** — the installer takes the interpreter bundled
  with DSH, builds a venv at `<DSH_HOME>/kb-rag/venv`, and records it in
  `<DSH_HOME>/kb-rag/python.txt`; the plugin resolves `KB_PYTHON` → that file → the venv → PATH.
- **MCP on a 2.x python** — `mcp` 2.x renamed `FastMCP` to `MCPServer`; `server.py` targets 1.x.
  The Codex installer detects the major version and vendors `mcp<2` into the plugin's own `mcp1/`
  instead of downgrading your interpreter, and `serve` picks that directory up first.
- **First-run setup on the DSH side** — model downloads and the first ingest both show progress
  in the session's job panel; a search issued before the embedder is ready degrades to
  keyword-only and returns immediately instead of hanging. `/kb setup` triggers a download.

## DSH desktop app

1. Quit DSH completely.
2. Reopen DSH, go to **Settings → Plugins**.
3. Uninstall `dsh-kb-rag` (1.6.8), restart, then install **1.7.1**.
4. Restart DSH and start a **new** conversation. Tools are injected when a conversation is
   created, so an existing conversation keeps the old tool list.

> **真机提醒（2026-11-17）**：`desktop` profile 由 Electron 应用独占管理，命令行
> `dsh plugin --profile desktop add ...` 会直接报 `profile "desktop" is managed exclusively by the
> Electron application` —— 桌面端只能在插件面板里装/升级。`web` / `dsh-tui` 这类 profile 可以用
> `dsh plugin --profile <name> add file:<本地 tgz>` 装（实测本地 tarball 1.1 s 装好，
> `dsh --profile web --help` 会打印 `[kb-rag] static tools registered (v1.7.1)` + 15 个工具）。

Installing with an explicit version matters when you drive pnpm yourself: `dsh plugin add
dsh-kb-rag@latest` can silently resolve to an older version because of pnpm's
`minimumReleaseAge` supply-chain policy. Pin the version:

```bash
dsh plugin --profile desktop add dsh-kb-rag@1.7.1
```

Then check three things: the installed
`node_modules/dsh-kb-rag/package.json` version, the `dsh.profile.bundles` entry, and that the
bundled `kb_engine.py` still matches the repository copy byte for byte.

## Codex / Claude Code

Re-run the installer with `--force`. Both hosts cache plugins by
`<market>/<plugin>/<version>`, so a same-version reinstall does **not** pick up template edits:

```bash
npx dsh-kb-rag install --agent codex --force
npx dsh-kb-rag install --agent claude-code --force
```

On Windows without Node, double-click `install-codex.cmd` (see
[CODEX.md](CODEX.md#0-零命令行一键windows)).

## Hot-patching an Electron-managed profile (verified)

`desktop` profiles refuse `dsh plugin add` (`managed exclusively by the Electron application`).
When you need the new code there **before** the npm release, swap the installed files in place.
Verified on 2026-11-17 (Windows, DSH 0.2.2-rc.1, live session, no app restart):

```bash
# 0) backup（回滚就靠它）
cp -a "$HOME/.dsh/profiles/desktop/node_modules/dsh-kb-rag"       "$HOME/.dsh/backups/kb-rag-1.6.8-desktop-$(date +%Y%m%d-%H%M%S)"

# 1) 用新包覆盖（保留目录本身，只换内容）
T=$(mktemp -d) && tar -xzf dsh-kb-rag-1.7.1.tgz -C "$T"
P="$HOME/.dsh/profiles/desktop/node_modules/dsh-kb-rag"
rm -rf "$P/lib" "$P/mcp-server" "$P/agents" "$P/scripts"
cp -a "$T/package/." "$P/"

# 2) 停掉旧引擎守护进程，下一次工具调用会用新引擎重新拉起
#    Windows：Get-CimInstance Win32_Process | ? { $_.CommandLine -like '*kb_engine.py serve*' }
#             → Stop-Process -Id <pid> -Force
```

3. **重载宿主半边**：`plugin_manager` 对该插件行 `set_plugin enabled=false` → `true`（cordis 会 dispose 并重新 apply）。
   实测重载后同一个会话的工具立刻返回新版形态（`❝ 原句` / `↳ 定位` / `↦ 相邻段`、`kb_verify` 可用）。
4. **客户端半边**（`lib/client.js`）属浏览器 bundle：刷新页面（F5）后才生效。
5. 校验：`kb_engine.py` 的 sha256 与仓库副本一致；`kb_verify` 能调通；`kb_search(detail=true)` 有 `❝ 原句`。

注意事项：

- `profiles/desktop/package.json` 里的依赖声明仍是旧版本范围（`^1.6.8`）。**下一次任何 `dsh plugin`
  操作都可能把它拉回旧版**；发版后从面板正式升级一次即可消除这个状态。
- 热更新只影响本机 profile，不改变 npm 包与仓库。
- 回滚：删掉覆盖后的目录，把备份 cp 回去，重启 DSH。

## Rolling back

1.7.1 writes schema **6**, and a 1.6.8 engine reads it fine — it ignores the extra tables. So downgrading is a plugin swap, not a data operation: uninstall 1.7.1, install 1.6.8, start a
new conversation. Nothing was written back into `chunks` or `docs`, and the figure files stay on disk
(unused) until you delete `<kb>/figures`.

## Verification after upgrading

```bash
python tests/run.py --only static       # manifests, engine twin hashes, guidance mirror
python tests/run.py --only mcp          # MCP delivery surface (needs mcp<2)
python tests/run.py --only quote        # evidence layer: sentence selection, flags, locator
```

`kb_stats` should show `schema_version: 6`, `parser_rev: 5`, `stale_docs: 0`, and a
`query_cache` block with `layer: "mem"` after the first search.

## 7. Final baseline additions (merged in 1.7.1)

Everything in this section is part of the same 1.7.1 release (the 1.7.0 feature baseline).

| Category | Change | What you need to do |
|---|---|---|
| New tool | `kb_library`: organise PDFs into `<target>/<field>/<subfield>/Author Year - Title.pdf` plus `catalog.html` / `index.csv` / `README.md` | Run `kb_library({"action":"build","target":"D:/kb-library"})`; use `plan` to preview without writing |
| `kb_fetch` response | New `browser_channel{state,reason,hint,user_action_required}` | None. The card shows the channel state and the next step on the first screen instead of pointing at a non-existent browser window |
| Queue | `kb_queue status` explains stale "human verification" entries | None; follow the hint (install Node / set `KB_BROWSER_PATH` / download manually then `kb_ingest`) |
| Skills | 15 skill entries installed into `<DSH_HOME>/skills` (14 single files + the `kb-paper/` directory, including the `00-index` router) | None after restart + new conversation; locally edited files are kept unless `-ForceSkills` / `FORCE_SKILLS=1` |
| Prompt layer | `skills-router` / `skills-present` rules | None; `/kb policy` shows what was injected |
| Optional deps | `requirements-paper.txt` (`PyYAML>=6.0` + `python-docx>=1.1`) for the kb-paper pipeline | Install with `-WithPaper` / `--with-paper` (or `install.sh --with-paper`, `npx dsh-kb-rag-install --with-paper`, `npx dsh-kb-rag install --agent <id> --with-paper`). Missing packages only warn |
| Review fixes | 2 P0 + 7 P1 fixed before publish (adapter structure count 13→14, npm README version, desensitisation, kb_library failure/prune/empty-KB handling, queue identifier normalisation, fetch deadline, MCP terminal figures, installer robustness) | None; covered by the normal upgrade |

### Rolling back

Keep the `dsh-kb-rag-1.7.1.tgz` you installed and a backup of `node_modules/dsh-kb-rag/`; roll back by
copying the backup back and restarting DSH. The 15 skill entries in `<DSH_HOME>/skills` may stay or be
deleted (they are only loaded when present). The library schema stays at v6 and a 1.6.8 engine ignores
the extra table.
