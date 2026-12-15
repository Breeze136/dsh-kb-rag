# Troubleshooting

> **当前版本 1.7.0。** npm 上此前只发过 1.6.8；1.7.0 是下一个发布版，把 1.6.8 之后的四批活（证据层 / 插图与引用块 /
> 实时进度 / 安装整理；内部叫过 1.7.0 / 1.8.0 / 1.8.1 / 1.9.0，都没单独发过）一次发全。所以下文凡是「装这个版本」
> 现在都指 **1.7.0**；明确写着年代的段落保留原样（它们描述的是当时的现象）。
> 完整安装与自举流程见 [INSTALL.md](INSTALL.md)。

Start with the installed version. Most reports come from an old profile entry, not from the
engine.

## Check what is installed

DSH desktop, Windows PowerShell:

```powershell
(Get-Content "$env:USERPROFILE\.dsh\profiles\desktop\node_modules\dsh-kb-rag\package.json" -Raw |
  ConvertFrom-Json).version
```

It should print `1.7.0`. If the path is missing, the plugin is not installed in that profile.
On macOS or Linux, replace `$env:USERPROFILE` with `$HOME`.

Also check that a new conversation exposes the tools. They are injected when a session is
created, so an old conversation will never show them.

## The panel says `dsh-kb-rag@1.6.7 ... incompatible`

The panel checks the **installed** manifest. An existing 1.6.7 has the old peer range
`@deepseek-ai/dsh-tools ^0.1.0-rc.6`, so the check fails before any newer release is
installed. The error keeps quoting the installed version even though the card shows 1.7.0.
The same mechanism bites an in-place upgrade from any older build: the panel reads what is
installed, not what you are about to install.

Fix:

1. Quit DSH.
2. Reopen it, go to **Settings → Plugins**.
3. Uninstall `dsh-kb-rag`.
4. Restart DSH, then install `kb-rag` again.

If the panel still quotes 1.6.7, clear its HTTP cache:

```powershell
$d = "$env:APPDATA\@deepseek-ai\dsh-desktop"
Remove-Item -Recurse -Force "$d\Cache","$d\Code Cache","$d\GPUCache","$d\Network" -ErrorAction SilentlyContinue
```

## `Cannot find package ...\dsh-kb-rag\index.js`

The plugin was installed from the GitHub repository root, not from npm. The repository root
is a manifest shim; the entry point lives in `npm-package/lib/index.js`.

Fix: uninstall that entry, then install `dsh-kb-rag@1.7.0` from npm in the plugin panel. Do
not choose the `github:` source for normal use.

## The panel shows `.hotload\...\package.json` missing

That is stale metadata from an earlier local preview. It does not block a normal install by
itself.

Fix: uninstall the plugin, restart DSH, install 1.7.0 again. If the message survives, clear
the cache as in the 1.6.7 section.

## Install succeeds but there are no `kb_*` tools

Check, in order:

1. The installed version is 1.7.0 (command above).
2. DSH was restarted after installing.
3. The conversation is new. Tools are injected at session creation.
4. The desktop profile lists the bundle. In
   `~/.dsh/profiles/desktop/package.json`, `dsh.profile.bundles` should contain
   `dsh-kb-rag`.

If all four hold, open a new conversation and call `kb_stats`. A response with document
counts means the plugin is loaded.

## `/kb` does not appear in a brand-new session

The command list can lag until the session's first turn completes. Send one message, then
type `/kb`. The `kb_*` tools work without the command, and `kb_scope` exposes the same
scope, depth, strict and diligence settings.

## `desktop` profile is managed exclusively by the Electron application

That is expected. The desktop profile cannot be changed with `dsh plugin`; use
**Settings → Plugins**. The CLI route is for the web profile only, which is not a supported
install target.

## Model download stalls (the most common install blocker)

