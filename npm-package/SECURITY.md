# Security

kb-rag executes code on your machine like any DSH plugin — review it before installing.
This document lists exactly what it runs and touches, so you can verify it against the source.

## Execution model

- The npm package (`dsh-kb-rag`) registers **15** model tools in the DSH host process (Node.js, ESM plugin).
- Tools talk to a resident Python engine (`kb_engine.py`, bundled in the package) over a
  stdin/stdout JSON-lines protocol. No network server is opened.
- The plugin spawns Python at exactly **five** sites, all with **fixed argv arrays**
  (no shell, no user input interpolation):

  1. `python <package>/kb_engine.py serve --kb-origin=dsh` — the engine daemon (`spawnDaemon`), started lazily on the
     first tool call; resident until the session ends and pooled per library root.
  2. `python <package>/kb_engine.py <command> <payload-json> --kb-origin=dsh` — a one-shot engine call (`runOnce`):
     short read-only commands (`stats` / `library` / `state`) take this path **only when** the resident
     daemon is busy with a long ingest, so they do not queue behind it. Same argv shape, same engine.
  3. `python <package>/kb_engine.py models_download <payload-json> --kb-origin=dsh` — model download
     (`startModelDownloadJob`): one background job per model role, with a progress JSON polled for the
     session header. Started by the installer's model-preparation step / first-use setup card, not by
     normal tool calls.
  4. `python -c "import importlib.util, json; print(json.dumps(...))"` — one-shot startup dependency probe
     (`probeMissing`; reports the complete missing-package list; nothing is executed from its output
     beyond `JSON.parse`).
  5. `python -m pip install --disable-pip-version-check <missing>` — **opt-in only** (`ensurePythonDeps`):
     runs at startup when the environment variable `KB_AUTO_PIP=1` is set and the probe found missing
     packages. Off by default; without it the plugin only logs the suggested pip command and never
     installs anything.

- argv is built as an array (`SubprocessSpawnSpec.argv`); nothing is ever concatenated into a
  `cmd`/`sh` command string. The missing-package list inserted into the pip argv comes from the
  plugin's own fixed module→package mapping, not from free-form user input.

- The MCP server's `EngineClient` launches the same engine daemon as
  `python <package>/kb_engine.py serve --kb-origin=mcp` (fixed argv; the source marker is not taken
  from user input).

- The package also ships an **explicitly-invoked installer command**, `dsh-kb-rag-install`
  (`install.mjs`, declared in `bin`). It is a thin dispatcher only: it forwards to the bundled
  `scripts/install.sh` (macOS/Linux) or `scripts/install.ps1` (Windows, translating bash-style
  flags), and those scripts do the actual work. It never runs on install — `package.json` still
  declares **no lifecycle install scripts** (`preinstall`/`postinstall` etc.); the bin executes
  only when you run it yourself via `npx --yes --package dsh-kb-rag -c "dsh-kb-rag-install ..."`
  (or the scripts directly). The scripts spawn `python` (deps + engine smoke test) and `npm`/`dsh`
  when those steps are enabled; they also write 15 skill entries under `<DSH_HOME>/skills` (14 single files plus the `kb-paper/` directory).
  Read them before running, same as any install script.

## What it reads and writes

- **Reads**: only documents you explicitly ingest — the PDF/TXT/MD/DOCX paths passed to
  `kb_ingest`, and the Zotero database + PDF attachments passed to `kb_zotero`.
- **Writes**: the knowledge-base directory (`<workspace>/.kb` by default, `kb_root` to override):
  one SQLite database and the query cache. **Only when `KB_CALL_LOG=1`**, the engine also appends a
  compact local call log under the platform user state/log directory
  (`%LOCALAPPDATA%\kb-rag\calls\v1\` on Windows, `~/Library/Logs/kb-rag/calls/v1/` on macOS,
  `${XDG_STATE_HOME:-~/.local/state}/kb-rag/calls/v1/` on Linux) or `KB_CALL_LOG_DIR`. Each record
  holds only completion time, origin (`d`/`m`/`c`), engine command, status and duration; it never
  stores query text, tool arguments, document paths/titles or error messages. Logging is off by
  default and write failures are ignored. Apart from that optional log directory, tool arguments
  are the only sources of paths.
- **Network**: on first use, the embedding/reranker models download from Hugging Face
  (`HF_ENDPOINT` is respected, e.g. `https://hf-mirror.com`). Nothing is uploaded. By default the
  JS host makes no network calls; with `KB_AUTO_PIP=1` set it additionally runs `pip install`,
  which downloads from PyPI (or `PIP_INDEX_URL` if configured). The standalone installers
  (`scripts/install.ps1` / `scripts/install.sh`) also run `pip`/`npm`/`dsh` — read them before
  running, same as any install script. `package.json` still declares no install scripts.

## Why automated scanners flag it

Registry scanners (such as dsh.so security reports) bucket every process spawn as "shell" and
every plugin/tool registration as "code-exec". A DSH plugin *is* executable code by design, and
any plugin that spawns a helper process lands in those buckets — the same buckets as official
shell tools. The five sites listed above are the complete inventory of what the scanner sees; each
one uses fixed argv and reads/writes only the paths named above.

## Residual risk

The Python engine runs with the same OS privileges as the DSH process. Ingest only documents
you trust (the same rule as opening a PDF in any viewer). Installing any DSH plugin means running
third-party code — automated scans are not a guarantee; read the source.

## Reporting

Issues: <https://github.com/Breeze136/dsh-kb-rag/issues>