The first search pulls `BAAI/bge-small-zh-v1.5` and `BAAI/bge-reranker-base`, about
1.2 GB. If it hangs or fails partway, you can let the plugin retry, or pre-download to a
directory you choose. The commands and `HF_HOME` setup are in [INSTALL.md](INSTALL.md); the
older walkthrough for existing users is in
[MIGRATION-1.6.8.md](MIGRATION-1.6.8.md#模型预下载可选).

For a blocked network, set `HF_ENDPOINT=https://hf-mirror.com` and
`KB_HF_MIRROR_FIRST=1`, restart DSH, and retry. A partial download resumes on the next run.
`kb_stats` shows which of the two models is still missing.

## Python dependencies

If a tool reports missing Python packages, run the command printed in the error, or set
`KB_AUTO_PIP=1` so startup installs the pinned dependencies.

On a machine with no system Python at all — only the DSH desktop app — do not install Python
yourself. The installer takes the interpreter bundled with DSH, builds a venv at
`<DSH_HOME>/kb-rag/venv`, installs the dependencies there and records the path in
`<DSH_HOME>/kb-rag/python.txt`; the plugin resolves `KB_PYTHON` first, then that file, then
the venv, then PATH. Re-running the installer repairs a half-built venv. Step by step:
[INSTALL.md](INSTALL.md).

To check which interpreter the engine is actually using, `kb_stats` reports it, and setting
`KB_PYTHON` to an absolute path overrides everything else.

## References say `期刊未记录` / citations show only author-year

`journal` is filled at ingest from the PDF itself, in this order: XMP `prism:publicationName`,
a `/Subject` of the form `<Journal>, doi:…`, or a first-page citation line such as
`<Journal> 12, 345 (2024). DOI 10.…`. Libraries built before engine 3.7.1, and PDFs that carry
none of those clues, stay `NULL` — the reference block then prints `期刊未记录` and `cite`
degrades to `author · year`.

Backfill them from Crossref (only empty fields are written; Zotero values are never overwritten):

```bash
echo '{"kb_root":".kb"}' | python kb_engine.py meta_fix      # only rows whose journal is NULL
python tools/kb_fix_meta.py 10.5555/12345678                 # same command, one DOI at a time
```

Offline (`KB_WEB_OFFLINE=1`) or a failed lookup records `skipped` per row instead of failing.
`dry_run: true` shows what would change without writing.

## A book shows `期刊未记录` / `年份未记录`

Books have no journal name, and their year lives on the copyright page rather than page 1 —
so a book used to look like a paper with all metadata lost. Engine 3.7.2 classifies documents
as `book` / `book_chapter` and stores a `publisher`; the journal slot then renders the publisher
(`*Springer* · **2016** · Seidel`) instead of `期刊未记录`.

Detection is conservative and offline: a Z-Library/LibGen filename, an ISBN on the copyright
page, or a page span ≥ 120 with neither journal nor DOI. If the PDFs are gone (moved or
deleted) but the chunks are still in the library, classify from the stored text:

```bash
echo '{"kb_root":".kb","dry_run":true}' | python kb_engine.py classify   # preview
echo '{"kb_root":".kb"}' | python kb_engine.py classify                  # apply
```

Re-running `kb_ingest(metadata_only=true)` also fills it when the PDFs are still there.

## `kb_stats` hangs, or an ingest lands in a different library

Two related multi-workspace defects, both fixed in 1.7.0 / engine 3.7.2.

**It hangs behind a long command.** Every request to the resident engine is serialized.
`kb_ingest` / `kb_figures` / `kb_queue run` may hold that queue for up to 30 minutes, so a
`kb_stats` issued meanwhile sits in the queue and the UI just shows a spinner. Now `kb_stats`
and `kb_state` bypass the queue: when the engine is busy they run as a one-shot subprocess
(`python kb_engine.py stats '{"kb_root":"…"}'`, argv JSON — the request no longer has to
travel over a stdin pipe).

**It reports another library.** The engine root used to be a single global daemon whose
identity was the *session* cwd, and switching a root terminated the previous daemon (+ any
in-flight ingest). A subagent created in the repo and a session created in a parent
workspace therefore read and wrote **different** `.kb` files — the classic symptom is
`kb_ingest` reporting "added 2" while `kb_stats` still shows the old count. Now daemons
are keyed per workspace root (up to 3 idle ones are cached, LRU; a daemon that is running
work is never reaped), nothing is killed on a root switch, and `kb_stats` prints both
`数据库:` and `库根:` so the library in use is visible at a glance.

If you ever see two different counts, compare `库根:` across the two calls — that line is
the authoritative answer to "which library did this go into".

## Before opening an issue

Include:

- DSH version (`dsh --version`, or About in the desktop app).
- Plugin version (command at the top).
- Operating system.
- The exact error text, not a paraphrase.
- The output of `kb_stats`, if the plugin loads at all.
- The `dependencies` and `dsh.profile.bundles` sections of the profile `package.json`.
  Remove local paths and account names before posting.

Do not paste `.npmrc`, tokens or full home-directory listings.
