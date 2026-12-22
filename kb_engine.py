#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_engine.py — lightweight local RAG engine (v2, keyword BM25 + vector hybrid).

Design goals (from kb_system_design.md):
  - structured chunking: papers split by section (Abstract x1.5 / Methods x1.2),
    generic docs split by markdown heading or paragraph fallback;
  - incremental ingest: sha256 + size, unchanged files are skipped;
  - hybrid retrieval: in-memory BM25 (CJK-friendly) + local bge-small embeddings
    (FAISS IndexFlatIP) fused with RRF, metadata SQL pre-filter;
  - token economy: snippet-only results with exact provenance, query cache.

Protocol (DSH plugin <-> engine):
  python kb_engine.py <command>
  request JSON on stdin (UTF-8), response JSON on stdout (ensure_ascii).

Commands:
  ingest  {paths:[...], kb_root?:str, force?:bool}
  search  {query:str, top_k?:int, snippet?:int, mode?:'keyword'|'vector'|'hybrid',
           filters?:{authors?,title?,journal?,kind?,year?,section?}, kb_root?:str,
           cache?:'memory'|'disk'|'off'|bool}   # 默认 memory（进程内，不落盘）
  rag     {query:str, top_k?:int, filters?:{...}, kb_root?:str}
  stats   {kb_root?:str}
"""

import array
import contextlib
import copy
import csv
import difflib
import hashlib
import json
import math
import os
import random
import re
import shutil
import sqlite3
import sys
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

VERSION = "3.8.0"
# 来源声明里指向的仓库地址：用户点 "kb-rag" 就能跳到项目主页。
KB_REPO_URL = "https://github.com/Breeze136/dsh-kb-rag"   # 1.8.0：真实插图（figures 表 / figures 命令 / 检索结果挂图）
SUPPORTED_EXTS = {".pdf", ".txt", ".md", ".markdown", ".docx"}

# 解析器版本：**只在改动会写进库的解析逻辑时 +1**（分块、元数据/标识符抽取、引文切分）。
# 每条 docs 记录写入 indexed_with；kb_stats 报告 stale_docs —— 因为增量入库按 sha256
# 跳过未变文件，引擎的解析改进不会自动作用于老库（实测：一处抽取改动漏了 49 篇的 DOI，
# 直到一次全量重灌才暴露）。注意判定只看 rev，不看引擎 VERSION：否则每次发版都会把
# 整个库标成陈旧，提示就变成噪音。
PARSER_REV = 5
PARSER_TOKEN = "%s/rev%d" % (VERSION, PARSER_REV)
# 构建指纹：把引擎自身字节的摘要并入**响应缓存 key**。
# 为什么需要：PARSER_TOKEN 只在版本号/解析器版本变化时才变，而"同版本重构建"
# （改补丁、重跑 build_v169.py）版本号通常不动 —— 旧响应会被原样喂回（实测：
# 放宽相关性闸门后，工具侧仍返回旧的"无关"结论，必须手动 DELETE FROM cache 才生效）。
# 文件摘要让任何字节级改动自动失效，跨版本升级也一并覆盖，无需再记"发版要清缓存"。
try:
    CACHE_SALT = hashlib.sha1(Path(__file__).read_bytes()).hexdigest()[:12]
except Exception:
    CACHE_SALT = PARSER_TOKEN
# 哪些 rev 改动了**分块/向量**（而不只是元数据）。升级提示据此决定给用户哪个建议：
# `metadata_only`（秒级刷元数据）对分块类改动**无效** —— 给一个无效选项比不给更糟。
# rev 5：References 判定护栏 + 整篇不可检索兜底（会改变分块与向量）。
CHUNK_AFFECTING_REVS = {4, 5}


def _load_workspace_engine_env():
    """工作区级引擎设置：`<工作区>/.kb-rag/engine.env` 的 KEY=VALUE 合并进 os.environ。

    为什么需要：换嵌入模型、换镜像这类设置应该跟着"库/工作区"走，而不是要求用户改
    系统环境变量再重启 DSH —— 后者在桌面版里几乎不可行。守护进程的 cwd 是工作区根，
    插件、MCP、CLI 三种入口都成立。已存在的环境变量优先（显式设置 > 工作区文件 >
    内置默认），所以临时排障仍可用 `KB_EMBED_MODEL=... python kb_engine.py ...` 覆盖。

    只读一次、失败静默：配置文件坏了不能连带把引擎启动弄挂。
    """
    try:
        path = Path(os.getcwd()) / ".kb-rag" / "engine.env"
        for raw in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
    except OSError:
        pass


def _default_call_log_root():
    """User-local root for the optional call log (never inside the repository)."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / ".local" / "state"
        return root / "kb-rag" / "calls"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "kb-rag" / "calls"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "kb-rag" / "calls"


def _call_log_config_from_env():
    """Capture KB_CALL_LOG/KB_CALL_LOG_DIR before workspace engine.env runs.

    The call log is opt-in (KB_CALL_LOG=1) and accepts only a local absolute
    directory.  Workspace files must not be able to turn on activity logging or
    redirect it somewhere shared.
    """
    if os.environ.get("KB_CALL_LOG") != "1":
        return False, None
    raw = (os.environ.get("KB_CALL_LOG_DIR") or "").strip()
    if raw:
        raw = os.path.expanduser(raw)
        if not os.path.isabs(raw) or raw.startswith("\\\\") or raw.startswith("//"):
            return False, None
        root = Path(raw)
    else:
        root = _default_call_log_root()
    try:
        if not root.is_absolute():
            return False, None
        text = str(root)
        if text.startswith("\\\\") or text.startswith("//"):
            return False, None
        return True, text
    except Exception:
        return False, None


_CALL_LOG_ENABLED, _CALL_LOG_ROOT_DIR = _call_log_config_from_env()


_load_workspace_engine_env()


# B8：下载超时必须早于 huggingface_hub / sentence_transformers 的 import。
# hub 在 import 时把 HF_HUB_DOWNLOAD_TIMEOUT 固化进 constants；之后再 setdefault
# 只改环境变量，不会改已固化的常量（实测 env=600、实际仍 10s）。
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "600")


SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  title TEXT, authors TEXT, year INTEGER, journal TEXT, doi TEXT,
  doc_type TEXT, publisher TEXT,
  kind TEXT, sha256 TEXT, size INTEGER, mtime REAL,
  chunk_count INTEGER, indexed_at REAL, zotero_key TEXT, indexed_with TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
  section TEXT NOT NULL,
  weight REAL NOT NULL DEFAULT 1.0,
  seq INTEGER NOT NULL,
  text TEXT NOT NULL,
  para_start INTEGER,
  para_end INTEGER,
  page_start INTEGER,
  page_end INTEGER
);
CREATE TABLE IF NOT EXISTS vecs (
  chunk_id INTEGER PRIMARY KEY,
  vec BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
  key TEXT PRIMARY KEY,
  payload TEXT NOT NULL,
  created REAL NOT NULL
);
-- 真实插图（figures 命令 / 入库时抽取）：page 是 PDF 物理页码（1 基，与 chunks.page_start 同一套）；
-- path 存**相对库根**的路径（figures/<doc_id>/p012-f1.png），库目录整体搬家/同步后仍然可用。
CREATE TABLE IF NOT EXISTS figures (
  id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
  page INTEGER NOT NULL,
  idx INTEGER NOT NULL DEFAULT 1,
  path TEXT NOT NULL,
  w INTEGER, h INTEGER, bytes INTEGER,
  label TEXT, caption TEXT,
  created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id);
CREATE INDEX IF NOT EXISTS idx_figures_doc ON figures(doc_id, page);
"""

# 库结构（schema）版本：与引擎代码版本 VERSION 独立。
# v1: docs.zotero_key；v2: chunks.para_start/para_end（段落定位，隐式元数据）；
# v3: chunks.page_start/page_end（PDF 物理页码，证据锚点 → Zotero ?page=N 跳页）；
# v4: docs.indexed_with（入库时的解析器版本，用于检测"老数据是用旧解析器写的"）。
# v5: figures 表（真实插图索引：页码 / 相对路径 / 图注），供对话输出贴文献原图。
# v6: docs.doc_type / docs.publisher（书 vs 期刊论文：书的「期刊」槽位该写出版社）。
# PRAGMA user_version 记录库结构版本；破坏性变更需新增迁移块（见 docs/MIGRATION.md §4）。
SCHEMA_VERSION = 6

# 最近一次连接/迁移说明（cmd_stats 等据此给出迁移与健康提示；每次 connect 更新）
_LAST_CONNECT = {"created": False, "from_version": None, "to_version": None,
                 "actions": [], "backfilled_keys": 0, "logged": False}

# ---------------------------------------------------------------- sectioning

# (pattern, canonical section, weight) — first match wins.
SECTION_MAP = [
    (re.compile(r"abstract", re.I), "Abstract", 1.5),
    (re.compile(r"摘要"), "Abstract", 1.5),
    (re.compile(r"introduction|intro\b|background|related\s+work", re.I), "Introduction", 1.0),
    (re.compile(r"引言|背景|概述"), "Introduction", 1.0),
    (re.compile(r"methods?|materials?\s*(?:and|&)?\s*methods?|methodology|experiments?", re.I), "Methods", 1.2),
    (re.compile(r"方法|实验"), "Methods", 1.2),
    (re.compile(r"results?", re.I), "Results", 1.0),
    (re.compile(r"结果"), "Results", 1.0),
    (re.compile(r"discussions?", re.I), "Discussion", 1.0),
    (re.compile(r"讨论"), "Discussion", 1.0),
    (re.compile(r"conclusions?|summary", re.I), "Conclusion", 1.0),
    (re.compile(r"结论|总结|小结"), "Conclusion", 1.0),
    (re.compile(r"references|bibliography", re.I), "References", 0.0),
    (re.compile(r"参考文献"), "References", 0.0),
    (re.compile(r"acknowledg", re.I), "Acknowledgements", 0.0),
    (re.compile(r"致谢|附录|appendix", re.I), "Appendix", 0.0),
]

NUM_PREFIX = r"(?:\d+(?:\.\d+)*[\.\)、]?|[一二三四五六七八九十百]+[、．.])"

CAPTION_RE = re.compile(
    r"^\s*(fig(?:ure)?\.?\s*\d+|table\.?\s*\d+|scheme\.?\s*\d+|图\s*\d+|表\s*\d+)", re.I)

# ---------------------------------------------------------------- helpers


def clean(text):
    text = re.sub(r"\s+", " ", text)
    return text.replace("\x00", "").strip()


def match_section_prefix(line, allow_long=False):
    """Return (section, weight, rest_after_heading) if `line` starts with a heading.
    allow_long=True consumes the heading phrase even when body text follows inline
    (Science-style papers embed headings mid-paragraph)."""
    s = line.strip()
    if not s:
        return None
    if s.startswith("#"):
        s = s.lstrip("#").strip()
        for pat, name, weight in SECTION_MAP:
            m = pat.match(s)
            if m:
                return name, weight, s[m.end():].strip()
        return s[:40], 1.0, ""
    s2 = re.sub(r"^\s*" + NUM_PREFIX + r"\s*", "", s)
    for pat, name, weight in SECTION_MAP:
        m = pat.match(s2)
        if not m:
            continue
        if allow_long or len(s2) <= 80:
            return name, weight, s2[m.end():].strip()
    return None


INLINE_HEAD_RE = re.compile(
    r"(?<=[.!?])\s+(?=(?:Abstract|Introduction|Results|"
    r"Discussion(?:\s+and\s+outlook)?|Conclusions?|"
    r"Materials?\s+and\s+methods?|Methods|Outlook|Summary)\b)")


def split_inline_headings(p):
    """Split a paragraph at capitalized heading phrases embedded mid-paragraph."""
    return [s.strip() for s in INLINE_HEAD_RE.split(p)]


def split_long(text, limit=1000):
    """Split an overlong chunk at sentence boundaries."""
    parts, buf = [], ""
    for m in re.split(r"(?<=[。；.!?])\s+", text):
        if len(buf) + len(m) + 1 > limit and buf:
            parts.append(buf)
            buf = m
        else:
            buf = (buf + " " + m).strip()
    if buf:
        parts.append(buf)
    return parts


def split_refs(text, limit=1200):
    """按行边界切分 References 长块。

    引文条目解析（_parse_references 的 'N.' 行首锚点）依赖换行结构，
    不能用 split_long（句边界拼接会把 '2.'、'3.' 挤到行中间压平锚点）。
    超长单行（无换行的极端排版）退化为 split_long。"""
    if "\n" not in text:
        return split_long(text, limit=limit)
    lines = text.split("\n")
    parts, buf, n = [], [], 0
    for line in lines:
        if buf and n + len(line) + 1 > limit:
            parts.append("\n".join(buf))
            buf, n = [], 0
        buf.append(line)
        n += len(line) + 1
    if buf:
        parts.append("\n".join(buf))
    return [p for p in parts if p.strip()]


def _promote_abstract(sectioned):
    """Science-style papers often lack a literal 'Abstract' heading: promote the
    first long prose paragraph of a BOUNDED front-matter block to Abstract x1.5."""
    for i, (sec, w, paras) in enumerate(sectioned):
        if sec != "Front matter" or len(paras) < 2:
            continue
        if not any(s2 != "Front matter" for s2, _, _ in sectioned[i + 1:]):
            continue  # unbounded: the whole doc fell into front matter
        for j, (pno, p) in enumerate(paras):
            if j == 0:
                continue
            if 400 <= len(p) <= 3000:
                out = list(sectioned[:i])
                if j > 0:
                    out.append((sec, w, paras[:j]))
                out.append(("Abstract", 1.5, paras[j:]))
                out.extend(sectioned[i + 1:])
                return out
        break  # only the first front-matter block is the paper header
    return sectioned


_REF_HEAD_RE = re.compile(r"(?m)^\s*(references|bibliography|参考文献|引用文献)\b", re.I)
# 条目编号：允许字母前缀（补充材料常用 "S1." / "[S1]"，实测某篇整张文献表都是这种编号）
_REF_NUM = r"[A-Za-z]?\d{1,3}"


def _ref_num_key(raw):
    """编号串 → 整数键：'S12' → 12，'12' → 12；取不到数字返回 None。"""
    m = re.search(r"\d+", raw or "")
    return int(m.group(0)) if m else None


# 参考文献条目风格：'1. Author' / '1 Author' / '[1] Author'（Wiley） / '1Author'（紧贴式）
_REF_ENTRY_BRACKET_RE = re.compile(r"(?m)^\s*\[\s*(" + _REF_NUM + r")\s*\]\s+(?=\S)")
# 引文链条目行（stage-3 链式检测用）：'[N] ...' / 'N.\t...' / 'N.' 独占行 / 'N. Author...'
_REF_CHAIN_ENTRY_RE = re.compile(r"^\s*(?:\[\s*(" + _REF_NUM + r")\s*\]|(" + _REF_NUM + r")\.)(?:\s|\t|$)")
# 引文链尾部的"停止行"：链末条内容到这些行截止（Acknowledgements / © / 图注 / Methods 等）
_REF_STOP_RE = re.compile(
    r"^(?:©|Letter\b|RESEARCH\b|ARTICLE\b|Article\b|Extended\s+Data\b|"
    r"Fig(?:ure)?\.?\s*\d|Table\.?\s*\d|Acknowledg\w*|Methods?\b|Materials\s+and\s+methods\b|"
    r"Data\s+availability\b|Author\s+contribution|Correspondence\b|Supplementary\b|"
    r"Online\s+Content\b|[Rr]eceived\b|References\b|Bibliography\b|Appendix\b|"
    r"Abstract\b|Introduction\b|Results?\b|Discussions?\b|Conclusions?\b|"
    r"致谢|参考文献|引用文献|方法|实验|结果|讨论|结论|附录|图\s*\d|表\s*\d)")

_REF_STOP_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_REF_STOP_CITE_RE = re.compile(r"doi|et\s+al|\bpp?\.\s*\d|\bvol\.", re.I)
#: 只能出现在文末、不可能当文献条目开头的标题——**白名单收得很窄**：
#: Methods / Results / Introduction 都能是书名开头（"Methods in enzymology, vol. 5"），
#: 用全量章节表会把文献表一刀切断（实测：真库引文命中率 88.4% → 80.8%）。
#: Nature 版式的顺序是 refs → Acknowledgements → Author contributions → Data availability →
#: … → Methods，所以**在 Acknowledgements 就停**已经能救回 Methods，不需要认 Methods 本身。
_REF_TAIL_STOP_RE = re.compile(
    r"^(?:Acknowledg\w*|Author\s+contributions?|Data\s+availability|"
    r"Extended\s+Data|Supplementary\b|Online\s+Content|Correspondence\b|"
    r"Competing\s+interests?|Conflict\s+of\s+interest|Funding\b|致谢)", re.I)


def _is_ref_stop_line(line):
    """这一行是不是“参考文献区到此结束”的标题行。

    三道门槛：行要短、不能带年份、不能带 doi/et al/pp./vol.——条目的这三个特征几乎总有一个。
    只认 `_REF_TAIL_STOP_RE` 的窄白名单（详见该常量的注释）。
    """
    s = (line or "").strip()
    if not s or len(s) > 60:
        return False
    if _REF_STOP_YEAR_RE.search(s) or _REF_STOP_CITE_RE.search(s):
        return False
    return bool(_REF_TAIL_STOP_RE.match(s))


def _ref_entry_count(text):
    n = 0
    for pat in (_REF_ENTRY_RE, _REF_ENTRY_TIGHT_RE, _REF_ENTRY_BRACKET_RE):
        n += len(list(pat.finditer(text or "")))
    return n


# ---------------------------------------------------------------- 条目"像文献"的证据分
#
# 为什么需要它：判断"这段是不是参考文献"以前只看"像不像条目编号"（行首数字/方括号数字），
# 于是作者单位行（'1,2,3,*'）、正文编号列表、末页图注数字都能触发，触发后整篇按 References
# 处理（weight 0）→ 文档从检索里消失，而增量入库不会自愈。这里改成看**每条条目里的文献特征**：
# DOI / 卷-页 / 期刊缩写是强信号，单纯一个年份只是弱信号（图注、表格里也有年份）。

_REF_DOI_RE = re.compile(r"10\.\d{4,9}/")
_REF_VOLPAGE_RE = re.compile(r"\b\d{1,4}\s*,\s*\d{1,5}\b")
_REF_YEAR_PAREN_RE = re.compile(r"\((?:18|19|20)\d{2}[a-z]?\)")
_REF_YEAR_TOKEN_RE = re.compile(r"\b(?:18|19|20)\d{2}[a-z]?\b")
_REF_ETAL_RE = re.compile(r"\bet\s+al\.?\b")
_REF_JOURNAL_RE = re.compile(
    r"\b(?:Nature|Science|Phys\.|Phys\s+Rev|Appl\.|J\.|Chem\.|Rev\.|Adv\.|Nano\s+Lett|"
    r"Carbon|ACS\s+Nano|PRB|PRL)\b")
_REF_SIGNAL_RE = re.compile(
    r"\b(?:18|19|20)\d{2}[a-z]?\b|\bet\s+al\.?\b|&\s+[A-Z]|\bdoi:|\bvol\.|\bpp\.|"
    r"\bProc\.|\bJ\.\s*[A-Z]|\bPhys\.|\bChem\.|\bNature\b|\bScience\b|\bAppl\.|\bRev\.")

# 参考文献条目的**版式特征**（由维护者给出的判别依据，比"数字+年份"稳得多）：
#   ① 条目以编号开头，编号在文档内**递增**（1 / 1. / [1]）
#   ② 整块通常落在文末
#   ③ **人名一定在首位**，后面依次是期刊缩写、年份、卷页等（其余位置可以变）
# 第 ③ 条是关键：正文里的编号列表（"1. Introduction…"、"3. Data analysis…"）编号后面
# 接的是小写词或抽象名词，几乎不可能是"姓, 首字母"或"首字母. 姓"。
_REF_NAME_FIRST_RE = re.compile(
    r"^(?:"
    r"(?:[A-Z][A-Za-z\u00c0-\u024f'’\-]{1,}(?:\s+(?:and|&)\s+[A-Z][A-Za-z'’\-]{1,})?)"   # Smith / Smith and Jones
    r"(?:\s*,\s*(?:[A-Z]\.\s*){0,3})"                                                    # , J. / , J. A.
    r"|(?:[A-Z]\.\s*){1,3}[A-Z][A-Za-z\u00c0-\u024f'’\-]{1,}"                           # J. Smith / J. A. Smith
    r"|(?:[A-Z][A-Za-z\u00c0-\u024f'’\-]{1,}\s+){1,2}[A-Z][A-Za-z'’\-]{1,}"             # Chinese-style pinyin "Wang Lei"
    r"|[A-Z][A-Za-z\u00c0-\u024f'’\-]{1,}\s+(?:et\s+al\.?)"                              # Smith et al.
    r")")


def _ref_entry_like(seg):
    """一条条目是否像参考文献 —— **主判据**（维护者给出的版式特征）：

    ① 编号在条目首位且在全文中递增（1 / 1. / [1]）
    ② 整块通常落在文末
    ③ **人名一定在首位**，其后依次是期刊缩写、年份、卷页等（其余位置可变）

    人名在首位是最强判别信号：正文编号列表（"1. Introduction…"）编号后接小写词或抽象名词，
    不可能长得像"姓, 首字母"。缺年份、或只有人名（致谢里的姓名串）都不算。"""
    s = (seg or "").lstrip()
    if not s or not _REF_NAME_FIRST_RE.match(s):
        return False
    if not _REF_YEAR_TOKEN_RE.search(s):
        return False
    return bool(_REF_JOURNAL_RE.search(s) or _REF_VOLPAGE_RE.search(s) or _REF_DOI_RE.search(s))


def _ref_entry_strong(seg):
    """条目判据（主判据 或 证据分兜底）。

    为什么要兜底：人名在首位是**英文期刊**的版式；中文文献（"张三, 物理学报, 2020, 69: 123"）、
    期刊名被抽取打散、只用姓氏缩写等情况下会判不出来，实测会让约 250 个引用块失去标注
    （退出引文关联的数据源）。兜底分支仍要求 DOI/卷页/年份这类实打实的证据，不是"像编号就算"。"""
    return _ref_entry_like(seg) or _ref_entry_evidence(seg) >= 0.35


# 任意位置的"编号 + 大写/汉字起始"：用于识别**被抽成一大段**的文献表（条目不在行首）。
# 三种编号都要认：[N] / N. / N) / 紧贴式 '1A. Author'、'1Smith'（后者用 (?=[A-Z](?:\.|[a-z])) 限定，
# 这样 '2D materials' / '3D printing' / '4H-SiC' 仍被排除）。
_REF_INLINE_ENTRY_RE = re.compile(
    r"(?:^|[\s\n])(?:\[\s*(" + _REF_NUM + r")\s*\]|(" + _REF_NUM + r")[.)]|("
    + _REF_NUM + r")(?=[A-Z](?:\.|[a-z])))\s*(?=[A-Z\u4e00-\u9fff])")


def _ref_para_is_list(para):
    """整段是不是**文献表**（巨段版式专用，不要求编号严格递增）。

    实测有文档的文献表被抽成一两个巨段，且双栏排版让编号在抽取顺序上交叉（1,4,2,5…），
    递增链检测天然失效 —— 某篇 59 条、另一篇 54 条因此整表丢失。这里改用**密度 + 条目样比例**：
      ① 任意位置的"编号 + 大写起始"出现 ≥5 次，且每千字符密度 ≥3；
      ② 其中过半（至少 3 条）通过 _ref_entry_strong（人名在首位/年份/期刊卷页 DOI）。
    正文段落几乎不可能同时满足这两条（正文里编号条目稀疏、后面也不跟文献信息）。"""
    t = (para or "").strip()
    if len(t) < 400:
        return False
    ms = list(_REF_INLINE_ENTRY_RE.finditer(t))
    if len(ms) < 5:
        return False
    if len(ms) / max(0.001, len(t) / 1000.0) < 3.0:
        return False
    hits = 0
    for i, m in enumerate(ms):
        nxt = ms[i + 1].start() if i + 1 < len(ms) else min(m.end() + 250, len(t))
        if _ref_entry_strong(t[m.end():nxt]):
            hits += 1
    return hits >= max(3, int(len(ms) * 0.5))


def _inline_ref_spans(text, min_run=5, max_gap=1200):
    """识别**巨段版式**的文献表：在任意位置找"编号递增 + 条目像文献"的序列。

    实测有文档的整张文献表被 PDF 抽成 1–2 个巨段（条目不在行首、还会在词中间换行），
    行首锚定的链检测完全看不到 —— 某篇 190 条、另一篇 54 条因此整表丢失、引文关联失效。
    返回 [(起点字符位, 终点字符位)]。"""
    entries = [(m.start(0), _ref_num_of(m))
               for m in _REF_INLINE_ENTRY_RE.finditer(text or "")]
    runs, cur = [], []
    for pos, num in entries:
        if cur and num == cur[-1][1] + 1 and pos - cur[-1][0] < max_gap:
            cur.append((pos, num))
        else:
            if len(cur) >= min_run:
                runs.append(cur)
            cur = [(pos, num)]
    if len(cur) >= min_run:
        runs.append(cur)
    spans = []
    for ch in runs:
        hits = 0
        for k, (pos, _num) in enumerate(ch):
            nxt = ch[k + 1][0] if k + 1 < len(ch) else len(text)
            if _ref_entry_strong(text[pos:min(nxt, pos + 250)]):
                hits += 1
        if hits >= max(3, int(len(ch) * 0.5)):
            spans.append((ch[0][0], min(len(text), ch[-1][0] + 400)))
    return spans


def _refs_text_like(text, min_score=0.45):
    """整块"像参考文献列表"的**密度**判据 —— 对"流式条目"版式有效。

    逐条目正则锚在行首，所以 `References 1. Author … 2. Author …`（标题与全部条目挤在同一段）
    这种版式数不到条目。实测本机 316 篇里有 28 篇是这种，旧代码靠"≥1 条"的宽松门放进来，
    一旦把门收紧就会全部漏判（真参考文献不再入库 → 引文关联退化）。这里用整体信号密度兜住：
    年份数 + 卷-页/DOI 的绝对下限，再用 DOI/et al 与期刊缩写加分。

    反例（实测得分均为 0）：作者单位行、正文编号列表、图注块、含年份的普通正文段落。"""
    t = text or ""
    if len(t) < 200:
        return False
    years = len(_REF_YEAR_TOKEN_RE.findall(t))
    volpage = len(_REF_VOLPAGE_RE.findall(t))
    dois = len(_REF_DOI_RE.findall(t))
    if years < 4 or (volpage < 1 and dois < 1):
        return False
    etal = len(_REF_ETAL_RE.findall(t))
    journ = len(_REF_JOURNAL_RE.findall(t))
    score = (0.30 * min(1.0, years / 8.0) + 0.25 * min(1.0, volpage / 4.0)
             + 0.20 * min(1.0, (dois + etal) / 4.0) + 0.15 * min(1.0, journ / 6.0))
    return score >= min_score


def _ref_entry_evidence(seg):
    """一条条目"像文献"的程度（0..1）。seg = 条目起点后的 ≤250 字。"""
    seg = seg or ""
    score = 0.0
    if _REF_DOI_RE.search(seg):
        score += 0.5                                  # DOI：几乎不可能是别的
    if _REF_VOLPAGE_RE.search(seg):
        score += 0.3                                  # 卷, 页
    if _REF_YEAR_PAREN_RE.search(seg) or _REF_SIGNAL_RE.search(seg):
        score += 0.3                                  # 括号年份 / et al / & X / 期刊缩写
    if re.search(r"\bet\s+al\.?\b|&\s+[A-Z]", seg):
        score += 0.2                                  # 作者串信号
    return min(1.0, score)


def _ascending_ref_spans(text, min_chain=6, max_gap=900):
    """无标题 References：全文任意位置（偏后半）的递增条目链。

    Nature 系论文的参考文献没有可检索的标题行（标题是图形），且正文 refs（1..30）
    与 Methods refs（31..37）分成两段、中间隔着正文/图注；Science/PRB 的 '1. Author'
    行首风格同理。这里按"编号从 1 开始递增（或续接上一条已接受链）、条目过半含
    年份/et al 信号"识别引文链，返回 [(链首字符位, 链尾字符位)]。"""
    lines = []
    pos = 0
    for line in text.split("\n"):
        lines.append((pos, line))
        pos += len(line) + 1
    entries = []
    for (pos, line) in lines:
        m = _REF_CHAIN_ENTRY_RE.match(line)
        if m:
            num = _ref_num_of(m)
            entries.append((pos, num))
    chains, cur = [], []
    for (pos, num) in entries:
        if cur and num == cur[-1][1] + 1 and pos - cur[-1][0] < max_gap:
            cur.append((pos, num))
        else:
            if len(cur) >= min_chain:
                chains.append(cur)
            cur = [(pos, num)]
    if len(cur) >= min_chain:
        chains.append(cur)
    spans, last_num = [], 0
    for ch in chains:
        first = ch[0][1]
        if first != 1 and first != last_num + 1:
            continue  # 不从头开始也不续接：多为 Methods 编号步骤等，宁缺勿错
        if ch[0][0] < len(text) * REF_CHAIN_MIN_CHAR_POS:
            continue  # 引文链不会出现在全文前半段（正文编号小节多在更前面）
        if not _chain_citation_like(text, ch):
            continue
        spans.append((ch[0][0], _chain_end(text, ch[-1][0], lines)))
        last_num = ch[-1][1]
    return spans


def _chain_citation_like(text, ch, min_frac=0.5):
    """链上条目是否像参考文献：按"编号递增 + 人名在首位 + 年份 + 期刊/卷页/DOI"判定。

    这是唯一的条目判据（旧实现是"宽松正则 + 抬高条数门槛"两套，收紧了就丢掉整条链）。
    正文编号列表在"人名在首位"这一条上直接出局。"""
    hits = 0
    for k, (pos, _num) in enumerate(ch):
        nxt = ch[k + 1][0] if k + 1 < len(ch) else len(text)
        if _ref_entry_strong(text[pos:min(nxt, pos + 250)]):
            hits += 1
    return hits >= max(3, int(len(ch) * min_frac))


def _chain_end(text, last_pos, lines):
    """链末条内容截止：空行或停止行（Acknowledgements / © / 图注 / Methods 等）。"""
    end = last_pos
    for (pos, line) in lines:
        if pos < last_pos:
            continue
        if pos > last_pos + 4000:
            break
        if pos > last_pos and (not line.strip() or _REF_STOP_RE.match(line.strip())):
            break
        end = pos + len(line)
    return end


def _apply_ref_spans(paragraphs, pages, spans):
    """把字符级引文链区间映射到段落（边界段落按区间切开）。

    返回 (新段落列表, refs 段落下标集合, 平行页列表)；pages 为 None 时保持 None。"""
    joined = "\n\n".join(paragraphs)
    offs, pos = [], 0
    for p in paragraphs:
        offs.append(pos)
        pos += len(p) + 2
    ref_paras = set()
    out_p, out_g = [], []
    for i, p in enumerate(paragraphs):
        s, e = offs[i], offs[i] + len(p)
        cuts = sorted((max(cs, s), min(ce, e)) for (cs, ce) in spans if cs < e and s < ce)
        if not cuts:
            out_p.append(p)
            if pages is not None:
                out_g.append(pages[i])
            continue
        cur = s
        for (cs, ce) in cuts:
            if cs > cur:
                out_p.append(joined[cur:cs].strip())
                if pages is not None:
                    out_g.append(pages[i])
            piece = joined[cs:ce].strip()
            if piece:
                out_p.append(piece)
                if pages is not None:
                    out_g.append(pages[i])
                ref_paras.add(len(out_p) - 1)
            cur = max(cur, ce)
        if cur < e:
            out_p.append(joined[cur:e].strip())
            if pages is not None:
                out_g.append(pages[i])
    # pages 为 None 时保持 None 语义（原先返回空列表 []，会让下游把"无页信息"
    # 误当成"有页列表但为空"；当前调用方都有 len() 守卫，属预防性修正）
    return out_p, ref_paras, (None if pages is None else out_g)


def _refs_block_like(text, min_entries=4, min_frac=0.5, min_evidence=1.2):
    """段块整体是否像参考文献列表。

    主判据 = **人名在首位的条目占比**（维护者给出的版式特征，见 _ref_entry_like）：
    编号后接人名 + 年份 + 期刊/卷页/DOI，这是参考文献；编号后接小写词或抽象名词的
    正文编号列表直接出局。
    兜底判据 = 逐条目证据分（DOI/卷页/年份）总分，用于人名版式不标准的库（中文文献、
    只用首字母、期刊名被抽取打散等），此时要求证据总分达标以免"一堆弱信号凑数"。"""
    ms = sorted(list(_REF_ENTRY_RE.finditer(text or "")) +
                list(_REF_ENTRY_TIGHT_RE.finditer(text or "")) +
                list(_REF_ENTRY_BRACKET_RE.finditer(text or "")),
                key=lambda m: m.start())
    if len(ms) < min_entries:
        return False
    name_first = 0
    ev = []
    for i, m in enumerate(ms):
        nxt = ms[i + 1].start() if i + 1 < len(ms) else min(m.end() + 250, len(text))
        seg = text[m.end():nxt]
        if _ref_entry_strong(seg):
            name_first += 1
        ev.append(_ref_entry_evidence(seg))
    if name_first >= max(2, int(len(ms) * min_frac)):
        return True
    hits = sum(1 for e in ev if e >= 0.3)
    return hits >= max(2, int(len(ms) * min_frac)) and sum(ev) >= min_evidence


def _find_ref_index(paragraphs, pages=None):
    """后置 References 兜底：在段落列表中定位参考文献。
    返回 (段落列表, refs 段落下标集合, 平行页列表)。
    三阶段：
    1) 有标题：文档后半段中最后一个带 references/bibliography/参考文献 行首标题、
       且标题之后出现序号条目的段（避免表格单元格里的 "references" 字样），在该行拆段，
       标题之后全部段落归 References；
    2) 无标题：文末【真正连续】的序号条目高密度段（每段 ≥2 条目；允许跳过 1 个
       尾部噪声段。修复：旧实现用 n-run_start 判断"成片"，单段公式噪声即可劫持）；
    3) Nature 式无标题引文链：递增 'N.' 条目链（正文 refs + Methods refs 两段离散链），
       见 _ascending_ref_spans。

    位置口径：一律按**字符**占比（不再用段落序号）—— 正文段长、文献条目段短，两种口径
    在同一篇里能差一倍，实测有 11 篇真参考文献因为"段落位置"过早而被整条漏掉。"""
    n = len(paragraphs)
    offsets, pos = [], 0
    for p in paragraphs:
        offsets.append(pos)
        pos += len(p) + 1
    total_chars = max(1, pos)
    idx = None
    for i, p in enumerate(paragraphs):
        m = _REF_HEAD_RE.search(p)
        # 标题必须落在字符位置 50% 之后（参考文献很少更早出现）；只看位置、不看段落序号
        if not m or offsets[i] < total_chars * REF_HEAD_MIN_CHAR_POS:
            continue
        tail = p[m.start():] + "\n" + "\n".join(paragraphs[i + 1:i + 6])
        # 旧判据是"tail 里有 ≥1 条像条目"，于是标题行 + 作者单位行就能骗过它。
        # 现在两条通道任一成立才算（标题本身已是强证据）：
        #   ① 逐条目证据分（条目在行首的常规版式）
        #   ② 整块密度判据（标题与条目同段的"流式"版式，逐条目正则数不到）
        if _refs_block_like(tail, min_entries=3, min_frac=0.5, min_evidence=0.9) or _refs_text_like(tail):
            idx = i                        # 取最后一个同时满足条件的段
    def _ref_end(paras, start):
        """References 区间的终点：遇到下一个**真标题行**就停。

        Nature 版式是「正文 → References → Acknowledgements → Extended Data → Methods」：
        旧实现把 References 标题之后的**全部**段落标成 weight 0，于是 Methods 永久不可检索
        （2026-11-29 实测：`_find_ref_index` 把 6..9 全划进引用区）。
        判据用 `_is_ref_stop_line`（短行 + 不带年份/引用特征），不用全量章节表——
        否则 “Methods in enzymology, vol. 5 (1971).” 这类条目会把文献表一刀切断。
        """
        for j in range(start, len(paras)):
            if _is_ref_stop_line(paras[j]) and not _REF_HEAD_RE.search(paras[j]):
                return j
        return len(paras)

    if idx is not None:
        m = _REF_HEAD_RE.search(paragraphs[idx])
        pg = pages[idx] if pages else None
        body = paragraphs[idx][:m.start()].strip()
        refp = paragraphs[idx][m.start():].strip()
        newp, newpg = [], []
        if body:
            newp.append(body); newpg.append(pg)
        newp.append(refp); newpg.append(pg)
        out_p = paragraphs[:idx] + newp + paragraphs[idx + 1:]
        out_g = pages
        if pages is not None:
            out_g = pages[:idx] + newpg + pages[idx + 1:]
        start = idx + (1 if body else 0)
        end = _ref_end(out_p, start)
        return out_p, set(range(start, end)), out_g
    # 阶段 2：文末连续序号条目高密度段（从文末向前走，允许跳过 1 个尾部噪声段）
    i = n - 1
    if i >= 0 and _ref_entry_count(paragraphs[i]) < 2:
        i -= 1                             # 最多跳过 1 个无条目尾段（如版权行）
    run_start = None
    while i >= 0 and _ref_entry_count(paragraphs[i]) >= 2:
        run_start = i
        i -= 1
    if run_start is not None and n - run_start >= 2:
        run_end = _ref_end(paragraphs, run_start)
        if run_end - run_start >= 2 and \
                _refs_block_like("\n\n".join(paragraphs[run_start:run_end])):
            return paragraphs, set(range(run_start, run_end)), pages
    # 阶段 3：Nature 式无标题递增引文链（离散多段）
    spans = _ascending_ref_spans("\n\n".join(paragraphs))
    if spans:
        out_p, ref_paras, out_g = _apply_ref_spans(paragraphs, pages, spans)
        if ref_paras:
            return out_p, ref_paras, out_g
    # 阶段 3b：巨段版式的文献表（条目不在行首，行首链检测看不到）
    joined = "\n\n".join(paragraphs)
    spans = _inline_ref_spans(joined)
    if spans:
        out_p, ref_paras, out_g = _apply_ref_spans(paragraphs, pages, spans)
        if ref_paras:
            return out_p, ref_paras, out_g
    # 阶段 3c：巨段 + **编号不严格递增**（双栏抽取交叉）——按段判定"这段就是文献表"
    hits = [i for i, p in enumerate(paragraphs) if _ref_para_is_list(p)]
    if hits:
        return paragraphs, set(hits), pages
    return paragraphs, set(), pages


# 位置口径：一律按**字符**占比，不用段落序号（正文段长、文献条目段短，两种口径能差一倍）。
# 实测：同一批文档里，标题的段落位置 26%–57% 对应字符位置 34%–74%。
REF_HEAD_MIN_CHAR_POS = 0.5     # 有标题的 References 不会出现在前半段
REF_CHAIN_MIN_CHAR_POS = 0.3    # 无标题的递增引文链起点门槛（Nature 系正文 refs 可能较早）
# 整篇不可检索时的兜底：写回哪一节的下限（太短的段落救出来也只是噪声）。
RESCUE_MIN_CHARS = 800
#
# 两条**试过并被实测否掉**的路线（留档，别再走一遍）：
#   ① REF_MAX_CHAR_SHARE（"参考文献超过 60% 字符就整段作废"）：综述类大文献表（某篇 190 条、
#      某篇 237 条）被一起丢掉，引文关联整表失效；
#   ② 逐段"散文退回"（把 References 区里明显散文的段落退回正文）：依赖"这段没检出条目"，
#      而条目样式认不全（`(1)`、`【1】`、作者-年份式都不认）→ 真文献表被误退。
# 三条路线的全库实测（316 篇，见 _cites_compare.py）：
#   有上限 + 无散文退回：命中率 79.2%，改后失效 11 篇
#   去上限 + 巨段通道 + 紧贴式修复：**81.6%**，失效 5 篇 ← 现在采用的组合
#   再去上限 + 开启散文退回：79.8%，失效 13 篇
# 正文被吞的代价由 RESCUE_MIN_CHARS 那条兜底承担：任何文档都不会从检索里消失。


def _ref_num_of(m):
    """从 _REF_INLINE_ENTRY_RE 的匹配里取编号（三个可选分组任一）。"""
    return _ref_num_key(m.group(1) or m.group(2) or m.group(3))


def chunk_document(full_text, paras=None):
    """Section-aware chunking; falls back to paragraph merging.
    返回 [(section, weight, text, para_start, para_end, page_start, page_end)]。
    paras：可选 [(PDF物理页码或None, 段落文本)]，来自 read_document 的 meta['_paras']；
    - 段落号为全局计数（从文献第一个段落到最后一个，References 除外），跨章节不重置；
    - 页码为 PDF 物理页码（1 基），段落归属其起始页；txt/md/docx 无页（None）；
    - References（weight 0）保留入库供引文关联使用（检索时按 weight>0 排除）；
    - 后置兜底：行级 references/bibliography/参考文献 标题之后的全部内容归为 References。"""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", full_text) if p.strip()]
    pages = None
    if paras is not None:
        pages = [pg for pg, _ in paras]
        paragraphs = [t for _, t in paras]
    paragraphs, ref_paras, pages = _find_ref_index(paragraphs, pages)
    # 注：这里曾有一道"把 References 区里明显是散文的段落退回正文"的工序（配合删除的
    # REF_MAX_CHAR_SHARE 上限），目的是让判定跑偏时正文还能被检索。**实测撤掉了**：
    #   状态①（有占比上限）：命中率 79.2%（引文关联），失效 11 篇
    #   状态②（去上限 + 巨段通道 + 紧贴式修复）：命中率 **82.0%**，失效 4 篇 ← 最优
    #   状态③（再开启散文退回）：命中率 79.8%，失效 13 篇
    # 原因是"散文"判据依赖"这段没检出条目"，而条目样式认不全（`(1)`、`【1】`、作者-年份式都不认），
    # 真文献表被误退 → 引文关联整表失效。正文被吞的代价由"整篇不可检索兜底"（见下）承担，
    # 那条兜底保证任何文档都不会从检索里消失。

    def _pg_of(pno):
        """段落序号 -> PDF 页码（无页信息返回 None）。"""
        if pages is None or not (0 < pno <= len(pages)):
            return None
        return pages[pno - 1]

    sectioned = []  # (section, weight, [(para_no, text)])
    section, weight = "Front matter", 1.0
    resume_section, resume_weight = "Front matter", 1.0   # 引文链打断前的章节，链结束还原
    buf = []
    structured = False
    para_no = 0

    def flush():
        nonlocal section, weight, buf
        if buf:
            sectioned.append((section, weight, buf))
        buf = []

    for pi, p in enumerate(paragraphs):
        para_no += 1
        if pi in ref_paras:
            # 引文链段（无标题 References，可能离散多段）：整段归 References，不做 heading 切分
            if section != "References":
                structured = True
                flush()
                resume_section, resume_weight = section, weight   # 记住被打断的章节
                section, weight = "References", 0.0
            buf.append((para_no, p))
            continue
        if section == "References":
            # 引文链结束：**还原**被打断的章节，而不是一律重置为 Front matter。
            # Nature 式论文的正文 refs 与 Methods refs 是两段离散区间，链后有正文；
            # 原实现会把这段正文标成 §Front matter 且权重掉到 1.0，导致
            # section 过滤（如 Methods）漏召回、排序权重偏低、结果里 §标签错误。
            flush()
            section, weight = resume_section, resume_weight
        segs = [(para_no, s) for s in split_inline_headings(p) if s]
        for j, (pno, seg) in enumerate(segs):
            hit = match_section_prefix(seg, allow_long=(j > 0))
            if hit is not None:
                structured = True
                flush()
                section, weight, rest = hit
                if rest:
                    buf.append((pno, rest))
                continue
            if CAPTION_RE.match(seg):
                structured = True
                flush()
                # 图注独立成块，但**不要**把后续正文重置为 Front matter：
                # Results 中插图的图注之后的段落原会被标成 §Front matter/1.0
                # （与引文链同类缺陷），这里同样还原被打断的章节。
                caption_resume = (section, weight)
                section, weight = "Figure/Table", 1.0
                buf.append((pno, seg))
                flush()
                section, weight = caption_resume
                continue
            buf.append((pno, seg))
    flush()

    if not structured:
        return fallback_chunks(paragraphs, ref_paras=ref_paras, pages=pages)

    sectioned = _promote_abstract(sectioned)

    def _emit(sec, w, paras, force_weight=None):
        """把一节切成分块。force_weight 用于兜底写回（见下）。"""
        ww = w if force_weight is None else force_weight
        ps, pe = paras[0][0], paras[-1][0]
        pgs = [pg for pg in (_pg_of(pno) for (pno, _) in paras) if pg is not None]
        pg_s = min(pgs) if pgs else None
        pg_e = max(pgs) if pgs else None
        # References 保留换行结构（引文条目按行切分）；其余章节照常 clean 压平
        if sec == "References" and force_weight is None:
            body = "\n".join(t for _, t in paras)
        else:
            body = clean(" ".join(t for _, t in paras))
        if len(body) < 40:
            return []
        if ww <= 0 and sec != "References":
            return []                    # 仅 References 保留（引文关联数据源），其余权重 0 章节丢弃
        if len(body) > 1200:
            if sec == "References" and force_weight is None:
                pieces = split_refs(body)          # 行边界切分，保留 'N.' 行首锚点
            else:
                pieces = split_long(body)
            return [(sec, ww, piece, ps, pe, pg_s, pg_e) for piece in pieces]
        return [(sec, ww, body, ps, pe, pg_s, pg_e)]

    chunks = []
    for sec, w, paras in sectioned:
        chunks.extend(_emit(sec, w, paras))

    # ── 整篇不可检索兜底 ──────────────────────────────────────────────────────
    # 若一篇文档**没有任何 weight > 0 的分块**，它在检索里等于不存在（向量也只给 weight>0 的
    # 分块建），而用户完全无从察觉。References 判定一旦整体跑偏（作者单位行/编号正文/算法伪代码
    # 触发），就会得到这个结果。这里做最后一道保证：宁可把被判成 References 的内容按正文
    # 权重写回，也不能让整篇消失。section 名带 (rescued) 后缀，便于在结果里一眼看出发生过兜底。
    if not any(c[1] > 0 for c in chunks):
        for sec, w, paras in reversed(sectioned):
            body_len = len(clean(" ".join(t for _, t in paras)))
            if body_len < RESCUE_MIN_CHARS:
                continue
            rescued = _emit("%s (rescued)" % sec, 1.0, paras, force_weight=1.0)
            if rescued:
                chunks = rescued
                break
    return chunks


def fallback_chunks(paragraphs, low=300, high=800, ref_paras=None, pages=None):
    """Paragraph merging with sentence-level splitting for oversized blocks.
    返回 [(section, weight, text, para_start, para_end, page_start, page_end)]，
    段落号为全局序号；pages 为平行页列表（无页信息传 None）。
    ref_paras：References 段落下标集合（可离散多段，weight 0，入库供引文关联）。"""
    pieces = []                      # (para_no, text)

    def _pg_of(pno):
        if pages is None or not (0 < pno <= len(pages)):
            return None
        return pages[pno - 1]

    for i, p in enumerate(paragraphs, start=1):
        if ref_paras and (i - 1) in ref_paras:
            pieces.append((i, p))    # References 段落整段保留（不拆分）
            continue
        if len(p) > high:
            pieces.extend((i, piece) for piece in split_long(p, limit=high))
        else:
            pieces.append((i, p))
    chunks, buf = [], []             # buf: [(para_no, text)]
    ref_buf = []

    def buf_len():
        return len(clean(" ".join(t for _, t in buf)))

    for pno, p in pieces:
        if ref_paras and (pno - 1) in ref_paras:
            ref_buf.append((pno, p))
            continue
        if buf and buf_len() + len(p) + 1 > high and buf_len() >= low:
            pg = _pg_of(buf[0][0])
            chunks.append(("Body", 1.0, clean(" ".join(t for _, t in buf)),
                           buf[0][0], buf[-1][0], pg, pg))
            buf = [(pno, p)]
        else:
            buf.append((pno, p))
    if buf:
        pg = _pg_of(buf[0][0])
        chunks.append(("Body", 1.0, clean(" ".join(t for _, t in buf)),
                       buf[0][0], buf[-1][0], pg, pg))
    if ref_buf:
        # References 保留换行结构（引文条目按行切分）
        pg = _pg_of(ref_buf[0][0])
        chunks.append(("References", 0.0, "\n".join(t for _, t in ref_buf),
                       ref_buf[0][0], ref_buf[-1][0], pg, pg))
    return chunks


# ---------------------------------------------------------------- extraction


def read_document(path):
    """Return (text, pdf_meta_or_None). Raises on unsupported/corrupt input."""
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        import fitz  # PyMuPDF
        doc = fitz.open(str(path))
        try:
            pages_text = []
            for page in doc:
                txt = page.get_text()
                sups = _superscript_cites(page)
                if sups:
                    txt = _bracket_superscripts(txt, sups)
                pages_text.append(txt)
            text = "\n".join(pages_text)
            meta = dict(doc.metadata or {})
            # First-page signals for reliable identifier extraction.
            p1 = pages_text[0] if pages_text else ""
            meta["_page1_text"] = p1
            meta["_page1_title"] = _largest_font_title(doc[0]) if len(doc) else None
            # XMP 元数据：部分出版商的 PDF 正文里根本不印 DOI，只写在 XMP 里
            # （实测 Science Advances / RSC / Nature 系 16 篇），作为 DOI 的第二来源。
            try:
                meta["_xmp"] = doc.get_xml_metadata() or ""
            except Exception:
                meta["_xmp"] = ""
            # 段落 → PDF 物理页码（1 基）映射：段落归属其起始页（_paras=[(page, text)]）
            paras = []
            for pno, ptext in enumerate(pages_text, start=1):
                for seg in re.split(r"\n\s*\n", ptext):
                    seg = seg.strip()
                    if seg:
                        paras.append((pno, seg))
            meta["_paras"] = paras
            # 页数：入库垃圾闸门用它判「单页错误页/拦截页」（metadata 里没有这个字段）
            meta["_pages"] = doc.page_count
        finally:
            doc.close()
        return text or "", meta
    if ext in {".txt", ".md", ".markdown"}:
        raw = Path(path).read_bytes()
        for enc in ("utf-8-sig", "utf-8", "gb18030"):
            try:
                return raw.decode(enc), None
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), None
    if ext == ".docx":
        try:
            import docx
            d = docx.Document(str(path))
            return "\n".join(p.text for p in d.paragraphs), None
        except ImportError:
            return _docx_fallback(path), None
    raise ValueError(f"unsupported file type: {ext}")


def _superscript_cites(page):
    """Nature 系上标数字引用检测（角标识别）。

    PDF 文本层会把上标角标压平成紧贴单词的普通数字（如 'graphene1,2'），
    丢失"这是引用"的信号；只有字体度量还能救：上标 span 的字号 ≈ 行内正文的
    70% 且基线抬高。这里按 (锚点尾部, 上标簇文本) 返回命中，供
    _bracket_superscripts 转写成 '[1,2]' 方括号形式，让 _INCITE_RE 能解析。

    宁缺勿错：跳过作者行（一串通讯/同等贡献上标）、锚点以数字结尾（指数
    10¹² 之类）、含非数字/逗号/连字符的簇（如作者单位 '1*'）。"""
    try:
        d = page.get_text("dict")
    except Exception:
        return []
    out = []
    for b in d.get("blocks", []):
        if b.get("type") != 0:
            continue
        for l in b.get("lines", []):
            spans = [s for s in (l.get("spans") or []) if s.get("text")]
            if len(spans) < 2:
                continue
            body = max(s["size"] for s in spans)
            if body < 4:
                continue
            base = [s["origin"][1] for s in spans if s["size"] >= body * 0.9]
            if not base:
                continue
            baseline = min(base)
            small = [s["size"] <= body * 0.80 and s["origin"][1] <= baseline - body * 0.12
                     for s in spans]
            if not any(small):
                continue
            # 相邻小上标 span 合并为簇（'1' + ',' + '2' -> 一个簇）
            groups, i = [], 0
            while i < len(spans):
                if small[i]:
                    j = i
                    while j + 1 < len(spans) and small[j + 1]:
                        j += 1
                    groups.append((i, j))
                    i = j + 1
                else:
                    i += 1
            if len(groups) >= 3:
                continue  # 作者行/致谢名单：一串上标，宁缺勿错
            for (a, b2) in groups:
                cluster = "".join(spans[k]["text"] for k in range(a, b2 + 1)).strip()
                core = re.sub(r"\s+", "", cluster)
                if not re.fullmatch(r"[\d,;–\-—]+", core) or not any(c.isdigit() for c in core):
                    continue  # '1*'、'a,b' 等非纯数字角标（单位/脚注字母）
                if len(re.findall(r"\d{1,3}(?!\d)", core)) > 8:
                    continue
                if a == 0:
                    continue  # 行首无锚点
                tail = spans[a - 1]["text"].rstrip()[-12:]
                if not tail or tail[-1].isdigit():
                    continue  # 锚点以数字结尾：多为指数（10¹²）
                out.append((tail, cluster))
    return out


def _bracket_superscripts(text, cites, cap=60):
    """把已识别的上标引用簇写成方括号形式：'graphene1,2' -> 'graphene[1,2]'。

    只有在锚点尾部 + 簇文本能整串在页面文本中找到时才替换（span 拼接与
    get_text 的行内拼接一致），找不到就跳过，不猜位置。"""
    n = 0
    for tail, cluster in cites:
        if n >= cap:
            break
        core = re.sub(r"\s+", "", cluster)
        new_text, k = text, 0
        for needle in (tail + cluster, tail + core):
            if needle == tail + "[" + core + "]":
                continue
            new_text, k = re.subn(re.escape(needle), tail + "[" + core + "]", text)
            if k:
                break
        if k:
            text = new_text
            n += k
    return text


def _largest_font_title(page):
    """The real title is usually the largest-font line(s) near the top of page 1."""
    try:
        d = page.get_text("dict")
    except Exception:
        return None
    lines = []
    for block in d.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans") or []
            if not spans:
                continue
            size = max(s["size"] for s in spans)
            txt = "".join(s["text"] for s in spans).strip()
            if txt:
                lines.append((size, txt))
    if not lines:
        return None
    top = lines[:15]
    maxsize = max(s for s, _ in top)
    cands = [t for s, t in top if abs(s - maxsize) < 0.5 and len(t) >= 8]
    return " ".join(cands) if cands else None


def _docx_fallback(path):
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml").decode("utf-8", errors="replace")
        xml = re.sub(r"<w:p[ >]", "\n", xml)
        return re.sub(r"<[^>]+>", "", xml)
    except Exception:
        return ""


_TITLE_BAD = {"untitled", "无标题", "标题", "作者", "author", "unknown", "论文",
              "document", "无题", "title", "untitled document"}
# PDF /Author 里常见的非人名值（实测真实库里有 "user"、"Administrator"、"aipuser"）：
# 出版商账号、系统账号、软件名。命中即弃用 → 回退到文件名解析。
_AUTHOR_BAD = {"作者", "author", "unknown", "authors", "none", "佚名",
               "user", "administrator", "admin", "owner", "guest", "anonymous",
               "windows", "microsoft", "adobe", "acrobat", "pdf", "pc", "home"}
_AUTHOR_JUNK_RE = re.compile(
    r"^[a-z]{0,12}user$"                      # user / aipuser / scipubuser 这类账号
    r"|^(?:the\s+)?(?:administrator|admin|owner|guest|anonymous)$"
    r"|^(?:windows|microsoft|adobe|acrobat|foxit)\b", re.I)
_WORD_PREFIX_RE = re.compile(r"^microsoft\s+(?:word|powerpoint|excel)\s*[-–—:：]?\s*", re.I)
_JUNK_TITLE_RE = re.compile(
    r"(^|/)(preprint|manuscript|submission|document\d*|latest corrections|formatted)\b|"
    r"\.(docx?|pptx?|tex|cls|pdf|indd|idml|qxd?|fm|fmx|ai|psd)$|"
    r"^arxiv\s*:|^template\s+for|^article\s+type\s*:?|^sample\b.*\barticle\b|"
    r"^intechopen|^page\s+\d+\s+of|^[\w\-]+\.(docx?|pptx?|tex)$|"
    r"^[\w]+(_[\w]+)+$|^doi\s*:",
    re.I)
# PDF 的 /Author 常常是排版/制作人员（实测某 Nature 系 PDF 的 /Author 是排版员 "Smith, John"），
# 形如单个 "姓, 名"；只有当首页或文件名同时给出多作者信号时才判定为生产信息并弃用。
_PROD_AUTHOR_RE = re.compile(r"^[A-Z][A-Za-z'’\-]+,\s*[A-Z][A-Za-z'’\-]*(?:\s+[A-Z]\.?)?$")
_HEAD_SKIP_RE = re.compile(
    r"^(?:abstract\b|introduction\b|doi\b|https?://|www\.|"
    r"fig(?:ure)?\.?\s*\d|table\.?\s*\d|scheme\.?\s*\d|"
    r"corresponding\s+author|received\b|accepted\b|published\b|"
    r"issn\b|isbn\b|copyright\b|©|journal\s+of\b|vol(?:ume)?\.?\s*\d|"
    r"arxiv\s*:|template\s+for|manuscript|sample\b|article\s+type|"
    r"page\s+\d+\s+of|intechopen|submitted|preprint)",
    re.I)
_DIGITONLY_LINE = re.compile(r"^[\d\s\-–—.,;:()\[\]{}]+$")


def _usable_title(s):
    s = (s or "").strip()
    if not s or s.lower() in _TITLE_BAD:
        return None
    s = _WORD_PREFIX_RE.sub("", s).strip()
    if not s or s.lower() in _TITLE_BAD:
        return None
    s = _FN_ZLIB_RE.sub("", s).strip()   # 剥 "(Z-Library)" 等书库尾巴
    if not s or s.lower() in _TITLE_BAD:
        return None
    # 封面大字号行有时把标题重复两遍（如 "Advanced Computing ... Advanced Computing ..."）
    half = len(s) // 2
    if len(s) >= 24 and s[:half].strip() == s[half:].strip():
        s = s[:half].strip()
    if _JUNK_TITLE_RE.search(s):
        return None
    words = [w for w in s.split() if re.search(r"[A-Za-z]", w)]
    cjk_n = len(re.findall(r"[\u4e00-\u9fff]", s))
    # 有效标题：≥2 个拉丁词，或 ≥4 个连续拉丁字母，或 ≥4 个汉字（支持纯中文标题，如学位论文/中文期刊）
    if len(words) < 2 and not re.search(r"[A-Za-z]{4,}", s) and cjk_n < 4:
        return None
    if _DIGITONLY_LINE.match(s):
        return None
    return s


def _first_page_title(text):
    """Conservative first-page title heuristic: the first plausible prose line."""
    if not text:
        return None
    for line in text[:3000].split("\n")[:14]:
        l = " ".join(line.split())
        if not (10 <= len(l) <= 320):
            continue
        if _HEAD_SKIP_RE.match(l) or _DIGITONLY_LINE.match(l):
            continue
        words = [w for w in l.split() if re.search(r"[A-Za-z]", w)]
        cjk_n = len(re.findall(r"[\u4e00-\u9fff]", l))
        if len(words) >= 2 or re.search(r"[A-Za-z]{4,}", l) or cjk_n >= 6:
            return l
    return None


def _clean_authors(s):
    if not s:
        return None
    s = re.sub(r"\s+", " ", s).strip().strip(".,;:")
    if not s or s.lower() in _AUTHOR_BAD or _AUTHOR_JUNK_RE.match(s):
        return None
    return s or None


def _looks_production_author(author, page1, stem):
    """判断 PDF /Author 是否为排版/制作信息（而非作者）。

    判据（保守，宁可漏判不可错判）：形如单个 "姓, 名"（如 "Smith, John"，占位示例），
    且首页出现 "et al" / " & " 或文件名带 "和"/"&" 等多作者信号。
    实测案例：某 Nature 系 PDF 的 /Author 是排版员，导致库内作者字段错误，
    进而使"引文库内匹配"的作者+年份规则失效。"""
    a = (author or "").strip()
    if not a or not _PROD_AUTHOR_RE.match(a):
        return False
    p1 = page1 or ""
    multi = (re.search(r"\bet\s+al\b", p1, re.I) is not None
             or " & " in p1
             or re.search(r"[和&]", stem or "") is not None)
    return bool(multi)


def _clean_year(value):
    try:
        y = int(value)
    except (TypeError, ValueError):
        return None
    if 1900 <= y <= datetime.now().year + 1:
        return y
    return None


_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)")
_ARXIV_RE = re.compile(r"(?:arxiv\.org/(?:abs|pdf)/|arxiv:\s*)(\d{4}\.\d{4,5})", re.I)

# ---- 文件名命名习惯解析（Zotero / 下载站 / 中文习惯） ----
# "Author - YYYY - Title.pdf"（Zotero 导出 / 常规下载站）
_FN_AUTHOR_YEAR_RE = re.compile(
    r"^(?P<author>.+?)\s*-\s*(?P<year>(?:19|20)\d{2})\s*-\s*(?P<title>.+)$")
# 尾巴 "(Z-Library)" / "(z-library.sk, 1lib.sk, z-lib.sk)"
_FN_ZLIB_RE = re.compile(r"\s*\([^()]*z[-_ ]?lib[^()]*\)\s*$", re.I)
# 尾巴 "(作者1, 作者2)"（下载站书库命名，如 "(Ashim Kumar Bain, Prem Chand)"）
_FN_TRAIL_AUTHORS_RE = re.compile(r"\s*\([^()]*,[^()]*\)\s*$")


def _filename_title(stem):
    """从文件名提取标题：剥 '作者 - 年份 - ' 前缀、(Z-Library) 与 (作者1,作者2) 尾巴；
    中文习惯 '作者-标题'（无年份）且标题部分以汉字为主时同样拆分。"""
    t = stem.strip()
    m = _FN_AUTHOR_YEAR_RE.match(t)
    if m:
        t = m.group("title")
    else:
        parts = t.split("-", 1)
        if len(parts) == 2:
            a, tt = parts[0].strip(), parts[1].strip()
            if (tt and len(re.findall(r"[\u4e00-\u9fff]", tt)) >= 6
                    and a and len(a) <= 20):
                t = tt
    t = _FN_ZLIB_RE.sub("", t)
    t = _FN_TRAIL_AUTHORS_RE.sub("", t)
    t = re.sub(r"^[\s\-_]+|[\s\-_]+$", "", t)
    return t or stem.strip()


def _filename_author(stem):
    """从文件名提取作者（保守）：'作者 - 年份 - 标题'、中文 '作者-标题'、
    '(作者1, 作者2)'（下载站书库）、'(作者)'（中文单作者）。"""
    m = _FN_AUTHOR_YEAR_RE.match(stem)
    if m:
        a = re.sub(r"\s+", " ", m.group("author").strip())
        return a or None
    parts = stem.split("-", 1)
    if len(parts) == 2:
        a, t = parts[0].strip(), parts[1].strip()
        if (t and len(re.findall(r"[\u4e00-\u9fff]", t)) >= 6 and a and len(a) <= 20):
            return a
    s = _FN_ZLIB_RE.sub("", stem)                      # 先剥书库尾巴
    m2 = re.search(r"\(\s*([^()]*,[^()]*)\s*\)\s*$", s)   # "(作者1, 作者2)"
    if m2:
        names = [n.strip().strip("，,;") for n in m2.group(1).split(",") if n.strip()]
        if names and all(2 <= len(n) <= 40 for n in names):
            return "; ".join(names[:6])
    m3 = re.search(r"\(\s*([\u4e00-\u9fff]{2,6})\s*\)", s)   # "(赵巍胜)"
    if m3:
        return m3.group(1)
    return None


# ── 书 / 出版社（离线）────────────────────────────────────────────────────
# 期刊槽位（journal）对书没有意义：书没有刊名，硬套就是「期刊未记录」；正版电子书的
# 版权页（© 年份 / ISBN / 出版社）又常常不在首页，而第 2–3 页。所以书单独一套字段：
# doc_type = book / book_chapter + publisher，渲染时「期刊」槽位改成出版社。
# 判据保守（宁可漏标也不乱标）：文件名带 Z-Library/LibGen 标记，或版权页出现 ISBN。
_ISBN_RE = re.compile(r"\bISBN(?:-1[03])?\s*[:：]?\s*(?:97[89][-\s]?)?\d[\d\-\s]{8,16}[\dXx]\b", re.I)
_BOOK_FILE_RE = re.compile(
    r"\((?:z-library|z-lib(?:rary)?\.org|libgen|annas-archive)\)|\[z-library\]", re.I)
_KNOWN_PUBLISHERS = (
    "Springer Nature", "Springer-Verlag", "Springer", "Wiley-VCH", "Wiley", "Elsevier",
    "Cambridge University Press", "Oxford University Press", "CRC Press", "Taylor & Francis",
    "World Scientific", "Academic Press", "McGraw-Hill", "Pearson", "De Gruyter",
    "IOP Publishing", "IEEE Press", "Woodhead Publishing", "Artech House", "Butterworth-Heinemann",
    "机械工业出版社", "科学出版社", "电子工业出版社", "人民邮电出版社", "化学工业出版社",
    "高等教育出版社", "清华大学出版社", "国防工业出版社", "北京大学出版社",
)
_PUB_LINE_RE = re.compile(
    r"(?:©|\(c\)|copyright)\s*(?:19|20)\d{2}\s+(?:by\s+)?(?P<p>[A-Z][\w&.,'’\- ]{2,60}?"
    r"(?:Verlag|Press|Publishing|Publications|GmbH|KGaA|Inc\.?|Ltd\.?|Limited|House|Wiley|Springer|Elsevier))",
    re.I)


def _looks_like_book(path, probe, page_span=None, journal=None, doi=None):
    """书的判据（保守）：文件名带 Z-Library/LibGen 标记、版权页出现 ISBN，或
    「跨度 ≥120 页 + 既无刊名也无 DOI」（书/手册/学位论文那类长文档）。

    第三条是为「PDF 已经不在了、只剩库里分块」的老库留的：文件不在就不能重读，
    但 chunk 的页码跨度还在（实测：Seidel 2016 的 249 页、Wiley 教材 321 页）。
    """
    if _BOOK_FILE_RE.search(Path(str(path)).stem):
        return True
    text = str(probe or "")[:12000]
    if _ISBN_RE.search(text):
        return True
    span = 0
    try:
        span = int(page_span or 0)
    except (TypeError, ValueError):
        span = 0
    if span >= 120 and not str(journal or "").strip() and not str(doi or "").strip():
        return True
    return False


def _year_from_copyright(probe):
    """版权页年份（© 2017 / Copyright 2017）：书只在版权页上写年份，正文没有。"""
    m = re.search(r"(?:©|\(c\)|copyright)\s*(19|20)\d{2}", str(probe or ""), re.I)
    if not m:
        return None
    return _clean_year(m.group(0)[-4:]) or None


def _publisher_from_text(scope):
    """出版社：先认品牌名白名单（Springer / Wiley-VCH / 机械工业出版社…），再退到版权行的
    「© 2017 <Xxx> Verlag/Press」写法；认不出就空着——期刊槽位宁缺不猜。"""
    probe = str(scope or "")[:12000]
    low = probe.lower()
    for name in _KNOWN_PUBLISHERS:
        if name.lower() in low:
            return name
    m = _PUB_LINE_RE.search(probe)
    if m:
        return _journal_sane(m.group("p"))       # 同一把闸门：URL/占位词/过长一律弃用
    return None


def _book_meta(path, scope, pdf_meta=None, page_span=None, journal=None, doi=None):
    """(doc_type, publisher)：书 → ('book'/'book_chapter', 出版社或 None)；非书 → (None, None)。"""
    front = str((pdf_meta or {}).get("_front_text") or "")
    probe = front + "\n" + str(scope or "")
    if not _looks_like_book(path, probe, page_span=page_span, journal=journal, doi=doi):
        return None, None
    xmp = str((pdf_meta or {}).get("_xmp") or "")
    chapterish = bool(re.search(r"<(?:prism:aggregationType|dc:type)>\s*book-?chapter",
                                xmp, re.I))
    return ("book_chapter" if chapterish else "book"), _publisher_from_text(probe)


def _keep_nonempty(new, old):
    """新值为 None/空串时保留旧值 —— 权威元数据不在 PDF 正文里。

    Crossref 的 journal、Zotero 的 doi/journal/publisher 都只存在库里；rebuild / 重解析会重跑
    extract_meta，不合并就会把它们洗成 NULL（实测：一次强制重灌把 Example Journal A / Example Journal B
    三个期刊名全抹掉）。新值非空时仍允许覆盖 —— 那正是重解析/纠错的目的。
    """
    if new is None:
        return old
    if isinstance(new, str) and not new.strip():
        return old
    return new


def _venue_label(doc_type, journal, publisher):
    """「期刊」槽位该写什么：期刊论文 → 刊名；书 → 出版社（没有就写「图书」）；其余 → None。"""
    jr = str(journal or "").strip()
    if jr:
        return jr
    pub = str(publisher or "").strip()
    if doc_type == "book":
        return pub or "图书"
    if doc_type == "book_chapter":
        return pub or "图书章节"
    return None


# ── 期刊名抽取（离线）────────────────────────────────────────────────────────
# journal 列以前只有 Zotero 迁移会填，kb_ingest 建的库一律 NULL → 参考文献只能写
# 「期刊未记录」，引用标签退化成「作者 · 年份」（用户实测反馈：「只给了原文，没给期刊、
# 年份信息，也没在信息中看到哪个是引文带来的」）。这里只认三条**高置信**线索：
# XMP 的 prism:publicationName、PDF /Subject 的「刊名, doi:…」前缀、首页/文档头部的
# 「刊名 卷, 页 (年). DOI …」引证行。抓不到就留给 cmd_meta_fix 用 Crossref 补权威值 ——
# 宁可空着也不猜一个刊名。
_JOURNAL_JUNK_RE = re.compile(
    r"^(?:unknown|untitled|none|microso|word|latex|acrobat|pdf ?xmp|submitted|preprint|"
    r"vol\.?\s|no\.?\s|pp?\.?\s|iss\.?\s|physics|condensed matter|materials science)\b", re.I)
# 「Example Journal, doi:10.5555/…」/「Example Journal 2, https://doi.org/…」
_JOURNAL_SUBJECT_RE = re.compile(
    r"^(?P<j>[A-Z][^,;:]{2,60}?)\s*[,;]\s*(?:doi:|https?://(?:dx\.)?doi\.org/)", re.I)
_JOURNAL_XMP_RE = re.compile(
    r"<(?:prism:publicationName|pdfx:journalTitle)>\s*([^<]{2,120}?)\s*</", re.I)
# 「Example Journal 58, 095504 (2019). DOI 10.5555/…」（md/LaTeX 转换稿的引证行）
_JOURNAL_CITE_RE = re.compile(
    r"(?P<j>[A-Z][A-Za-z&.\-:' ]{2,60}?)\.?\s+\d+\s*,\s*[\w.\-]+"
    r"(?:\s*\(\s*(?:19|20)\d{2}\s*\))?\.?\s*(?:DOI|doi)\s*:?\s*10\.\d{4,9}/")


def _journal_sane(name):
    """期刊名合理性闸门：过短/过长、URL、带 doi 串、明显不是刊名的元数据一律弃用。"""
    s = re.sub(r"<[^>]{1,80}>", " ", str(name or ""))
    s = re.sub(r"\s+", " ", s).strip(" .,;:·-—")
    if not (3 <= len(s) <= 90):
        return None
    if s.count(" ") > 14 or re.match(r"^https?://", s, re.I):
        return None
    if re.search(r"\bdoi\b\s*:|\bdoi\.org\b", s, re.I):
        return None
    if _JOURNAL_JUNK_RE.match(s):
        return None
    if not re.search(r"[A-Za-z\u4e00-\u9fff]{2}", s):
        return None
    return s


def _journal_from_meta(pdf_meta):
    """PDF 自带的元数据：/Subject 的「刊名, doi:…」前缀 或 XMP 的 prism:publicationName。"""
    meta = pdf_meta or {}
    m = _JOURNAL_SUBJECT_RE.match(str(meta.get("subject") or "").strip())
    if m:
        j = _journal_sane(m.group("j"))
        if j:
            return j
    xmp = str(meta.get("_xmp") or "")
    if xmp:
        m = _JOURNAL_XMP_RE.search(xmp)
        if m:
            j = _journal_sane(m.group(1))
            if j:
                return j
    return None


def _journal_from_text(scope):
    """首页/文档头部的引证行（刊名 + 卷 + 页 + 年 + DOI 同行出现）。

    只看前 30 行：PDF 的 scope 是首页、md/txt 的 scope 是开头 3000 字，都不含参考文献表，
    因此不会抓到「别人论文的刊名」。
    """
    for line in str(scope or "").splitlines()[:30]:
        if "doi" not in line.lower():
            continue
        m = _JOURNAL_CITE_RE.search(line)
        if m:
            j = _journal_sane(m.group("j"))
            if j:
                return j
    return None


def extract_meta(path, text, pdf_meta=None):
    title = authors = journal = doi = None
    year = None
    page1 = ""
    if pdf_meta:
        title = _usable_title(pdf_meta.get("title"))
        authors = _clean_authors(pdf_meta.get("author"))
        # 年份不取 creationDate：PDF 被重新编码时该日期是"文件生成时间"而非出版年份（实测 2018 文献被误取 2026）。
        # 年份一律从首页/正文前段提取（下方 year 回退逻辑），并经过 _clean_year 合理性校验。
        page1 = pdf_meta.get("_page1_text") or ""
        if not title:
            ft = _usable_title(pdf_meta.get("_page1_title"))
            if ft and not _HEAD_SKIP_RE.match(ft) and not _JUNK_TITLE_RE.search(ft):
                title = ft
    if not title:
        title = _first_page_title(page1 or text)
    stem = Path(path).stem
    if not title:
        # 文件名回退：剥 '作者 - 年份 - ' 前缀与 (Z-Library)/(作者1,作者2) 尾巴，兼容中文 '作者-标题'
        title = _usable_title(_filename_title(stem)) or stem
    if authors and _looks_production_author((pdf_meta or {}).get("author"), page1, stem):
        # PDF /Author 是排版/制作人员（形如 "Smith, John" 的单人姓名）：弃用，交给下面的文件名回退
        authors = None
    if not authors:
        # 作者回退：文件名 '作者 - 年份 - 标题' / 中文 '作者-标题' / '(作者1,作者2)' / '(作者)'（保守）
        authors = _filename_author(stem)
    if title and len(title.split()) < 3 and len(title) <= 24:
        # 短/过泛标题偏好更长候选（如 pdf_meta 只剩期刊名 "Carbon"，文件名有完整标题）
        ft2 = _usable_title(_filename_title(stem))
        if ft2 and len(ft2.split()) >= 3 and len(ft2) > len(title):
            title = ft2

    # Identifier extraction, scoped to the title page and stopping at the
    # bibliography: a DOI here is the paper's own, not a reference's.
    scope = page1 or text[:3000]
    m = re.search(r"\breferences\b|\bbibliography\b", scope, re.I)
    if m:
        scope = scope[:m.start()]
    md = re.search(r"doi:\s*(10\.\d{4,9}/[-._;()/:A-Za-z0-9]+)", scope, re.I) or _DOI_RE.search(scope)
    if md:
        doi = md.group(1).rstrip(".,;")
    if not doi:
        # XMP 兜底：出版商 PDF 常把 DOI 只放在 XMP（dc:identifier / prism:doi / pdfx 等）。
        # 放在首页文本之后、arXiv 之前——XMP 是文档自身的元数据，不会像"全篇搜索"那样
        # 命中参考文献里别人的 DOI。
        xmp = (pdf_meta or {}).get("_xmp") or ""
        if xmp:
            mx = _DOI_RE.search(xmp)
            if mx:
                doi = mx.group(1).rstrip(".,;")
    if not doi:
        ma = _ARXIV_RE.search(page1 or text[:3000])
        if ma:
            doi = "10.48550/arXiv." + ma.group(1)
    # 期刊名：离线三线索（PDF 元数据 → XMP → 引证行）。抓不到就留空，交给 cmd_meta_fix。
    if not journal:
        journal = _journal_from_meta(pdf_meta) or _journal_from_text(scope)
    # 书：版权页（© 年份 / ISBN / 出版社）在第 2–3 页 —— read_first_page 把这两页放进
    # _front_text；全量入库时 pdf_meta 里没有 _front_text，就读正文开头。书的年份必须在
    # 版权页上找，否则会落到文件名/creationDate 上或干脆没有（用户实测：书 → 年份未记录）。
    front = str((pdf_meta or {}).get("_front_text") or "")
    if _looks_like_book(path, front or text[:12000]):
        scope = (front + "\n" + scope) if front else (text[:6000] + "\n" + scope)
    # ---- 年份级联（优先级从可靠到兜底）----
    # ① 文件名年份（Zotero 命名习惯最可靠，如 "Kirkland - 2020 - ..."）
    if year is None:
        my = _FN_AUTHOR_YEAR_RE.match(stem)
        if my:
            year = _clean_year(my.group("year"))
    # ② 正文上下文年份（© / Copyright / Vol / ISSN / received 等日期语境的年份优先）
    if year is None:
        ctx = re.search(
            r"(?:©|\(c\)|copyright|vol(?:ume)?\.?|issn|isbn|received|accepted|published)\b"
            r"[^\n]{0,60}?\b(19|20)\d{2}", scope, re.I)
        if ctx:
            year = _clean_year(ctx.group(1))
    # ③ 括号年份（(2008) / [2008]，常见于期刊页眉/引证信息）
    if year is None:
        yp = re.search(r"[\(\[]\s*(19|20)\d{2}\s*[\)\]]", scope)
        if yp:
            year = _clean_year(yp.group(1))
    # ④ 首个裸年份（最后手段）
    if year is None:
        my2 = re.search(r"\b(19|20)\d{2}\b", scope)
        year = _clean_year(my2.group(0)) if my2 else None
    # ⑤ 过老的裸年份通常是正文引述（如 "in 1971 Leon Chua..."），用 creationDate 修正
    #    （仅当 creationDate 落在合理年代，避免重编码日期污染）
    if year is not None and year < 1990:
        cd = _creation_year(pdf_meta)
        if cd is not None and cd >= 1990:
            year = cd
    # ⑥ 完全无年份信号时 creationDate 兜底（书籍/扫描件无文字年份时；容忍重编码风险）
    if year is None:
        year = _creation_year(pdf_meta)
    return title, authors, year, journal, doi


def read_first_page(path):
    """元数据刷新专用的轻量读取：只取首页文本 + PDF 元数据 + XMP，不做全文解析、
    不做上标角标转写（那些只影响正文与引文解析）。

    为什么可行：extract_meta 的标识符/年份/标题判据全部落在 `scope = page1` 与 pdf_meta 上
    （文件名年份、© / Vol / ISSN 上下文年份、括号年份、裸年份都取 scope）。因此元数据结果与
    全量解析一致，而成本从约 0.3–1 s/篇 降到约 90 ms/篇（实测 312 篇 28–30 s）。

    非 PDF、首页无文本层、或读取异常时**退回** read_document()，保证行为不退化。"""
    p = Path(path)
    if p.suffix.lower() != ".pdf":
        return read_document(path)
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(str(p))
        try:
            meta = dict(doc.metadata or {})
            page1 = doc[0].get_text() if len(doc) else ""
            if not page1.strip():
                doc.close()
                return read_document(path)
            meta["_page1_text"] = page1
            meta["_page1_title"] = _largest_font_title(doc[0]) if len(doc) else None
            # 版权页（© 年份 / ISBN / 出版社）不在首页：书的判别与年份靠第 2–3 页。
            # 只多读两页，成本可忽略；非 PDF/读不出来时就是空串，行为不变。
            try:
                front = "\n".join(doc[i].get_text() for i in (1, 2) if i < len(doc))
            except Exception:                                # noqa: BLE001
                front = ""
            meta["_front_text"] = front
            try:
                meta["_xmp"] = doc.get_xml_metadata() or ""
            except Exception:
                meta["_xmp"] = ""
            return page1, meta
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception:
        return read_document(path)


def _creation_year(pdf_meta):
    """从 PDF creationDate 提取年份（仅作兜底，不作首选）。"""
    try:
        m = re.search(r"(?:D:)?(19|20)\d{2}", (pdf_meta or {}).get("creationDate") or "")
        if m:
            return _clean_year(m.group(0)[-4:])
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- storage


def connect(kb_root):
    root = Path(os.path.expanduser(str(kb_root if kb_root not in (None, "") else resolve_kb_root(None))))
    root.mkdir(parents=True, exist_ok=True)
    db_file = root / "kb.sqlite"
    created = not db_file.exists()
    try:
        timeout = max(0.0, float(os.environ.get("KB_SQLITE_TIMEOUT", "30") or 30))
    except (TypeError, ValueError):
        timeout = 30.0
    db = sqlite3.connect(str(db_file), timeout=timeout)
    db.row_factory = sqlite3.Row
    # 库级元信息（key/value）：目前只存 embed = {model, dim}。用 IF NOT EXISTS 建表，
    # 不需要升 SCHEMA_VERSION，也不会动老库的数据。
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    info = _migrate(db, created)
    info["db"] = str(db_file.resolve())
    _LAST_CONNECT.update(info)
    if not info["logged"]:
        _log_migration(info)
        info["logged"] = True
    if os.environ.get("KB_SQLITE_WAL") == "1":   # 可选 WAL：同步 .kb 目录时保持默认 DELETE 模式更安全
        try:
            db.execute("PRAGMA journal_mode=WAL")
        except Exception:
            pass
    return db


def _log_migration(info):
    """迁移/建库日志。走 stderr：引擎 stdout 是 JSON 协议线，不能混入日志。"""
    if info["created"]:
        _log("[kb-rag] 知识库已创建（schema v%s）: %s" % (info["to_version"], info.get("db")))
    elif info["from_version"] != info["to_version"]:
        _log("[kb-rag] 知识库已自动迁移 v%s -> v%s：%s" % (
            info["from_version"], info["to_version"], "、".join(info["actions"]) or "无"))
        if info.get("backfilled_keys"):
            _log("[kb-rag] 已按 Zotero 存储路径回填 %d 个 zotero_key" % info["backfilled_keys"])
    elif info.get("backfilled_keys"):
        _log("[kb-rag] 已按 Zotero 存储路径回填 %d 个 zotero_key" % info["backfilled_keys"])


def _log(msg):
    try:
        print(msg, file=sys.stderr, flush=True)
    except Exception:
        pass


# ---------------------------------------------------------------- data root / shared paths
#
# One machine keeps one default kb.sqlite and one model cache.  The shared
# pointer lives in the user configuration directory (not in a workspace), so
# DSH, MCP and CLI resolve the same files:
#
#   %LOCALAPPDATA%\kb-rag\config.json          (Windows)
#   ${XDG_CONFIG_HOME:-~/.config}/kb-rag/config.json  (POSIX; macOS uses ~/.config)
#
# Priority for the KB root:
#   explicit kb_root > KB_RAG_ROOT > config.kb_root > <config.data_root>\kb > recommended default
# Priority for the Hugging Face cache:
#   HF_HUB_CACHE > HUGGINGFACE_HUB_CACHE > HF_HOME/hub > config.hf_hub_cache
#   > <config.data_root>\models\huggingface\hub
#
# A missing config is created lazily by the first real engine command (and by
# MCP/DSH startup) using the recommended data root.  `root show` never writes.
# Existing workspace `.kb` directories are deliberately not scanned or merged;
# old users keep access through kb_root / KB_RAG_ROOT / config.kb_root.

ROOT_CONFIG_VERSION = 1
_ROOT_CONFIG_FIELDS = ("data_root", "kb_root", "hf_hub_cache")


def _root_config_path():
    override = str(os.environ.get("KB_RAG_CONFIG") or "").strip()
    if override:
        return Path(os.path.expanduser(override))
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "kb-rag" / "config.json"
    xdg = str(os.environ.get("XDG_CONFIG_HOME") or "").strip()
    base = Path(os.path.expanduser(xdg)) if xdg else Path.home() / ".config"
    return base / "kb-rag" / "config.json"


def _windows_fixed_drives(platform=None, drive_type=None, disk_usage=None, is_dir=None):
    """Return [(root, free_bytes)] for fixed local drives on Windows.

    Kept as a tiny seam: tests on non-Windows (or on a machine with no spare
    drive) can inject the drive-type/usage probes instead of touching real
    disks. Production callers pass nothing and use the Win32 drive type.
    """
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return []
    out = []
    if drive_type is None:
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
            kernel32.GetDriveTypeW.restype = ctypes.c_uint
            drive_type = kernel32.GetDriveTypeW
        except Exception:
            return []
    usage = disk_usage or shutil.disk_usage
    isdir = is_dir or os.path.isdir
    DRIVE_FIXED = 3
    for code in range(ord("A"), ord("Z") + 1):
        root = "%s:\\" % chr(code)
        try:
            if drive_type(root) != DRIVE_FIXED:
                continue
            if not isdir(root):
                continue
            free = usage(root).free
            if free >= 2 * 1024 ** 3:
                out.append((root, int(free)))
        except Exception:
            continue
    return out


def _recommended_data_root():
    """Recommended default data root (Windows: largest non-system fixed drive)."""
    if sys.platform == "win32":
        system_drive = (os.environ.get("SystemDrive") or "C:").strip().rstrip("\\/").rstrip(":").lower() + ":"
        candidates = [(root, free) for root, free in _windows_fixed_drives()
                      if root.rstrip("\\/").lower() != system_drive
                      and int(free) >= 2 * 1024 ** 3]
        if candidates:
            # Deterministic tie-break: larger free space, then drive letter.
            root, _free = max(candidates, key=lambda item: (item[1], item[0].lower()))
            return Path(root) / "kb-rag-data"
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "kb-rag" / "data"
    return Path.home() / "kb-rag-data"


def _load_root_config():
    """Return (config_dict, exists, error_message).  Invalid files are reported, never fatal."""
    path = _root_config_path()
    if not path.exists():
        return {}, False, ""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("top-level JSON must be an object")
        ver = raw.get("version", ROOT_CONFIG_VERSION)
        if isinstance(ver, bool) or ver != ROOT_CONFIG_VERSION:
            raise ValueError("unsupported version %r (expected %d)" % (ver, ROOT_CONFIG_VERSION))
        return raw, True, ""
    except Exception as exc:                                  # noqa: BLE001
        return {}, True, "%s: %s" % (type(exc).__name__, exc)


def _write_root_config(cfg):
    path = _root_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": ROOT_CONFIG_VERSION}
    for key in _ROOT_CONFIG_FIELDS:
        value = cfg.get(key)
        if isinstance(value, str) and value.strip():
            payload[key] = value.strip()
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    os.replace(str(tmp), str(path))
    return payload


def _root_path_value(raw, base_dir=None):
    """Normalise a path from config/request; empty or non-string -> ''."""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    p = Path(os.path.expanduser(raw.strip()))
    if not p.is_absolute():
        p = Path(base_dir or Path.cwd()) / p
    return str(p.resolve())


def _root_settings(explicit_kb_root=None, auto_init=False):
    """Resolve config, data root, KB root and HF cache without side effects unless auto_init."""
    if explicit_kb_root is not None and not isinstance(explicit_kb_root, str):
        raise TypeError("kb_root must be a string path")
    cfg_path = _root_config_path()
    cfg, exists, err = _load_root_config()
    warnings = []
    created = False
    if err:
        warnings.append("配置文件无法解析，未覆盖该文件，按未配置处理：" + err)
    if not exists:
        if auto_init:
            try:
                _write_root_config({"data_root": str(_recommended_data_root())})
                created = True
                cfg, exists, err = _load_root_config()
            except Exception as exc:                          # noqa: BLE001
                warnings.append("无法写入配置文件，使用推荐默认值：" + "%s: %s" % (type(exc).__name__, exc))
    data_root_cfg = _root_path_value(cfg.get("data_root"), cfg_path.parent) if cfg else ""
    recommended = None

    def recommended_root():
        # Existing configs must not probe every drive just to report a fallback
        # that is not used. Compute the recommendation only when needed.
        nonlocal recommended
        if recommended is None:
            recommended = str(_recommended_data_root())
        return recommended

    data_root = data_root_cfg or recommended_root()
    data_root_source = "config:data_root" if data_root_cfg else "recommended"

    explicit = str(explicit_kb_root).strip() if isinstance(explicit_kb_root, str) else ""
    env_root = str(os.environ.get("KB_RAG_ROOT") or "").strip()
    if explicit:
        kb_root, kb_root_source = _root_path_value(explicit), "explicit"
    elif env_root:
        kb_root, kb_root_source = _root_path_value(env_root), "env:KB_RAG_ROOT"
    elif cfg and _root_path_value(cfg.get("kb_root"), cfg_path.parent):
        kb_root, kb_root_source = _root_path_value(cfg.get("kb_root"), cfg_path.parent), "config:kb_root"
    elif data_root_cfg:
        kb_root, kb_root_source = str(Path(data_root_cfg) / "kb"), "config:data_root"
    else:
        kb_root, kb_root_source = str(Path(data_root) / "kb"), "recommended"

    env_hub = (os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or "").strip()
    env_home = str(os.environ.get("HF_HOME") or "").strip()
    if env_hub:
        hf_hub_cache = _root_path_value(env_hub)
        hf_source = "env:HF_HUB_CACHE" if (os.environ.get("HF_HUB_CACHE") or "").strip() else "env:HUGGINGFACE_HUB_CACHE"
    elif env_home:
        hf_hub_cache = str(Path(_root_path_value(env_home)) / "hub")
        hf_source = "env:HF_HOME"
    elif cfg and _root_path_value(cfg.get("hf_hub_cache"), cfg_path.parent):
        hf_hub_cache = _root_path_value(cfg.get("hf_hub_cache"), cfg_path.parent)
        hf_source = "config:hf_hub_cache"
    elif data_root_cfg:
        hf_hub_cache = str(Path(data_root_cfg) / "models" / "huggingface" / "hub")
        hf_source = "config:data_root"
    else:
        hf_hub_cache = str(Path(recommended_root()) / "models" / "huggingface" / "hub")
        hf_source = "recommended"

    return {
        "config_path": str(cfg_path),
        "config_exists": exists,
        "config": cfg or None,
        "config_error": err or None,
        "created": created,
        "data_root": data_root,
        "data_root_source": data_root_source,
        "recommended_data_root": recommended,
        "kb_root": kb_root,
        "kb_root_source": kb_root_source,
        "hf_hub_cache": hf_hub_cache,
        "hf_hub_cache_source": hf_source,
        "warnings": warnings,
    }


def _apply_model_cache_env():
    """Pin HF_HUB_CACHE to the configured data root before hub/sentence-transformers import.

    Explicit env vars always win.  With no config (e.g. a legacy caller or an
    import-only test) nothing is written and huggingface_hub's own default stands.
    """
    if any((os.environ.get(k) or "").strip() for k in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME")):
        return
    settings = _root_settings(auto_init=False)
    if settings["hf_hub_cache_source"].startswith("config:"):
        os.environ["HF_HUB_CACHE"] = settings["hf_hub_cache"]


def resolve_kb_root(explicit=None, auto_init=True):
    """Single source of truth for the default KB root used by every command."""
    settings = _root_settings(explicit_kb_root=explicit, auto_init=auto_init)
    return settings["kb_root"]


def _ensure_root_runtime():
    """Called once by CLI/MCP daemons: create the shared pointer if missing, then pin cache env."""
    settings = _root_settings(auto_init=True)
    _apply_model_cache_env()
    return settings


def cmd_root(req):
    """Inspect or edit the shared data-root pointer (show / init / ensure / set)."""
    action = str((req or {}).get("action") or "show").strip().lower()
    cfg_path = _root_config_path()
    requested = (req or {}).get("data_root")
    if action == "show":
        info = _root_settings(auto_init=False)
        info["ok"] = True
        return info
    if action in ("init", "ensure"):
        cfg, exists, err = _load_root_config()
        if exists and err:
            return {"ok": False, "error": "配置文件无法解析，未覆盖：" + err,
                    "config_path": str(cfg_path), **_root_settings(auto_init=False)}
        if exists:
            info = _root_settings(auto_init=False)
            info.update({"ok": True, "created": False})
            info["note"] = "已存在配置，未修改。"
            return info
        if action == "init" and req.get("interactive") is True and not requested and sys.stdin.isatty():
            rec = str(_recommended_data_root())
            try:
                sys.stderr.write("数据根 [直接回车使用 %s]：" % rec)
                sys.stderr.flush()
                answer = sys.stdin.readline().strip()
                if answer:
                    requested = answer
            except Exception:
                requested = None
        if (req or {}).get("data_root") is not None and not (isinstance(requested, str) and requested.strip()):
            return {"ok": False, "error": "data_root 必须是非空路径"}
        chosen = _root_path_value(requested) if requested else str(_recommended_data_root())
        try:
            cfg_new = _write_root_config({"data_root": chosen})
        except Exception as exc:                              # noqa: BLE001
            return {"ok": False, "error": "写入配置失败：%s: %s" % (type(exc).__name__, exc),
                    "config_path": str(cfg_path)}
        info = _root_settings(auto_init=False)
        info.update({"ok": True, "created": True, "config": cfg_new})
        info["note"] = "已写入共享数据根配置：" + info["data_root"]
        return info
    if action == "set":
        if not isinstance(req, dict) or not any(k in req for k in _ROOT_CONFIG_FIELDS):
            return {"ok": False, "error": "root set 至少需要 data_root / kb_root / hf_hub_cache 之一"}
        cfg, exists, err = _load_root_config()
        if exists and err:
            return {"ok": False, "error": "配置文件无法解析，未覆盖：" + err,
                    "config_path": str(cfg_path)}
        new_cfg = dict(cfg or {})
        changed = []
        for key in _ROOT_CONFIG_FIELDS:
            if key not in req:
                continue
            value = req.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                if key in new_cfg:
                    new_cfg.pop(key, None)
                    changed.append(key)
                continue
            if not isinstance(value, str):
                return {"ok": False, "error": "%s 必须是字符串路径" % key}
            new_cfg[key] = _root_path_value(value)
            changed.append(key)
        if "data_root" not in new_cfg:
            new_cfg["data_root"] = str(_recommended_data_root())
        try:
            saved = _write_root_config(new_cfg)
        except Exception as exc:                              # noqa: BLE001
            return {"ok": False, "error": "写入配置失败：%s: %s" % (type(exc).__name__, exc),
                    "config_path": str(cfg_path)}
        info = _root_settings(auto_init=False)
        info.update({"ok": True, "created": not exists, "saved": saved, "changed": changed})
        info["note"] = ("已更新：" + "、".join(changed)) if changed else "没有改动。"
        return info
    return {"ok": False, "error": "未知 root action：%s（支持 show / init / ensure / set）" % action,
            "config_path": str(cfg_path)}


# No import-time env mutation: `root show` must report the caller's real env.
# Model loaders / CLI main / MCP daemon call `_apply_model_cache_env()` at runtime.


def _migrate(db, created):
    """版本化迁移：PRAGMA user_version 门控，幂等，纯加法优先。

    - 首次建库：一次建全表/索引并写版本号（不残留半状态）。
    - 旧库升级：v0 -> v1 补齐缺失表/列，回填 zotero_key，清理孤儿向量。
    - 未来破坏性变更：新增 `if cur < N` 迁移块（重建表），见 docs/MIGRATION.md §4。
    返回迁移说明：{created, from_version, to_version, actions, backfilled_keys}。
    """
    cur = db.execute("PRAGMA user_version").fetchone()[0] or 0
    info = {"created": created, "from_version": cur, "to_version": SCHEMA_VERSION,
            "actions": [], "backfilled_keys": 0, "logged": False}
    if created:
        # 首次建库：一次建全表 + 索引，写版本号
        db.executescript(SCHEMA)
        db.execute("PRAGMA user_version = %d" % SCHEMA_VERSION)
        db.commit()
        info["actions"].append("create_full_schema")
        return info
    # v0 -> v1：旧版（1.0.x ~ 1.4.x）库，补齐缺失的表/列
    if cur < 1:
        db.executescript(SCHEMA)                     # 幂等：缺的表/索引补齐，已存在的不动
        try:
            db.execute("ALTER TABLE docs ADD COLUMN zotero_key TEXT")
            info["actions"].append("add docs.zotero_key")
        except sqlite3.OperationalError as ex:
            if "duplicate column" not in str(ex):
                raise                                 # 锁冲突等真实错误上抛，勿静默吞
        db.execute("PRAGMA user_version = 1")
    # v1 -> v2：chunks 段落定位列（旧数据为 NULL，重入库后才有段号）
    if cur < 2:
        for col in ("para_start", "para_end"):
            try:
                db.execute("ALTER TABLE chunks ADD COLUMN %s INTEGER" % col)
                info["actions"].append("add chunks.%s" % col)
            except sqlite3.OperationalError as ex:
                # 仅幂等重入（列已存在）时吞掉；锁冲突等其他 OperationalError 必须上抛，
                # 否则版本号已置新而列缺失，后续 INSERT 每行都报 no such column 且永不重迁移
                if "duplicate column" not in str(ex):
                    raise
        db.execute("PRAGMA user_version = 2")
    # v2 -> v3：chunks 页码列（PDF 物理页码锚点；旧数据为 NULL，重入库后才有）
    if cur < 3:
        for col in ("page_start", "page_end"):
            try:
                db.execute("ALTER TABLE chunks ADD COLUMN %s INTEGER" % col)
                info["actions"].append("add chunks.%s" % col)
            except sqlite3.OperationalError as ex:
                if "duplicate column" not in str(ex):
                    raise
        db.execute("PRAGMA user_version = 3")
    # v3 -> v4：docs.indexed_with（解析器版本标记；旧行 NULL = 未知/陈旧，
    # 由 kb_stats 的 stale_docs 报出，用户可选择 metadata_only 刷新或全量重灌）
    if cur < 4:
        try:
            db.execute("ALTER TABLE docs ADD COLUMN indexed_with TEXT")
            info["actions"].append("add docs.indexed_with")
        except sqlite3.OperationalError as ex:
            if "duplicate column" not in str(ex):
                raise
        db.execute("PRAGMA user_version = 4")
    # v4 -> v5：figures 表（真实插图）。纯加法，老库不重建；图由 `figures` 命令或入库补。
    if cur < 5:
        db.executescript(SCHEMA)                     # 幂等：缺的表/索引补齐
        db.execute("PRAGMA user_version = 5")
        info["actions"].append("add figures table")
    # v5 -> v6：docs.doc_type / docs.publisher（书与期刊论文分开）。纯加法：旧行 NULL，
    # 渲染层遇到 NULL 沿用旧口径（期刊槽位写「期刊未记录」），重入库 / metadata_only 后自动有值。
    if cur < 6:
        for col in ("doc_type", "publisher"):
            try:
                db.execute("ALTER TABLE docs ADD COLUMN %s TEXT" % col)
                info["actions"].append("add docs.%s" % col)
            except sqlite3.OperationalError as ex:
                if "duplicate column" not in str(ex):
                    raise
        db.execute("PRAGMA user_version = 6")
    # zotero_key 回填：旧行按 Zotero storage 路径提取附件 key（幂等，只补 NULL）
    n = db.execute(
        "SELECT COUNT(*) AS n FROM docs WHERE zotero_key IS NULL AND path LIKE ?",
        ("%\\Zotero\\storage\\%",)).fetchone()["n"]
    if n:
        db.execute(
            "UPDATE docs SET zotero_key = substr(path, instr(path, '\\storage\\') + 9, 8) "
            "WHERE zotero_key IS NULL AND path LIKE ?",
            ("%\\Zotero\\storage\\%",))
        info["backfilled_keys"] = n
        info["actions"].append("backfill zotero_key")
    # 孤儿向量清理（连接时兜底）。写语句在库被异步入库等事务持锁时会阻塞至
    # busy timeout 后抛 database is locked —— 读命令的 connect 不应因此失败/长等，
    # 清理是可推迟的维护操作：以短超时探测，撞锁即跳过，留给下次连接/写命令再清。
    prev_timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
    try:
        db.execute("PRAGMA busy_timeout = 500")  # 500ms：宁可推迟清理也不让读连接干等 5s
        db.execute("DELETE FROM vecs WHERE chunk_id NOT IN (SELECT id FROM chunks)")
        info["actions"].append("cleanup orphan vecs")
    except sqlite3.OperationalError as ex:
        if "locked" not in str(ex).lower():
            raise
        info["actions"].append("cleanup orphan vecs deferred (db locked)")
    finally:
        try:
            db.execute("PRAGMA busy_timeout = %d" % prev_timeout)
        except Exception:
            pass
    # 显式提交：Python sqlite3 的 DML 在隐式事务中，close() 会回滚未提交修改
    # （backfill/孤儿清理必须在命令处理前落盘；PRAGMA user_version 不受此影响但一并提交无害）
    db.commit()
    return info


# ---------------------------------------------------------------- embeddings

_EMBEDDER = None
_EMBED_ERR = None
_EMBED_ERR_AT = 0.0
_EMBED_NAME = None

BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

# 镜像可换：KB_HF_MIRROR 优先，其次 HF_ENDPOINT（可能指向别的镜像），最后用默认值。
_HF_MIRROR = (os.environ.get("KB_HF_MIRROR")
              or os.environ.get("HF_ENDPOINT")
              or "https://hf-mirror.com")
# "直连" endpoint 在**进程启动时**定一次：`_apply_hf_mirror()` 会改写 HF_ENDPOINT 与 hub 常量，
# 之后再从 env 读"直连地址"就会读到镜像，探针会永远判"直连可用"。
_HF_DIRECT_ENDPOINT = ((os.environ.get("HF_ENDPOINT") or "").strip() or "https://huggingface.co")
# 直连可达性探针结果（None = 还没探过）。一次进程只探一次：探针是 3 s 级的网络动作，
# 不能每次加载模型都付一遍；也不该因为一次瞬时抖动反复改线路。
_HF_DIRECT_OK = None


def _env_float(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


# 模型加载失败的重试间隔（秒）。失败状态以前在守护进程内**永久**缓存：依赖装好、模型就位后
# 同一进程依然返回 None（表现为"修了还是没用"，必须杀掉守护进程或重启 DSH 才恢复，见 issue #2）。
# 0 = 每次调用都重试；负数 = 永不重试（旧行为）。守护进程内可用 reload 命令立即清缓存重试。
MODEL_RETRY_SECS = _env_float("KB_MODEL_RETRY_SECS", 120.0)


def _retry_due(err_at):
    """失败缓存是否已过期（决定这次调用是否重新尝试加载模型）。"""
    if MODEL_RETRY_SECS < 0:
        return False
    return (time.time() - err_at) >= MODEL_RETRY_SECS


# ---------------------------------------------------------------- device / batch
#
# 设备策略：默认 auto = **不改动** sentence-transformers 的选择 —— 解释器里装的是 CUDA 版
# torch 且 GPU 真能用，模型就自动加载到 GPU（引擎不需要为此写任何调用代码）。
# KB_DEVICE=cpu 可强制 CPU（显存紧张 / 排障 / 与其它吃显存的程序共存）；
# =cuda / =cuda:1 / =mps 显式指定，**失败也会自动退回 CPU**（见 _load_with_cpu_fallback）。
# 批大小可配：GPU 上 batch=32 喂不饱算力，未配置时按设备自动给默认值。
#
# 兜底的硬约束（本模块的设计不变量，改动时不要破坏）：
#   ① GPU 不存在 / CUDA 不可用 → 直接用 CPU，**不做任何重试**；
#   ② GPU 在但用不了（驱动或内核不匹配、cuDNN/cuBLAS 报错、加载期显存不足）→ 退回 CPU
#      一次，并把本进程的 GPU 标记为不可用，后续加载不再尝试（不死磕同一堵墙）；
#   ③ 运行中出 CUDA 类错误（含 OOM）→ 清缓存缩批重试 → 仍失败则把模型移到 CPU 继续跑；
#   ④ 设备探测一律缓存：torch.cuda.is_available() 每进程最多问一次（失败结果同样缓存）；
#   ⑤ 任何兜底都不能把"模型确实不可用"（文件缺失、格式错）也吞掉 —— 只有 CUDA 特征串走兜底。

KB_DEVICE = (os.environ.get("KB_DEVICE") or "auto").strip().lower()
_CUDA = None        # torch.cuda.is_available() 的缓存（None = 还没问过）
_GPU_OK = None      # None = 待定；False = 本进程已判定 GPU 不可用（sticky，不再尝试）
_GPU_WHY = None     # 判定不可用的原因（进 device_report，便于排障）
_PROBE = None       # 真实可用性探测结果：torch 说"有卡"不等于"能算"（None = 还没探过）
_VRAM_GB = None     # 显存总量（GB，缓存；None = 查不到）
_BATCH_EFFECTIVE = {}   # tag -> 实测能跑通的批大小（缩过一次就记住，后续调用不再重复撞）
# 设备异常说明：{tag: 说明}，例如 {"embed": "GPU 不可用（…）→ 已改用 CPU"}，让 kb_stats/kb_ingest 看得到。
# 用 dict 而不是单字符串：embed 与 rerank 各记各的，且**正常加载成功时能清掉**（否则一次瞬时故障
# 会让"已回退 CPU"永远挂在报告里，用户以为现在还在 CPU 上跑）。
_DEVICE_NOTE = {}


def _probe_device():
    """该在哪个设备上做可用性探测（与 _device_kwargs 的实际选择保持一致）。"""
    if KB_DEVICE.startswith("cuda"):
        return KB_DEVICE                      # 含 cuda:1 这类显式序号
    if KB_DEVICE == "mps":
        return "mps"
    return "cuda"


def _device_kwargs():
    """给模型构造器的 device 参数。优先级：
    ① 本进程已判定 GPU 不可用 → **显式 CPU**（连上游的自动选择都不给它机会，避免又撞一次）；
    ② auto（默认）→ 不传 device，交给 sentence-transformers 自动选择；
    ③ 显式 cuda* 但没有可用 GPU → 直接 CPU，不做注定失败的尝试（不死磕）。"""
    if _GPU_OK is False:
        return {"device": "cpu"}
    if KB_DEVICE in ("", "auto", "none"):
        return {}
    if KB_DEVICE.startswith("cuda") and not _cuda_available():
        return {"device": "cpu"}
    return {"device": KB_DEVICE}


def _cuda_available():
    """torch 是否报告 CUDA 可用。**每进程只探测一次**（失败结果也缓存），避免反复死磕。"""
    global _CUDA
    if _CUDA is None:
        try:
            import torch
            _CUDA = bool(torch.cuda.is_available())
        except Exception:
            _CUDA = False
    return _CUDA


def _gpu_probe():
    """**真实算一次**再决定要不要用 GPU（每进程一次，结果缓存）。

    为什么需要：`torch.cuda.is_available()` 只说明"驱动报告有设备"，不保证能跑内核。
    实测能遇到的坑：驱动与 CUDA runtime 版本不匹配、容器/WSL 里设备可见但初始化失败、
    显卡被独占计算模式占用、cuDNN/cuBLAS 缺库。这些在 `is_available()==True` 时照样发生，
    若不先探，失败点会被推到"加载模型时"——代价更大、报错更难懂（三级加载链还会在 GPU 上
    连撞几次）。这里用一个 8×8 矩阵乘 + `.item()`（会隐式同步）做最小可用性验证，失败即粘性
    关闭 GPU 并把原因写进报告。`KB_GPU_PROBE=0` 可跳过探测（极端环境下想强行试 GPU 时用）。

    注意：探测本身会初始化 CUDA context（约 0.3–1 s），但这一步在"模型要上 GPU"时本来
    也要付；不加载模型、只体检（kb_stats）的路径不会碰它（见 device_report 的 torch 判断）。"""
    global _PROBE
    if _PROBE is not None:
        return _PROBE
    raw = (os.environ.get("KB_GPU_PROBE") or "1").strip().lower()
    if raw in ("0", "false", "off", "no"):
        _PROBE = True                     # 跳过探测：交给模型加载期兜底（_load_with_cpu_fallback）
        return _PROBE
    target = _probe_device()
    try:
        import torch
        if target.startswith("cuda") and not torch.cuda.is_available():
            _PROBE = False
            return _PROBE
        t = torch.zeros(8, 8, device=target)
        float((t @ t).sum().item())        # 真正下发一个内核并同步，光分配内存不算
        _PROBE = True
    except Exception as e:                 # noqa: BLE001 —— 设备侧任何异常都当"用不了"
        _PROBE = False
        _disable_gpu("probe", e)
        return _PROBE
    return _PROBE


def _vram_gb():
    """显存总量（GB）。查不到返回 None（不猜、不 import torch 副作用之外的任何东西）。"""
    global _VRAM_GB
    if _VRAM_GB is not None:
        return _VRAM_GB
    try:
        import torch
        if _cuda_available():
            props = torch.cuda.get_device_properties(0)
            total = getattr(props, "total_memory", None)
            if total:
                _VRAM_GB = round(float(total) / (1024 ** 3), 1)
    except Exception:                                          # noqa: BLE001
        _VRAM_GB = None
    return _VRAM_GB


def _gpu_usable(probe=True):
    """本进程还能不能尝试 GPU。一旦判定不可用就永久返回 False（sticky；`cmd_reload` 可重置）。

    与旧实现的关键差别：不再只信 `torch.cuda.is_available()`，而是**真算一次**（`_gpu_probe`）。
    显式 `cuda*` / `mps` 同样先探 —— 探测失败比"加载模型时才撞墙"便宜得多，也更早给出可读原因。

    `probe=False` 只回答"按当前已知信息能不能用"，**不触发探测**（也不因此关闭 GPU）：
    只读体检（kb_stats / device_report）不该有副作用 —— 一次瞬时故障不该被一次查询体检固化下来。"""
    if _GPU_OK is False:
        return False
    if KB_DEVICE == "cpu":
        return False
    if KB_DEVICE in ("", "auto", "none"):
        if not _cuda_available():
            return False
        return _gpu_probe() if probe else (_PROBE is not False)
    return _gpu_probe() if probe else (_PROBE is not False)


def _disable_gpu(tag, err):
    """把本进程的 GPU 标记为不可用：后续加载直接走 CPU，不再反复尝试同一堵墙（不死磕）。"""
    global _GPU_OK, _GPU_WHY
    _GPU_OK = False
    _GPU_WHY = "%s: %s" % (type(err).__name__, str(err)[:120])
    _set_device_note(tag, "GPU 不可用（%s）→ 已改用 CPU，本次不再尝试 GPU" % _GPU_WHY)
    return False


# CUDA 类故障的特征串。只认这些：普通故障（文件缺失、模型格式错、依赖缺失）照常上抛，
# 不被兜底掩盖成"悄悄降级"。
_CUDA_ERR_HINTS = ("out of memory", "cuda", "cudnn", "cublas", "cufft", "nccl",
                   "no kernel image", "device-side assert", "gpu", "nvml",
                   "driver", "no available kernel", "not compiled with cuda",
                   "mps", "rocm")     # 只加"几乎不会出现在别处"的词；"hip"/"metal" 会误伤 "chip"/"metallurgy"


def _is_cuda_error(err):
    """是否是设备侧故障（显存不足 / 内核或驱动不匹配 / cuDNN/cuBLAS 报错 / 无可用设备）。"""
    msg = str(err).lower()
    return any(h in msg for h in _CUDA_ERR_HINTS)


def _is_oom(err):
    """（保留旧名）仅判定显存不足。"""
    return "out of memory" in str(err).lower()


def _load_with_cpu_fallback(tag, build):
    """build(**device_kwargs) → (模型, 是否走了 CPU 兜底)。

    这是"GPU 用不了也不能让整条链路死掉"的关键一层：加载期就撞 CUDA（驱动/内核/cuDNN/
    加载期显存）时，如果不兜底，下面的三级加载链（本地缓存 → 下载 → 镜像）会**在 GPU 上
    连撞三次**全部失败，最终把模型判成不可用 —— 而 CPU 明明能跑。"""
    try:
        return build(**_device_kwargs()), False
    except Exception as e:
        if not _is_cuda_error(e):
            raise                          # 非设备故障：不兜底，避免掩盖真实原因
        _free_cuda_cache()
        _disable_gpu(tag, e)
        return build(device="cpu"), True   # 显式 CPU 再试一次；这一次不再碰 GPU


def _batch_size(env_name, cpu_default, gpu_default):
    """批大小可配；未配时按设备给默认值（`KB_EMBED_BATCH` / `KB_RERANK_BATCH`）。"""
    raw = os.environ.get(env_name)
    if raw:
        try:
            return max(1, int(raw))
        except (TypeError, ValueError):
            pass
    return gpu_default if _gpu_usable() else cpu_default


def _model_on_gpu(model):
    """模型**实际**在哪。批大小默认值跟着它走，而不是跟着"策略上能不能用 GPU"：
    运行期回退 CPU 之后策略位仍是 True，只有模型自己的 device 说了实话。"""
    dev = str(getattr(model, "device", "") or "").lower()
    if "cuda" in dev or dev == "mps":
        return True
    if dev:
        return False                    # 明确的 cpu / cpu:0
    return _gpu_usable()                # 某些包装类没有 device → 退回策略判定


_BATCH_TIERS = {                        # 显存下限（GB） → 批大小；不在表内 = 用 gpu_default
    # 阈值只用来**保护小显存**，不惩罚正常显卡：实测 8GB 卡跑 128 没问题（见 BACKLOG §5.1 的吞吐基准），
    # 所以 8GB 及以上保持历史默认，只有 <8GB 才降级；<4GB（共享显存的轻薄本/MX 系）再降一档。
    "embed": ((4.0, 16), (8.0, 64)),
    "rerank": ((4.0, 8), (8.0, 32)),
}


def _gpu_batch(tag, gpu_default):
    """按显存给 GPU 批大小：小显存从小批起步，避开"先 OOM 再缩批"这条又慢又吵的路径。
    显存查不到时用历史默认（不改变未知环境的行为）。"""
    vram = _vram_gb()
    if vram is None:
        return gpu_default
    for limit, bs in _BATCH_TIERS.get(tag, ()):
        if vram < limit:
            return bs
    return gpu_default


def _free_cuda_cache():
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


_BATCH_DEFAULTS = {"embed": (32, 128), "rerank": (16, 64)}


def _shrink_ladder(bs):
    """缩批梯次：折半 → 下限 4。不像"一次掉到 4"那样白丢吞吐，也不做无谓的长链重试。"""
    out = []
    cand = max(4, bs // 2)
    if cand < bs:
        out.append(cand)
    if 4 < bs and 4 not in out:
        out.append(4)
    return out


def _with_device_retry(tag, model, run):
    """run(batch_size) → 结果。设备侧故障逐级兜底（每级都只对设备类故障生效）：
    ① 清 CUDA 缓存后**折半**重试；② 折半仍不行 → 缩到 4 再试一次；
    ③ 还不行 → 把模型移到 CPU、批大小回到 **CPU 默认**再试；④ 仍不行才把异常抛出去。
    能跑通的批大小会被**记住**（同一进程后续调用直接从它开始，不再重复撞同一堵墙），
    批大小的默认值跟着**模型实际所在设备**走（回退 CPU 后不会继续用 GPU 的 128）。
    覆盖的不只是 OOM，也包括运行中才暴露的 CUDA 错（内核不匹配、cuBLAS/cuDNN 报错、设备丢失）——
    否则一次瞬时故障就等于"这个会话再也用不了向量"（与 issue #2 的永久缓存同一个坑）。
    非设备故障（数据/格式问题）不兜底，原样上抛。"""
    cpu_default, gpu_default = _BATCH_DEFAULTS.get(tag, (16, 16))
    on_gpu = _model_on_gpu(model)
    key = (tag, "gpu" if on_gpu else "cpu")
    want = _gpu_batch(tag, gpu_default) if on_gpu else cpu_default
    bs = _BATCH_EFFECTIVE.get(
        key, _batch_size("KB_%s_BATCH" % tag.upper(), cpu_default, want))
    try:
        out = run(bs)
        _BATCH_EFFECTIVE.setdefault(key, bs)
        return out
    except Exception as e:
        if not _is_cuda_error(e):
            raise
        _free_cuda_cache()
        for cand in _shrink_ladder(bs):
            try:
                out = run(cand)
                _BATCH_EFFECTIVE[key] = cand          # 记住这次跑通的批大小
                return out
            except Exception as e2:
                if not _is_cuda_error(e2):
                    raise
                _free_cuda_cache()
        if not _fallback_cpu(model, tag):
            raise
        _BATCH_EFFECTIVE[(tag, "cpu")] = cpu_default
        return run(cpu_default)


# 旧名（补丁里叫 _with_oom_retry）：保留以免外部验证脚本失效
_with_oom_retry = _with_device_retry


def _set_device_note(tag, text):
    """记录/清除某条链路的设备异常说明（text=None 表示清除）。"""
    if text:
        _DEVICE_NOTE[tag] = text
    else:
        _DEVICE_NOTE.pop(tag, None)


def _device_note_text():
    # "probe" 也要带上：加载期回退与探测失败是两条不同的路径，用户看 note 时两条都该可见
    return "；".join("%s: %s" % (t, _DEVICE_NOTE[t])
                     for t in ("probe", "embed", "rerank") if t in _DEVICE_NOTE) or None


def _move_model_to_cpu(model):
    """把模型移到 CPU：CrossEncoder 与 SentenceTransformer 的 API 不一样 ——
    SentenceTransformer（bi-encoder）有 .to()，而 CrossEncoder 包的是 HF 模型、
    本身不一定有，需要退到 model.model.to()。逐个候选尝试，成功后同步 device 属性。
    没有这层，_fallback_cpu 会在 CrossEncoder 上抛 AttributeError，
    OOM 兜底反而把原始 OOM 变成"回退也失败"（issue #2 里那个坑的同类）。"""
    last = None
    for target in (model, getattr(model, "model", None)):
        to = getattr(target, "to", None)
        if not callable(to):
            continue
        try:
            to("cpu")
        except Exception as e:
            last = e          # 换下一个候选继续试
            continue
        try:
            import torch
            if hasattr(model, "device"):
                model.device = torch.device("cpu")
        except Exception:
            pass
        return True
    raise AttributeError("model has no usable .to('cpu')" if last is None else str(last))


def _fallback_cpu(model, tag):
    """运行期兜底：把已加载的模型移到 CPU，让这次调用能跑完。
    注意这里**不**全局关掉 GPU（只有加载期就撞墙才 _disable_gpu）：另一个模型可能仍然好用。"""
    try:
        _move_model_to_cpu(model)
        _set_device_note(tag, "CUDA 故障 → 该模型已回退 CPU（重启守护进程或 reload 后会自动重试 GPU）")
        _free_cuda_cache()
        return True
    except Exception as e:
        _set_device_note(tag, "CUDA 故障且回退 CPU 失败（%s: %s）" % (type(e).__name__, str(e)[:80]))
        return False


def _batch_report():
    """批大小是怎么定下来的：环境变量 > 实测记忆 > 显存分级 > 设备默认。"""
    out = {}
    for tag in ("embed", "rerank"):
        cpu_d, gpu_d = _BATCH_DEFAULTS.get(tag, (16, 16))
        item = {"cpu_default": cpu_d, "gpu_default": gpu_d,
                "env": os.environ.get("KB_%s_BATCH" % tag.upper())}
        if _cuda_available():
            item["gpu_tier"] = _gpu_batch(tag, gpu_d)
        eff = _BATCH_EFFECTIVE.get((tag, "gpu")) or _BATCH_EFFECTIVE.get((tag, "cpu"))
        if eff:
            item["effective"] = eff
        out[tag] = item
    return out


def device_report():
    """现在实际跑在哪、为什么 —— 让"装了 GPU 却没吃上"、"GPU 用不了已退 CPU"、"OOM 已回退"都可见。
    torch 未加载时不主动 import（kb_stats 要保持便宜），只报已加载模型的实际 device。"""
    info = {"requested": KB_DEVICE}
    if _GPU_OK is False:
        info["gpu_usable"] = False       # 已判定：不需要碰 torch 就能答
        if _GPU_WHY:
            info["gpu_disabled_reason"] = _GPU_WHY
    if _PROBE is not None:
        info["probe"] = "ok" if _PROBE else "failed"   # 真实算过一次的结果（不是 is_available）
    note = _device_note_text()
    if note:
        info["note"] = note
    if "torch" not in sys.modules:
        # 不为了体检去 import torch（约 1–3 s + 数百 MB）；跑一次入库/深查后这里就有真值了
        info["hint"] = ("torch 尚未加载：跑一次 kb_ingest 或 depth=deep 的检索后，"
                        "此处会显示 torch / cuda_available / gpu 与各模型实际 device")
    if "torch" in sys.modules:
        try:
            import torch
            info["torch"] = torch.__version__
            info["cuda_available"] = bool(torch.cuda.is_available())
            info.setdefault("gpu_usable", _gpu_usable(probe=False))   # 体检不触发探测（无副作用）
            if info["cuda_available"]:
                try:
                    info["gpu"] = torch.cuda.get_device_name(0)
                except Exception:
                    pass
                vram = _vram_gb()
                if vram:
                    info["vram_gb"] = vram
            info["batch"] = _batch_report()
        except Exception as e:
            info["torch_error"] = "%s: %s" % (type(e).__name__, str(e)[:120])
    for tag, model in (("embed", _EMBEDDER), ("rerank", _RERANKER)):
        if model is not None:
            dev = getattr(model, "device", None)
            if dev is not None:
                info[tag + "_device"] = str(dev)
    return info


def _ensure_hf_download_timeout():
    """把下载超时同时写进 env 与 hub 常量；必须在使用 hub 之前调用。"""
    os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "600")
    try:
        import huggingface_hub.constants as _hfc
        _hfc.HF_HUB_DOWNLOAD_TIMEOUT = int(os.environ["HF_HUB_DOWNLOAD_TIMEOUT"])
    except Exception:
        pass


_HF_ENDPOINT_SAVED = None


def _apply_hf_mirror():
    """Switch huggingface_hub to the CN mirror after a direct-download failure.
    HF_ENDPOINT is baked into huggingface_hub.constants at import time (ENDPOINT
    and the derived HUGGINGFACE_CO_URL_TEMPLATE), so setting os.environ alone is
    a no-op once hub is imported — patch the constants instead.

    保存原始 endpoint，镜像也失败时用 _restore_hf_endpoint() 回退，避免一次
    镜像失败把进程永久锁在镜像上（B18）。"""
    global _HF_ENDPOINT_SAVED
    if _HF_ENDPOINT_SAVED is None:
        saved = {"env": os.environ.get("HF_ENDPOINT")}
        try:
            import huggingface_hub.constants as _hfc
            saved["endpoint"] = getattr(_hfc, "ENDPOINT", None)
            saved["template"] = getattr(_hfc, "HUGGINGFACE_CO_URL_TEMPLATE", None)
        except Exception:
            pass
        _HF_ENDPOINT_SAVED = saved
    os.environ["HF_ENDPOINT"] = _HF_MIRROR
    try:
        import huggingface_hub.constants as _hfc
        _hfc.ENDPOINT = _HF_MIRROR
        _hfc.HUGGINGFACE_CO_URL_TEMPLATE = _HF_MIRROR + "/{repo_id}/resolve/{revision}/{filename}"
    except Exception:
        pass


def _restore_hf_endpoint():
    """恢复 _apply_hf_mirror() 之前的 endpoint；镜像失败后下一次 retry 回到直连。"""
    global _HF_ENDPOINT_SAVED
    saved = _HF_ENDPOINT_SAVED
    if saved is None:
        return
    if saved.get("env") is None:
        os.environ.pop("HF_ENDPOINT", None)
    else:
        os.environ["HF_ENDPOINT"] = saved["env"]
    try:
        import huggingface_hub.constants as _hfc
        if saved.get("endpoint") is not None:
            _hfc.ENDPOINT = saved["endpoint"]
        if saved.get("template") is not None:
            _hfc.HUGGINGFACE_CO_URL_TEMPLATE = saved["template"]
    except Exception:
        pass
    _HF_ENDPOINT_SAVED = None


def _hf_mirror_first():
    """KB_HF_MIRROR_FIRST=1 → 跳过直连，直接镜像（慢网/被墙的确定性开关）。"""
    return os.environ.get("KB_HF_MIRROR_FIRST", "").strip().lower() in ("1", "true", "yes", "on")


def _hf_probe_endpoint(endpoint, timeout=3.0):
    """endpoint 的 TCP(+TLS) 可达性，**总耗时受 timeout 硬约束**。

    为什么不用 urllib：`urlopen(timeout=3)` 的 timeout 是**每个 socket 操作**的上限，
    DNS 解析与多个 A 记录各算一次 —— 本机实测对 huggingface.co 设 3 s 实际跑了 6.08 s。
    这里自己算 deadline，逐地址 connect（https 再握手一次 TLS），到点就返回 False。

    判据是"能不能建连 + 握手"，不是"模型存不存在"：探针只回答一个二选一 ——
    这次要不要先撞直连，还是直接走镜像。
    """
    import socket
    import ssl
    import time as _t
    from urllib.parse import urlsplit

    raw = str(endpoint or "").strip()
    parts = urlsplit(raw if "//" in raw else ("https://" + raw))
    host = parts.hostname or ""
    if not host:
        return False
    secure = (parts.scheme or "https").lower() == "https"
    port = parts.port or (443 if secure else 80)
    deadline = _t.time() + max(0.5, float(timeout))
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except Exception:                                    # noqa: BLE001 —— DNS 挂了就是不可达
        return False
    ctx = ssl.create_default_context() if secure else None
    for fam, typ, proto, _canon, addr in infos:
        remain = deadline - _t.time()
        if remain <= 0:
            break
        sock = socket.socket(fam, typ, proto)
        sock.settimeout(remain)
        try:
            sock.connect(addr)
            if ctx is not None:
                remain = deadline - _t.time()
                if remain <= 0:
                    return False
                sock.settimeout(remain)
                ctx.wrap_socket(sock, server_hostname=host).close()
            return True
        except Exception:                                # noqa: BLE001 —— 下一个地址再试
            continue
        finally:
            try:
                sock.close()
            except OSError:
                pass
    return False


def _hf_direct_reachable(timeout=None):
    """直连 endpoint 是否可达（进程内缓存一次）。KB_HF_PROBE=0 可关掉探针强制"可达"。

    为什么需要：本机实测 huggingface.co 直连 20 s 超时、hf-mirror.com 可用。
    `mirror=auto` 的语义是"直连不行再走镜像"，但"不行"要先花 20 s 才知道；探针把这段
    死等压到 3 s 并把线路选择写进进度文件（`probe=direct-unreachable`），用户能看到在等什么。
    """
    global _HF_DIRECT_OK
    if _HF_DIRECT_OK is not None:
        return _HF_DIRECT_OK
    if (os.environ.get("KB_HF_PROBE") or "1").strip().lower() in ("0", "false", "off", "no"):
        _HF_DIRECT_OK = True
        return _HF_DIRECT_OK
    if _HF_DIRECT_ENDPOINT.rstrip("/") == _HF_MIRROR.rstrip("/"):
        # 用户把 HF_ENDPOINT 指到了镜像：直连与镜像本来就是同一处，探针没有意义
        _HF_DIRECT_OK = True
        return _HF_DIRECT_OK
    t = _env_float("KB_HF_PROBE_TIMEOUT", 3.0) if timeout is None else float(timeout)
    _HF_DIRECT_OK = _hf_probe_endpoint(_HF_DIRECT_ENDPOINT, t)
    return _HF_DIRECT_OK


def _hf_reset_probe():
    """丢掉探针缓存（reload / 换网络后重新判断）。"""
    global _HF_DIRECT_OK
    _HF_DIRECT_OK = None


def _hf_download_chain(mirror=None):
    """下载尝试顺序。返回 (attempts, note, probe)：

      mirror=cn  → ["cn"]          只走镜像（probe=skipped）
      mirror=hf  → ["direct"]      只走直连（probe=skipped）
      auto/未给  → 直连可达 ["direct","cn"]；不可达 ["cn"]（先探针，不白等）
      其它值     → 按 auto 处理，note 里说明（不因拼错把 1.2 GB 下载直接判失败）
    """
    m = str(mirror or "auto").strip().lower()
    if m in ("cn", "mirror", "hf-mirror", "hfm", "cn-mirror", "镜像"):
        return ["cn"], "mirror=cn（只走镜像）", "skipped"
    if m in ("hf", "direct", "huggingface", "none", "off", "直连"):
        return ["direct"], "mirror=hf（只走直连）", "skipped"
    if not _hf_direct_reachable():
        # 镜像先行；但**保留直连作为最后一手**：探针可能误判（企业网 TLS 中间人、
        # 端口级限速），镜像也失败时再撞一次直连，总比直接报"下不了"好。
        return (["cn", "direct"],
                "mirror=auto：直连不可达（%s），先走镜像，失败再回退直连" % _HF_DIRECT_ENDPOINT,
                "direct-unreachable")
    note = "mirror=auto：直连可达"
    if m not in ("", "auto", "自动"):
        note += "（mirror=%r 无法识别，按 auto 处理）" % str(mirror)[:20]
    return ["direct", "cn"], note, "direct-ok"


def get_embedder():
    """Lazy singleton; prefers the local HF cache, downloads with mirror auto-retry.

    失败不再永久缓存：超过 MODEL_RETRY_SECS 会重新尝试加载，因此修好依赖/模型后
    不需要重启守护进程（issue #2）。"""
    global _EMBEDDER, _EMBED_ERR, _EMBED_ERR_AT, _EMBED_NAME
    if _EMBEDDER is not None:
        return _EMBEDDER
    if _EMBED_ERR is not None and not _retry_due(_EMBED_ERR_AT):
        return None
    _apply_model_cache_env()
    name = os.environ.get("KB_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")

    def _build(**dkw):
        """三级加载（本地缓存 → 直连下载 → 镜像下载）。CUDA 类错误立刻上抛，
        交给 _load_with_cpu_fallback 退 CPU —— 不在 GPU 上把三级链逐条撞一遍。

        "直连"这一步现在先看 3 s 探针（`_hf_direct_reachable`）：本机实测 huggingface.co
        直连 20 s 超时，先撞一次直连只是把"首问很慢"变成"首问更慢"。
        """
        _ensure_hf_download_timeout()
        from sentence_transformers import SentenceTransformer
        # 慢网/受限网络：允许直接镜像优先，不再先撞直连；下载超时可拉长。
        direct_first = (not _hf_mirror_first()) and _hf_direct_reachable()
        if not direct_first:
            _apply_hf_mirror()
        try:
            return SentenceTransformer(name, local_files_only=True, **dkw)
        except Exception as e:
            if _is_cuda_error(e):
                raise
        if direct_first:
            try:
                return SentenceTransformer(name, **dkw)
            except Exception as e:
                if _is_cuda_error(e):
                    raise
            _apply_hf_mirror()  # direct download failed; retry via mirror
        try:
            return SentenceTransformer(name, **dkw)
        except Exception:
            _restore_hf_endpoint()   # 镜像也不行：回到直连，留给下次 retry
            if direct_first:
                raise
            # 探针判"直连不可达"而镜像也失败：探针可能误判（企业网 TLS 中间人），
            # 最后再给直连一次机会 —— 这一手只在"已经失败"的路径上付出代价。
            return SentenceTransformer(name, **dkw)

    try:
        model, fell_back = _load_with_cpu_fallback("embed", _build)
        # 上下文长度上限：bge-m3 之类长上下文模型的 max_seq_length 默认是 8192，
        # 而分块只有几百字符 —— 不截断会把每块 padding 到 8192 token，实测吞吐掉到
        # 0.8 块/秒、显存吃满只能 batch=1（一次全量重灌要 7 小时）。512 足够覆盖现有
        # 分块（最长约 1000 字符），可用 KB_EMBED_MAX_SEQ 覆盖。
        try:
            _seq = int(os.environ.get("KB_EMBED_MAX_SEQ", "512"))
            if _seq > 0 and hasattr(model, "max_seq_length"):
                model.max_seq_length = _seq
        except Exception:
            pass
        _EMBEDDER = model
        _EMBED_NAME = name
        _EMBED_ERR = None          # 之前失败过、这次成功：清掉旧错误，kb_stats 不再报
        if not fell_back:
            _set_device_note("embed", None)   # 正常加载成功 → 旧的"已退 CPU"记录不再成立
    except Exception as e:
        _EMBED_ERR = (f"{type(e).__name__}: {e}"[:200] +
                      "；模型未下载或下载失败。慢可设 HF_ENDPOINT=https://hf-mirror.com"
                      "（或代理）后重启 DSH，或先预下载模型、复制 HF 缓存；"
                      "也可用 KB_HF_MIRROR_FIRST=1 让镜像优先。")[:300]
        _EMBED_ERR_AT = time.time()
    return _EMBEDDER


def encode(texts, is_query=False, cjk=False):
    """嵌入；批大小按设备自动选（`KB_EMBED_BATCH` 可覆盖），OOM 有缩批/回退兜底。"""
    model = get_embedder()
    if model is None:
        raise RuntimeError("embedding model unavailable: " + (_EMBED_ERR or "unknown"))
    prefix = BGE_QUERY_PREFIX if is_query and cjk else ""
    if prefix:
        texts = [prefix + t for t in texts]

    def _run(bs):
        return model.encode(texts, normalize_embeddings=True, batch_size=bs,
                            show_progress_bar=False).astype("float32")

    return _with_device_retry("embed", model, _run)


def pack_vec(v):
    return array.array("f", v.tolist()).tobytes()


def unpack_vec(b):
    return __import__("numpy").frombuffer(b, dtype="float32")


# ---------------------------------------------------------------- reranker

_RERANKER = None
_RERANK_ERR = None
_RERANK_ERR_AT = 0.0
_RERANK_NAME = None


def get_reranker():
    """Stage-2 scorer: cached bge-reranker-base Cross-Encoder first, then a
    download with mirror auto-retry (bounded), then the local bge-large-en bi-encoder.

    失败同样按 MODEL_RETRY_SECS 重试（issue #2）。"""
    global _RERANKER, _RERANK_ERR, _RERANK_ERR_AT, _RERANK_NAME
    if _RERANKER is not None:
        return _RERANKER
    if _RERANK_ERR is not None and not _retry_due(_RERANK_ERR_AT):
        return None
    _apply_model_cache_env()
    name = os.environ.get("KB_RERANK_MODEL", "BAAI/bge-reranker-base")
    try:  # already cached locally?
        from sentence_transformers import CrossEncoder
        _RERANKER, fell_back = _load_with_cpu_fallback(
            "rerank", lambda **dkw: CrossEncoder(name, local_files_only=True, **dkw))
        _RERANK_NAME = name
        _RERANK_ERR = None
        if not fell_back:
            _set_device_note("rerank", None)
        return _RERANKER
    except Exception as e0:
        if _is_cuda_error(e0):
            _RERANK_ERR = f"cross-encoder: {str(e0)[:120]}"
            _RERANK_ERR_AT = time.time()
            return None
    try:  # bounded download attempt; direct first, then auto-retry via the CN mirror
        _ensure_hf_download_timeout()
        from sentence_transformers import CrossEncoder

        def _build(**dkw):
            direct_first = (not _hf_mirror_first()) and _hf_direct_reachable()
            if not direct_first:
                _apply_hf_mirror()
            if direct_first:
                try:
                    return CrossEncoder(name, **dkw)
                except Exception as e:
                    if _is_cuda_error(e):
                        raise                 # 设备问题：不要在同一条路上连撞两次
                _apply_hf_mirror()
            try:
                return CrossEncoder(name, **dkw)
            except Exception:
                _restore_hf_endpoint()
                if direct_first:
                    raise
                # 同 get_embedder：探针判不可达而镜像也失败 → 直连最后一试
                return CrossEncoder(name, **dkw)

        _RERANKER, fell_back = _load_with_cpu_fallback("rerank", _build)
        _RERANK_NAME = name
        _RERANK_ERR = None
        if not fell_back:
            _set_device_note("rerank", None)
        return _RERANKER
    except Exception as e1:
        _RERANK_ERR = f"cross-encoder: {str(e1)[:120]}"
        _RERANK_ERR_AT = time.time()
    try:  # offline fallback: large bi-encoder re-scoring
        from sentence_transformers import SentenceTransformer
        _RERANKER, fell_back = _load_with_cpu_fallback(
            "rerank", lambda **dkw: SentenceTransformer("BAAI/bge-large-en-v1.5",
                                                        local_files_only=True, **dkw))
        _RERANK_NAME = "BAAI/bge-large-en-v1.5 (bi-encoder)"
        if not fell_back:
            _set_device_note("rerank", None)
        return _RERANKER
    except Exception as e2:
        _RERANK_ERR = f"{_RERANK_ERR}; bi-encoder: {str(e2)[:120]}"
        _RERANK_ERR_AT = time.time()
    return None


def rerank(query, texts):
    """Scores (query, text) pairs; returns (scores list, model name).

    批大小按设备自动选（`KB_RERANK_BATCH` 可覆盖，GPU 上 16 偏小）；OOM 处理同 encode()。"""
    model = get_reranker()
    if model is None:
        raise RuntimeError("reranker unavailable: " + (_RERANK_ERR or "unknown"))
    import numpy as np
    cross = bool(_RERANK_NAME and "bi-encoder" not in _RERANK_NAME)

    def _run(bs):
        if cross:
            pairs = [[query, t[:KB_RERANK_CHARS]] for t in texts]
            scores = model.predict(pairs, batch_size=bs, show_progress_bar=False)
            return np.asarray(scores, dtype="float32").flatten().tolist(), _RERANK_NAME
        q = model.encode([query], normalize_embeddings=True)
        d = model.encode([t[:KB_RERANK_CHARS] for t in texts], normalize_embeddings=True)
        return (d @ q.T).flatten().tolist(), _RERANK_NAME

    return _with_device_retry("rerank", model, _run)


# ---------------------------------------------------------------- ingest


def _count_candidates(paths, limit=None):
    """轻量统计待处理文件数（只看扩展名，不读内容）。limit 用于提前退出。"""
    n = 0
    for p in paths or []:
        p = Path(p)
        try:
            if p.is_dir():
                for f in p.rglob("*"):
                    if f.is_file() and f.suffix.lower() in SUPPORTED_EXTS:
                        n += 1
                        if limit and n >= limit:
                            return n
            elif p.is_file() and p.suffix.lower() in SUPPORTED_EXTS:
                n += 1
                if limit and n >= limit:
                    return n
        except OSError:
            continue
    return n


# ------------------------------------------------- 批量预算（无人值守运行期）
#
# 用户口径（reports/round-1.9-contract.md §8）：「让整个系统流畅运行，可以完成无人运作；
# 实际运行哪个地方过不去或者超时严重，跳过并记录就行 —— 除了模型下载。」
#
# 所以批量命令（ingest / zotero / fetch）都接受一个可选的**总墙钟预算**：
#   req.budget_s，没给就看环境变量 KB_BATCH_BUDGET_S；单位秒，0/缺省/解析不了 = 不限。
# 超预算的语义是「跳过并记录」，**不是失败**：
#   · 已处理条目的结果原样保留，照常逐条 commit；
#   · 剩余条目逐条进 files[]，status="skipped" + reason="budget"（带 path/id 与 ms=0），
#     并计进 totals.deferred；响应顶层给 stopped_reason="budget" 与 deferred 计数；
#   · 不抛异常、不改 ok —— 整批仍然是「跑完了，只是有一截没跑」。
# **模型下载不读这个预算**（MUST 档）：cmd_models / cmd_models_download / get_embedder /
# get_reranker 的三级链从来不问 budget_s，也没有任何代码在预算用尽时去标模型 skipped。
# 这是刻意的：模型没就绪 = 检索降级，属于「不许静默跳过」的那一档，失败要响亮。


def _batch_budget_s(req, default_env="KB_BATCH_BUDGET_S"):
    """批量总预算（秒）：req.budget_s 优先，其次环境变量；0/负数/解析不了 = 不限。"""
    raw = (req or {}).get("budget_s")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        raw = os.environ.get(default_env, "")
    try:
        val = float(str(raw).strip())
    except (TypeError, ValueError):
        return 0.0
    return val if val > 0 else 0.0


class _BatchBudget:
    """批量命令的总墙钟预算（0 = 不限）。

    只回答两件事：「下一条之前还该不该继续」（expired / remaining）。第一次判超时就把
    真实耗时记进 stopped_elapsed —— 报告里能写出「预算 300 s，实际跑到 301.2 s 停下」，
    只写一个 "budget" 让人没法判断是预算太小还是某一条卡死。
    """

    __slots__ = ("seconds", "t0", "stopped_elapsed")

    def __init__(self, seconds, t0=None):
        try:
            self.seconds = max(0.0, float(seconds or 0))
        except (TypeError, ValueError):
            self.seconds = 0.0
        self.t0 = time.time() if t0 is None else float(t0)
        self.stopped_elapsed = None

    @property
    def unlimited(self):
        return self.seconds <= 0

    def expired(self):
        """已经超预算？（幂等：第一次命中后固定返回 True，并记下真实耗时）"""
        if self.unlimited:
            return False
        if self.stopped_elapsed is not None:
            return True
        elapsed = time.time() - self.t0
        if elapsed >= self.seconds:
            self.stopped_elapsed = round(elapsed, 3)
            return True
        return False

    def remaining(self):
        """剩余秒数；不限时返回 None（调用方据此区分「没限制」与「刚好用完」）。"""
        if self.unlimited:
            return None
        return max(0.0, self.seconds - (time.time() - self.t0))

    def envelope(self):
        """响应顶层的预算字段（没超预算时 stopped_reason 是 None）。"""
        return {"budget_s": self.seconds,
                "stopped_reason": "budget" if self.stopped_elapsed is not None else None,
                "budget_elapsed_s": self.stopped_elapsed}


def _defer_entry(entry, budget, reason="budget"):
    """把一条「没来得及处理」的条目标成跳过并记录（不是失败，不改变整体结果）。

    字段是硬要求（contract §8.2）：状态 / 原因 / 耗时。ms 写 0 而不是省略 ——
    「没花时间」与「字段缺失」在汇总里是两件事；path 或 id 由调用方先放进 entry。
    """
    entry["status"] = "skipped"
    entry["reason"] = reason
    entry["deferred"] = True
    entry["ms"] = 0
    entry["note"] = ("总预算 %g s 已用尽（停在第 %s s）：本条未处理，重跑或调大 budget_s 会继续"
                     % (budget.seconds, budget.stopped_elapsed))
    return entry


def cmd_ingest(req):
    _REL_CENTROID.clear()
    t0 = time.time()
    kb_root = resolve_kb_root(req.get("kb_root"))
    force = bool(req.get("force"))
    metadata_only = bool(req.get("metadata_only"))   # 只刷新元数据：不重切块、不重嵌入
    rebuild = bool(req.get("rebuild"))               # 按库内现有路径原地重灌全部文档
    paths = req.get("paths") or []
    progress_path = req.get("progress_path")   # 异步任务专用：后台进程逐文件回写进度
    db = connect(kb_root)
    if rebuild and not paths:
        # 原地重灌：从库里取现有路径，而不是让调用方传目录——force 会绕过去重检测
        # （见 _ingest_file 的 `not force` 分支），传目录会把内容重复的文件重复入库。
        paths = [r["path"] for r in db.execute("SELECT path FROM docs ORDER BY id").fetchall()]
        force = True
    if not paths:
        db.close()
        return {"ok": False,
                "error": "paths is required（或用 rebuild=true 重灌库内全部已入库文档）"}
    # 大批量自动转后台。计数放在引擎里完成，宿主无需访问文件系统：
    # - progress_path 非空 = 本进程就是那个后台任务，绝不再 fork（防递归）；
    # - metadata_only 不转后台：它是秒级操作（约 90 ms/篇，312 篇约 30 s），同步返回能让调用方
    #   直接拿到 meta_updated 统计；
    # - rebuild 用**库内篇数**作为待处理量（不能按目录数文件：rebuild 不传 paths）。全量重灌是
    #   分钟级操作，必须转后台，否则会长时间占住守护进程的请求队列（后续工具调用全部排队）。
    if req.get("async_if_large") and not progress_path and not metadata_only:
        try:
            # async_threshold：调用方（DSH 宿主）可以显式指定"多少篇起转后台"。
            # 首次入库走 1 —— 一篇也转后台，用户才能看到逐篇进度，而不是一个卡住的调用。
            threshold = int(req.get("async_threshold") or os.environ.get("KB_ASYNC_THRESHOLD", "25"))
        except ValueError:
            threshold = 25
        pending = len(paths) if rebuild else _count_candidates(paths, limit=threshold + 1)
        if pending > threshold:
            # 限流计数在"阈值+1"处提前退出（只为判断是否超标）。这个数字会出现在提示里，
            # 显示成 26 而实际 100 篇会误导用户，所以超标后再完整数一次（目录扫描很便宜）。
            if not rebuild and pending == threshold + 1:
                pending = _count_candidates(paths)
            db.close()
            sub = dict(req)
            sub.pop("async_if_large", None)
            sub["command"] = "ingest"
            resp = cmd_ingest_async(sub)
            if isinstance(resp, dict):
                resp["background"] = True
                resp["pending_files"] = pending
            return resp
    files = []
    totals = {"added": 0, "updated": 0, "skipped": 0, "errors": 0, "duplicates": 0,
              "chunks": 0, "vectors": 0,
              "meta_updated": 0, "meta_changed": 0, "changed": 0, "not_indexed": 0,
              # 预算停下、没来得及处理的条数（与 skipped=「内容没变」分开计）
              "deferred": 0,
              # 入库垃圾闸门拒掉的条数（空壳 PDF / 错误页 / 拦截页；见 KB_JUNK_GATE）
              "rejected": 0}
    processed = 0
    vectors_missing = 0   # 全库"有分块但没向量"的块数：向量链路没跑通的直接证据（issue #2）
    # 进度条的**分母**：没有它，轮询方只能报"已处理 N 篇"，画不出百分比。
    # 只数一次（目录扫描很便宜）；数不动就当未知（0），绝不让统计把入库本身拖挂。
    try:
        total_planned = 0 if metadata_only else _count_candidates(paths)
    except Exception:
        total_planned = 0
    current_name = [""]
    # 宿主指定的**实时**进度文件（1.8.1）：DSH 的入库卡片要「在对话里实时看到进度」。
    # progress_path 只在引擎自己 fork 的异步任务里才写；同步入库（篇数 ≤ 阈值）期间
    # 宿主完全读不到数字，卡片只能转圈。live_progress_path 由宿主给，两条路径都写：
    # 同步原地写，异步由子进程经 job payload 继承后写（见 cmd_ingest_async）。
    live_path = req.get("live_progress_path")
    # 总预算（无人值守）：0 = 不限。调用方传 budget_s，或设环境变量 KB_BATCH_BUDGET_S。
    budget = _BatchBudget(_batch_budget_s(req))

    def _prog(final=False):
        if not progress_path and not live_path:
            return
        body = {"status": "done" if final else "running", "processed": processed,
                "total": total_planned, "current": current_name[0],
                "errors": totals["errors"], "chunks": totals["chunks"],
                # 轮询方/卡片据此知道「这一批没跑完，是被预算停下的」
                "deferred": totals["deferred"],
                "stopped_reason": "budget" if budget.stopped_elapsed is not None else None,
                "elapsed_ms": int((time.time() - t0) * 1000)}
        # 原子写（临时文件 + rename）：轮询方永远读不到半截 JSON
        if progress_path:
            _atomic_write_json(progress_path, body)
        if live_path:
            _atomic_write_json(live_path, body)

    # 首篇之前先落一条：以前首个 progress 出现在第一篇处理完之后，模型下载/解析慢时
    # 轮询方读到的是空 —— "看起来卡死"。有了这条，队列一开始就能显示 0/N。
    _prog()

    try:
        for p in paths:
            p = Path(p)
            if not p.exists():
                files.append({"path": str(p), "status": "error", "error": "not found", "ms": 0})
                totals["errors"] += 1
                processed += 1
                _prog()
                continue
            candidates = sorted(p.rglob("*")) if p.is_dir() else [p]
            for f in candidates:
                if not f.is_file() or f.suffix.lower() not in SUPPORTED_EXTS:
                    continue
                current_name[0] = f.name
                # 立刻把“当前处理的是哪一篇”写给轮询方：以前只在每篇结束时写，
                # 单文件入库整段停在 0/1 且 current 为空，看起来像卡死。
                _prog()
                # 总预算已用尽：本条与后面所有条目一律「跳过并记录」，不再读内容、不再嵌向量。
                # 判据放在**每一条之前**（而不是只在批首），是因为真正拖死无人值守的是
                # 「前 20 篇正常、第 21 篇一张扫描件卡 10 分钟」—— 必须能中途中止。
                if budget.expired():
                    files.append(_defer_entry({"path": str(f)}, budget))
                    totals["deferred"] += 1
                    totals["skipped"] += 1
                    processed += 1
                    _prog()
                    continue
                if metadata_only:
                    _refresh_meta_file(db, f, files, totals)
                else:
                    _ingest_file(db, f, force, files, totals)
                processed += 1
                # 逐文件 commit：把 SQLite 写锁窗口从"整批"缩到"单文件+嵌入"，
                # 避免异步入库运行期间同库的一切命令（含只读）在 connect 处撞锁
                # （子进程首个 INSERT 即开事务，原实现到全部文件处理完才 commit）。
                # 部分成功是合理语义：files[] 逐条带 status，异常时未 commit 文件自然回滚。
                # 预算停下时已有结果就是靠这道 commit 留下来的（不能改成整批一次事务）。
                db.commit()
                _prog()
        # 收尾：把 final 状态写进进度文件，宿主轮询方据此确认「不是卡住而是跑完了」
        _prog(final=True)
        # 纯补向量（先灌文本、后装模型）时 added/updated/meta_changed 都是 0，
        # 但库已经能提供向量检索了；不失效的话同一查询会继续返回补向量前的降级答案（issue #6）。
        if (totals["added"] or totals["updated"] or totals["meta_changed"]
                or totals.get("vectors", 0) > 0):
            db.execute("DELETE FROM cache")
        vectors_missing = db.execute(
            "SELECT COUNT(*) AS n FROM chunks c LEFT JOIN vecs v ON v.chunk_id = c.id "
            "WHERE v.chunk_id IS NULL AND c.weight > 0").fetchone()["n"]
        db.commit()
    finally:
        db.close()
    # 同进程内的写入：立刻清掉内存缓存。跨进程的写入（另一个 CLI / 后台子进程在写同一个库）
    # 由 _search_core 的库文件指纹兜住，所以这里不是唯一防线，但是最快最确定的一层。
    _invalidate_caches("ingest added=%d updated=%d meta=%d vectors=%d"
                       % (totals["added"], totals["updated"], totals["meta_changed"],
                          totals.get("vectors", 0)))
    # A no-op ingest (every file skipped/duplicate, or only zero-chunk documents)
    # must not cold-load the embedding model solely to fill the response metadata.
    # get_embedder() was already attempted if any chunk actually needed a vector.
    emb = _EMBEDDER
    embedding_error = None if emb is not None else _EMBED_ERR
    resp = {
        "ok": True,
        "kb_root": str(Path(kb_root).resolve()),
        # 大批量入库时 files 可能很大（数百条 × 每条 ~150B），响应只回最近 20 条以压缩 JSON
        # （Kimi Work 等 MCP 宿主有 60s/体积限制；完整统计在 totals，files_total 为真实总数）
        "files": files[-20:],
        "files_total": len(files),
        "totals": totals,
        "mode": "metadata_only" if metadata_only else ("rebuild" if rebuild else "ingest"),
        "indexed_with": PARSER_TOKEN,
        "embedding": _EMBED_NAME if emb is not None else None,
        # 向量链路不可用必须显式说明：以前只回 embedding=null，渲染层只剩"N 块 / 0 向量"，
        # 用户既不知道原因、也不知道检索已经降级（issue #2）。
        "embedding_error": embedding_error,
        "vectors_missing": vectors_missing,
        "retry_secs": MODEL_RETRY_SECS,
        # 无人值守的三件套（contract §8.2）：停在哪、停了多少条、逐条记录在哪里。
        # stopped_reason=None 表示这一批从头跑到尾（budget_s=0 时永远为 None）。
        "stopped_reason": "budget" if budget.stopped_elapsed is not None else None,
        "budget_s": budget.seconds,
        "budget_elapsed_s": budget.stopped_elapsed,
        "deferred": totals["deferred"],
        "deferred_files": [f for f in files if f.get("reason") == "budget"][:20],
        # 入库垃圾闸门（KB_JUNK_GATE）拒掉的：空壳 PDF / 错误页 / 拦截页。
        # 与 errors 分开报——它们不是「解析失败」，而是「本来就不该进库」，含原因是给用户核对。
        "rejected": totals.get("rejected", 0),
        "rejected_files": [f for f in files if f.get("status") == "rejected"][:20],
        # 现在跑在 CPU 还是 GPU、torch 是不是 CUDA 版、有没有 OOM 回退过 —— 一次入库就能看清
        "device": device_report(),
        "ms": round((time.time() - t0) * 1000),
    }
    return resp


def _refresh_meta_file(db, f, files, totals):
    """只刷新元数据（`metadata_only`）：重跑解析与 extract_meta，UPDATE docs 的元数据字段，
    **不重切块、不重嵌入、也不动 `indexed_with`**（无需模型，实测约 90 ms/篇；312 篇约 30 s）。
    `indexed_with` 记的是“分块是哪版解析器切的”，刷新元数据时盖成当前 rev 会把分块级陈旧
    信号洗白（2026-11-29 实测：rev4→rev5、chunks 一字未变，而 stale_docs 归零）。

    存在的理由：增量入库按 sha256 跳过未变文件，所以引擎改进元数据抽取后老库不会自愈；
    本函数提供一条秒级、可反复执行的刷新通道。内容已变的文件不动（记 changed），
    因为元数据必须与已入库的正文一致——那属于真正的入库。"""
    t0 = time.time()
    entry = {"path": str(f)}
    try:
        data = f.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        key = str(f.resolve())
        row = db.execute("SELECT id, sha256, title, doi FROM docs WHERE path = ?",
                         (key,)).fetchone()
        if row is None:
            entry.update({"status": "not_indexed", "ms": round((time.time() - t0) * 1000)})
            totals["not_indexed"] += 1
            files.append(entry)
            return
        if row["sha256"] != sha:
            entry.update({"status": "changed",
                          "note": "文件内容已变，元数据刷新跳过（请用 kb_ingest 重入库）",
                          "ms": round((time.time() - t0) * 1000)})
            totals["changed"] += 1
            files.append(entry)
            return
        text, pdf_meta = read_first_page(f)   # 只读首页：元数据判据全在 page1 + pdf_meta 上
        if not text.strip():
            raise ValueError("no text extracted")
        title, authors, year, journal, doi = extract_meta(f, text, pdf_meta)
        # 书 vs 论文（doc_type/publisher）：刷新通道也要补，否则老库里的书永远没有出版社。
        doc_type, publisher = _book_meta(f, text, pdf_meta)
        # 绝不用**空值**覆盖已有的非空值：Zotero 迁移写入的 doi/journal/zotero_key 本来就不在
        # PDF 首页里，无条件覆盖会把它们抹掉（实测丢过 2 篇 DOI）。用非空的新值替换旧值仍然允许，
        # 那正是刷新通道的用途（修正 ".indd" 这类脏标题）。
        prev = db.execute("SELECT title,authors,year,journal,doi,doc_type,publisher FROM docs "
                          "WHERE id=?", (row["id"],)).fetchone()

        keep = _keep_nonempty

        title = keep(title, prev["title"])
        authors = keep(authors, prev["authors"])
        year = keep(year, prev["year"])
        journal = keep(journal, prev["journal"])
        doi = keep(doi, prev["doi"])
        doc_type = keep(doc_type, prev["doc_type"])
        publisher = keep(publisher, prev["publisher"])
        prev_doi = prev["doi"] or None
        changed = (title != prev["title"]) or ((doi or None) != prev_doi)
        # **不写 indexed_with**（2026-11-29）：该列记的是"这份文档的分块是哪版解析器切的"。
        # metadata_only 只重抽元数据、不重切块，把它盖成当前 PARSER_TOKEN 会把"分块陈旧"的
        # 信号洗白（实测 rev4→rev5、chunks 一字未变，而 stale_docs 归零），用户从此失去
        # "该整库重灌"的提示。刷新后仍应显示旧 rev，直到真重灌。
        db.execute("UPDATE docs SET title=?,authors=?,year=?,journal=?,doi=?,doc_type=?,"
                   "publisher=? WHERE id=?",
                   (title, authors, year, journal, doi, doc_type, publisher, row["id"]))
        totals["meta_updated"] += 1
        if changed:
            totals["meta_changed"] += 1
        entry.update({"status": "meta_updated", "changed": changed, "title": title,
                      "year": year, "doi": doi, "ms": round((time.time() - t0) * 1000)})
    except Exception as e:  # 单篇失败不能中断整批
        totals["errors"] += 1
        entry.update({"status": "error", "error": f"{type(e).__name__}: {e}"[:300],
                      "ms": round((time.time() - t0) * 1000)})
    files.append(entry)


def _kb_embed_meta(db):
    """库内记录的嵌入模型/维度；没有记录时返回 None（老库、纯关键词库）。"""
    try:
        row = db.execute("SELECT value FROM meta WHERE key = 'embed'").fetchone()
    except sqlite3.OperationalError:
        return None
    if row is None:
        return None
    try:
        data = json.loads(row["value"])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _record_embed_meta(db, vec):
    """写向量时记录模型名与维度：检索期据此判断"库和模型是否配套"。"""
    try:
        dim = len(vec) if vec is not None else 0
        if not dim:
            return
        payload = json.dumps({"model": _EMBED_NAME or "",
                              "dim": int(dim)}, ensure_ascii=False)
        db.execute("INSERT INTO meta(key, value) VALUES('embed', ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (payload,))
    except Exception:
        pass


def _embed_new_chunks(db, doc_id):
    """Embed chunks that have no vector yet; returns count (0 when model absent)."""
    rows = db.execute(
        "SELECT id, text FROM chunks WHERE doc_id = ? AND weight > 0 AND id NOT IN "
        "(SELECT chunk_id FROM vecs)", (doc_id,)).fetchall()
    if not rows:
        return 0
    # Do not load the embedding model just to discover there is nothing to embed.
    # Short/no-body documents can legitimately yield zero chunks; in a background
    # job a cold model load would otherwise add ~17 s to every such batch.
    if get_embedder() is None:
        return 0
    vecs = encode([r["text"] for r in rows])
    db.executemany("INSERT OR REPLACE INTO vecs(chunk_id, vec) VALUES(?, ?)",
                   [(r["id"], pack_vec(v)) for r, v in zip(rows, vecs)])
    _record_embed_meta(db, vecs[0] if len(vecs) > 0 else None)
    # Commit the vectors before the caller starts optional figure extraction;
    # the write lock must not span a slow model call or PDF rendering.
    db.commit()
    return len(rows)


def _ingest_figures_if_missing(db, doc_id, f, totals):
    """增量入库的 skipped/duplicate 分支里补图：只在 figures 表没有这篇的行时抽。

    为什么需要：图是 1.8.0 才有的维度，而"内容没变就跳过"是入库的默认路径 —— 不在这里
    补，老库升级后必须单独记一条 figures 命令。有行时这里只是一条 COUNT，代价可忽略。
    """
    if not KB_FIG_INGEST or f.suffix.lower() != ".pdf":
        return 0
    try:
        # extract_figures 自己区分：已有且已完成 → skipped；上次 truncated → 从 next_page 续抽。
        # 这里不能再用“有一行就 return”挡住续抽（被预算截断的长文档会永远补不齐）。
        st = extract_figures(db, doc_id, f)
        n = int(st.get("added") or 0)
        if n:
            totals["figures"] = totals.get("figures", 0) + n
        return n
    except Exception:                                        # noqa: BLE001
        return 0


# ---------------------------------------------------------------- 入库垃圾闸门
# 为什么需要：下载/抓取失败会在磁盘上留下「文件在、正文不在」的条目——404 壳
# （"Access Denied"）、Cloudflare 拦截页（"Making sure you're not a bot!"）、登录墙。
# 它们**有文本层**，所以走不到 "no text extracted" 那条分支，会被当成正常文献入库：
# 进 docs、进分块、进检索语料（实测 papers/ 8 个文件里 2 个是这种，25%）。
#
# 判据刻意保守（误判 = 真文献进不了库），两条**同时**成立才拒：
#   ① 正文极短（< KB_JUNK_MIN_CHARS，默认 400 字符）——一页式摘要/短讯也远超它；
#   ② 命中错误页特征串（access denied / not a bot / just a moment / 人机验证…），
#      且页数未知或 ≤1（多页正文里偶然出现 "forbidden" 不算）。
# 小体积是进一步检查的条件，而不是单独判死的依据：PDF < KB_JUNK_MIN_BYTES
# （默认 4096 B）也先走一次解析；有正文就继续正常判定/索引，只有小且确实没有
# 可读正文（或根本无法打开）才判空壳。加密、扫描件、解析异常保留原有分类。
# 关掉：KB_INGEST_JUNK=0（急着灌库时）；调阈值：KB_JUNK_MIN_CHARS / KB_JUNK_MIN_BYTES。
KB_JUNK_GATE = os.environ.get("KB_INGEST_JUNK", "1").strip().lower() not in (
    "0", "false", "off", "no")
KB_JUNK_MIN_BYTES = int(_env_float("KB_JUNK_MIN_BYTES", 4096))
KB_JUNK_MIN_CHARS = int(_env_float("KB_JUNK_MIN_CHARS", 400))
KB_JUNK_MAX_CHARS = int(_env_float("KB_JUNK_MAX_CHARS", 6000))

# 强特征：反爬/拦截页的标志句。几乎总是写在页面最前面，且整页都很短。
# 命中条件放宽到「开头 300 字符 + 全文 ≤ KB_JUNK_MAX_CHARS + 页数 ≤ 3」——
# 实测 Anubis/Cloudflare 页会排成 2 页、正文 1399 字符，只靠"短"判不出来。
_JUNK_STRONG_RE = re.compile(
    r"not a bot|not a robot|access denied|access to this page has been denied|"
    r"checking your browser|just a moment|enable javascript|"
    r"verify you are human|robot check|人机验证|访问被拒绝|拒绝访问|验证码",
    re.I)
# 弱特征：单看不足以判（正文里也可能出现），必须"正文极短 + 单页"才算。
_JUNK_WEAK_RE = re.compile(
    r"forbidden|page not found|404 not found|captcha|"
    r"sign in to (?:continue|view|read)|subscribe to (?:continue|read)|"
    r"institutional (?:access|login)|页面不存在|请开启\s*javascript|"
    r"该内容(?:需要|仅限)|登录后(?:查看|继续)|订阅后(?:查看|继续)",
    re.I)


def _shell_reason(f, size, text=None, pdf_meta=None):
    """小体积 PDF 解析后的空壳判定；体积本身不再足以拒绝。

    text=None 表示尚未检查正文（旧调用只给 size 时必须放行）；
    解析后传 text 与 pdf_meta：有正文/有非文本内容/加密都不判空壳。
    """
    if not KB_JUNK_GATE or Path(str(f)).suffix.lower() != ".pdf":
        return None
    if not size or size >= KB_JUNK_MIN_BYTES or text is None:
        return None
    if str(text).strip():
        return None
    if isinstance(pdf_meta, dict) and (pdf_meta.get("_has_nontext") or pdf_meta.get("_encrypted")):
        return None
    if isinstance(pdf_meta, dict) and pdf_meta.get("_unopenable"):
        return "空壳 PDF（%d B < %d B，无法解析出正文）" % (size, KB_JUNK_MIN_BYTES)
    return "空壳 PDF（%d B < %d B，无正文）" % (size, KB_JUNK_MIN_BYTES)


def _small_pdf_unopenable(f):
    """小 PDF 的 read_document 抛错后，区分“根本打不开的伪壳”与加密/其它解析异常。"""
    try:
        import fitz
        doc = fitz.open(str(f))
        doc.close()
        return False
    except Exception:                                           # noqa: BLE001
        return True


def _small_pdf_has_nontext(f):
    """有效小 PDF 无文本层时，检查是否其实是有图/矢量的扫描件。"""
    try:
        import fitz
        doc = fitz.open(str(f))
        try:
            for page in doc:
                try:
                    if page.get_images(full=True):
                        return True
                except Exception:                               # noqa: BLE001
                    pass
                try:
                    if page.get_drawings():
                        return True
                except Exception:                               # noqa: BLE001
                    pass
            return False
        finally:
            doc.close()
    except Exception:                                           # noqa: BLE001
        return True


def _junk_reason(text, title, pdf_meta):
    """错误页/拦截页判定：返回拒绝理由或 None。判据见上方 KB_JUNK_GATE 说明。

    注意**不要**把「正文短」单独当理由：补充材料、短讯、单页 Letter 都可能只有几百字符，
    那类必须照常入库。只有「短 + 命中错误页特征」同时成立才拒，且分强弱两档：
      · 强特征（not a bot / access denied / checking your browser…）：开头 300 字符命中
        即拒，但要求全文 ≤ KB_JUNK_MAX_CHARS、页数 ≤ 3 ——实测拦截页会排成 2 页、1399 字符；
      · 弱特征（forbidden / captcha / 404…）：必须正文 ≤ KB_JUNK_MIN_CHARS 且单页。
    标题命中强特征同样拒（"Access Denied" / "Making sure you're not a bot!" 都是实测案例）。
    """
    if not KB_JUNK_GATE:
        return None
    body = (text or "").strip()
    pages = None
    if isinstance(pdf_meta, dict):
        try:
            pages = int(pdf_meta.get("_pages"))
        except (TypeError, ValueError):
            pages = None
    # ① 强特征
    if len(body) <= KB_JUNK_MAX_CHARS and (pages is None or pages <= 3):
        m = _JUNK_STRONG_RE.search(body[:300]) or _JUNK_STRONG_RE.search(title or "")
        if m:
            return ("疑似错误页/拦截页（命中「%s」，正文 %d 字符 / %s 页）"
                    % (m.group(0)[:40], len(body), pages if pages is not None else "?"))
    # ② 弱特征
    if len(body) <= KB_JUNK_MIN_CHARS and (pages is None or pages <= 1):
        m = _JUNK_WEAK_RE.search(body[:1500]) or _JUNK_WEAK_RE.search(title or "")
        if m:
            return ("疑似错误页/拦截页（命中「%s」，正文 %d 字符）" % (m.group(0)[:40], len(body)))
    return None


def _delete_doc_rows(db, doc_id):
    """删掉一篇文档的全部索引行（分块/向量/插图/缓存）。垃圾闸门清历史垃圾时用。

    只删**库里同一路径**那一条：调用点是"force 重灌时同路径被判成垃圾"，删掉的正是它
    自己。绝不按标题模糊删——判据保守，但删除动作必须是最小、可解释的。
    """
    db.execute("DELETE FROM vecs WHERE chunk_id IN "
               "(SELECT id FROM chunks WHERE doc_id = ?)", (doc_id,))
    db.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    try:                                    # figures 是 v5 才有的表，老库可能还没建
        db.execute("DELETE FROM figures WHERE doc_id = ?", (doc_id,))
    except sqlite3.OperationalError:
        pass
    db.execute("DELETE FROM docs WHERE id = ?", (doc_id,))
    db.execute("DELETE FROM cache")


def _ingest_file(db, f, force, files, totals, meta=None):
    t0 = time.time()
    entry = {"path": str(f)}
    try:
        data = f.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        key = str(f.resolve())
        row = db.execute("SELECT id, sha256, title, authors, year, journal, doi, doc_type, "
                         "publisher, zotero_key FROM docs WHERE path = ?", (key,)).fetchone()
        content_changed = row is None or row["sha256"] != sha
        if row is not None and row["sha256"] == sha and not force:
            n = db.execute(
                "SELECT COUNT(*) AS n FROM chunks WHERE doc_id = ?", (row["id"],)).fetchone()["n"]
            # 补齐历史缺失的向量：模型不可用时入库不会建向量，而增量入库会跳过内容未变的文件，
            # 所以"修好环境后重跑 kb_ingest"以前永远补不回来（只能 rebuild=true 全量重灌，
            # 312 篇约 322 s）——见 issue #2。向量齐全时这只是一条 SELECT，代价可忽略。
            n_vec = _embed_new_chunks(db, row["id"])
            # 插图是后加的维度：老库（本特性之前入库的）没有 figures 行，而增量入库按 sha256
            # 直接 skip —— 不在这里顺手补，用户就必须记住单独跑一次 figures 命令。补图是
            # 幂等且便宜的（有行就 return，只有一条 COUNT），所以"重跑一次 kb_ingest"应当就够了。
            fig_added = _ingest_figures_if_missing(db, row["id"], f, totals)
            # 内容没变也能补权威元数据（kb_zotero 通道）：journal/doi/zotero_key 只在那边有，
            # 不补的话"已经入库"的文献永远显示不出期刊，图注也就只能写年份。
            if meta:
                _fill = {k: v for k, v in (("title", meta.get("title")),
                                           ("authors", meta.get("authors")),
                                           ("year", meta.get("year")),
                                           ("journal", meta.get("journal")),
                                           ("doi", meta.get("doi")),
                                           ("publisher", meta.get("publisher")),
                                           ("doc_type", meta.get("doc_type")),
                                           ("zotero_key", meta.get("_zotero_key")))
                         if v not in (None, "")}
                if _fill:
                    db.execute("UPDATE docs SET " + ", ".join("%s=?" % c for c in _fill)
                               + " WHERE id=?", list(_fill.values()) + [row["id"]])
                    db.execute("DELETE FROM cache")
            entry.update({"status": "skipped", "chunks": n, "vectors": n_vec,
                          "figures": fig_added,
                          "ms": round((time.time() - t0) * 1000)})
            totals["vectors"] += n_vec
            totals["skipped"] += 1
            files.append(entry)
            return
        # 小体积只是“需要进一步检查”的条件；已有正文的小 PDF 不再在解析前被误拒。
        small_pdf = bool(KB_JUNK_GATE and f.suffix.lower() == ".pdf"
                         and len(data) < KB_JUNK_MIN_BYTES)
        dup = db.execute("SELECT id, path FROM docs WHERE sha256 = ? AND path != ?",
                         (sha, key)).fetchone()
        if dup is not None and not force:  # same content already indexed elsewhere
            # 与 skipped 分支同理：内容已在别处入库 ≠ 那篇的向量是齐的。模型不可用时入库过的
            # 文档同样会 0 向量，这里也补一次缺失向量（否则"重复内容"永远补不上，
            # 用户只能 rebuild=true 全量重灌）。
            n_vec = _embed_new_chunks(db, dup["id"])
            fig_added = _ingest_figures_if_missing(db, dup["id"], f, totals)
            # 改址：内容相同、但库里记的旧路径已经不存在（Zotero 数据目录搬家是最常见成因）。
            # 不修这一步，209 篇文献会永远"有内容、无文件"：figures 抽不了、rebuild 修不了、
            # 证据里的路径全是死的。新路径已被别的行占用时不抢（那是真的两份副本）。
            old_path = dup["path"]
            repathed = False
            if old_path and not Path(str(old_path)).exists():
                taken = db.execute("SELECT id FROM docs WHERE path = ?", (key,)).fetchone()
                if taken is None:
                    st2 = f.stat()
                    db.execute("UPDATE docs SET path=?, mtime=?, size=? WHERE id=?",
                               (key, st2.st_mtime, st2.st_size, dup["id"]))
                    repathed = True
                    totals["repathed"] = totals.get("repathed", 0) + 1
            if meta:
                # 内容没变也把权威元数据（Zotero）补上：journal / doi / zotero_key 只在
                # kb_zotero 通道里有，跳过分支不补的话这些字段永远空着。
                _fill = {k: v for k, v in (("title", meta.get("title")),
                                           ("authors", meta.get("authors")),
                                           ("year", meta.get("year")),
                                           ("journal", meta.get("journal")),
                                           ("doi", meta.get("doi")),
                                           ("publisher", meta.get("publisher")),
                                           ("doc_type", meta.get("doc_type")),
                                           ("zotero_key", meta.get("_zotero_key")))
                         if v not in (None, "")}
                if _fill:
                    db.execute("UPDATE docs SET " + ", ".join("%s=?" % c for c in _fill)
                               + " WHERE id=?", list(_fill.values()) + [dup["id"]])
                    if _fill.get("journal") or _fill.get("doi"):
                        db.execute("DELETE FROM cache")
            entry.update({"status": "repath" if repathed else "duplicate", "of": old_path,
                          "vectors": n_vec, "figures": fig_added,
                          "ms": round((time.time() - t0) * 1000)})
            totals["duplicates"] = totals.get("duplicates", 0) + 1
            totals["vectors"] += n_vec
            files.append(entry)
            return
        reject_reason = None
        text, pdf_meta = "", None
        try:
            text, pdf_meta = read_document(f)
        except Exception:
            if small_pdf and _small_pdf_unopenable(f):
                reject_reason = _shell_reason(f, len(data), "", {"_unopenable": True})
            else:
                raise
        if reject_reason is None and not text.strip():
            if small_pdf:
                if not isinstance(pdf_meta, dict):
                    pdf_meta = {}
                pdf_meta["_has_nontext"] = _small_pdf_has_nontext(f)
                reject_reason = _shell_reason(f, len(data), text, pdf_meta)
            if reject_reason is None:
                raise ValueError("no text extracted")
        if reject_reason:
            totals["rejected"] = totals.get("rejected", 0) + 1
            entry.update({"status": "rejected", "reason": reject_reason})
            # force 重灌到一篇历史垃圾：顺手把旧行清掉，否则"报告说拒绝、库还在"。
            if row is not None:
                _delete_doc_rows(db, row["id"])
                entry["removed"] = True
            entry["ms"] = round((time.time() - t0) * 1000)
            files.append(entry)
            return
        title, authors, year, journal, doi = extract_meta(f, text, pdf_meta)
        zotero_key = None
        if meta:  # authoritative metadata override (e.g. Zotero)
            title = meta.get("title") or title
            authors = meta.get("authors") or authors
            year = meta.get("year") or year
            journal = meta.get("journal") or journal
            doi = meta.get("doi") or doi
            zotero_key = meta.get("_zotero_key")
        # 错误页/拦截页闸门（解析之后）：有文本层、但正文就是一句 "Access Denied" 的那种。
        # 放在权威元数据覆盖之后，因为 Zotero/Crossref 的标题也可能直接暴露它。
        junk = _junk_reason(text, title, pdf_meta)
        if junk:
            totals["rejected"] = totals.get("rejected", 0) + 1
            entry.update({"status": "rejected", "reason": junk, "title": title})
            if row is not None:             # 同上：历史垃圾在 force 重灌时被清掉
                _delete_doc_rows(db, row["id"])
                entry["removed"] = True
            entry["ms"] = round((time.time() - t0) * 1000)
            files.append(entry)
            return
        # 书 vs 论文：书的「期刊」槽位要写出版社（作者实测：两本书 → 期刊未记录）。
        doc_type, publisher = _book_meta(f, text, pdf_meta)
        if meta:                                     # Zotero 条目类型/出版社优先
            doc_type = meta.get("doc_type") or doc_type
            publisher = meta.get("publisher") or publisher
        paras = (pdf_meta or {}).get("_paras")          # [(PDF页码或None, 段文本)]
        chunks = chunk_document(text, paras=paras)
        seen, uniq = set(), []
        for sec, w, t, ps, pe, gs, ge in chunks:
            h = hashlib.sha1(t.encode("utf-8")).hexdigest()
            if h in seen:
                continue
            seen.add(h)
            uniq.append((sec, w, t, ps, pe, gs, ge))
        chunks = uniq
        st = f.stat()
        if row is not None:
            # **不拿空值覆盖库里的非空元数据**（与 metadata_only 同一口径）：
            # 权威值（Crossref 的 journal / Zotero 的 doi·journal·publisher）不在 PDF 正文里，
            # 而 rebuild 会重跑 extract_meta —— 不合并就会把它们洗掉。实测 2026-12-07：
# 一次 rebuild 把 Example Journal A / Example Journal B 三个期刊名变成 NULL（离线抽不到，
            # Crossref 才补上的）。新值非空时仍然允许覆盖（那正是重解析的意义）。
            title = _keep_nonempty(title, row["title"])
            authors = _keep_nonempty(authors, row["authors"])
            year = _keep_nonempty(year, row["year"])
            journal = _keep_nonempty(journal, row["journal"])
            doi = _keep_nonempty(doi, row["doi"])
            doc_type = _keep_nonempty(doc_type, row["doc_type"])
            publisher = _keep_nonempty(publisher, row["publisher"])
            if zotero_key is None:
                zotero_key = row["zotero_key"]
            db.execute(
                "UPDATE docs SET title=?,authors=?,year=?,journal=?,doi=?,kind=?,"
                "sha256=?,size=?,mtime=?,chunk_count=?,indexed_at=?,zotero_key=?,"
                "indexed_with=?,doc_type=?,publisher=? WHERE id=?",
                (title, authors, year, journal, doi, f.suffix.lower().lstrip("."),
                 sha, st.st_size, st.st_mtime, len(chunks), time.time(), zotero_key,
                 PARSER_TOKEN, doc_type, publisher, row["id"]))
            doc_id = row["id"]
            db.execute("DELETE FROM vecs WHERE chunk_id IN "
                       "(SELECT id FROM chunks WHERE doc_id = ?)", (doc_id,))
            db.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            status = "updated"
        else:
            cur = db.execute(
                "INSERT INTO docs(path,title,authors,year,journal,doi,kind,sha256,"
                "size,mtime,chunk_count,indexed_at,zotero_key,indexed_with,doc_type,publisher) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, title, authors, year, journal, doi, f.suffix.lower().lstrip("."),
                 sha, st.st_size, st.st_mtime, len(chunks), time.time(), zotero_key,
                 PARSER_TOKEN, doc_type, publisher))
            doc_id = cur.lastrowid
            status = "added"
        db.executemany(
            "INSERT INTO chunks(doc_id,section,weight,seq,text,para_start,para_end,page_start,page_end) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            [(doc_id, sec, w, i, t, ps, pe, gs, ge)
             for i, (sec, w, t, ps, pe, gs, ge) in enumerate(chunks)])
        # Release the write transaction before a possible cold model load/encode.
        # Docs/chunks are already durable; if embedding is interrupted, the
        # existing skipped/duplicate paths backfill missing vectors.
        db.commit()
        n_vec = _embed_new_chunks(db, doc_id)
        # 真实插图：入库时顺手把图裁出来（单篇有预算上限，失败不影响入库）。
        # 关掉的方式：KB_FIGURES_INGEST=0（急着灌库时不抽图，事后再 figures 命令补）。
        if KB_FIG_INGEST and f.suffix.lower() == ".pdf":
            # force 只在"这份 PDF 内容变了"（status == updated）时传：
            # 换了版本却不重抽，库里会继续显示旧 PDF 的图（图与正文对不上，比没图更糟）；
            # 而 rebuild=true / 普通重复入库不该无条件重抽——图没变，白花 0.2–3 s/篇。
            _figst = extract_figures(db, doc_id, f, force=(status == "updated" and content_changed))
            entry["figures"] = _figst.get("added", 0)
            totals["figures"] = totals.get("figures", 0) + _figst.get("added", 0)
            if _figst.get("error"):
                entry["figures_error"] = _figst["error"]
            elif _figst.get("truncated"):
                entry["figures_truncated"] = True
        totals[status] += 1
        totals["chunks"] += len(chunks)
        totals["vectors"] += n_vec
        entry.update({"status": status, "chunks": len(chunks), "vectors": n_vec,
                      "title": title, "year": year,
                      "ms": round((time.time() - t0) * 1000)})
    except Exception as e:  # per-file failure must not kill the batch
        totals["errors"] += 1
        entry.update({"status": "error", "error": f"{type(e).__name__}: {e}"[:300],
                      "ms": round((time.time() - t0) * 1000)})
    files.append(entry)


# ---------------------------------------------------------------- figures（真实插图）
# 目标：让**对话输出**里能直接放出文献原图。工具结果只有文本通道，所以链路是：
#   PDF 页面 → 裁出图形区域 → 落盘 <库根>/figures/<doc_id>/p012-f1.png
#   → 检索结果带 path/url/md → 模型把 `![图注](<路径>)` 写进回复 → 客户端按路径取图。
# 三条设计取舍（改之前先读）：
#   ① 落盘、不内联 base64 —— 一张 150 KB 的图 base64 后二十万字符，塞进工具结果等于烧 token；
#      客户端按路径惰性取图是零 token，还能缓存/放大/另存。
#   ② 抽取在**入库**与 `figures` 命令里做，检索路径只读索引 —— quick 检索不能因为配图变慢。
#   ③ 只收「有 Fig./Table/图 图注」或「足够大的内嵌位图」的区域 —— 页眉 logo、装饰横线、
#      公式碎片都会被这两条挡掉（实测：不挡时每页多出 2–3 张垃圾图）。
KB_FIG_INGEST = os.environ.get("KB_FIGURES_INGEST", "1").strip().lower() not in (
    "0", "false", "off", "no")
KB_FIG_DPI = int(_env_float("KB_FIG_DPI", 150))                 # 裁切渲染分辨率
KB_FIG_MAX_PX = int(_env_float("KB_FIG_MAX_PX", 1400))          # 长边上限（超过就缩）
KB_FIG_PER_PAGE = int(_env_float("KB_FIG_PER_PAGE", 4))         # 每页最多几张
KB_FIG_PER_DOC = int(_env_float("KB_FIG_PER_DOC", 60))          # 每篇最多几张
KB_FIG_BUDGET_S = _env_float("KB_FIG_BUDGET_S", 90.0)           # 单篇抽取时间预算
KB_FIG_LIMIT = int(_env_float("KB_FIG_LIMIT", 2))               # 每条证据最多挂几张
KB_FIG_PNG_MAX = int(_env_float("KB_FIG_PNG_MAX", 260000))      # PNG 超过就转 JPEG
KB_FIG_JPEG_Q = int(_env_float("KB_FIG_JPEG_Q", 86))

_FIG_CAP_RE = re.compile(
    r"^\s*(?:fig(?:ure)?\.?|table|scheme|图|表)\s*[0-9\u0661-\u0669\uff10-\uff19IVXivx]", re.I)
_FIG_LABEL_RE = re.compile(
    r"^\s*(fig(?:ure)?\.?|scheme|table|图|表)\s*([0-9\u0661-\u0669\uff10-\uff19IVXivx]{1,6})", re.I)
_FIG_KIND = {"figure": "Fig", "fig": "Fig", "scheme": "Scheme", "table": "Table",
             "图": "图", "表": "表"}


def _fig_kb_root(db):
    """库根 = kb.sqlite 所在目录。图跟着库走，不跟着 cwd 走（cwd 会变，库不会）。"""
    try:
        row = db.execute("PRAGMA database_list").fetchone()
        if row is not None and len(row) > 2 and row[2]:
            return Path(str(row[2])).resolve().parent
    except Exception:                                       # noqa: BLE001
        pass
    return Path(resolve_kb_root(None)).resolve()


def _fig_blocks(page):
    """(Rect, text) 列表：只取正文文本块，坐标与 get_pixmap 的 clip 同一套（左上原点）。"""
    import pymupdf as fitz
    out = []
    for b in page.get_text("blocks"):
        x0, y0, x1, y1, txt, _no, btype = b[:7]
        if btype != 0 or not txt.strip():
            continue
        out.append((fitz.Rect(x0, y0, x1, y1), " ".join(txt.split())))
    return sorted(out, key=lambda t: (t[0].y0, t[0].x0))


KB_FIG_CAPTION_GAP = _env_float("KB_FIG_CAPTION_GAP", 26.0)   # 图注续收的行距阈值（pt）
KB_FIG_CAPTION_EXT = _env_float("KB_FIG_CAPTION_EXT", 220.0)   # 图注最多往下收多长（pt）


def _fig_caption(blocks, rect, max_gap=None, max_ext=None):
    """图注：先找图**下方**紧邻的、以 Fig./Table/图 开头的块；没有就找图上方紧邻的。

    图注常常**压在内嵌位图的 bbox 里面**（位图 bbox 比图形本体大，图注是矢量文字），
    所以判定用「落在图下半部分以下」而不是「严格在图底边以下」。
    返回 (label, caption)：label 形如 "Fig 3" / "表 2"，caption 是纯文本（≤600 字）。
    """
    max_gap = KB_FIG_CAPTION_GAP if max_gap is None else max_gap
    max_ext = KB_FIG_CAPTION_EXT if max_ext is None else max_ext

    def run(seq, edge, below):
        picked, bottom = [], edge
        for r, txt in seq:
            if below:
                if r.y0 < rect.y0 + 0.55 * rect.height:
                    continue
                if r.y0 > bottom + max_gap:
                    if picked:
                        break
                    continue
                if not picked and not _FIG_CAP_RE.match(txt):
                    continue
                if picked and r.x0 < rect.x0 - 40:        # 收到隔壁栏去了
                    break
                picked.append(txt)
                bottom = max(bottom, r.y1)
                if bottom - rect.y1 > max_ext:
                    break
            else:
                if r.y1 > rect.y0 - 4:
                    continue
                if bottom - r.y1 > max_gap:
                    if picked:
                        break
                    continue
                if not picked and not _FIG_CAP_RE.match(txt):
                    continue
                picked.append(txt)
                bottom = min(bottom, r.y0)
                if rect.y0 - bottom > max_ext:
                    break
        return picked

    picked = run(blocks, rect.y1, True)
    if not picked:
        picked = list(reversed(run(list(reversed(blocks)), rect.y0, False)))
    if not picked:
        return None, ""
    text = " ".join(picked)
    # PDF 文本层里的软连字符（\u00ad）与零宽字符会跟着图注进 markdown：
    # 图注变成 "All-\u00advdW" 这种断字符，alt 文本和检索都对不上。统一清掉。
    text = re.sub(r"[\u00ad\u200b\u200c\u200d\ufeff]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    label = None
    m = _FIG_LABEL_RE.match(text)
    if m:
        kind = _FIG_KIND.get(re.sub(r"[.\s]", "", m.group(1)).lower())
        if kind:
            label = "%s %s" % (kind, m.group(2))
    return label, text[:600]


def _fig_regions(page):
    """候选图形区域：内嵌位图 + 矢量图形聚类（cluster_drawings 自带版面聚类，比手写合并稳）。"""
    import pymupdf as fitz
    area = page.rect.width * page.rect.height
    out = []
    try:
        for info in page.get_image_info():
            rect = fitz.Rect(info["bbox"])
            if rect.width < 90 or rect.height < 60:
                continue
            out.append(("raster", rect))
    except Exception:                                       # noqa: BLE001
        pass
    try:
        clusters = [fitz.Rect(r) for r in page.cluster_drawings()]
    except Exception:                                       # noqa: BLE001
        clusters = []
    for rect in clusters:
        if rect.width < 100 or rect.height < 80:
            continue
        out.append(("vector", rect))
    return out, area


def _fig_trim(img):
    """剥掉四周的空白带（内嵌位图的 bbox 常比可见图形大一圈）。

    只剥**完全没墨**的边：图内的面板间距/分割线有墨，不会被误伤；四边都做
    （上下左右），因为双栏版式里位图 bbox 经常连右栏白边也包进去。
    """
    try:
        import numpy as np
    except Exception:                                       # noqa: BLE001
        return img
    a = np.asarray(img.convert("L"))
    h, w = a.shape
    if h < 40 or w < 40:
        return img
    ink = a < 245
    rows = [i for i, v in enumerate(ink.mean(axis=1)) if v > 0.002]
    cols = [i for i, v in enumerate(ink.mean(axis=0)) if v > 0.002]
    if not rows or not cols:
        return img
    pady = max(2, int(h * 0.004))
    padx = max(2, int(w * 0.004))
    return img.crop((max(0, cols[0] - padx), max(0, rows[0] - pady),
                     min(w - 1, cols[-1] + padx), min(h - 1, rows[-1] + pady)))


def _fig_refine(rect, blocks):
    """把「图注 / 上一张图的图注残行」从裁切框里剥出去。

    实测两种噪声都出在这里：内嵌位图的 bbox 比图形大，会把下方图注（它是矢量文字）
    甚至右侧正文一起包进来；页面顶部还常常粘着上一张图的图注残行。做法：框内遇到
    以 Fig./Table/图 开头的块就直接切到它的边缘；靠近上下边缘、高度不足 12% 的大段
    正文（>120 字）也切。切完太薄（<60 pt）就退回原框 —— 宁可带点噪声，也不能给空图。
    """
    out = rect
    for r, txt in blocks:
        inter = r & out
        if inter.is_empty:
            continue
        is_cap = bool(_FIG_CAP_RE.match(txt))
        if not is_cap:
            if len(txt) < 120 or inter.height > 0.12 * max(1.0, out.height):
                continue
        if (r.y0 - out.y0) < (out.y1 - r.y1):           # 块贴着上边：切上
            cut = out.__class__(out.x0, max(out.y0, r.y1 + 4), out.x1, out.y1)
        else:                                          # 块贴着下边：切下
            cut = out.__class__(out.x0, out.y0, out.x1, min(out.y1, r.y0 - 4))
        if cut.height < 60:
            return rect
        out = cut
    return out


def _fig_render(page, rect, dest, stem):
    """裁一块 → 压到对话体积 → 落盘。返回 {path,w,h,bytes} 或 None。

    先降分辨率再降质量是**反的**：先试 PNG（线图/文字最清楚），PNG 超过 KB_FIG_PNG_MAX
    才转 JPEG —— 同一体积下「小一点但清晰的 JPEG」比「大而脏的」可读。
    """
    import io as _io
    from PIL import Image
    clip = (rect + (-1.5, -1.5, 1.5, 1.5)) & page.rect      # 只留 1.5 pt 余量：
    # 余量大了会把刚刚被 _fig_refine 剥掉的图注首行又带回图里（实测 4 pt 就会带回来）。
    if clip.is_empty or clip.width < 8 or clip.height < 8:
        return None
    pix = page.get_pixmap(clip=clip, dpi=KB_FIG_DPI)
    img = Image.open(_io.BytesIO(pix.tobytes("png"))).convert("RGB")
    img = _fig_trim(img)
    w, h = img.size
    if max(w, h) > KB_FIG_MAX_PX:
        s = KB_FIG_MAX_PX / float(max(w, h))
        img = img.resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS)
    buf = _io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    data = buf.getvalue()
    ext = ".png"
    if len(data) > KB_FIG_PNG_MAX:
        buf = _io.BytesIO()
        img.save(buf, format="JPEG", quality=KB_FIG_JPEG_Q, optimize=True, progressive=True)
        data = buf.getvalue()
        ext = ".jpg"
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / (stem + ext)
    path.write_bytes(data)
    for other in (".png", ".jpg"):                      # 同一格换过格式时清掉旧文件
        if other != ext:
            stale = dest / (stem + other)
            if stale.exists():
                try:
                    stale.unlink()
                except OSError:
                    pass
    return {"path": path, "w": img.size[0], "h": img.size[1], "bytes": len(data)}


def _fig_pdf_signature(pdf):
    try:
        st = Path(pdf).stat()
        return {"pdf_size": int(st.st_size), "pdf_mtime_ns": int(st.st_mtime_ns)}
    except OSError:
        return {}


def _load_fig_state(dest, doc_id, pdf):
    """读取 <figures/doc_id>/.state.json；文件、doc_id 或 PDF 指纹不匹配时返回 None。"""
    try:
        path = Path(dest) / ".state.json"
        if not path.is_file():
            return None
        st = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(st, dict) or st.get("version") != 1:
            return None
        if int(st.get("doc_id") or 0) != int(doc_id):
            return None
        sig = _fig_pdf_signature(pdf)
        if not sig or st.get("pdf_size") != sig["pdf_size"] or st.get("pdf_mtime_ns") != sig["pdf_mtime_ns"]:
            return None
        return st
    except Exception:                                         # noqa: BLE001
        return None


def _figures_incomplete(db, doc_id, pdf_path):
    """这篇是否有可续抽的截断状态（与 extract_figures 使用同一指纹校验）。"""
    try:
        pdf = Path(str(pdf_path))
        if pdf.suffix.lower() != ".pdf" or not pdf.exists():
            return False
        dest = _fig_kb_root(db) / "figures" / str(int(doc_id))
        st = _load_fig_state(dest, doc_id, pdf)
        return bool(st and st.get("truncated") and not st.get("done"))
    except Exception:                                         # noqa: BLE001
        return False


def extract_figures(db, doc_id, pdf_path, force=False, budget_s=None, max_doc=None):
    """从一篇 PDF 抽插图写进 figures 表。返回统计 dict；任何失败都不抛（配图不该拖垮入库）。

    预算/每篇上限截断后，在 `<figures>/<doc_id>/.state.json` 记录 next_page 与 PDF
    指纹。force=false 的后续调用（包括入库时的漏图补齐和 kb_figures）会从 next_page 续抽，
    不再因为“表里已有几行”就整篇跳过。max_doc 是该篇的**总张数上限**；被它截断后要传更大的
    max_doc 才能继续，预算截断则可用默认参数反复续抽。
    """
    t0 = time.time()
    stats = {"added": 0, "skipped": 0, "truncated": False, "pages": 0, "ms": 0}
    doc = None
    _have_sp = False
    _sp = None
    try:
        pdf = Path(str(pdf_path))
        if pdf.suffix.lower() != ".pdf" or not pdf.exists():
            stats["error"] = "不是可读的 PDF 文件"
            return stats
        has = db.execute("SELECT COUNT(*) AS n FROM figures WHERE doc_id = ?",
                         (doc_id,)).fetchone()["n"]
        root = _fig_kb_root(db)
        dest = root / "figures" / str(int(doc_id))
        prev_state = _load_fig_state(dest, doc_id, pdf) if has and not force else None
        resuming = bool(has and not force and prev_state and prev_state.get("truncated")
                        and not prev_state.get("done"))
        if has and not force and not resuming:
            stats["skipped"] = has
            stats["ms"] = round((time.time() - t0) * 1000)
            return stats
        import pymupdf as fitz
        budget = KB_FIG_BUDGET_S if budget_s is None else float(budget_s)
        cap = KB_FIG_PER_DOC if max_doc is None else int(max_doc)
        # 注意顺序：先 fitz.open（坏文件/被外部替换的 PDF 会在这里抛），再删旧行。
        doc = fitz.open(str(pdf))
        _sp = "fig_sp_%d" % (int(time.time() * 1000) % 1000000000)
        try:
            db.execute("SAVEPOINT " + _sp)
            _have_sp = True
        except sqlite3.Error:
            _have_sp = False
        if force:
            db.execute("DELETE FROM figures WHERE doc_id = ?", (doc_id,))
            existing_count = 0
            start_page = 0
            limit_rows = cap
        elif resuming:
            existing_count = int(has)
            start_page = max(0, int(prev_state.get("next_page") or 0))
            limit_rows = max(0, cap - existing_count)
        else:
            existing_count = int(has)                 # 正常为 0（has>0 的 force=false 分支已上面返回）
            start_page = 0
            limit_rows = cap
        rows = []
        stopped = None
        next_page = start_page
        if resuming and limit_rows <= 0:
            stopped = "cap"
        else:
            for pno in range(start_page, len(doc)):
                if time.time() - t0 > budget:
                    stopped = "budget"
                    next_page = pno
                    break
                if len(rows) >= limit_rows:
                    stopped = "cap"
                    next_page = pno
                    break
                page = doc[pno]
                cands, area = _fig_regions(page)
                if not cands:
                    continue
                stats["pages"] += 1
                blocks = _fig_blocks(page)
                keep = []
                for kind, rect in cands:
                    ra = rect.get_area()
                    if ra > 0.85 * area:                 # 整页扫描件/通栏底色，不是插图
                        continue
                    label, caption = _fig_caption(blocks, rect)
                    if not caption and ra < 0.08 * area:
                        continue
                    if not caption and kind == "vector":
                        continue
                    keep.append((ra, kind, rect, label, caption))
                keep.sort(key=lambda x: -x[0])
                kept = []
                for cand in keep:                        # 位图与它的矢量聚类会重复，按包含关系去重
                    rect = cand[2]
                    inside = False
                    for old in kept:
                        inter = rect & old[2]
                        if not inter.is_empty and inter.get_area() >= 0.7 * rect.get_area():
                            inside = True
                            break
                    if not inside:
                        kept.append(cand)
                # 页内暂存：一页必须在预算/上限内完整处理后，才把这一页的行写库；
                # 否则 resumed 时同一页会重复插入（或漏掉页内剩余图）。
                page_rows = []
                stop_here = None
                for k, (ra, kind, rect, label, caption) in enumerate(kept[:KB_FIG_PER_PAGE], 1):
                    if len(rows) + len(page_rows) >= limit_rows:
                        stop_here = "cap"
                        break
                    if time.time() - t0 > budget:
                        stop_here = "budget"
                        break
                    crop_rect = _fig_refine(rect, blocks)
                    out = _fig_render(page, crop_rect, dest, "p%03d-f%d" % (pno + 1, k))
                    if out is None:
                        continue
                    rel = out["path"].relative_to(root).as_posix()
                    page_rows.append((doc_id, pno + 1, k, rel, out["w"], out["h"],
                                      out["bytes"], label, caption, time.time()))
                if stop_here is not None:
                    stopped = stop_here
                    next_page = pno
                    break
                rows.extend(page_rows)
        if rows:
            db.executemany(
                "INSERT INTO figures(doc_id,page,idx,path,w,h,bytes,label,caption,created) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
        db.commit()
        total_count = existing_count + len(rows)
        if stopped is None:
            next_page = None
            truncated = False
            done = True
        else:
            truncated = True
            done = False
            next_page = int(next_page)
        state = {"version": 1, "doc_id": int(doc_id),
                 "pdf_size": _fig_pdf_signature(pdf).get("pdf_size"),
                 "pdf_mtime_ns": _fig_pdf_signature(pdf).get("pdf_mtime_ns"),
                 "next_page": next_page, "truncated": truncated, "done": done,
                 "reason": stopped, "count": total_count, "updated_at": time.time()}
        try:
            _atomic_write_json(dest / ".state.json", state)
        except Exception:                                    # noqa: BLE001
            pass
        # 清理不再被引用的旧图（重抽/续抽后都可能留下孤儿）；绝不能删 .state.json。
        try:
            keep_names = {Path(str(r["path"])).name for r in db.execute(
                "SELECT path FROM figures WHERE doc_id = ?", (doc_id,)).fetchall()}
            keep_names.add(".state.json")
            for f in dest.glob("*"):
                if f.is_file() and f.name not in keep_names:
                    f.unlink()
        except OSError:
            pass
        stats["added"] = len(rows)
        stats["truncated"] = truncated
        stats["resumed"] = resuming
        stats["next_page"] = next_page
        stats["reason"] = stopped
        stats["count"] = total_count
    except Exception as e:                                   # noqa: BLE001
        # 只回滚本次抽取的写入；失败发生在 savepoint 之前就什么都不回滚。
        try:
            if locals().get("_have_sp") and _sp:
                db.execute("ROLLBACK TO " + _sp)
                db.execute("RELEASE " + _sp)
        except Exception:                                    # noqa: BLE001
            pass
        stats["error"] = "%s: %s" % (type(e).__name__, str(e)[:200])
    finally:
        try:
            if doc is not None:
                doc.close()
        except Exception:                                    # noqa: BLE001
            pass
    stats["ms"] = round((time.time() - t0) * 1000)
    return stats


def _fig_num(label):
    """"Fig 3" / "表 2" / "Fig. S3" → 图号（用于与正文里的 Fig. N 对照）。

    **S 前缀必须保留**：补充材料图（Fig. S3）与正文 Fig 3 是两张不同的图。旧实现
    `re.search(r"(\\d{1,4})")` 只取第一个数字，`S3 → 3`，于是正文提 "Fig. S3" 时会挂上
    正文 Fig 3 的图（配图错了，模型还会照抄进回复）。返回小写规范化串：`s3` / `3`。
    """
    s = str(label or "").strip()
    m = re.search(r"(?i)(?:fig(?:ure)?|scheme|table|图|表)?\s*\.?\s*(s?\d{1,4})", s)
    return (m.group(1) or "").lower() if m else ""


def _parse_page_filter(raw):
    """`page` 参数 → (lo, hi) 或 None。非法值抛 ValueError（不静默当没传）。

    支持：None/"" → None；整数或 "3" → (3,3)；"3-5" / "3–5" / "3~5" / "3..5" → (3,5)。
    页码是 1 基：0/负数/倒序区间都是调用方的错，报错比"返回全篇"诚实。
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise ValueError("page 必须是页码（1 基整数）或区间如 \"3-5\"")
    if isinstance(raw, (int, float)):
        nums = [int(raw)]
    else:
        s = str(raw).strip()
        m = re.match(r"^\s*(\d{1,5})\s*(?:[-–—~～]|\.\.)\s*(\d{1,5})\s*$", s)
        if m:
            nums = [int(m.group(1)), int(m.group(2))]
        elif re.match(r"^\s*\d{1,5}\s*$", s):
            nums = [int(s)]
        else:
            raise ValueError("page 无法识别：%r（给页码如 3，或区间如 \"3-5\"）" % (s[:20],))
    if any(n < 1 for n in nums):
        raise ValueError("page 是 1 基页码，必须 ≥ 1（收到 %r）" % (str(raw)[:20],))
    lo, hi = (nums[0], nums[-1])
    if hi < lo:
        raise ValueError("page 区间反向：%r（应为 小-大）" % (str(raw)[:20],))
    return (lo, hi)


def _pick_figures(rows, pages=None, labels=None, limit=None, allow_all=False):
    """从一篇的 figures 行里挑最相关的 limit 张：页码落区间 +50，图号命中 +100。

    两条都不命中就不挂（宁可不贴图，也不能把无关的图当证据）：无页码的块只能靠图号，
    连图号也没有时返回空。allow_all=True 是显式索取（kb_figures 无筛选参数）时才放开：
    那种场景用户就是要看这篇的图，按页序全给。
    """
    limit = KB_FIG_LIMIT if limit is None else int(limit)
    if not rows or limit <= 0:
        return []
    if allow_all and not pages and not labels:
        return list(rows)[:limit]
    lo = hi = None
    if pages:
        try:
            lo = int(pages[0]) if pages[0] is not None else None
            hi = int(pages[1]) if len(pages) > 1 and pages[1] is not None else lo
        except (TypeError, ValueError):
            lo = hi = None
    want = _fig_num(labels[0] if isinstance(labels, (list, tuple)) and labels else labels) if labels else ""
    picked = []
    for r in rows:
        score = 0
        if want:
            if _fig_num(r["label"]) == want:
                score += 100
            elif r["label"] is None:
                pass
        if lo is not None:
            if lo <= r["page"] <= (hi if hi is not None else lo):
                score += 50
            else:
                score -= min(40, abs(r["page"] - lo) * 4)
        if score <= 0:
            continue
        # 同分时：有了图号就更看重图号对上的那张，否则按页序
        picked.append((score, r["page"], r["idx"], r))
    picked.sort(key=lambda x: (-x[0], x[1], x[2]))
    return [p[3] for p in picked][:limit]


def _figures_for(db, doc_id, pages=None, labels=None, limit=None, allow_all=False):
    """该文档已落盘插图的候选行（只查索引，不做抽取）。"""
    rows = db.execute(
        "SELECT doc_id, page, idx, path, w, h, bytes, label, caption FROM figures "
        "WHERE doc_id = ? ORDER BY page, idx", (doc_id,)).fetchall()
    return _pick_figures(rows, pages, labels, limit, allow_all=allow_all)


def _figure_public(row, kb_root, journal=None, year=None):
    """figures 行 → 工具/模型可用的对象。

    `url` 用正斜杠（markdown 里最稳），`md` 是**可以直接粘进回复**的整行图片语法：
    DSH 客户端认 `![alt](<本地路径>)` 并自己取图，所以模型不需要理解路径规则。
    `journal` / `year` 带上，模型写图注时不必回查：图注惯例是 `Fig N · p.X — 期刊 · 年份`，
    不抄论文标题（长标题在图下面只会挤成三行）。
    """
    path = Path(kb_root) / str(row["path"])
    url = path.as_posix()
    label = (row["label"] or "").strip()
    alt = (label + " · p." + str(row["page"])) if label else ("p." + str(row["page"]))
    bits = [x.strip() for x in (journal or "", str(year) if year else "") if str(x).strip()]
    cap = (row["caption"] or "").strip()
    # 只抓到 "Figure 1" 这种编号 = 等于没抓到正文（PDF 文本层里只有这一行）：
    # 统一收敛成空串，让渲染层用「（原文无图注）+ 期刊·年份」兜底，不印一句废话。
    if re.fullmatch(r"(?i)(fig(?:ure)?|scheme|table|图|表)\.?\s*\d{1,4}\.?", cap):
        cap = ""
    return {"page": row["page"], "label": label or None,
            "journal": journal or None, "year": year or None,
            # 图注惯例：只写 期刊 · 年份（journal 为空时只有年份），不抄论文标题
            "cite": " · ".join(bits) or None,
            "caption": cap,
            "path": str(path), "url": url,
            "md": "![%s](<%s>)" % (alt, url),
            "w": row["w"], "h": row["h"], "bytes": row["bytes"]}


def _attach_figures(db, entry, doc_id, pages=None, label_hint=None, cache=None,
                    doc_path=None, kind=None, journal=None, year=None):
    """给一条证据挂 figures（真实插图路径）。一次检索里同一篇只查一次索引。

    没有图时**不静默跳过**：给一条 `figures_hint`，让模型知道「这篇能现场生成」还是
    「源 PDF 已经不在了、生不出来」。否则模型只会以为"这库没有图"，永远不会去调 kb_figures。
    """
    kb_root = _fig_kb_root(db)
    if cache is not None and doc_id in cache:
        rows = cache[doc_id]
    else:
        rows = db.execute(
            "SELECT doc_id, page, idx, path, w, h, bytes, label, caption FROM figures "
            "WHERE doc_id = ? ORDER BY page, idx", (doc_id,)).fetchall()
        if cache is not None:
            cache[doc_id] = rows
    if not rows:
        if kind == "pdf" and doc_path:
            if Path(str(doc_path)).exists():
                entry["figures_hint"] = (
                    "kb_figures({doc: %d}) 可现场生成（单篇 0.2–3 s，按页/图号裁）" % int(doc_id))
            else:
                entry["figures_hint"] = (
                    "源 PDF 已不在原路径（%s），补图需先找回文件再 kb_ingest" % Path(str(doc_path)).name)
        return
    picked = _pick_figures(rows, pages, label_hint)
    if not picked:
        # 这篇有图，只是没有命中当前页/图号：告诉模型“可以点名要”，别误以为库里没图
        entry["figures_hint"] = ("这一页没有配图；kb_figures({doc: %d}) 可看全篇 %d 张"
                                 % (int(doc_id), len(rows)))
        return
    # 文件不在了就不挂：回复里出现一张断图的链接，比没有图更糟（库被搬走/手删了图目录）。
    alive = []
    for r in picked:
        pub = _figure_public(r, kb_root, journal, year)
        if Path(pub["path"]).exists():
            alive.append(pub)
    if alive:
        entry["figures"] = alive


def cmd_figures(req):
    """kb_figures：取/补某篇文献的真实插图，返回可直接贴进对话的图片路径。

    定位方式：doc=<id 或标题片段，可逗号分隔多个> / docs=[id,...] / path=<库内 PDF **或目录**> /
    all=true（全库补图）。**按需重跑**是这里的重点：只给要补的那几篇/那个目录，别动全库。
    默认**不重抽**：图已在库里就直接返回（幂等、可反复调）；force=true 才重抽。
    返回的 figures[i].md 是现成的 markdown 图片语法，模型直接粘进回复即可。
    """
    t0 = time.time()
    kb_root = resolve_kb_root(req.get("kb_root"))
    db = connect(kb_root)
    try:
        root = _fig_kb_root(db)
        force = bool(req.get("force"))
        limit = min(max(int(req.get("limit") or 8), 1), 30)
        # page：整数 / "3" / "3-5"。非法值报错而不是静默当"没传" —— 旧实现 `if page_f:`
        # 把 page=0 当没传、"3-5" 也当没传，用户以为筛了页、其实是全篇。
        try:
            pages = _parse_page_filter(req.get("page"))
        except ValueError as e:
            return {"ok": False, "error": str(e), "kb_root": str(_fig_kb_root(db))}
        label = req.get("label")
        targets = []
        matched_by = None
        _alt = []
        ordered = {}                              # id -> row：去重但保留调用方给的顺序

        def _resolve_one(sel):
            """一个选择子 → 若干行：先当 id，再当标题/路径片段（多命中时只取前 8 条并回报 _alt）。"""
            sel = str(sel).strip()
            if not sel:
                return []
            try:
                row = db.execute("SELECT id, path, title, kind, journal, year FROM docs WHERE id = ?",
                                 (int(sel),)).fetchone()
                if row is not None:
                    return [row]
            except (TypeError, ValueError):
                pass
            rows = db.execute(
                "SELECT id, path, title, kind, journal, year FROM docs WHERE title LIKE ? OR path LIKE ? "
                "ORDER BY id LIMIT 25", ("%" + sel + "%", "%" + sel + "%")).fetchall()
            if len(rows) > 1:
                _alt.extend({"id": r["id"], "title": (r["title"] or "")[:80],
                             "file": Path(r["path"]).name} for r in rows[:8])
            return rows[:8]

        if req.get("all"):
            rows = db.execute(
                "SELECT id, path, title, kind, journal, year FROM docs WHERE kind = 'pdf' ORDER BY id").fetchall()
            for r in rows:
                ordered[r["id"]] = r
            matched_by = "all"
        elif req.get("path") not in (None, ""):
            raw = [req["path"]] if not isinstance(req["path"], (list, tuple)) else list(req["path"])
            for one in raw:
                p = Path(str(one))
                if p.is_dir():
                    # 目录 = 一片：取库内路径落在该目录下的所有 PDF（不必先数文件）
                    prefix = str(p.resolve()).rstrip("\\/") + os.sep
                    rows = db.execute(
                        "SELECT id, path, title, kind, journal, year FROM docs WHERE kind = 'pdf' "
                        "AND (path = ? OR path LIKE ?) ORDER BY id",
                        (str(p.resolve()), prefix.replace("%", "") + "%")).fetchall()
                else:
                    want = str(p.resolve())
                    rows = db.execute("SELECT id, path, title, kind, journal, year FROM docs WHERE path = ?",
                                      (want,)).fetchall()
                    if not rows:                 # 大小写/斜杠差异容错
                        rows = db.execute("SELECT id, path, title, kind, journal, year FROM docs WHERE path LIKE ?",
                                          ("%" + p.name,)).fetchall()
                if not rows:
                    return {"ok": False,
                            "error": "这个路径/目录下没有库内文档（先用 kb_ingest 入库）：%s"
                                     % str(one)[:120],
                            "path": str(one)}
                for r in rows:
                    ordered[r["id"]] = r
            matched_by = "path"
        else:
            sels = []
            if req.get("docs"):
                sels.extend(list(req["docs"]) if isinstance(req["docs"], (list, tuple))
                            else [req["docs"]])
            if req.get("doc") not in (None, ""):
                raw = req["doc"]
                if isinstance(raw, (list, tuple)):
                    sels.extend(list(raw))
                else:
                    sels.extend([x for x in re.split(r"[,;\s]+", str(raw)) if x])
            if not sels:
                return {"ok": False,
                        "error": "需要 doc（id / 标题片段 / 逗号分隔多个）/ docs 数组 / "
                                 "path（PDF 或目录）/ all=true 之一"}
            for sel in sels:
                rows = _resolve_one(sel)
                if not rows:
                    return {"ok": False, "error": "没有匹配的文档：%s" % str(sel)[:80]}
                for r in rows:
                    ordered[r["id"]] = r
            matched_by = "id" if len(sels) == 1 else "list"
        targets = list(ordered.values())

        extracted = {"added": 0, "skipped": 0, "errors": [], "truncated": 0, "missing": 0,
                     "deferred": 0}
        # 总预算（无人值守）：extract_figures 自己有**单篇** KB_FIG_BUDGET_S（默认 90 s），
        # 但 all=true / 目录 / 多篇一次几百篇时，单篇预算 × N 仍然是几小时——真正卡死
        # 无人值守的是这个乘法。budget_s 控的是**整批**。
        budget = _BatchBudget(_batch_budget_s(req))
        deferred_rows = []
        results = []
        for row in targets:
            doc_id = row["id"]
            if budget.expired():
                # 预算用尽：这篇不抽、不建目录、不改库 —— 只逐条记下来（带 id/标题/文件）。
                # 全库模式不进 results（与 missing 同口径）；单篇/多篇给一个占位项，
                # 否则 len(results) 一变，响应形状就从 batch 掉到单篇。
                extracted["deferred"] += 1
                one = {"doc": {"id": doc_id, "title": row["title"],
                               "file": Path(str(row["path"])).name,
                               "path": row["path"]},
                       "reason": "budget", "ms": 0}
                deferred_rows.append(one)
                if not req.get("all"):
                    results.append(dict(one, figures=[], count=0, deferred=True))
                continue
            if not Path(str(row["path"])).exists():
                # 库里的路径已经不在了（文件被移走/删除）：不算错误，也不建目录，
                # 只计数 —— 全库补图时 200+ 条这类噪音会把真错误淡掉。
                extracted["missing"] += 1
                if req.get("all"):
                    continue
                results.append({"doc": {"id": doc_id, "title": row["title"],
                                         "file": Path(row["path"]).name,
                                         "path": row["path"]},
                                "figures": [], "count": 0})
                # continue 而不是 break：doc="1,2" 里 1 的文件丢了不该把 2 一起吞掉
                # （旧实现 break，多篇模式下后面的文档静默消失）
                continue
            already = db.execute("SELECT 1 FROM figures WHERE doc_id = ? LIMIT 1",
                                 (doc_id,)).fetchone()
            if force or not already or _figures_incomplete(db, doc_id, row["path"]):
                st = extract_figures(db, doc_id, row["path"], force=force)
                extracted["added"] += st.get("added", 0)
                extracted["skipped"] += st.get("skipped", 0)
                if st.get("truncated"):
                    extracted["truncated"] += 1
                if st.get("error"):
                    extracted["errors"].append({"id": doc_id, "error": st["error"]})
            else:
                extracted["skipped"] += 1      # 已有图、没重抽：如实记一笔，别让 added=0 显得什么都没干
            if req.get("all"):
                # 全库补图的报告口径是"这篇有几张"，不能被 limit 截成 2 张：
                # 直接 COUNT，未筛选的样本（前 3 张）只用于给人看。
                n_all = int(db.execute("SELECT COUNT(*) AS n FROM figures WHERE doc_id = ?",
                                       (doc_id,)).fetchone()["n"])
                sample = _figures_for(db, doc_id, None, None, limit=3, allow_all=True)
                pub = [_figure_public(f, root, row["journal"], row["year"]) for f in sample]
                results.append({"doc": {"id": doc_id, "title": row["title"],
                                        "file": Path(row["path"]).name,
                                        "path": row["path"]},
                                "figures": pub, "count": n_all})
                continue
            figs = _figures_for(db, doc_id, pages, label, limit=limit, allow_all=True)
            pub = [_figure_public(f, root, row["journal"], row["year"]) for f in figs]
            for f in pub:
                if not Path(f["path"]).exists():
                    f["missing"] = True
            # count 一律报"这篇库内共几张"（单篇也照样 COUNT）：以前单篇走 len(pub)，
            # 默认 limit=8 会把 14 张说成 8 张，宿主卡片就会写"共 8 张"。
            n_total = int(db.execute(
                "SELECT COUNT(*) AS n FROM figures WHERE doc_id = ?", (doc_id,)).fetchone()["n"])
            results.append({"doc": {"id": doc_id, "title": row["title"],
                                     "file": Path(row["path"]).name,
                                     "path": row["path"]},
                            "figures": pub, "count": n_total, "returned": len(pub)})
        db.commit()
    finally:
        db.close()

    def _budget_patch(resp):
        """把所有模式共用的出口收一下：预算多少 + 停在哪 + 逐条 deferred 记录。

        没超预算时只补 budget_s（=0 表示不限），绝不把 stopped_reason 写成非 None ——
        这条字段是 guidance 规则 unattended-skip 的触发条件，误报会教模型白写一段汇总。
        """
        resp["budget_s"] = budget.seconds
        resp.setdefault("stopped_reason", None)
        # deferred / deferred_files 无条件是必给的（0/空数组）：响应形状稳定，调用方与
        # guidance 规则不用区分「没这个字段」与「有但为 0」两种情形。
        resp["deferred"] = len(deferred_rows)
        resp["deferred_files"] = deferred_rows[:20]
        if budget.stopped_elapsed is not None:
            resp["stopped_reason"] = "budget"
            resp["budget_elapsed_s"] = budget.stopped_elapsed
            # note 覆盖旧文案：预算没花完的时候，“这篇没有可用的插图/全库没图”都是假结论
            resp["note"] = ("总预算 %g s 已用尽（停在第 %s s）：%d 篇未处理（deferred），"
                             "重跑或调大 budget_s 会继续。"
                             % (budget.seconds, budget.stopped_elapsed, len(deferred_rows)))
        return resp

    if req.get("all"):
        total = sum(r["count"] for r in results)
        with_figs = sum(1 for r in results if r["count"] > 0)
        # docs_missing_file 必须取计数：all 模式下缺失的文档根本不进 results
        # （旧实现从 results 里数 → 这个字段恒为 0，永远不报事实）
        resp = {"ok": True, "mode": "all", "docs": len(results), "docs_with_figures": with_figs,
                "count": total, "extract": extracted,
                "docs_missing_file": int(extracted["missing"]),
                "ms": round((time.time() - t0) * 1000)}
        if total == 0 and budget.stopped_elapsed is None:
            resp["note"] = ("库里没有任何已落盘的插图。确认 PDF 文件还在（kb_stats 的 recent 列表里是绝对路径），"
                            "然后用 kb_figures({doc: <id>}) 单篇试一下。")
        return _budget_patch(resp)
    if len(results) > 1:
        # 一次处理多篇（"哪一片"）：给逐篇结果 + 汇总，别再让调用方逐篇重排一次
        resp = {"ok": True, "mode": "batch", "targets": len(results),
                "docs": results,
                "count": sum(r["count"] for r in results),
                "returned": sum(len(r["figures"]) for r in results),
                "extract": extracted, "matched_by": matched_by,
                "kb_root": str(root), "ms": round((time.time() - t0) * 1000)}
        if _alt:
            resp["other_matches"] = _alt
        return _budget_patch(resp)
    first = results[0]
    resp = {"ok": True, "doc": first["doc"], "figures": first["figures"],
            "count": first["count"], "returned": len(first["figures"]),
            "matched_by": matched_by, "extract": extracted,
            "kb_root": str(root), "ms": round((time.time() - t0) * 1000)}
    if _alt:
        resp["other_matches"] = _alt
    # 文案要分清三种"0 张"：库内本来就没图 / 有图但这次筛选没命中 / 源文件没了。
    # 旧实现对前两种用同一句"这篇没有可用的插图…可试 force=true"，会把一篇本来有 14 张图的
    # 文档说成没图，还诱导模型去重抽（可能命中 force 的删除路径）。
    if not first["figures"]:
        if not Path(first["doc"]["path"]).exists():
            resp["note"] = "源 PDF 已不在原路径（%s）：图只能从 PDF 现场裁，先把文件放回或重新入库。" % first["doc"]["path"]
        elif extracted["errors"]:
            resp["note"] = "抽取失败：%s" % extracted["errors"][0]["error"]
        elif first["count"] == 0:
            resp["note"] = ("这篇没有可用的插图（缩放件/纯文字 PDF/只含矢量公式），"
                            "或图注/尺寸都没达到门槛。可试 force=true 重抽。")
        elif pages is not None:
            resp["note"] = ("这篇库内有 %d 张图，但没有落在第 %d–%d 页的；"
                            "kb_figures({doc: %d}) 可看全篇，或换 page 参数。"
                            % (first["count"], pages[0], pages[1], int(first["doc"]["id"])))
        elif label:
            resp["note"] = ("这篇库内有 %d 张图，但没有图号对得上 %r 的那张（label 按图注编号比，"
                            "如 \"Fig. 3\" / \"Fig. S3\"）；kb_figures({doc: %d}) 可看全篇。"
                            % (first["count"], str(label)[:30], int(first["doc"]["id"])))
        else:
            resp["note"] = ("这篇库内有 %d 张图，但这次一张都没取到；"
                            "kb_figures({doc: %d}) 不带筛选参数再试。" % (first["count"], int(first["doc"]["id"])))
    elif first["count"] > len(first["figures"]):
        resp["truncated"] = True
        resp["note"] = ("这篇共 %d 张，本次按 limit=%d 返回 %d 张；用 page / label 精取，或调大 limit（上限 30）。"
                        % (first["count"], limit, len(first["figures"])))
    return _budget_patch(resp)


# ---------------------------------------------------------------- search

STOP = {"the", "a", "an", "of", "and", "or", "in", "on", "for", "with", "is",
        "are", "was", "were", "be", "to", "by", "from", "as", "at", "that",
        "this", "these", "those", "we", "they", "it", "et", "al", "their", "its"}

FILTER_COLS = {
    "authors": "d.authors", "title": "d.title", "journal": "d.journal",
    "kind": "d.kind", "year": "d.year", "section": "c.section",
}

RRF_K = 60


def extract_terms(query):
    """CJK phrases + bigrams, plus ASCII words (numbers, formulas, terms)."""
    terms, seen = [], set()

    def add(term, kind, w):
        if (term, kind) in seen:
            return
        seen.add((term, kind))
        terms.append((term, kind, w))

    for run in re.findall(r"[\u4e00-\u9fff]+", query):
        r = run.lower()
        add(r, "phrase", 2.0 if len(r) <= 4 else 1.5)
        if len(r) >= 2:
            for i in range(len(r) - 1):
                add(r[i:i + 2], "word", 1.0)
    for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-+.#%]*", query):
        w = w.lower().strip(".-")
        if len(w) < 2 or w in STOP:
            continue
        add(w, "word", 1.0)
    return terms


def _norm_filter_text(s):
    """filters 文本归一化：连字符/下划线/连续空格 → 单空格，并小写。

    实测现场：标题 'Layer-number mapping of graphene on copper' 用不同写法查过 3 遍
    （含 2 次零命中）—— 库里存的是连字符版，查询里是空格版。SQLite 的 LIKE 对 ASCII 本来
    就大小写不敏感，真正的坑是连字符/下划线/空格的不一致。"""
    # 非字符串先强转：filters 里传 `title: 123` 时旧实现直接 AttributeError，整次检索报错。
    return re.sub(r"\s+", " ", re.sub(r"[\-_]+", " ", str(s if s is not None else "").strip().lower()))


def _sq_norm(expr):
    """SQL 侧的同一套归一化（列名由内部常量给出，不含用户输入，无注入面）。"""
    return ("lower(replace(replace(replace(replace(replace(%s,'-',' '),'_',' '),"
            "'  ',' '),'   ',' '),'    ',' '))" % expr)


_NORM_SQL = {"title": _sq_norm("d.title"), "authors": _sq_norm("d.authors"),
             "journal": _sq_norm("d.journal")}


def build_where(filters):
    where, args = [], []
    # 范围过滤（1.8.0）：doc_id = 单篇，path_prefix = 目录/文件。它们不是元数据子串，
    # 必须单独处理，不能落到下面的 LIKE 分支。
    doc_id = (filters or {}).get("doc_id")
    if doc_id is not None and doc_id != "" and not isinstance(doc_id, bool):
        try:
            did = int(doc_id)
        except (TypeError, ValueError):
            did = 0
        if did <= 0 or (isinstance(doc_id, float) and doc_id != did):
            raise ValueError("doc_id 过滤需要正整数（见 kb_stats / 检索结果的 doc_id）")
        where.append("d.id = ?")
        args.append(did)
    elif isinstance(doc_id, bool) or (doc_id is not None and doc_id != ""):
        raise ValueError("doc_id 过滤需要正整数（见 kb_stats / 检索结果的 doc_id）")
    path_prefix = (filters or {}).get("path_prefix")
    if path_prefix is not None and str(path_prefix).strip() != "":
        raw = os.path.expanduser(str(path_prefix).strip())
        p = raw.replace("\\", "/")
        # 相对路径按引擎 cwd 解析成绝对路径，与 docs.path 的存储口径一致。
        if not re.match(r"^[A-Za-z]:/", p) and not p.startswith("/"):
            p = os.path.abspath(p).replace("\\", "/")
        p = p.rstrip("/")
        if re.fullmatch(r"[A-Za-z]:", p):
            p += "/"
        if not p:
            p = "/"
        # Windows 路径大小写不敏感；Linux 上 lower() 最坏只会多包含大小写不同的兄弟目录，
        # 但 docs.path 很少出现这种情形。用 substr 精确比较前缀，不用 LIKE，避免 % / _ 通配。
        spn = "lower(replace(d.path, '\\', '/'))"
        low = p.lower()
        if p.endswith("/") and len(p) <= 3:
            where.append(f"({spn} LIKE ?)")
            args.append(low + "%")
        else:
            where.append(f"({spn} = ? OR substr({spn}, 1, ?) = ?)")
            args.extend([low, len(low) + 1, low + "/"])
    for key, col in FILTER_COLS.items():
        v = filters.get(key)
        if v is None or v == "":
            continue
        if key == "year":
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                where.append(f"{col} = ?")
                args.append(int(v))
            elif isinstance(v, str):
                m = re.match(r"^\s*(>=|<=|>|<|=)?\s*(\d{4})\s*$", v)
                if m:
                    where.append(f"{col} {m.group(1) or '='} ?")
                    args.append(int(m.group(2)))
                else:
                    rng = re.match(r"^\s*(\d{4})\s*[-–—~]\s*(\d{4})\s*$", v)
                    if rng:
                        where.append(f"{col} BETWEEN ? AND ?")
                        args.extend([int(rng.group(1)), int(rng.group(2))])
                    else:
                        # 静默丢弃过滤器 = 整库参与检索并被当成库内证据返回（"2020-2022 年的工作"
                        # 会拿到 1998 年的文献）。宁可报错也不默默放宽。
                        raise ValueError("不支持的 year 过滤：%r（支持 2020 / >=2020 / 2020-2022）" % (v,))
            else:
                raise ValueError("不支持的 year 过滤：%r（需要年份整数或字符串）" % (v,))
            continue
        if key == "authors":
            # 作者按**分词 AND**匹配："Smith J" 要能命中库里存的 "Smith, J.; Jones, B."
            # （整串子串匹配在标点/顺序不同时必然零命中——实测穷举 author filter 是 agent
            # "来回找"的典型原因之一）
            for tok in [t for t in _norm_filter_text(v).split(" ") if t]:
                where.append(f"{_NORM_SQL['authors']} LIKE ?")
                args.append("%" + tok + "%")
            continue
        expr = _NORM_SQL.get(key, col)
        where.append(f"{expr} LIKE ?")
        args.append("%" + _norm_filter_text(v) + "%")
    return (" WHERE " + " AND ".join(where)) if where else "", args


def make_snippet(text, term, width):
    if term is None or term not in text.lower():
        return text[:width] + ("…" if len(text) > width else "")
    i = text.lower().find(term)
    start = max(0, i - width // 3)
    if start > 0:
        # 对齐到词边界起截：避免 "…ng1, Emma" 这类半个名字/单词开头
        ws = text.find(" ", start)
        if 0 <= ws <= start + 40:
            start = ws + 1
    end = min(len(text), start + width)
    if end < len(text):
        we = text.rfind(" ", start, end)
        if we > start:
            end = we
    pre = "…" if start > 0 else ""
    post = "…" if end < len(text) else ""
    return pre + text[start:end].strip() + post


# ---------------------------------------------------------------- 证据层：原句 / 上下文 / 段落
#
# make_snippet() 是"命中词居中 + 固定字符窗口"：截断边界由 width 决定，不由句子决定。
# 实测事故（2026-11，用户对照 Zotero 原版 PDF 抓出来的）：原句里的条件、推断语与同段
# 程序句被窗口切掉后，模型把「测到某温度」当成「在该温度开始生长」，又和另一篇里的相邻
# 数值拼成了原文没有的因果链。本段用来说明：只靠截断后的一句，无法判断量的含义。
#
# 修法不是把窗口调大（token 线性上涨、且仍可能切断），而是换**截取单位**：以句为单位给
# 逐字原句 + 前后句上下文 + 措辞标记；详细查询再附整段与相邻块。snippet 保留不动（兼容）。

_SENT_END = re.compile(r'[.!?。！？]["\'”’]?(?:\s+|$)')
_ABBREV = {"al", "e.g", "i.e", "cf", "fig", "figs", "eq", "eqs", "ref", "refs", "resp",
           "approx", "ca", "vs", "et", "no", "dr", "prof", "st", "vol", "pp", "sec",
           "tab", "suppl", "min", "max", "sect"}
_NUM_UNIT = re.compile(
    r"\d+(?:\.\d+)?\s*(?:(?:℃|[°˚º◦]\s?C)|K\b|h\b|min\b|s\b|mol\s?%|wt\s?\.?\s?%|at\s?\.?\s?%|"
    r"mm\b|cm\b|nm\b|µm\b|μm\b|um\b|MPa\b|GPa\b|kPa\b|Pa\b|kV\b|V\b|emu\b|μC\b|"
    r"Ω\b|ohm\b|Torr\b|bar\b|rpm\b|Å\b|%)", re.I)
_UNIT_TAIL = re.compile(
    r"((?:℃|[°˚º◦]\s?C)|K|h|min|s|mol\s?%|wt\s?\.?\s?%|at\s?\.?\s?%|mm|cm|nm|µm|μm|um|"
    r"MPa|GPa|kPa|Pa|kV|V|emu|μC|Ω|ohm|Torr|bar|rpm|Å|%)", re.I)
_NUM_RANGE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(?:(?:℃|[°˚º◦]\s?C))?\s*(?:[–—−~至到]|to)\s*(\d+(?:\.\d+)?)\s*"
    r"((?:℃|[°˚º◦]\s?C)|K\b|mol\s?%|wt\s?\.?\s?%|at\s?\.?\s?%|mm\b|cm\b|nm\b|µm\b|μm\b|"
    r"MPa\b|GPa\b|kPa\b|h\b|min\b|emu\b|μC\b|%)", re.I)
# "10 °C/h" / "5 K/min"：**速率**，不是温度点。不排掉会被读成 10 °C，与真实温度凑成假分歧。
_RATE = re.compile(r"\s*/\s*[A-Za-z]{1,4}\b")
# "825 ± 5 °C"：主值是 825，5 是误差。老口径会把 5 当独立测量值、把 825 整个丢掉
# （结果 verify 对「熔点 825 ± 5 °C」返回 not_found —— 实测踩到过）。
_MEAS_UNC = re.compile(
    r"(\d+(?:\.\d+)?)\s*±\s*\d+(?:\.\d+)?\s*"
    r"([°℃˚º◦]\s?C|K\b|mol\s?%|wt\s?\.?\s?%|at\s?\.?\s?%|mm\b|cm\b|nm\b|µm\b|μm\b|"
    r"MPa\b|GPa\b|kPa\b|emu\b|μC\b)", re.I)
_MODAL_RE = re.compile(
    r"\b(?:presum\w*|assum\w*|expect\w*|anticipat\w*|suggest\w*|indicat\w*|"
    r"impl(?:y|ies|ied)|probabl[ey]|likely|possibly|appears?\s+to|seems?\s+to|"
    r"estimat\w*|may\s+be|might\s+be|could\s+be|should\s+be|is believed)\b"
    r"|推测|推断|预期|假定|估计|据信|大致|可能", re.I)

# 详细查询附带的原文段落上限（字符）：超过则按句/词边界截断并以 … 结尾
KB_PARAGRAPH_MAX = int(_env_float("KB_PARAGRAPH_MAX", 2000))
# 相邻块正文上限（字符）
KB_NEIGHBOR_MAX = int(_env_float("KB_NEIGHBOR_MAX", 600))
# 命中句带 [数值] 时**自动**回填的相邻块上限（短版）：数字最容易脱离语境被跨文献拼接，
# 而解释这个数字的那句话常常写在相邻段落里（例如同段的升温 / 降温程序描述）
KB_NUM_NEIGHBOR_MAX = int(_env_float("KB_NUM_NEIGHBOR_MAX", 240))
# 原句上限：正常情况下整句不截，只有无标点的长行（表格/文献串）才开窗
KB_QUOTE_MAX = int(_env_float("KB_QUOTE_MAX", 1200))
# 同单位多来源数值分歧的最小相对间隙（0.05 = 5%）
KB_CONFLICT_MIN_REL = _env_float("KB_CONFLICT_MIN_REL", 0.05)
# conflicts 最多报几条
KB_CONFLICT_MAX = int(_env_float("KB_CONFLICT_MAX", 5))


def _sentence_spans(text):
    """按句末标点切句，返回**原文偏移** [(start, end)] —— 切片即 verbatim，不拼接。

    三个会让"原句"变成拼接句的坑，都在这里挡掉：
      ① 缩写点不是句末（et al. / Fig. 2 / Eq. (3)）；
      ② 点后紧跟小写字母视为同句（`… 5 mm. the crystals`）；
      ③ 中文句号/问号/感叹号等价于 `.`。
    """
    spans, start = [], 0
    for m in _SENT_END.finditer(text):
        end = m.end()
        seg = text[start:end]
        if not seg.strip():
            start = end
            continue
        core = seg.rstrip().rstrip("\"'”’").rstrip()
        word = ""
        if core.endswith("."):
            mm = re.search(r"([A-Za-z][A-Za-z.]*)$", core[:-1])
            word = mm.group(1).lower() if mm else ""
        if word and word in _ABBREV:
            continue
        nxt = text[end:end + 1]
        if nxt and nxt.islower():
            continue
        spans.append((start, end))
        start = end
    if start < len(text) and text[start:].strip():
        spans.append((start, len(text)))
    return spans


def quote_flags(text):
    """单句标记：[数值]（有数字+单位）、[推断性措辞]（作者在推测/预期）。

    只有这两个（第三个 [邻近句推断] 由 make_quote 在窗口层面追加，见它）：标记越多越像
    噪音，而这两个恰好覆盖本次事故的两个失分点 —— 数字被跨文献拼接、作者推断被当成实测。
    """
    out = []
    if _NUM_UNIT.search(text or ""):
        out.append("[数值]")
    if _MODAL_RE.search(text or ""):
        out.append("[推断性措辞]")
    return out


def _cap_text(text, limit, soft=True):
    """按上限截断，尽量断在句/词边界（soft=False 时硬截）。"""
    text = (text or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    cut = text[:limit]
    if soft:
        for sep in ("。", ". ", "；", "; ", " "):
            pos = cut.rfind(sep)
            if pos >= limit * 0.6:
                return cut[:pos + len(sep)].rstrip() + "…"
    return cut.rstrip() + "…"


def make_quote(text, terms=None, max_context=2, max_len=None):
    """取含 query 词最多的**整句**作原句，并带前后 max_context 句的连续原文。

    选句优先级：① query 词命中数；② 含"数字+单位"额外加权（数字是误读高发区，必须整句给）；
    ③ 平手取靠前者（确定性输出 —— 缓存与回归测试都要可复现）。

    返回 {quote, context, flags, sent}：
      quote   逐字原句（不省略、不拼接；只有无标点超长行才按 KB_QUOTE_MAX 开窗）
      context 包含 quote 的连续原文窗口（不是前后句拼接，段落顺序原样）
      flags   [数值] / [推断性措辞]，按**整句**判定（截断不改变标记）
      sent    [首句下标, 命中句下标, 末句下标]
    """
    max_len = KB_QUOTE_MAX if max_len is None else max_len
    text = text or ""
    spans = _sentence_spans(text)
    if not spans:
        q = _cap_text(text.strip(), max_len)
        return {"quote": q, "context": q, "flags": quote_flags(q), "sent": [0, 0, 0]}
    low = text.lower()
    terms = [t.lower() for t in (terms or []) if t]
    best_i, best_score = 0, -1
    for i, (s, e) in enumerate(spans):
        sent = low[s:e]
        hits = sum(1 for t in terms if t and t in sent)
        score = hits * 2 + (1 if _NUM_UNIT.search(sent) else 0)
        if score > best_score:
            best_i, best_score = i, score
    s, e = spans[best_i]
    full = text[s:e]
    quote = full.strip()
    if len(quote) > max_len:
        anchor = 0
        for t in terms:
            pos = quote.lower().find(t)
            if pos >= 0:
                anchor = max(0, pos - max_len // 3)
                break
        quote = ("…" if anchor > 0 else "") + quote[anchor:anchor + max_len].strip() + "…"
    c0 = max(0, best_i - max_context)
    c1 = min(len(spans), best_i + max_context + 1)
    window = text[spans[c0][0]:spans[c1 - 1][1]].strip()
    flags = quote_flags(full)
    # 原句本身没有推断措辞、但同窗口的邻近句有 —— 本次事故正是这种形态：
    # "… initial growth temperature of 620 °C, …" 后面紧跟 "… is expected to be favoured"。
    # 单独给一个更精确的标记，让模型看见"这个数是作者预期，不是实测"。
    if "[推断性措辞]" not in flags and _MODAL_RE.search(window):
        flags.append("[邻近句推断]")
    return {"quote": quote, "context": _cap_text(window, max_len * 2, soft=False),
            "flags": flags, "sent": [c0, best_i, c1 - 1]}


def _neighbor_chunks(db, doc_id, seq, cap=None):
    """同文档 seq±1 的正文块。命中句的上下文经常跨块（方法段的温度程序就是典型）。"""
    cap = KB_NEIGHBOR_MAX if cap is None else cap
    if doc_id is None or seq is None:
        return []
    try:
        rows = db.execute(
            "SELECT seq, section, page_start, page_end, text FROM chunks "
            "WHERE doc_id = ? AND seq IN (?, ?) AND weight > 0 ORDER BY seq",
            (doc_id, seq - 1, seq + 1)).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for r in rows:
        page = [r["page_start"], r["page_end"]] if r["page_start"] is not None else None
        out.append({"seq": r["seq"], "section": r["section"], "page": page,
                    "text": _cap_text(r["text"] or "", cap)})
    return out


def _evidence_locator(title, year, section, page, seq):
    """一行定位串：标题 · 年份 · §章节 · p.页码 · seq=块序号（缺项省略）。"""
    parts = []
    t = re.sub(r"\s+", " ", str(title or "")).strip()
    if t:
        parts.append(t[:60])
    if year:
        parts.append(str(year))
    if section:
        parts.append("§" + str(section))
    if page and page[0]:
        if len(page) > 1 and page[1] not in (None, "", page[0]):
            parts.append("pp.%s-%s" % (page[0], page[1]))
        else:
            parts.append("p.%s" % page[0])
    if seq is not None:
        parts.append("seq=%d" % seq)
    return " · ".join(parts)

# ---------------------------------------------------------------- 参考文献块（引用块 + 参考文献）
#
# 输出契约（引用格式 v4）：
#   ① 正文里取自库内文献的内容进引用块，块首挂编号：`> **[n]** ❝ 原句（<cite> · § · p.）`，
#      并在正文**被支持的那个词/数值后面**挂上标锚点（¹²³…）；
#   ② 回答末尾给「## 参考文献」，每条 = **一行**标准引用：作者. 题目. 刊名, 年份. DOI: …
#      （不再附原句上下文：原句已经在①的引用块里，搬进来只会把参考文献撑成正文）；
#   ③ 编号只有一套：本次 evidence 的 1 基下标。正文引用块、参考文献、HTML 页引注指向同一条。
#      不让模型自己重排 —— 错号是溯源链最容易断的一环（渲染端 `_ans_validate` 另有一道拦截）。
#
# 这里只做字符串拼装：quote/context 已经是逐字原句，不重新选句、不改写、不缩写数值。

_REF_TITLE_MAX = 180
_REF_JOURNAL_MAX = 90
_REF_CTX_MAX = 420
_REF_MAX_AUTHORS = 6
_REF_INFER_FLAGS = ("[推断性措辞]", "[邻近句推断]")
_BS = chr(92)                                   # 反斜杠：要转义进的字符本身，不写进源码字面量
# str.translate 认的是**码位**（int），用字符串键会静默什么都不做 —— 这里显式 ord()。
_REF_MD_MAP = {ord(_BS): _BS + _BS, ord("*"): _BS + "*", ord("_"): _BS + "_",
               ord("`"): _BS + "`", ord("["): _BS + "[", ord("]"): _BS + "]"}


_BARE_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def _ref_safe_cut(s, cut):
    """把截断点从数值/单位 token 内部挪出来。

    实测：420 字的上下文 `… annealed at 852–934 °C` 被切成 `852–93…` —— 那是一个
    **不存在**的数值，后面的加粗还会把它当区间高亮。规则：切点落在 token 内部时，
    能向后补全就补（≤16 字符），否则退到 token 起点（宁可少说一句，不造一个数）。
    """
    if cut <= 0 or cut >= len(s):
        return cut
    best = None
    for rx in (_NUM_RANGE, _NUM_UNIT, _MEAS_UNC, _BARE_NUM):
        for m in rx.finditer(s):
            a, b = m.span()
            if a < cut < b and (best is None or a < best[0]):
                best = (a, b)
    if best is None:
        return cut
    a, b = best
    return b if (b - cut) <= 16 else a


def _ref_oneline(text, limit):
    """压成一行（参考文献是列表项，原文里的换行会把列表打断），超长按边界截断。"""
    s = " ".join(str(text or "").split())
    if limit <= 0 or len(s) <= limit:
        return s
    cut = _ref_safe_cut(s, limit - 1)
    if cut <= 0:
        cut = limit - 1
    return s[:cut].rstrip("，,、;；:： ") + "…"


def _ref_md_escape(s):
    """标题/期刊/作者里的 markdown 记号要挡住：`*`/`_`/`[` 会把行内文字吃掉一半。"""
    return str(s or "").translate(_REF_MD_MAP)


def _num_hl_spans(text):
    """数值+单位的区间（含 852–934 °C 这类区间），排序并合并重叠。

    复用冲突检测那套正则（`_NUM_RANGE` / `_NUM_UNIT` / `_MEAS_UNC`）：同一份口径才能保证
    「加粗的数字」与「参与数值分歧判定的数字」是同一批，不会一个标了一个没标。

    与 `_unit_measures` 一样排掉两类"看着是数值其实是别的东西"：
      · 速率：`1–10 °C/h` 的分母是时间，整段不该被当成"温度区间"加粗；
      · 不确定度：`825 ± 5 °C` 里的 5 是误差；整段作为一个测量值加粗（由 `_MEAS_UNC` 覆盖）。
    """
    t = text or ""
    spans = []
    for rx in (_NUM_RANGE, _NUM_UNIT, _MEAS_UNC):
        for m in rx.finditer(t):
            if _RATE.match(t, m.end()):                  # 1–10 °C/h：速率不是区间
                continue
            if t[:m.start()].rstrip().endswith("±"):     # 5 °C 是误差，不是独立测量值
                continue
            spans.append(m.span())
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def _wrap_spans(text, spans, open_tag, close_tag):
    """把已排序、互不重叠的区间包起来（markdown 用 **，HTML 用 <mark>）。"""
    out, pos = [], 0
    for a, b in spans:
        out.append(text[pos:a])
        out.append(open_tag + text[a:b] + close_tag)
        pos = b
    out.append(text[pos:])
    return "".join(out)


_CHEM_SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
# 「元素符号 + 数字」重复 ≥2 组的 token（CO2 / SiO2 / TiO2 / CH4）：只动这类，
# 不碰 620 °C、Fig. 2、Cu(111) 这些数字。
_CHEM_TOKEN = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][a-z]?[0-9]*){2,}(?![A-Za-z0-9])")


def _chem_subscripts(text):
    """化学式的数字转下标：C2H4 → C₂H₄。

    用 Unicode 下标而不是 <sub>：聊天 markdown 没有下标语法，内联 HTML 又依赖宿主渲染器；
    Unicode 下标在任何字体里都直接是下标，复制出去也不会变形。
    """
    def _fix(m):
        token = m.group(0)
        if not any(ch.isdigit() for ch in token):
            return token
        return re.sub(r"(?<=[A-Za-z])[0-9]+",
                      lambda d: d.group(0).translate(_CHEM_SUB), token)
    return _CHEM_TOKEN.sub(_fix, text or "")


# 物理量符号：变量斜体、角标正体（T_c → *T*_c）。只认**白名单**，不做通用识别 ——
# "It / In / At / We" 这类常用词与 "Tc" 长得一样，通用规则一定会误伤正文。
_QUANT_RE = re.compile(r"(?<![A-Za-z])(Tc|Tg|Tm|Tf|Eg|Ef|Ec|Ev|Hc|Ps|Ms|Bc)(?![A-Za-z])")


def _quant_html(text):
    """HTML 侧：`Tc` → `<i>T</i><sub>c</sub>`（角标 c 正体）。"""
    return _QUANT_RE.sub(lambda m: "<i>%s</i><sub>%s</sub>" % (m.group(1)[0], m.group(1)[1:]), text)


def _quant_md(text):
    """markdown 侧：`Tc` → `*T*c`。

    聊天 markdown 没有下标语法，Unicode 也没有下标字母 c（只有 ₐ ₑ ᵢ ₒ ᵣ ₛ ₜ ᵤ ᵥ ₓ），
    所以这里只能做到"变量斜体"，角标退化成紧随其后的正体字母；HTML 页是完整形态。
    """
    return _QUANT_RE.sub(lambda m: "*%s*%s" % (m.group(1)[0], m.group(1)[1:]), text)


def _ref_hl(text):
    """关键信息加粗：数值 + 单位（含区间）。只加标记，不改原句一个字。"""
    s = str(text or "")
    spans = _num_hl_spans(s)
    return _wrap_spans(s, spans, "**", "**") if spans else s


def _ref_authors(authors):
    """作者：分号切分，超过 6 位收成「前 6 位 + 等 / et al.」（参考文献行不宜无限长）。"""
    raw = str(authors or "").strip()
    if not raw:
        return "作者未记录"
    parts = [p.strip() for p in re.split(r"[;；]", raw) if p.strip()]
    if not parts:
        return "作者未记录"
    # 分隔符跟着作者写法走（引用条目里最常见的两种写法混在一条库里）：
    #   `Author C; Author D`                    → `, `（逗号只做分隔）
    #   `Author A, F.; Author B, H.`                 → `; `（条目自身带「姓, 缩写」的逗号，
    #                                             再用逗号分隔就分不清哪几个词是一个人）
    #   中文作者                                → `；`
    if _CJK_RE.search(raw):
        sep = "；"
    elif any(re.search(r",\s*[A-Z]\.?$", p) for p in parts):
        sep = "; "
    else:
        sep = ", "
    if len(parts) > _REF_MAX_AUTHORS:
        tail = " 等" if _CJK_RE.search(raw) else " et al."
        return sep.join(parts[:_REF_MAX_AUTHORS]) + tail
    return sep.join(parts)


def _ref_location(entry):
    """`§Methods · p.4`（缺项省略）；有推断标记时补一句「原文推断表述」。"""
    where = []
    if entry.get("section"):
        where.append("§" + str(entry.get("section")))
    page = entry.get("page")
    if isinstance(page, (list, tuple)) and page and page[0] not in (None, ""):
        a = page[0]
        b = page[1] if len(page) > 1 else a
        where.append(("p.%s–%s" % (a, b)) if b not in (None, "", a) else ("p.%s" % a))
    flags = entry.get("flags")
    if isinstance(flags, (list, tuple)) and any(f in _REF_INFER_FLAGS for f in flags):
        where.append("原文推断表述")
    return " · ".join(where)


def _cite_short(entry):
    """一行「首作者 · 年份 · 期刊」引用标签：让正文引用块就地交代这句出自哪篇。

    以前引用块只有 `[n]` 与 `§章节`（见 guidance 第 7 条），读者必须翻到末尾参考文献才知道
    `[n]` 是谁——这是「看得出是原文、看不出是谁的原文」。学术写作里句后括注本来就是
    「作者 年, 期刊」，这里照搬这一惯例，标题与全部作者仍留在参考文献里。

    缺项**直接省略**、不写「未记录」：引用块是原句的注脚，占位词会把原句淹掉；
    期刊由引擎离线抽取（XMP / /Subject / 引证行），抓不到就是空 —— 老库可以跑
    `meta_fix` 用 Crossref 补齐；此时标签退化成「作者 年」，仍足够在同一段里区分来源。
    """
    out = []
    au = str(entry.get("authors") or "").strip()
    if au:
        # 先按分隔符切出第一位作者，再取最后一个词当姓（"Feifei Lan" → "Lan"，
        # "Author A, F." → "Author A"，中文「张三；李四」→「张三」）。
        first = re.split(r"[;；,，]", au)[0].strip()
        last = first.split()[-1] if first.split() else first
        if last:
            out.append(last)
    else:
        # 作者缺元数据时明说「未署名」：引用块里宁可多两个字，也不要让读者
        # 以为这条没有出处（老库的 journal 常为 NULL，作者也有一半是空）。
        out.append("未署名")
    if entry.get("year"):
        out.append(str(entry.get("year")))
    jr = str(entry.get("journal") or "").strip()
    if not jr and entry.get("doc_type") in ("book", "book_chapter"):
        # 书没有刊名：引用标签用出版社（"Seidel · 2016 · Springer"），没有就只写作者 年。
        jr = str(entry.get("publisher") or "").strip()
    if jr:
        out.append(jr)
    return " · ".join(out)


_REF_HEAD_MARK = re.compile(r"^(?:#{1,6}|>|[-*+]|\d+[.)])\s*")
_ARXIV_DOI_RE = re.compile(r"^10\.48550/arxiv\.(.+)$", re.I)
_REF_SENT_END = ".!?。！？…"   # 截断成「…」的题目不再补句点（`….` 会露馅）


def _ref_title_clean(text):
    """题目取一行，并洗掉混进来的正文记号。

    实测（2026-12-07 用户截图）：一条参考文献的题目长成 `# Selective growth of graphene on copper…` ——
    `#` 是 PDF 小标题 / markdown 标题记号，被当成题目的一部分拼进引用行，复制进论文就是脏字符。
    `# **1.** xxx` 这类叠了好几层的前缀要循环剥，不能只剥一次。
    """
    s = _ref_oneline(str(text or "").replace(chr(0xA0), " ").replace(chr(0x3000), " "),
                     _REF_TITLE_MAX)
    prev = None
    while prev != s:
        prev = s
        s = _REF_HEAD_MARK.sub("", s.strip()).strip()
    # 标点前的空格是 PDF 抽文本的常见残留（`deposition , Thin`），只在标点前收掉
    s = re.sub(r"\s+([,.;:!?，。；：！？])", r"\1", s)
    return s.strip()


def _ref_sentence(s):
    """句末补一个句点：引用条目的每一段（作者 / 题目 / 刊名+年）各自成句，读起来才不会连成一条流水。"""
    s = str(s or "").strip()
    if not s:
        return s
    return s if s[-1] in _REF_SENT_END else s + "."


def _ref_doi_md(doi):
    """DOI → 可点链接；arXiv 的 DOI（10.48550/arXiv.xxxx.yyyyy）按 arXiv 惯例显示成 `arXiv:xxxx.yyyyy`。

实测：arXiv 预印本的 DOI 长成 `10.48550/arXiv.2401.00001`，直接摊在引用行里既长又不像文献号。
    """
    d = str(doi or "").strip()
    m = _ARXIV_DOI_RE.match(d)
    if m:
        aid = m.group(1).strip()
        return "[arXiv:%s](https://arxiv.org/abs/%s)" % (aid, aid)
    return "[%s](https://doi.org/%s)" % (d, d)


def _ref_venue_md(entry):
    """「刊名」段：期刊论文=刊名、书=出版社；arXiv 预印本没有刊名，但**不算缺元数据**。

    西文刊名斜体（`*Example Journal*`）是学术排版惯例；中文刊名按 GB/T 7714 不斜体。
    """
    venue = _venue_label(entry.get("doc_type"), entry.get("journal"), entry.get("publisher"))
    if venue:
        s = _ref_md_escape(_ref_oneline(venue, _REF_JOURNAL_MAX))
        return s if _CJK_RE.search(s) else "*%s*" % s
    if _ARXIV_DOI_RE.match(str(entry.get("doi") or "")):
        return "arXiv 预印本"
    return ""


def _ref_entry_md(entry, n):
    """一条参考文献 = **一行**标准引用：`[n] 作者. 题目. 刊名, 年份. DOI: …`

    为什么从三行卡片改回一行（用户 2026-12-07 实测："文献格式还是不对"）：
    旧版是「题目 + 行尾两个空格硬换行 / NBSP 缩进 · 期刊 · 年份 · 作者 / ↳ 上下文」三行。
    硬换行靠的是**行尾两个空格**，而模型整段照抄时尾随空格十有八九被吃掉 —— 渲染出来就是
    `…pulsed-laser deposition Example Journal · 2024 · Author A, … ↳ However, growing…`：
    题目与刊名之间没有标点、上下文挤在引用行里，一堵墙。三行结构在 markdown 里本来就只有
    「空行分段」是可靠的，靠尾随空格维持换行是拿渲染器赌运气。

    参考文献该长什么样：一个编号一行、标点分明、能整段复制进论文。原句与出处不再重复进这一行 ——
    正文的引用块（`> **[n]** ❝ 原句（cite · §章节 · p.页码）`）已经在讲"这句原话出自哪一段"，
    在这里再贴一遍只会把参考文献撑成正文。

    缺项不硬塞「未记录」占位词（读者会以为整条坏了），也不装作齐全：缺哪样就在行尾标哪样，
    `〔期刊未记录〕`。推断标记同理留在行尾 `〔原文推断表述〕` —— 那是数字纪律的可见抓手。
    """
    title = _ref_md_escape(_ref_title_clean(entry.get("title") or entry.get("file")
                                            or "（无标题）"))
    venue = _ref_venue_md(entry)
    year = str(entry.get("year") or "").strip()
    authors_raw = str(entry.get("authors") or "").strip()
    doi = str(entry.get("doi") or "").strip()

    segs, missing = [], []
    if authors_raw:
        segs.append(_ref_sentence(_ref_md_escape(_ref_authors(authors_raw))))
    else:
        missing.append("作者")
    segs.append(_ref_sentence(title))
    if venue and year:
        segs.append("%s, %s." % (venue, year))
    elif venue:
        segs.append(_ref_sentence(venue))
        missing.append("年份")
    elif year:
        segs.append(_ref_sentence(year))
        missing.append("期刊")
    else:
        missing.append("期刊")
        missing.append("年份")

    line = "**[%d]** %s" % (n, " ".join(s for s in segs if s))
    if doi:
        line += " DOI: " + _ref_doi_md(doi)
    if missing:
        line += " " + "".join("〔%s未记录〕" % m for m in missing)
    flags = entry.get("flags")
    if isinstance(flags, (list, tuple)) and any(f in _REF_INFER_FLAGS for f in flags):
        line += " 〔原文推断表述〕"   # 前面要有空格：否则粘在 DOI 链接后成 `…](…)〔原文推断表述〕`
    return line

def _apply_query_no(resp, req):
    """会话内第 N 次检索：把来源声明里的「检索 1 次」改成「本轮第 N 次检索」。

    次数只能由宿主数（引擎每次调用都是独立的）；宿主没传就保持 1，不猜。
    """
    _qn = req.get("query_no")
    if isinstance(_qn, int) and _qn > 1 and isinstance(resp.get("source_note"), str):
        resp["source_note"] = resp["source_note"].replace("检索 1 次", "本轮第 %d 次检索" % _qn, 1)
    return resp


def _source_note(library_docs=None, related_docs=None, high_docs=None, n_results=0,
                 total_ms=None, cached=False, stats=None, query_no=None):
    """回答最后一行要照抄的来源声明：一行写完「查了多大库 · 查得多深 · 命中多少 · 花了多久」。

    凝练过一轮：召回通道、精排候选池这类"内部实现"留在响应 `stats` 里给卡片用，不塞进句子；
    句子只留用户能判断"这次查得值不值"的四个数：检索次数、扫描规模、精排与否、相关篇数 + 耗时。
    """
    head = "以上内容全部由 [kb-rag](%s) 查询本地" % KB_REPO_URL
    if isinstance(library_docs, int) and library_docs > 0:
        head += " %d 篇文献" % library_docs
    else:
        head += "文献库"
    head += "整理"
    _st = stats if isinstance(stats, dict) else {}
    _bits = []
    if isinstance(query_no, int) and query_no > 1:
        _bits.append("本轮第 %d 次检索" % query_no)
    else:
        _bits.append("检索 1 次")
    if isinstance(_st.get("scanned"), int) and _st["scanned"] > 0:
        _bits.append("扫描 {:,} 块".format(int(_st["scanned"])))
    _bits.append("精排 1 轮" if _st.get("reranked") else "未精排")
    body = head + "：" + " · ".join(_bits)
    if not n_results:
        body += "；本次未命中"
    elif isinstance(related_docs, int) and related_docs > 0:
        body += "；主题相关 %d 篇" % related_docs
        if isinstance(high_docs, int):
            body += "（高度相关 %d 篇）" % high_docs
    if isinstance(total_ms, int):
        body += "，耗时 %s%s" % (_ans_elapsed(total_ms), "（缓存命中）" if cached else "")
    return body + "。"


_NOTE_ELAPSED_RE = re.compile(r"，耗时 [^。]*。")


def _cached_note(note):
    """缓存命中时改写来源声明里的耗时尾巴：`，耗时 4 ms。` → `，耗时 0 ms（缓存命中）。`

    为什么不在命中路径里重算整句：`_source_note` 的入参（库规模/相关篇数/命中数）都在
    缓存的响应里，重算要么重新查库、要么把参数再传一遍 —— 而唯一会变的只有耗时。
    旧实现让缓存响应原样回放上一次的「耗时 4 ms」，还永远不写「（缓存命中）」
    （`cached=True` 分支从未被传入过），模型会把这句**逐字**写进回答最后一行。
    """
    if not isinstance(note, str) or not note:
        return note
    if "缓存命中" in note:
        return note
    m = _NOTE_ELAPSED_RE.search(note)
    if m:
        return note[:m.start()] + "，耗时 0 ms（缓存命中）。"
    if note.endswith("。"):
        return note[:-1] + "（缓存命中）。"
    return note + "（缓存命中）"


def _refs_block_md(results):
    """本次 evidence → 可整段粘贴的「## 参考文献」；没有证据返回空串。

    编号＝evidence 下标（1 基）。收尾块放进响应里，三层渲染器（DSH 两半 / MCP）原样打印，
    避免三处各拼一套而漂移 —— 用户看到的编号因此与工具结果里的序号永远对得上。
    """
    items = [e for e in (results or []) if isinstance(e, dict)]
    if not items:
        return ""
    body = [_ref_entry_md(e, i) for i, e in enumerate(items, 1)]
    return (chr(10) * 2).join(["## 参考文献"] + body)


_UNIT_CANON = {"°c": "°C", "k": "K", "h": "h", "min": "min", "s": "s", "mm": "mm",
               "cm": "cm", "nm": "nm", "µm": "µm", "μm": "µm", "um": "µm",
               "mpa": "MPa", "gpa": "GPa", "kpa": "kPa", "pa": "Pa", "kv": "kV",
               "v": "V", "emu": "emu", "μc": "μC", "µc": "μC", "ω": "Ω", "ohm": "Ω",
               "torr": "Torr", "bar": "bar", "rpm": "rpm", "å": "Å", "%": "%",
               "mol%": "mol%", "mol.%": "mol%", "wt%": "wt%", "wt.%": "wt%",
               "at%": "at%", "at.%": "at%"}


def _canon_unit(u):
    s = re.sub(r"\s+", "", str(u or ""))
    # 度数符号有一堆近亲：℃（U+2103）、˚（U+02DA）、º（U+00BA）、◦（U+25E6）。
    # Elsevier 系 PDF 的文本层常写成 "852◦C"（白心圆点）—— 只认 °C/℃ 会让
    # 「852◦C 的包晶温度」整条证据失去 [数值] 标记、verify 也判不成 num_hit。
    s = s.replace("℃", "°C")
    s = re.sub(r"[˚º◦]", "°", s)
    if not s:
        return ""
    if s.lower() == "°c":
        return "°C"
    return _UNIT_CANON.get(s.lower(), s)


def _fmt_num(v):
    v = float(v)
    if abs(v - round(v)) < 1e-9:
        return str(int(round(v)))
    return ("%.4f" % v).rstrip("0").rstrip(".")


def _unit_measures(text):
    """抽出 [(unit, lo, hi, start)]：区间整体成一个区间，单值成 [v, v]，带数字起点。

    三个"看着是数值其实是别的东西"的情形在这里排掉：
      · 速率："1–10 °C/h"、"5 K/min" —— 分母是时间，不是温度点；
      · 不确定度："825 ± 5 °C" 里的 5 —— 是误差，不是第二个测量值；
      · 区间内的端点：先扫区间再扫单值，落在区间里的数字跳过。
    """
    text = text or ""
    out, taken = [], []
    for m in _NUM_RANGE.finditer(text):
        if _RATE.match(text, m.end()) or text[:m.start()].rstrip().endswith("±"):
            continue
        lo, hi = float(m.group(1)), float(m.group(2))
        if lo > hi:
            lo, hi = hi, lo
        out.append((_canon_unit(m.group(3)), lo, hi, m.start()))
        taken.append(m.span())
    for m in _MEAS_UNC.finditer(text):
        if any(s <= m.start() < e for s, e in taken):
            continue
        v = float(m.group(1))
        out.append((_canon_unit(m.group(2)), v, v, m.start()))
        taken.append(m.span())
    for m in _NUM_UNIT.finditer(text):
        if any(s <= m.start() < e for s, e in taken):
            continue
        if _RATE.match(text, m.end()) or text[:m.start()].rstrip().endswith("±"):
            continue
        um = _UNIT_TAIL.search(m.group(0))
        if not um:
            continue
        head = re.match(r"\d+(?:\.\d+)?", m.group(0))
        if not head:
            continue
        v = float(head.group(0))
        out.append((_canon_unit(um.group(0)), v, v, m.start()))
    return out


def _unit_intervals(text):
    """[(unit, lo, hi)] —— _unit_measures 的轻量视图（调用方不需要数字位置）。"""
    return [(u, lo, hi) for u, lo, hi, _pos in _unit_measures(text)]


# 词表：只用来判"两个数值是不是在说同一个被测量"。这一层是**降噪**用的，不参与判定
# 之外的任何推理；宁可少报，也不能让 conflicts 天天亮（天天亮的警报等于没有）。
_GENERIC_TOKENS = {
    "the", "and", "for", "with", "from", "that", "this", "these", "those", "was", "were",
    "are", "has", "have", "had", "been", "being", "which", "while", "than", "then", "also",
    "such", "into", "during", "after", "before", "between", "about", "approximately", "under",
    "temperature", "temperatures", "sample", "samples", "value", "values", "result", "results",
    "study", "reported", "observed", "measured", "determined", "shown", "figure", "table",
    "respectively", "obtained", "using", "used", "higher", "lower", "same", "different",
    "present", "work", "data", "analysis", "range", "point", "points",
}


def _content_tokens(text):
    """句子里的具体实词（≥3 字符、去通用词）：用来判两个数值是否在说同一个量。"""
    toks = set()
    for m in re.finditer(r"[A-Za-z][A-Za-z\-]{2,}|[\u4e00-\u9fff]{2,}", text or ""):
        w = m.group(0).lower().strip("-")
        if len(w) >= 3 and w not in _GENERIC_TOKENS:
            toks.add(w)
    return toks


def _short_source(entry):
    t = re.sub(r"\s+", " ", str(entry.get("title") or entry.get("file") or "")).strip()
    t = t[:50] + ("…" if len(t) > 50 else "")
    y = entry.get("year")
    return ("%s (%s)" % (t, y)) if t and y else (t or "未知来源")


# conflicts 只对这些"可比量"报：时间/秒/伏特这类同单位不同义的量不参与（否则每次检索
# 都会亮一串"3 min vs 10 min"，模型很快学会无视这个字段，等于没做）。
_CONFLICT_UNITS = {"°C", "K", "wt%", "mol%", "at%", "MPa", "GPa", "kPa", "nm", "µm", "mm"}
# 数字前面多少个字符算"量名短语"（"the growth temperature of graphene was 825 °C"）
_CONFLICT_PREFIX = 70


def find_numeric_conflicts(entries, min_rel=None):
    """同单位、跨来源、区间互不相交、**且量名相同**的数值 → conflicts。

    四道闸，缺一不可（实测教训：只做前两道，20k 块的库里每次检索都在报"分歧"——
    620 °C 的慢冷终点、850 °C 的保温温度、1 260 °C 的烧结温度被凑成一列，模型很快
    学会无视这个字段，等于没做）：
      ① 单位相同且在可比量白名单里（°C / wt% / nm …；min、h、V 不参与）；
      ② 区间互不重叠（852–934 与 920 是同一件事的两种写法，不是分歧）；
      ③ 数字**前置量名短语**共享具体实词（"melting point of …" 与 "melting point of …"）。
         用整句共享会让同一段里的"保温 850 °C"和"终点 620 °C"互相触发，那是本次事故本身；
      ④ 两个簇的来源**必须不同**（同一篇内部的多个温度是升温程序，不是分歧）。
    """
    min_rel = KB_CONFLICT_MIN_REL if min_rel is None else min_rel
    per_unit = {}
    for e in entries or []:
        src = _short_source(e)
        seen_txt = set()
        for field in ("quote", "context", "paragraph"):
            txt = e.get(field)
            if not txt or txt in seen_txt:
                continue
            seen_txt.add(txt)
            spans = _sentence_spans(txt) or [(0, len(txt))]
            for s, t in spans:
                sent = txt[s:t]
                for unit, lo, hi, pos in _unit_measures(sent):
                    if unit not in _CONFLICT_UNITS:
                        continue
                    prefix = sent[max(0, pos - _CONFLICT_PREFIX):pos]
                    per_unit.setdefault(unit, []).append(
                        {"lo": lo, "hi": hi, "src": src, "toks": _content_tokens(prefix)})
    out = []
    for unit, items in per_unit.items():
        if len({i["src"] for i in items}) < 2:
            continue
        clusters = []
        for it in sorted(items, key=lambda x: (x["lo"], x["hi"])):
            for c in clusters:
                if (it["lo"] <= c["hi"] * (1 + min_rel) and it["hi"] >= c["lo"] * (1 - min_rel)
                        and (not it["toks"] or not c["toks"] or (it["toks"] & c["toks"]))):
                    c["lo"] = min(c["lo"], it["lo"])
                    c["hi"] = max(c["hi"], it["hi"])
                    c["srcs"].add(it["src"])
                    c["raw"].append((it["lo"], it["hi"]))
                    c["toks"] |= it["toks"]
                    break
            else:
                clusters.append({"lo": it["lo"], "hi": it["hi"], "srcs": {it["src"]},
                                 "raw": [(it["lo"], it["hi"])], "toks": set(it["toks"])})
        if len(clusters) < 2:
            continue
        # 语义归属（③）+ 跨来源（④）
        related_idx = set()
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                if (clusters[i]["toks"] & clusters[j]["toks"]
                        and not (clusters[i]["srcs"] & clusters[j]["srcs"])):
                    related_idx.update((i, j))
        if len(related_idx) < 2:
            continue
        rel = [clusters[i] for i in sorted(related_idx)]
        vals, srcs = [], []
        for c in rel:
            lo = min(r[0] for r in c["raw"])
            hi = max(r[1] for r in c["raw"])
            v = _fmt_num(lo) if lo == hi else "%s–%s" % (_fmt_num(lo), _fmt_num(hi))
            if v not in vals:
                vals.append(v)
            for s in sorted(c["srcs"]):
                if s not in srcs:
                    srcs.append(s)
        gaps = []
        for a, b in zip(rel, rel[1:]):
            base = max(1e-9, abs(a["hi"]) or abs(b["lo"]))
            gaps.append(abs(b["lo"] - a["hi"]) / base)
        out.append({"unit": unit, "values": vals[:5], "sources": srcs[:5],
                    "spread_pct": round((max(gaps) if gaps else 0.0) * 100, 1)})
    out.sort(key=lambda x: -x["spread_pct"])
    return out[:KB_CONFLICT_MAX]


def keyword_ranking(rows, query, ckey=None):
    """BM25 x section weight over candidate chunks; returns ranked (index, score).

    R9：`lowered` / `avgdl` 是 O(语料) 的重复计算（实测 20k 块里 BM25 是热查询最大的
    非模型开销，302 ms）。这里按语料签名缓存小写文本与平均长度，并把"df 一遍 + tf 一遍"
    合并成一遍 —— **打分公式与结果完全不变**（`count(term) > 0` 等价于 `term in text`），
    只是不再每个查询重算。`ckey=None` 时不缓存（保持旧调用方行为）。"""
    terms = extract_terms(query)
    if not terms:
        # 返回 (ranked, best_term, err) —— 中间位必须是**逐行术语表**，不能放说明文字：
        # 放字符串会让 `best_term[i]` 在 i ≥ len(str) 时 IndexError（实测 25 块库上必崩），
        # i < len 时则把说明文字当成检索词喂给 make_snippet。原因放第三个槽，由调用方并入 note。
        return [], [None] * len(rows), "无法从 query 解析出可检索的关键词"
    n = len(rows)
    ent = _BM25_CACHE.get(ckey) if ckey is not None else None
    if ent is not None and ent["n"] == n:
        lowered, avgdl = ent["lowered"], ent["avgdl"]
    else:
        texts = [r["text"] for r in rows]
        lowered = [t.lower() for t in texts]
        avgdl = sum(len(t) for t in texts) / max(1, n)
        if ckey is not None and n <= KB_CORPUS_CACHE_MAX:
            _cache_put(_BM25_CACHE, ckey, {"lowered": lowered, "avgdl": avgdl, "n": n})
    texts = [r["text"] for r in rows]
    k1, b = 1.2, 0.75
    scores = [0.0] * n
    best_term = [None] * n
    best_idf = [0.0] * n
    for term, _kind, tw in terms:
        counts = [lt.count(term) for lt in lowered]        # 一遍同时拿到 df 与 tf
        df = sum(1 for c in counts if c > 0)
        if df == 0:
            continue
        idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for i, tf in enumerate(counts):
            if tf == 0:
                continue
            denom = tf + k1 * (1 - b + b * len(texts[i]) / avgdl)
            scores[i] += idf * tf * (k1 + 1) / denom * tw
            if idf > best_idf[i]:
                best_idf[i] = idf
                best_term[i] = term
    ranked = sorted(((i, scores[i] * rows[i]["weight"]) for i in range(n)
                     if scores[i] > 0), key=lambda x: x[1], reverse=True)
    return ranked, best_term, None


def _relevance_signals(rows, query, ckey=None):
    """行为信号：missing 与 best_doc（见 KB_BEST_DOC_FLOOR 处的说明）。

    这**不是**打分，是"查询的词面能否被这个库接住"的检查，因此不依赖精排——
    quick 模式（不跑精排）同样能拿到判定，这是修复"默认入口没有 verdict"的关键。

    分词用 extract_terms（与 BM25 同一套，含 CJK 二元组），df 与 idf 也用引擎自己的公式；
    小写文本复用 keyword_ranking 的 _BM25_CACHE，不重复小写化。
    返回 None 表示无法判定（查询解析不出实词）。
    """
    terms = list(dict.fromkeys(t for t, _k, _w in extract_terms(query)))
    if not terms:
        return None
    n = len(rows)
    ent = _BM25_CACHE.get(ckey) if ckey is not None else None
    if ent is not None and ent["n"] == n:
        lowered = ent["lowered"]
    else:
        lowered = [r["text"].lower() for r in rows]
    idf_of, doc_terms, missing = {}, {}, 0
    for term in terms:
        counts = [lt.count(term) for lt in lowered]
        df = sum(1 for c in counts if c > 0)
        if df == 0:
            missing += 1
            continue
        idf_of[term] = math.log(1 + (n - df + 0.5) / (df + 0.5))
        for i, tf in enumerate(counts):
            if tf:
                d = rows[i]["doc_id"]
                s = doc_terms.get(d)
                if s is None:
                    s = doc_terms[d] = set()
                s.add(term)
    idf_all = sum(idf_of.values())
    best = 0.0
    for ts in doc_terms.values():
        s = sum(idf_of[t] for t in ts)
        if s > best:
            best = s
    return {"missing": missing, "n_terms": len(terms),
            "best_doc": round(best / idf_all, 4) if idf_all > 0 else 0.0}


def vector_ranking(rows, qvec, k=30):
    """FAISS IndexFlatIP cosine ranking; returns ranked (index, score)."""
    import faiss
    import numpy as np
    idx_of = []
    mats = []
    for i, r in enumerate(rows):
        v = r["vec"]
        if v is None:
            continue
        arr = unpack_vec(v)
        if arr.shape[0] == 0:
            continue
        idx_of.append(i)
        mats.append(arr)
    if not mats:
        return [], "no vectors indexed (embedding model unavailable at ingest time)"
    index = faiss.IndexFlatIP(mats[0].shape[0])
    index.add(np.vstack(mats))
    k = min(k, len(mats))
    scores, ids = index.search(np.asarray([qvec], dtype="float32"), k)
    ranked = [(idx_of[int(ids[0][j])], float(scores[0][j]))
              for j in range(k) if ids[0][j] >= 0]
    return ranked, None


def rrf_fuse(kw_ranked, v_ranked):
    fused = {}
    for rank, (i, _score) in enumerate(kw_ranked):
        fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
    for rank, (i, _score) in enumerate(v_ranked):
        fused[i] = fused.get(i, 0.0) + 1.0 / (RRF_K + rank + 1)
    return sorted(fused.items(), key=lambda x: x[1], reverse=True)


# ------------------------------------------------------- caption association

_FIGREF_RE = re.compile(r"(?:fig(?:ure|s)?\.?\s*|图\s*)(\d+)([a-zA-Z])?(?!\d)", re.I)
_CAPTION_NUM_RE = re.compile(r"\d+")
_INCITE_RE = re.compile(
    r"\[(\s*[A-Za-z]?\d{1,3}(?:\s*[–\-]\s*[A-Za-z]?\d{1,3})?"
    r"(?:\s*,\s*[A-Za-z]?\d{1,3}(?:\s*[–\-]\s*[A-Za-z]?\d{1,3})?)*)\]")
_REF_ENTRY_RE = re.compile(r"(?m)^\s*(" + _REF_NUM + r")\s*(?:[\.\)]\s+|\s+)(?=\S)")
# 紧贴式条目：数字后紧跟「大写字母 +（点 或 小写字母）」：
#   '1A. Author, Example Journal …'（紧贴式）✓   '1Smith J., Example Journal…' ✓
#   '2D materials' / '3D printing' / '4H-SiC' / '3C-SiC'（大写后是空格或连字符）✗
# 上一版写成 (?=[A-Z][a-z]) 把紧贴式的 '1A. …' 也排除了，实测某篇综述 237 条只剩 5 条。
_REF_ENTRY_TIGHT_RE = re.compile(r"(?m)^\s*(" + _REF_NUM + r")(?=[A-Z](?:\.|[a-z]))")
_CITE_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s,;\"'<>\)\]]+", re.I)
_CITE_YEAR_RE = re.compile(r"\((\d{4})\)\s*[.\s]*$")


def _expand_incite_nums(group, cap=60):
    """"1", "1-3", "1,2,5", "1–3,7" -> 引文编号展开列表。"""
    nums = []
    for part in group.split(","):
        # 允许字母前缀（补充材料里的 [S1]/[S1–S3]）；展开结果只保留数字部分
        m = re.match(r"\s*[A-Za-z]?(\d{1,3})(?:\s*[–\-]\s*[A-Za-z]?(\d{1,3}))?\s*$", part)
        if not m:
            continue
        a = int(m.group(1))
        b = int(m.group(2) or m.group(1))
        if b < a:
            b = a
        if b > a + 50:
            b = a + 50
        nums.extend(range(a, b + 1))
    return nums[:cap]


def _doc_references(db, doc_id, cache=None):
    """该文献 References 分块拼接文本（引文关联数据源）；带 per-search 缓存。"""
    key = ("refs", doc_id)
    if cache is not None and key in cache:
        return cache[key]
    parts = [r["text"] for r in db.execute(
        "SELECT text FROM chunks WHERE doc_id = ? AND section = 'References' ORDER BY seq",
        (doc_id,)).fetchall()]
    text = "\n".join(parts)
    if cache is not None:
        cache[key] = text
    return text


def _parse_references(text, cap=400):
    """References 文本 -> {编号: 引文文本}。支持 '1. ' / '1 ' / '[1] ' / '1Author' 四种风格。

    多种风格同时命中条目时，取"编号链最完整"的模式（含 1 且前后相连的编号最多）——
    避免换行噪声风格（如年被拆行后 '10 Domains ...' 行首）劫持真实条目。"""
    if not text:
        return {}
    best, best_score = {}, -1
    for pat in (_REF_ENTRY_RE, _REF_ENTRY_BRACKET_RE, _REF_ENTRY_TIGHT_RE):
        ms = list(pat.finditer(text))
        if len(ms) < 2 and len(text) > 200:
            continue  # 单条匹配不可靠，跳过该模式
        refs = {}
        for i, m in enumerate(ms):
            end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
            body = text[m.end():end].strip()
            body = re.sub(r"\s+", " ", body)
            if body:
                key = _ref_num_key(m.group(1))
                if key is not None:
                    refs[key] = body[:cap]
        if not refs:
            continue
        keys = set(refs)
        score = (1 if 1 in keys else 0) + sum(1 for kk in keys if kk - 1 in keys)
        if score > best_score:
            best, best_score = refs, score
    return best


def _cited_refs(db, doc_id, chunk_text, cache):
    """取本块正文引用的 [n] 对应参考文献条目（含范围/逗号列表展开），供引文关联建议使用。

    条目里若带 DOI 就一并给出（`doi` 字段）：agent 可以直接 kb_fetch 把它拉进库，
    这是"库内只有一两篇 → 循引文补库"这条深挖路径的关键一步。"""
    refs = _parse_references(_doc_references(db, doc_id, cache))
    if not refs:
        return []
    nums = []
    for m in _INCITE_RE.finditer(chunk_text or ""):
        nums.extend(_expand_incite_nums(m.group(1)))
    out, seen = [], set()
    for n in nums:
        if n in refs and n not in seen:
            seen.add(n)
            m = _REF_DOI_RE.search(refs[n])
            out.append({"n": n, "text": refs[n], "doi": m.group(0) if m else None})
        if len(out) >= 8:
            break
    _annotate_lib_matches(db, doc_id, out, cache)
    return out


def _lib_docs(db, cache=None):
    """库内全部文献的轻量元数据行（引文关联库内匹配的数据源）；带 per-search 缓存。"""
    if cache is not None and "libdocs" in cache:
        return cache["libdocs"]
    rows = db.execute(
        "SELECT id, title, authors, year, journal, doi, zotero_key FROM docs").fetchall()
    rows = [dict(r) for r in rows]
    if cache is not None:
        cache["libdocs"] = rows
    return rows


def _cite_norm(s):
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (s or "").lower())


def _author_name_match(authors, surname):
    """作者串里是否出现这个姓。

    Latin 姓氏按词边界匹配，避免 Wang 命中 WangX / Li 命中 Liang；CJK 没有空格，
    保持子串匹配。
    """
    authors = str(authors or "")
    surname = str(surname or "").strip()
    if not authors or not surname:
        return False
    if re.fullmatch(r"[A-Za-z]+", surname):
        pattern = r"(?<![A-Za-z])" + re.escape(surname) + r"(?![A-Za-z])"
        return re.search(pattern, authors, re.I) is not None
    return surname.lower() in authors.lower()


def _match_cite_lib(cite_text, libdocs):
    """引文条目文本 -> 库内文献（宁缺勿错）。

    三级匹配：① 引文文本里的 DOI 精确命中；② 库内标题（归一化后 ≥30 字符）
    整串出现在引文文本里；③ 首作者姓（≥6 字符，排除 Wang/Li 类大姓）+ 括号年份
    双命中。命中即返回 doc dict，否则 None。"""
    if not cite_text:
        return None
    for doi in _CITE_DOI_RE.findall(cite_text):
        doi_n = doi.rstrip(".,;").lower()
        for d in libdocs:
            if d.get("doi") and d["doi"].lower() == doi_n:
                return d
    ct = _cite_norm(cite_text)
    for d in libdocs:
        dt = _cite_norm(d.get("title"))
        if len(dt) >= 30 and dt in ct:
            return d
    first_seg = re.split(r"[,;]", cite_text.strip(), 1)[0]
    mw = re.search(r"[A-Za-z\u4e00-\u9fff]{3,}", first_seg)  # 跳过缩写/序号，取首作者姓
    my = _CITE_YEAR_RE.search(cite_text.strip())
    if mw and len(mw.group(0)) >= 6 and my:
        surname = mw.group(0)
        year = int(my.group(1))
        for d in libdocs:
            if d.get("year") == year and _author_name_match(d.get("authors"), surname):
                return d
    return None


def _annotate_lib_matches(db, doc_id, cites, cache):
    """引文关联深挖：被引条目若命中库内文献，标注 lib 字段，写出"谁引谁"的关系数据。

    渲染层据此显示引文关联：本证据文献的引文 [n] == 库内某篇文献（可直接检索/
    引用/打开），即 <证据文献> --引用[n]--> <库内文献>。"""
    if not cites:
        return
    try:
        lib = _lib_docs(db, cache)
    except Exception:
        return
    if not lib:
        return
    for c in cites:
        d = _match_cite_lib(c.get("text"), lib)
        if d and d["id"] != doc_id:
            c["lib"] = {"id": d["id"], "title": d["title"], "authors": d["authors"],
                        "year": d["year"], "journal": d["journal"], "doi": d["doi"],
                        "zotero_key": d.get("zotero_key") or None}


def _doc_captions(db, doc_id):
    """{figure_number: caption_text} for one doc, from 'Figure/Table' chunks."""
    caps = {}
    for r in db.execute(
            "SELECT text FROM chunks WHERE doc_id = ? AND section = 'Figure/Table'",
            (doc_id,)).fetchall():
        m = CAPTION_RE.match(r["text"])
        if not m:
            continue
        n = _CAPTION_NUM_RE.search(m.group(1))
        if n:
            caps[n.group(0)] = r["text"]
    return caps


# ------------------------------------------------------- related literature
# (kb_root, doc_id) -> centroid vector (float32 array); cleared on any ingest mutation.
_REL_CENTROID = {}


def _author_tokens(authors):
    return {t.lower() for t in re.split(r"[;,/&]+", authors or "") if t.strip() and
            len(t.strip()) > 1 and not t.strip().lower() in ("et al", "al", "and")}


def _doc_centroid(db, kb_key, doc_id):
    key = (kb_key, doc_id)
    if key in _REL_CENTROID:
        return _REL_CENTROID[key]
    rows = db.execute(
        "SELECT v.vec FROM chunks c JOIN vecs v ON v.chunk_id = c.id "
        "WHERE c.doc_id = ?", (doc_id,)).fetchall()
    mats = []
    for r in rows:
        arr = unpack_vec(r["vec"])
        if arr.shape[0] > 0:
            mats.append(arr)
    if not mats:
        return None
    import numpy as np
    c = np.vstack(mats).mean(axis=0).astype("float32")
    _REL_CENTROID[key] = c
    return c


def related_docs(db, kb_key, seed_doc_ids, related_k=5):
    """Metadata + centroid-similarity association over the docs not already in results."""
    if not seed_doc_ids:
        return []
    import numpy as np
    seeds = []
    for did in seed_doc_ids:
        c = _doc_centroid(db, kb_key, did)
        if c is not None:
            seeds.append(c)
    seed_c = np.vstack(seeds).mean(axis=0) if seeds else None
    seed_meta = {}
    for r in db.execute(
            "SELECT id, authors, journal, year FROM docs WHERE id IN (%s)"
            % ",".join("?" * len(seed_doc_ids)), list(seed_doc_ids)).fetchall():
        seed_meta[r["id"]] = r
    seed_authors = set()
    seed_journals = set()
    seed_years = []
    for sm in seed_meta.values():
        seed_authors |= _author_tokens(sm["authors"])
        if sm["journal"]:
            seed_journals.add(sm["journal"].strip().lower())
        try:
            seed_years.append(int(sm["year"]))
        except (TypeError, ValueError):
            pass
    cands = db.execute(
        "SELECT id, title, authors, year, journal, doi, path, zotero_key FROM docs "
        "WHERE id NOT IN (%s)" % ",".join("?" * len(seed_doc_ids)),
        list(seed_doc_ids)).fetchall()
    scored = []
    for c in cands:
        meta = 0.0
        reasons = []
        shared = _author_tokens(c["authors"]) & seed_authors
        if shared:
            meta += 2.0
            reasons.append("同作者")
        if c["journal"] and c["journal"].strip().lower() in seed_journals:
            meta += 1.5
            reasons.append("同期刊")
        try:
            cy = int(c["year"])
            if seed_years:
                dist = min(abs(cy - sy) for sy in seed_years)
                meta += max(0.0, 1.0 - dist / 10.0)
                if dist <= 3:
                    reasons.append("年份相近")
        except (TypeError, ValueError):
            pass
        vec = 0.0
        if seed_c is not None:
            cc = _doc_centroid(db, kb_key, c["id"])
            if cc is not None:
                vec = float(np.dot(seed_c, cc) / (np.linalg.norm(seed_c) * np.linalg.norm(cc) + 1e-9)) * 2.0
                if vec > 0.7:
                    reasons.append("主题相似")
        score = round(meta + vec, 4)
        if score <= 0:
            continue
        scored.append({
            "file": Path(c["path"]).name,
            "path": c["path"],
            "title": c["title"],
            "authors": c["authors"],
            "year": c["year"],
            "journal": c["journal"],
            "doi": c["doi"],
            "zotero_key": c["zotero_key"] or None,
            "score": score,
            "reason": "、".join(reasons[:2]) if reasons else "内容相关",
        })
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:related_k]


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_CJK_SHARE_CACHE = {}   # {db 路径: 中文占比}，按守护进程生命周期缓存

# ---------------------------------------------------------------- 相关性地板
#
# 目的：库外问题不该返回 Top-3 垃圾（那会让模型"看起来有据可依"）。
# 阈值来自**本机真实库实测**（316 篇、12 个库内问题 vs 8 个库外问题）：
#   裸精排分：库内 min 0.685 / 中位 0.996 ｜ 库外 max 0.072 / 中位 0.020 → 空隙极大，
#             0.05–0.35 之间的任何阈值在这批样本上都零误判；默认取 0.10（偏保守，
#             宁可漏判"无关"也不误杀弱命中）。
#   最高余弦：库内 min 0.691 ｜ 库外 max 0.688 → **基本重叠**。所以纯向量 / 纯关键词路
#             **不做**"无关"判定（verdict=null）：拿余弦当地板只是在刀尖上赌。
# 引擎返回 verdict（相关 / 弱相关 / 无关）+ no_hit + max_score + closest。
# ── 相关性判定（3.3.0，见 docs/BACKLOG.md §2.12）────────────────────────────────
# 旧判据是「池内 ≤25 块的**裸精排分 max** ≥ 0.10」，而 max 会被**单个离群块**劫持
# （BACKLOG §2.12 根因 1：命中块常是 front matter / 致谢 / 作者串这类
# "不承诺具体内容"的块，cross-encoder 给它们中等偏正分）。
#
# 现在两道闸门：
#   ① missing 闸门 —— 查询实词在语料里 df=0 的个数 ≥1 → 无关。
#      不依赖精排，所以 quick（kb_search 的默认入口）也有判定（过去恒为 null）。
#   ② 过地板块数闸门 —— 精排前 5 名里**过地板(0.10)的块数 < 2** → 无关。
#      单个离群块再也决定不了结论；要判"相关"至少要有两块独立证据。
#
# 58 条标定（316 篇真实库，见 calib/rerank_judgment.py）：
#    旧规则(raw max ≥0.10)        库内降级 0/20 ｜ 库外漏出 11/30
#    只上 missing 闸门             库内降级 0/20 ｜ 库外漏出 11/30（deep 不变，quick 从 0 变 19）
#    只上 块数闸门(<2)             库内降级 0/20 ｜ 库外漏出  5/30
#    **两道合用**                  库内降级 0/20 ｜ 库外漏出  1/30
# 唯一漏出的 `how do I calibrate a pH meter?` 前 5 块全高分（0.988/0.787/0.541/
# 0.430/0.223）—— 库里确实有 pH 计标定内容，属 BACKLOG 点名过的固有难例，不是误判。
#
# `best_doc`（查询 IDF 在单篇文档内的最大占比）**只暴露、不参与判定**：
# 本机语料含整本书（最大 1767 块），任意 6 个英文词都能在某一本里凑齐 → 恒为 1.0。
# 试过 8 类改进（密度/停用词/体积惩罚/窗口覆盖/章节过滤），无一能把两类分开，
# 最好一档的缝只有 0.003。详见 calib/ 下的标定脚本。
KB_MIN_RERANK = _env_float("KB_MIN_RERANK", 0.10)        # 裸精排分地板
KB_MIN_RERANK_WEAK = _env_float("KB_MIN_RERANK_WEAK", 0.35)   # 低于此值算"弱相关"
# "高度相关"的界线：实测库内精排分 0.65–1.37，库外 0.004–0.038 —— 0.65 落在两簇之间。
KB_MIN_RERANK_HIGH = _env_float("KB_MIN_RERANK_HIGH", 0.65)
# 判"相关"所需的、精排前 5 名里过地板的**最少块数**（1 = 旧行为，单个离群块即可）
KB_RELEVANCE_MIN_CHUNKS = int(_env_float("KB_RELEVANCE_MIN_CHUNKS", 2))
# 逃生口：off 时关掉 missing 闸门（中文查询没有标定样本，引擎对中文走 CJK 二元组，
# missing 天然偏高，需要一条不改代码就能退回的路）
KB_RELEVANCE_RULE = os.environ.get("KB_RELEVANCE_RULE", "1").strip().lower() not in (
    "0", "false", "off", "no")
KB_BEST_DOC_FLOOR = _env_float("KB_BEST_DOC_FLOOR", 0.85)     # 仅标定入口，不参与判定
KB_RERANK_POOL = int(_env_float("KB_RERANK_POOL", 50))   # 精排候选池下限（top_k*5 取大）
KB_RERANK_CHARS = int(_env_float("KB_RERANK_CHARS", 1800))    # 每条候选喂给精排的字符数
# 单次查询扫描到多少块时给出"该做索引化了"的提示（只提示，不改行为）
KB_SCAN_WARN_CHUNKS = int(_env_float("KB_SCAN_WARN_CHUNKS", 100000))
# 查询响应缓存（cache 表）保留的最大行数：超过就按 created 修剪最旧的（每 200 次写入检查一次）
KB_QUERY_CACHE_MAX = int(_env_float("KB_QUERY_CACHE_MAX", 3000))
_CACHE_WRITES = 0

# ---- 进程内查询缓存（1.7.0 起的默认档）----------------------------------------
# 为什么改默认：旧默认把每次查询的响应（约 10 KB JSON）写进 cache 表并 commit。
# 压测（318 篇 / 23 680 块、8 个 serve 进程并发）实测：
#   cache 落盘  → 2.45 QPS，p50 1.84 s，p95 7.58 s（8 个进程抢一把写锁 + 每次 fsync）
#   cache 关闭  → 9.68 QPS，p50 0.71 s，p95 0.99 s
# 而"重复查询"的收益完全可以由进程内 LRU 拿到（引擎自报 0 ms），代价是 0 次磁盘写。
# 所以默认改为 memory；要跨进程/跨重启复用再显式给 cache="disk"（或旧的 cache=true）。
KB_MEM_CACHE_MAX = int(_env_float("KB_MEM_CACHE_MAX", 256))
_MEM_CACHE = OrderedDict()
_MEM_CACHE_STAT = {"hit": 0, "miss": 0, "put": 0, "evict": 0}


def _mem_cache_get(key):
    if key is None:
        return None
    val = _MEM_CACHE.get(key)
    if val is None:
        _MEM_CACHE_STAT["miss"] += 1
        return None
    _MEM_CACHE.move_to_end(key)
    _MEM_CACHE_STAT["hit"] += 1
    return val


def _mem_cache_put(key, value):
    """存**深拷贝**：调用方（cmd_rag 会 pop results、cmd_search 会补 ok/ms_total）会改返回的 dict，
    直接存引用会让第二次命中拿到被掏空的响应。"""
    if key is None:
        return
    _MEM_CACHE[key] = copy.deepcopy(value)
    _MEM_CACHE.move_to_end(key)
    _MEM_CACHE_STAT["put"] += 1
    while len(_MEM_CACHE) > KB_MEM_CACHE_MAX:
        _MEM_CACHE.popitem(last=False)
        _MEM_CACHE_STAT["evict"] += 1


def cache_mode_of(req):
    """cache 三档：memory（默认）/ disk（内存 + 落盘，兼容 cache=true）/ off。

    显式传值：`cache="memory"|"disk"|"off"`；兼容旧的布尔：true=disk、false=off。
    """
    raw = req.get("cache")
    if raw is None:
        return "memory"
    if isinstance(raw, str):
        v = raw.strip().lower()
        if v in ("off", "none", "false", "0", "no"):
            return "off"
        if v in ("disk", "persist", "db", "true", "1", "on"):
            return "disk"
        return "memory"
    if raw is False or raw == 0:
        return "off"
    if raw is True or raw == 1:
        return "disk"
    return "memory"
# 语料缓存（R9 的实用部分）：一次查询要把参与检索的分块（文本 + 向量）读进内存，
# 同一会话里反复查同一个库时这是纯重复劳动。缓存按 (库路径, 规模签名, 是否要向量, WHERE)
# 记账，签名变化（入库/清库/过滤条件变）即失效 —— 不改变任何排序结果，只省掉重复读取。
# 超过 KB_CORPUS_CACHE_MAX 块时不缓存（避免守护进程常驻几百 MB）。
KB_CORPUS_CACHE_MAX = int(_env_float("KB_CORPUS_CACHE_MAX", 60000))
# 缓存**条数**上限：key 里含过滤条件（where/args），而每条是整库分块的副本（文本 + 向量）。
# 不设上限时，用户试几种 filters 就能把守护进程撑到几百 MB —— 这是典型的"缓存自己变成问题"。
KB_CORPUS_CACHE_ENTRIES = int(_env_float("KB_CORPUS_CACHE_ENTRIES", 2))
KV_CORPUS_CACHE_ON = os.environ.get("KB_CORPUS_CACHE", "1").strip().lower() not in ("0", "false", "off", "no")
_CORPUS_CACHE = {}
# BM25 的小写文本 / 平均长度缓存（同一语料签名；见 keyword_ranking）
_BM25_CACHE = {}


def _db_file_signature(db_path):
    """库文件层面的变更指纹（主库 + WAL 的 mtime/大小）。

    为什么除了 SQL 侧签名还需要它：SQL 侧只看 chunks/docs 的规模与时间戳，**看不到
    "只改元数据字段"的更新** —— 实测 `metadata_only` 刷新后 title/authors/year 变了，
    但 MAX(chunks.id) / COUNT(docs) / MAX(indexed_at) 全都没变，检索继续返回旧值。
    文件指纹对任何一次提交都会变，也能覆盖**跨进程**写入（另一个 CLI 在往同一个库写时，
    进程内的失效钩子根本不会被调用）。"""
    sig = []
    for p in (db_path, db_path + "-wal"):
        try:
            st = os.stat(p)
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


def _cache_put(store, key, value):
    """往内存缓存里放一条，并按 KB_CORPUS_CACHE_ENTRIES 淘汰最旧的插入项。

    key 里含过滤条件，每条又是整库分块的副本；不设条数上限时"多试几种 filters"就能把
    守护进程撑到几百 MB。淘汰按插入顺序（dict 保序），够用且零依赖。"""
    store[key] = value
    while len(store) > KB_CORPUS_CACHE_ENTRIES:
        oldest = next(iter(store))
        if oldest == key:
            break
        store.pop(oldest, None)


def _invalidate_caches(reason=""):
    """任何写库操作之后必须调用：内存里的语料 / BM25 / 中文占比 / 文档质心缓存都按"库内容"算。

    漏掉这一步的后果实测过（_test_cache_staleness.py）：元数据刷新后，同一守护进程里的
    检索仍返回旧的 title/authors/year，而 kb_stats 走另一条查询所以显示的是新值 ——
    这种"一半新一半旧"最难排查。"""
    n = (len(_MEM_CACHE) + len(_CORPUS_CACHE) + len(_BM25_CACHE)
         + len(_CJK_SHARE_CACHE) + len(_REL_CENTROID))
    # 响应缓存（_MEM_CACHE）必须一起清：它存的是**渲染前的整个响应**，含 title/authors/doi。
    # 只清语料/BM25 的话，写库后同一查询仍会返回旧元数据（实测：改标题后 `cached=true`，
    # 返回的仍是旧标题；CHANGELOG 1.6.7 只修了语料缓存那一半）。
    _MEM_CACHE.clear()
    _CORPUS_CACHE.clear()
    _BM25_CACHE.clear()
    _CJK_SHARE_CACHE.clear()
    _REL_CENTROID.clear()
    if n and reason:
        _log("[kb-rag] 内存缓存已失效（%s）：响应/语料/BM25/中文占比/质心共 %d 项" % (reason, n))
# 缓存 key 里用**配置名**而不是运行时的 _RERANK_NAME：后者在模型加载前是 None、加载后变成
# 模型名，于是"某进程第一次 deep 检索"写下的缓存行永远命中不了（key 已经变了）。
RERANK_KEY_NAME = os.environ.get("KB_RERANK_MODEL", "BAAI/bge-reranker-base")


def _library_cjk_share(db):
    """库内正文的中文占比（抽样估算，按库缓存一次）。

    用途：判断"中文 query 在这库里是否吃亏"——BM25 只对 CJK 二元组建索引，若库内正文
    几乎全英文，中文查询的关键词那一路等于空转，只能靠向量侧跨语言匹配，命中会明显变差。
    采样 400 个可检索分块，成本可忽略。"""
    try:
        key = str(db.execute("PRAGMA database_list").fetchall()[0][2] or "kb")
    except Exception:
        key = "kb"
    if key in _CJK_SHARE_CACHE:
        return _CJK_SHARE_CACHE[key]
    share = 0.0
    try:
        rows = db.execute("SELECT text FROM chunks WHERE weight > 0 LIMIT 400").fetchall()
        tot = cjk = 0
        for r in rows:
            t = r["text"] or ""
            tot += len(t)
            cjk += len(_CJK_RE.findall(t))
        if tot:
            share = cjk / tot
    except Exception:
        share = 0.0
    _CJK_SHARE_CACHE[key] = share
    return share


def _search_core(db, query, top_k, snippet_w, filters, mode, cache_mode="memory", rerank_flag=True,
                  related_flag=True, related_k=5, detail=False, quote_flag=True,
                  context_sents=1, paragraph_flag=False, neighbors_flag=False):
    t0 = time.time()
    where, args = build_where(filters)
    # References（weight 0）只作引文关联数据源，不参与检索
    where = (where + " AND c.weight > 0") if where else " WHERE c.weight > 0"
    # R9：每次查询要把参与检索的分块读进内存（BM25 需要文本、向量路需要向量），
    # 属于 O(库规模) 的设计。这里先做两件**零风险**的事：
    #   ① 纯关键词路不 JOIN vecs（省掉全部向量 BLOB）；
    #   ② 把扫描规模与读取耗时作为 scan 字段返回 —— 以前完全看不出来瓶颈在哪。
    # 十万块级需要真正的索引化（FTS5 / 倒排 + 向量分级），见 docs/BACKLOG.md。
    need_vec = (mode or "hybrid") != "keyword"
    vec_join = " LEFT JOIN vecs v ON v.chunk_id = c.id" if need_vec else ""
    cols = ("c.id AS cid, c.doc_id, c.text, c.section, c.weight, c.seq, "
            "c.para_start, c.para_end, c.page_start, c.page_end, d.title, d.authors, "
            "d.year, d.journal, d.doi, d.path, d.kind, d.zotero_key, d.doc_type, d.publisher"
            + (", v.vec" if need_vec else ""))
    t_load = time.time()
    corpus_hit = False
    rows = None
    try:
        db_path = str(db.execute("PRAGMA database_list").fetchall()[0][2] or "kb")
    except Exception:
        db_path = "kb"
    ckey = None
    if KV_CORPUS_CACHE_ON:
        try:
            # 签名要便宜又要可靠：
            #   MAX(chunks.id) 走主键 O(1)，任何"重灌/新增文档"都会抬升它；
            #   COUNT(docs) 只扫 docs（几百行），清库/去重会改变它；
            #   MAX(indexed_at) 覆盖"重灌但 id 未变"的情形；
            #   文件指纹（mtime/大小）覆盖**元数据字段更新**与**跨进程写入** —— 只靠前三项
            #   会漏掉 metadata_only 刷新（实测：检索返回旧 title）。
            # （不用 PRAGMA data_version：实测它只在同一连接内有效，新连接看不到他连接提交后的变化。）
            sig = db.execute("SELECT (SELECT COALESCE(MAX(id), 0) FROM chunks) AS mx, "
                             "(SELECT COUNT(*) FROM docs) AS dc, "
                             "(SELECT COALESCE(MAX(indexed_at), 0) FROM docs) AS ia").fetchone()
            ckey = (db_path, need_vec, int(sig["mx"]), int(sig["dc"]), float(sig["ia"]),
                    _db_file_signature(db_path), where, tuple(str(a) for a in args))
            cached = _CORPUS_CACHE.get(ckey)
            if cached is not None:
                rows = cached
                corpus_hit = True
        except Exception:
            ckey = None
    if rows is None:
        rows = db.execute(
            "SELECT " + cols + " FROM chunks c JOIN docs d ON d.id = c.doc_id" + vec_join + where,
            args).fetchall()
        if ckey is not None and len(rows) <= KB_CORPUS_CACHE_MAX:
            _cache_put(_CORPUS_CACHE, ckey, rows)
    load_ms = round((time.time() - t_load) * 1000)

    if not rows:
        # 这条早退路径过去缺 verdict/no_hit/closest/scan，上层渲染拿不到字段会退化成
        # "把原始 JSON 丢给模型"。字段在这里补齐，形状与正常路径一致。
        return {"query": query, "scored": 0, "results": [], "verdict": None, "no_hit": False,
                "max_score": None, "floor": None, "floor_weak": None, "closest": [],
                "missing": None, "best_doc": None, "relevance_rule": None,
                "note": "知识库为空或过滤条件过严。先用 kb_ingest 入库，或放宽 filters。",
                "library_docs": 0,
                "ms": round((time.time() - t0) * 1000), "cached": False}

    # 维度守卫：库内向量与当前嵌入模型不配套时**明确报错**。
    # 旧行为是"向量检索失败 → 静默退成纯关键词"，用户只感觉到"检索变差了"。
    # 实测踩过：库用 384 维 MiniLM、引擎默认 512 维 bge-small，混跑且无任何提示。
    if mode != "keyword":
        _meta = _kb_embed_meta(db)
        if _meta and int(_meta.get("dim") or 0) > 0:
            try:
                _emb = get_embedder()
                _cur_dim = (_emb.get_sentence_embedding_dimension()
                            if _emb is not None else None)
            except Exception:
                _cur_dim = None
            if _cur_dim is not None and int(_cur_dim) != int(_meta["dim"]):
                # 抛异常而不是 return：cmd_serve 只在异常路径给顶层 ok:false，
                # return 会被包成 {"ok": true, "response": {...}}，宿主不会当错误处理。
                raise RuntimeError(
                    "库内向量为 %d 维（%s），当前嵌入模型输出 %d 维（%s），两者不可比。"
                    "把 KB_EMBED_MODEL 指回原模型，或用 kb_ingest(rebuild=true) 按当前模型重灌。"
                    % (int(_meta["dim"]), _meta.get("model") or "未记录",
                       int(_cur_dim), os.environ.get("KB_EMBED_MODEL", "内置默认")))

    # background zh->en translation is intentionally NOT wired in this build;
    # queries are searched as-is (CJK bigrams + ASCII terms both participate).

    cache_key = None
    cache_layer = None
    if cache_mode != "off":
        # **库身份**并入 key（2026-11-29 实测复现）：同一个 serve 进程可以按 kb_root 切库，
        # 旧 key 里只有查询/参数/阈值——两个库的块数与向量数恰好相同时，查 B 库会命中 A 库
        # 的缓存并回 `cached=true`（跨库串结果，且从响应上完全看不出来）。
        # 嵌入模型名也一并并入：换同维模型后旧向量结果不可复用（维度守卫只挡维度变化）。
        try:
            db_ident = str(db.execute("PRAGMA database_list").fetchone()[2] or "")
        except Exception:                                       # noqa: BLE001
            db_ident = ""
        embed_ident = os.environ.get("KB_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
        # 向量数量并入 key（issue #6）：纯补向量不改 added/updated/meta_changed，但"有没有
        # 向量"会改变检索结果；COUNT(vecs) 变化即让旧响应自然失效，也覆盖跨进程补向量。
        vec_n = int(db.execute("SELECT COUNT(*) AS n FROM vecs").fetchone()["n"])
        # 插图数并入 key：figures 表从无到有（首次补图 / 重抽）后旧响应里没有 figures，
        # 不并入就会让“已经能贴图了”的库继续返回没图的旧结果（同 vec_n 那一类坑）。
        try:
            fig_n = int(db.execute("SELECT COUNT(*) AS n FROM figures").fetchone()["n"])
        except sqlite3.Error:
            fig_n = 0
        # 文档数并入 key（B2）：一篇 0 分块的文档（扫描件/无文本层 PDF）不会改变 vec_n，
        # 而 source_note 里的「查询本地 N 篇文献」是**缓存那一刻**的库规模 —— 不加这个，
        # 加完一篇扫描件后命中缓存，来源声明会继续说旧数字。
        doc_n = int(db.execute("SELECT COUNT(*) AS n FROM docs").fetchone()["n"])
        cache_key = hashlib.sha1(json.dumps(
            [db_ident, embed_ident, query, filters, top_k, snippet_w, mode,
             rerank_flag, RERANK_KEY_NAME, vec_n, fig_n, doc_n,
             related_flag, related_k,
             # 证据层档位同样改变响应（quick 无 paragraph、deep 有）：不并入 key 会让
             # 先跑的 quick 响应把 deep 请求的 paragraph/neighbors 吃掉
             detail, quote_flag, context_sents, paragraph_flag, neighbors_flag,
             # 地板/精排参数会改变结论（verdict / 截断长度影响精排分），必须并入 key，
             # 否则改了阈值仍会复用旧响应（与"device=null 的旧缓存"同一类坑）
             KB_MIN_RERANK, KB_MIN_RERANK_WEAK, KB_RERANK_CHARS, KB_RERANK_POOL,
             # 行为判据的阈值与开关同样改变结论
             KB_BEST_DOC_FLOOR, KB_RELEVANCE_RULE, KB_RELEVANCE_MIN_CHUNKS,
             # 把解析器/引擎版本并入 key：升级后旧的缓存响应不该继续被复用
             # CACHE_SALT 是引擎字节摘要：同版本重建/热修也不会复用旧响应
             PARSER_TOKEN, CACHE_SALT],
            sort_keys=True, ensure_ascii=True, default=str).encode("utf-8")).hexdigest()
        mem = _mem_cache_get(cache_key)
        if mem is not None:
            data = copy.deepcopy(mem)
            data["cached"] = True
            data["cache_layer"] = "mem"
            data["ms"] = 0
            # 缓存命中＝这一轮没跑召回/精排：耗时字段一起归零（别让卡片显示"检索 0ms、精排 280ms"
            # 这种自相矛盾的组合）。cached=True 让渲染层自己决定怎么写。
            data["timing"] = {"load_ms": 0, "recall_ms": 0, "rerank_ms": None,
                              "total_ms": 0, "cached": True}
            data["source_note"] = _cached_note(data.get("source_note"))
            return data
        if cache_mode == "disk":
            hit = db.execute("SELECT payload FROM cache WHERE key = ?", (cache_key,)).fetchone()
            if hit is not None:
                data = json.loads(hit["payload"])
                data["cached"] = True
                data["cache_layer"] = "disk"
                data["ms"] = 0
                data["timing"] = {"load_ms": 0, "recall_ms": 0, "rerank_ms": None,
                                  "total_ms": 0, "cached": True}
                data["source_note"] = _cached_note(data.get("source_note"))
                _mem_cache_put(cache_key, data)
                return data

    mode_used = mode or "hybrid"
    note = ""
    ranked = []
    best_term = None
    recall_idx = []
    # 向量路不可用时的真实原因（模型未下载/加载失败/异维索引）。以前只写进 note，
    # 响应里留一个恒为 null 的 embedding_error 字段，用户排障时看不到根因。
    vec_error = None

    # 召回计时起点：嵌入 + 关键词 + 融合都算召回；精排单独计时（见 stage 2）。
    t_recall0 = time.time()
    if mode_used in ("keyword", "hybrid"):
        kw_ranked, best_term, _err = keyword_ranking(rows, query, ckey)
        if _err:
            # “只有停用词/没有实词”不是“库内无资料”：把原因写进 note，用户/模型才知道该换写法
            note += _err + "；"
        if mode_used == "keyword":
            ranked = kw_ranked
        else:
            if not kw_ranked:
                note += "关键词无命中；"
            vecs_present = any(r["vec"] is not None for r in rows) if need_vec else False
            if not vecs_present:
                mode_used = "keyword"
                ranked = kw_ranked
                note += "向量索引缺失，降级为纯关键词；"
            else:
                try:
                    qvec = encode([query], is_query=True,
                                  cjk=bool(re.search(r"[\u4e00-\u9fff]", query)))[0]
                    v_ranked, _err2 = vector_ranking(rows, qvec, k=max(20, top_k * 5))
                    if _err2:
                        mode_used = "keyword"
                        ranked = kw_ranked
                        vec_error = _err2
                        note += _err2 + "，降级为纯关键词；"
                    else:
                        fused = rrf_fuse(kw_ranked, v_ranked)
                        # 三元组 (候选下标, 加权分, **裸分**)：裸分必须一路带出来 ——
                        # 相关性地板只能按裸分判（加权分被章节权重乘过 1.0–1.5，量纲会错位）
                        ranked = [(i, s * rows[i]["weight"], s) for i, s in fused]
                        # 召回侧留痕：两路各自的前 N 名。RRF 融合分会让"关键词强、
                        # 向量一般"的块掉队（实测：tip dragging 的命中块在 keyword 路
                        # 排第 5，混进 hybrid 后掉出 25 名池，精排根本没机会看到它）。
                        _pn = max(KB_RERANK_POOL, top_k * 5)
                        recall_idx = list(dict.fromkeys(
                            [i for i, _ in kw_ranked[:_pn]] + [i for i, _ in v_ranked[:_pn]]))
                except Exception as e:
                    mode_used = "keyword"
                    ranked = kw_ranked
                    vec_error = str(e)[:300]
                    note += f"向量检索失败({str(e)[:120]})，降级为纯关键词；"

    elif mode_used == "vector":
        try:
            qvec = encode([query], is_query=True,
                          cjk=bool(re.search(r"[\u4e00-\u9fff]", query)))[0]
            ranked, _err2 = vector_ranking(rows, qvec, k=max(20, top_k * 5))
            if _err2:
                mode_used = "keyword"
                ranked, best_term, _ = keyword_ranking(rows, query, ckey)
                vec_error = _err2
                note += _err2 + "，降级为纯关键词；"
            else:
                ranked = [(i, s, s) for i, s in ranked]     # 纯向量路：裸分 = 余弦
        except Exception as e:
            mode_used = "keyword"
            ranked, best_term, _ = keyword_ranking(rows, query, ckey)
            vec_error = str(e)[:300]
            note += f"向量检索失败({str(e)[:120]})，降级为纯关键词；"
    else:
        return {"ok": False, "error": f"unknown mode: {mode_used}"}

    # 统一成三元组 (候选下标, 加权分, 裸分)：纯关键词路（含各种降级）的分本身就是裸分，
    # 三种路都必须带裸分，后面才能用同一条"相关性地板"判定。
    ranked = [(t[0], t[1], t[1]) if len(t) == 2 else t for t in ranked]

    # 召回耗时（嵌入 + 关键词 + 融合）：精排单独计时，三者相加≈总耗时。
    recall_ms = round((time.time() - t_recall0) * 1000)
    rerank_ms = None
    _rerank_pool = None
    # stage 2: rerank the fused pool with a stronger local scorer
    reranker_used = None
    if rerank_flag and len(ranked) > top_k:
        try:
            _pool_n = max(KB_RERANK_POOL, top_k * 5)
            # 候选池 = RRF 前 N ∪ 两路各自前 N：只取 RRF 前 N 会把关键词路的强命中
            # 挤出去（见上面 recall_idx 处的实测）。并集最多 2N，精排成本线性可控。
            cand_idx = list(dict.fromkeys([t[0] for t in ranked[:_pool_n]] + recall_idx))
            pool = [(i, 0.0, 0.0) for i in cand_idx]
            texts = [rows[i]["text"] for i in cand_idx]
            _t_r0 = time.time()
            rscores, reranker_used = rerank(query, texts)
            rerank_ms = round((time.time() - _t_r0) * 1000)
            _rerank_pool = len(texts)
            reranked = sorted(zip(cand_idx, rscores), key=lambda x: x[1], reverse=True)
            # 精排分是**裸分**（cross-encoder 输出），加权分照旧给排序/展示用
            ranked = [(i, s * rows[i]["weight"], s) for i, s in reranked]
        except Exception as e:
            note += f"精排不可用({str(e)[:100]})；"

    # ── 相关性地板（verdict）：只有精排分能干净分离库内/库外 ─────────────────────
    # 实测（本机 316 篇真实库，12 个库内问题 vs 8 个库外问题）：
    #   裸精排分：库内 min 0.685 / 中位 0.996 ｜ 库外 max 0.072 / 中位 0.020 → 空隙巨大
    #   最高余弦：库内 min 0.691 ｜ 库外 max 0.688 → **基本重叠**，任何余弦阈值都在刀尖上，
    #             所以纯向量/纯关键词路不做"无关"判定（verdict=null），只给分数让人判断。
    raw_best = max((t[2] for t in ranked), default=None)
    floor = KB_MIN_RERANK if reranker_used else None
    verdict = None
    no_hit = False
    rule = None
    sig = _relevance_signals(rows, query, ckey) if KB_RELEVANCE_RULE else None
    # 精排前 5 名里过地板的块数：判定量的核心。用 max 会被单个离群块劫持（见常量处的注释）。
    over_floor = (sum(1 for t in ranked[:5] if t[2] >= KB_MIN_RERANK)
                  if reranker_used else None)
    # ── 相关性地板：只认精排分（quick 的 RRF 分无量纲，不参与判定）──────────────
    # missing 信号只写进 note 供诊断，不再作为闸门：CJK 二元组里的虚词天然 df=0，
    # 用它判"无关"会误杀中文整句（1.6.7 → 1.6.8 的回归）。真正的判据是精排分：
    # 最高分连裸地板都不到 → 库外问题，no_hit + 清空；有块过地板但不足 MIN_CHUNKS
    # → 弱相关，结果照常返回。
    _n_terms = max(1, int(sig.get("n_terms") or 1)) if sig else 1
    if reranker_used and raw_best is not None and raw_best < KB_MIN_RERANK:
        verdict, rule = "无关", "rerank_below_floor"
        no_hit = True
        note += "精排最高分 %.3f 低于地板 %.2f，判无关；" % (raw_best, KB_MIN_RERANK)
    # ── 第二道：过地板块数（只在真的跑过精排时生效，即 deep）────────────────────
    elif over_floor is not None and over_floor < KB_RELEVANCE_MIN_CHUNKS:
        # 有块过地板但不足 MIN_CHUNKS：判"弱相关"，结果照常返回。
        verdict, rule = "弱相关", "over_floor<%d" % KB_RELEVANCE_MIN_CHUNKS
        note += "精排前 5 名仅 %d 块过地板(%.2f)，判弱相关（结果照常返回）；" % (
            over_floor, KB_MIN_RERANK)
    elif over_floor is not None:
        # 只有真的跑过精排才做**正向**判定：quick 路的分数是 RRF 融合分（无量纲），
        # 与精排 logits 不是一个量纲，拿它比 0.10/0.35 只会得到噪声。
        if raw_best < KB_MIN_RERANK_WEAK:
            verdict, rule = "弱相关", "over_floor>=%d,raw<weak" % KB_RELEVANCE_MIN_CHUNKS
        else:
            verdict, rule = "相关", "over_floor>=%d" % KB_RELEVANCE_MIN_CHUNKS
        note += "精排前 5 名 %d 块过地板，最高 %.3f；" % (over_floor, raw_best)
    # 其余（quick 且 missing=0）：verdict 保持 None，只给结果不声称相关性
    if sig is not None:
        note += "信号 missing=%d best_doc=%.3f；" % (sig["missing"], sig["best_doc"])
    closest = [{"title": rows[t[0]]["title"], "year": rows[t[0]]["year"],
                "section": rows[t[0]]["section"], "score": round(t[1], 4)}
               for t in ranked[:5]] if ranked else []
    if no_hit:
        # 无命中时给"最接近的 5 篇"：把"没有"变成可转述的信息，避免 agent 换词穷举
        note += "库内无相关资料；"

    results = []
    seed_doc_ids = []
    caption_cache = {}
    # 原句选句用的查询词（与 BM25 同一套切词，纯 ASCII/CJK 都能命中）
    q_terms = [t for (t, _kind, _w) in extract_terms(query or "")]
    seen_docs = set()
    seen_dois = set()      # 同一论文的不同 PDF 版本（内容不同 → sha256 去重不合并）
    dup_collapsed = 0
    fig_cache = {}         # doc_id -> figures 行：一次检索里同一篇只查一次
    for i, score, _raw in ([] if no_hit else ranked):
        r = rows[i]
        if r["doc_id"] in seen_docs:
            continue  # 结果层去重：同一篇只保留最高分的一块，避免 Top-K 被同一篇占据
        seen_docs.add(r["doc_id"])
        # 论文级去重：两份 PDF 是不同的 doc（各自 sha256），会各占一个结果位；有 DOI 时按
        # 归一化 DOI（大小写不敏感）折叠，保留得分最高的一条，并从后续候选里补齐 Top-K。
        dkey = (r["doi"] or "").strip().lower().rstrip(".,;")
        if dkey:
            if dkey in seen_dois:
                dup_collapsed += 1
                continue
            seen_dois.add(dkey)
        entry = {
            "doc_id": r["doc_id"],
            "seq": r["seq"],
            "file": Path(r["path"]).name,
            "path": r["path"],
            "title": r["title"],
            "authors": r["authors"],
            "year": r["year"],
            "journal": r["journal"],
            "doc_type": r["doc_type"] if "doc_type" in r.keys() else None,
            "publisher": r["publisher"] if "publisher" in r.keys() else None,
            "venue": _venue_label(r["doc_type"] if "doc_type" in r.keys() else None,
                                  r["journal"], r["publisher"] if "publisher" in r.keys() else None),
            "doi": r["doi"],
            "zotero_key": r["zotero_key"] or None,
            "section": r["section"],
            "para": [r["para_start"], r["para_end"]] if r["para_start"] is not None else None,
            "page": [r["page_start"], r["page_end"]] if r["page_start"] is not None else None,
            "score": round(score, 4),
            "snippet": make_snippet(r["text"], best_term[i] if best_term else None, snippet_w),
        }
        # 证据层（1.7.0）：原句 + 上下文 + 措辞标记；详细查询再加原文整段与相邻块。
        # snippet 保持原样 —— 旧调用方（HTML 答案页、卡片、旧缓存）都还在读它。
        if quote_flag or paragraph_flag:
            _q = make_quote(r["text"], q_terms, max_context=context_sents)
            if quote_flag:
                entry["quote"] = _q["quote"]
                entry["context"] = _q["context"]
                entry["flags"] = _q["flags"]
        if paragraph_flag:
            entry["paragraph"] = _cap_text(r["text"], KB_PARAGRAPH_MAX)
        if neighbors_flag:
            _nb = _neighbor_chunks(db, r["doc_id"], r["seq"])
        elif "[数值]" in (entry.get("flags") or []):
            # 数字命中即使不要求详情，也回填一段**短**相邻正文：本次事故里 620 °C 的真实
            # 含义（"soaking 850 °C … down to 620 °C"）就写在相邻段落，而 quick 默认只拿
            # 命中块，模型看不到它，于是把 620 读成"析出温度"。
            _nb = _neighbor_chunks(db, r["doc_id"], r["seq"], cap=KB_NUM_NEIGHBOR_MAX)
        else:
            _nb = []
        if _nb:
            entry["neighbors"] = _nb
        entry["locator"] = _evidence_locator(r["title"], r["year"], r["section"],
                                             entry["page"], r["seq"])
        # 正文引用块要就地写出处（guidance 第 7 条）：引擎直接给一行现成标签，
        # 模型照抄即可 —— 不让它拿 title/authors 自己拼，否则每篇写法都不一样。
        entry["cite"] = _cite_short(entry)
        # 引文关联：本块正文引用 [n] -> 该文献 References 对应条目（隐式元数据，按需暴露）
        cites = _cited_refs(db, r["doc_id"], r["text"], caption_cache)
        if cites:
            entry["citations"] = cites
        if r["section"] != "Figure/Table":
            fm = _FIGREF_RE.search(r["text"])
            if fm:
                if r["doc_id"] not in caption_cache:
                    caption_cache[r["doc_id"]] = _doc_captions(db, r["doc_id"])
                caps = caption_cache[r["doc_id"]]
                if fm.group(1) in caps:
                    entry["figure"] = "Fig. %s%s — %s" % (
                        fm.group(1), fm.group(2) or "", caps[fm.group(1)][:140])
        # 真实插图（对话输出的贴图通道）：已落盘的图按「页码落区间 / 图号命中」挑 1–2 张。
        # 抽取不在检索路径上做（quick 检索必须保持在亚秒级），只读索引；图不存在就不挂。
        try:
            _fmlabel = None
            _m = _FIGREF_RE.search(r["text"])
            if _m:
                _fmlabel = _m.group(1)
            _attach_figures(db, entry, r["doc_id"], entry.get("page"), _fmlabel, fig_cache,
                            doc_path=r["path"], kind=r["kind"],
                            journal=r["journal"], year=r["year"])
        except Exception:                                    # noqa: BLE001
            pass
        if not r["doi"]:
            first_author = (r["authors"] or "").split(";")[0].split(",")[0].strip()
            # 检索串要能拿去搜到原文：审稿意见/补充材料常把整段正文当标题（几百字），
            # 直接拼进去搜不到任何东西。先剥掉 "PEER REVIEW FILE / Reviewers' comments"
            # 这类前缀，只留首句并截到 120 字，再拼作者与年份。
            _t = r["title"] or ""
            # 前缀可能叠好几层（"PEER REVIEW FILE" → "Reviewers' comments:" →
            # "Reviewer #1 (Remarks to the Author):"），一次 re.sub 只剥一层。
            _junk = re.compile(r"(?i)^\s*(?:peer[- ]?review file"
                               r"|reviewers?'?\s+(?:comments?|reports?|feedback)\s*[:：\-—]?"
                               r"|reviewers?'?\s*(?:#\d+\s*)?(?:\([^)]*\))?\s*[:：\-—]?"
                               r"|decision letter|response to review(ers)?)\s*")
            for _ in range(4):
                _nxt = _junk.sub("", _t)
                if _nxt == _t:
                    break
                _t = _nxt
            _t = re.split(r"(?<=[.。])\s", _t)[0] if _t else ""
            _t = re.sub(r"\s+", " ", _t).strip()[:120]
            search_parts = [_t, first_author,
                            str(r["year"]) if r["year"] else ""]
            entry["search"] = " ".join(p for p in search_parts if p)
        results.append(entry)
        seed_doc_ids.append(r["doc_id"])
        if len(results) >= top_k:
            break

    # 无命中的最终口径：只有 results 为空才是 no_hit。verdict="无关" 但仍有候选时，
    # 结果照常返回；不能把 no_hit 当成"判无关"的同义词，否则调用方拿不到结果也看不到空态。
    no_hit = not results
    if no_hit:
        note += "库内无相关资料；"
    # 同单位多来源数值分歧：只报真分歧（见 find_numeric_conflicts 的口径），无分歧时字段缺省
    _conflicts = find_numeric_conflicts(results)
    # 库规模：卡片与文本都要能显示「库内 N 篇」—— 用户判断"这次真的在查库"的最直接证据。
    try:
        _library_docs = int(db.execute("SELECT COUNT(*) AS n FROM docs").fetchone()["n"])
    except Exception:                                        # noqa: BLE001
        _library_docs = None
    # 相关度分层（文档级）：主题相关 = 最佳块分过地板；高度相关 = 过 KB_MIN_RERANK_HIGH。
    # **只在真跑了精排时成立**：quick 的 RRF 融合分没有绝对含义，拿它分层只会编出假数字。
    _best_by_doc = {}
    for _t in ([] if no_hit else ranked):
        _did = rows[_t[0]]["doc_id"]
        _sc = float(_t[1])
        if _sc > _best_by_doc.get(_did, float("-inf")):
            _best_by_doc[_did] = _sc
    if floor is None:
        _related_docs, _high_docs = len(results), None
    else:
        _related_docs = sum(1 for _v in _best_by_doc.values() if _v >= floor)
        _high_docs = sum(1 for _v in _best_by_doc.values() if _v >= KB_MIN_RERANK_HIGH)
    _total_ms = round((time.time() - t0) * 1000)
    resp = {"query": query, "scored": len(ranked), "top_k": top_k,
            "library_docs": _library_docs,
            "related_docs": _related_docs,
            "highly_related_docs": _high_docs,
            # 耗时拆分：检索（召回）与模型推理（精排）分开计 —— 卡片/HTML 页都能显示时间花在哪。
            "timing": {"load_ms": load_ms, "recall_ms": recall_ms,
                       "rerank_ms": rerank_ms, "total_ms": _total_ms},
            # 检索规模（来源声明用）：召回几路、扫了多少块、精排池多大、有没有真跑精排。
            "stats": {"channels": 2 if mode_used == "hybrid" else 1,
                      "channel_label": {"hybrid": "关键词 + 向量", "keyword": "关键词",
                                        "vector": "向量"}.get(mode_used, str(mode_used)),
                      "scanned": len(rows), "pool": _rerank_pool,
                      "reranked": reranker_used is not None},
            # 证据层档位：detail=True 时每条结果带 paragraph（原文整段）与 neighbors（相邻块）
            "detail": bool(detail), "context_sents": context_sents,
            **({"conflicts": _conflicts} if _conflicts else {}),
            # 用户显式要 keyword 时 mode_used 也是 keyword —— 但这不是降级。
            # 把请求模式带回去，渲染层才能区分"我要的"与"被迫退的"。
            "mode_requested": mode or "hybrid", "mode_used": mode_used,
            # 降级原因（None = 向量路正常）：缺模型/加载失败/索引异维时这里给出原文，
            # 不再只藏在 note 里（note 会被下游截断或与“库内无资料”混在一句）。
            "embedding_error": vec_error,
            "reranker": reranker_used, "results": results,
            # 本次检索实际用到的设备（模型此刻已加载，所以这里必然有真值）
            "device": device_report(),
            # 折叠掉的同论文副本数（渲染层可提示，便于用户知道库里存在多份副本）
            "dup_collapsed": dup_collapsed,
            # 相关性地板与结论：verdict='无关' + no_hit=true 时 results 为空、closest 给出
            # "最接近的 5 篇"。让"库里没有"成为不可误读的信号，而不是返回 Top-3 垃圾。
            "verdict": verdict, "no_hit": no_hit, "max_score": round(raw_best, 4) if raw_best is not None else None,
            "floor": floor, "floor_weak": KB_MIN_RERANK_WEAK if floor is not None else None,
            # 行为判据的可观测项：前端可据此解释"为什么判存疑"，标定脚本也直接读它们
            "missing": sig["missing"] if sig else None,
            "best_doc": sig["best_doc"] if sig else None,
            "relevance_rule": rule,
            # 精排前 5 名的**裸分**：判定量一直只用 max，而 max 会被单个离群块劫持
            # （BACKLOG §2.12 根因 1）。把整个分布暴露出来，才谈得上换判定量。
            "raw_top": [round(t[2], 4) for t in ranked[:5]] if ranked else [],
            # 精排前 5 名里过地板的块数 —— 现在的判定量（见 KB_RELEVANCE_MIN_CHUNKS）
            "over_floor": over_floor,
            "closest": closest,
            # 扫描规模与内存读取耗时：库变大时这是第一个瓶颈，以前完全不可见（R9）
            "scan": {"chunks": len(rows), "load_ms": load_ms, "need_vec": need_vec,
                     "corpus_cached": corpus_hit,
                     "warn": ("库内可检索分块 %d 块，单次查询已需 O(库规模) 扫描；"
                              "十万块级建议等索引化改造（见 docs/BACKLOG.md）" % len(rows))
                             if len(rows) > KB_SCAN_WARN_CHUNKS else None},
            "note": (note + f"命中 {len(ranked)} 块，返回 Top-{len(results)}") if len(ranked) else (note or "无命中"),
            "cached": False, "cache_layer": None,
            "ms": round((time.time() - t0) * 1000)}
    if related_flag and results:
        try:
            kb_key = str(db.execute("PRAGMA database_list").fetchall()[0][2] or "kb")
            if seed_doc_ids:
                resp["related"] = related_docs(db, kb_key, seed_doc_ids, related_k)
        except Exception as e:
            resp["related_error"] = str(e)[:200]
    # 语言提示：零成本检测（只判断是否含 CJK + 库内中文占比），**不改写查询**。
    # 归一化的责任在调用方模型（引擎按原样检索，见文件顶部说明）。
    if _CJK_RE.search(query or ""):
        share = _library_cjk_share(db)
        if share < 0.10:
            resp["lang_note"] = (
                "库内正文以英文为主（抽样中文占比约 %.1f%%），本次已按原样检索：BM25 关键词路"
                "基本空转，命中主要由向量侧跨语言匹配决定。建议改用英文术语重查，"
                "或用 depth=deep 深查。" % (share * 100))
    # 参考文献块（引用格式 v4）：编号＝evidence 下标，三层渲染器原样打印，模型整段粘贴进回答。必须在写缓存之前挂上 —— 缓存存的是整个 resp，晚一步就会「第一次有、缓存命中没有」。
    resp["reference_block"] = _refs_block_md(results)
    resp["source_note"] = _source_note(_library_docs, _related_docs, _high_docs, len(results),
                                        total_ms=_total_ms, cached=False, stats=resp.get("stats"))    # 无命中/弱命中也入缓存：否则 agent 换词重试时每次都要重跑一遍同样的空结果。
    # 索引或元数据变化时 cmd_ingest 会 DELETE FROM cache，key 又含解析器/引擎 token，
    # 所以"负结果"不会陈旧。
    if cache_mode != "off" and cache_key is not None:
        _mem_cache_put(cache_key, resp)
    if cache_mode == "disk" and cache_key is not None:
        try:
            db.execute("INSERT OR REPLACE INTO cache(key, payload, created) VALUES(?,?,?)",
                       (cache_key, json.dumps(resp, ensure_ascii=True), time.time()))
            # 查询缓存行数没有天然上界（每个不同查询一行、每行几 KB），而只有"入库/元数据变化"
            # 时会整体清空 —— 长期使用会一直涨。这里按写入次数偶尔修剪，保留最近
            # KB_QUERY_CACHE_MAX 条（默认 3000）。计数在进程内，不额外查库。
            global _CACHE_WRITES
            _CACHE_WRITES += 1
            if _CACHE_WRITES % 200 == 0:
                db.execute("DELETE FROM cache WHERE key NOT IN "
                           "(SELECT key FROM cache ORDER BY created DESC LIMIT ?)",
                           (KB_QUERY_CACHE_MAX,))
        except sqlite3.OperationalError as ex:
            # 缓存只是加速：异步入库的子进程正持有写锁时会撞锁，而结果已经算完——
            # 不能因为写缓存失败让整次检索作废（与上面 related_docs 的容错一致）。
            # 锁定/busy 以外的 OperationalError 仍然上抛，不掩盖真实故障。
            if "locked" not in str(ex).lower() and "busy" not in str(ex).lower():
                raise
    return resp


def _depth_of(req, default):
    """快速/深度双模式：quick=快速检索（无精排/无关联文献/更少更短），deep=深度检索（全链路）。

    显式传参（top_k/snippet/rerank/related）永远优先于模式缺省。
    非法 depth **报错而不是静默回退**（2026-11-29）：旧实现把 `"Deep"` 当成 quick，调用方
    以为跑了深度检索，实际拿到 Top-2／无精排／无引文链——参数错被伪装成"库内资料少"。
    """
    depth = req.get("depth") or default
    if depth not in ("quick", "deep"):
        raise ValueError("未知 depth：%r（可用：quick / deep）" % (depth,))
    return depth


def _depth_flag(req, key, depth, quick_default, deep_default):
    """rerank/related 的模式化缺省：未传或传 null 时按 depth 取，显式传 bool 就尊重。

    MCP 客户端未传的参数会以 null 编进请求（server 侧已剔除，raw 协议兜底）。"""
    if key in req and req.get(key) is not None:
        return req.get(key) is not False
    return quick_default if depth == "quick" else deep_default


def _evidence_opts(req, depth):
    """证据层档位（1.7.0）：quick 只给原句+1 句上下文，deep（或 detail=true）给整段+相邻块。

    为什么 quick 默认不塞整段：quick 的定位是"单点事实、一两句话答完"，每条证据再挂
    2 000 字符段落，等于把 token 烧在模型不会读的内容上。但"详细查询"必须能拿到原文
    整段 —— 用户说"详细查一下"时就是 `detail=true` 这条路，在 quick 下也开整段。
    """
    raw = req.get("detail")
    detail = (depth == "deep") if raw is None else bool(raw)
    quote_flag = True if req.get("quote") is None else bool(req.get("quote"))
    para_flag = detail if req.get("paragraph") is None else bool(req.get("paragraph"))
    neigh_flag = detail if req.get("neighbors") is None else bool(req.get("neighbors"))
    try:
        ctx = int(req.get("context") if req.get("context") is not None
                  else (2 if detail else 1))
    except (TypeError, ValueError):
        ctx = 1
    return {"detail": detail, "quote_flag": quote_flag, "context_sents": min(max(ctx, 0), 5),
            "paragraph_flag": para_flag, "neighbors_flag": neigh_flag}


def cmd_search(req):
    t0 = time.time()
    query = (req.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    depth = _depth_of(req, "quick")           # kb_search 是查信息入口：默认快速检索
    quick = depth == "quick"
    top_k = min(max(int(req.get("top_k") or (3 if quick else 5)), 1), 10)
    snippet_w = min(max(int(req.get("snippet") or (300 if quick else 400)), 100), 2000)
    filters = req.get("filters") or {}
    mode = req.get("mode") or "hybrid"
    if mode not in ("keyword", "vector", "hybrid"):
        # 非法 mode 曾被 _search_core 包成错误信封，再由本函数覆写成 ok:true，
        # 终端面因此把"参数错"显示成"未命中任何证据块"。这里直接拒。
        return {"ok": False,
                "error": "未知 mode：%r（可用：keyword / vector / hybrid）" % (mode,)}
    cache_mode = cache_mode_of(req)
    rerank_flag = _depth_flag(req, "rerank", depth, False, True)
    related_flag = _depth_flag(req, "related", depth, False, True)
    related_k = min(max(int(req.get("related_k") or 5), 1), 10)
    ev = _evidence_opts(req, depth)
    db = connect(resolve_kb_root(req.get("kb_root")))
    try:
        resp = _search_core(db, query, top_k, snippet_w, filters, mode, cache_mode,
                            rerank_flag, related_flag, related_k, **ev)
        db.commit()
    finally:
        db.close()
    if resp.get("ok") is not False:       # 错误信封（如 unknown mode）不得被覆写成 ok:true
        resp["ok"] = True
    resp["depth"] = depth
    resp["ms_total"] = round((time.time() - t0) * 1000)
    _apply_query_no(resp, req)
    return resp


def cmd_rag(req):
    """Evidence assembly for the DSH kb_rag tool; generation is the model's job."""
    query = (req.get("query") or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    depth = _depth_of(req, "quick")           # #7 两段式：kb_rag 第一跳也先给 quick 直答
    quick = depth == "quick"
    top_k = min(max(int(req.get("top_k") or (2 if quick else 3)), 1), 10)
    snippet_w = 400 if quick else 600
    filters = req.get("filters") or {}
    rerank_flag = _depth_flag(req, "rerank", depth, False, True)
    related_flag = _depth_flag(req, "related", depth, False, True)
    related_k = min(max(int(req.get("related_k") or 5), 1), 10)
    ev = _evidence_opts(req, depth)
    db = connect(resolve_kb_root(req.get("kb_root")))
    try:
        resp = _search_core(db, query, top_k, snippet_w, filters, "hybrid", cache_mode_of(req),
                            rerank_flag, related_flag, related_k, **ev)
        db.commit()
    finally:
        db.close()
    if resp.get("ok") is not False:
        resp["ok"] = True
    resp["depth"] = depth
    resp["evidence"] = resp.pop("results", [])
    if quick:
        resp["guidance"] = ("快速检索：拿到 evidence 立即作答，不要长思考/长推理——"
                            "用户是单点查询。回答控制在一两句内：直接给查到的文献信息/数据/术语，"
                            "标注来源编号 [n]（对应 evidence 下标）即可；"
                            "禁止背景铺垫、延伸分析、二次检索、追加说明；"
                            "用户想要更多背景/延伸时再改用 depth=deep 重查。")
    else:
        resp["guidance"] = (
            "深度检索：基于 evidence 作答，每个事实标注来源编号 [n]（对应 evidence 下标），"
            "可综合多篇证据展开论述（适合领域调研，注意给出背景与脉络）；"
            "资料不足时明确回答\"根据现有资料无法回答\"；多源冲突时分别列出；"
            "答案末尾按来源分三列给补充建议（哪列为空就整列省略，全空则整块省略）："
            "①「库内可查（循引文找到）」：evidence 各条 citations 里标 [库内] 的文献——"
            "必须写出关系链：《被引文献》(作者, 年份) 被 [证据编号] 《证据文献》的引文 Ref n 引用，"
            "并注明已在库内、可直接对其提问；"
            "②「建议补库（循引文发现）」：citations 里未命中库内的条目——写成 (作者, 年份, 期刊/标题)，"
            "注明被 [证据编号] 的 Ref n 引用、尚不在库内，需要时用 Ref 编号定位下载；"
            "③「相关文献」：related 列表（同作者/同期刊/主题相似，元数据相似，无引文关系）。"
            "每条推荐的理由必须写明属于哪种，引文关联的必须带关系链，不得把三种混为一列。")
    # #5 通道 C：同一次调用里把信封渲染成自包含 HTML（不经 LLM、无第二次 IPC 往返）。
    # 只有显式传 answer 才走这条路：不传时行为与 3.3.0 之前完全一致（零回归风险）。
    if req.get("answer"):
        try:
            resp["answer_file"] = _answer_finish(_answer_env(resp, req.get("answer")), req)
        except Exception as e:                                   # noqa: BLE001
            resp["answer_file"] = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
    _apply_query_no(resp, req)
    return resp


# ---------------------------------------------------------------- verify：写数字前回查原句

# 一次 verify 最多几条 claim、最多扫几块候选：这是"写作前的抽查"，不是全库审计。
KB_VERIFY_MAX_CLAIMS = int(_env_float("KB_VERIFY_MAX_CLAIMS", 10))
KB_VERIFY_SCAN_LIMIT = int(_env_float("KB_VERIFY_SCAN_LIMIT", 300))


def _claim_numbers(claim):
    """claim 里的 (单位, 数值)：区间取下界（"850–620 °C" 的两个端点都会成为数值）。"""
    out = []
    for unit, lo, hi in _unit_intervals(claim or ""):
        out.append((unit, lo))
        if hi != lo:
            out.append((unit, hi))
    return out[:6]


def _same_number(text, value, unit):
    """句子里是否出现"同一个数 + 同一单位"。

    容差收到 0.05%/0.05 绝对值：620 与 622 是**两件事**（前者是某篇文献的慢冷终点，
    后者是另一篇的工艺窗口），放宽到 0.5% 就会把两条不同 claim 的证据串起来 ——
    这正是本次事故的形态，verify 不能自己犯。
    """
    want = _canon_unit(unit)
    tol = max(0.05, abs(float(value)) * 0.0005)
    for u, lo, hi, _pos in _unit_measures(text or ""):
        if _canon_unit(u) != want:
            continue
        if lo - tol <= float(value) <= hi + tol:
            return True
    return False


def _prose_score(sent):
    """正文感：字母多、数字少。坐标轴/表格块（"925 °C 793 °C 723 °C …"）分数很低 ——
    它们经常含目标数字，却不含任何论断，挑成"最佳证据"等于把图注当结论。"""
    n = len(sent) or 1
    letters = sum(1 for c in sent if c.isalpha())
    digits = sum(1 for c in sent if c.isdigit())
    return round((letters - 2 * digits) / n, 4)


def _num_rel_error(text, claim_nums):
    """句子里同类单位数值与 claim 数值的最小相对误差（0 = 逐字对上）。

    为什么不能按句子长度挑 best：claim「957 °C」命中的常是 200+ 字符的长句（"…852–934…
    961…"），真正写 957 的短句反而排在后面 —— 挑长句等于把证据换成"读起来更全面"的那条。
    """
    best = 9.9
    want = {_canon_unit(u) for u, _v in (claim_nums or [])}
    for m in _NUM_UNIT.finditer(text or ""):
        head = re.match(r"\d+(?:\.\d+)?", m.group(0))
        um = _UNIT_TAIL.search(m.group(0))
        if not head or not um or _canon_unit(um.group(0)) not in want:
            continue
        try:
            v = float(head.group(0))
        except ValueError:
            continue
        for unit, val in claim_nums or []:
            if _canon_unit(unit) != _canon_unit(um.group(0)):
                continue
            rel = abs(v - float(val)) / max(1e-9, abs(float(val)))
            best = min(best, rel)
    return best


def _verify_candidates(db, claim_nums, terms, limit=None):
    """句子级候选召回：按"数字字面量 / 内容词"取块，再切句，逐句标注命中情况。

    为什么到句子级而不复用检索：verify 要回答的是"**原句**里有没有这个数、是不是推断"，
    块级结果正是本次事故出问题的那一层（窗口截断）。这里按句子给证据，不做任何概括。
    """
    limit = KB_VERIFY_SCAN_LIMIT if not limit else limit
    pats = []
    for _u, v in claim_nums[:3]:
        pats.append("%" + _fmt_num(v) + "%")
    for t in terms[:4]:
        if len(t) >= 3 and not t.isdigit():
            pats.append("%" + t + "%")
    out, seen = [], set()
    if not pats:
        return out
    sql = ("SELECT c.text, c.section, c.seq, c.page_start, c.page_end, c.doc_id, "
           "d.title, d.year, d.authors, d.doi FROM chunks c "
           "JOIN docs d ON d.id = c.doc_id WHERE c.weight > 0 AND c.text LIKE ? LIMIT 200")
    for pat in pats:
        try:
            rows = db.execute(sql, (pat,)).fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            key = (r["doc_id"], r["seq"])
            if key in seen:
                continue
            seen.add(key)
            text = r["text"] or ""
            spans = _sentence_spans(text)
            page = [r["page_start"], r["page_end"]] if r["page_start"] is not None else None
            for i, (s, e) in enumerate(spans):
                sent = text[s:e].strip()
                if len(sent) < 20:
                    continue
                num_hit = any(_same_number(sent, v, u) for u, v in claim_nums) if claim_nums else False
                low = sent.lower()
                term_hits = sum(1 for t in terms if t and t in low)
                if not num_hit and term_hits == 0:
                    continue
                c0, c1 = max(0, i - 1), min(len(spans), i + 2)
                ctx = text[spans[c0][0]:spans[c1 - 1][1]].strip()
                out.append({
                    "quote": sent, "context": _cap_text(ctx, 900, soft=False),
                    "flags": quote_flags(sent), "context_flags": quote_flags(ctx),
                    "num_hit": num_hit, "term_hits": term_hits,
                    "prose": _prose_score(sent),
                    "locator": _evidence_locator(r["title"], r["year"], r["section"], page, r["seq"]),
                })
                if len(out) >= limit:
                    return out
    return out


def _verify_one(db, claim, top_k):
    nums = _claim_numbers(claim)
    terms = [t for (t, _k, _w) in extract_terms(claim or "")
             if t and not re.fullmatch(r"[\d.]+", t)]
    cands = _verify_candidates(db, nums, terms)
    num_cands = [c for c in cands if c["num_hit"]]
    term_cands = [c for c in cands if not c["num_hit"]]
    term_match = False
    if num_cands:
        # 数值优先：先把"和 claim 数字最接近"的那批挑出来（620 与 622 是两件事，不能
        # 因为 622 那句带着 inferred 措辞就把 620 的证据拿来说 622 的事 —— 这正是
        # 跨文献拼接的形态，verify 自己不能犯）。再只在这批里看推断措辞。
        errs = [(_num_rel_error(c["quote"], nums), c) for c in num_cands]
        best_err = min(e for e, _c in errs)
        near = [c for e, c in errs if e <= best_err + 1e-6]
        hedged_near = [c for c in near
                       if "[推断性措辞]" in c["flags"] or "[推断性措辞]" in c["context_flags"]]
        best = max(hedged_near or near, key=lambda c: (c["term_hits"],
                                                       c.get("prose") or 0.0,
                                                       -abs(len(c["quote"]) - 220)))
        verdict = "author_claim" if hedged_near else "matched"
        pool = hedged_near or num_cands
        term_match = any(t and t in (best.get("quote") or "").lower() for t in terms)
    elif term_cands:
        # 语境词在库内、但库里没有这个数（或同单位数值对不上）—— 数字是记错/拼接的高发区
        best = max(term_cands, key=lambda c: c["term_hits"])
        verdict = "mismatch"
        pool = term_cands
        term_match = True
    else:
        best = None
        verdict = "not_found"
        pool = []
    return {"claim": claim, "verdict": verdict,
            # term_match=false 表示"数字在库内，但库内原句里没有 claim 的语境词"——
            # 跨语言（中文 claim + 英文库）时它恒为 false，此时 matched 只代表"这个数存在"，
            # 不代表"这句话被支持"。渲染层要把这层差别讲给模型听。
            "term_match": term_match,
            "best_quote": (best or {}).get("quote"),
            "context": (best or {}).get("context"),
            "flags": (best or {}).get("flags") or [],
            "locator": (best or {}).get("locator"),
            "matches": [{k: c[k] for k in ("quote", "locator", "flags", "num_hit")}
                        for c in pool[:top_k]]}


# ---------------------------------------------------------------- answer audit (1.8.0)
#
# 交付后的"按参考文献查表 → 回读原文"。设计见 docs/DESIGN-ANSWER-AUDIT.md：
#   answer markdown → 解析引用块 / 正文上标 / 参考文献 → 查 docs → 只在该篇内定位
#   → 按 depth 读 block / section / doc → 规则判定 → 表格 + JSON。
# 这里不调用 kb_search，也不重启 PDF 解析；chunks 本身就是按 seq 排好的原文。

_AUDIT_SEV = {
    "ref_unresolved": "fail", "quote_edited": "fail", "misattributed": "fail",
    "quote_grafted": "fail", "quote_spliced": "fail", "quote_absent": "fail",
    "polarity_flip": "fail", "number_absent": "fail",
    "no_ref_block": "fail", "sup_without_ref": "fail", "quote_without_ref": "fail",
    "ref_mismatch": "fail",
    "quote_unverified": "warn", "cite_year_mismatch": "warn",
    "cite_author_mismatch": "warn", "section_drift": "warn",
    "inference_leak": "warn", "condition_dropped": "warn",
    "claim_overreach": "warn", "overreach": "warn", "unsourced_number": "warn",
    "ref_not_used": "warn", "bracket_citation": "warn",
    "no_source_note": "warn", "no_stats_line": "warn",
    "cite_missing": "info", "no_data_declared": "info",
}

_AUDIT_LABEL = {
    "ref_unresolved": "参考文献未查到", "quote_edited": "原句被改写",
    "quote_unverified": "原句未在该篇找到", "misattributed": "出处挂错",
    "quote_grafted": "片段来自他篇", "quote_spliced": "原句拼接",
    "quote_absent": "原文无此句", "cite_year_mismatch": "引用年份不符",
    "cite_author_mismatch": "引用作者不符", "section_drift": "章节漂移",
    "inference_leak": "推断被写成实测", "polarity_flip": "否定写成肯定",
    "condition_dropped": "条件丢失", "number_absent": "数字不在原文",
    "claim_overreach": "评价词无原文", "overreach": "主体词无原文",
    "unsourced_number": "无出处数字", "ref_not_used": "条目未使用",
    "bracket_citation": "正文使用 [n]", "no_source_note": "缺来源说明",
    "no_stats_line": "缺 stats_line", "cite_missing": "引用块缺 cite",
    "no_ref_block": "缺参考文献块", "sup_without_ref": "上标无条目",
    "quote_without_ref": "引用块无条目", "ref_mismatch": "编号与 evidence 不符",
    "no_data_declared": "声明库内无资料",
}

_AUDIT_SUP_MAP = {"⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
                  "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9"}
_AUDIT_SUP_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]+")
_AUDIT_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+")
_AUDIT_REFS_HEAD_RE = re.compile(r"^\s{0,3}#{1,6}\s*(?:参考文献|references?)\s*$", re.I)
_AUDIT_REF_LINE_RE = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?\[(\d+)\](?:\*\*)?\s*(.+)$")
_AUDIT_QUOTE_LINE_RE = re.compile(r"^(?:\*\*)?\[(\d+)\](?:\*\*)?\s*❝\s*(.+)$")
_AUDIT_NEG_RE = re.compile(
    r"\b(?:not|no|without|never|neither|nor|cannot|can't|failed|absence|excluded|"
    r"avoid(?:ed|s)?|lack(?:s|ed)?)\b|未|无|没有|不能|不会|并不|并非|不是|避免|缺乏", re.I)
_AUDIT_HEDGE_RE = re.compile(
    r"\b(?:presum\w*|assum\w*|expect\w*|anticipat\w*|suggest\w*|indicat\w*|"
    r"impl(?:y|ies|ied)|probabl[ey]|likely|possibly|appears?\s+to|seems?\s+to|"
    r"estimat\w*|may\s+be|might\s+be|could\s+be|should\s+be|is believed)\b"
    r"|推测|推断|预期|假定|估计|据信|可能|或许|大概|应该是|作者认为|作者推断", re.I)
_AUDIT_OVERREACH_RE = re.compile(
    r"\b(?:best|optimal|optimum|must|always|never|prove[sd]?|demonstrat\w+|"
    r"unique|first|unprecedented|without\s+exception|only)\b|"
    r"最优|最佳|必须|必然|一定|证明|唯一|首次|前所未有|绝对|总是|无例外", re.I)
_AUDIT_SUMMARY_START_RE = re.compile(
    r"^\s*(?:these\s+results|therefore|thus|in\s+conclusion|collectively|overall|"
    r"综上|因此|由此可见|这表明)", re.I)
_AUDIT_NO_DATA_RE = re.compile(
    r"(?:库内无(?:相关)?(?:资料|数据|文献)|根据现有资料无法回答|库内没有(?:相关)?(?:资料|数据|文献)|"
    r"没有找到.{0,12}(?:文献|资料|数据)|no\s+relevant\s+(?:documents|data))", re.I)
_AUDIT_SOURCE_NOTE_RE = re.compile(r"以上内容全部由\s*\[?\s*kb-rag", re.I)
_AUDIT_STATS_RE = re.compile(r"检索\s+\d+(?:\.\d+)?\s*ms")
_AUDIT_ATMOS_RE = re.compile(
    r"\b(?:air|oxygen|argon|nitrogen|hydrogen|methane|CH4|H2|Ar|N2|O2|vacuum|"
    r"ambient|atmospheric|inert)\b", re.I)
_AUDIT_SUBSTRATE_RE = re.compile(
    r"\b(?:copper|Cu|nickel|Ni|silicon|SiO2|SiC|sapphire|mica|quartz|glass|wafer|foil|substrate)\b",
    re.I)
_AUDIT_METHOD_RE = re.compile(
    r"\b(?:CVD|PVD|ALD|sputter(?:ing)?|evaporat\w*|anneal\w*|deposition|growth|grown|grow|"
    r"etch\w*|lithograph\w*|exfoliat\w*)\b", re.I)
_AUDIT_UNIT_AFTER_SUP = re.compile(
    r"^\s*(?:°C|℃|K\b|m\b|cm\b|mm\b|nm\b|µm\b|μm\b|Pa\b|kPa\b|MPa\b|GPa\b|"
    r"Torr\b|bar\b|%|mol\b|wt\b|at\b|V\b|kV\b|h\b|min\b|s\b|Å\b)", re.I)


def _audit_norm(s):
    s = str(s or "").replace("\u00a0", " ")
    s = (s.replace("’", "'").replace("‘", "'")
          .replace("“", '"').replace("”", '"'))
    return re.sub(r"\s+", " ", s).strip().lower()


def _audit_plain(s):
    """去掉 markdown 装饰，保留正文；供引用文本/参考答案匹配使用。"""
    s = str(s or "")
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\\([\\`*_{}\[\]()#+\-.!])", r"\1", s)
    s = s.replace("**", "").replace("__", "").replace("`", "")
    return s.strip()


def _audit_finding(code, detail="", **extra):
    out = {"code": code, "sev": _AUDIT_SEV.get(code, "warn"),
           "label": _AUDIT_LABEL.get(code, code)}
    if detail:
        out["message"] = str(detail)
    out.update(extra)
    return out


def _audit_split_quote_meta(text):
    """引用块尾部 `（Author A · 2024 · Carbon · §Results · p.4）` → (原句, cite)。"""
    text = str(text or "").strip()
    m = re.search(r"\s*[（(]([^（）()]*?)[）)]\s*$", text)
    if m:
        meta = m.group(1).strip()
        if meta and ("·" in meta or "•" in meta or "§" in meta or "p." in meta.lower()):
            return text[:m.start()].strip(), meta
    return text, ""


def _audit_parse_cite(meta):
    out = {"raw": meta or "", "author": None, "year": None,
           "journal": None, "section": None, "page": None}
    if not meta:
        return out
    parts = [p.strip() for p in re.split(r"\s*[·•]\s*", meta) if p.strip()]
    for idx, p in enumerate(parts):
        if p.startswith("§"):
            out["section"] = p[1:].strip()
            continue
        if re.match(r"^p\.", p, re.I):
            out["page"] = p
            continue
        ym = re.search(r"\b((?:19|20)\d{2})\b", p)
        if ym:
            out["year"] = int(ym.group(1))
            continue
        if idx == 0 and out["author"] is None:
            out["author"] = p
        elif out["journal"] is None:
            out["journal"] = p
    return out


def _audit_sup_numbers(text):
    """从一句正文里取上标引用号；指数（10⁶、cm⁻²、x²）不当引注。"""
    out = []
    for m in _AUDIT_SUP_RE.finditer(text or ""):
        prev = text[m.start() - 1] if m.start() > 0 else ""
        if prev in "⁻⁺ˉ" or prev.isdigit():
            continue
        if _AUDIT_UNIT_AFTER_SUP.match(text[m.end():]):
            continue
        digits = "".join(_AUDIT_SUP_MAP.get(c, "") for c in m.group(0))
        if not digits:
            continue
        out.append(int(digits))
    return out


def _audit_parse_answer(answer):
    """把答案拆成 references / quote blocks / 正文句（带上标号与位置）。"""
    text = str(answer or "")
    lines = text.splitlines()
    refs, refs_order = {}, []
    ref_head = None
    ref_end = len(lines)
    for i, line in enumerate(lines):
        if _AUDIT_REFS_HEAD_RE.match(line):
            ref_head = i
            for j in range(i + 1, len(lines)):
                if _AUDIT_HEADING_RE.match(lines[j]):
                    ref_end = j
                    break
            break
    has_ref_block = ref_head is not None
    if has_ref_block:
        cur = None
        for i in range(ref_head + 1, ref_end):
            raw = lines[i].strip()
            if not raw:
                continue
            if (_AUDIT_SOURCE_NOTE_RE.search(raw)
                    or (("快速检索" in raw or "深度检索" in raw)
                        and _AUDIT_STATS_RE.search(raw))
                    or raw.startswith("关键量证据：")):
                break
            if raw.startswith(">"):
                continue
            m = _AUDIT_REF_LINE_RE.match(lines[i])
            if m:
                n = int(m.group(1))
                if n not in refs:
                    refs_order.append(n)
                refs[n] = {"n": n, "text": m.group(2).strip(), "line": i}
                cur = refs[n]
            elif cur is not None:
                # 引用条目偶有换行：续到上一条，不另起假条。
                cur["text"] += " " + raw

    quotes = []
    quote_lines = set()
    i = 0
    while i < len(lines):
        if re.match(r"^\s*>", lines[i]):
            start = i
            block = []
            while i < len(lines) and lines[i].strip() and re.match(r"^\s*>", lines[i]):
                block.append(re.sub(r"^\s*>\s?", "", lines[i], count=1))
                i += 1
            joined = " ".join(x.strip() for x in block if x.strip()).strip()
            qm = _AUDIT_QUOTE_LINE_RE.match(joined)
            if qm:
                quote, meta = _audit_split_quote_meta(qm.group(2))
                cite = _audit_parse_cite(meta)
                quotes.append({"n": int(qm.group(1)), "quote": quote, "cite": cite,
                               "line": start, "line_end": i - 1, "raw": joined})
            for k in range(start, i):
                quote_lines.add(k)
            continue
        i += 1

    sentences = []
    order = 0
    for i, line in enumerate(lines):
        if ref_head is not None and ref_head <= i < ref_end:
            continue
        if i in quote_lines:
            continue
        rawline = line.strip()
        if not rawline:
            continue
        if _AUDIT_HEADING_RE.match(line):
            continue
        if re.match(r"^\s*\|?[\s:|-]+\|?\s*$", line):
            continue
        if rawline.startswith("```"):
            continue
        if (_AUDIT_SOURCE_NOTE_RE.search(rawline)
                or (("快速检索" in rawline or "深度检索" in rawline)
                    and _AUDIT_STATS_RE.search(rawline))
                or rawline.startswith("关键量证据：")):
            continue
        core = _audit_plain(rawline)
        core = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", core)
        for s, e in _sentence_spans(core):
            raw_sent = core[s:e].strip()
            if not raw_sent:
                continue
            sups = _audit_sup_numbers(raw_sent)
            clean = _AUDIT_SUP_RE.sub("", raw_sent)
            clean = _audit_plain(re.sub(r"\s+", " ", clean).strip())
            if not clean:
                continue
            sentences.append({"text": clean, "raw": raw_sent, "refs": sups,
                              "line": i, "order": order})
            order += 1

    return {"refs": refs, "refs_order": refs_order, "has_ref_block": has_ref_block,
            "quotes": quotes, "sentences": sentences,
            "no_data": _AUDIT_NO_DATA_RE.search(text) is not None,
            "answer": text}


def _audit_ref_tokens(text):
    s = _audit_norm(_audit_plain(text))
    out = set()
    for w in re.findall(r"[a-z0-9][a-z0-9\-]{2,}", s):
        if w not in STOP and not w.isdigit():
            out.add(w)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", s):
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def _audit_docs(db):
    return [dict(r) for r in db.execute(
        "SELECT id,title,authors,year,journal,doi,path FROM docs").fetchall()]


def _audit_resolve_ref(ref_text, docs):
    """参考文献条目 → docs：DOI 精确 → 题名 token 覆盖 → 作者+年份。"""
    raw = _audit_plain(ref_text or "")
    for doi in _DOI_RE.findall(raw):
        d_norm = doi.rstrip(".,;").lower()
        for d in docs:
            if str(d.get("doi") or "").strip().lower() == d_norm:
                return {"doc": d, "how": "doi"}
    low = _audit_norm(raw)
    ref_tokens = _audit_ref_tokens(raw)
    best = (0.0, None)
    for d in docs:
        title = str(d.get("title") or "")
        tokens = _audit_ref_tokens(title)
        if len(tokens) < 4:
            continue
        hit = sum(1 for t in tokens if t in ref_tokens)
        cov = hit / float(len(tokens))
        if cov >= 0.6 and cov > best[0]:
            best = (cov, d)
    if best[1] is not None:
        return {"doc": best[1], "how": "title"}
    years = [int(y) for y in re.findall(r"\b((?:19|20)\d{2})\b", raw)]
    if years:
        candidates = []
        for d in docs:
            if d.get("year") not in years:
                continue
            auth_tokens = [t for t in re.findall(r"[A-Za-z]{3,}", str(d.get("authors") or ""))
                           if t.lower() not in STOP]
            score = sum(1 for t in auth_tokens if re.search(
                r"(?<![A-Za-z])" + re.escape(t) + r"(?![A-Za-z])", raw, re.I))
            if score:
                candidates.append((score, d))
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return {"doc": candidates[0][1], "how": "author_year"}
    return None


def _audit_doc_chunks(db, doc_id, cache):
    if doc_id in cache:
        return cache[doc_id]
    rows = db.execute(
        "SELECT id,seq,section,text,page_start,page_end,para_start,para_end,weight "
        "FROM chunks WHERE doc_id=? ORDER BY seq", (doc_id,)).fetchall()
    chunks = [dict(r) for r in rows]
    cache[doc_id] = chunks
    return chunks


def _audit_all_texts(db, cache):
    """全库文本缓存（只在目标篇找不到时才懒加载，用于区分挂错/缺席）。"""
    if "all_texts" in cache:
        return cache["all_texts"]
    by = {}
    rows = db.execute(
        "SELECT doc_id,seq,section,text,page_start,page_end FROM chunks "
        "WHERE weight > 0 ORDER BY doc_id, seq").fetchall()
    for r in rows:
        by.setdefault(int(r["doc_id"]), []).append(dict(r))
    cache["all_texts"] = by
    cache["all_raw"] = {
        did: "\n".join(c.get("text") or "" for c in chunks)
        for did, chunks in by.items()
    }
    cache["all_norm"] = {
        did: _audit_norm(txt) for did, txt in cache["all_raw"].items()
    }
    return by


def _audit_similarity(qn, cn):
    if not qn or not cn:
        return 0.0, 0
    sm = difflib.SequenceMatcher(None, qn, cn, autojunk=False)
    blocks = sm.get_matching_blocks()
    total = sum(b.size for b in blocks)
    longest = max([b.size for b in blocks] + [0])
    return min(1.0, total / float(len(qn))), longest


def _audit_chunk_info(idx, ch):
    page = None
    if ch.get("page_start") is not None:
        page = [ch.get("page_start"), ch.get("page_end")]
    return {"chunk_index": idx, "seq": ch.get("seq"), "section": ch.get("section"),
            "page": page}


def _audit_locate_quote(quote, chunks):
    """只在这一篇的 chunks 里找逐字命中；找不到时算覆盖率。"""
    qn = _audit_norm(quote)
    if not qn or not chunks:
        return {"kind": "none", "ratio": 0.0, "best": None, "longest": 0}
    for idx, ch in enumerate(chunks):
        cn = _audit_norm(ch.get("text") or "")
        if qn in cn:
            info = _audit_chunk_info(idx, ch)
            return {"kind": "exact", "ratio": 1.0, "best": info,
                    "longest": len(qn), "pos": cn.find(qn)}
    best = None
    best_ratio, best_longest = 0.0, 0
    q_tokens = _audit_ref_tokens(quote)
    for idx, ch in enumerate(chunks):
        cn = _audit_norm(ch.get("text") or "")
        if not cn:
            continue
        # 轻量粗筛：一个共享实词都没有的块不可能承载这句原句。
        if q_tokens and not any(t in cn for t in q_tokens):
            continue
        ratio, longest = _audit_similarity(qn, cn)
        if (ratio, longest) > (best_ratio, best_longest):
            best_ratio, best_longest = ratio, longest
            best = _audit_chunk_info(idx, ch)
    min_longest = max(6, min(24, int(len(qn) * 0.15)))
    if best is not None and best_ratio >= 0.85 and best_longest >= min_longest:
        return {"kind": "edited", "ratio": round(best_ratio, 3), "best": best,
                "longest": best_longest}
    return {"kind": "none", "ratio": round(best_ratio, 3), "best": best,
            "longest": best_longest}


def _audit_context(chunks, idx, depth):
    n = len(chunks)
    if idx is None or idx < 0 or idx >= n:
        return {"depth": depth, "blocks": 0, "chars": 0, "indices": []}
    if depth == "block":
        idxs = list(range(max(0, idx - 1), min(n, idx + 2)))
    elif depth == "section":
        sec = chunks[idx].get("section")
        same = [i for i, c in enumerate(chunks) if c.get("section") == sec]
        if len(same) > 40:
            idxs = list(range(max(0, idx - 20), min(n, idx + 21)))
        else:
            idxs = same
    else:
        idxs = list(range(n))
    return {"depth": depth, "blocks": len(idxs),
            "chars": sum(len(chunks[i].get("text") or "") for i in idxs),
            "indices": idxs}


def _audit_source_window(chunk_text, quote):
    """命中块内最像 quote 的句子 + 前一句（推断/否定/条件都按这个小窗口判）。"""
    qn = _audit_norm(quote)
    text = chunk_text or ""
    spans = _sentence_spans(text)
    if not spans:
        return {"sentence": text.strip(), "window": [text.strip()], "index": 0}
    best = (-1.0, -1)
    for i, (s, e) in enumerate(spans):
        pn = _audit_norm(text[s:e])
        if qn and qn in pn:
            best = (9.0, i)
            break
        ratio, _ = _audit_similarity(qn, pn)
        if ratio > best[0]:
            best = (ratio, i)
    i = best[1] if best[1] >= 0 else 0
    s0, e0 = spans[i]
    win = []
    if i > 0:
        s1, e1 = spans[i - 1]
        win.append(text[s1:e1].strip())
    win.append(text[s0:e0].strip())
    return {"sentence": text[s0:e0].strip(), "window": win, "index": i}


def _audit_slots(text):
    text = str(text or "")
    return {
        "temperature": bool(re.search(r"\d+(?:\.\d+)?\s*(?:°C|℃|K\b)", text)),
        "atmosphere": bool(_AUDIT_ATMOS_RE.search(text)),
        "substrate": bool(_AUDIT_SUBSTRATE_RE.search(text)),
        "method": bool(_AUDIT_METHOD_RE.search(text)),
    }


def _audit_topic_terms(text):
    return _audit_ref_tokens(text)


def _audit_number_checks(sentence, doc_texts, all_docs=None, unit_cache=None):
    """返回 (missing, found_elsewhere)；数字+单位在 cited docs 的全文里逐个核对。"""
    missing, elsewhere = [], []
    vals = _unit_measures(sentence or "")
    for unit, lo, hi, _pos in vals:
        ends = [lo] if abs(hi - lo) < 1e-12 else [lo, hi]
        for v in ends:
            found = any(_same_number(t, v, unit) for t in doc_texts)
            if found:
                continue
            # 数值在文中出现但单位在表头：只记 info，不冒充错误（留给上层渲染）。
            where = []
            for did, text in (all_docs or {}).items():
                if _same_number(text, v, unit):
                    where.append(did)
            if where:
                elsewhere.append({"value": v, "unit": _canon_unit(unit),
                                  "doc_ids": sorted(where)})
            else:
                missing.append({"value": v, "unit": _canon_unit(unit)})
    return missing, elsewhere


def _audit_author_cite_match(cited, authors):
    cited = str(cited or "").strip()
    if not cited:
        return True
    cited = re.sub(r"^(?:et\s+al\.?|等)[,\s]*", "", cited, flags=re.I).strip()
    authors = str(authors or "")
    if not authors:
        return True
    for part in re.split(r"[;；,，]", authors):
        part = part.strip()
        if not part:
            continue
        if cited.lower() in part.lower():
            return True
        last = part.split()[-1] if part.split() else part
        if cited.lower() == last.lower():
            return True
        if _author_name_match(part, cited):
            return True
    return False


def _audit_ref_map(refs):
    """宿主传来的 refs：{n:{doc_id,seq}}（也容忍 list[2]）。"""
    out = {}
    if not isinstance(refs, dict):
        return out
    for k, v in refs.items():
        try:
            n = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, dict):
            out[n] = v
        elif isinstance(v, (list, tuple)) and len(v) >= 2:
            out[n] = {"doc_id": v[0], "seq": v[1]}
    return out


def _audit_pair_quotes(parsed):
    """按文档位置配对：结论句 → 其后最近的同号引用块（反向：块取最近的前句）。"""
    for q in parsed["quotes"]:
        cands = [s for s in parsed["sentences"]
                 if q["n"] in s["refs"] and s["line"] <= q["line"]]
        q["paired"] = max(cands, key=lambda s: (s["line"], s["order"])) if cands else None
    return parsed


def _audit_other_exact(qn, all_texts, all_norm, exclude_id=None):
    for did, txt in all_norm.items():
        if exclude_id is not None and int(did) == int(exclude_id):
            continue
        if qn in txt:
            seq = None
            section = None
            for ch in all_texts.get(did, []):
                if qn in _audit_norm(ch.get("text") or ""):
                    seq = ch.get("seq")
                    section = ch.get("section")
                    break
            return {"doc_id": int(did), "seq": seq, "section": section}
    return None


def _audit_graft(qn, target_norm, all_norm, target_id):
    """18 字符窗口（含数字或 ≥4 词）本文没有、别篇逐字有 → 两篇缝一句。"""
    if len(qn) < 18:
        return None
    seen = set()
    for start in range(0, len(qn) - 18 + 1, 6):
        seg = qn[start:start + 18].strip()
        if not seg or seg in seen:
            continue
        seen.add(seg)
        if not (re.search(r"\d", seg) or len(re.findall(r"[a-z]{2,}", seg)) >= 4):
            continue
        if target_norm and seg in target_norm:
            continue
        for did, txt in all_norm.items():
            if target_id is not None and int(did) == int(target_id):
                continue
            if seg in txt:
                return {"segment": seg, "doc_id": int(did)}
    return None


def _audit_splice(qn, all_norm):
    """原句整体查无，但前后两半能在别处找到（跨篇或同篇不同段）。"""
    if len(qn) < 40:
        return None
    # 切点不能只取中点：同篇跨段/跨篇拼接时接缝不在正中间。只试空白处，限 24 个
    # （每半至少 18 字符），避免长句把审计拖成全库 O(n²) 搜索。
    lo, hi = int(len(qn) * 0.25), int(len(qn) * 0.75)
    spaces = [m.start() for m in re.finditer(r"\s+", qn) if lo <= m.start() <= hi]
    if len(spaces) > 24:
        step = len(spaces) / 24.0
        spaces = [spaces[int(i * step)] for i in range(24)]
    for sp in spaces:
        left, right = qn[:sp].strip(), qn[sp:].strip()
        if len(left) < 18 or len(right) < 18:
            continue
        ldocs = sorted(int(did) for did, txt in all_norm.items() if left in txt)
        if not ldocs:
            continue
        rdocs = sorted(int(did) for did, txt in all_norm.items() if right in txt)
        if ldocs and rdocs:
            return {"left_docs": ldocs, "right_docs": rdocs}
    return None


def _audit_report_md(result):
    def _esc(s):
        return str(s or "").replace("|", "\\|").replace("\n", " ").strip()

    lines = ["## 信息验证（按参考文献查表 → 回读原文）", "",
             "| # | 原句 | 查表落点（重读深度） | 判定 | 依据 |",
             "|---|---|---|---|---|"]
    for c in result.get("checks", []):
        res = c.get("resolved")
        loc = c.get("locate") or {}
        ctx = c.get("context") or {}
        if res:
            where = "doc%s#%s §%s · 读 %s 块/%s 字" % (
                res.get("doc_id"), loc.get("seq") if loc.get("seq") is not None else "-",
                loc.get("section") or "?", ctx.get("blocks", 0), ctx.get("chars", 0))
        else:
            where = "未解析"
        findings = c.get("findings") or []
        sevs = [f.get("sev") for f in findings]
        if "fail" in sevs:
            verdict = "✗ 需修正"
        elif "warn" in sevs:
            verdict = "⚠ 存疑"
        else:
            verdict = "✓ 通过"
        basis = []
        for f in findings:
            if f.get("sev") == "info" and not f.get("message"):
                continue
            msg = f.get("label") or f.get("code")
            if f.get("message"):
                msg += "：" + str(f.get("message"))
            basis.append(msg)
        if not basis:
            basis.append("逐字命中（覆盖率 1.00）" if loc.get("kind") == "exact" else "无异常")
        lines.append("| [%s] | %s | %s | %s | %s |" % (
            c.get("n"), _esc(str(c.get("quote") or "")[:120]),
            _esc(where), verdict, _esc("；".join(basis)[:240])))
    s = result.get("summary") or {}
    lines.append("")
    lines.append("**结论**：%d 条引用 → 通过 %d / 存疑 %d / 需修正 %d（%s）" % (
        s.get("quotes", 0), s.get("ok", 0), s.get("warn", 0), s.get("fail", 0),
        str(s.get("verdict") or "").upper()))
    extra = []
    for group, items in (("引用完整性", result.get("integrity") or []),
                         ("格式", result.get("format") or [])):
        for f in items:
            if not isinstance(f, dict):
                continue
            mark = {"fail": "✗", "warn": "⚠", "info": "ℹ"}.get(f.get("sev"), "-")
            msg = "`%s` %s" % (f.get("code"), f.get("message") or "")
            extra.append("- %s %s" % (mark, msg.strip()))
    if extra:
        lines.append("")
        lines.append("**引用完整性与格式**")
        lines.extend(extra)
    return "\n".join(lines)


def _audit_answer(db, answer, depth="section", refs=None):
    t0 = time.time()
    parsed = _audit_pair_quotes(_audit_parse_answer(answer))
    docs = _audit_docs(db)
    resolved = {
        n: _audit_resolve_ref((info or {}).get("text"), docs)
        for n, info in parsed["refs"].items()
    }
    ref_map = _audit_ref_map(refs)
    integrity, fmt = [], []
    used_nums = set()
    reported_sup = set()
    for n in parsed["refs_order"]:
        if resolved.get(n) is None:
            integrity.append(_audit_finding(
                "ref_unresolved", "[%d] 未在库内查到（DOI/题名/作者+年份均未命中）" % n,
                n=n, ref=(parsed["refs"].get(n) or {}).get("text", "")[:240]))
    for q in parsed["quotes"]:
        used_nums.add(q["n"])
        if q["n"] not in parsed["refs"]:
            integrity.append(_audit_finding(
                "quote_without_ref", "引用块 [%d] 没有对应参考文献条目" % q["n"], n=q["n"]))
    for s in parsed["sentences"]:
        for n in s.get("refs") or []:
            used_nums.add(n)
            if n not in parsed["refs"] and n not in reported_sup:
                reported_sup.add(n)
                integrity.append(_audit_finding(
                    "sup_without_ref", "正文上标 %s 没有对应参考文献条目" % n, n=n))
    for n in parsed["refs_order"]:
        if n not in used_nums:
            integrity.append(_audit_finding(
                "ref_not_used", "参考文献 [%d] 未被正文或引用块使用" % n, n=n))
    if parsed["no_data"]:
        fmt.append(_audit_finding("no_data_declared", "答案声明库内无资料；无需参考文献属合法形态"))
    elif not parsed["has_ref_block"]:
        fmt.append(_audit_finding("no_ref_block", "缺少 `## 参考文献` 块"))
    if not _AUDIT_SOURCE_NOTE_RE.search(parsed["answer"]):
        fmt.append(_audit_finding("no_source_note", "缺少 source_note 来源说明"))
    if not _AUDIT_STATS_RE.search(parsed["answer"]):
        fmt.append(_audit_finding("no_stats_line", "缺少 stats_line（含检索耗时）"))
    bracket_seen = set()
    for s in parsed["sentences"]:
        if re.search(r"\[\d+\]", s.get("raw") or "") and s["line"] not in bracket_seen:
            bracket_seen.add(s["line"])
            fmt.append(_audit_finding(
                "bracket_citation", "正文使用了 `[n]`，应写上标 (¹²)；`[n]` 只留给引用块与参考文献"))
    for q in parsed["quotes"]:
        cite = q.get("cite") or {}
        if not (cite.get("author") or cite.get("year")):
            fmt.append(_audit_finding("cite_missing", "引用块 [%d] 缺 cite（作者/年份）" % q["n"],
                                      n=q["n"]))

    doc_cache, all_cache = {}, {}
    checks = []
    by_sentence = {}
    mismatch_seen = set()

    def _doc_text(doc_id):
        chunks = _audit_doc_chunks(db, doc_id, doc_cache)
        return "\n".join(c.get("text") or "" for c in chunks)

    for q in parsed["quotes"]:
        n = q["n"]
        res = resolved.get(n)
        target = res.get("doc") if res else None
        target_id = int(target["id"]) if target else None
        chunks = _audit_doc_chunks(db, target_id, doc_cache) if target_id is not None else []
        loc = _audit_locate_quote(q["quote"], chunks) if target_id is not None else {
            "kind": "none", "ratio": 0.0, "best": None, "longest": 0}
        best = loc.get("best") if isinstance(loc.get("best"), dict) else None
        idx = best.get("chunk_index") if best else None
        ratio = float(loc.get("ratio") or 0.0)
        qn = _audit_norm(q["quote"])
        findings = []
        if loc.get("kind") == "exact":
            pass
        elif loc.get("kind") == "edited":
            findings.append(_audit_finding(
                "quote_edited", "该篇内覆盖率 %.3f（不是逐字原句）" % ratio,
                ratio=round(ratio, 3)))
        else:
            findings.append(_audit_finding(
                "quote_unverified", "该篇内无逐字命中（最高覆盖 %.3f）" % ratio,
                ratio=round(ratio, 3)))

        if loc.get("kind") == "none":
            all_texts = _audit_all_texts(db, all_cache)
            all_norm = all_cache["all_norm"]
            other = _audit_other_exact(qn, all_texts, all_norm, target_id)
            if other is not None:
                if target is not None:
                    findings.append(_audit_finding(
                        "misattributed", "本文找不到，但在 doc %s%s 有逐字原句" % (
                            other.get("doc_id"),
                            (" #%s" % other.get("seq")) if other.get("seq") is not None else ""),
                        doc_id=other.get("doc_id"), seq=other.get("seq")))
            elif target is not None:
                target_norm = all_norm.get(target_id) or _audit_norm(_doc_text(target_id))
                graft = _audit_graft(qn, target_norm, all_norm, target_id)
                if graft:
                    findings.append(_audit_finding(
                        "quote_grafted", "18 字符片段来自他篇 doc %s：%s" % (
                            graft.get("doc_id"), graft.get("segment")[:60]),
                        doc_id=graft.get("doc_id")))
                else:
                    splice = _audit_splice(qn, all_norm)
                    if splice:
                        findings.append(_audit_finding(
                            "quote_spliced",
                            "前后两半分别出现（doc %s / doc %s）" % (
                                splice.get("left_docs"), splice.get("right_docs"))))
                    else:
                        findings.append(_audit_finding("quote_absent", "本文与其他文献都没有这条原句"))
            else:
                findings.append(_audit_finding("quote_absent", "库内任何一篇都没有这条原句"))

        cite = q.get("cite") or {}
        if target is not None:
            if cite.get("year") and target.get("year") is not None \
                    and int(cite["year"]) != int(target["year"]):
                findings.append(_audit_finding(
                    "cite_year_mismatch", "引用块写 %s，库内是 %s" % (cite["year"], target["year"])))
            if cite.get("author") and not _audit_author_cite_match(cite["author"], target.get("authors")):
                findings.append(_audit_finding(
                    "cite_author_mismatch", "引用块首作者「%s」与库内不符" % cite["author"]))
            if cite.get("section") and best is not None and best.get("section") is not None:
                cs = _audit_norm(cite["section"]).lstrip("§").strip()
                ss = _audit_norm(best.get("section") or "")
                if cs and ss and cs != ss:
                    findings.append(_audit_finding(
                        "section_drift", "引用块写 §%s，实际命中 §%s" % (cite["section"], best.get("section"))))
            exp = ref_map.get(n)
            actual_seq = best.get("seq") if best else None
            if exp is not None and (n, target_id, actual_seq) not in mismatch_seen:
                exp_id = exp.get("doc_id")
                exp_seq = exp.get("seq")
                bad_id = (exp_id is not None and int(exp_id) != int(target_id))
                bad_seq = (exp_seq is not None and actual_seq is not None
                           and int(exp_seq) != int(actual_seq))
                if bad_id or bad_seq:
                    mismatch_seen.add((n, target_id, actual_seq))
                    integrity.append(_audit_finding(
                        "ref_mismatch", "[%d] 的 evidence 指向 doc %s seq %s，查表落到 doc %s seq %s" % (
                            n, exp.get("doc_id"), exp.get("seq"), target_id, actual_seq),
                        n=n))

        paired = q.get("paired")
        if paired is not None and target is not None and idx is not None:
            sw = _audit_source_window(chunks[idx].get("text") or "", q["quote"])
            source_sent = sw.get("sentence") or ""
            window = sw.get("window") or [source_sent]
            window_text = " ".join(x for x in window if x)
            claim = paired.get("text") or ""
            ans_topics = _audit_topic_terms(claim)
            modal_sents = [x for x in window
                           if _AUDIT_HEDGE_RE.search(x or "")
                           and not _AUDIT_SUMMARY_START_RE.match(x or "")]
            if modal_sents and not _AUDIT_HEDGE_RE.search(claim):
                src_topics = set()
                for x in modal_sents:
                    src_topics |= _audit_topic_terms(x)
                if len(ans_topics & src_topics) >= 2:
                    findings.append(_audit_finding(
                        "inference_leak", "原文含推断措辞；回答句没有对冲词"))
            if _AUDIT_NEG_RE.search(source_sent) and not _AUDIT_NEG_RE.search(claim):
                if len(ans_topics & _audit_topic_terms(source_sent)) >= 2:
                    findings.append(_audit_finding(
                        "polarity_flip", "原文否定/排除，回答写成肯定"))
            src_slots = _audit_slots(window_text)
            ans_slots = _audit_slots(claim)
            dropped = [k for k, v in src_slots.items() if v and not ans_slots.get(k)]
            if len(dropped) >= 2:
                findings.append(_audit_finding(
                    "condition_dropped", "回答缺原文条件槽：%s" % "、".join(
                        {"temperature": "温度", "atmosphere": "气氛",
                         "substrate": "衬底", "method": "方法"}[k] for k in dropped),
                    slots=dropped))
            if _AUDIT_OVERREACH_RE.search(claim) and not _AUDIT_OVERREACH_RE.search(window_text):
                findings.append(_audit_finding(
                    "claim_overreach", "回答用了评价/绝对化措辞，原文窗口没有对应表述"))

        res_out = None
        if res and target is not None:
            res_out = {
                "doc_id": int(target["id"]), "how": res.get("how"),
                "title": target.get("title"), "authors": target.get("authors"),
                "year": target.get("year"), "journal": target.get("journal"),
                "doi": target.get("doi"),
            }
        locate_out = {
            "kind": loc.get("kind"), "ratio": round(ratio, 3),
            "seq": best.get("seq") if best else None,
            "section": best.get("section") if best else None,
            "page": best.get("page") if best else None,
        }
        ctx_out = _audit_context(chunks, idx, depth) if chunks and idx is not None else {
            "depth": depth, "blocks": 0, "chars": 0, "indices": []}
        ck = {"n": n, "quote": q["quote"], "resolved": res_out,
              "locate": locate_out,
              "context": {"depth": ctx_out.get("depth"), "blocks": ctx_out.get("blocks"),
                          "chars": ctx_out.get("chars")},
              "findings": findings}
        if paired is not None:
            ck["claim"] = paired.get("text")
            by_sentence.setdefault(paired.get("order"), ck)
        checks.append(ck)

    uncited = [s.get("text") for s in parsed["sentences"] if not (s.get("refs") or [])][:20]
    unsourced_numbers = []
    for s in parsed["sentences"]:
        claim = s.get("text") or ""
        if not _unit_measures(claim or ""):
            continue
        cited_docs = []
        for n in s.get("refs") or []:
            res = resolved.get(n)
            if res and res.get("doc"):
                did = int(res["doc"]["id"])
                if did not in [int(x.get("id")) for x in cited_docs]:
                    cited_docs.append(res["doc"])
        _audit_all_texts(db, all_cache)
        all_raw = all_cache.get("all_raw") or {}
        if cited_docs:
            doc_texts = [_doc_text(int(d["id"])) for d in cited_docs]
            missing, elsewhere = _audit_number_checks(claim, doc_texts, all_raw)
            bad = list(missing) + list(elsewhere)
            if bad:
                parts = []
                for b in missing:
                    parts.append("%s %s 在本文找不到" % (_fmt_num(b["value"]), b["unit"]))
                for b in elsewhere:
                    parts.append("%s %s 在本文找不到，但出现在 doc %s" % (
                        _fmt_num(b["value"]), b["unit"], b["doc_ids"]))
                fnd = _audit_finding("number_absent", "；".join(parts)[:300])
                ck = by_sentence.get(s.get("order"))
                if ck is not None:
                    ck["findings"].append(fnd)
                else:
                    fmt.append(fnd)
        else:
            missing, _ = _audit_number_checks(claim, [], all_raw)
            if missing:
                vals = ["%s %s" % (_fmt_num(b["value"]), b["unit"]) for b in missing]
                fnd = _audit_finding("unsourced_number", "无编号断言里的数字库内找不到：%s" % "、".join(vals))
                fmt.append(fnd)
                unsourced_numbers.append({"claim": claim, "values": missing})

    # 数字检查可能改写了 checks 的 findings；这里再算 summary。
    all_findings = []
    for c in checks:
        all_findings.extend(c.get("findings") or [])
    all_findings.extend(integrity)
    all_findings.extend(fmt)
    by_code = {}
    for f in all_findings:
        code = f.get("code")
        by_code[code] = by_code.get(code, 0) + 1
    ok = warn = fail = 0
    for c in checks:
        sevs = {f.get("sev") for f in (c.get("findings") or [])}
        if "fail" in sevs:
            fail += 1
        elif "warn" in sevs:
            warn += 1
        else:
            ok += 1
    if any(f.get("sev") == "fail" for f in all_findings):
        verdict = "fail"
    elif any(f.get("sev") == "warn" for f in all_findings):
        verdict = "warn"
    else:
        verdict = "pass"
    summary = {"quotes": len(checks), "ok": ok, "warn": warn, "fail": fail,
               "by_code": by_code, "verdict": verdict}
    out = {"mode": "answer", "depth": depth, "checks": checks,
           "integrity": integrity, "format": fmt,
           "uncited_claims": uncited, "unsourced_numbers": unsourced_numbers,
           "summary": summary, "ms": round((time.time() - t0) * 1000)}
    out["report_md"] = _audit_report_md(out)
    return out

def cmd_verify(req):
    """逐条核对 claim 在库内的支持度 —— P1-A：把"回查原句"变成一次显式调用。

    为什么需要它：本次事故里最危险的一步不是"检索不到"，而是**把作者推断写成实测结论**。
    某篇文献的原文在描述工艺程序时用了推断语气，却被转写成「620 °C 开始析出」这一实测
    结论。生成阶段没有内省能力发现这种滑移，只有写作前把 claim 逐条拿去比对原句才拦得住，
    见 docs/OUTPUT-FORMAT.md「证据层」与 CHANGELOG 1.7.0。

    verdict 四档（顺序即优先级）：
      matched      原句里有该数字+单位，且原句/邻近句都不带推断措辞
      author_claim 命中的原句（或其相邻句）带推断措辞 —— 只是作者表态，不得当实测
      mismatch     语境词在库内，但这个数在库内找不到（或同单位数值对不上）
      not_found    语境与数字都没有
    """
    answer = req.get("answer")
    if answer is not None and not isinstance(answer, str):
        return {"ok": False, "error": "answer 必须是 markdown 字符串"}
    claims = req.get("claims")
    if isinstance(claims, str):
        claims = [claims]
    claims = [c.strip() for c in (claims or []) if isinstance(c, str) and c.strip()]
    if isinstance(answer, str) and answer.strip():
        if claims:
            return {"ok": False, "error": "answer 与 claims 互斥：一次只给一个"}
        depth = str(req.get("depth") or "section").strip().lower()
        if depth not in ("block", "section", "doc"):
            return {"ok": False,
                    "error": "depth 只支持 block / section / doc；收到 %r" % req.get("depth")}
        refs = req.get("refs")
        if refs is not None and not isinstance(refs, dict):
            return {"ok": False, "error": "refs 需要 {n:{doc_id,seq}} 形式的对象"}
        db = connect(resolve_kb_root(req.get("kb_root")))
        try:
            out = _audit_answer(db, answer, depth, refs)
        finally:
            db.close()
        out["ok"] = True
        return out
    claims = claims[:KB_VERIFY_MAX_CLAIMS]
    if not claims:
        return {"ok": False, "error": "claims 或 answer 必填（二选一）"}
    top_k = min(max(int(req.get("top_k") or 3), 1), 5)
    t0 = time.time()
    db = connect(resolve_kb_root(req.get("kb_root")))
    try:
        out = [_verify_one(db, c, top_k) for c in claims]
        db.commit()
    finally:
        db.close()
    return {"ok": True, "claims": out, "ms": round((time.time() - t0) * 1000)}


# ---------------------------------------------------------------- kb-answer（#5 通道 C）

# 需求草案把答案落在 `<kb_root>/answers/`。**不采用**：真实库目录是只读约定
# （`python tests/run.py --only static` 会校验指纹），引擎往库里写文件就破坏了它。
# 默认落到用户数据目录；`KB_ANSWER_DIR` 环境变量或工具参数 answer_dir 可覆盖。
_ANSWER_DIR_DEFAULT = "~/.kb-rag/answers"


def _answer_dir(req):
    """答案目录：顶层 answer_dir → answer 信封里的 answer_dir → KB_ANSWER_DIR → 默认。

    工具层把目录放在 answer 信封里（它是"答案规格"的一部分），命令层也可能直接传；
    两处都认，省得调用方记两个位置。
    """
    req = req or {}
    spec = req.get("answer") if isinstance(req.get("answer"), dict) else {}
    raw = (req.get("answer_dir") or (spec or {}).get("answer_dir")
           or os.environ.get("KB_ANSWER_DIR") or _ANSWER_DIR_DEFAULT)
    return Path(os.path.expanduser(str(raw)))


def _answer_verdict(resp):
    """复用 #6 的判定：no_hit / 弱相关 / 存疑 / 命中（信封的 verdict 取值）。"""
    if resp.get("no_hit") is True:
        return "no_hit"
    v = str(resp.get("verdict") or "")
    if v == "弱相关":
        return "weak"
    if v == "存疑":
        return "doubt"
    return "hit"


def _answer_page(p):
    """检索结果里的 page 是 [起,止]；渲染器只认一个字符串。"""
    if isinstance(p, (list, tuple)):
        vals = [x for x in p if x is not None]
        if not vals:
            return None
        return str(vals[0]) if len(set(vals)) == 1 else "%s–%s" % (vals[0], vals[-1])
    return None if p is None else str(p)


def _answer_evidence(resp, limit=10):
    """检索结果 → 渲染器的 evidence（字段名对齐 `_ans_evidence_html`）。"""
    out = []
    for r in (resp.get("evidence") or resp.get("results") or [])[:limit]:
        if not isinstance(r, dict):
            continue
        out.append({"title": r.get("title") or r.get("file") or "(无标题)",
                    "doi": r.get("doi") or None,
                    "authors": r.get("authors") or None,
                    "year": r.get("year"),
                    "journal": r.get("journal") or None,
                    "doc_type": r.get("doc_type") or None,
                    "publisher": r.get("publisher") or None,
                    "venue": r.get("venue") or _venue_label(r.get("doc_type"), r.get("journal"),
                                                         r.get("publisher")),
                    "section": r.get("section") or None,
                    "page": _answer_page(r.get("page")),
                    "snippet": (r.get("snippet") or "")[:400] or None,
                    "quote": _cap_text(r.get("quote") or "", 600) or None,
                    "context": _cap_text(r.get("context") or "", 900) or None,
                    "flags": r.get("flags") or [],
                    "score": r.get("score"),
                    "zotero_key": r.get("zotero_key") or None,
                    "citations": r.get("citations") or []})
    return out


def _answer_suggest(resp):
    """引文/关联文献 → 渲染器的三列补充建议（列名为空则整列省略）。

    与三层文本渲染的口径一致：① 引文命中库内；② 引文未命中（建议补库）；
    ③ related（同作者/同期刊/主题相似，无引文关系）。
    """
    in_lib, to_fetch = [], []
    for i, ev in enumerate(resp.get("evidence") or [], 1):
        if not isinstance(ev, dict):
            continue
        for c in (ev.get("citations") or []):
            if not isinstance(c, dict):
                continue
            lib = c.get("lib") or {}
            if lib:
                in_lib.append({"title": lib.get("title") or c.get("text") or "",
                               "doi": lib.get("doi"), "refs": [i], "in_lib": True,
                               "why": "被 [%d] 的引文 Ref %s 引用，已在库内" % (i, c.get("n"))})
            else:
                to_fetch.append({"title": (c.get("text") or "")[:120], "refs": [i],
                                 "why": "被 [%d] 的引文 Ref %s 引用，尚不在库内" % (i, c.get("n"))})
    related = []
    for r in (resp.get("related") or []):
        if isinstance(r, dict):
            related.append({"title": r.get("title") or "", "doi": r.get("doi"),
                            "why": r.get("reason") or "同作者 / 同期刊 / 主题相似"})
    return {"in_library": in_lib[:6], "to_fetch": to_fetch[:6], "related": related[:6]}


# 渲染端裁剪（#7 设计原理之二：**不在生成端约束，在渲染端裁剪**）。
# 模型可以随意生成，但到达用户的长度由引擎说了算：每字段 max_chars（模板可覆盖），
# 再按 budget.max_total_chars 整封收口 —— 第一跳的极简卡就靠这条锁死。
_ANSWER_KIND_LIMITS = {"note": 200, "text": 600, "list": 120, "steps": 140,
                       # 表格 / 图表 / 卡片类是**数据**不是句子：按句子的尺度截它们，
                       # 截掉的是最后几行数据（实测：一张 4 行对比表被截到 80 字符，
                       # 剩下两行），不是冗余修辞。所以按"结构"给额度。
                       "table": 2000, "chart": 900, "line": 900, "bars": 900, "rank": 900,
                       "flow": 900, "scalars": 900, "kpi": 900,
                       "cards": 180, "timeline": 120, "dispute": 320, "math": 240,
                       # 图注现在是折叠浮层（悬停才出现），长一点不占版面：原图注常在
                       # 300–500 字符，按 300 截会把半句留在浮层里。
                       "figure": 600, "code": 1200, "key": 140, "qa": 520, "deriv": 320}
# 这些键截了就废了：图（base64）、链接、标识符
_ANSWER_NO_CLIP_KEYS = {"src", "b64", "href", "url", "doi", "zotero_key"}
_ANSWER_MIN_LIMIT = 30


def _answer_clip(value, limit, key=None, hits=None):
    """递归截断字符串。返回 (新值, 截断处数)。"""
    if hits is None:
        hits = [0]
    if isinstance(value, str):
        if key in _ANSWER_NO_CLIP_KEYS or len(value) <= limit:
            return value, hits
        hits[0] += 1
        return value[:max(1, limit - 1)].rstrip() + "…", hits
    if isinstance(value, dict):
        return {k: _answer_clip(v, limit, k, hits)[0] for k, v in value.items()}, hits
    if isinstance(value, list):
        return [_answer_clip(v, limit, key, hits)[0] for v in value], hits
    return value, hits


def _answer_apply_limits(env):
    """按模板 max_chars 截断 fields，再按 budget 整封收口。返回人话警告列表。"""
    tpl = _ans_TEMPLATES.get(env.get("template") or "review") or {}
    limits = {s["id"]: s.get("max_chars") for s in tpl.get("sections", [])}
    kinds = {s["id"]: s.get("kind", "text") for s in tpl.get("sections", [])}
    warns = []
    fields = env.get("fields")
    if not isinstance(fields, dict):
        return warns
    for fid, val in list(fields.items()):
        base = limits.get(fid) or _ANSWER_KIND_LIMITS.get(kinds.get(fid, "text"), 400)
        fields[fid], hits = _answer_clip(val, base)
        if hits[0]:
            warns.append("字段 %s 超长，已按上限 %d 字符截断 %d 处" % (fid, base, hits[0]))
    budget = env.get("budget") or {}
    total_max = budget.get("max_total_chars")
    if isinstance(total_max, int) and total_max > 0:
        # JSON 的结构字符（键名/引号/括号）也是预算的一部分，而且**压不掉**：
        # 比例必须按"内容预算"算，否则每轮只收窄一点点、8 轮还停在上限之上
        # （实测 323 → 305，永远够不着 300）。踩过两次，别再改成按模板上限算。
        overhead = len(json.dumps({k: "" for k in fields}, ensure_ascii=False))
        content_budget = max(_ANSWER_MIN_LIMIT * max(1, len(fields)), total_max - overhead)
        shrunk = 0
        for _ in range(8):
            sizes = {fid: len(json.dumps(val, ensure_ascii=False)) for fid, val in fields.items()}
            if sum(sizes.values()) + overhead <= total_max:
                break
            ratio = max(0.2, float(content_budget) / float(max(1, sum(sizes.values()))))
            for fid, val in list(fields.items()):
                fields[fid], _ = _answer_clip(val, max(_ANSWER_MIN_LIMIT, int(sizes[fid] * ratio)))
            shrunk += 1
        if shrunk:
            warns.append("整封超预算（上限 %d 字符），字段已收窄 %d 轮" % (total_max, shrunk))
    return warns


def _answer_env(resp, spec):
    """检索响应 + 模型填的 fields → 一个 kb-answer 信封。

    分工：**证据只由引擎填**（模型给的 refs 是本次 evidence 的 1 基下标，
    模型自带 evidence 会让编号与内容错位，所以一律以检索结果为准）；
    展示字段（fields/summary/title/template/layout）以模型填的为准。
    """
    spec = dict(spec or {})
    env = {k: v for k, v in spec.items() if k not in ("stage", "answer_dir")}
    if spec.get("stage") == "instant":
        env.setdefault("template", "instant")
        env.setdefault("budget", {"max_total_chars": 300})
        env.setdefault("depth", "quick")
    evs = _answer_evidence(resp)
    env["evidence"] = evs if evs else (env.get("evidence") or [])
    env.setdefault("verdict", _answer_verdict(resp))
    env.setdefault("query", resp.get("query") or "")
    env.setdefault("depth", resp.get("depth"))
    if env.get("hits") is None:
        env["hits"] = resp.get("hits") or (len(evs) or None)
    if env.get("ms") is None:
        env["ms"] = resp.get("ms_total") or resp.get("ms")
    if not env.get("reranker"):
        env["reranker"] = resp.get("reranker")
    if env.get("source_note") is None:
        env["source_note"] = resp.get("source_note")
    if env.get("timing") is None:
        # 耗时拆分（召回 / 精排）：页脚要能写清时间花在哪，而不是只有一个总数。
        env["timing"] = resp.get("timing")
    if not env.get("suggest"):
        sug = _answer_suggest(resp)
        if any(sug.values()):
            env["suggest"] = sug
    env.setdefault("version", 1)
    env["_clip_warnings"] = _answer_apply_limits(env)
    return env


def _answer_card(env):
    """instant/review/... 的**文本层**形态：把填好的字段拼成一张可直接转达的卡片（#7 通道 B）。

    HTML 文件（通道 C）不依赖宿主能力，但"每次都得开文件"不是快路径 —— 这张卡片
    让 agent 一次调用就能把答案原样转达给用户。两侧都能到达，才叫无损降级：所以这里
    要覆盖**所有块类型**。旧实现只认 str 与 {text}，list / cards / table / rank 被整块
    丢掉，对话里只剩两三行，用户只能去开文件。
    """
    tpl = _ans_TEMPLATES.get(env.get("template") or "review") or {}
    fields = env.get("fields") if isinstance(env.get("fields"), dict) else {}
    budget = 2600
    out = []

    def _clip(s, n=300):
        s = str(s if s is not None else "").strip()
        return s if len(s) <= n else s[:n].rstrip() + "…"

    def _unit(u):
        u = str(u or "").strip()
        return (" " + u) if u else ""

    for spec in tpl.get("sections", []):
        sid = spec.get("id") or ""
        v = fields.get(sid)
        if v is None or v == "" or v == [] or v == {}:
            continue
        kind = spec.get("kind") or "text"
        label = spec.get("label") or sid
        body = []
        if isinstance(v, str):
            body = [v]
        elif isinstance(v, dict) and isinstance(v.get("text"), str) and kind in ("note", "text"):
            mark = ""
            if isinstance(v.get("refs"), list) and v["refs"]:
                mark = " [%s]" % ",".join(str(r) for r in v["refs"])
            body = [v["text"] + mark]
        elif isinstance(v, list):
            heads = [it.get("h") or it.get("title") for it in v if isinstance(it, dict)]
            if kind == "cards" or any(heads):
                for it in v:
                    if not isinstance(it, dict):
                        body.append("- " + _clip(it))
                        continue
                    h = it.get("h") or it.get("title") or ""
                    p = it.get("p") or it.get("body") or it.get("text") or ""
                    body.append("- **%s**：%s" % (_clip(h, 40), _clip(p)))
            else:
                for it in v:
                    if isinstance(it, dict):
                        # rank / bars 的条目是 {label, value, unit}，没有 text 字段：
                        # 按"label：value unit"渲染，否则对话卡片里只剩一个空 bullet。
                        if it.get("label") is not None or it.get("value") is not None:
                            body.append("- %s：%s%s" % (
                                _clip(it.get("label"), 40), _clip(it.get("value"), 40),
                                _unit(it.get("unit"))))
                        else:
                            body.append("- " + _clip(it.get("text") or it.get("p") or ""))
                    else:
                        body.append("- " + _clip(it))
        elif isinstance(v, dict):
            if kind == "table" and isinstance(v.get("columns"), list):
                cols = [str(c.get("label") or "") for c in v.get("columns") or []]
                if cols:
                    body.append("| " + " | ".join(cols) + " |")
                    body.append("|" + "---|" * len(cols))
                for row in v.get("rows") or []:
                    body.append("| " + " | ".join(_clip(c, 60) for c in row) + " |")
            elif isinstance(v.get("items"), list):
                for it in v["items"]:
                    if not isinstance(it, dict):
                        body.append("- " + _clip(it))
                        continue
                    body.append("- %s：%s%s" % (_clip(it.get("label"), 40),
                                                _clip(it.get("value"), 40),
                                                _unit(it.get("unit"))))
            elif isinstance(v.get("nodes"), list) or isinstance(v.get("steps"), list):
                nodes = v.get("nodes") if isinstance(v.get("nodes"), list) else v.get("steps")
                labels = []
                for n in nodes:
                    if isinstance(n, dict):
                        labels.append(str(n.get("label") or n.get("name") or n.get("text") or ""))
                    else:
                        labels.append(str(n))
                body.append(" → ".join(x for x in labels if x))
            elif isinstance(v.get("series"), list):
                body.append("（曲线数据见 HTML）")
        body = [b for b in body if str(b).strip()]
        if not body:
            continue
        out.append("**%s**：\n%s" % (label, "\n".join(body)))

    text = "\n\n".join(out)
    if len(text) > budget:
        text = text[:budget].rstrip() + "\n…（已截断，完整内容见 HTML）"
    return text


def _answer_slug(text, limit=40):
    s = re.sub(r'[\\/:*?"<>|\s]+', "-", str(text or "").strip())
    s = re.sub(r"-{2,}", "-", s).strip("-.")
    return (s[:limit].strip("-.") or "answer")


def _answer_index_html(entries):
    """答案目录的历史画廊：用户回来一眼看到最近生成的答案。"""
    cards = []
    for e in entries:
        vk, vl = _ans_VERDICT.get(e.get("verdict") or "hit", ("ok", "命中"))
        when = datetime.fromtimestamp(e["ts"]).strftime("%m-%d %H:%M") if e.get("ts") else ""
        cards.append('<a href="%s"><div class="t">%s</div><div class="d">%s · %s KB<br>'
                     '<span class="badge %s">%s</span> <span class="badge">%s</span>'
                     '<span class="badge">%s</span></div></a>'
                     % (_ans_esc(e.get("file", "")), _ans_esc(e.get("query") or e.get("file", "")),
                        _ans_esc(when), round((e.get("bytes") or 0) / 1024), vk, _ans_esc(vl),
                        _ans_esc(_ans_TEMPLATES.get(e.get("template") or "review",
                                                    {}).get("label", e.get("template") or "")),
                        _ans_esc(_ans_DEPTH.get(e.get("depth"), ""))))
    body = "\n".join([
        '<header class="doc">',
        '<div class="eyebrow">kb-answer v1 · 本地答案归档</div>',
        "<h1>已生成的答案</h1>",
        '<p class="sub">每次带 <code>answer</code> 参数的 kb_rag 调用都会在这里落一份自包含 HTML。'
        '按时间倒序；点开即看，可直接打印或分享。</p>',
        '<div class="metarow"><span class="badge ok">自包含单文件</span>'
        '<span class="badge">共 %d 份</span></div>' % len(entries),
        "</header>",
        '<section id="s1"><h2><span class="num">01</span>最近生成</h2>'
        '<div class="menu">%s</div></section>' % "".join(cards),
        '<footer class="doc">目录：%s</footer>' % _ans_esc(str(_ANSWER_DIR_DEFAULT)),
    ])
    return ("<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"UTF-8\">\n"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            "<title>kb-answer · 已生成的答案</title>\n<style>\n%s\n</style>\n</head>\n<body>\n"
            '<div class="sheet">\n%s\n</div>\n<script>\n%s\n</script>\n</body>\n</html>\n'
            % (_ans_CSS + _ans_CSS_BLOCKS + _ans_CSS_MOTION + _ans_CSS_INTERACT + _ans_CSS_SECTION,
               body, _ans_MOTION_JS + "\n" + _ans_JS_INTERACT))


def _answer_update_index(d, name, env, html):
    idx = d / "index.json"
    entries = []
    if idx.exists():
        try:
            entries = json.loads(idx.read_text(encoding="utf-8"))
        except Exception:                                        # noqa: BLE001
            entries = []
    entries = [e for e in entries if isinstance(e, dict) and e.get("file") != name]
    entries.append({"file": name, "template": env.get("template") or "review",
                    "query": env.get("query") or "", "verdict": env.get("verdict") or "hit",
                    "depth": env.get("depth"), "bytes": len(html.encode("utf-8")),
                    "ts": time.time()})
    entries.sort(key=lambda e: e.get("ts") or 0, reverse=True)
    entries = entries[:200]
    idx.write_text(json.dumps(entries, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "index.html").write_text(_answer_index_html(entries), encoding="utf-8", newline="")


def _answer_finish(env, req, t0=None):
    """校验 → 渲染 → 落盘 → 刷新画廊。渲染是纯函数：同一信封两次渲染字节相同。"""
    problems = list(env.pop("_clip_warnings", []) or [])
    problems += _ans_validate(env) + _ans_validate_content(env)
    # 信封没带 theme 时读工作区配置（`.kb-rag/answer-theme.json` → state.json 的 theme）。
    # 必须在渲染前定下来，两遍渲染才会用同一套颜色。
    if not isinstance(env.get("theme"), dict) or not env.get("theme"):
        env["theme"] = _ans_load_theme(req)
    # 页脚要写"渲染多少毫秒"，只能先空跑一遍量出来，第二遍再写进去。
    # 渲染是纯函数、一次几毫秒；render_ms 属于信封，所以"同一信封字节相同"仍成立。
    # 文件名摘要取**不含 render_ms 的第一遍**，否则同一个问题每跑一次就多一个文件。
    _digest_src = None
    if env.get("render_ms") is None:
        _t_render = time.perf_counter()
        _digest_src = _ans_render(dict(env, render_ms=None))
        env["render_ms"] = max(1, round((time.perf_counter() - _t_render) * 1000))
    html = _ans_render(env)
    problems += _ans_selfcheck(html)
    d = _answer_dir(req)
    d.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256((_digest_src or html).encode("utf-8")).hexdigest()[:8]
    name = "%s_%s-%s.html" % (datetime.now().strftime("%Y-%m-%d"),
                              _answer_slug(env.get("query")), digest)
    path = d / name
    path.write_text(html, encoding="utf-8", newline="")
    _answer_update_index(d, name, env, html)
    out = {"ok": True, "path": str(path), "url": path.as_uri(),
           "bytes": len(html.encode("utf-8")), "dir": str(d),
           "template": env.get("template") or "review",
           "layout": env.get("layout") or "card", "warnings": problems,
           "card": _answer_card(env)}
    if t0 is not None:
        out["ms"] = round((time.time() - t0) * 1000)
    return out


def cmd_answer(req):
    """只渲染：不查库，把调用方给的信封（含 evidence）渲染成 HTML。

    与 kb_rag 的 answer 参数共用同一条路径；给"换个模板重渲"这类用法留的口子。
    """
    t0 = time.time()
    spec = req.get("answer") or req
    resp = {"evidence": req.get("evidence") or [], "results": req.get("results") or [],
            "source_note": req.get("source_note"),
            "verdict": req.get("verdict"), "no_hit": req.get("no_hit"),
            "depth": req.get("depth"), "hits": req.get("hits"),
            "ms_total": req.get("ms"), "query": req.get("query") or spec.get("query"),
            "related": req.get("related") or []}
    return _answer_finish(_answer_env(resp, spec), req, t0)


# ---------------------------------------------------------------- stats


def _rev_of(token):
    """从 indexed_with（形如 '3.2.0/rev5'）里取 rev；无标记的老行返回 0。"""
    m = re.search(r"/rev(\d+)", token or "")
    return int(m.group(1)) if m else 0


def _stale_kind(stale_revs):
    """陈旧数据该给哪种升级建议：
    'none' 无陈旧；'chunk' 需要全量重灌（区间 (旧 rev, 当前 rev] 里有一个改动分块的 rev）；
    'meta'  只刷元数据即可。区间为空（同 rev）不会进到这里。"""
    if not stale_revs:
        return "none"
    for rev in stale_revs:
        if rev == 0:
            return "chunk"        # 没有标记的老行：无从判断，按最保守的重灌处理
        if any(r in CHUNK_AFFECTING_REVS for r in range(rev + 1, PARSER_REV + 1)):
            return "chunk"
    return "meta"


def _hf_cache_root():
    """HF 缓存根目录：显式 env > config.hf_hub_cache > <data_root>/models/huggingface/hub > 旧默认。"""
    cache = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if cache:
        return Path(os.path.expanduser(str(cache)))
    home = os.environ.get("HF_HOME")
    if home:
        return Path(os.path.expanduser(str(home))) / "hub"
    cfg, _exists, _err = _load_root_config()
    cfg_path = _root_config_path()
    explicit = _root_path_value(cfg.get("hf_hub_cache"), cfg_path.parent) if cfg else ""
    if explicit:
        return Path(explicit)
    data_root = _root_path_value(cfg.get("data_root"), cfg_path.parent) if cfg else ""
    if data_root:
        return Path(data_root) / "models" / "huggingface" / "hub"
    try:
        import huggingface_hub.constants as _hfc
        return Path(_hfc.HF_HUB_CACHE)
    except Exception:
        return Path.home() / ".cache" / "huggingface" / "hub"


def _model_cache_state(name):
    """不加载模型，检查模型是否完整落盘；用于 kb_stats 和排障。

    修复 B19：
      - 本地模型目录（绝对/相对路径）直接检查 config/modules + 权重；
      - HF_HOME 分支尊重 HF_HUB_CACHE；
      - 只有 config.json、没有权重文件的半截下载不再报 installed=true。
    """
    raw = str(name or "")
    local = Path(os.path.expanduser(raw))
    patterns = ("*.safetensors", "*.bin", "*.onnx", "*.pt", "*.pth", "*.ckpt")

    def _nonempty(p):
        try:
            return p.is_file() and p.stat().st_size > 0
        except OSError:
            return False

    def _has_weights(d):
        return any(_nonempty(p) for pat in patterns for p in d.glob(pat))

    if local.is_dir():
        has_cfg = _nonempty(local / "config.json") or _nonempty(local / "modules.json")
        has_w = _has_weights(local)
        return {"name": raw, "installed": bool(has_cfg and has_w),
                "partial": bool(has_cfg and not has_w),
                "cache_dir": str(local), "source": "local"}

    repo = "models--" + raw.replace("/", "--")
    root = _hf_cache_root() / repo
    snaps = sorted((root / "snapshots").glob("*")) if (root / "snapshots").is_dir() else []
    complete = [s for s in snaps
                if (_nonempty(s / "config.json") or _nonempty(s / "modules.json"))
                and _has_weights(s)]
    partial = [s for s in snaps
               if (_nonempty(s / "config.json") or _nonempty(s / "modules.json"))
               and not _has_weights(s)]
    return {"name": raw, "installed": bool(complete), "partial": bool(partial and not complete),
            "cache_dir": str(root), "snapshots": len(snaps), "source": "hf"}



def cmd_stats(req):
    t0 = time.time()
    db = connect(resolve_kb_root(req.get("kb_root")))
    try:
        docs_n = db.execute("SELECT COUNT(*) AS n FROM docs").fetchone()["n"]
        chunks_n = db.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
        chars_n = db.execute(
            "SELECT COALESCE(SUM(LENGTH(text)),0) AS n FROM chunks").fetchone()["n"]
        vecs_n = db.execute("SELECT COUNT(*) AS n FROM vecs").fetchone()["n"]
        orphan_chunks = db.execute(
            "SELECT COUNT(*) AS n FROM chunks WHERE doc_id NOT IN (SELECT id FROM docs)"
        ).fetchone()["n"]
        missing_vecs = db.execute(
            "SELECT COUNT(*) AS n FROM chunks c LEFT JOIN vecs v ON v.chunk_id = c.id "
            "WHERE v.chunk_id IS NULL AND c.weight > 0").fetchone()["n"]
        # 整篇不可检索：一篇文档一个 weight>0 的分块都没有 → 它在检索里等于不存在。
        # 这类问题以前**完全不可见**（用户既搜不到、也没有任何提示），现在进 health。
        blind_sql = ("SELECT d.path FROM docs d WHERE NOT EXISTS "
                     "(SELECT 1 FROM chunks c WHERE c.doc_id = d.id AND c.weight > 0)")
        blind_docs = db.execute(
            "SELECT COUNT(*) AS n FROM docs d WHERE NOT EXISTS "
            "(SELECT 1 FROM chunks c WHERE c.doc_id = d.id AND c.weight > 0)").fetchone()["n"]
        blind_sample = [Path(r["path"]).name for r in
                        db.execute(blind_sql + " ORDER BY d.id LIMIT 5").fetchall()]
        # 记录路径已不存在的文档：这类文档 rebuild **修不了**（源文件都没了），只能找回文件后
        # 按新路径重新入库。实测（2026-12-07）：kb_stats 对两篇“整篇被当成参考文献列表”的文档
        # 建议了 rebuild=true 全量重灌 —— 而它们的 PDF 已搬出原目录，全库重建同样无能为力。
        missing_rows = []
        for r in db.execute("SELECT id, path FROM docs ORDER BY id").fetchall():
            p = str(r["path"] or "")
            if not p or not os.path.exists(p):
                missing_rows.append({"id": r["id"], "file": Path(p).name if p else ""})
        blind_paths = {str(r["path"]) for r in db.execute(blind_sql).fetchall()}
        blind_missing = sum(1 for m in missing_rows if m["id"] and m["file"] and
                            any(str(m["file"]) == Path(p).name for p in blind_paths))
        rows = db.execute(
            "SELECT id,path,title,authors,year,kind,chunk_count,indexed_at "
            "FROM docs ORDER BY indexed_at DESC LIMIT 20").fetchall()
        cache_rows = db.execute("SELECT COUNT(*) AS n FROM cache").fetchone()["n"]
        # 插图索引：多少张、覆盖多少篇（0 表示还没跑过 figures —— 那时检索结果不会挂图）
        try:
            fig_rows = db.execute("SELECT COUNT(*) AS n FROM figures").fetchone()["n"]
            fig_docs = db.execute(
                "SELECT COUNT(DISTINCT doc_id) AS n FROM figures").fetchone()["n"]
        except sqlite3.Error:
            fig_rows = fig_docs = 0
        fig_dir = str((_fig_kb_root(db) / "figures"))
        # 陈旧数据：入库时用的解析器版本（rev）与当前不一致。取 '/rev' 之后的部分做**精确**
        # 比较，避免 'rev2' 前缀误匹配 'rev20'；NULL / 无标记的老行都算陈旧。
        stale_sql = ("WHERE COALESCE(substr(indexed_with, instr(indexed_with, '/rev') + 4), '') <> ?")
        stale_docs = db.execute(
            "SELECT COUNT(*) AS n FROM docs " + stale_sql, (str(PARSER_REV),)).fetchone()["n"]
        stale_revs = {_rev_of(r["indexed_with"]) for r in
                      db.execute("SELECT indexed_with FROM docs " + stale_sql,
                                 (str(PARSER_REV),)).fetchall()}
        stale_sample = [Path(r["path"]).name for r in db.execute(
            "SELECT path FROM docs " + stale_sql + " ORDER BY id LIMIT 5",
            (str(PARSER_REV),)).fetchall()]
    finally:
        db.close()
    health = {"orphan_chunks": orphan_chunks, "missing_vecs": missing_vecs,
              "docs_without_retrievable_chunks": blind_docs, "blind_sample": blind_sample,
              # 其中源文件已不在记录路径的篇数：这个数字 > 0 时，"rebuild 全量重灌"就是个假建议
              "blind_docs_missing": blind_missing,
              "ok": orphan_chunks == 0 and missing_vecs == 0 and blind_docs == 0}
    migration = dict(_LAST_CONNECT)
    migration.pop("logged", None)
    return {
        "ok": True,
        "db": str((Path(resolve_kb_root(req.get("kb_root"))) / "kb.sqlite").resolve()),
        # 宿主把 kb_root 透传下来后，这里再回显一次**绝对**路径：多会话/多工作区时，
        # “刚才入库到底写进哪个库”从返回里就能看到，不用猜（实测踩过：两个 .kb 各自 6 篇 / 483 篇）。
        "kb_root": str(Path(resolve_kb_root(req.get("kb_root"))).resolve()),
        "schema_version": SCHEMA_VERSION,
        # 记录路径已不存在：抽不了图、rebuild 也修不了（源文件不在）。宿主渲染层据此给正确建议。
        "missing_files": len(missing_rows),
        "missing_sample": [m["file"] for m in missing_rows[:5]],
        "parser_rev": PARSER_REV,
        "indexed_with": PARSER_TOKEN,
        # >0 表示库里有文档是用旧解析器入库的：增量入库不会自愈。
        # stale_kind 决定给用户哪个建议：'chunk' = 必须全量重灌（分块/向量会变），
        # 'meta' = 秒级刷元数据即可。给"无效的选项"比不给更糟，所以这里要分清楚。
        "stale_docs": stale_docs,
        "stale_sample": stale_sample,
        "stale_kind": _stale_kind(stale_revs),
        "chunk_affecting_revs": sorted(CHUNK_AFFECTING_REVS),
        "migration": migration,
        "health": health,
        # 向量链路状态：只反映本进程已有的加载结果，不主动加载模型（kb_stats 要便宜）。
        # missing_vecs / embedding_error 一起给出"检索为什么退化成纯关键词"的直接证据（issue #2）。
        "embedding": _EMBED_NAME if _EMBEDDER is not None else None,
        # 精排模型名此前只在检索响应与 reload 响应里出现，kb_stats 看不到 —— 排障时得先跑一次检索
        "reranker": _RERANK_NAME if _RERANKER is not None else None,
        "embedding_error": _EMBED_ERR,
        "vectors_missing": missing_vecs,
        "retry_secs": MODEL_RETRY_SECS,
        "device": device_report(),
        "models": {
            "embed": _model_cache_state(os.environ.get("KB_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")),
            "rerank": _model_cache_state(os.environ.get("KB_RERANK_MODEL", "BAAI/bge-reranker-base")),
        },
        # 查询缓存状态（1.7.0）：默认档=进程内 LRU（不落盘）。hit/miss 是**本进程**计数，
        # 用来回答"为什么这次没变快"——多数情况是换了 query/档位，key 不同。
        "query_cache": {
            "default": "memory",
            "modes": ["memory", "disk", "off"],
            "entries": len(_MEM_CACHE), "max": KB_MEM_CACHE_MAX,
            "hit": _MEM_CACHE_STAT["hit"], "miss": _MEM_CACHE_STAT["miss"],
            "put": _MEM_CACHE_STAT["put"], "evict": _MEM_CACHE_STAT["evict"],
            "disk_rows": int(cache_rows),
        },
        "docs": docs_n,
        "chunks": chunks_n,
        "vectors": vecs_n,
        "chars": chars_n,
        # 真实插图（对话贴图）：files 是已落盘张数，docs 是覆盖篇数。
        # 只统计索引与磁盘，不触发抽取；补图用 kb_figures({all:true}) 或入库。
        "figures": {
            "files": fig_rows, "docs": fig_docs, "dir": fig_dir,
        },
        "recent": [{
            "doc_id": r["id"], "file": Path(r["path"]).name, "path": r["path"], "title": r["title"],
            "authors": r["authors"], "year": r["year"], "kind": r["kind"],
            "chunks": r["chunk_count"], "indexed_at": r["indexed_at"],
        } for r in rows],
        "ms": round((time.time() - t0) * 1000),
    }


def cmd_reload(req):
    """清掉模型加载失败的缓存并立刻重试（无需杀掉守护进程，issue #2）。

    drop_models=true 连已加载的模型一起释放（下次使用时重新加载）；rerank=true 顺带探测
    精排模型（默认只探测嵌入模型：精排模型可能触发 GB 级下载，不该被一次 reload 带出来）。"""
    global _EMBEDDER, _EMBED_ERR, _EMBED_ERR_AT, _EMBED_NAME
    global _RERANKER, _RERANK_ERR, _RERANK_ERR_AT, _RERANK_NAME
    global _CUDA, _GPU_OK, _GPU_WHY, _PROBE, _VRAM_GB
    # 设备判定一并重置：用户可能刚装上 CUDA 版 torch 或修好驱动，reload 就该能重新尝试 GPU。
    # 否则"GPU 不可用"是粘性的，修好了也得重启 DSH —— 与 issue #2 的模型失败永久缓存同一类体验问题。
    # （模型若已在 CPU 上，要靠 drop_models=true 才会重新加载到 GPU；device_report 会如实显示。）
    _CUDA = None
    _GPU_OK = None
    _GPU_WHY = None
    _PROBE = None
    _VRAM_GB = None
    _BATCH_EFFECTIVE.clear()
    _DEVICE_NOTE.clear()
    if req.get("drop_models"):
        _EMBEDDER = None
        _EMBED_NAME = None
        _RERANKER = None
        _RERANK_NAME = None
    _EMBED_ERR = None
    _EMBED_ERR_AT = 0.0
    _RERANK_ERR = None
    _RERANK_ERR_AT = 0.0
    emb = get_embedder()
    rr = get_reranker() if req.get("rerank") else _RERANKER
    return {
        "ok": True,
        "embedding": _EMBED_NAME if emb is not None else None,
        "embedding_error": None if emb is not None else (_EMBED_ERR or "embedding model unavailable"),
        "reranker": _RERANK_NAME if rr is not None else None,
        "reranker_error": None if rr is not None else _RERANK_ERR,
        # reload 之后设备落在哪、探测结果如何 —— 用户修环境后第一眼要看的就是这个
        "device": device_report(),
        "retry_secs": MODEL_RETRY_SECS,
    }


# ---------------------------------------------------------------- zotero

def _find_zotero_db(explicit):
    import glob
    if explicit:
        p = Path(os.path.expanduser(str(explicit)))
        return str(p) if p.is_file() else None
    for c in [os.path.expanduser("~/Zotero/zotero.sqlite"),
              os.path.expanduser("~/Documents/Zotero/zotero.sqlite")]:
        if os.path.isfile(c):
            return c
    for p in glob.glob(os.path.expandvars(r"%APPDATA%\Zotero\Zotero\Profiles\*\zotero\zotero.sqlite")):
        return p
    return None


def _zotero_entries(zdb):
    """[(absolute_path, meta_dict, parent_type), ...] for every stored PDF attachment."""
    conn = sqlite3.connect(f"file:{zdb}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    data_dir = str(Path(zdb).parent)
    rows = conn.execute("""
        SELECT ia.itemID, ia.parentItemID, ia.path, ia.linkMode, i.key AS itemKey,
               it.typeName AS parentType
        FROM itemAttachments ia
        JOIN items i ON i.itemID = ia.itemID
        LEFT JOIN deletedItems d ON d.itemID = ia.itemID
        LEFT JOIN items pi ON pi.itemID = ia.parentItemID
        LEFT JOIN itemTypes it ON it.itemTypeID = pi.itemTypeID
        WHERE d.itemID IS NULL AND ia.contentType = 'application/pdf'
    """).fetchall()
    entries = []
    for r in rows:
        path = r["path"] or ""
        if path.startswith("storage:"):  # stored file: storage/<itemKey>/<name>
            fname = path[len("storage:"):]
            full = os.path.join(data_dir, "storage", r["itemKey"], fname)
        elif path.startswith("attachments:") or os.path.isabs(path):  # linked file
            full = path[len("attachments:"):] if path.startswith("attachments:") else path
            if not os.path.isabs(full):
                full = os.path.join(data_dir, full)
        else:
            continue  # imported URL / web snapshot: no local file
        meta = _zotero_meta(conn, r["parentItemID"])
        meta["_zotero_key"] = r["itemKey"]
        # 条目类型（book / bookSection…）→ doc_type：书没有刊名，渲染时「期刊」槽位改成出版社
        if meta is not None:
            dt = _zotero_doctype(r["parentType"])
            if dt:
                meta["doc_type"] = dt
        entries.append((full, meta, r["parentType"]))
    conn.close()
    return entries


def _zotero_doc_counts(zdb):
    """文献条目里「有 PDF / 没有 PDF」各有几条 —— 报告要能说清跳过了多少条没 PDF 的条目。

    为什么单独数：Zotero 的 items 表里混着大量 annotation（PDF 高亮注释）与笔记，它们不是
    文献。按「顶层条目数」笼统报一个数会把注释也算成文献（本机实测 1331 → 剔掉 800 条注释
    后只有 531 篇真文献），用户会以为迁移漏了几百篇。这里只数真正的文献类条目。
    """
    conn = sqlite3.connect(f"file:{zdb}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        docs = {r["itemID"] for r in conn.execute("""
            SELECT i.itemID
            FROM items i JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
            LEFT JOIN itemAttachments ia ON ia.itemID = i.itemID
            LEFT JOIN itemNotes n ON n.itemID = i.itemID
            LEFT JOIN deletedItems d ON d.itemID = i.itemID
            WHERE ia.itemID IS NULL AND n.itemID IS NULL AND d.itemID IS NULL
              AND it.typeName NOT IN ('annotation', 'attachment', 'note')
        """)}
        pdf_parents = {r["parentItemID"] for r in conn.execute("""
            SELECT ia.parentItemID FROM itemAttachments ia
            LEFT JOIN deletedItems d ON d.itemID = ia.itemID
            WHERE d.itemID IS NULL AND ia.contentType = 'application/pdf'
              AND ia.parentItemID IS NOT NULL
        """)}
    finally:
        conn.close()
    return {"docs": len(docs), "with_pdf": len(docs & pdf_parents),
            "no_pdf": len(docs - pdf_parents)}


def _zotero_meta(conn, parent_id):
    if parent_id is None:
        return {}
    fields = {}
    for row in conn.execute("""
            SELECT f.fieldName AS name, idv.value AS value
            FROM itemData id JOIN fields f ON f.fieldID = id.fieldID
            JOIN itemDataValues idv ON idv.valueID = id.valueID
            WHERE id.itemID = ?""", (parent_id,)):
        fields[row["name"]] = row["value"]
    creators = []
    for row in conn.execute("""
            SELECT c.lastName AS ln, c.firstName AS fn, ct.creatorType AS role
            FROM itemCreators ic JOIN creators c ON c.creatorID = ic.creatorID
            JOIN creatorTypes ct ON ct.creatorTypeID = ic.creatorTypeID
            WHERE ic.itemID = ? ORDER BY ic.orderIndex""", (parent_id,)):
        if (row["role"] or "").lower() == "author":
            creators.append(f"{row['fn'] or ''} {row['ln'] or ''}".strip())
    date = fields.get("date") or ""
    m = re.search(r"(19|20)\d{2}", date)
    return {
        "title": fields.get("title"),
        "authors": "; ".join(c for c in creators if c) or None,
        "year": int(m.group(0)) if m else None,
        "journal": fields.get("publicationTitle") or fields.get("journalAbbreviation"),
        "doi": fields.get("DOI"),
        # 书：Zotero 有独立的出版社字段（书没有 publicationTitle）
        "publisher": fields.get("publisher") or None,
    }


def cmd_zotero(req):
    _REL_CENTROID.clear()
    """Migrate Zotero library entries with PDF attachments into the KB."""
    t0 = time.time()
    kb_root = resolve_kb_root(req.get("kb_root"))
    zdb = _find_zotero_db(req.get("zotero_db"))
    if not zdb:
        return {"ok": False,
                "error": "未找到 zotero.sqlite（默认位置 ~/Zotero、~/Documents/Zotero、%APPDATA% 配置文件均未命中）。请用 zotero_db 参数显式指定路径。"}
    limit = req.get("limit")
    force = bool(req.get("force"))
    dry_run = bool(req.get("dry_run"))
    try:
        entries = _zotero_entries(zdb)
    except Exception as e:
        return {"ok": False, "error": f"读取 Zotero 数据库失败: {type(e).__name__}: {e}"[:300]}
    if limit:
        entries = entries[: int(limit)]
    # 库里有多少「没有 PDF」的文献条目：这是用户最常问的一句（"是不是漏了一批"），
    # 迁移报告必须能回答——没有 PDF 的条目压根不进候选，不是漏。
    try:
        lib = _zotero_doc_counts(zdb)
    except Exception:
        lib = None
    db = connect(kb_root)
    files = []
    totals = {"added": 0, "updated": 0, "skipped": 0, "errors": 0, "missing": 0,
              "duplicates": 0, "chunks": 0, "vectors": 0,
              "rejected": 0,          # 入库垃圾闸门拒掉的（空壳/错误页，见 KB_JUNK_GATE）
              "deferred": 0}          # 总预算停下、没来得及迁移的条数
    processed = 0
    progress_path = req.get("progress_path")   # 异步任务专用：与 cmd_ingest 同语义
    live_path = req.get("live_progress_path")  # 宿主实时进度（1.8.1）：与 cmd_ingest 同语义
    total_entries = len(entries)               # 卡片画百分比的分母（旧进度体里没有）
    current_name = [""]
    budget = _BatchBudget(_batch_budget_s(req))  # 无人值守总预算（0 = 不限），口径同 cmd_ingest

    def _prog(final=False):
        if not progress_path and not live_path:
            return
        body = {"status": "done" if final else "running", "processed": processed,
                "total": total_entries, "current": current_name[0],
                "errors": totals["errors"], "chunks": totals["chunks"],
                "deferred": totals["deferred"],
                "stopped_reason": "budget" if budget.stopped_elapsed is not None else None,
                "elapsed_ms": int((time.time() - t0) * 1000)}
        # 原子写：临时文件 + rename，避免轮询方读到半截 JSON
        if progress_path:
            _atomic_write_json(progress_path, body)
        if live_path:
            _atomic_write_json(live_path, body)

    try:
        for full, meta, ptype in entries:
            current_name[0] = Path(full).name
            # 预算用尽：本条与后面的条目一律跳过并记录（不 stat、不解析、不嵌入）。
            # 已经在库里的条目早就逐条 commit 过了，所以停下来不会丢已做的工作。
            if budget.expired():
                files.append(_defer_entry({"path": full, "type": ptype}, budget))
                totals["deferred"] += 1
                totals["skipped"] += 1
                processed += 1
                _prog()
                continue
            if not os.path.isfile(full):
                totals["missing"] += 1
                files.append({"path": full, "status": "missing", "type": ptype, "ms": 0})
                processed += 1
                _prog()
                continue
            if dry_run:
                files.append({"path": full, "status": "candidate", "type": ptype,
                              "title": meta.get("title"), "year": meta.get("year")})
                processed += 1
                _prog()
                continue
            _ingest_file(db, Path(full), force, files, totals, meta)
            processed += 1
            # 与 cmd_ingest 对齐的逐文件 commit：整批单事务有两个后果——
            # ① 任务被杀（宿主强杀/断电）时把已入库文件全部回滚；
            # ② 写锁窗口覆盖整批，异步入库期间同库所有写命令都要等满 busy timeout。
            db.commit()
            _prog()
        _prog(final=True)
        if (totals["added"] or totals["updated"]
                or totals.get("vectors", 0) > 0):
            db.execute("DELETE FROM cache")
        db.commit()
    finally:
        db.close()
    _invalidate_caches("zotero added=%d updated=%d vectors=%d"
                       % (totals["added"], totals["updated"], totals.get("vectors", 0)))
    return {"ok": True, "zotero_db": zdb, "candidates": len(entries),
            # 文献条目库底：docs=真文献条目数（不含 annotation/笔记），no_pdf=其中没有 PDF 的
            "library": lib,
            # 入库垃圾闸门拒掉的条数与明细（空壳 PDF / 错误页 / 拦截页）
            "rejected": totals.get("rejected", 0),
            "rejected_files": [f for f in files if f.get("status") == "rejected"][:20],
            # dry_run 语义是"预览全部候选"，不截断；真实迁移才只回最近 20 条压缩 JSON
            "dry_run": dry_run,
            "files": files if dry_run else files[-20:],
            "files_total": len(files),
            "totals": totals,
            # 无人值守三件套（与 cmd_ingest 同口径）：预算多少、停在哪、逐条记录
            "stopped_reason": "budget" if budget.stopped_elapsed is not None else None,
            "budget_s": budget.seconds,
            "budget_elapsed_s": budget.stopped_elapsed,
            "deferred": totals["deferred"],
            "deferred_files": [f for f in files if f.get("reason") == "budget"][:20],
            "ms": round((time.time() - t0) * 1000)}


# ---------------------------------------------------------------- dedup


def _zotero_doctype(item_type):
    """Zotero 条目类型 → doc_type：book → book；bookSection → book_chapter；其余留空（交给离线判据）。"""
    t = str(item_type or "").lower()
    if t == "book":
        return "book"
    if t in ("booksection", "book_section"):
        return "book_chapter"
    return None


def _crossref_doctype(cr_type):
    """Crossref `type` → doc_type。书类返回 book/book_chapter，期刊论文类返回 article，其余 None。"""
    t = str(cr_type or "").strip().lower()
    if not t:
        return None
    if t in ("book", "monograph", "edited-book", "reference-book", "standard", "report"):
        return "book"
    if t in ("book-chapter", "book-section", "book-part", "book-track", "reference-entry"):
        return "book_chapter"
    if t in ("journal-article", "proceedings-article", "posted-content", "article", "dataset"):
        return "article"
    return None


def _crossref_meta(msg):
    """Crossref `/works/<DOI>` 的 `message` → {journal, title, authors, year, publisher, doc_type}。

    只做字段映射，不做取舍：“只填空字段”的口径在 cmd_meta_fix 里（依据是库里现值）。
    期刊优先 container-title（全名、无歧义），退到 short-container-title；过 `_journal_sane` 闸门。
    书/章节没有刊名：`journal` 留 None，改给 `publisher` + `doc_type` —— 否则书的书名会被当成刊名
    写进 journal 槽（章节的 container-title 就是书名）。
    """
    msg = msg or {}

    def _first(seq):
        return str(seq[0]).strip() if isinstance(seq, (list, tuple)) and seq else ""

    doc_type = _crossref_doctype(msg.get("type"))
    journal = None
    if doc_type not in ("book", "book_chapter"):
        journal = _journal_sane(_first(msg.get("container-title"))
                                or _first(msg.get("short-container-title")))
    authors = "; ".join(("%s %s" % ((a or {}).get("given", ""), (a or {}).get("family", ""))).strip()
                        for a in (msg.get("author") or []) if isinstance(a, dict)).strip("; ")
    year = None
    for key in ("issued", "published-print", "published-online", "published"):
        parts = ((msg.get(key) or {}).get("date-parts") or [[None]])[0]
        if parts and parts[0]:
            try:
                year = int(parts[0])
            except (TypeError, ValueError):
                year = None
            if year:
                break
    publisher = str(msg.get("publisher") or "").strip()
    return {"journal": journal or None, "title": _first(msg.get("title")) or None,
            "authors": authors or None, "year": year,
            "publisher": publisher or None, "doc_type": doc_type}


def cmd_classify(req):
    """按库里**已有的分块文本**给老文档补 doc_type / publisher（书 vs 期刊论文），并补空的 journal / year。

    req: {kb_root?:str, docs?:[id…], like?:str, dry_run?:bool, force?:bool}

    为什么有这个命令：书与论文共用一套字段，书没有刊名 → 渲染成「期刊未记录」，看起来像
    「元数据全丢」（用户实测截图：两本书）。而「重跑 metadata_only」要求**原 PDF 还在**；
    实测用户书库里那两本书的 PDF 已搬走，但版权页文字还在 chunks 里（©/ISBN/出版社）——
    本命令完全离线、不读原文件，专治这种老库。

    口径：
      · 默认只处理 doc_type 为空的文档；只填空字段（force=true 才覆盖已有 doc_type）；
      · 判据保守：Z-Library 文件名 / 版权页 ISBN / 「页跨度 ≥120 且既无刊名也无 DOI」；
      · 出版社：品牌名白名单（Springer / Wiley-VCH / 机械工业出版社…）→ 版权行；
      · 年份：只补 NULL 的，取自版权页 © YYYY（书的年份只在那里）；
      · 改完清响应缓存 —— venue/publisher 会直接体现在检索结果里。
    """
    t0 = time.time()
    root = resolve_kb_root(req.get("kb_root"))
    db = connect(root)
    ids = {int(i) for i in (req.get("docs") or []) if str(i).strip().isdigit()}
    like = str(req.get("like") or "").strip().lower()
    dry_run = bool(req.get("dry_run"))
    force = bool(req.get("force"))
    rows = db.execute("SELECT id,path,title,year,journal,doi,doc_type,publisher FROM docs "
                      "ORDER BY id").fetchall()
    records, skipped = [], []
    for r in rows:
        name = Path(r["path"]).name
        if ids and r["id"] not in ids:
            continue
        if like and like not in (str(r["path"]) + " " + str(r["title"])).lower():
            continue
        if r["doc_type"] and not force:
            continue
        probe_rows = db.execute("SELECT text, page_start, page_end FROM chunks WHERE doc_id=? "
                                "ORDER BY seq LIMIT 4", (r["id"],)).fetchall()
        if not probe_rows:
            skipped.append({"doc": r["id"], "file": name, "reason": "no_chunks"})
            continue
        probe = "\n".join(str(x["text"] or "") for x in probe_rows)[:12000]
        pages = [x["page_end"] for x in probe_rows if x["page_end"] is not None]
        firsts = [x["page_start"] for x in probe_rows if x["page_start"] is not None]
        span = (max(pages) - min(firsts) + 1) if pages and firsts else 0
        # 全书跨度（不只前四块）：metadata_only 用不上时，页码跨度是书的强信号
        try:
            total = db.execute("SELECT MAX(page_end) AS e, MIN(page_start) AS s FROM chunks "
                               "WHERE doc_id=?", (r["id"],)).fetchone()
            if total and total["e"] is not None and total["s"] is not None:
                span = max(span, int(total["e"]) - int(total["s"]) + 1)
        except sqlite3.Error:
            pass
        dt, pub = _book_meta(r["path"], probe, None, page_span=span,
                             journal=r["journal"], doi=r["doi"])
        changes = {}
        if dt and (force or not str(r["doc_type"] or "").strip()):
            changes["doc_type"] = dt
        if pub and not str(r["publisher"] or "").strip():
            changes["publisher"] = pub
        if dt not in ("book", "book_chapter"):
            if not str(r["journal"] or "").strip():
                jr = _journal_from_meta(None) or _journal_from_text(probe)
                if jr:
                    changes["journal"] = jr
            if not r["year"]:
                yr = _year_from_copyright(probe)
                if yr:
                    changes["year"] = yr
        elif not r["year"]:                       # 书：年份在版权页
            yr = _year_from_copyright(probe)
            if yr:
                changes["year"] = yr
        if not changes:
            skipped.append({"doc": r["id"], "file": name, "reason": "nothing_to_fill"})
            continue
        if not dry_run:
            db.execute("UPDATE docs SET %s WHERE id=?" % ", ".join("%s=?" % k for k in changes),
                       tuple(changes.values()) + (r["id"],))
            db.commit()
        records.append({"doc": r["id"], "file": name, "span": span, "doc_type": dt,
                        "publisher": changes.get("publisher") or pub,
                        "changed": sorted(changes)})
    if records and not dry_run:
        try:
            db.execute("DELETE FROM cache")
            db.commit()
        except Exception:                                        # noqa: BLE001
            pass
    return {"ok": True, "kb_root": str(root), "updated": len(records), "scanned": len(rows),
            "dry_run": dry_run, "force": force, "records": records,
            "skipped": skipped[:50], "skipped_n": len(skipped),
            "ms": int((time.time() - t0) * 1000)}


def cmd_meta_fix(req):
    """Crossref 权威元数据回填：把 journal（以及空着的 authors / year / title）补齐。

    req: {kb_root?:str, dois?:[…], like?:str, docs?:[id…], only_missing?:bool,
          timeout_s?:float, dry_run?:bool}

    口径（与 ingest 的 keep() 同源）：
      · **只填空字段**，已非空的一律不动 —— Zotero 迁进来的权威值不能被 Crossref 覆盖；
      · 只能按 DOI 查（按标题模糊匹配会张冠李戴），无 DOI 的文档跳过并记原因；
      · 离线（KB_WEB_OFFLINE/KB_RAG_OFFLINE）或单条请求失败**不报错**：记 skipped 继续，
        离线机器跑这个命令不该炸；
      · 默认只处理 journal 为空的条目（已有期刊说明元数据够用，别多打网络）；
        显式点名 dois / docs 时按「重刷」处理（only_missing=false）。
    """
    import urllib.parse
    t0 = time.time()
    root = resolve_kb_root(req.get("kb_root"))
    db = connect(root)
    timeout = float(req.get("timeout_s") or 20)
    dois = {str(d).strip().lower() for d in (req.get("dois") or []) if str(d).strip()}
    ids = {int(i) for i in (req.get("docs") or []) if str(i).strip().isdigit()}
    like = str(req.get("like") or "").strip().lower()
    only_missing = req.get("only_missing")
    if only_missing is None:
        only_missing = not (dois or ids)
    dry_run = bool(req.get("dry_run"))
    offline = _web_offline()
    rows = db.execute("SELECT id,path,title,authors,year,journal,doi,doc_type,publisher FROM docs "
                      "ORDER BY id").fetchall()
    records, skipped = [], []
    for r in rows:
        name = Path(r["path"]).name
        if ids and r["id"] not in ids:
            continue
        cur_doi = str(r["doi"] or "").strip()
        if dois and cur_doi.lower() not in dois:
            continue
        if like and like not in (str(r["path"]) + " " + str(r["title"])).lower():
            continue
        if only_missing and str(r["journal"] or "").strip():
            continue
        if not cur_doi:
            skipped.append({"doc": r["id"], "file": name, "reason": "no_doi"})
            continue
        if offline:
            skipped.append({"doc": r["id"], "file": name, "reason": "offline"})
            continue
        try:
            payload = _web_http_json("https://api.crossref.org/works/"
                                     + urllib.parse.quote(cur_doi, safe="/"), timeout=timeout)
        except Exception as e:                                   # noqa: BLE001
            skipped.append({"doc": r["id"], "file": name,
                            "reason": "crossref_failed: %s" % str(e)[:120]})
            continue
        msg = (payload or {}).get("message") or {}
        meta = _crossref_meta(msg)
        jr, ti, au, yr = meta["journal"], meta["title"], meta["authors"], meta["year"]
        changes = {}
        if jr and not str(r["journal"] or "").strip():
            changes["journal"] = jr
        if meta.get("publisher") and not str(r["publisher"] or "").strip():
            changes["publisher"] = meta["publisher"]
        if meta.get("doc_type") and not str(r["doc_type"] or "").strip():
            changes["doc_type"] = meta["doc_type"]
        if au and not str(r["authors"] or "").strip():
            changes["authors"] = au
        if yr and not r["year"]:
            changes["year"] = yr
        if ti and not str(r["title"] or "").strip():
            changes["title"] = ti
        if not changes:
            skipped.append({"doc": r["id"], "file": name, "reason": "nothing_to_fill",
                            "journal": jr or None})
            continue
        if not dry_run:
            db.execute("UPDATE docs SET %s WHERE id=?" % ", ".join("%s=?" % k for k in changes),
                       tuple(changes.values()) + (r["id"],))
            db.commit()
        records.append({"doc": r["id"], "file": name, "doi": cur_doi,
                        "journal": changes.get("journal") or jr or None,
                        "changed": sorted(changes)})
    if records and not dry_run:
        # 元数据变了，响应缓存里的期刊/作者就是旧值：清掉（与 ingest 改标题时同一处理）
        try:
            db.execute("DELETE FROM cache")
            db.commit()
        except Exception:                                        # noqa: BLE001
            pass
    return {"ok": True, "kb_root": str(root), "updated": len(records), "scanned": len(rows),
            "offline": offline, "dry_run": dry_run, "only_missing": bool(only_missing),
            "records": records, "skipped": skipped[:50], "skipped_n": len(skipped),
            "ms": int((time.time() - t0) * 1000)}


def cmd_dedup(req):
    _REL_CENTROID.clear()
    """Remove docs whose sha256 duplicates an earlier doc (keeps lowest id)."""
    t0 = time.time()
    db = connect(resolve_kb_root(req.get("kb_root")))
    removed = []
    try:
        dups = db.execute("""
            SELECT id, path, sha256 FROM docs
            WHERE sha256 IS NOT NULL AND sha256 IN (
                SELECT sha256 FROM docs WHERE sha256 IS NOT NULL
                GROUP BY sha256 HAVING COUNT(*) > 1)
            ORDER BY sha256, id""").fetchall()
        keep = {}
        for r in dups:
            if r["sha256"] not in keep:
                keep[r["sha256"]] = r["id"]
            else:
                removed.append({"id": r["id"], "path": r["path"]})
        for r in removed:
            db.execute("DELETE FROM vecs WHERE chunk_id IN "
                       "(SELECT id FROM chunks WHERE doc_id = ?)", (r["id"],))
            db.execute("DELETE FROM chunks WHERE doc_id = ?", (r["id"],))
            db.execute("DELETE FROM figures WHERE doc_id = ?", (r["id"],))
            db.execute("DELETE FROM docs WHERE id = ?", (r["id"],))
            # 插图文件一并清（否则 figures 目录会永久累积已删文献的图）
            try:
                fdir = _fig_kb_root(db) / "figures" / str(int(r["id"]))
                if fdir.exists():
                    for f in fdir.glob("*"):
                        f.unlink(missing_ok=True)
                    fdir.rmdir()
            except OSError:
                pass
        if removed:
            db.execute("DELETE FROM cache")
        db.commit()
        n_docs = db.execute("SELECT COUNT(*) AS n FROM docs").fetchone()["n"]
        n_chunks = db.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
    finally:
        db.close()
    if removed:
        _invalidate_caches("dedup removed=%d" % len(removed))
    return {"ok": True, "removed": len(removed), "docs": n_docs,
            "chunks": n_chunks, "files": removed,
            "ms": round((time.time() - t0) * 1000)}


# ---------------------------------------------------------------- clear


def cmd_clear(req):
    """Wipe every doc/chunk/vector/cache row; destructive, requires confirm: true."""
    _REL_CENTROID.clear()
    t0 = time.time()
    if req.get("confirm") is not True:
        return {"ok": False,
                "error": "清空全部文献是破坏性操作且不可恢复：请显式传 confirm: true 确认"}
    kb_root = resolve_kb_root(req.get("kb_root"))
    active_jobs = _active_job_ids(kb_root)
    if active_jobs:
        return {"ok": False, "active_jobs": active_jobs,
                "error": "有后台任务正在运行（%s），已拒绝清库；请等待 kb_status 显示任务结束后再清空，"
                         "避免后台任务在清库后继续写入。" % ", ".join(active_jobs)}
    db = connect(kb_root)
    try:
        docs_n = db.execute("SELECT COUNT(*) AS n FROM docs").fetchone()["n"]
        chunks_n = db.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
        db.execute("DELETE FROM vecs")
        db.execute("DELETE FROM chunks")
        db.execute("DELETE FROM docs")
        db.execute("DELETE FROM cache")
        try:
            db.execute("DELETE FROM figures")
        except sqlite3.Error:
            pass
        db.commit()
        db.execute("VACUUM")
        db.commit()
        # 一并清空后台任务残留（job/progress/result 旧文件会让 kb_status 读出陈旧结果）
        try:
            jdir = _jobs_dir(resolve_kb_root(req.get("kb_root")))
            if jdir.exists():
                for f in jdir.glob("*.json*"):   # 含原子写的 *.json.tmp 残留
                    f.unlink(missing_ok=True)
        except Exception:
            pass
        db_path = str((Path(resolve_kb_root(req.get("kb_root"))) / "kb.sqlite").resolve())
        try:                       # 图片目录同样要清：库空了却留一堆图，下次会错位
            fign = sum(1 for _ in (_fig_kb_root(db) / "figures").glob("*/*"))
            froot = _fig_kb_root(db) / "figures"
            if froot.exists():
                for f in froot.glob("*/*"):
                    f.unlink(missing_ok=True)
                for d in froot.glob("*"):
                    try:
                        d.rmdir()
                    except OSError:
                        pass
        except Exception:                                   # noqa: BLE001
            fign = 0
    finally:
        db.close()
    _invalidate_caches("clear docs=%d chunks=%d" % (docs_n, chunks_n))
    return {"ok": True, "cleared_docs": docs_n, "cleared_chunks": chunks_n,
            "cleared_figures": fign,
            "db": db_path,
            "note": "已清空全部文献与索引（含后台任务记录），可用 kb_ingest 或 kb_zotero 重建。",
            "ms": round((time.time() - t0) * 1000)}


# ---------------------------------------------------------------- fetch (download OA PDF by identifier)


_BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"


def _publisher_pdf_url(doi):
    """Canonical publisher PDF URL from a DOI prefix, or None (fall to OA).

    For paywalled journals this URL only yields a PDF when the network has
    institutional/campus access; otherwise it returns an HTML paywall and we
    fall back to OA. No paywall bypass."""
    m = re.match(r"10\.\d{4,9}/(.+)", doi)
    suffix = m.group(1) if m else ""
    if doi.startswith("10.1038/"):
        return "https://www.nature.com/articles/%s.pdf" % suffix
    if doi.startswith("10.1126/"):
        return "https://www.science.org/doi/pdf/%s" % doi
    if doi.startswith("10.1002/"):
        return "https://onlinelibrary.wiley.com/doi/pdfdirect/%s" % doi
    if doi.startswith("10.1021/"):
        return "https://pubs.acs.org/doi/pdf/%s" % doi
    if doi.startswith("10.1007/"):
        return "https://link.springer.com/content/pdf/%s.pdf" % doi
    if doi.startswith("10.1088/"):
        return "https://iopscience.iop.org/article/%s/pdf" % doi
    return None


def _extract_pdf_url_from_html(doi):
    """Fetch the article landing page (via doi.org redirect) and extract the canonical
    PDF URL from the <meta name="citation_pdf_url"> tag. Works when the network can
    reach the publisher HTML (e.g. campus/institutional IP); returns None otherwise."""
    import urllib.request
    import urllib.parse
    try:
        land = "https://doi.org/" + urllib.parse.quote(doi)
        req = urllib.request.Request(land, headers={"User-Agent": _BROWSER_UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            html = r.read(2 * 1024 * 1024).decode("utf-8", "ignore")
    except Exception:
        return None
    m = re.search(r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']+\.pdf[^"\']*)["\'][^>]+name=["\']citation_pdf_url["\']', html, re.I)
    return m.group(1) if m else None


def _candidate_sources(ident):
    """Ordered (url, name, kind) candidates: publisher PDF -> landing-page HTML -> OA fallback.

    arXiv -> direct; DOI -> publisher direct PDF -> citation_pdf_url from HTML -> Unpaywall OA.
    kind 用于 fetch 的落盘分层（见 FETCH_LAYOUT），与 Node 下载器的 source 取值对齐。"""
    import urllib.parse
    import urllib.request
    ident = (ident or "").strip()
    m = _ARXIV_RE.search(ident) or re.search(r"10\.48550/arXiv\.(\d{4}\.\d{4,5})", ident)
    if m:
        aid = m.group(1)
        return [("https://arxiv.org/pdf/" + aid, "arxiv_" + aid, "arxiv")]
    md = re.search(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", ident)
    doi = md.group(0).rstrip(".,;") if md else None
    if not doi:
        return []
    out = []
    pub = _publisher_pdf_url(doi)
    if pub:
        out.append((pub, doi, "publisher"))
    html_pdf = _extract_pdf_url_from_html(doi)
    if html_pdf and html_pdf != pub:
        out.append((html_pdf, doi, "landing"))
    try:
        u = ("https://api.unpaywall.org/v2/%s?email=%s"
             % (urllib.parse.quote(doi),
                os.environ.get("UNPAYWALL_EMAIL") or "kbrag.demo@gmail.com"))
        req = urllib.request.Request(u, headers={"User-Agent": "kb-rag/1.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.loads(r.read().decode("utf-8"))
        loc = d.get("best_oa_location") or {}
        url = loc.get("url_for_pdf") or loc.get("url")
        name = (d.get("title") or "paper")[:80]
        if url:
            out.append((url, name, "unpaywall"))
    except Exception:
        pass
    return out


# ---------------------------------------------------------------- 下载策略器
#
# 与 tools/fetch_policy.mjs **同一份状态文件、同一套规则**：Node 下载器与 Python 兜底
# 无论谁先发请求，全局间隔 / 同 host 间隔 / 连续请求长停顿 / 每小时上限都会叠加。
# 关掉（仅测试/紧急）：KB_FETCH_POLICY=off。
_POLICY_HOUR_MS = 3600 * 1000


class _FetchPolicyError(RuntimeError):
    """策略器拒绝继续（如小时配额用尽且等待会超过上限）；调用方应记成稍后可重试。"""

    def __init__(self, message, retry_after_ms=0):
        super().__init__(message)
        self.retry_after_ms = int(retry_after_ms or 0)


def _policy_num(name, default):
    try:
        v = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        v = float(default)
    return max(0.0, v)


def _policy_config():
    if str(os.environ.get("KB_FETCH_POLICY", "")).strip().lower() in ("off", "0", "false", "no"):
        return None
    return {
        "min_gap_ms": _policy_num("KB_FETCH_MIN_GAP_MS", 8000),
        "jitter_ms": _policy_num("KB_FETCH_GAP_JITTER_MS", 12000),
        "host_gap_ms": _policy_num("KB_FETCH_HOST_GAP_MS", 20000),
        "burst": max(1, int(_policy_num("KB_FETCH_BURST", 4))),
        "long_pause_ms": _policy_num("KB_FETCH_LONG_PAUSE_MS", 60000),
        "max_per_hour": max(1, int(_policy_num("KB_FETCH_MAX_PER_HOUR", 30))),
        "max_wait_ms": _policy_num("KB_FETCH_MAX_WAIT_MS", 90000),
        "max_bps": max(1.0, _policy_num("KB_FETCH_MAX_BPS", 1200000)),
        "bps_jitter": min(0.95, _policy_num("KB_FETCH_BPS_JITTER", 0.35)),
        "state_path": os.environ.get("KB_FETCH_POLICY_STATE") or str(Path.home() / ".kb-rag" / "fetch-policy.json"),
    }


def _policy_host(target):
    import urllib.parse
    try:
        p = urllib.parse.urlparse(str(target))
        if p.hostname:
            return p.hostname.lower()
    except Exception:                                             # noqa: BLE001
        pass
    return "local:" + re.sub(r"[^a-z0-9_.:-]+", "-", str(target or "").lower())[:40]


def _policy_empty_state():
    return {"v": 1, "lastAt": 0, "burst": 0, "hosts": {}}


def _policy_load(path):
    import json as _json
    st = _policy_empty_state()
    try:
        raw = _json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:                                             # noqa: BLE001
        return st
    if not isinstance(raw, dict):
        return st
    st["lastAt"] = int(raw.get("lastAt") or 0)
    st["burst"] = max(0, int(raw.get("burst") or 0))
    now = int(time.time() * 1000)
    hosts = raw.get("hosts") if isinstance(raw.get("hosts"), dict) else {}
    for h, v in hosts.items():
        if not isinstance(v, dict):
            continue
        times = [int(t) for t in (v.get("times") or [])
                 if isinstance(t, (int, float)) and t > now - _POLICY_HOUR_MS]
        st["hosts"][str(h)] = {"lastAt": int(v.get("lastAt") or 0), "times": times}
    return st


def _policy_save(path, state):
    import json as _json
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(_json.dumps(state, ensure_ascii=True), encoding="utf-8")
        os.replace(str(tmp), str(p))
    except Exception:                                             # noqa: BLE001
        pass


def _policy_plan(state, cfg, host, now_ms, rand):
    """纯函数：算等待时间并返回应用本次请求后的状态（与 fetch_policy.mjs 的 planDelay 对齐）。"""
    import math
    st = _policy_empty_state()
    st["lastAt"] = int(state.get("lastAt") or 0)
    st["burst"] = max(0, int(state.get("burst") or 0))
    for h, v in (state.get("hosts") or {}).items():
        st["hosts"][str(h)] = {"lastAt": int(v.get("lastAt") or 0),
                               "times": [int(t) for t in (v.get("times") or [])
                                         if t > now_ms - _POLICY_HOUR_MS]}
    h = st["hosts"].get(host) or {"lastAt": 0, "times": []}
    wait = 0.0
    wait = max(wait, max(0.0, st["lastAt"] + cfg["min_gap_ms"] - now_ms) + rand() * cfg["jitter_ms"])
    wait = max(wait, max(0.0, h["lastAt"] + cfg["host_gap_ms"] - now_ms) + rand() * cfg["jitter_ms"])
    burst = st["burst"] + 1
    if burst > cfg["burst"]:
        wait = max(wait, cfg["long_pause_ms"] + rand() * cfg["jitter_ms"])
        burst = 1
    if len(h["times"]) >= cfg["max_per_hour"]:
        retry_after = (h["times"][0] + _POLICY_HOUR_MS) - now_ms
        if retry_after > cfg["max_wait_ms"]:
            raise _FetchPolicyError(
                "策略器：%s 本小时已达 %d 次上限，约 %d 分钟后恢复（严格限速，不自动长等）"
                % (host, cfg["max_per_hour"], int((retry_after + 59999) // 60000)),
                retry_after)
        wait = max(wait, retry_after)
    # 状态里记的必须是**实际发请求的时刻**（计划时刻 + 等待），不能记计划时刻：
    # 否则跨进程/连续调用会按"早于真实请求"的时间算间隔，限速被悄悄放宽。
    wait_ms = max(0, int(math.ceil(wait)))
    at = now_ms + wait_ms
    st["lastAt"] = at
    st["burst"] = burst
    h["lastAt"] = at
    h["times"] = [t for t in h["times"] if t > at - _POLICY_HOUR_MS]
    h["times"].append(at)
    st["hosts"][host] = h
    return {"wait_ms": wait_ms, "state": st, "host": host, "at": at}


def _policy_gate(target=""):
    """严格限速闸门：等到策略允许再返回；超硬上限抛 _FetchPolicyError。"""
    cfg = _policy_config()
    if cfg is None:
        return 0
    now_ms = int(time.time() * 1000)
    plan = _policy_plan(_policy_load(cfg["state_path"]), cfg, _policy_host(target), now_ms, random.random)
    if plan["wait_ms"] > 0:
        time.sleep(plan["wait_ms"] / 1000.0)
    _policy_save(cfg["state_path"], plan["state"])
    return plan["wait_ms"]


def _policy_bps():
    """本次正文下载的速度上限（字节/秒）；策略关闭时返回 0（=不限）。"""
    cfg = _policy_config()
    if cfg is None:
        return 0
    factor = 1.0 - cfg["bps_jitter"] + random.random() * cfg["bps_jitter"]
    return max(32 * 1024, int(cfg["max_bps"] * factor))


def _policy_summary():
    cfg = _policy_config()
    if cfg is None:
        return {"enabled": False}
    return {"enabled": True, "minGapMs": cfg["min_gap_ms"], "jitterMs": cfg["jitter_ms"],
            "hostGapMs": cfg["host_gap_ms"], "burst": cfg["burst"],
            "longPauseMs": cfg["long_pause_ms"], "maxPerHour": cfg["max_per_hour"],
            "maxBps": cfg["max_bps"], "bpsJitter": cfg["bps_jitter"]}


def _download_bytes(url):
    import urllib.request
    req = urllib.request.Request(url, headers={
        "User-Agent": _BROWSER_UA,
        "Accept": "application/pdf,*/*"})
    with urllib.request.urlopen(req, timeout=60) as r:
        ct = (r.headers.get("content-type") or "").lower()
        if "text/html" in ct:
            raise RuntimeError("paywall/HTML page, not a PDF")
        bps = _policy_bps()
        if not bps:
            return r.read()
        # 严格限速：按块读，按"已收字节 / bps"拉平（与 fetch_policy.mjs 的 readThrottled 同口径）
        chunks = []
        received = 0
        t0 = time.time()
        while True:
            chunk = r.read(64 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            received += len(chunk)
            expected = received / bps
            elapsed = time.time() - t0
            if expected > elapsed:
                time.sleep(min(2.0, expected - elapsed))
        return b"".join(chunks)


def _local_proxy_ports():
    """Probe common local proxy ports (clash 7890/7897, v2ray 10808/10809, socks 1080)."""
    import socket
    open_ports = []
    for port in (7890, 7897, 10809, 10808, 1080):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(0.6)
        try:
            s.connect(("127.0.0.1", port))
            open_ports.append(port)
        except Exception:
            pass
        finally:
            s.close()
    return open_ports


def _node_doi_pdf_script():
    """Locate the bundled Node downloader (doi_pdf.mjs) next to the engine, or None.

    Node 版比 Python urllib 强在:Node fetch(undici)TLS 指纹更接近浏览器、
    手动重定向 + 全程 cookie jar(绕过 Nature cookies_not_supported)、
    候选源多(Unpaywall / Crossref PDF link / citation_pdf_url meta / 页面 pdf 链接)。"""
    import shutil
    if shutil.which("node") is None:
        return None
    here = Path(__file__).resolve().parent
    for cand in (here / "scripts" / "doi_pdf.mjs",
                 here / "tools" / "doi_pdf.mjs",
                 here / "doi_pdf.mjs"):
        if cand.is_file():
            return str(cand)
    return None


def _node_open_profile_script():
    """open_kb_profile.mjs 的位置（人工兜底：用持久 profile 打开真实浏览器窗口）。"""
    here = Path(__file__).resolve().parent
    for cand in (here / "scripts" / "open_kb_profile.mjs",
                 here / "tools" / "open_kb_profile.mjs",
                 here / "open_kb_profile.mjs"):
        if cand.is_file():
            return str(cand)
    return ""


def _fetch_fallback_meta(files):
    """给**任何没自动下载成功的条目**生成用户兜底说明（卡片与 note 都会展示）。

    用户口径（2026-12-12）：「以后无法下载就提醒用户进行这个点击」——所以不只 needs_human，
    只要 status=failed 就给兜底，顺序从省事到彻底：

      ① 在 kb-rag 的持久 profile 里手动过一次验证/登录（一条命令：open_kb_profile.mjs <DOI>）；
         很多 Cloudflare Turnstile / 机构登录问题只差这一次点击；
      ② 仍不行就手动下载 PDF，再用 kb_ingest 入库（订阅/付费墙也走这条）；
      ③ 想用日常浏览器：KB_BROWSER_CDP（见 kb-fetch-browser §10）。

    预算 deferred / 上一轮 skip 不算失败（那是"没试过"或"已知拿不到"），不在这里提醒。
    """
    ids, human = [], []
    for f in files:
        if f.get("status") != "failed":
            continue
        key = str(f.get("id") or "")
        if not key or key == "?":
            continue
        if key not in ids:
            ids.append(key)
        if f.get("needs_human") and key not in human:
            human.append(key)
    if not ids:
        return None
    profile = (os.environ.get("KB_BROWSER_PROFILE")
               or str(Path.home() / ".kb-rag" / "browser-profile"))
    helper = _node_open_profile_script()
    helper_cmd = ('node "%s" %s' % (helper, ids[0])) if helper else "(open_kb_profile.mjs 未找到)"
    urls = ["https://doi.org/" + i for i in ids[:3]]
    hint = ("有 %d 篇没自动下载成功（可能需要人工过验证/登录，或订阅/付费墙）。兜底："
            "① 在持久浏览器 profile（%s）里手动过一次验证并登录，然后 kb_fetch(retry_skipped=true) 重试；"
            "可运行 `%s` 直接打开同一 profile（窗口里点一次、登录，正常关窗）；"
            "② 仍不行就手动下载 %s 的 PDF，再用 kb_ingest 入库（或 Zotero 抓取后同步）；"
            "③ 想用日常浏览器：按技能 kb-fetch-browser §10 用 KB_BROWSER_CDP 接进来。"
            % (len(ids), profile, helper_cmd, " / ".join(urls)))
    return {"failed": ids[:5], "needs_human": human[:5], "profile": profile,
            "open_script": helper, "doi_urls": urls, "hint": hint}


# ---------------------------------------------------------------- fetch 的落盘规范
# 规范（KB_FETCH_LAYOUT=v2，默认）：
#     <root>/<source>/<year>/<slug>__<hash8>.pdf
#     <root>/manifest.json          索引 + struct_version
#   source ∈ arxiv | publisher | landing | unpaywall | crossref | legacy | unknown
#   year   取不到写 unknown；hash8 = 内容 sha256 前 8 位（内容相同即同一个名字，天然幂等）
#
# 为什么统一在引擎侧落位：Node 下载器与 Python 兜底的**文件名规则本来就不同**
# （Node 保留空格与任意 Unicode、上限 160 字符、可能出 .bin；Python 只留 ASCII+汉字、
# 上限 60、固定 .pdf）。同一个 DOI 走不同路径会得到不同文件名。改成"下载到暂存目录 →
# 由引擎统一改名落位"之后，两条路径的产物一致，doi_pdf.mjs 也不用改。
#
# 兼容：旧版平铺文件**不移动**，首次构建 manifest 时扫出来回填为 source=legacy。
# 逃生口：KB_FETCH_LAYOUT=flat 回到旧的平铺行为。
FETCH_LAYOUT = os.environ.get("KB_FETCH_LAYOUT", "v2").strip().lower()
FETCH_MANIFEST = "manifest.json"
FETCH_STRUCT_VERSION = 2
_SOURCE_KIND = {"arxiv": "arxiv", "publisher": "publisher",
                "citation_pdf_url": "landing", "pattern": "landing", "landing": "landing",
                "unpaywall": "unpaywall", "crossref": "crossref"}


def _norm_source_kind(s):
    return _SOURCE_KIND.get((s or "").strip().lower(), "unknown")


def _slugify(s, limit=60):
    """文件名安全化：去掉路径分隔符与非法字符，空白折成 '-'。"""
    s = re.sub(r"[\\/:*?\"<>|\n\r\t]+", "-", str(s or ""))
    s = re.sub(r"\s+", "-", s.strip())
    s = re.sub(r"-{2,}", "-", s).strip("-._")
    return s[:limit] or "paper"


def _pdf_year_title(path):
    """尽力从 PDF 元数据取 (title, year)；任何异常都吞掉（元数据只是锦上添花）。"""
    try:
        import fitz
        with fitz.open(str(path)) as d:
            m = d.metadata or {}
        title = (m.get("title") or "").strip()
        ym = re.search(r"(19|20)\d{2}", "%s %s" % (m.get("creationDate") or "",
                                                   m.get("modDate") or ""))
        return (title or None, ym.group(0) if ym else None)
    except Exception:                                                 # noqa: BLE001
        return (None, None)


def _fetch_manifest(root):
    """读 manifest；不存在时扫 <root> 下的 PDF **回填**为 legacy（不动任何文件）。"""
    p = Path(root) / FETCH_MANIFEST
    if p.is_file():
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(m, dict) and isinstance(m.get("entries"), list):
                m.setdefault("struct_version", FETCH_STRUCT_VERSION)
                m.setdefault("backfilled", 0)
                return m
        except Exception:                                             # noqa: BLE001
            pass
    m = {"struct_version": FETCH_STRUCT_VERSION, "entries": [], "backfilled": 0}
    for f in sorted(Path(root).rglob("*.pdf")):
        try:
            rel = f.relative_to(root).as_posix()
        except Exception:                                             # noqa: BLE001
            continue
        if rel.startswith("."):
            continue
        m["entries"].append({"path": rel, "source": "legacy", "layout": "flat",
                             "bytes": f.stat().st_size})
    m["backfilled"] = len(m["entries"])
    return m


def _fetch_place(entry, root, hash_index=None):
    """按 v2 规范落位一个已下载文件。返回更新后的 entry（幂等）。

    `hash_index` 是 {sha256: 已有相对路径}：命中即**内容重复**——保留已有那份、
    删掉暂存文件，并把 entry 指回已有路径（下游 kb_ingest 会按 sha256 跳过）。"""
    import shutil
    src = Path(entry.get("path") or "")
    if not src.is_file():
        return entry
    h = hashlib.sha256(src.read_bytes()).hexdigest()
    ptitle, pyear = _pdf_year_title(src)
    title = (entry.get("title") or "").strip() or ptitle or ""
    ym = re.search(r"(19|20)\d{2}", title)
    year = pyear or (ym.group(0) if ym else None) or "unknown"
    kind = _norm_source_kind(entry.get("source"))
    slug = _slugify(title or entry.get("id") or "paper")
    dest_dir = Path(root) / kind / str(year)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / ("%s__%s.pdf" % (slug, h[:8]))
    rel = dest.relative_to(root).as_posix()
    out = dict(entry)
    out.update({"sha256": h, "source_kind": kind, "year": year, "slug": slug})
    if src.resolve() == dest.resolve():          # 已经在位（重复调用）
        out["path"] = str(dest)
        return out
    prev = (hash_index or {}).get(h)
    if prev and prev != rel:                     # 内容相同、只是名字不同 → 真去重
        src.unlink()
        out.update({"path": str(Path(root) / prev), "duplicate_of": prev})
        return out
    if dest.exists():
        src.unlink()                             # 目标同名已存在 → 内容一致（hash 同名）
    else:
        shutil.move(str(src), str(dest))
    out["path"] = str(dest)
    return out


def _fetch_organize(root, files):
    """整批落位 + 写 manifest。返回 (files, 统计信息)。"""
    if FETCH_LAYOUT != "v2":
        for f in files:
            f["layout"] = "flat"
        return files, {"layout": "flat", "moved": 0, "deduped": 0}
    m = _fetch_manifest(root)
    index = {e["path"]: e for e in m["entries"] if e.get("path")}
    hash_index = {e["sha256"]: e["path"] for e in index.values() if e.get("sha256")}
    moved = deduped = 0
    out = []
    for f in files:
        if f.get("status") != "downloaded" or not f.get("path"):
            out.append(f)
            continue
        nf = _fetch_place(f, root, hash_index)
        try:
            rel = Path(nf["path"]).relative_to(root).as_posix()
        except Exception:                                             # noqa: BLE001
            out.append(nf)
            continue
        nf["layout"] = "v2"
        dup = nf.get("duplicate_of")
        if dup:
            deduped += 1
        else:
            moved += 1
            index[rel] = {"path": rel, "id": nf.get("id"), "source": nf.get("source_kind"),
                          "year": nf.get("year"), "slug": nf.get("slug"),
                          "sha256": nf.get("sha256"), "bytes": nf.get("bytes"),
                          "layout": "v2"}
            if nf.get("sha256"):
                hash_index[nf["sha256"]] = rel
        out.append(nf)
    m["entries"] = sorted(index.values(), key=lambda e: e.get("path") or "")
    m["struct_version"] = FETCH_STRUCT_VERSION
    m["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    info = {"layout": "v2", "moved": moved, "deduped": deduped,
            "entries": len(m["entries"]), "struct_version": FETCH_STRUCT_VERSION,
            "backfilled": m.get("backfilled", 0)}
    # 原子写：并发两次 kb_fetch（或写入中途被杀）不会留下半截 manifest
    if not _atomic_write_json(Path(root) / FETCH_MANIFEST, m, indent=1):
        info["manifest_error"] = "manifest 写入失败（磁盘只读/被占用？）"
    return out, info


def _node_browser_script():
    """真实浏览器下载器（doi_pdf_browser.mjs）的位置，找不到返回 None。"""
    here = Path(__file__).resolve().parent
    for cand in (here / "tools" / "doi_pdf_browser.mjs",
                 here / "scripts" / "doi_pdf_browser.mjs",
                 here / "doi_pdf_browser.mjs"):
        if cand.is_file():
            return str(cand)
    return None


_BROWSER_SRC_ALIASES = ("browser", "browser-native", "browser-cookie",
                        "browser-tab-capture", "browser-download", "arxiv-browser")


def _browser_source_kind(rec, ident):
    """浏览器通道的 source 归一：v2 落盘只认 arxiv/publisher/landing/unpaywall/crossref。

    原样写 "browser" 会落到 unknown/ 目录（实测踩过）。`tools/doi_pdf_browser.mjs` 实际写的是
    `arxiv-browser`（arXiv）与 `browser`（出版商页）——旧别名表两个都不认，浏览器通道下成的
    文件全部落进 unknown/。这里一处收敛：arxiv-browser / arXiv 号的记录 → arxiv，
    其余浏览器来源 → publisher。
    """
    src = str((rec or {}).get("source") or "").strip().lower()
    if src in ("arxiv", "arxiv-browser"):
        return "arxiv"
    if not src or src in _BROWSER_SRC_ALIASES:
        return "arxiv" if re.match(r"^\d{4}\.\d{4,5}$", str(ident or "")) else "publisher"
    return _norm_source_kind(src)


def _browser_result_apply(entry, rec):
    """把一条浏览器结果并回 entry。返回 True 表示这次确实拿到了文件。

    两条判据缺一不可：`ok` + `file` **真的存在**。`.browser-results.jsonl` 是增量文件，
    上一轮的记录会留在里面；只信 JSON 会把"上一轮下过、这一轮失败"的条目翻成 downloaded，
    并且把已经搬走的暂存路径写进 manifest（实测：文件不存在）。
    """
    if not isinstance(rec, dict):
        return False
    if rec.get("ok") and rec.get("file"):
        p = Path(str(rec.get("file")))
        if not p.is_file():
            return False
        kind = _browser_source_kind(rec, entry.get("id"))
        entry.update({"status": "downloaded", "path": str(p), "source": kind,
                      "error": None, "via": rec.get("via") or "browser"})
        if rec.get("title"):
            entry["title"] = rec.get("title")
        try:
            entry["bytes"] = p.stat().st_size
        except OSError:
            pass
        try:
            entry["sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
        except OSError:
            pass
        return True
    if rec.get("error"):
        entry["error"] = rec.get("error")
    if rec.get("needs_human"):
        entry["needs_human"] = True
    return False


def _browser_results_merge(files, res_file):
    """读增量结果文件并合并；返回成功条数。

    只认带 doi 的记录（浏览器脚本每条都写 doi）。没有 doi 的记录没有归属，
    硬猜一个 entry 并上去比丢掉更糟。
    """
    got = 0
    try:
        lines = Path(res_file).read_text(encoding="utf-8").splitlines()
    except OSError:
        return got
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        ident = rec.get("doi")
        if not ident:
            continue
        for entry in files:
            if entry.get("id") == ident and _browser_result_apply(entry, rec):
                got += 1
    return got


def _fetch_stage_cleanup(stage, root):
    """清掉暂存目录里的过程文件：`.browser-results.jsonl` 与空目录。

    只在 v2 布局下动（flat 的 stage 就是 root，不能整目录收拾）。下载产物已经被
    `_fetch_organize` 搬走/删除，留下的是我们自己的清单文件与空目录。
    """
    try:
        if Path(stage).resolve() == Path(root).resolve():
            return
        (Path(stage) / ".browser-results.jsonl").unlink(missing_ok=True)
        try:
            Path(stage).rmdir()
        except OSError:
            pass
    except Exception:                                          # noqa: BLE001
        pass


def _browser_fetch_enabled():
    """KB_FETCH_BROWSER：0/off 关；1/on 强开；其余（默认 auto）有浏览器可执行文件才开。"""
    v = os.environ.get("KB_FETCH_BROWSER", "auto").strip().lower()
    if v in ("0", "off", "false", "no"):
        return False
    if v in ("1", "on", "true", "yes"):
        return True
    cands = [os.environ.get("KB_BROWSER_PATH", ""),
             r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
             r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
             r"C:\Program Files\Google\Chrome\Application\chrome.exe",
             "/usr/bin/google-chrome", "/usr/bin/chromium",
             "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    return any(c and Path(c).is_file() for c in cands)


def _browser_channel_unavailable(n=0):
    """浏览器通道不可用时的结构化原因（fetch 与 queue_status 共用同一口径）。

    1.7.0 的 browser_channel 目标是"别把不同原因塌成一句、别把人引到不存在的窗口"。
    以前 fetch 只看 _browser_fetch_enabled() 的布尔结果，于是 `KB_FETCH_BROWSER=0`
    （用户显式关闭）也会被报成"未检测到 Edge/Chrome，auto 自动关闭"，还建议去装浏览器。
    """
    v = os.environ.get("KB_FETCH_BROWSER", "auto").strip().lower()
    if v in ("0", "off", "false", "no"):
        return {"state": "disabled",
                "reason": "KB_FETCH_BROWSER=0（浏览器兜底已被显式关闭）",
                "hint": "要启用就设 KB_FETCH_BROWSER=1 或 auto；也可以手动下载 PDF 后 kb_ingest 入库",
                "user_action_required": False, "affected": n}
    if shutil.which("node") is None:
        return {"state": "not_started", "reason": "PATH 里找不到 node",
                "hint": "装 Node 或把它加进 PATH；只想用现成浏览器就设 KB_BROWSER_PATH=<msedge.exe 全路径> "
                        "+ KB_FETCH_BROWSER=1；也可以手动下载 PDF 后 kb_ingest 入库",
                "user_action_required": True, "affected": n}
    if _node_browser_script() is None:
        return {"state": "not_started",
                "reason": "找不到 doi_pdf_browser.mjs（该文件应随包分发）",
                "hint": "重装插件（scripts/ 下应带这个文件）；或手动下载 PDF 后 kb_ingest 入库",
                "user_action_required": True, "affected": n}
    if not _browser_fetch_enabled():
        return {"state": "disabled",
                "reason": "未检测到 Edge/Chrome（KB_FETCH_BROWSER=auto）",
                "hint": "装 Edge/Chrome，或设 KB_BROWSER_PATH 指定浏览器可执行文件、KB_FETCH_BROWSER=1 "
                        "强制尝试；也可以手动下载 PDF 后 kb_ingest 入库",
                "user_action_required": True, "affected": n}
    return None


# ---------------------------------------------------------------- 下载队列（异步派发）
# 为什么要有它：主 agent 不该被下载卡住。它把 DOI 追加进队列就返回，继续用 kb_search 干活；
# 下载由**另一个** agent/进程（子代理、后台 job）用 queue_run 排干，下完直接入库。
# 队列文件放在 kb_root 下，跨会话、跨进程可见；状态与 fetch 的跳过表互补（各管一件事）。
FETCH_QUEUE_FILE = "download-queue.json"
_QUEUE_STALE_S = _env_float("KB_QUEUE_STALE_S", 3600.0)
_JOB_STALE_S = _env_float("KB_JOB_STALE_S", 3600.0)


def _stamp_age_seconds(stamp):
    """解析队列里 'YYYY-MM-DDTHH:MM:SS' 的本地时间；解析不了返回 None。"""
    try:
        return max(0.0, (datetime.now() - datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%S")).total_seconds())
    except Exception:
        return None


def _fmt_age(seconds):
    if seconds >= 3600:
        return "%.1f 小时" % (seconds / 3600.0)
    if seconds >= 60:
        return "%.0f 分钟" % (seconds / 60.0)
    return "%.0f 秒" % max(0.0, seconds)


def _queue_path(root):
    return Path(root or resolve_kb_root(None)) / FETCH_QUEUE_FILE


def _queue_load(root):
    p = _queue_path(root)
    if not p.is_file():
        return {"items": [], "updated": None}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return {"items": [], "updated": None}
        return data
    except Exception:
        return {"items": [], "updated": None}


def _queue_save(root, data):
    p = _queue_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    data["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(str(tmp), str(p))


def _queue_update(root, updater):
    """读-改-写，带重试：多个进程同时 append 时用 tmp+replace 保证不写坏。"""
    for attempt in range(5):
        data = _queue_load(root)
        updater(data)
        try:
            _queue_save(root, data)
            return data
        except Exception:
            if attempt == 4:
                raise
            time.sleep(0.2 * (attempt + 1))
    return data


def _norm_fetch_id(i):
    """与 Node doi_pdf.mjs 的 norm() 保持同一口径：队列/下载/回填三处必须一致。

    以前它只是 cmd_fetch 的局部函数，queue_add 存原始串 → `https://doi.org/…` 与
    `arXiv:…` 形式的条目跑完永远匹配不上，永久卡 running（第二次 run claimed:0）。
    """
    i = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(i or ""), flags=re.I)
    i = re.sub(r"^https?://arxiv\.org/abs/", "", i, flags=re.I)
    i = re.sub(r"^arxiv[:/]", "", i, flags=re.I)
    return i.rstrip(".,;").strip()


def cmd_queue_add(req):
    """把 DOI / arXiv ID 追加进队列。已存在（pending/running/done）的不重复加。"""
    root = resolve_kb_root(req.get("kb_root"))
    ids = [str(i).strip() for i in (req.get("identifiers") or []) if str(i).strip()]
    note = req.get("note") or ""
    added, skipped = [], []

    def _add(data):
        have = {}
        for it in data["items"]:
            have.setdefault(_norm_fetch_id(it.get("doi") or ""), it)
        for raw in ids:
            i = _norm_fetch_id(raw)
            cur = have.get(i)
            if cur and cur.get("status") in ("pending", "running", "done"):
                skipped.append({"doi": i, "status": cur.get("status")})
                continue
            if cur is None:
                data["items"].append({"doi": i, "raw": raw, "status": "pending",
                                      "added": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                      "note": note})
                have[i] = data["items"][-1]
            else:
                cur.update({"doi": i, "status": "pending", "note": note,
                            "added": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "error": None})
            added.append(i)

    data = _queue_update(root, _add)
    counts = {}
    for it in data["items"]:
        counts[it.get("status") or "?"] = counts.get(it.get("status") or "?", 0) + 1
    return {"ok": True, "added": added, "skipped": skipped, "counts": counts,
            "queue": str(_queue_path(root)), "pending": counts.get("pending", 0)}


def cmd_queue_status(req):
    root = resolve_kb_root(req.get("kb_root"))
    data = _queue_load(root)
    counts = {}
    for it in data["items"]:
        counts[it.get("status") or "?"] = counts.get(it.get("status") or "?", 0) + 1
    stale_items = []
    for it in data["items"]:
        if it.get("status") != "running":
            continue
        age = _stamp_age_seconds(it.get("started"))
        if age is not None and age > _QUEUE_STALE_S:
            it["stale"] = True
            it["age_s"] = round(age, 1)
            stale_items.append(it)
    limit = int(req.get("limit") or 50)
    recent = sorted(data["items"], key=lambda x: x.get("added") or "")[-limit:]
    resp = {"ok": True, "queue": str(_queue_path(root)), "counts": counts,
            "updated": data.get("updated"), "items": recent}
    # 旧条目里可能还留着"浏览器窗口里需要人工点一次"；若这台机器通道根本起不来，
    # 那句话就是把用户往一个不存在的窗口上引。队列状态里直接把话说清楚（2026-12-10）。
    human = [it for it in data["items"] if "人机验证" in str(it.get("error") or "")]
    notes = []
    if human:
        meta = _browser_channel_unavailable(len(human))
        if meta:
            meta["hint"] = ("这 %d 条里的「去浏览器窗口点一次」在本机不成立（通道没起来，没有窗口）：%s"
                            % (len(human), meta["hint"]))
            resp["browser_channel"] = meta
            notes.append(meta["reason"] + " → " + meta["hint"])
    if stale_items:
        resp["stale_running"] = len(stale_items)
        resp["stale_after_s"] = _QUEUE_STALE_S
        notes.append("%d 条 running 已超过 %s无完成记录，疑似僵死；先确认下载进程是否已退出，再按 kb-download-worker 的手工恢复步骤处理（不会自动重置）"
                     % (len(stale_items), _fmt_age(_QUEUE_STALE_S)))
    if notes:
        resp["note"] = " ".join(notes)
    return resp


def cmd_queue_run(req):
    """排干队列：取 max 条 pending → 跑一遍完整 fetch 管线（含浏览器兜底/重试/跳过）→ 回填状态（可选直接入库）。"""
    root = resolve_kb_root(req.get("kb_root"))
    target = req.get("target_dir") or str(Path(root) / "downloads")
    maxn = int(req.get("max") or 20)
    ingest = bool(req.get("ingest"))
    claimed = []

    def _claim(data):
        n = 0
        for it in data["items"]:
            if it.get("status") == "pending" and n < maxn:
                it.update({"status": "running", "started": time.strftime("%Y-%m-%dT%H:%M:%S")})
                claimed.append(it["doi"])
                n += 1

    _queue_update(root, _claim)
    if not claimed:
        st = cmd_queue_status({"kb_root": root, "limit": 5})
        note = "队列里没有 pending 条目"
        out = {"ok": True, "claimed": 0, "note": note, "counts": st["counts"]}
        if st.get("stale_running"):
            out["stale_running"] = st["stale_running"]
            out["stale_after_s"] = st.get("stale_after_s")
            out["note"] = note + "；另有 " + str(st["stale_running"]) + " 条 running 疑似僵死（见 kb_queue status）"
        return out

    fetch_req = {"identifiers": claimed, "target_dir": target}
    for k in ("network", "retry_skipped", "env", "budget_s"):
        if req.get(k) is not None:
            fetch_req[k] = req[k]
    if ingest:
        fetch_req["ingest"] = True
    res = cmd_fetch(fetch_req)
    by_id = {_norm_fetch_id(f.get("id") or ""): f for f in (res.get("files") or [])}

    def _finish(data):
        for it in data["items"]:
            if it.get("status") != "running":
                continue
            # 老队列里可能还存着原始串（URL/arXiv: 前缀），归一化后再查一次。
            f = by_id.get(_norm_fetch_id(it["doi"])) or by_id.get(it["doi"])
            if not f:
                continue
            st = f.get("status")
            it.update({"finished": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "bytes": f.get("bytes"), "path": f.get("path"),
                       "via": f.get("via") or f.get("source"),
                       "error": (f.get("error") or None)})
            it["status"] = "done" if st == "downloaded" else ("skipped" if st == "skipped" else "failed")

    data = _queue_update(root, _finish)
    counts = {}
    for it in data["items"]:
        counts[it.get("status") or "?"] = counts.get(it.get("status") or "?", 0) + 1
    out = {"ok": True, "claimed": len(claimed), "downloaded": res.get("downloaded"),
           "skipped": res.get("skipped"), "counts": counts,
           "files": [{"doi": f.get("id"), "status": f.get("status"), "bytes": f.get("bytes"),
                      "via": f.get("via") or f.get("source")} for f in (res.get("files") or [])]}
    # 队列排干也走同一条 fetch 管线：通道状态一并透出，别让 worker 只能看到"全 failed"。
    if isinstance(res.get("browser_channel"), dict):
        out["browser_channel"] = res["browser_channel"]
    _lib = _maybe_build_library(req.get("library_kb_root") or os.environ.get("KB_ROOT")
                                or os.environ.get("KB_RAG_ROOT"))
    if _lib is not None:
        out["library"] = _lib
    return out


def cmd_fetch(req):
    """Download open-access PDFs by DOI / arXiv ID into a local dir (pull-only).

    首选 Node 下载器(doi_pdf.mjs,随包分发);Node 不可用或漏掉的标识符回退 Python urllib。"""
    import urllib.parse
    import subprocess
    t0 = time.time()
    ids = req.get("identifiers") or []
    if isinstance(ids, str):
        ids = [i.strip() for i in re.split(r"[,\s;]+", ids) if i.strip()]
    if not ids:
        return {"ok": False, "error": "identifiers 必填：给一个 DOI 或 arXiv ID 列表"}
    ids = [_norm_fetch_id(i) for i in ids]
    # 去重保序：重复的标识符会让 Node/Python/浏览器三条通道各跑一遍（同一个文件被覆盖写、
    # total 被算大、跳过硬表里出现重复 reason）。同一批里同一篇只该下载一次。
    _seen = set()
    ids = [i for i in ids if not (i in _seen or _seen.add(i))]
    # resolve_kb_root keeps its public string contract; convert only at the path join.
    target = req.get("target_dir") or str(Path(resolve_kb_root(req.get("kb_root"))) / "downloads")
    root = Path(target)
    root.mkdir(parents=True, exist_ok=True)
    # 跳过机制：上次确认拿不到的（付费墙/无 OA/需人工过验证）记在 .fetch-skips.json，
    # 下次直接标 skipped，不再白花几分钟重试。req.retry_skipped=true 或
    # KB_FETCH_RETRY_SKIPPED=1 时忽略这个清单（换网络/登录后再试）。
    skip_file = root / ".fetch-skips.json"
    skips = {}
    retry_skipped = bool(req.get("retry_skipped")) or os.environ.get("KB_FETCH_RETRY_SKIPPED") == "1"
    if not retry_skipped and skip_file.is_file():
        try:
            skips = json.loads(skip_file.read_text(encoding="utf-8")) or {}
        except Exception:
            skips = {}
    skipped_ids = [i for i in ids if i in skips] if skips else []
    if skipped_ids:
        ids = [i for i in ids if i not in skips]
    # v2：先下到 <root>/.staging，再由引擎统一改名落位。
    # 为什么必须单独暂存：manifest 的「回填旧文件」是扫 <root> 的，若下载直接落在 <root>，
    # 刚下完的文件会被当成 legacy 回填进索引（实测踩过）。
    stage = (root / ".staging") if FETCH_LAYOUT == "v2" else root
    stage.mkdir(parents=True, exist_ok=True)
    target = str(stage)
    files = []
    node_note = None
    # 总预算（无人值守）：0 = 不限。fetch 已有**单 id / 整段浏览器**的超时；
    # budget_s 控的是**整批**（多篇 × 每篇都卡到上限 = 无人值守时最大的坑）。
    budget = _BatchBudget(_batch_budget_s(req))
    deferred_n = 0
    script = _node_doi_pdf_script()
    # 预算一开始就用尽（或已经很小）→ 不去开 Node/拉网络，直接全部标 deferred。
    if script and not budget.expired():
        try:
            # Node 整段的上限也不能超过总预算：旧实现固定 900 s，预算 30 s 也照跑 900 s。
            node_timeout = 900
            rem = budget.remaining()
            if rem is not None:
                node_timeout = max(1, min(900, int(rem)))
            p = subprocess.run(["node", script, "--out", target] + ids,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=node_timeout)
            for line in p.stdout.splitlines():
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                entry = {"id": rec.get("doi") or "?",
                         "status": "downloaded" if rec.get("ok") else "failed",
                         "path": rec.get("file"),
                         "source": rec.get("source"),
                         "title": rec.get("title"),
                         "error": rec.get("error") or rec.get("lastReason") or None}
                if entry["status"] == "downloaded" and not entry["path"]:
                    entry["status"] = "failed"
                    entry["error"] = entry["error"] or "下载成功但未返回文件路径"
                if entry["status"] == "downloaded" and entry["path"]:
                    try:
                        entry["bytes"] = Path(entry["path"]).stat().st_size
                    except Exception:
                        pass
                files.append(entry)
        except Exception as e:
            node_note = "Node 下载器执行失败(%s)，已回退 Python 下载路径" % str(e)[:80]
    # Python 兜底:Node 未运行或漏掉的标识符(如 Node 中途崩溃)
    handled = set(f["id"] for f in files)
    for ident in ids:
        if ident in handled:
            continue
        # 预算用尽：本条与后面未尝试的标识符一律「跳过并记录」——不建源、不联网。
        if budget.expired():
            entry = _defer_entry({"id": ident, "path": None}, budget)
            files.append(entry)
            deferred_n += 1
            continue
        entry = {"id": ident, "status": "failed", "path": None}
        cands = _candidate_sources(ident)
        if cands:
            # 策略器闸门（严格限速）：在真正发请求之前等够间隔；小时配额用尽则直接记原因，
            # 不做"忍一忍再刷"。
            try:
                _policy_gate(cands[0][0])
            except _FetchPolicyError as pe:
                entry["error"] = str(pe)
                entry["policy_blocked"] = True
                files.append(entry)
                continue
        if not cands:
            entry["error"] = "无可用下载源（付费墙且 Unpaywall 无 OA 记录，或非 DOI/arXiv）——校园网/机构访问请手动下载后 kb_ingest 入库"
        else:
            for url, name, kind in cands:  # 出版商正式版优先，OA 兜底
                try:
                    data = _download_bytes(url)
                    if data[:4].startswith(b"%PDF"):
                        safe = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]+", "_", name or ident).strip("_")[:60]
                        fname = safe + ".pdf"
                        path = Path(target) / fname
                        path.write_bytes(data)
                        entry["status"] = "downloaded"
                        entry["path"] = str(path)
                        entry["bytes"] = len(data)
                        entry["source"] = kind          # 分层用（URL 另存，便于排查）
                        entry["source_url"] = url[:120]
                        if kind == "unpaywall":
                            entry["title"] = name
                        break
                except Exception:
                    continue
            if entry["status"] != "downloaded":
                entry["error"] = "付费墙且无 OA 版本：请在校园网/机构访问下到出版商页面手动下载后 kb_ingest 入库"
        files.append(entry)
    # 浏览器兜底（KB_FETCH_BROWSER，默认 auto）：Node/Python 都被反爬（Cloudflare/403）或付费墙挡住时，
    # 用**真实浏览器**打开落地页 → 找下载入口 → 带浏览器会话取 PDF（窗口用完即关）。
    # 只在确实有失败项时启动，不影响能正常下的那批；超时/失败只记一条注记，不改已有结果。
    browser_note = None
    browser_ok = False
    # 结构化通道状态：给渲染层一个**可判断**的字段，而不是只在长 note 里塞一句话。
    # 为什么要这个：旧版把"通道根本没起来"写进 note 末尾，卡片/终端把它当普通备注，
    # 用户看到的是"每篇都失败"，还被错误文案引去点一个不存在的浏览器窗口。
    browser_meta = {"state": "not_needed", "reason": None, "hint": None,
                    "user_action_required": False}
    # 只补真失败项：deferred（status=skipped）不能被当失败去重试。
    # 预算已经用尽时，只有在**确实有失败项**需要浏览器兜底时才报 skipped_budget；
    # 否则“0 篇未尝试”的提示是假的（所有篇都已成功或本来就不需要浏览器）。
    pending_browser = [f.get("id") for f in files
                       if f.get("status") == "failed" and f.get("id") and f.get("id") != "?"]
    if _browser_fetch_enabled() and pending_browser and budget.expired():
        # 总预算已用尽：不开浏览器（整条链里最贵的一步）。已下载的条目不受影响；
        # 未尝试的已在上面标成 deferred。**故意不动 browser_ok**：本轮失败结论不算数，
        # 否则被预算略过的篇会被写进 .fetch-skips.json，下次直接永久跳过。
        why = ("总预算已用尽，浏览器兜底未启动（%d 篇失败待补，%d 篇未尝试）"
               % (len(pending_browser), deferred_n))
        browser_note = "浏览器兜底：" + why
        browser_meta = {"state": "skipped_budget",
                        "reason": why,
                        "hint": "调大 budget_s（或去掉预算）重跑；也可以手动下载后 kb_ingest",
                        "user_action_required": False}
    elif _browser_fetch_enabled():
        pending = pending_browser
        script_b = _node_browser_script()
        # 通道起不来的两种原因要分别说清楚：这不是"这次没过验证"，重试永远不会好。
        # 以前两者都静默落进"浏览器兜底：0 篇试过"，用户只会看到每篇都失败。
        if pending and shutil.which("node") is None:
            browser_note = ("浏览器通道未启动：PATH 里找不到 node。"
                            "这不是人机验证问题，别去点浏览器窗口——装 Node 或把它加进 PATH 后重试；"
                            "也可以手动下好 PDF 再 kb_ingest 入库。")
            browser_meta = {"state": "not_started", "reason": "PATH 里找不到 node",
                            "hint": "装 Node 或把它加进 PATH；只想用现成浏览器就设 "
                                    "KB_BROWSER_PATH=<msedge.exe 全路径> + KB_FETCH_BROWSER=1；"
                                    "也可以手动下载 PDF 后 kb_ingest 入库",
                            "user_action_required": True}
        elif pending and not script_b:
            browser_note = ("浏览器通道未启动：找不到 doi_pdf_browser.mjs"
                            "（应随包分发在 scripts/ 或 tools/ 下）。"
                            "同样不是人机验证问题；可手动下载后 kb_ingest。）")
            browser_meta = {"state": "not_started",
                            "reason": "找不到 doi_pdf_browser.mjs（该文件应随包分发）",
                            "hint": "重装插件（scripts/ 下应带这个文件）；或手动下载 PDF 后 kb_ingest 入库",
                            "user_action_required": True}
        elif pending and script_b:
            res_file = Path(target) / ".browser-results.jsonl"
            # 暂存目录是**复用**的（同一个 target_dir 多次 kb_fetch）：不清掉上一轮的结果文件，
            # 旧记录会被当成这一轮的结果并回去（文件早被 _fetch_place 搬走 → 假 downloaded）。
            try:
                res_file.unlink(missing_ok=True)
            except OSError:
                pass
            try:
                per = float(os.environ.get("KB_BROWSER_TIMEOUT", "45"))
                wait_h = float(os.environ.get("KB_BROWSER_WAIT_HUMAN", "0"))
                wait_arg = str(int(wait_h))
                # 浏览器通道自己的时间上限：启动 + 每篇 timeout + 等人时间都算进去，
                # 否则会被自己的 timeout 杀掉；**再受总预算封顶**（预算 30 s 不能跑 900 s）。
                # 每篇要跑 timeout + wait + 浏览器启动/关闭开销，再留 120 s 余量
                browser_budget = min(3600, int(180 + (per + wait_h + 30) * len(pending)))
                rem_b = budget.remaining()
                if rem_b is not None:
                    browser_budget = max(1, min(browser_budget, int(rem_b)))
                deadline = time.time() + browser_budget   # 整段（含重试轮）的总预算
                pb = subprocess.run(["node", script_b, "--out", target,
                                     "--timeout", str(int(per)),
                                     # 托管式验证自动放行需要几秒；带 checkbox 的那类把窗口留给用户点（默认 60s）
                                     "--wait-human", wait_arg,
                                     "--results", str(res_file)] + pending,
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", timeout=browser_budget)
                # 优先读增量结果文件：浏览器被外层 timeout 杀掉时，已经下完的条目不会丢；
                # 文件不存在（脚本版本不写它）时退回 stdout。
                if not res_file.is_file() and pb.stdout:
                    try:
                        res_file.write_text(pb.stdout, encoding="utf-8")
                    except OSError:
                        pass
                # 增量文件是唯一事实源：成功条目要文件真的存在，失败条目带回 error/needs_human
                _browser_results_merge(files, res_file)
                # ── 重试轮：CF 托管验证时通时不通（实测同一篇连跑 4 次全成）
                #    只补“仍然失败”的条目；每轮间隔 3–8 s 抖动，避免连续怼同一个挑战。
                #    每轮的 timeout 取"总预算剩余"，不能每轮都给满 budget（N 轮 = N 倍墙钟）。
                _attempts = max(1, int(os.environ.get("KB_FETCH_BROWSER_ATTEMPTS", "2")))
                _tried = len(pending)
                for _att in range(2, _attempts + 1):
                    still = [e.get("id") for e in files
                             if e.get("status") != "downloaded" and not e.get("needs_human")
                             and e.get("id") and e.get("id") != "?"]
                    if not still:
                        break
                    remaining = int(deadline - time.time())
                    if remaining < max(60, int(per) + 15):
                        browser_note = ("浏览器兜底：%d 篇试过（重试轮因总预算用尽提前停止）"
                                        % _tried)
                        break
                    import random as _rnd2
                    if _policy_config() is None:
                        time.sleep(_rnd2.uniform(3.0, 8.0))
                    else:
                        try:
                            _policy_gate("browser-retry")
                        except _FetchPolicyError:
                            time.sleep(_rnd2.uniform(3.0, 8.0))
                    try:
                        subprocess.run(["node", script_b, "--out", target,
                                        "--timeout", str(int(per)),
                                        "--wait-human", wait_arg,
                                        "--results", str(res_file)] + still,
                                       capture_output=True, text=True, encoding="utf-8",
                                       errors="replace", timeout=remaining)
                    except Exception:
                        break
                    _tried += len(still)
                    # 重新读增量结果，把这一轮下成的条目并回去（幂等；同样只信真实存在的文件）
                    _browser_results_merge(files, res_file)
                if browser_note is None:
                    browser_note = "浏览器兜底：%d 篇试过（重试轮 %d）" % (_tried, max(0, _attempts - 1))
                browser_ok = True
                browser_meta = {"state": "ok", "reason": browser_note,
                                "hint": None, "user_action_required": False}
            except Exception as e:
                # 浏览器通道自己超时/崩了：这一轮失败**不能**记进跳过硬表（否则下次会被误跳过）
                # 但**已经落盘的条目继续算数**——从增量结果文件里把它们读回来。
                _browser_results_merge(files, res_file)
                browser_note = "浏览器兜底失败(%s)，已回收已完成条目" % str(e)[:60]
                browser_ok = False
                browser_meta = {"state": "failed",
                                "reason": "浏览器通道启动/运行失败：%s" % str(e)[:120],
                                "hint": "先单独验证通道：KB_BROWSER_DEBUG=1 node scripts/doi_pdf_browser.mjs "
                                        "--out <临时目录> --timeout 60 <DOI>；也可手动下载 PDF 后 kb_ingest",
                                "user_action_required": True}

    else:
        # 走到这里 = 通道没被启用。原因可能是 auto 且没探测到浏览器，也可能是用户
        # 显式 KB_FETCH_BROWSER=0 —— 两者不能共用一句"未检测到 Edge/Chrome"（装了也没用）。
        _failed_n = sum(1 for f in files if f.get("status") == "failed")
        if _failed_n:
            meta = _browser_channel_unavailable(_failed_n)
            if meta is None:
                meta = {"state": "disabled",
                        "reason": "浏览器兜底未启用",
                        "hint": "设 KB_FETCH_BROWSER=1 或 KB_BROWSER_PATH 后重试；"
                                "也可以手动下载 PDF 后 kb_ingest 入库",
                        "user_action_required": True}
            browser_meta = meta
            browser_note = browser_meta["reason"]

    # 统一落位（v2 规范）并维护 manifest；flat 布局下原样返回
    files, layout_info = _fetch_organize(str(root), files)
    # 暂存目录里只剩过程文件（结果清单）与空目录：收掉，别让 target_dir 里长期躺着 .staging
    if FETCH_LAYOUT == "v2":
        _fetch_stage_cleanup(stage, root)
    # 把“上次没能拿到、已跳过”的条目补回结果（状态 skipped，带原因）
    for i in skipped_ids:
        info = skips.get(i) or {}
        files.append({"id": i, "status": "skipped", "path": None, "source": None,
                      "error": "上次未能获取，已跳过：%s（retry_skipped=true 或 KB_FETCH_RETRY_SKIPPED=1 可重试）"
                               % (info.get("reason") or "未知"),
                      "skip_reason": info.get("reason")})
    # 记录本轮仍失败的（跳过“需人工过验证”那一类：那是环境/风控，过一次就好，不该永久跳过）
    _skip_changed = False
    for f in files:
        if not browser_ok and browser_note:
            break                      # 浏览器通道没跑完 → 本轮失败不作数
        if f.get("status") != "failed":
            continue
        # 无人值守策略：需要人工过验证的也记进跳过表（reason 里写明），
        # 不会每轮都停下来等人；要人工介入时用 retry_skipped=true 明确重试。
        reason = (f.get("error") or "")[:160]
        if f.get("needs_human"):
            reason = "需人工过验证（无人值守未干预）：" + reason
        key = f.get("id")
        if key and reason and key not in skips:
            skips[key] = {"reason": reason, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
            _skip_changed = True
    if _skip_changed:
        _atomic_write_json(skip_file, skips, indent=1)   # 同上：原子写，避免半截 JSON
    downloaded = sum(1 for f in files if f["status"] == "downloaded")
    n_skipped = sum(1 for f in files if f["status"] == "skipped")
    # "跳过"有两个来源，文案必须分开：① 上一轮就标记为拿不到的（.fetch-skips.json）；
    # ② 本轮预算停下、**根本没试过**的。旧实现只有一个 n_skipped，加了预算后会把 ② 说成
    # "已标记为暂时拿不到"（实际上什么都没校验就写跳过表，那是危险的误报）。
    n_prev_skipped = len(skipped_ids)
    # 网络环境 + 代理检测(用于下载提示;host 端已问过用户并传 env)
    import urllib.request as _ur
    net = req.get("network") or {}
    net_env = net.get("env") or "unknown"
    sys_proxy = _ur.getproxies()
    host_ports = net.get("proxy", {}).get("localPorts") or []
    proxy_report = {"env": net.get("proxy", {}).get("env") or [],
                    "localPorts": sorted(set(host_ports) | set(_local_proxy_ports())),
                    "system": bool(sys_proxy)}
    if sys_proxy:
        proxy_report["systemDetail"] = {k: v for k, v in list(sys_proxy.items())[:3]}
    fallback = _fetch_fallback_meta(files)
    if fallback:
        # 卡片第一屏（browser_channel）给一句警告；完整命令/链接放 note（渲染层两处都会显示）。
        browser_meta["user_action_required"] = True
        browser_meta["hint"] = "需要人工过一次验证/登录；兜底命令与手动下载路径见下方 note。"
    note = "已下载 %d/%d 篇到 %s。" % (downloaded, len(ids), root)
    if fallback:
        note += " " + fallback["hint"]
    if layout_info.get("layout") == "v2":
        note += ("落盘结构 v%d：<来源>/<年份>/<标题>__<内容哈希8>.pdf，索引见 %s/%s"
                 % (FETCH_STRUCT_VERSION, root, FETCH_MANIFEST))
        if layout_info.get("moved"):
            note += "；本批落位 %d 篇" % layout_info["moved"]
        if layout_info.get("deduped"):
            note += "；按内容哈希去重 %d 篇" % layout_info["deduped"]
        if layout_info.get("backfilled"):
            note += "；已把既有 %d 个 PDF 回填为 legacy（未移动）" % layout_info["backfilled"]
        if layout_info.get("manifest_error"):
            note += "；⚠ manifest 写入失败：%s" % layout_info["manifest_error"]
    elif layout_info.get("layout") == "flat":
        note += "（KB_FETCH_LAYOUT=flat：平铺存放，无 manifest）"
    if net_env == "campus":
        note += "校园网/机构网络：出版商正式版优先（可含订阅版 PDF）。"
    elif net_env == "home":
        note += "家庭网络：以 OA 开放获取为主，付费墙期刊需校园网/机构访问或手动下载。"
    if bool(sys_proxy) or bool(proxy_report["env"]) or bool(proxy_report["localPorts"]):
        note += "检测到代理（系统/环境变量/本机端口），代理可能干扰下载（TLS/反爬），如失败请关闭代理后重试。"
    note += "付费墙文献不自动绕过：请在浏览器打开对应 DOI 手动下载后 kb_ingest 入库；下载好的 PDF 用「文件 → 添加文件」手动导入 Zotero。"
    if node_note:
        note += " " + node_note
    if browser_note:
        note += " " + browser_note.rstrip("。") + "。"
    # Science 系列（AAAS，DOI 前缀 10.1126）即便在校园网也常要机构登录：
    # 给卡片一句"先手动登录一次"的下一步，而不是只留一个 403/验证失败。
    _sci_pending = [f for f in files
                    if str(f.get("id") or "").startswith("10.1126/")
                    and f.get("status") != "downloaded"]
    if _sci_pending:
        note += ("Science 系列：请先在持久浏览器 profile 里手动登录一次"
                 "（打开 https://www.science.org → Sign in → 机构登录），"
                 "再用同一 profile 重试；retry_skipped=true 可无视跳过表。")
    if budget.stopped_elapsed is not None:
        # 无人值守：超预算就停，剩下的说清楚「没试过」而不是「拿不到」。
        # 这两件事必须分开：没试过 = 重跑/调预算就能继续；拿不到 = 下次默认跳过。
        note += (" 总预算 %g s 已用尽（停在第 %s s）：%d 篇未尝试，已标 skipped/deferred"
                 "（stopped_reason=budget），重跑或调大 budget_s 会继续。"
                 % (budget.seconds, budget.stopped_elapsed, deferred_n))
    # ingest=true：下载即入库（"深挖模式"里 agent 要反复"找文献 → 入库 → 再查"，
    # 少一次往返就少一轮；增量入库会按 sha256 自动跳过已入库的文件，重复调用安全）
    ingest_result = None
    if req.get("ingest") and downloaded:
        paths = [f["path"] for f in files if f["status"] == "downloaded" and f.get("path")]
        if paths:
            try:
                sub = {"kb_root": resolve_kb_root(req.get("kb_root")), "paths": paths}
                # 预算传下去（只传剩余部分）：下载已经把预算花掉了，入库不能又从头算一遍。
                # 注意 0 在这里是「不限」的意思，所以「剩 0 秒」必须写成一个小正数 ——
                # 否则入库会拿回无限预算，正好把这批想省下的时间花掉。
                rem_ing = budget.remaining()
                if rem_ing is not None:
                    sub["budget_s"] = round(max(rem_ing, 0.001), 3)
                ingest_result = cmd_ingest(sub)
                ingest_result.pop("device", None)      # 响应里不必重复一整块设备信息
                if ingest_result.get("stopped_reason") == "budget":
                    note += (" 已入库 %d 篇，其余 %d 篇因预算停下（入库结果里 stopped_reason=budget）。"
                             % (ingest_result.get("totals", {}).get("added", 0),
                                ingest_result.get("deferred", 0)))
                else:
                    note += " 已直接入库 %d 篇（可用 kb_search 立即检索）。" % len(paths)
            except Exception as e:
                ingest_result = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:200])}
                note += " 入库失败：%s" % str(ingest_result["error"])[:120]
    if n_prev_skipped:
        note += (" 跳过 %d 篇（.fetch-skips.json 里已标记为暂时拿不到；"
                 "retry_skipped=true 可重试）。" % n_prev_skipped)
    # 自动整理：设了 KB_LIBRARY_DIR 的用户，下完/入库后顺手重建一次目录树（毫秒级）。
    _lib = _maybe_build_library(resolve_kb_root(req.get("kb_root")))
    if _lib is not None and _lib.get("ok"):
        note += " 已自动更新文献目录树（%d 篇 → %s）。" % (
            _lib.get("placed") or 0, _lib.get("target") or "")
    elif _lib is not None:
        note += " 目录树自动更新失败：%s" % str(_lib.get("error") or "未知原因")[:160]
    resp_fetch = {"ok": True, "target": str(root),
            # total = 本批涉及的标识符数（含上次跳过、本次直接回显的那些）：加预算后
            # 不能再写成 len(ids) + n_skipped —— deferred 也算 skipped，会双重计数。
            "total": len(files), "downloaded": downloaded,
            "skipped": n_skipped,
            # 无人值守三件套（与 cmd_ingest / cmd_zotero 同口径）：
            # deferred 只数「预算停下、没试过」的篇（含在 skipped 总数里，用 files[].reason 区分）
            "stopped_reason": "budget" if budget.stopped_elapsed is not None else None,
            "budget_s": budget.seconds,
            "budget_elapsed_s": budget.stopped_elapsed,
            "deferred": deferred_n,
            "deferred_files": [f for f in files if f.get("reason") == "budget"][:20],
            "files": files, "note": note, "ingest": ingest_result,
            "browser_channel": browser_meta,
            "fallback": fallback,
            "layout": layout_info,
            "network": {"env": net_env, "proxy": proxy_report},
            "policy": _policy_summary(),
            "ms": round((time.time() - t0) * 1000)}
    if _lib is not None:
        resp_fetch["library"] = _lib
    return resp_fetch


# ---------------------------------------------------------------- websearch (关键词网络检索)
#
# 用途：库内没资料时让模型主动去**公开文献源**找匹配文献（第 13 个工具 kb_web 的引擎侧）。
# 契约见 reports/round-1.9-contract.md §10.2。硬约束：
#   · 只用标准库（urllib + ElementTree + html），不新增依赖；
#   · 单源超时/异常只进 errors，其它源照常；**全部失败**才 ok=false（部分成功一律 ok=true）；
#   · 进程内 TTL 缓存（默认 300 s / 64 条），key 含 query/limit/sources/year/open_access；
#   · KB_WEB_OFFLINE=1 / KB_RAG_OFFLINE=1 时不发任何请求（内网/无人值守的硬保险）；
#   · 只找元数据，不下载不写库：拿到 DOI 后由 kb_fetch(ingest=true) 补库。
#
# 可测性：**所有网络出口只有 _web_http_json / _web_http_text 两个函数**，测试 monkeypatch 它们
# 就能在完全离线的情况下覆盖三源解析、去重、部分失败、缓存等分支（见 tests/suites/s_web.py）。

WEB_SOURCES = ("crossref", "openalex", "arxiv")
WEB_ABSTRACT_CHARS = 400          # 响应里摘要上限（契约 §10.2：≤400 字）
WEB_AUTHOR_CAP = 20               # 作者数上限：个别论文挂上百人，列表对模型没意义
# 进程内缓存：key -> (写入时间, 响应负载)。不落盘 —— 检索结果 5 分钟就该重新问一次，
# 落盘会让"源刚更新了"这件事永远读不到，也避免在 .kb 里多一份需要清理的状态。
_WEB_CACHE = OrderedDict()


def _web_truthy(value):
    """宽松布尔：环境变量/请求体里的 "1"/"true"/"yes"/"on" 都算真。"""
    if isinstance(value, bool):
        return value
    return str(value if value is not None else "").strip().lower() in ("1", "true", "yes", "on", "y", "t")


def _web_offline():
    """离线开关：任一为真 → 一个请求都不发。"""
    return (_web_truthy(os.environ.get("KB_WEB_OFFLINE"))
            or _web_truthy(os.environ.get("KB_RAG_OFFLINE")))


def _web_timeout():
    """每个源的单次超时（秒）。0/负数/坏值都按默认 8 s —— urlopen(timeout<=0) 会立刻抛。"""
    try:
        v = float(os.environ.get("KB_WEB_TIMEOUT") or 8)
    except (TypeError, ValueError):
        v = 8.0
    return v if v > 0 else 8.0


def _web_cache_ttl():
    """缓存存活秒数。未设 → 300；显式给 0 / 负数 → 关闭缓存（读时判过期、写时跳过）。"""
    raw = os.environ.get("KB_WEB_CACHE_TTL")
    if raw is None or str(raw).strip() == "":
        return 300.0
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return 300.0
    return v if v > 0 else 0.0


def _web_cache_max():
    """缓存条数上限。未设 → 64；显式给 0 / 负数 → 不缓存。"""
    raw = os.environ.get("KB_WEB_CACHE_MAX")
    if raw is None or str(raw).strip() == "":
        return 64
    try:
        v = int(float(raw))
    except (TypeError, ValueError):
        return 64
    return v if v > 0 else 0


def _web_email():
    """礼貌池身份（Crossref/OpenAlex 都认 mailto）：KB_WEB_EMAIL → UNPAYWALL_EMAIL → 占位。
    占位与 _candidate_sources() 里 Unpaywall 用的那个一致，不引入第二个假地址。"""
    return ((os.environ.get("KB_WEB_EMAIL") or os.environ.get("UNPAYWALL_EMAIL")
             or "kbrag.demo@gmail.com").strip())


# ---- 网络出口（测试 monkeypatch 这两个；除它们之外本段不发任何请求）----

def _web_http_text(url, timeout=None, headers=None):
    """GET 一个 URL，按 UTF-8 宽松解码返回文本。"""
    import urllib.request
    hdrs = {"User-Agent": _BROWSER_UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    limit = _web_timeout() if timeout is None else float(timeout)
    with urllib.request.urlopen(req, timeout=limit) as r:
        raw = r.read()
    return raw.decode("utf-8", "replace")


def _web_http_json(url, timeout=None, headers=None):
    """GET 一个 JSON 接口。非 JSON 响应（反爬页/维护页）必须报错而不是返回空结果 ——
    静默返回 [] 会让"源挂了"看起来像"库里没有这篇"。"""
    text = _web_http_text(url, timeout=timeout, headers=headers)
    try:
        return json.loads(text)
    except Exception as e:                                        # noqa: BLE001
        raise RuntimeError("非 JSON 响应（%s）：%s" % (type(e).__name__, text[:120]))


# ---- 归一 ----

def _web_clean(text, limit=None):
    """去标签 + 反转义 + 压空白 + 可选截断。

    Crossref 的 abstract 是 JATS（`<jats:p>…</jats:p>`），不做这一步摘要会整段是标签。"""
    import html as _html
    s = "" if text is None else str(text)
    if "<" in s and ">" in s:
        s = re.sub(r"<[^>]{1,200}>", " ", s)
    s = _html.unescape(s)
    s = re.sub(r"\s+", " ", s).strip()
    if limit and len(s) > limit:
        s = s[:limit]
    return s


def _web_year(value):
    """取四位年份；不可信的值（""、None、"n/a"、越界）一律 None，不猜。"""
    try:
        y = int(str(value).strip()[:4])
    except (TypeError, ValueError):
        return None
    return y if 1000 <= y <= 2999 else None


def _web_doi(value):
    """DOI 归一：剥 https://doi.org / doi: 前缀、去尾部标点、转小写。

    小写化是去重的前提（Crossref 会给大写 DOI，OpenAlex 一律给 doi.org URL）；DOI 本身大小写
    不敏感，kb_fetch 也接受小写形式。不像 DOI 的值直接丢弃（返回 ""），免得把 arXiv id 当 DOI。"""
    s = str(value or "").strip()
    s = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:)", "", s, flags=re.I)
    s = s.strip().rstrip(".,;")
    return s.lower() if re.match(r"^10\.\d{4,9}/\S+$", s) else ""


def _web_author_list(values):
    """作者列表：清洗、去空、去重（保序）、截到上限。"""
    out, seen = [], set()
    for v in values or []:
        name = _web_clean(v, 120)
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out.append(name)
        if len(out) >= WEB_AUTHOR_CAP:
            break
    return out


def _web_item(title, authors, year, venue, doi, url, abstract, source, oa_pdf=None, citations=None):
    """归一成契约 §10.2 的条目形状。缺值写空串/null，**不编造**（宁可少一个字段也不给假 DOI）。"""
    title = _web_clean(title, 300)
    if not title:
        return None
    doi = _web_doi(doi)
    link = str(url or "").strip()
    if not link and doi:
        link = "https://doi.org/" + doi
    # doi.org 链接与归一后的 DOI 对得上时重写成小写形式：否则同一个响应里会出现
    # "doi": "10.5555/abc.001" 和 "url": "https://doi.org/10.5555/ABC.001" 两种写法。
    m = re.match(r"^https?://(?:dx\.)?doi\.org/(.+)$", link, flags=re.I)
    if m and doi and m.group(1).strip().rstrip(".,;").lower() == doi:
        link = "https://doi.org/" + doi
    cit = None
    if citations is not None and str(citations).strip() != "":
        try:
            cit = int(float(citations))
        except (TypeError, ValueError):
            cit = None
    return {"title": title,
            "authors": _web_author_list(authors),
            "year": _web_year(year),
            "venue": _web_clean(venue, 160),
            "doi": doi or None,
            "url": link or None,
            "abstract": _web_clean(abstract, WEB_ABSTRACT_CHARS),
            "source": source,
            "oa_pdf": (str(oa_pdf).strip() or None) if oa_pdf else None,
            "citations": cit}


def _web_dedupe_key(item):
    """去重键：DOI 小写优先，否则归一标题（alnum 小写前 80 字）。"""
    if item.get("doi"):
        return "doi:" + item["doi"]
    return "title:" + re.sub(r"[^0-9a-z]+", "", str(item.get("title") or "").lower())[:80]


def _web_merge_into(base, extra):
    """同一篇的重复条目：保留先到的那条，把缺的字段补上。

    三源各有各的缺口（Crossref 有引用数没 OA，arXiv 有 OA 没期刊没引用数），直接丢弃
    后者会把"这篇有免费 PDF"这种最有用的信息一起扔掉。"""
    for field in ("abstract", "oa_pdf", "doi", "url", "year", "venue", "citations"):
        if not base.get(field) and extra.get(field):
            base[field] = extra[field]
    if len(extra.get("authors") or []) > len(base.get("authors") or []):
        base["authors"] = extra["authors"]


def _web_collect(per_source, limit):
    """去重 → 多源轮转交织 → 截到 limit。

    为什么按源轮转而不是按引用数排：三个源各自已经按自己的相关性排过序，引用数排序会把
    新预印本（arXiv 没有引用数）全部压到后面。轮转保留每个源自己的名次，同时保证 sourced
    多样性；同一源内部的相对顺序完全不变。"""
    merged, order = OrderedDict(), []
    for src, items in per_source:
        for it in items or []:
            key = _web_dedupe_key(it)
            if key in merged:
                _web_merge_into(merged[key], it)
                continue
            merged[key] = it
            order.append((key, src))
    buckets = OrderedDict()
    for key, src in order:
        buckets.setdefault(src, []).append(merged[key])
    out, depth = [], 0
    while len(out) < limit and any(len(v) > depth for v in buckets.values()):
        for v in buckets.values():
            if len(v) > depth and len(out) < limit:
                out.append(v[depth])
        depth += 1
        if depth > 200:            # 兜底：某源返回异常长的列表也不会在这里空转
            break
    return out


def _web_filter(items, year_min=None, oa_only=False):
    """year_min / open_access_only，作用在**已去重合并**的条目上。

    年份未知的条目在设了 year_min 时一并丢弃（不猜年份）。
    arXiv 条目天然满足 open_access_only：契约 §10.1 明写"arXiv 天然满足"，所以即使某条
    预印本没解析出 pdf 链接也不该被自己的过滤器丢掉。"""
    out = []
    for it in items or []:
        if year_min and not (it.get("year") and it["year"] >= year_min):
            continue
        if oa_only and not (it.get("oa_pdf") or it.get("source") == "arxiv"):
            continue
        out.append(it)
    return out


# ---- 各源 URL 与解析 ----

def _web_rows(limit):
    """每次多取一些：去重会吃掉一部分，只取 limit 条就永远凑不满。"""
    return min(50, max(10, int(limit) * 3))


def _web_crossref_url(query, limit, year_min=None):
    import urllib.parse
    params = [("query.bibliographic", query),
              ("rows", str(_web_rows(limit))),
              ("select", "DOI,title,author,issued,container-title,abstract,URL,is-referenced-by-count"),
              ("mailto", _web_email())]
    if year_min:
        params.append(("filter", "from-pub-date:%d-01-01" % int(year_min)))
    return "https://api.crossref.org/works?" + urllib.parse.urlencode(
        params, quote_via=urllib.parse.quote)


def _web_openalex_url(query, limit, year_min=None):
    import urllib.parse
    params = [("search", query),
              ("per-page", str(_web_rows(limit))),
              ("mailto", _web_email())]
    if year_min:
        params.append(("filter", "from_publication_date:%d-01-01" % int(year_min)))
    return "https://api.openalex.org/works?" + urllib.parse.urlencode(
        params, quote_via=urllib.parse.quote)


def _web_arxiv_url(query, limit):
    """arXiv 的 search_query 用 `all:词+AND+all:词`：裸多词会被当成 OR/短语，召回噪音大。"""
    import urllib.parse
    terms = [t for t in re.split(r"\s+", str(query or "").strip()) if t][:8]
    if terms:
        sq = "+AND+".join("all:" + urllib.parse.quote(t, safe="") for t in terms)
    else:
        sq = "all:" + urllib.parse.quote(str(query or ""))
    return ("http://export.arxiv.org/api/query?search_query=%s&max_results=%d&sortBy=relevance"
            % (sq, _web_rows(limit)))


def _web_parse_crossref(payload):
    """Crossref /works → 归一条目。字段口径见 _web_crossref_url 的 select 列表。"""
    if not isinstance(payload, dict):
        raise RuntimeError("Crossref 响应不是 JSON 对象（%s）" % type(payload).__name__)
    msg = payload.get("message")
    if isinstance(msg, dict):
        items = msg.get("items") or []
    elif isinstance(payload.get("items"), list):
        items = payload["items"]                        # 兼容被外层裁过的测试/代理响应
    else:
        raise RuntimeError("Crossref 响应里没有 message.items：%s" % str(payload)[:120])
    if not isinstance(items, list):
        raise RuntimeError("Crossref message.items 不是数组（%s）" % type(items).__name__)
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        authors = []
        for a in it.get("author") or []:
            if not isinstance(a, dict):
                continue
            name = a.get("name") or " ".join(
                x for x in (a.get("given"), a.get("family")) if x)
            if name:
                authors.append(name)
        title = it.get("title")
        if isinstance(title, list):
            title = title[0] if title else ""
        venue = it.get("container-title")
        if isinstance(venue, list):
            venue = venue[0] if venue else ""
        year = None
        for key in ("issued", "published-online", "published-print", "published"):
            issued = it.get(key)
            if not isinstance(issued, dict):
                continue
            parts = issued.get("date-parts")
            if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
                year = parts[0][0]
                break
        item = _web_item(title=title, authors=authors, year=year, venue=venue,
                         doi=it.get("DOI"), url=it.get("URL"), abstract=it.get("abstract"),
                         source="crossref", oa_pdf=None,
                         citations=it.get("is-referenced-by-count"))
        if item:
            out.append(item)
    return out


def _web_openalex_abstract(inverted):
    """OpenAlex 的摘要是倒排索引 {词: [位置…]}，按位置拼回正常段落（否则摘要字段不可读）。"""
    if not isinstance(inverted, dict) or not inverted:
        return ""
    slots = {}
    for word, positions in inverted.items():
        for p in positions or []:
            try:
                slots[int(p)] = str(word)
            except (TypeError, ValueError):
                continue
    if not slots:
        return ""
    return " ".join(slots[i] for i in sorted(slots))


def _web_parse_openalex(payload):
    """OpenAlex /works → 归一条目；doi 去掉 doi.org 前缀，OA PDF 取 best_oa_location.pdf_url。"""
    if not isinstance(payload, dict):
        raise RuntimeError("OpenAlex 响应不是 JSON 对象（%s）" % type(payload).__name__)
    items = payload.get("results")
    if not isinstance(items, list):
        raise RuntimeError("OpenAlex 响应里没有 results 数组：%s" % str(payload)[:120])
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        authors = []
        for a in it.get("authorships") or []:
            if not isinstance(a, dict):
                continue
            name = ((a.get("author") or {}).get("display_name")
                    if isinstance(a.get("author"), dict) else None) or a.get("raw_author_name")
            if name:
                authors.append(name)
        loc = it.get("primary_location")
        loc = loc if isinstance(loc, dict) else {}
        src = loc.get("source")
        src = src if isinstance(src, dict) else {}
        best = it.get("best_oa_location")
        best = best if isinstance(best, dict) else {}
        oa = it.get("open_access")
        oa = oa if isinstance(oa, dict) else {}
        pdf = best.get("pdf_url") or ""
        if not pdf:
            cand = str(oa.get("oa_url") or "")
            # oa_url 经常是落地页：只有明确指向 .pdf 时才当 oa_pdf，别把 HTML 页喂给下载器
            if cand.lower().split("?")[0].endswith(".pdf"):
                pdf = cand
        item = _web_item(title=it.get("display_name") or it.get("title"),
                         authors=authors, year=it.get("publication_year"),
                         venue=src.get("display_name"), doi=it.get("doi"),
                         url=it.get("doi") or it.get("id"),
                         abstract=_web_openalex_abstract(it.get("abstract_inverted_index")),
                         source="openalex", oa_pdf=pdf,
                         citations=it.get("cited_by_count"))
        if item:
            out.append(item)
    return out


def _web_et_local(tag):
    return str(tag or "").rsplit("}", 1)[-1].lower()


def _web_et_child(elem, name):
    for c in list(elem):
        if _web_et_local(c.tag) == name:
            return c
    return None


def _web_et_children(elem, name):
    return [c for c in list(elem) if _web_et_local(c.tag) == name]


def _web_et_text(elem, name):
    c = _web_et_child(elem, name)
    return "" if c is None else (c.text or "")


def _web_parse_arxiv(xml_text):
    """arXiv Atom → 归一条目。按**本地名**匹配标签（不写死命名空间前缀），
    arXiv 换命名空间或测试桩用裸标签都不会解析成全空。"""
    from xml.etree import ElementTree as ET
    try:
        root = ET.fromstring(xml_text)
    except Exception as e:                                        # noqa: BLE001
        raise RuntimeError("arXiv Atom 解析失败（%s）：%s" % (type(e).__name__, str(xml_text)[:120]))
    # 根节点必须是 <feed>：反爬/维护页只要恰好是合法 XML（<html>…</html> 就是），
    # ET 不会报错，后续按 entry 找就是空——于是"被封"看起来像"网上没有这篇"。
    if _web_et_local(root.tag) != "feed":
        raise RuntimeError("arXiv 响应不是 Atom feed（root=%s）：%s"
                           % (_web_et_local(root.tag), str(xml_text)[:120]))
    out = []
    for entry in _web_et_children(root, "entry"):
        eid = _web_et_text(entry, "id").strip()
        title = _web_et_text(entry, "title")
        summary = _web_et_text(entry, "summary")
        # arXiv 用 200 + <feed> 里的 error entry 表示查询错误（id 含 /api/errors）。
        # 不识别它就会把错误页当成"0 条结果"，看上去像"网上没有这篇"。
        if "/api/errors" in eid or title.strip().lower() == "error":
            raise RuntimeError("arXiv API 返回错误：%s" % _web_clean(summary, 160))
        authors = [_web_et_text(a, "name") for a in _web_et_children(entry, "author")]
        pdf, alt = "", ""
        for link in _web_et_children(entry, "link"):
            if _web_et_local(link.tag) != "link":
                continue
            href = str(link.get("href") or "").strip()
            if not href:
                continue
            if not pdf and ((link.get("title") or "").strip().lower() == "pdf"
                            or "pdf" in (link.get("type") or "").lower()):
                pdf = href
            if not alt and (link.get("rel") or "") == "alternate":
                alt = href
        if not pdf and eid:
            pdf = re.sub(r"/abs/", "/pdf/", eid)      # 兜底：abs 链接换 pdf 路径
        year = _web_year(_web_et_text(entry, "published") or _web_et_text(entry, "updated"))
        venue = _web_clean(_web_et_text(entry, "journal_ref"), 160) or "arXiv"
        item = _web_item(title=title, authors=authors, year=year, venue=venue,
                         doi=_web_et_text(entry, "doi"), url=alt or eid,
                         abstract=summary, source="arxiv", oa_pdf=pdf, citations=None)
        if item:
            out.append(item)
    return out


def _web_fetch_source(source, query, limit, year_min, timeout):
    """单个源：拼 URL → 取字节/JSON → 解析成归一条目。抛异常 = 该源失败（由 caller 记 errors）。"""
    if source == "crossref":
        return _web_parse_crossref(_web_http_json(_web_crossref_url(query, limit, year_min),
                                                  timeout=timeout))
    if source == "openalex":
        return _web_parse_openalex(_web_http_json(_web_openalex_url(query, limit, year_min),
                                                  timeout=timeout))
    if source == "arxiv":
        return _web_parse_arxiv(_web_http_text(_web_arxiv_url(query, limit), timeout=timeout))
    raise ValueError("unknown source: %s" % source)


def _web_error_text(e):
    """错误文案：超时统一写成契约里的 "timed out"（否则是 URLError 一长串）。"""
    msg = str(e) or type(e).__name__
    low = msg.lower()
    if isinstance(e, (TimeoutError,)) or "timed out" in low or "timeout" in low:
        return "timed out"
    return ("%s: %s" % (type(e).__name__, msg))[:200]


# ---- 缓存 ----

def _web_cache_key(query, limit, sources, year_min, oa_only):
    """缓存键：query/limit/sources/year/open_access 全进 key（少一个就会返回错的结果集）。"""
    return json.dumps({"q": re.sub(r"\s+", " ", str(query or "").strip().lower()),
                       "n": int(limit), "s": list(sources),
                       "y": year_min, "oa": bool(oa_only)},
                      sort_keys=True, ensure_ascii=False)


def _web_cache_get(key):
    rec = _WEB_CACHE.get(key)
    if not rec:
        return None
    ttl = _web_cache_ttl()
    if ttl <= 0 or (time.time() - rec[0]) >= ttl:
        _WEB_CACHE.pop(key, None)
        return None
    _WEB_CACHE.move_to_end(key)
    return rec[1]


def _web_cache_put(key, payload):
    cap = _web_cache_max()
    if cap <= 0:
        _WEB_CACHE.clear()
        return
    _WEB_CACHE[key] = (time.time(), payload)
    _WEB_CACHE.move_to_end(key)
    while len(_WEB_CACHE) > cap:
        _WEB_CACHE.popitem(last=False)


# ---- 手工检索入口 ----

def _web_search_urls(query):
    """五个手工检索入口（全 URL 编码）。引擎自动检索被封/失败时，至少把入口给用户。"""
    import urllib.parse
    q = urllib.parse.quote_plus(str(query or "").strip())
    return {"scholar": "https://scholar.google.com/scholar?q=" + q,
            "pubmed": "https://pubmed.ncbi.nlm.nih.gov/?term=" + q,
            "arxiv": "https://arxiv.org/search/?searchtype=all&query=" + q,
            "crossref": "https://search.crossref.org/?q=" + q,
            "openalex": "https://openalex.org/works?search=" + q}


def _web_limit(value, default=5):
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        n = default
    return max(1, min(20, n))


def _web_sources(value):
    """来源归一 → (有序可用列表, 未知名字列表)。默认三源全查。"""
    if value is None:
        return list(WEB_SOURCES), []
    if isinstance(value, str):
        raw = re.split(r"[,\s;]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw = [str(v) for v in value]
    else:
        raw = []
    out, bad = [], []
    for name in raw:
        n = str(name or "").strip().lower()
        if not n:
            continue
        if n not in WEB_SOURCES:
            if n not in bad:
                bad.append(n)
            continue
        if n not in out:
            out.append(n)
    return out, bad


def cmd_websearch(req):
    """关键词网络检索：Crossref / OpenAlex / arXiv 三源聚合（只读公开元数据，不下载、不写库）。

    契约：reports/round-1.9-contract.md §10.2。要点：
      · **`ok` 只说"这次调用本身执行了没"**：只有空 query / 参数非法才 false。
        为什么不能把"网上没查到"也用 ok=false：宿主 perform() 遇到 ok!==true 直接抛错，
        模型就只看得到一句错误，契约里的 search_urls 兜底与"部分来源失败"渲染全到不了。
      · **`web_ok` 才是"网上到底有没有东西"**：有结果或至少一个源成功 = true；
        离线 / 全部源失败 = false（仍然 ok=true，带 errors + search_urls + 一条 error 说明）。
      · 去重 DOI 优先、否则归一标题；重复条目互补字段（见 _web_merge_into）；
      · 进程内 TTL 缓存，命中时 cached=true（ms 只算查缓存的时间）；
      · 缓存只存 web_ok=true 的结果：全失败/离线不落缓存，否则一次抖动会被钉死 5 分钟。
    """
    t0 = time.time()
    raw = req.get("query")
    if isinstance(raw, (list, tuple)):
        raw = " ".join(str(x) for x in raw if str(x).strip())
    query = re.sub(r"\s+", " ", str(raw or "").strip())[:400]
    if not query:
        return {"ok": False, "web_ok": False, "query": "", "results": [], "errors": [],
                "error": "query 必填：给 3–12 个关键词（与 kb_search 同口径）",
                "search_urls": _web_search_urls(""), "sources": []}
    limit = _web_limit(req.get("limit"))
    sources, unknown = _web_sources(req.get("sources"))
    year_min = _web_year(req.get("year_min")) or None
    oa_only = _web_truthy(req.get("open_access_only"))
    search_urls = _web_search_urls(query)
    if not sources:
        return {"ok": False, "web_ok": False, "query": query, "results": [], "errors": [],
                "error": "sources 里没有可用来源（支持：%s）" % " / ".join(WEB_SOURCES),
                "search_urls": search_urls, "sources": []}
    if _web_offline():
        flag = "KB_WEB_OFFLINE=1" if _web_truthy(os.environ.get("KB_WEB_OFFLINE")) else "KB_RAG_OFFLINE=1"
        msg = "离线模式（%s）：未发起任何网络检索" % flag
        # ok=true：这次调用确实按语义执行了（没联网是策略，不是失败）；web_ok=false 说明没拿到东西。
        return {"ok": True, "web_ok": False, "query": query, "results": [],
                "errors": [{"source": s, "error": msg} for s in sources],
                "error": msg + "；关闭该变量可重试，或用 search_urls 手动检索",
                "search_urls": search_urls, "sources": sources, "cached": False,
                "ms": round((time.time() - t0) * 1000)}
    key = _web_cache_key(query, limit, sources, year_min, oa_only)
    hit = _web_cache_get(key)
    if hit is not None:
        out = dict(hit)
        out["cached"] = True
        out["ms"] = round((time.time() - t0) * 1000)
        return out
    timeout = _web_timeout()
    per_source, errors, ok_sources = [], [], []
    for src in sources:
        try:
            items = _web_fetch_source(src, query, limit, year_min, timeout) or []
        except Exception as e:                                    # noqa: BLE001
            errors.append({"source": src, "error": _web_error_text(e)})
            continue
        ok_sources.append(src)
        per_source.append((src, items))
    for name in unknown:
        errors.append({"source": name, "error": "unknown source（支持：%s）" % " / ".join(WEB_SOURCES)})
    if not ok_sources:
        # 同上："所有源都挂了"是检索结果层面的坏消息，不是调用失败 —— 仍给 search_urls 让用户能手工找。
        return {"ok": True, "web_ok": False, "query": query, "results": [], "errors": errors,
                "error": "所有来源都失败：%s" % "；".join(
                    "%s=%s" % (e["source"], e["error"]) for e in errors)[:300],
                "search_urls": search_urls, "sources": sources, "cached": False,
                "ms": round((time.time() - t0) * 1000)}
    # 多取一些再截：过滤/去重会吃掉一部分，只取 limit 条可能凑不满。
    # 过滤放在**去重合并之后**：同一篇在 Crossref 里没 OA、在 OpenAlex 里有 OA PDF，
    # 先合并再过滤才能留下这篇；先过滤会把 Crossref 那份的期刊/作者/引用数一起丢掉。
    results = _web_filter(_web_collect(per_source, max(limit * 3, limit + 10)),
                          year_min, oa_only)[:limit]
    payload = {"ok": True, "web_ok": True, "query": query, "results": results,
               "errors": errors, "search_urls": search_urls, "sources": sources}
    _web_cache_put(key, payload)
    out = dict(payload)
    out["cached"] = False
    out["ms"] = round((time.time() - t0) * 1000)
    return out


# ---------------------------------------------------------------- 工作区状态文件

# 允许持久化的键与取值（插件侧会话默认值；写别的键一律忽略，避免状态文件变成杂物堆）
STATE_KEYS = {
    "scope": ("kb", "both", "web"),
    "depth": ("quick", "deep"),
    "strict": (True, False),
    "enabled": (True, False),
    "diligence": ("normal", "thorough"),
    # 答案格式预设（/kb format）：auto = 交给模型判断。白名单漏了它时，
    # 读写 state.json 都会把它丢掉 —— /kb format 看起来"设了但没生效"。
    "format": ("auto", "instant", "review", "method", "compare", "numeric",
               "timeline", "concept", "dispute", "derivation", "qa"),
}


def _state_path(kb_root):
    """<workspace>/.kb-rag/state.json —— 与 .kb 同级，用户可见、可手改、跨会话记住。"""
    return Path(resolve_kb_root(kb_root)).resolve().parent / ".kb-rag" / "state.json"


def cmd_state(req):
    """读写工作区状态文件。

    为什么由引擎代写：插件跑在宿主进程里、受 sandboxPolicy 约束，直接写文件不保险；
    引擎本来就在工作区里读写（.kb / .kb-jobs），这条路更干净。
    action: read（默认）/ write（带 state 对象）/ reset。
    """
    path = _state_path(req.get("kb_root"))
    cur = {}
    try:
        if path.is_file():
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                cur = {k: v for k, v in loaded.items() if k in STATE_KEYS or k == "throttle"}
    except Exception:
        cur = {}
    action = req.get("action") or "read"
    if action == "read":
        return {"ok": True, "path": str(path), "state": cur}
    if action == "reset":
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return {"ok": True, "path": str(path), "state": {}, "reset": True}
    if action == "write":
        patch = req.get("state") or {}
        if not isinstance(patch, dict):
            return {"ok": False, "error": "state 必须是对象"}
        rejected = []
        for k, v in patch.items():
            if k == "throttle":
                if isinstance(v, dict):
                    cur["throttle"] = v
                else:
                    rejected.append(k)
                continue
            allowed = STATE_KEYS.get(k)
            if allowed is None:
                rejected.append(k)
                continue
            if v not in allowed:
                rejected.append(k)
                continue
            cur[k] = v
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            return {"ok": False, "error": "写入失败 %s: %s" % (type(e).__name__, str(e)[:150])}
        return {"ok": True, "path": str(path), "state": cur,
                "rejected": rejected or None}
    return {"ok": False, "error": "unknown action: %s" % action}


# ------------------------------------------------- async ingest (MCP 60s 超时解药)

def _jobs_dir(kb_root):
    """后台任务目录（与 kb.sqlite 同级的 .kb-jobs/）。"""
    return Path(kb_root) / ".kb-jobs"


def _active_job_ids(kb_root):
    """未写出 result.json 且仍有新鲜进度的后台任务 id（用于拦截破坏性并发写）。"""
    jdir = _jobs_dir(kb_root)
    if not jdir.is_dir():
        return []
    now = time.time()
    active = []
    for jf in jdir.glob("*.job.json"):
        job_id = jf.name[:-len(".job.json")]
        if (jdir / (job_id + ".result.json")).exists():
            continue
        try:
            stamps = [jf.stat().st_mtime]
            pf = jdir / (job_id + ".progress.json")
            if pf.exists():
                stamps.append(pf.stat().st_mtime)
        except OSError:
            continue
        if now - max(stamps) <= _JOB_STALE_S:
            active.append(job_id)
    return sorted(active)


# job_id 由 uuid4().hex[:12] 生成：固定 12 位小写十六进制。查询入口据此校验，
# 阻止含路径分隔/.. 段的 job_id 目录穿越读取库外 JSON（cmd_status 用 job_id 拼文件路径）。
_JOB_ID_RE = None  # 惰性编译，避免 import 时开销


def _valid_job_id(job_id):
    import re
    global _JOB_ID_RE
    if _JOB_ID_RE is None:
        _JOB_ID_RE = re.compile(r"^[0-9a-f]{12}$")
    return bool(_JOB_ID_RE.match(job_id))


def cmd_ingest_async(req):
    """异步任务提交（ingest/zotero 通用）：fork 独立子进程跑任务，父进程立即返回 job_id。
    适用于 MCP/Kimi 等有单次调用超时（60s）的宿主：提交即返回，kb_status 轮询。
    注意：子进程与主进程并发写同一 kb.sqlite；任务期间同库的写命令会撞锁失败
    （读命令经逐文件 commit + 孤儿清理容错后可正常连接）。"""
    import subprocess, uuid
    kb_root = resolve_kb_root(req.get("kb_root"))
    command = req.get("command") or "ingest"          # 后台任务要执行的引擎命令
    job_id = uuid.uuid4().hex[:12]
    jdir = _jobs_dir(kb_root)
    try:
        jdir.mkdir(parents=True, exist_ok=True)
        job = {"id": job_id, "command": command, "payload": dict(req),
               "result_path": str(jdir / (job_id + ".result.json")),
               "progress_path": str(jdir / (job_id + ".progress.json"))}
        jf = jdir / (job_id + ".job.json")
        jf.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        script = os.path.abspath(sys.argv[0]) if (sys.argv and sys.argv[0]) else os.path.abspath(__file__)
        if not os.path.isfile(script):
            # 脚本路径不存在时直接失败并清掉 job 文件：否则 kb_status 会长期读到 running
            jf.unlink(missing_ok=True)
            return {"ok": False, "error": "后台任务启动失败：找不到引擎脚本 %s" % script}
        proc = subprocess.Popen([sys.executable, script, "run_job", str(jf)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # 启动校验：等一小段窗口再读退出码。原实现是 Popen 后**立刻** poll()，
        # 那基本抓不到失败——python.exe 即使只是"打开不存在的脚本"也要数十毫秒才退出，
        # 于是最可能的启动失败（路径/解释器错误）仍会留下永不结束的 running 任务。
        try:
            rc = proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            rc = None
        except Exception:
            rc = None
        if rc is not None:
            try:
                jf.unlink(missing_ok=True)
                (jdir / (job_id + ".progress.json")).unlink(missing_ok=True)
            except Exception:
                pass
            return {"ok": False, "job_id": job_id,
                    "error": "后台任务进程启动即退出（exit=%s）。请检查引擎脚本路径与 Python 环境。" % rc}
    except Exception as e:
        return {"ok": False, "error": "启动后台任务进程失败: %s: %s" % (type(e).__name__, e)}
    return {"ok": True, "job_id": job_id, "status": "running",
            "kb_root": str(Path(kb_root).resolve()),
            "note": "后台任务已启动（job_id=%s）。用 kb_status(job_id=...) 轮询进度；"
                    "宿主 60s 超时不影响后台任务。" % job_id}


def run_async_job(jobfile):
    """后台子进程入口：读 job 文件 -> 执行对应引擎命令（逐文件回写进度）-> 写结果文件。"""
    job = {}
    try:
        job = json.loads(Path(jobfile).read_text(encoding="utf-8"))
        payload = dict(job.get("payload") or {})
        payload["progress_path"] = job.get("progress_path")
        command = job.get("command") or "ingest"
        handler = {"ingest": cmd_ingest, "zotero": cmd_zotero}.get(command)
        if handler is None:
            raise ValueError("unknown async command: %s" % command)
        result = handler(payload)
        result.setdefault("ok", True)
        out = {"status": "done", "job_id": job.get("id"), "result": result}
    except Exception as e:
        out = {"status": "error", "job_id": job.get("id", "?"),
               "error": "%s: %s" % (type(e).__name__, e)}
    rp = job.get("result_path") if isinstance(job, dict) else None
    if not rp:
        # job 文件本身不可解析/无 result_path：无法告知轮询方，退而求其次
        # 在 job 文件旁写一个 error 结果，让 kb_status 至少能返回"任务失败"而非永久 running
        try:
            jf = Path(jobfile)
            rp = str(jf.with_name((job.get("id") if isinstance(job, dict) and job.get("id") else "unknown") + ".result.json"))
        except Exception:
            rp = None
    if rp:
        try:
            # 原子写：先写临时文件再 rename，避免 kb_status 读到半截 JSON
            tmp = rp + ".tmp"
            Path(tmp).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, rp)
        except Exception:
            pass
    return out


def cmd_status(req):
    """查询后台任务：done 时返回完整结果（totals + files 最近 20 条），running 时返回进度。"""
    job_id = (req.get("job_id") or "").strip()
    kb_root = resolve_kb_root(req.get("kb_root"))
    if not job_id:
        return {"ok": False, "error": "job_id 必填（来自 kb_ingest async_mode 或 ingest_async 的返回）"}
    if not _valid_job_id(job_id):
        return {"ok": False, "error": "job_id 非法（应为 12 位十六进制，来自 kb_ingest async_mode 的返回）"}
    jdir = _jobs_dir(kb_root)
    rp = jdir / (job_id + ".result.json")
    if rp.exists():
        try:
            data = json.loads(rp.read_text(encoding="utf-8"))
            resp = {"ok": True, "job_id": job_id, "status": data.get("status", "done")}
            if data.get("error"):
                resp["error"] = data["error"]
            if isinstance(data.get("result"), dict):
                resp["result"] = data["result"]
            # 已完结的任务：清理 job/progress 中间文件，避免 .kb-jobs 永久累积
            # （result.json 保留供后续 kb_status 读取，kb_clear 会一并清空目录）
            for suffix in (".job.json", ".progress.json"):
                try:
                    (jdir / (job_id + suffix)).unlink(missing_ok=True)
                except Exception:
                    pass
            return resp
        except Exception as e:
            return {"ok": False, "error": "读取任务结果失败: %s" % e}
    pp = jdir / (job_id + ".progress.json")
    prog = None
    if pp.exists():
        try:
            prog = json.loads(pp.read_text(encoding="utf-8"))
        except Exception:
            pass
    if (jdir / (job_id + ".job.json")).exists() or pp.exists():
        # 心跳近似：首个 progress 在首文件处理完后才写；若任务卡在模型加载/锁等环节
        # 会长时间零产出。job.json mtime 超过 1 小时仍无 result，视为可能崩溃/卡死。
        try:
            jf = jdir / (job_id + ".job.json")
            stamps = []
            if jf.exists():
                stamps.append(jf.stat().st_mtime)
            if pp.exists():
                stamps.append(pp.stat().st_mtime)
            if isinstance(prog, dict):
                try:
                    ts = float(prog.get("updated_at") or 0)
                except (TypeError, ValueError):
                    ts = 0.0
                if ts > 0:
                    stamps.append(ts)
            age_s = max(0.0, time.time() - max(stamps)) if stamps else 0.0
        except Exception:
            age_s = 0.0
        stale = age_s > _JOB_STALE_S
        note = ("任务运行中，请稍后重查（完成时返回 totals）"
                if not stale else
                "任务已超过 %s无进展，可能卡死或子进程已退出；可稍后再查，或检查任务日志后重试"
                % _fmt_age(_JOB_STALE_S))
        out = {"ok": True, "job_id": job_id, "status": "running", "progress": prog,
               "note": note}
        if stale:
            out["stale"] = True
            out["stale_after_s"] = _JOB_STALE_S
            out["last_activity_age_s"] = round(age_s, 1)
        return out
    return {"ok": True, "job_id": job_id, "status": "not_found",
            "note": "未找到该任务（job 目录: %s）" % jdir}


# ---------------------------------------------------------------- models（首次准备）
#
# 为什么单独做成两个命令：embed / rerank 的下载发生在 get_embedder() / get_reranker()
# 的**构造函数**里 —— 网慢时一次 kb_search 会静默挂住几分钟，宿主侧只能看到"没有输出"。
# 这里把"模型准备"变成可观测的动作，宿主才能在会话层画进度条、并把检索降级成关键词：
#   models          只读（**绝不加载模型**）：每个角色是否就绪、已占字节、进行中的下载
#   models_download 子进程里真下载：旁路线程每 0.5 s 把字节/百分比写进 progress JSON
#
# 进度文件位置由调用方给定（progress_dir），默认落在 <kb_root>/../.kb-rag/：
# 不放 .kb-jobs/ —— 那个目录会被 kb_clear 整片 glob 掉，下载进度不该跟着"清库"一起消失。

_MODEL_ROLES = ("embed", "rerank")
_MODEL_LABEL = {"embed": "嵌入模型", "rerank": "精排模型"}
# 进度条分母的兜底（拿不到 HF 文件清单时用；**不参与**"是否已下载"的判断）
_MODEL_BYTES_HINT = {"embed": 95 * 1024 * 1024, "rerank": 1100 * 1024 * 1024}
_MODEL_TOTAL_CACHE = {}
# 同一份权重的**其它封装**：仓库里有 safetensors 时这些都不需要（BGE 的 rerank 仓库
# 实测 safetensors 1.1 GB + onnx/model.onnx 1.1 GB 双份，不跳就白下 1.1 GB）。
# 仓库**没有** safetensors 时一个都不跳 —— 那种仓库可能只有 .bin 或只有 onnx。
_ALT_WEIGHT_SUFFIXES = (".bin", ".onnx", ".h5", ".msgpack", ".ot", ".ckpt", ".pt", ".pth")
_ALT_WEIGHT_DIRS = ("onnx/", "openvino/", "coreml/")
# 进度文件写着 running、但超过这么久没更新 → 写它的进程已经不在了（被杀/断电/关机）。
# 没有这道判据，一次被杀掉的下载会让 `models` **永远**报 downloading，首装卡片一直转圈。
_MODEL_PROGRESS_STALE_S = _env_float("KB_MODEL_PROGRESS_STALE_S", 120.0)


def _progress_is_stale(prog, path=None):
    """进度文件是不是"活的 running"（写它的进程还在）。

    时间戳优先用文件里的 `updated_at`；老版本进度文件没有这个字段（或写坏了）时退回
    **文件 mtime** —— 不能因为"少一个字段"就把正在跑的下载判成死的。
    两个来源都判不出来时返回 False（宁可显示"下载中"，也不要误报"已死"）。
    """
    if not isinstance(prog, dict) or prog.get("status") != "running":
        return False
    try:
        ts = float(prog.get("updated_at") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts <= 0 and path is not None:
        try:
            ts = Path(path).stat().st_mtime
        except OSError:
            ts = 0.0
    if ts <= 0:
        return False
    return (time.time() - ts) > _MODEL_PROGRESS_STALE_S


def _model_role_name(role):
    if role == "embed":
        return os.environ.get("KB_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
    if role == "rerank":
        return os.environ.get("KB_RERANK_MODEL", "BAAI/bge-reranker-base")
    raise ValueError("unknown model role: %r (embed / rerank)" % (role,))


def _model_repo_dir(name):
    """模型在磁盘上的目录：本地路径就是它自己，HF 仓库是 models--org--name。"""
    raw = str(name or "")
    local = Path(os.path.expanduser(raw))
    if raw and local.is_dir():
        return local
    return _hf_cache_root() / ("models--" + raw.replace("/", "--"))


def _dir_bytes(path, cap=None):
    """目录内真实字节数（跟随链接、按 realpath 去重）。

    Linux/macOS 的 HF 缓存靠 symlink 把 snapshots/ 指向 blobs/，Windows 上是实体文件；
    两边都按 realpath 去重，避免同一份权重被算两遍。cap 用于一次遍历的耗时上限。
    """
    seen = set()
    total = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(str(path)):
            for fn in filenames:
                fp = os.path.join(dirpath, fn)
                try:
                    real = os.path.realpath(fp)
                    if real in seen:
                        continue
                    seen.add(real)
                    total += os.path.getsize(real)
                except OSError:
                    continue
                if cap is not None and total >= cap:
                    return total
    except OSError:
        pass
    return total


def _model_progress_dir(kb_root, explicit=None):
    if explicit:
        return Path(explicit)
    return _state_path(kb_root).parent


def _model_progress_file(kb_root, role, explicit=None):
    return _model_progress_dir(kb_root, explicit) / ("models-%s.progress.json" % role)


def _atomic_write_json(path, obj, indent=None):
    """临时文件 + rename：轮询方永远读不到半截 JSON。返回是否写成功。"""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(p) + ".tmp"
        Path(tmp).write_text(json.dumps(obj, ensure_ascii=False, indent=indent), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def _read_json_quiet(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def _quick_doc_count(kb_root):
    """库里已有多少篇（"是不是首次入库"的判据）。没有库 → 0，读不动 → None；绝不建库。"""
    try:
        p = Path(resolve_kb_root(kb_root)) / "kb.sqlite"
        if not p.is_file():
            return 0
        db = sqlite3.connect("file:%s?mode=ro" % p.as_posix(), uri=True, timeout=0.5)
        try:
            return int(db.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
        finally:
            db.close()
    except Exception:
        return None


def _model_repo_files(name, mirror=None, timeout=None):
    """仓库文件清单 [(rfilename, size)]；拿不到返回 None。

    走 HF 兼容的 HTTP API（镜像同样实现），**不用 HfApi**：hub 的 requests 有自己的重试与
    20 s 级超时，而这里只是要给进度条一个分母 —— 6 s 拿不到就退回体积提示值，不该让
    "开始下载"先卡在一次可选的元数据请求上（本机实测直连 huggingface.co 正好是 20 s 超时）。

    默认先问镜像：分母只是提示性数据，走"这次真会用"的那条线路更省事。
    """
    import urllib.parse
    import urllib.request
    m = str(mirror or "auto").strip().lower()
    first = _HF_DIRECT_ENDPOINT if m in ("hf", "direct", "huggingface") else _HF_MIRROR
    endpoints = []
    for ep in (first, _HF_MIRROR, _HF_DIRECT_ENDPOINT):
        if ep and ep.rstrip("/") not in [e.rstrip("/") for e in endpoints]:
            endpoints.append(ep)
    t = _env_float("KB_MODEL_TOTAL_TIMEOUT", 6.0) if timeout is None else float(timeout)
    for ep in endpoints:
        try:
            url = (ep.rstrip("/") + "/api/models/"
                   + urllib.parse.quote(str(name), safe="/") + "?blobs=true")
            req = urllib.request.Request(url, headers={"User-Agent": "kb-rag/" + VERSION})
            with urllib.request.urlopen(req, timeout=t) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            out = []
            for sib in (data.get("siblings") or []):
                if not isinstance(sib, dict):
                    continue
                rf = str(sib.get("rfilename") or "")
                if not rf:
                    continue
                try:
                    size = int(sib.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                out.append((rf, size))
            if out:
                return out
        except Exception:                                      # noqa: BLE001 —— 换个 endpoint 再试
            continue
    return None


def _model_download_plan(files):
    """文件清单 → 这次**真要下**哪些文件、共多少字节。

    同一份权重常以多种封装并存：bge-small-zh 是 safetensors + pytorch_model.bin（95 MB + 95 MB），
    bge-reranker-base 是 safetensors 1.1 GB + onnx/model.onnx 1.1 GB。仓库有 safetensors 时，
    其余权重格式全是冗余 —— 跳过它们，首次安装体积直接减半。

    仓库**没有** safetensors 时一个权重都不跳（那种仓库可能只有 .bin 或只有 onnx，
    跳了就一行权重都下不到）。返回 None 表示清单拿不到（调用方退回提示值、不传 ignore）。
    """
    if files is None:
        return None
    names = [(str(rf), int(sz or 0)) for rf, sz in files]
    has_st = any(rf.lower().endswith(".safetensors") for rf, _sz in names)
    skip, total = [], 0
    for rf, sz in names:
        low = rf.lower()
        base = low.rsplit("/", 1)[-1]
        if base in (".gitattributes", ".gitignore") or base.endswith(".md"):
            skip.append(rf)
            continue
        if has_st and (low.startswith(_ALT_WEIGHT_DIRS) or base.endswith(_ALT_WEIGHT_SUFFIXES)):
            skip.append(rf)
            continue
        total += max(0, sz)
    return {"total": total, "skip": skip, "safetensors": has_st, "files": len(names)}


def _model_total_bytes(role, name, plan=None):
    """进度条分母：优先用清单里"这次要下"的字节和，拿不到退回体积提示值。

    `_MODEL_TOTAL_CACHE` 只缓存提示值这一档（清单每次下载都重新问：仓库会更新，
    缓存住旧清单会让分母永远偏小）。
    """
    if plan is not None and int(plan.get("total") or 0) > 0:
        return int(plan["total"])
    key = (role, name)
    if plan is None and key in _MODEL_TOTAL_CACHE:
        return _MODEL_TOTAL_CACHE[key]
    total = int(_MODEL_BYTES_HINT.get(role, 0))
    if plan is None:
        _MODEL_TOTAL_CACHE[key] = total
    return total


def cmd_models(req):
    """只读体检：每个模型角色是否就绪、占多少字节、有没有进行中的下载。

    刻意**不调用** get_embedder() / get_reranker()：那两个函数会触发下载，
    "查一下状态"变成"开始下 1.1 GB"是最糟的副作用（cmd_stats 也是同样的取舍）。"""
    kb_root = resolve_kb_root(req.get("kb_root"))
    progress_dir = req.get("progress_dir")
    roles = {}
    missing_bytes = 0
    downloading = []
    for role in _MODEL_ROLES:
        name = _model_role_name(role)
        cache = _model_cache_state(name)
        repo_dir = _model_repo_dir(name)
        pfile = _model_progress_file(kb_root, role, progress_dir)
        prog = _read_json_quiet(pfile)
        stale = _progress_is_stale(prog, pfile)
        entry = {
            "role": role,
            "label": _MODEL_LABEL[role],
            "name": name,
            "ready": bool(cache.get("installed")),
            "partial": bool(cache.get("partial")),
            "source": cache.get("source"),
            "cache_dir": cache.get("cache_dir"),
            # 已占字节：进度条的分子。目录遍历带上限，误指到大盘目录也不会拖慢本命令。
            "bytes": _dir_bytes(repo_dir, cap=64 * 1024 * 1024 * 1024),
            "bytes_hint": _MODEL_BYTES_HINT.get(role, 0),
            "progress": prog if isinstance(prog, dict) else None,
            # 残留的 running 帧：文件在、但写它的进程已经没了 → 不能当"正在下载"
            "progress_stale": stale,
        }
        if entry["ready"]:
            entry["state"] = "ready"
        elif isinstance(prog, dict) and prog.get("status") == "running" and not stale:
            entry["state"] = "downloading"
            downloading.append(role)
        elif entry["partial"]:
            entry["state"] = "partial"
        else:
            entry["state"] = "missing"
        if stale and not entry["ready"]:
            entry["stalled"] = True      # 上次下载没跑完（或被杀）：提示可以重试
        if not entry["ready"]:
            total = 0
            if isinstance(prog, dict) and prog.get("total_bytes"):
                total = int(prog["total_bytes"])
            entry["total_bytes"] = total or _MODEL_BYTES_HINT.get(role, 0)
            missing_bytes += entry["total_bytes"]
        roles[role] = entry
    return {
        "ok": True,
        "hf_cache": str(_hf_cache_root()),
        "progress_dir": str(_model_progress_dir(kb_root, progress_dir)),
        "roles": roles,
        "ready": roles["embed"]["ready"],
        "first_run": not roles["embed"]["ready"],
        "missing_bytes": missing_bytes,
        "downloading": downloading,
        "docs": _quick_doc_count(kb_root),
    }


def _snapshot_download_role(name, repo_dir, total, emit, ignore=None):
    """跑一次 snapshot_download，边跑边把字节数写进进度。返回错误字符串或 None。

    只下文件、不加载模型：下载子进程不该为了"确认能加载"再吃几百 MB 内存。
    断点续传靠 blobs/*.incomplete 天然成立 —— 绝不传 force_download。

    `ignore` 来自 `_model_download_plan`：有 safetensors 时跳过 *.bin（体积直接减半）。
    `cache_dir` 显式给 `_hf_cache_root()`：进度是按 `_model_repo_dir()` 量的，两者必须同一个目录；
    HF_HOME/HF_HUB_CACHE 是在 hub import **之后**改的话，hub 的默认值不会跟着变。
    """
    import threading
    box = {}

    def worker():
        try:
            from huggingface_hub import snapshot_download
            kw = {"repo_id": name, "cache_dir": str(_hf_cache_root())}
            if ignore:
                kw["ignore_patterns"] = list(ignore)
            box["path"] = snapshot_download(**kw)
        except Exception as e:
            box["error"] = "%s: %s" % (type(e).__name__, e)

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    last, last_emit = -1, 0.0
    # 上限给 20% + 16 MB 余量：旧实现用 total*1.02，一旦实际仓库比清单略大，bytes 就顶在
    # 上限不动，长下载看起来像卡死（收尾 verify 才跳到真实字节）。
    cap = int(total * 1.2) + (16 << 20) if total else None
    while th.is_alive():
        time.sleep(0.5)
        try:
            got = _dir_bytes(repo_dir, cap=cap)
        except Exception:
            got = 0
        now = time.time()
        # 字节不变也每 2 s 写一帧心跳：下载落在 .incomplete/校验阶段时字节是停的，
        # 只有 updated_at 在动，宿主/排障才能区分"慢"和"死了"。
        if got != last or (now - last_emit) >= 2.0:
            last, last_emit = got, now
            emit(bytes=got)
    th.join(timeout=2)
    if box.get("error"):
        return str(box["error"])[:400]
    emit(phase="verify", bytes=_dir_bytes(repo_dir))
    return None


def _download_model_role(role, kb_root, progress_dir, mirror):
    """一个角色的真实下载：snapshot_download 拉文件，旁路线程写进度。

    顺序（对应实测 100 s 里前 20 s 的浪费）：
      ① 进度文件**第一帧立刻落盘**（phase=probe）—— 否则"开始下载"前先卡一次元数据请求；
      ② 已经完整落盘 → 直接收尾（重跑 = 幂等，不再联网）；
      ③ 问文件清单（镜像优先、6 s 上限）→ 算出"这次要下多少字节" + 跳过 *.bin；
      ④ 探针/镜像语义决定尝试顺序（auto + 直连不可达 → 直接镜像）。
    """
    name = _model_role_name(role)
    repo_dir = _model_repo_dir(name)
    pfile = _model_progress_file(kb_root, role, progress_dir)
    started = time.time()
    state = {
        "status": "running", "role": role, "model": name, "label": _MODEL_LABEL[role],
        "bytes": _dir_bytes(repo_dir), "total_bytes": int(_MODEL_BYTES_HINT.get(role, 0)),
        "percent": 0, "phase": "probe", "attempt": None, "mirror": str(mirror or "auto"),
        "pid": os.getpid(), "started_at": started, "updated_at": started,
    }

    def emit(**patch):
        state.update(patch)
        state["updated_at"] = time.time()
        state["elapsed_ms"] = int((state["updated_at"] - started) * 1000)
        got = int(state.get("bytes") or 0)
        want = int(state.get("total_bytes") or 0)
        pct = int(got * 100.0 / want) if want > 0 else 0
        if state.get("status") == "running":
            state["percent"] = max(0, min(99, pct))
        elif state.get("ready"):
            state["percent"] = 100
        _atomic_write_json(pfile, state)

    def result(error):
        return {
            "role": role, "model": name, "ready": bool(state.get("ready")),
            "status": state["status"], "bytes": state.get("bytes"),
            "total_bytes": state.get("total_bytes"), "error": error,
            "cache_dir": str(repo_dir), "elapsed_ms": state.get("elapsed_ms"),
            "attempt": state.get("attempt"), "mirror": state.get("mirror"),
            "probe": state.get("probe"), "skipped_files": state.get("skipped_files"),
        }

    emit()                                   # ① 第一帧：宿主立刻有东西可显示
    _ensure_hf_download_timeout()
    if _model_cache_state(name).get("installed"):          # ② 已完成：幂等收尾
        emit(status="done", phase="ready", ready=True, percent=100,
             bytes=_dir_bytes(repo_dir), cache_path=str(repo_dir))
        return result(None)

    files = _model_repo_files(name, mirror)                 # ③ 清单（镜像优先，6 s 上限）
    plan = _model_download_plan(files)
    total = _model_total_bytes(role, name, plan)
    if plan:
        emit(total_bytes=total, skipped_files=len(plan.get("skip") or []),
             safetensors=bool(plan.get("safetensors")))
    else:
        emit(total_bytes=total, note="拿不到仓库文件清单，按体积提示值估进度")
    ignore = list(plan["skip"]) if plan and plan.get("skip") else None

    attempts, chain_note, probe_state = _hf_download_chain(mirror)       # ④ 线路
    emit(phase="download", probe=probe_state, note=chain_note)
    error = None
    for attempt in attempts:
        if attempt == "cn":
            _apply_hf_mirror()
        else:
            _restore_hf_endpoint()
        emit(phase="download", attempt=attempt, error=None)
        error = _snapshot_download_role(name, repo_dir, total, emit, ignore=ignore)
        if error is None:
            break
    ready = bool(_model_cache_state(name).get("installed"))
    if ready:
        emit(status="done", phase="ready", ready=True, error=None,
             bytes=_dir_bytes(repo_dir), cache_path=str(repo_dir))
    else:
        err = (error or "下载结束但缓存校验未通过（config/权重不全）")[:300]
        if "hf-mirror" not in err:
            err += "；直连不通可设 KB_HF_MIRROR_FIRST=1（或 HF_ENDPOINT=https://hf-mirror.com）后重试"
        emit(status="error", phase="error", ready=False, error=err[:400])
        error = err
    return result(error)


def cmd_models_download(req):
    """下载模型文件（可多角色）。由 main() 的 models_download argv 分支驱动。

    为什么 argv 而不是 stdin JSON：main() 会把 stdin 读到 EOF，父进程保持管道打开会挂。
    """
    kb_root = resolve_kb_root(req.get("kb_root"))
    progress_dir = req.get("progress_dir")
    mirror_raw = req.get("mirror")
    mirror = str(mirror_raw if mirror_raw is not None else "auto").strip().lower()
    # roles 语义：没传（None）→ 默认 embed；显式 []/"" → 校验失败（"这次不下任何角色"是
    # 调用方的错误，不能静默变成"下 embed"）；字符串按分隔符切；未知名字要**点名**报错。
    raw_roles = req.get("roles")
    if raw_roles is None:
        wanted = ["embed"]
    elif isinstance(raw_roles, str):
        wanted = [r.strip() for r in re.split(r"[,;\s]+", raw_roles) if r.strip()]
    elif isinstance(raw_roles, (list, tuple)):
        wanted = [str(r).strip() for r in raw_roles if str(r).strip()]
    else:
        return {"ok": False, "error": "roles 只能是数组或字符串（embed / rerank）"}
    if not wanted:
        return {"ok": False, "error": "roles 为空：这次没有要下载的模型（embed / rerank 至少给一个）"}
    bad = sorted({r for r in wanted if r not in _MODEL_ROLES})
    if bad:
        return {"ok": False, "error": "未知模型角色：%s（只支持 embed / rerank）" % "、".join(bad)}
    roles = []
    for r in wanted:                       # 去重保序：["embed","embed"] 不该下两遍
        if r not in roles:
            roles.append(r)
    attempts, chain_note, probe_state = _hf_download_chain(mirror)
    out = {"ok": True, "roles": {}, "mirror": mirror, "attempts": attempts,
           "mirror_note": chain_note, "probe": probe_state}
    for role in roles:
        try:
            out["roles"][role] = _download_model_role(role, kb_root, progress_dir, mirror)
        except Exception as e:
            out["roles"][role] = {"role": role, "model": _model_role_name(role),
                                  "ready": False, "status": "error",
                                  "total_bytes": int(_MODEL_BYTES_HINT.get(role, 0)),
                                  "error": "%s: %s" % (type(e).__name__, e)}
    out["ok"] = all(bool(r.get("ready")) for r in out["roles"].values())
    out["hf_cache"] = str(_hf_cache_root())
    return out


# ---------------------------------------------------------------- serve


# ---------------------------------------------------------------- 文献目录树（PDF 管理）
# 为什么要有它：下载/入库之后 PDF 仍散在 ~/.kb-rag/downloads/{landing,unpaywall,arxiv}/<年>/…，
# 用户要的是"按领域分的文件夹树"——打开资源管理器就能看出自己有哪些方向、每个方向几篇。
# 分类只用**已有元数据 + 正文关键词**（离线、确定性、可复现、不调模型）：同一个库跑两次结果一样，
# 新增一篇只新增一个文件，可以 diff、可以进版本库。判不出来的进 00-uncategorized，绝不硬猜。
#
# 四条硬规矩（2026-12-10 按只读审查的必修项加固，改这里前先读一遍）：
#   ① prune 绝不删"唯一副本"：源 PDF 已不在时，树里那份可能是最后一copy → 保留；
#   ② 任何拼进路径的字符串（领域/子领域/文件名）都要过 _lib_slug/_lib_safe，并校验仍在 target 内；
#   ③ 绝不覆盖用户在 target 里的同名文件：冲突就加序号，冲突记录进 skipped；
#   ④ plan / stats 是**只读**：用只读连接开库，库不存在就报错，不替你造一个空库。

UNCATEGORIZED = "00-uncategorized"
LIBRARY_STATE = ".library-state.json"
LIBRARY_FILES_CAP = 500          # 响应里回显的明细上限（再多用 index.csv）
LIBRARY_SKIP_CAP = 200           # skipped 明细上限（真实库几千条时响应会爆）

# 不内置任何领域分类表或关键词。
# kb_library 的自动归类必须由用户在 <kb_root>/taxonomy.json 里显式提供自己的领域表；
# 没有该文件（或文件无效）时分类表为空，所有文献进 00-uncategorized，不做猜测。
# 为什么：写死一套关键词只对某一类文献库有效，会把别人的库分错，也会把维护者的
# 研究方向/文献分类泄露到公开代码里（2026-12-20 用户报告的隐私问题）。
DEFAULT_TAXONOMY = {}

# 这些短词只在**词边界**上算命中：`led` ⊂ controlled、`tem` ⊂ system、`gate` ⊂ aggregate
# 曾把 15% 的论文分错领域（185 篇里 27 篇，实测）。ASCII 关键词统一走词边界匹配。
_LIB_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9 ._/+\-]*$")

# 短词/缩写一律走词边界：`led` ⊂ controlled、`tem` ⊂ system、`gate` ⊂ aggregate、
# `hall` ⊂ shallow、`tile` ⊂ volatile —— 这几个纯子串匹配曾把 185 篇里 27 篇（15%）分错领域。
# 长词（词干）仍按子串匹配：分类表是**词干表**，让长词干命中它的派生词是刻意的召回设计。
_LIB_EXACT_TOKENS = {
    "led", "tem", "gate", "hall", "tile", "ald", "mbe", "fet", "pld", "afm", "xps",
    "xrd", "stem", "squid", "vsm", "moke", "cvd", "moire", "catalyst", "oxide",
}


def _lib_hit(keyword, haystack):
    """关键词命中判定。

    · 非 ASCII（中文）→ 子串；
    · 多词短语（"chemical vapo" 这类刻意前缀）→ 子串；
    · 短词/缩写（≤3 字符或 _LIB_EXACT_TOKENS）→ **词边界**，防 controlled⊃led；
    · 其余英文词干 → 子串（长词干命中其派生词是刻意的）。
    """
    k = str(keyword or "").strip().lower()
    if not k:
        return False
    if not _LIB_TOKEN_RE.match(k) or " " in k:
        return k in haystack
    if len(k) <= 3 or k in _LIB_EXACT_TOKENS:
        return re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", haystack) is not None
    return k in haystack


_RESERVED_WIN = ({"con", "prn", "aux", "nul"}
                 | {"com%d" % i for i in range(1, 10)}
                 | {"lpt%d" % i for i in range(1, 10)})


def _lib_slug(text, fallback="general", cap=60):
    """把任意字符串变成**可安全拼进路径**的单段名字。

    拒绝：空、`.`/`..`、含分隔符、盘符开头、UNC、Windows 保留名（CON/NUL/COM1…）、超长。
    任何一条不满足都退回 fallback（而不是拼出一个会逃出 target 的路径）。
    """
    s = str(text or "").strip()
    s = _BAD_CHARS.sub("_", s)
    s = re.sub(r"\s+", "-", s).strip("-_ .")
    if not s or s in (".", "..") or "/" in s or "\\" in s:
        return fallback
    if re.match(r"^[A-Za-z]:", s) or s.startswith("\\\\") or ":" in s:
        return fallback
    if s.split(".")[0].lower() in _RESERVED_WIN:
        return fallback
    if s.isascii():
        s = s.lower()                       # Windows 文件系统不区分大小写：2D-MATERIALS 与 2d-materials 必须同一领域
    return (s[:cap].strip("-_ .") or fallback)


def _lib_within(target, rel):
    """把 state/rel 里的相对路径解析成 target 内的绝对路径；越界返回 None。

    `.library-state.json` 是磁盘上的文件，用户可以改、也可能被写到一半——
    它里面的相对路径**不可信**：`../x` 必须在这里被拦下，否则 prune 会删到 target 外。
    """
    try:
        root = Path(target).resolve()
        p = (root / str(rel).replace("\\", "/")).resolve()
    except (OSError, ValueError):
        return None
    try:
        if os.path.commonpath([str(root), str(p)]) != str(root):
            return None
    except ValueError:
        return None
    return p


def _library_open_ro(kb_root):
    """**只读**打开库（plan / stats 用）。库不存在就报错，绝不顺手建一个空库。

    以前 plan 走 connect()：它会 mkdir + 建表 + 迁移（`connect` 的既定行为），
    于是"库根打错一个字"的后果是"生成了一个空库并回报 0 篇"——用户以为库丢了。
    """
    kb_path = Path(resolve_kb_root(kb_root))
    db_path = kb_path / "kb.sqlite"
    if not db_path.is_file():
        raise FileNotFoundError(
            "找不到知识库：%s（kb_root=%s）。plan/stats/build 都不会替你创建空库，先确认库根。"
            % (db_path, kb_path.resolve()))
    # sqlite URI 里的路径必须百分号编码：Windows 下 `#` / `%` 是合法目录名，裸拼会被当
    # fragment / 转义序列（实测：能 build、不能 plan）。timeout=1 让"库被占用"快速失败，
    # 而不是白等 5–7 s 再抛英文 database is locked。
    from urllib.parse import quote
    uri = "file:%s?mode=ro" % quote(db_path.as_posix(), safe="/:")
    con = sqlite3.connect(uri, uri=True, timeout=1.0)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        pass
    return con


def _library_taxonomy_checked(kb_root):
    """读取用户 taxonomy.json，返回 (tax, warnings)；坏配置不阻断构建但必须可解释。

    与旧版相比不静默吞错误：JSON 语法错误、顶层/子领域结构不对、`subdomains` 值不是
    list（旧代码会把 "abcdef" 逐字符拆成关键词）以及 `keywords` 不是 list 都会记录 warning。
    """
    tax = {}
    warnings = []
    path = Path(resolve_kb_root(kb_root)) / "taxonomy.json"
    if not path.is_file():
        return tax, warnings
    try:
        user = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:                                  # noqa: BLE001
        return {}, ["taxonomy.json 无法解析，已按未配置分类表处理：%s: %s" % (type(exc).__name__, exc)]
    if not isinstance(user, dict):
        return {}, ["taxonomy.json 顶层必须是 JSON 对象（domain -> 配置），已按未配置分类表处理"]
    for dom, spec in user.items():
        if not isinstance(spec, dict):
            warnings.append("taxonomy.json 的领域 %r 配置不是对象，已忽略" % (dom,))
            continue
        key = _lib_slug(dom, "custom")
        cur = tax.setdefault(key, {"label": key, "keywords": [], "subdomains": {}})
        if isinstance(spec.get("label"), str) and spec["label"].strip():
            cur["label"] = spec["label"]
        if "keywords" in spec:
            kws = spec.get("keywords")
            if isinstance(kws, list):
                cur["keywords"] = [str(k).lower() for k in kws if str(k).strip()]
            else:
                warnings.append("taxonomy.json 的领域 %r 的 keywords 必须是数组，已忽略该字段" % (dom,))
        if "subdomains" in spec:
            subs = spec.get("subdomains")
            if not isinstance(subs, dict):
                warnings.append("taxonomy.json 的领域 %r 的 subdomains 必须是对象，已忽略该字段" % (dom,))
            else:
                clean_subs = {}
                for sub, values in subs.items():
                    if not isinstance(values, list):
                        warnings.append("taxonomy.json 的领域 %r 的子领域 %r 的值必须是数组，已忽略该子领域" % (dom, sub))
                        continue
                    clean_subs[_lib_slug(sub, "general")] = [str(x).lower() for x in values if str(x).strip()]
                cur.setdefault("subdomains", {}).update(clean_subs)
    return tax, warnings


def _library_taxonomy(kb_root):
    """只读用户自己的 `<kb_root>/taxonomy.json`；不合并任何内置分类表。"""
    tax, _warnings = _library_taxonomy_checked(kb_root)
    return tax


def _library_body_text(db, doc_id, limit=6000):
    """取这篇文档权重最高的若干块拼成分类用正文（不参与回答，只喂关键词打分）。"""
    try:
        rows = db.execute(
            "SELECT text FROM chunks WHERE doc_id=? AND COALESCE(weight,0)>0 "
            "ORDER BY weight DESC, seq LIMIT 8", (doc_id,)).fetchall()
    except Exception:                                         # noqa: BLE001
        return ""
    return " ".join(str(r["text"] or "") for r in rows)[:limit]


def _library_classify(row, body, taxonomy, min_score=3):
    """返回 (domain, subdomain, score, hits)。

    打分是刻意的粗粒度：标题命中 ×3、期刊 ×2、正文 ×1（同一关键词只计一次），
    命中判定走 _lib_hit（ASCII 词边界，避免 controlled⊃led 这类误判）。
    低于 min_score 一律进 00-uncategorized —— 误分类比不分类更贵。
    """
    title = (row["title"] or "").lower()
    journal = (row["journal"] or "").lower()
    text = body.lower()
    best = None
    for dom, spec in taxonomy.items():
        score = 0
        hits = []
        for kw in spec.get("keywords") or []:
            if _lib_hit(kw, title):
                score += 3
            elif _lib_hit(kw, journal):
                score += 2
            elif _lib_hit(kw, text):
                score += 1
            else:
                continue
            hits.append(str(kw))
        if score <= 0:
            continue
        if best is None or score > best[1]:
            best = (dom, score, hits)
    if best is None or best[1] < min_score:
        return UNCATEGORIZED, "general", (best[1] if best else 0), (best[2] if best else [])

    dom = best[0]
    sub = "general"
    sub_best = 0
    for name, kws in (taxonomy[dom].get("subdomains") or {}).items():
        s = 0
        for kw in kws:
            if _lib_hit(kw, title):
                s += 3
            elif _lib_hit(kw, text):
                s += 1
        if s > sub_best:
            sub_best = s
            sub = name
    return dom, sub, best[1], best[2] or []


_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_FORMULA_LEAD = re.compile(r"^[=+\-@\t\r]")


def _lib_safe(text, cap=110):
    s = _BAD_CHARS.sub("_", str(text or "")).strip().strip(". ")
    s = re.sub(r"\s+", " ", s)
    return (s[:cap].rstrip(". ") or "untitled")


def _lib_first_author(authors):
    a = str(authors or "").strip()
    if not a:
        return "Unknown"
    first = re.split(r"[,;]", a)[0].strip()
    if not first:
        return "Unknown"
    if re.search(r"[\u4e00-\u9fff]", first):
        return first
    parts = [p for p in re.split(r"\s+", first) if p]
    return parts[-1] if parts else "Unknown"


def _lib_filename(row):
    """`<第一作者姓> <年> - <标题>.pdf`；总文件名（含 .pdf）不超过 150 字符，按词边界截断。"""
    # 作者字段同样来自外部元数据，必须和标题一样过字符消毒：`/`、`\` 会把树压成 4 段，
    # `:` 在 NTFS 上会写成数据流（文件"消失"），`<>` 直接落位失败。
    author = _lib_safe(_lib_first_author(row["authors"]), 40)
    year = row["year"] if row["year"] else "n.d."
    title = _BAD_CHARS.sub("_", str(row["title"] or "")).strip()
    stem_head = "%s %s" % (author, year)
    full = re.sub(r"\s+", " ", (stem_head + (" - " + title if title else ""))).strip(". ")
    max_stem = 150 - len(".pdf")
    if len(full) > max_stem:
        cut = full[:max_stem]
        space = cut.rfind(" ")
        full = (cut[:space] if space > 0 else cut).rstrip(" .-")
        if not full:
            full = cut.rstrip(" .-")
    return (full or "untitled") + ".pdf"


def _lib_csv_cell(value):
    """CSV 公式注入防护：以 = + - @ 开头的文本前加单引号（Excel/WPS 会当文本）。

    标题、作者、命中关键词都是外部内容（PDF 元数据 / 别人的论文），
    直接落进 CSV 就等于把一个可执行的公式交给 Excel。
    """
    s = "" if value is None else str(value)
    if s and _FORMULA_LEAD.match(s):
        return "'" + s
    return s


def _library_place(src, dst, mode):
    """把源 PDF 落到目标树，返回实际使用的方式。

    · dst 已存在且与 src 同一 inode → 什么都不做（幂等重建）；
    · dst 已存在但不是同一个文件 → 抛 FileExistsError，由调用方改名重试
      （**绝不静默覆盖**用户在 target 里放的同名文件）；
    · hardlink 优先（同卷零拷贝），跨卷/文件系统不支持时退 copy。
    """
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except FileExistsError as exc:
        # 上级目录被同名"文件"占住：这不是"目标文件名冲突"，改名重试 11 次也不会好，
        # 直接当落位失败上报（带可读原因），别让用户看到循环改名。
        raise OSError("上级目录被同名文件占用：%s" % dst.parent) from exc
    if dst.exists() or dst.is_symlink():
        try:
            if os.path.samefile(src, dst):
                return "hardlink" if os.stat(dst).st_nlink >= 2 else mode
        except OSError:
            pass
        # 内容相同也算幂等：copy 模式（含跨盘 hardlink→copy 回退）下目标与源不同 inode，
        # 旧实现每次都判"冲突"→ 改名 (conflict N) → prune，文件名每轮翻转、prune:false 时
        # 每轮多一份全量拷贝。按内容判定后，重复 build 不再改名。
        try:
            if (Path(dst).is_file() and not Path(dst).is_symlink() and Path(src).is_file()
                    and Path(dst).stat().st_size == Path(src).stat().st_size):
                h1 = hashlib.sha256(Path(src).read_bytes()).hexdigest()
                h2 = hashlib.sha256(Path(dst).read_bytes()).hexdigest()
                if h1 == h2:
                    return "copy"
        except OSError:
            pass
        raise FileExistsError(str(dst))
    if mode == "symlink":
        try:
            os.symlink(src, dst)
            return "symlink"
        except (OSError, NotImplementedError):
            mode = "copy"
    if mode in ("hardlink", "link"):
        try:
            os.link(src, dst)
            return "hardlink"
        except OSError:
            mode = "copy"
    shutil.copy2(src, dst)
    return "copy"


def _library_catalog_html(entries, title="文献目录"):
    """自包含的目录页：按领域分组、可搜索、DOI 可点、PDF 相对路径可点。

    为什么不用外部 JS/CSS：这个文件要能被直接双击打开、发给别人，也要能进 git。
    """
    from urllib.parse import quote
    esc = html.escape
    groups = {}
    for e in entries:
        groups.setdefault((e["domain"], e["domain_label"]), []).append(e)
    parts = []
    for (dom, label), items in sorted(groups.items()):
        items = sorted(items, key=lambda x: ((x.get("year") or 0), x.get("title") or ""))
        parts.append('<section><h2>%s <span class="n">%d 篇</span></h2><ul>' % (
            esc(label or dom), len(items)))
        for it in items:
            doi = it.get("doi") or ""
            doi_html = (' <a class="doi" href="https://doi.org/%s" target="_blank">%s</a>' % (
                esc(doi), esc(doi))) if doi else ""
            parts.append(
                '<li data-k="%s"><a class="pdf" href="%s">%s</a>'
                '<span class="meta">%s · %s · %s%s</span>'
                '<span class="sub">%s</span></li>' % (
                    esc((it.get("title") or "").lower() + " " + (it.get("authors") or "").lower()),
                    esc(quote(it["rel"], safe="/")), esc(it.get("title") or Path(it["rel"]).name),
                    esc(it.get("authors") or "—"), esc(str(it.get("year") or "")),
                    esc(it.get("journal") or "—"), doi_html, esc(it["subdomain"])))
        parts.append("</ul></section>")
    rows = "\n".join(parts)
    return """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><title>%s</title>
<style>
:root{--ink:#1d2226;--dim:#6b7280;--line:#e5e7eb;--paper:#fbfaf7;--accent:#1f5fa8}
*{box-sizing:border-box}body{margin:0;padding:28px 32px 64px;background:var(--paper);color:var(--ink);
font:14px/1.6 -apple-system,"Segoe UI",system-ui,"Noto Sans SC",sans-serif}
h1{font-size:22px;margin:0 0 4px}p.lead{color:var(--dim);margin:0 0 18px}
input#q{width:100%%;max-width:520px;padding:8px 10px;border:1px solid var(--line);border-radius:6px;
background:#fff;font:inherit;margin-bottom:22px}
h2{font-size:16px;margin:26px 0 8px;padding-bottom:6px;border-bottom:1px solid var(--line)}
h2 .n{font-weight:400;color:var(--dim);font-size:12px;margin-left:6px}
ul{list-style:none;margin:0;padding:0}
li{padding:7px 0;border-bottom:1px dotted var(--line);display:block}
a.pdf{color:var(--ink);text-decoration:none;font-weight:600}
a.pdf:hover{color:var(--accent);text-decoration:underline}
.meta{display:block;color:var(--dim);font-size:12px;margin-top:2px}
.sub{display:inline-block;font-size:11px;color:var(--accent);border:1px solid #cfe0f2;border-radius:10px;
padding:0 7px;margin-top:4px}
a.doi{color:var(--accent);text-decoration:none}
</style>
<h1>%s</h1>
<p class="lead">共 %d 篇 · 按领域分组 · 输入关键词过滤</p>
<input id="q" placeholder="搜索标题 / 作者 / 期刊…" autofocus>
<div id="list">
%s
</div>
<script>
const q=document.getElementById('q');
q.addEventListener('input',()=>{
  const v=q.value.trim().toLowerCase();
  document.querySelectorAll('#list li').forEach(li=>{
    li.style.display = (!v || (li.dataset.k||'').includes(v)) ? '' : 'none';
  });
  document.querySelectorAll('#list section').forEach(s=>{
    const any=[...s.querySelectorAll('li')].some(li=>li.style.display!=='none');
    s.style.display = any ? '' : 'none';
  });
});
</script>
</html>
""" % (esc(title), esc(title), len(entries), rows)


def _library_state_write(path, state):
    """原子写 state：先写 .tmp 再 os.replace。

    非原子写的后果很具体：写一半被杀 → JSON 坏 → 下次 build 读不出旧记录 →
    prune 变成"什么都不删"（静默失效），而用户以为清理生效了。
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


def cmd_library(req):
    """构建/查看"按领域分类的 PDF 目录树"。

    req:
      action: build(默认) | plan | stats
      kb_root: 库根（默认 .kb）
      target: 输出根（默认 <kb_root>/library）
      mode: hardlink(默认) | copy | symlink
      min_score: 归类阈值（默认 3；越大越保守，越多进 00-uncategorized）
      prune: true(默认) | false | "force"（force 连带删除"源已不在"的旧落位）
      include_non_pdf: 是否把 md/txt/docx 也放进目录树（默认 false）
      allow_empty: 允许用空库覆盖已有目录树索引（默认 false）
    """
    t0 = time.time()
    action = str(req.get("action") or "build").strip().lower()
    if action not in ("build", "plan", "stats"):
        return {"ok": False, "error": "action 必须是 build / plan / stats（收到 %r）" % action}
    mode = str(req.get("mode") or "hardlink").strip().lower()
    if mode not in ("hardlink", "link", "copy", "symlink"):
        return {"ok": False, "error": "mode 必须是 hardlink / link / copy / symlink（收到 %r）" % mode}
    try:
        min_score = int(req["min_score"]) if req.get("min_score") not in (None, "") else 3
    except (TypeError, ValueError):
        return {"ok": False, "error": "min_score 必须是整数（收到 %r）" % (req.get("min_score"),)}

    # prune 取值：布尔 + 精确字符串。以前 "false"/"0" 会被当成"要清理"（与布尔 false 相反）。
    raw_prune = req.get("prune", True)
    if isinstance(raw_prune, str):
        pv = raw_prune.strip().lower()
        if pv == "force":
            prune_mode = "force"
        elif pv in ("0", "false", "no", "off", "none"):
            prune_mode = False
        elif pv in ("1", "true", "yes", "on"):
            prune_mode = True
        else:
            return {"ok": False, "error": "prune 必须是 true / false / force（收到 %r）" % raw_prune}
    else:
        prune_mode = bool(raw_prune)
    prune_force = prune_mode == "force"
    do_prune = prune_mode is not False

    kb_root = resolve_kb_root(req.get("kb_root"))
    read_only = action in ("plan", "stats")
    kb_path = Path(kb_root)
    if not read_only and not (kb_path / "kb.sqlite").is_file():
        # build 以前直接 connect()：会在错路径 mkdir + 建空库，然后以 0 篇覆盖
        # index.csv/catalog/state（PDF 还在，但索引与清理记录全没了）。与 plan/stats 同规矩。
        return {"ok": False,
                "error": "找不到知识库：%s（kb_root=%s）。build 不会替你创建空库；"
                         "请先确认库根，或先 kb_ingest 建库。" % (kb_path / "kb.sqlite", kb_path.resolve())}
    try:
        db = _library_open_ro(kb_root) if read_only else connect(kb_root)
    except FileNotFoundError as exc:
        return {"ok": False, "error": str(exc)}
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower():
            return {"ok": False, "error": "知识库正被另一个进程占用（入库/后台任务在跑），"
                                          "稍后重试（database is locked）"}
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        taxonomy, tax_warnings = _library_taxonomy_checked(kb_root)
        rows = db.execute(
            "SELECT id,path,title,authors,year,journal,doi,kind,sha256,size,chunk_count "
            "FROM docs ORDER BY id").fetchall()
        entries, skipped = [], []
        for r in rows:
            src = Path(str(r["path"] or ""))
            kind = str(r["kind"] or "").lower()
            if kind and kind != "pdf" and not req.get("include_non_pdf"):
                skipped.append({"path": str(src), "reason": "kind=%s（非 PDF，未纳入目录树）" % kind})
                continue
            if not src.is_file():
                skipped.append({"path": str(src), "reason": "源文件不存在"})
                continue
            body = _library_body_text(db, r["id"])
            dom, sub, score, hits = _library_classify(r, body, taxonomy, min_score)
            label = (taxonomy.get(dom) or {}).get("label") or dom
            entries.append({
                "doc_id": r["id"], "src": str(src),
                "domain": _lib_slug(dom, UNCATEGORIZED), "domain_label": label,
                "subdomain": _lib_slug(sub, "general"), "score": score, "hits": hits[:8],
                "title": r["title"] or "", "authors": r["authors"] or "",
                "year": r["year"], "journal": r["journal"] or "", "doi": r["doi"] or "",
                "filename": _lib_filename(r) if kind == "pdf" else _lib_safe(src.name, 120),
                "bytes": src.stat().st_size, "chunks": r["chunk_count"] or 0,
            })
    except sqlite3.OperationalError as exc:
        # 库被占用时给中文解释，而不是让用户对着英文 database is locked 发呆。
        if "locked" in str(exc).lower():
            return {"ok": False, "error": "知识库正被另一个进程占用（入库/后台任务在跑），"
                                          "稍后重试（database is locked）"}
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
    finally:
        try:
            db.close()
        except Exception:                                     # noqa: BLE001
            pass

    # 同名冲突（同一作者同一年同一标题）在后缀上加序号，保证树里每个路径唯一
    seen = {}
    for e in entries:
        stem, ext = os.path.splitext(e["filename"])
        key = (e["domain"], e["subdomain"], stem.lower())
        n = seen.get(key, 0)
        seen[key] = n + 1
        if n:
            e["filename"] = "%s (%d)%s" % (stem, n + 1, ext)
        e["rel"] = "%s/%s/%s" % (e["domain"], e["subdomain"], e["filename"])

    domains = {}
    for e in entries:
        d = domains.setdefault(e["domain"], {"label": e["domain_label"], "count": 0,
                                             "bytes": 0, "subdomains": {}})
        d["count"] += 1
        d["bytes"] += e["bytes"]
        d["subdomains"][e["subdomain"]] = d["subdomains"].get(e["subdomain"], 0) + 1

    summary = {
        "ok": True, "action": action, "kb_root": str(Path(kb_root).resolve()),
        "docs": len(entries),
        "uncategorized": sum(1 for e in entries if e["domain"] == UNCATEGORIZED),
        "domains": domains, "mode": mode, "engine": VERSION,
    }
    summary["taxonomy"] = {"configured": bool(taxonomy), "domains": len(taxonomy)}
    if tax_warnings:
        summary["taxonomy_warning"] = "；".join(tax_warnings)
    if not taxonomy:
        summary["note"] = ("未配置分类表（<kb_root>/taxonomy.json）：不做关键词归类，"
                           "全部文献进 00-uncategorized。要按领域整理，请在库根提供自己的 "
                           "taxonomy.json（领域名、关键词与子领域由你定）。")

    if read_only:
        summary["skipped"] = skipped[:LIBRARY_SKIP_CAP]
        summary["skipped_total"] = len(skipped)
        if len(skipped) > LIBRARY_SKIP_CAP:
            summary["skipped_truncated"] = True
        _root = Path(kb_root).resolve()
        _t = Path(req.get("target") or (_root / "library"))
        summary["target"] = str(_t if _t.is_absolute() else (_root / _t))
        summary["files"] = [{"rel": e["rel"], "score": e["score"], "hits": e["hits"]}
                            for e in entries][:LIBRARY_FILES_CAP]
        if len(entries) > LIBRARY_FILES_CAP:
            summary["files_truncated"] = True
        summary["ms"] = int((time.time() - t0) * 1000)
        return summary

    _root = Path(kb_root).resolve()
    target = Path(req.get("target") or (_root / "library"))
    if not target.is_absolute():
        target = _root / target
    state_path = target / LIBRARY_STATE
    old_state = {}
    if state_path.is_file():
        try:
            raw_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:                                     # noqa: BLE001
            raw_state = None
        if isinstance(raw_state, dict):
            files = raw_state.get("files")
            kept = raw_state.get("kept")
            if isinstance(files, dict) and (kept is None or isinstance(kept, dict)):
                old_state = {
                    "files": {k: v for k, v in files.items() if isinstance(v, dict)},
                    "kept": {k: v for k, v in (kept or {}).items() if isinstance(v, dict)},
                }
        if not old_state and raw_state not in (None, {}, []):
            summary["state_warning"] = "忽略损坏的 .library-state.json（已按空记录处理）"
    old_files = {}
    old_files.update(old_state.get("files") or {})
    old_files.update(old_state.get("kept") or {})

    if not entries and old_files and not bool(req.get("allow_empty")):
        return {"ok": False,
                "error": "知识库里没有可落位文档（0 篇），拒绝用空结果覆盖已有目录树索引"
                         "（%s）。确认要清空请先删 .library-state.json，或传 allow_empty=true。"
                         % state_path}

    target.mkdir(parents=True, exist_ok=True)

    used = {}
    placed = []
    failed_srcs = set()
    for e in entries:
        dst = _lib_within(target, e["rel"])
        if dst is None:                                        # 理论上不可能：rel 已由 slug 拼出
            skipped.append({"path": e["src"], "reason": "落位路径越界，已跳过"})
            failed_srcs.add(str(Path(e["src"])))
            continue
        how = None
        for attempt in range(1, 12):
            try:
                how = _library_place(Path(e["src"]), dst, mode)
                break
            except FileExistsError:
                stem, ext = os.path.splitext(dst.name)
                dst = dst.with_name("%s (conflict %d)%s" % (stem, attempt + 1, ext))
                e["rel"] = "%s/%s/%s" % (e["domain"], e["subdomain"], dst.name)
            except Exception as exc:                          # noqa: BLE001
                skipped.append({"path": e["src"], "reason": "落位失败: %s" % exc})
                failed_srcs.add(str(Path(e["src"])))
                how = None
                break
        if how is None:
            if str(Path(e["src"])) not in failed_srcs:
                skipped.append({"path": e["src"],
                                "reason": "落位冲突超过 11 次（同名文件占用或路径不可写）"})
                failed_srcs.add(str(Path(e["src"])))
            continue
        used[how] = used.get(how, 0) + 1
        e["dest"] = str(dst)
        placed.append(e)

    if not placed and old_files and not bool(req.get("allow_empty")):
        return {"ok": False,
                "error": "本次没有任何可落位文档（%d 篇失败），拒绝覆盖已有目录树索引"
                         "（%s）。旧索引已保留；修好路径/占用后重跑，或传 allow_empty=true。"
                         % (len(failed_srcs), state_path),
                "failed_place": len(failed_srcs),
                "skipped": skipped[:LIBRARY_SKIP_CAP],
                "skipped_total": len(skipped)}

    # ---- prune：只删"自己记录过的、且确认还有别的副本"的旧落位
    pruned, kept, kept_for_failure = [], [], []
    kept_state = {}
    placed_rels = {e["rel"] for e in placed}
    if do_prune and placed:
        keep = {str(Path(e["dest"])) for e in placed}
        for rel, meta in old_files.items():
            p = _lib_within(target, rel)
            if p is None:                                      # state 里的越界路径：直接忽略
                continue
            if str(p) in keep:
                continue
            if not p.is_file():
                continue
            src = str((meta or {}).get("src") or "")
            if src and src in failed_srcs:
                # 这一篇本次落位失败：旧副本绝不能当"改名"删掉（可能是树里唯一一份）
                kept.append(str(p))
                kept_for_failure.append(str(p))
                kept_state[rel] = meta
                continue
            src_ok = bool(src) and Path(src).is_file()
            # 源还在 → 这条旧落位只是被改名/换目录了，删掉安全；
            # 源不在 → 树里那份可能是最后一copy，默认保留（除非 prune="force"）。
            if not src_ok and not prune_force:
                kept.append(str(p))
                kept_state[rel] = meta
                continue
            try:
                p.unlink()
                pruned.append(str(p))
            except OSError:
                kept_state[rel] = meta
        # 空目录：只清 target 内、非符号链接、且落在本次/上次用过的领域目录下
        known_roots = {_lib_within(target, d) for d in list(domains) + list(
            {(m or {}).get("domain") for m in old_files.values() if m})}
        known_roots = {p for p in known_roots if p is not None}
        for root_dir in sorted([p for p in target.rglob("*") if p.is_dir()],
                               key=lambda p: len(p.parts), reverse=True):
            try:
                if root_dir == target or root_dir.is_symlink():
                    continue
                if not any(parent == root_dir or parent in root_dir.parents for parent in known_roots):
                    continue
                if not any(root_dir.iterdir()):
                    root_dir.rmdir()
            except OSError:
                pass
    else:
        # 不 prune（或本次没有成功落位）：旧记录全部写回 kept，下一次 prune 还能认出来，
        # 否则 prune:false 之后旧文件变"永久孤儿"（state 只记本次 placed）。
        for rel, meta in old_files.items():
            if rel not in placed_rels:
                kept_state[rel] = meta

    # ---- 落 index.csv / catalog.html / README.md / .library-state.json
    index_csv = target / "index.csv"
    with index_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["领域", "领域ID", "子领域", "标题", "作者", "年份", "期刊", "DOI",
                    "文件", "相对路径", "大小MB", "分块", "命中关键词", "归类得分"])
        for e in sorted(placed, key=lambda x: (x["domain"], x["subdomain"],
                                               str(x["year"]), x["title"])):
            w.writerow([_lib_csv_cell(e["domain_label"]), e["domain"], e["subdomain"],
                        _lib_csv_cell(e["title"]), _lib_csv_cell(e["authors"]),
                        e["year"] or "", _lib_csv_cell(e["journal"]),
                        _lib_csv_cell(e["doi"]),                  # DOI 也是外部输入，同样防公式注入
                        _lib_csv_cell(e["filename"]), e["rel"],
                        "%.1f" % (e["bytes"] / 1048576.0), e.get("chunks") or "",
                        _lib_csv_cell(",".join(e["hits"])), e["score"]])

    catalog = target / "catalog.html"
    catalog.write_text(_library_catalog_html(placed), encoding="utf-8")

    n_domains = len([d for d in domains if d != UNCATEGORIZED])
    if taxonomy:
        intro = ("共 **%d** 篇，按 %d 个领域分到 `领域/子领域/` 两级目录。" % (len(placed), n_domains))
    else:
        intro = ("共 **%d** 篇。未配置领域分类表，全部落在 `00-uncategorized/`；"
                 "不做关键词自动归类。" % len(placed))
    lines = ["# 文献目录", "", intro,
             "", "| 领域 | 篇数 | 体积 | 子领域 |", "|---|---:|---:|---|"]
    for dom, d in sorted(domains.items()):
        subs = "、".join("%s(%d)" % (k, v) for k, v in sorted(d["subdomains"].items()))
        lines.append("| %s | %d | %.1f MB | %s |" % (
            d["label"], d["count"], d["bytes"] / 1048576.0, subs))
    lines += ["", "打开 `catalog.html` 是可搜索的目录页；`index.csv` 可以拖进 Excel。", "",
              "## 重新生成", "",
              "```bash",
              'python kb_engine.py library \'{"kb_root": "<库根>", "target": "<本目录>"}\'',
              "```", "",
              "## 分类怎么来的", "",
              "**不内置任何领域分类表或关键词**：没有 `taxonomy.json` 时不做自动归类，"
              "所有文献都进 `00-uncategorized/`，不会猜测领域。",
              "",
              "要按自己的领域整理，请在库根放一个 `taxonomy.json`，领域名、关键词、子领域由你定，例如：",
              "",
              "```json",
              '{"my-domain": {"label": "我的领域", "keywords": ["keyword-a", "keyword-b"], '
              '"subdomains": {"sub-a": ["keyword-c"]}}}',
              "```", "",
              "提供分类表之后才会按关键词打分：只看已有元数据（标题 / 期刊）和正文关键词，"
              "标题命中 ×3、期刊 ×2、正文 ×1；",
              "ASCII 关键词按**词边界**匹配（`led` 不会命中 `controlled`）。",
              "低于阈值的进 `00-uncategorized/` —— 宁可不归类，也不硬塞。", "",
              "领域/子领域名会被规范化（`..`、绝对路径、Windows 保留名一律回退），拼不出目录外的路径。",
              "", "## 文件与硬链接", "",
              "默认用**硬链接**落位（同一磁盘不占额外空间）；跨盘或文件系统不支持时自动退成复制。",
              "删掉本目录里的文件只会删链接，不会删原库里的 PDF。",
              "⚠️ 反过来说：**用编辑器就地保存硬链接指向的 PDF，等于改原库那份**——要编辑请先另存副本。",
              "", "## 清理规则", "",
              "重建时只清理上一次记录在 `.library-state.json` 里、且**源文件仍在**的旧落位；",
              "源文件已不在的（比如移动盘没插）默认**保留**——它可能是最后一copy。",
              "本次落位失败的篇目，旧副本也会保留（不会当改名删掉）。",
              "要强制清掉这类残留，传 `prune: \"force\"`。", ""]
    readme = target / "README.md"
    readme.write_text("\n".join(lines), encoding="utf-8")

    state = {
        "version": 1,
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": mode,
        "files": {e["rel"]: {"src": e["src"], "domain": e["domain"],
                             "subdomain": e["subdomain"], "score": e["score"]}
                  for e in placed},
    }
    if kept_state:
        state["kept"] = kept_state
    _library_state_write(state_path, state)

    # skipped/skipped_total 必须在落位与 prune 之后取快照：旧实现提前切片，
    # 落位阶段失败（长路径/目录被占/权限）永远不进响应，用户只看到 placed 少了几篇。
    summary["skipped"] = skipped[:LIBRARY_SKIP_CAP]
    summary["skipped_total"] = len(skipped)
    if len(skipped) > LIBRARY_SKIP_CAP:
        summary["skipped_truncated"] = True
    summary.update({
        "target": str(target.resolve()),
        "placed": len(placed), "failed_place": len(failed_srcs),
        "pruned": pruned, "kept_for_safety": kept, "kept_for_failure": kept_for_failure,
        "place_mode": used, "place_mode_requested": mode,
        "index_csv": str(index_csv), "catalog_html": str(catalog), "readme": str(readme),
        "files": [{"rel": e["rel"], "score": e["score"], "hits": e["hits"]}
                  for e in placed][:LIBRARY_FILES_CAP],
        "ms": int((time.time() - t0) * 1000),
    })
    if len(placed) > LIBRARY_FILES_CAP:
        summary["files_truncated"] = True
    if not placed and do_prune:
        summary["prune_skipped"] = "本次没有任何可落位文档（源文件都不可用？）→ 不清理旧落位"
    return summary


def _maybe_build_library(kb_root):
    """下载/入库之后自动重建目录树（仅在 `KB_LIBRARY_DIR` 有值时才做）。

    只接受**显式库根**：queue_run 的 `kb_root` 是"队列根"，以前把它当库根传进来，会在
    download-queue.json 旁边建出一个空 kb.sqlite 并清空目录树索引。没有明确库根时宁可不做。
    """
    target = os.environ.get("KB_LIBRARY_DIR", "").strip()
    if not target or not kb_root:
        return None
    try:
        return cmd_library({"action": "build", "kb_root": kb_root, "target": target,
                            "mode": os.environ.get("KB_LIBRARY_MODE", "hardlink")})
    except Exception as exc:                                  # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def cmd_serve():
    """Line-delimited JSON server: {id, command, payload} -> {id, ok, response|error}.
    Keeps the embedding model loaded across requests (daemon mode).

    模型仍然**按需加载**（第一次检索时加载）。曾试过在这里预热，实测更慢：
    冷启动首问 13.2 s → 预热后 45.9 s，见 docs/BACKLOG.md「首问延迟」。
    """
    _ensure_root_runtime()
    stdout = sys.stdout.buffer
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line.decode("utf-8"))
        except Exception as e:
            stdout.write(json.dumps(
                {"id": None, "ok": False, "error": f"bad request JSON: {e}"},
                ensure_ascii=True).encode() + b"\n")
            stdout.flush()
            continue
        rid = req.get("id")
        command = req.get("command")
        handler = {"ingest": cmd_ingest, "ingest_async": cmd_ingest_async, "status": cmd_status,
                   "search": cmd_search, "rag": cmd_rag,
                   "verify": cmd_verify, "figures": cmd_figures,
                   "meta_fix": cmd_meta_fix, "classify": cmd_classify,
                   "stats": cmd_stats, "zotero": cmd_zotero,
                   "dedup": cmd_dedup, "clear": cmd_clear, "fetch": cmd_fetch,
                   "queue_add": cmd_queue_add, "queue_status": cmd_queue_status, "queue_run": cmd_queue_run,
                   "websearch": cmd_websearch,
                   "reload": cmd_reload, "state": cmd_state,
                   "library": cmd_library,
                   "root": cmd_root,
                   "models": cmd_models}.get(command)
        try:
            if handler is None:
                raise ValueError(f"unknown command: {command}")
            payload = _expand_req_paths(req.get("payload") or {})
            resp = _invoke_logged(command, payload, handler)
            resp.setdefault("ok", True)
            resp["engine"] = VERSION
            out = {"id": rid, "ok": True, "response": resp}
        except Exception as e:
            out = {"id": rid, "ok": False, "error": f"{type(e).__name__}: {e}"}
        stdout.write(json.dumps(out, ensure_ascii=True).encode() + b"\n")
        stdout.flush()
















# ==== BEGIN kb-answer HTML renderer ====
# 原始生成链：proto/embed_kb_html.py ← proto/kb_html.py（原型 sha256 7f89ceedbf37098d）。
#
# 【1.6.9 起改为直接维护这个块】—— 原因：proto/ 没随包发布，拿不到原型的读者只能改这里，
# 而"生成物 / 不要手改"的说法会让下一个改它的人以为自己违规了。现在的规则是：
#   · 顶层符号一律 _ans_ 前缀（render/validate/esc/CSS 这些名字在引擎里会撞名）；
#   · 只依赖标准库；不引入任何外部请求（自检会拦 <link> / url( / http://）；
#   · 纯函数 —— 同一信封两次渲染必须字节相同（_answer_finish 靠它算文件名摘要）；
#   · 新增一种块 = 写一个 _ans_blk_xxx + 在 _ans_BLOCKS 注册 + 在 _ans_CSS_VIS 加样式。
#
# ⚠ kb_engine.py 是 build 的产物：改这里的文字 = 改用户看到的页面，但**下一次构建会覆盖它**。
#   要改文案 / 模板 / 渲染逻辑，改 v1.6.9-draft/build_v169.py 与 .py.parts/，然后重跑构建。
import html

# ------------------------------------------------------------------ 样式

_ans_CSS = r"""
  :root{
    --bg:#f4f6f9; --paper:#ffffff; --ink:#171a1f; --ink-2:#454d5a; --ink-3:#5e6774;
    --line:#e4e8ee; --line-strong:#c6cdd9;
    --accent:#1f5fa8; --accent-soft:#eaf2fb;
    --accent-2:#0d6b52; --accent-2-soft:#e8f5f0;
    --warn:#8a5a00; --warn-soft:#fdf5e4;
    --danger:#8a1f1f; --danger-soft:#fdecec;
    --radius:10px;
    /* 正文最大行宽：中文约 46 字/行。表格 / 图 / 卡片不受它约束。 */
    --measure:46em;
    --shadow:0 1px 2px rgba(16,24,40,.04), 0 1px 3px rgba(16,24,40,.06);
    --mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace;
    --sans:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Source Han Sans SC","Noto Sans CJK SC",sans-serif;
  }
  *{box-sizing:border-box}
  html{-webkit-text-size-adjust:100%}
  body{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);
       font-size:16px;line-height:1.78;font-feature-settings:"kern" 1;
       -webkit-font-smoothing:antialiased}
  h1,h2,h3{text-wrap:balance}
  p{text-wrap:pretty}
  /* 正文限宽。长行是中文阅读最大的负担——表格/图/卡片走全宽，正文不走。 */
  .lead,p,ul:not(.tl)>li,ol>li{max-width:var(--measure)}
  ol.ev>li,ul.tl>li{max-width:none}
  a:focus-visible,button:focus-visible,summary:focus-visible{
    outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
  ::selection{background:#cfe4fb}
  /* 容器收窄到 880：卡片宽度贴近正文行宽，右侧不出现大片空白 */
  .wrap{max-width:880px;margin:0 auto;padding:26px 20px 72px}

  header.doc{background:var(--paper);border:1px solid var(--line);border-radius:var(--radius);
    padding:32px 32px 26px;position:relative;overflow:hidden;box-shadow:var(--shadow)}
  header.doc::before{content:"";position:absolute;inset:0 0 auto 0;height:4px;
    background:linear-gradient(90deg,var(--accent),var(--accent-2))}
  .eyebrow{font-size:12.5px;letter-spacing:.14em;text-transform:uppercase;
    color:var(--accent);font-weight:700;margin:6px 0 10px}
  h1{font-size:31px;line-height:1.3;margin:0 0 12px;letter-spacing:-.01em}
  .sub{color:var(--ink-2);font-size:15.5px;margin:0 0 20px;max-width:76ch}
  .metarow{display:flex;flex-wrap:wrap;gap:8px}
  .badge{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;color:var(--ink-2);
    background:#f2f4f7;border:1px solid var(--line);border-radius:999px;padding:4px 11px;white-space:nowrap}
  .badge b{color:var(--ink);font-weight:600}
  .badge.ok{background:var(--accent-2-soft);color:var(--accent-2);border-color:transparent}
  .badge.warn{background:var(--warn-soft);color:var(--warn);border-color:transparent}
  .badge.mut{background:var(--line);color:var(--ink-2);border-color:transparent}
  .dot{width:6px;height:6px;border-radius:50%;background:var(--accent-2);display:inline-block}

  .actions{display:flex;gap:10px;flex-wrap:wrap;margin:18px 0 0}
  button.act{font:inherit;font-size:14px;cursor:pointer;border:1px solid var(--line-strong);
    background:#fff;color:var(--ink);border-radius:8px;padding:8px 15px;transition:.15s}
  button.act:hover{background:var(--accent-soft);border-color:var(--accent);color:var(--accent)}

  section{background:var(--paper);border:1px solid var(--line);border-radius:var(--radius);
    padding:26px 32px 28px;margin-top:16px;box-shadow:var(--shadow)}
  h2{font-size:20px;margin:0 0 14px;letter-spacing:-.005em;display:flex;align-items:baseline;gap:11px}
  section ul:not(.tl)>li::marker{color:var(--accent)}
  section ol>li::marker{color:var(--accent);font-weight:600}
  h2 .num{font-family:var(--mono);font-size:13px;color:#fff;background:var(--accent);
    border-radius:6px;padding:2px 8px;line-height:1.5;flex:none;transform:translateY(-2px)}
  h3{font-size:16.5px;margin:26px 0 8px}
  h3:first-child{margin-top:0}
  .lead{color:var(--ink-2);font-size:15px;margin:0 0 18px}
  p{margin:0 0 14px}
  ul,ol{margin:0 0 14px;padding-left:1.5em}
  li{margin:0 0 8px}
  a{color:var(--accent);text-decoration:none;border-bottom:1px solid rgba(31,95,168,.28)}
  a:hover{border-bottom-color:var(--accent)}
  code{font-family:var(--mono);font-size:.88em;background:#f2f4f7;border:1px solid var(--line);
    border-radius:4px;padding:1px 5px}
  strong{font-weight:700}

  .tablewrap{overflow-x:auto;margin:0 0 18px;border:1px solid var(--line);
    border-radius:var(--radius);box-shadow:var(--shadow);background:#fff}
  .tablewrap::-webkit-scrollbar{height:9px}
  .tablewrap::-webkit-scrollbar-thumb{background:var(--line-strong);border-radius:5px}
  .tablewrap::-webkit-scrollbar-track{background:#f7f9fc}
  table{border-collapse:collapse;width:100%;font-size:14.2px;background:#fff}
  caption{caption-side:top;text-align:left;font-size:12.8px;color:var(--ink-3);
    padding:11px 14px 10px;background:#fbfcfe;border-bottom:1px solid var(--line)}
  th,td{padding:10px 14px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}
  thead th{background:#f2f5f9;font-size:12.8px;letter-spacing:.02em;color:var(--ink-2);
    font-weight:700;white-space:nowrap;border-bottom:1px solid var(--line-strong)}
  tbody tr:nth-child(even){background:#fafbfd}
  tbody tr:last-child td{border-bottom:none}
  tbody tr:hover{background:var(--accent-soft)}
  td{font-variant-numeric:tabular-nums}
  td.k{font-weight:600;color:var(--ink)}
  /* 带行标题的表格：首列按内容收紧，把宽度让给数据列 */
  table:has(td.k) th:first-child,table:has(td.k) td:first-child{width:1%;white-space:nowrap}
  .hl{background:var(--accent-soft);font-weight:600;border-radius:4px;padding:1px 5px;color:#123f75;
    box-decoration-break:clone;-webkit-box-decoration-break:clone}
  .hl2{background:var(--accent-2-soft);font-weight:600;border-radius:4px;padding:1px 5px;color:#0a4f3d;
    box-decoration-break:clone;-webkit-box-decoration-break:clone}
  .hl-warn{background:var(--danger-soft);font-weight:600;border-radius:4px;padding:1px 5px;color:var(--danger);
    box-decoration-break:clone;-webkit-box-decoration-break:clone}
  .src{font-size:12.2px;color:var(--ink-3);line-height:1.5}

  .note{border-left:3px solid var(--accent);background:var(--accent-soft);border-radius:0 8px 8px 0;
    padding:14px 18px;margin:0 0 18px;font-size:14.6px;color:#123f75}
  .note.warn{border-left-color:#d09a2a;background:var(--warn-soft);color:var(--warn)}
  .note.ok{border-left-color:var(--accent-2);background:var(--accent-2-soft);color:#0a4f3d}
  .note.bad{border-left-color:#c0392b;background:var(--danger-soft);color:var(--danger)}
  .note p:last-child{margin-bottom:0}
  .note .t{display:block;font-weight:700;margin-bottom:4px}

  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(238px,1fr));gap:14px;margin:0 0 18px}
  .card{border:1px solid var(--line);border-radius:var(--radius);padding:15px 17px;background:#fbfcfe}
  .card h4{margin:0 0 6px;font-size:14.6px}
  .card p{font-size:14.2px;color:var(--ink-2);margin:0}
  .card .src{display:block;margin-top:8px}

  ol.refs{counter-reset:r;list-style:none;padding-left:0}
  ol.refs li{counter-increment:r;position:relative;padding-left:34px;font-size:14.3px;
    color:var(--ink-2);margin-bottom:9px}
  ol.refs li::before{content:"[" counter(r) "]";position:absolute;left:0;top:0;
    font-family:var(--mono);font-size:12.4px;color:var(--accent);font-weight:700}
  sup.c{font-family:var(--mono);font-size:11.5px;color:var(--accent);font-weight:700}

  /* 来源卡片（工具返回的证据列表） */
  ol.ev{counter-reset:e;list-style:none;padding-left:0;margin:0 0 18px}
  ol.ev > li{counter-increment:e;position:relative;padding:15px 18px 15px 50px;margin-bottom:12px;
    border:1px solid var(--line);border-radius:var(--radius);background:#fff;
    box-shadow:var(--shadow);transition:border-color .15s}
  ol.ev > li:hover{border-color:var(--line-strong)}
  ol.ev > li:last-child{margin-bottom:0}
  ol.ev > li::before{content:counter(e);position:absolute;left:15px;top:15px;width:24px;height:24px;
    border-radius:50%;background:var(--accent);color:#fff;font-family:var(--mono);
    font-size:12.4px;font-weight:700;line-height:24px;text-align:center}
  .ev-t{font-weight:600;font-size:15px;line-height:1.5;margin-bottom:2px}
  .ev-t a{color:var(--ink);border-bottom-color:var(--line-strong)}
  .ev-t a:hover{color:var(--accent);border-bottom-color:var(--accent)}
  .ev-m{font-size:12.6px;color:var(--ink-3)}
  .ev-q{margin:10px 0 0;padding:9px 13px;border-left:3px solid var(--line);background:#f7f9fc;
    border-radius:0 6px 6px 0;font-size:13.8px;color:var(--ink-2)}
  .ev-f{margin-top:9px;display:flex;gap:14px;flex-wrap:wrap;font-size:12.2px;color:var(--ink-3)}
  .ev-note{font-size:12.6px;color:var(--ink-3);margin:-2px 0 12px}
  .evflag{display:inline-block;margin-left:6px;padding:0 6px;border-radius:10px;
    background:var(--mark);color:var(--mark-ink);font-size:11.6px}
  .ev-q .hl{background:var(--mark);color:var(--mark-ink);padding:0 2px;border-radius:3px}
  details.cite{margin-top:11px;font-size:13.4px}
  details.cite summary{cursor:pointer;color:var(--ink-3);font-size:12.6px;user-select:none;
    list-style:none;display:flex;align-items:center;gap:5px;width:fit-content}
  details.cite summary::-webkit-details-marker{display:none}
  details.cite summary::after{content:"▾";font-size:9.5px;opacity:.7}
  details.cite[open] summary::after{content:"▴"}
  details.cite summary:hover{color:var(--accent)}
  details.cite ul{margin:10px 0 0;padding-left:16px;border-left:2px solid var(--line)}
  details.cite li{margin-bottom:7px;line-height:1.6;font-size:13.2px}
  details.cite li:last-child{margin-bottom:0}
  .inlib{color:var(--accent-2);font-weight:700}

  /* 三列补充建议 */
  .cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:16px}
  .col{max-width:34em}
  .col h3{margin:0 0 10px;font-size:13.6px;padding-bottom:6px;border-bottom:2px solid var(--line)}
  .col h3 .n{font-weight:400;color:var(--ink-3)}
  .col ul{margin:0;padding-left:18px}
  .col li{margin-bottom:9px;font-size:14.2px}
  .col .why{display:block;color:var(--ink-3);font-size:12.4px;margin-top:2px}
  .tag{display:inline-block;padding:1px 7px;border-radius:4px;font-size:11.5px;font-weight:700;
    background:var(--accent-2-soft);color:var(--accent-2);vertical-align:1px;margin-right:5px}

  /* 时间线 */
  ul.tl{margin:0 0 18px;padding:0;list-style:none;position:relative}
  ul.tl::before{content:"";position:absolute;left:6px;top:8px;bottom:8px;width:2px;
    background:var(--line-strong)}
  ul.tl li{position:relative;padding:0 0 20px 32px;margin:0}
  ul.tl li:last-child{padding-bottom:0}
  ul.tl li::before{content:"";position:absolute;left:1px;top:8px;width:12px;height:12px;
    border-radius:50%;background:var(--paper);border:2.5px solid var(--accent)}
  ul.tl .yr{font-family:var(--mono);font-weight:700;font-size:13.4px;color:var(--accent);
    margin-right:9px}

  /* 争议块 */
  .issue{border:1px solid var(--line);border-left:3px solid #d09a2a;border-radius:var(--radius);
    padding:15px 18px;margin:0 0 14px;background:#fff}
  .issue:last-child{margin-bottom:0}
  .issue h4{margin:0 0 10px;font-size:15.2px}
  .pos{margin:0 0 9px;padding-left:14px;border-left:2px solid var(--line)}
  .pos:last-of-type{margin-bottom:0}
  .pos b{font-weight:700}
  .pos .who{color:var(--ink-3);font-size:13.4px}
  .issue .note{margin:11px 0 0;font-size:13.4px}

  footer.doc{margin-top:22px;text-align:center;font-size:12.8px;color:var(--ink-3);line-height:1.9}
  .toc{display:flex;flex-wrap:wrap;gap:8px;margin:0}
  .toc a{font-size:13.4px;color:var(--ink-2);background:#f7f9fc;border:1px solid var(--line);
    border-radius:999px;padding:5px 13px;border-bottom:1px solid var(--line)}
  .toc a:hover{color:var(--accent);border-color:var(--accent);background:var(--accent-soft)}

  .menu{display:grid;grid-template-columns:repeat(auto-fill,minmax(268px,1fr));gap:14px;margin:0}
  .menu a{display:block;padding:16px 18px;border:1px solid var(--line);border-radius:var(--radius);
    background:#fbfcfe;color:var(--ink);border-bottom:1px solid var(--line)}
  .menu a:hover{border-color:var(--accent);background:var(--accent-soft)}
  .menu .t{font-weight:700;font-size:15.4px;margin-bottom:5px}
  .menu .d{color:var(--ink-3);font-size:13px;line-height:1.7}

  @media print{
    :root{--bg:#fff}
    body{background:#fff;font-size:11.4pt;line-height:1.6}
    .wrap{max-width:none;padding:0}
    header.doc,section{border:none;border-radius:0;padding:0;margin:0 0 16pt;break-inside:auto}
    header.doc::before{display:none}
    .actions,.toc{display:none}
    h2{page-break-after:avoid;font-size:14pt;border-bottom:1.2pt solid var(--line-strong);padding-bottom:4pt}
    h3{page-break-after:avoid}
    .tablewrap{border:1px solid var(--line-strong);overflow:visible;page-break-inside:avoid}
    table{min-width:0;font-size:9.4pt}
    th,td{padding:5pt 7pt}
    thead{display:table-header-group}
    tr,li,.note,.card,.issue{page-break-inside:avoid}
    a{color:var(--ink);border:none}
    .note{background:#f7f9fc !important;color:var(--ink) !important;
          -webkit-print-color-adjust:exact;print-color-adjust:exact}
    .hl,.hl2,.hl-warn{background:transparent !important;color:var(--ink) !important;padding:0}
    details.cite summary{display:none}
    details.cite ul{display:block}
  }
"""

# 共享块样式：公式 / 图 / 要点盒 / 代码 / 文档间导航 / 问答
# 两种布局都用得到，所以不放进布局 CSS。
_ans_CSS_BLOCKS = r"""
  .nav{background:var(--accent-soft);border:1px solid #cfe6f7;border-radius:8px;
    padding:10px 18px;font-size:.93em;margin:0 0 22px}
  .nav a{font-weight:600}
  .math{margin:20px 0;text-align:center;overflow-x:auto;overflow-y:hidden}
  .math .eqno{display:block;text-align:right;font-family:var(--mono);font-size:12.4px;
    color:var(--ink-3);margin-top:4px}
  mjx-container{overflow-x:auto;overflow-y:hidden;max-width:100%}
  .math-fallback{display:none;font-family:var(--mono);font-size:13px;color:var(--ink-3);
    background:#f7f9fc;border:1px dashed var(--line-strong);border-radius:6px;
    padding:8px 12px;text-align:left;white-space:pre-wrap;word-break:break-word}
  .no-mathjax .math-fallback{display:block}
  .no-mathjax .math mjx-container,.no-mathjax .math .tex{display:none}
  figure{margin:24px 0;text-align:center}
  figure img{max-width:100%;border:1px solid var(--line);border-radius:8px;background:#fff}
  figcaption{color:var(--ink-3);font-size:13.2px;margin-top:8px;text-align:left;line-height:1.6}
  pre{background:#1e2430;color:#e6edf3;padding:16px 18px;border-radius:8px;overflow-x:auto;
    font-size:13.4px;line-height:1.58;margin:0 0 18px}
  pre code{background:none;color:inherit;padding:0;border:none;font-size:1em}
  .key{background:#eef7ff;border:1px solid #cfe6f7;border-radius:8px;padding:16px 20px;margin:0 0 18px}
  .key ul{margin:8px 0 0;padding-left:22px}
  .key li{margin:6px 0}
  .qa{border:1px solid var(--line);border-radius:var(--radius);padding:16px 20px;
    margin:0 0 16px;background:#fff}
  .qa:last-child{margin-bottom:0}
  .qa h4{margin:0 0 10px;font-size:15.4px;color:#0f4c72}
  .qa .a p{margin:0 0 10px}
  .qa .a p:last-child{margin-bottom:0}
  .qa .rel{margin-top:10px;font-size:13px;color:var(--ink-3)}
  .tag2{display:inline-block;background:#e8f3fa;color:var(--accent);border-radius:4px;
    padding:1px 8px;font-size:12px;margin-right:6px;vertical-align:1px}
"""

# 共享块样式：三线表 / 数值条 / 折线图 / 流程链 / 排行 / 关键数字
# 与 _ans_CSS_BLOCKS 同级：两种布局都用得到。整层追加在 _ans_CSS_BLOCKS 之后、
# _ans_CSS_V2 覆盖层之前 —— 覆盖层里的表格修正（sticky 表头、斑马纹变量）仍然生效。
_ans_CSS_VIS = r"""
  /* ---- 三线表（booktabs 风格）--------------------------------------------
     文字数据优先用三线表：只有顶线、表头下线、底线三条横线，没有竖线与斑马纹。
     期刊表格就是这么排的，扫读时眼睛只需要沿一列往下走，不会被网格打断。 */
  table.book{border-top:2px solid var(--ink);border-bottom:2px solid var(--ink)}
  table.book thead th{background:none;border-bottom:1px solid var(--ink);
    font-size:13px;letter-spacing:.01em;color:var(--ink);white-space:nowrap}
  table.book tbody tr{background:none !important}
  table.book tbody td{border-bottom:none;border-top:none}
  table.book tbody tr.sep td{border-top:1px solid var(--line-strong)}   /* 可选分组线，克制使用 */
  table.book tbody td.k{font-weight:600}
  /* 表下注（表格的脚注）: 数据来源、单位、显著性等 */
  p.tnote{font-size:12.4px;color:var(--ink-3);line-height:1.7;margin:9px 0 0;max-width:var(--measure)}
  p.tnote b{color:var(--ink-2)}

  /* ---- 数值条：一个量级一行，条长即大小 -------------------------------
     左右两列（数值、杂项）用固定宽度，所有行才能对齐成一张可竖向比较的表。 */
  .vbars{margin:0 0 18px}
  .vbars .vrow{display:grid;grid-template-columns:minmax(5.5em,11em) minmax(3em,6.5em) 1fr;
    gap:10px 14px;align-items:center;padding:6px 0}
  .vbars .vrow + .vrow{border-top:1px solid var(--line)}
  .vbars .vrow.head{padding:0 0 7px;border-top:none;border-bottom:1px solid var(--line-strong)}
  .vbars .vrow.head .vlbl,.vbars .vrow.head .vnum,.vbars .vrow.head .vaxhead{
    font-size:11.6px;letter-spacing:.06em;text-transform:uppercase;color:var(--ink-3);font-weight:700}
  .vbars .vlbl{font-size:14px;color:var(--ink);line-height:1.5}
  .vbars .vlbl .sub{font-size:12.2px;color:var(--ink-3);display:block}
  .vbars .rk{display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;
    border-radius:50%;font-size:11px;font-weight:700;background:var(--surface-3);color:var(--ink-2);
    margin-right:7px;vertical-align:1px}
  .vbars .rk.top{background:var(--accent-2-soft);color:var(--accent-2)}
  .vbars .vnum{text-align:right;font-variant-numeric:tabular-nums lining-nums;font-size:14.4px;
    font-weight:600;color:var(--ink);white-space:nowrap}
  .vbars .vnum .unit{font-weight:400;color:var(--ink-3);font-size:12.4px;margin-left:3px}
  .vbars .vnum .fold{display:block;font-weight:400;color:var(--ink-3);font-size:11.4px}
  .vbars .vtrack{position:relative;height:19px;
    background:linear-gradient(90deg,var(--surface-4),var(--surface-2));border-radius:4px;overflow:hidden}
  .vbars .vbar{position:absolute;left:0;top:3px;bottom:3px;border-radius:3px;min-width:2px;
    background:linear-gradient(90deg,var(--accent),#4b86c9)}
  .vbars .vbar.hi{background:linear-gradient(90deg,var(--accent-2),#3fa98a)}
  .vbars .vbar.mut{background:linear-gradient(90deg,var(--line-strong),#9aa5b4)}
  .vbars .vbar.warn{background:linear-gradient(90deg,#c9942b,#dbb45a)}
  .vbars .vbar.bad{background:linear-gradient(90deg,#b03a3a,#cf6262)}
  .vbars .vbar.thin{background:var(--ink-2)}
  .vbars .vbar .vl{position:absolute;right:6px;top:0;bottom:0;display:flex;align-items:center;
    font-size:11.4px;font-weight:600;color:#fff;text-shadow:0 1px 1px rgba(0,0,0,.22);white-space:nowrap}
  .vbars .vbar.short .vl{right:auto;left:calc(100% + 6px);color:var(--ink-2);text-shadow:none}
  .vbars .vobj{position:absolute;top:-2px;bottom:-2px;width:0;border-left:2px dashed var(--accent-2)}
  .vbars .vthr{position:absolute;top:-2px;bottom:-2px;width:0;border-left:2px dashed #b03a3a}
  .vbars .vaxis{position:relative;height:24px;margin-top:2px}
  .vbars .vaxis .tk{position:absolute;top:5px;font-size:11.4px;color:var(--ink-3);
    font-variant-numeric:tabular-nums;transform:translateX(-50%);white-space:nowrap}
  .vbars .vaxis .tk.first{transform:none}
  .vbars .vnote{grid-column:1/-1;font-size:12.4px;color:var(--ink-3);line-height:1.65;margin:-2px 0 2px}
  .vbars .vstats{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px;font-size:12.4px;color:var(--ink-2)}
  .vbars .vstats span{background:var(--surface-2);border:1px solid var(--line);border-radius:999px;
    padding:3px 10px;font-variant-numeric:tabular-nums}
  .vbars .vstats b{color:var(--ink)}
  .vlegend{display:flex;flex-wrap:wrap;gap:14px;font-size:12.4px;color:var(--ink-3);margin:8px 0 0}
  .vlegend i{display:inline-block;width:22px;height:0;border-top:2px dashed var(--accent-2);
    vertical-align:middle;margin-right:5px}
  .vlegend i.bad{border-top-color:#b03a3a}
  .vlegend i.sw{height:11px;border:none;border-radius:2px;
    background:linear-gradient(90deg,var(--accent),#4b86c9);vertical-align:-1px}

  /* ---- 折线图：内联 SVG，零外部请求 ----------------------------------- */
  figure.vchart{margin:0 0 18px}
  figure.vchart svg{width:100%;height:auto;display:block;background:var(--paper);
    border:1px solid var(--line);border-radius:var(--radius)}
  figure.vchart .vcap{font-size:12.6px;color:var(--ink-3);margin-top:8px;line-height:1.65}
  figure.vchart .vcap b{color:var(--ink-2)}
  .vchart-txt{font-family:var(--mono);font-size:12.6px;white-space:pre-wrap;word-break:break-word;
    background:var(--surface-4);border:1px dashed var(--line-strong);border-radius:6px;padding:10px 13px}

  /* ---- 流程链：横向节点 + 箭头，换行即换行（不做脆弱的 SVG 连线）-------- */
  .flow{margin:0 0 18px}
  .flow .fchain{display:flex;flex-wrap:wrap;align-items:center;gap:7px 8px}
  .flow .fnode{display:inline-flex;align-items:baseline;gap:7px;border:1px solid var(--line-strong);
    background:var(--paper);border-radius:999px;padding:7px 14px;font-size:13.8px;color:var(--ink);
    box-shadow:var(--shadow);line-height:1.4}
  .flow .fnode .n{font-family:var(--mono);font-size:11.4px;color:var(--ink-3);font-weight:700}
  .flow .fnode .st{font-size:11.2px;font-weight:700;padding:1px 7px;border-radius:999px}
  .flow .fnode .st.ok{background:var(--accent-2-soft);color:var(--accent-2)}
  .flow .fnode .st.bad{background:var(--danger-soft);color:var(--danger)}
  .flow .fnode .st.warn{background:var(--warn-soft);color:var(--warn)}
  .flow .fnode .st.note{background:var(--surface-3);color:var(--ink-2)}
  .flow .fnode.entry{background:var(--accent);border-color:var(--accent);color:#fff}
  .flow .fnode.entry .n{color:rgba(255,255,255,.75)}
  .flow .fnode.exit{border-color:var(--accent-2);border-width:1.5px}
  .flow .farrow{color:var(--line-strong);font-size:15px;flex:none}
  .flow .fback{display:flex;gap:9px;align-items:flex-start;margin-top:12px;padding:9px 14px;
    border:1px dashed #c9942b;border-radius:8px;background:var(--warn-soft);
    font-size:12.8px;color:var(--warn);line-height:1.6}
  .flow .fback .ic{font-weight:700;flex:none}
  .flow .fback.warn2{border-color:var(--line-strong);background:var(--surface-2);color:var(--ink-2)}
  .flow .fback b{color:inherit}
  .flow .fnote{font-size:12.4px;color:var(--ink-3);margin-top:10px;line-height:1.65}

  /* ---- 关键数字卡（KPI）---------------------------------------------- */
  .kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(168px,1fr));gap:12px;margin:0 0 18px}
  .kpis.one{grid-template-columns:minmax(0,340px)}
  .kpi{background:var(--surface-2);border:1px solid var(--line);border-radius:var(--radius);
    padding:13px 15px}
  .kpi .klbl{font-size:12.2px;color:var(--ink-3);line-height:1.5;margin-bottom:5px}
  .kpi .kval{font-size:26px;font-weight:700;line-height:1.15;color:var(--ink);
    font-variant-numeric:tabular-nums lining-nums;letter-spacing:-.01em}
  .kpi .kval .unit{font-size:14px;font-weight:500;color:var(--ink-2);margin-left:3px}
  .kpi .kval .pre{font-size:15px;font-weight:500;color:var(--ink-3);margin-right:2px}
  .kpi.ok .kval{color:var(--accent-2)} .kpi.warn .kval{color:var(--warn)}
  .kpi.bad .kval{color:var(--danger)}
  .kpi .kvrange{font-size:12.2px;color:var(--ink-3);margin-top:5px;font-variant-numeric:tabular-nums}
  .kpi .kvslope{font-size:12px;color:var(--ink-3);margin-top:4px}
  .kpi .kvthr{position:relative;height:15px;margin:8px 0 0}
  .kpi .kvthr .rail{position:absolute;left:0;right:0;top:6px;height:2px;background:var(--line)}
  .kpi .kvthr .mk{position:absolute;top:0;width:0;border-left:2px dashed #b03a3a;height:14px}
  .kpi .kvthr .mk2{position:absolute;top:0;width:0;border-left:2px solid var(--accent-2);height:14px}
  .kpi .kvthr .lbl{position:absolute;top:-2px;font-size:10.6px;color:var(--ink-3);white-space:nowrap}
  .kpi .ksrc{display:block;font-size:11.6px;color:var(--ink-3);margin-top:7px}

  /* ---- 表格数据可视化：格内条 / 热力着色 ------------------------------ */
  td .cellbar{display:block;position:relative;height:14px;min-width:54px}
  td .cellbar i{display:block;height:14px;border-radius:3px;
    background:linear-gradient(90deg,var(--accent),#4b86c9);opacity:.85}
  .vbars .vbar.thin{background:var(--ink-2)}
  /* i.S 与表格同一口径：用字符串长度近似体量，不做数值解析（列里可能混着 ">10" 这类文字） */
  td .cellbar i.S{background:var(--ink-2);opacity:.72;border-radius:2px;height:9px;margin-top:2px}
  td.heat{font-weight:600}
  @media print{
    /* 热力与条形承载的是数据本身，打印时必须保留 */
    td.heat,td .cellbar i,.kpi,.vbars .vbar,.vbars .vtrack,.kpi .kvthr .mk2{
      -webkit-print-color-adjust:exact;print-color-adjust:exact}
    table.book{border-top-width:1.6pt;border-bottom-width:1.6pt}
    table.book thead th{border-bottom-width:1pt}
    .flow .fnode{box-shadow:none}
    figure.vchart svg{border-color:var(--line-strong)}
  }
  @media (prefers-color-scheme:dark){
    .vbars .vtrack{background:linear-gradient(90deg,var(--surface-3),var(--surface-2))}
    .flow .fnode{background:var(--surface-2)}
    .flow .fnode.entry{background:var(--accent);color:#101418}
    .flow .fnode.entry .n{color:rgba(0,0,0,.55)}
    .vbars .vbar .vl{text-shadow:none;color:#0f1216}
    .kpi{background:var(--surface-2)}
    figure.vchart svg{background:var(--paper)}
  }
"""

# MathJax：只在信封真的用了公式时才注入（见 render 的 allow_mathjax）。
# 注意：这是本渲染器唯一的可选外部依赖；不带公式的输出保持零外部请求。
_ans_MATHJAX_URL = "https://cdn.jsdelivr.net/npm/mathjax@3/es5/tex-svg.js"
_ans_MATH_HEAD = (
    "<script>window.MathJax={tex:{inlineMath:[['$','$']],displayMath:[['$$','$$']]},"
    "svg:{fontCache:'global'}};</script>\n"
    '<script id="MathJax-script" async src="%s"></script>\n'
    # 故障域收窄：只监听 MathJax 这一个脚本的失败。曾经用全局 error 捕获，
    # 结果页面里任何一张 data: 图解码失败都会给 body 挂 no-mathjax，
    # **全页公式退化成裸 TeX** —— 公式正是这个工具的高价值内容。
    "<script>(function(){var s=document.getElementById('MathJax-script');"
    "function ok(){document.body.classList.remove('math-pending');"
    "document.body.classList.add('math-ready')}"
    "function fail(){document.body.classList.remove('math-pending');"
    "document.body.classList.add('no-mathjax')}"
    "if(s){s.addEventListener('error',fail)}"
    "setTimeout(function(){var m=window.MathJax;"
    "if(m&&m.startup&&m.startup.document){ok()}else{fail()}},4000)})();</script>"
    % _ans_MATHJAX_URL)

# ------------------------------------------------------------------ v002 覆盖层
# 增量修正，**不动 v001 的结构**：同特异性下后写的胜出，所以整层追加在最后，
# 出问题删掉这一段即可回退。每条都对应一次实测（依据
# `docs/研究-视觉与体验-20261007.md`，含对比度实算与来源链接）：
#   ① 行宽：--measure 46em = 46 汉字，超 WCAG 1.4.8 的 CJK 上限（40）
#   ② 表格：斑马纹 1.04:1、表头底 1.09:1 等于没画；数字列未右对齐；sticky 被吞
#   ③ 打印：pre 深底浅字在纸上≈1.1:1 → 代码块消失；高亮被强制 transparent
#   ④ 暗色：纯 CSS 变量覆盖，零 JS、零闪烁
#   ⑤ sup.c 未重置 line-height → 带引注的行比别的行高一截
#   ⑥ 结论先行：主要结论要和 6 个元数据芯片抢注意力
#   ⑦ 强调色收敛：hover 与 .hl 同色 = 瞬时状态与持久语义混为一谈
#   ⑧ 中文排版：中西混排间距 / 标点挤压 / 避头尾（渐进增强，不支持则忽略）
#   ⑨ 焦点兜底、reduced-motion、语义地标、跳转链接
#   ⑩ .tex 加载前不可见（消 FOUT）、MathJax 故障域收窄、复制排除 UI
_ans_CSS_V2 = r"""
  :root{
    --measure:38em;          /* 38 汉字/行，给 40 留缓冲（em 在中文里 1em = 1 字） */
    --measure-doc:40em;
    --measure-narrow:34em;
    --mark:#fff2c2; --mark-ink:#5a4300;          /* 行内高亮与链接彻底分家 */
    --surface-2:#fbfcfe; --surface-3:#f2f5f9; --surface-4:#f7f9fc;
    --zebra:#eff3f9;                             /* 1.11:1：看得见但不抢戏 */
    --code-bg:#1e2430; --code-ink:#e6edf3;
  }
  body{text-autospace:normal;text-spacing-trim:normal;line-break:strict;overflow-wrap:anywhere}
  /* 数值条/统计/证据脚：以前只靠相邻文本节点，压缩后单位、倍数、score 会粘在一起 */
  .vbars .vstats{display:flex;flex-wrap:wrap;gap:8px}
  .vbars .vnum{display:flex;align-items:baseline;justify-content:flex-end;gap:4px;min-width:8.5em}
  .vbars .vnum .unit,.vbars .vnum .fold{white-space:nowrap}
  .ev-f{display:flex;flex-wrap:wrap;gap:4px 14px}
  p{text-wrap:wrap}                              /* pretty 对长文才有意义，全局开是浪费 */
  .lead{text-wrap:pretty}
  .sub{max-width:var(--measure)}
  .ev-q,details.cite li{max-width:var(--measure-narrow)}
  ol.ev>li,ul.tl>li{max-width:var(--measure)}

  /* ⑤ 上标引注不再顶高行框：line-height:0 把视觉效果与行盒计算解耦 */
  sup.c{font-size:.72em;line-height:0;vertical-align:.42em;font-family:var(--mono);
    color:var(--accent);font-weight:700;margin-left:1px}

  /* ⑦ 一个颜色一个职责：accent 只留给「可点击 + 章节编号」 */
  .hl{background:var(--mark);color:var(--mark-ink)}
  .hl2{background:var(--accent-2-soft);color:#0a4f3d}
  /* 编号芯片只在 card 布局做成实心（那里是卡片式语言）；doc 布局保留"裸数字"，
     否则 8 个深色方块会把长文的呼吸感压死。 */
  body.layout-card h2 .num{background:var(--ink);color:#fff}
  body.layout-doc h2 .num{background:none;color:var(--ink-2)}
  ol.ev>li::before{background:var(--ink-2)}
  a{color:var(--accent);text-decoration:underline;text-decoration-thickness:1px;
    text-underline-offset:2px;text-decoration-color:rgba(31,95,168,.35)}
  a:hover{text-decoration-color:currentColor}

  /* ② 表格从「有边框的网格」改成「可扫读的数据面板」 */
  .tablewrap{overflow:auto;max-height:min(72vh,760px)}
  thead th{white-space:normal;position:sticky;top:0;z-index:2;background:var(--surface-3);
    box-shadow:inset 0 -1px 0 var(--line-strong)}
  tbody tr:nth-child(even){background:var(--zebra)}
  tbody tr:hover{background:var(--surface-4)}     /* hover 用中性灰，不用强调色 */
  td.num,th.num{text-align:right;font-variant-numeric:tabular-nums lining-nums}
  th.num{padding-right:18px}
  caption{font-size:14.6px;font-weight:600;color:var(--ink);padding:12px 14px;
    background:var(--surface-2)}

  /* ⑥ 结论先行：主要结论是页面第二视觉层（仅次于标题） */
  .bluf{font-size:17.5px;line-height:1.62;font-weight:500;color:#0a3f31;
    background:var(--accent-2-soft);border-left:5px solid var(--accent-2);
    border-radius:0 8px 8px 0;padding:18px 22px;margin:0 0 14px;max-width:none}
  .bluf .t{display:block;font-size:12.5px;letter-spacing:.08em;text-transform:uppercase;
    opacity:.85;margin-bottom:6px}
  .bluf p{margin:0;max-width:none}
  /* 头部降噪：元数据芯片不再和结论争注意力 */
  h1{font-size:26px;line-height:1.34}
  .eyebrow{font-size:11.5px;letter-spacing:.12em}
  .metarow{gap:6px;font-size:12.5px}
  .badge{background:transparent;border:none;padding:2px 0;color:var(--ink-3)}
  .badge b{color:var(--ink-2)}
  .badge.ok,.badge.warn,.badge.mut{padding:4px 11px;border:1px solid transparent}
  .badge.ok{background:var(--accent-2-soft)}
  .badge.warn{background:var(--warn-soft)}
  .badge.mut{background:var(--surface-3)}
  .badge+.badge::before{content:"·";margin-right:6px;color:var(--line-strong)}
  .toc a{background:none;border:none;padding:2px 0;font-size:13px;color:var(--ink-2)}
  .toc a::before{content:"§";color:var(--line-strong);margin-right:4px}

  /* ⑨ 焦点兜底（两色焦点环：深色元件上也够 3:1）+ 动效尊重系统设置 */
  :where(a,button,summary,details,[tabindex]):focus-visible{
    outline:3px solid var(--accent);outline-offset:2px;border-radius:4px;
    box-shadow:0 0 0 1px #fff}
  :focus:not(:focus-visible){outline:none}
  @media (prefers-reduced-motion:reduce){
    *,*::before,*::after{animation-duration:.01ms !important;animation-iteration-count:1 !important;
      transition-duration:.01ms !important;scroll-behavior:auto !important}}
  .skip{position:absolute;left:-9999px}
  .skip:focus{position:static;display:inline-block;margin:8px;padding:8px 14px;background:#fff;
    border:2px solid var(--accent);border-radius:8px}

  /* ⑩ 公式：加载完成前不显示裸 TeX（消 FOUT 与位移）；JS 关了则由 <noscript> 兜底 */
  .math-pending .tex{visibility:hidden}
  .math-ready .tex{visibility:visible}

  /* ⑪ 第一跳（instant）：**答案占首屏**，其余格子退成小字行。
     通用排版（结论摘要 + 每格一卡）在 300 字符的直答卡上是纯负担：
     首屏先看到一张几乎空的目录卡，答案被挤到第二屏 —— 与"5 秒内给可用信息"相反。 */
  body.tpl-instant h1{font-size:23px;line-height:1.32}
  body.tpl-instant .sub{display:none}
  body.tpl-instant header.doc{padding:24px 28px 20px}
  body.tpl-instant .actions .act{font-size:13px;padding:6px 12px}
  body.tpl-instant footer.doc{margin-top:22px}
  .sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;
    clip:rect(0 0 0 0);white-space:nowrap;border:0}
  section.instant-lead{margin-top:14px;padding:0;background:none;border:none;box-shadow:none}
  section.instant-lead .bluf{font-size:19px;margin:0}
  .bluf.warn{background:var(--warn-soft);border-left-color:var(--warn);color:var(--warn)}
  .bluf.mut{background:var(--surface-3);border-left-color:var(--line-strong);color:var(--ink-2)}
  section.instant-row{display:flex;gap:14px;align-items:baseline;background:var(--paper);
    border:1px solid var(--line);border-radius:var(--radius);padding:12px 18px;margin-top:8px;
    box-shadow:var(--shadow)}
  section.instant-row .lbl{flex:0 0 4.4em;color:var(--ink-3);font-size:13px}
  section.instant-row .val{color:var(--ink-2)}

  /* ③ 打印：深色块换浅底、高亮保留、链接展开 URL、长表让浏览器分页 */
  @media print{
    body{background:#fff}
    .wrap{max-width:none;padding:0;box-shadow:none}
    header.doc{box-shadow:none}
    .actions,.skip,.toc{display:none}
    pre{background:#f7f9fc !important;color:#171a1f !important;
      border:1px solid var(--line-strong);font-size:9.4pt;line-height:1.45}
    pre code{color:inherit}
    .hl{background:#eef3fa !important;color:#123f75 !important;padding:0 2px;
      -webkit-print-color-adjust:exact;print-color-adjust:exact}
    .hl2{background:#e8f5f0 !important;color:#0a4f3d !important;
      -webkit-print-color-adjust:exact;print-color-adjust:exact}
    .hl-warn{background:#fdecec !important;color:#8a1f1f !important;
      -webkit-print-color-adjust:exact;print-color-adjust:exact}
    main a[href^="http"]::after{content:" <" attr(href) ">";font-size:8.6pt;color:#454d5a;
      word-break:break-all}
    .tablewrap{overflow:visible;max-height:none;page-break-inside:auto;break-inside:auto}
    thead{display:table-header-group}
    tr{page-break-inside:avoid;break-inside:avoid}
    @page{margin:18mm 16mm}
  }

  /* ④ 暗色：纯变量覆盖，零 JS、零闪烁（未表达偏好时 light 生效 = 现行行为） */
  @media (prefers-color-scheme:dark){
    :root{
      --bg:#0f1216;--paper:#191d24;--ink:#e8ebf0;--ink-2:#c3cad6;--ink-3:#a8b1c0;
      --line:#2b323d;--line-strong:#3a4150;--accent:#8ab4f8;--accent-soft:#1b2736;
      --accent-2:#6ee7b7;--accent-2-soft:#14251f;--warn:#f0c674;--warn-soft:#2a2317;
      --danger:#f28b82;--danger-soft:#2c1b1b;--mark:#4a3c14;--mark-ink:#ffe9a8;
      --surface-2:#1e232b;--surface-3:#222833;--surface-4:#1c2129;--zebra:#1e2430;
      --code-bg:#12151a;--code-ink:#dfe6ee;--shadow:none
    }
    section,header.doc,.qa,.tablewrap,table{background:var(--paper)}
    .card,figure img{background:var(--surface-2)}
    .key,.nav{background:var(--surface-2);border-color:var(--line)}
    pre{background:var(--code-bg);color:var(--code-ink)}
    .note{color:var(--ink)} .note.ok{color:var(--ink)} .note.warn{color:var(--warn)}
    .bluf{color:var(--ink)}
    .hl{background:var(--mark);color:var(--mark-ink)}
    .hl2{color:var(--accent-2)} .hl-warn{color:var(--danger)}
    .qa h4,h3{color:var(--accent)}
    code{background:var(--surface-3);border-color:var(--line)}
    a{text-decoration-color:rgba(138,180,248,.4)}
  }
"""

_ans_JS = r"""
function copyAll(){
  // 复制的是**正文**：把按钮、目录、跳转链接、导航这些 UI 剥掉再取文本。
  // 旧实现直接取 document.body.innerText，会把「🖨 打印 / 导出 PDF」这类按钮文案
  // 和整个目录一起复制进 Markdown —— 用户每次都得手工清理。
  var root = document.querySelector('main') || document.querySelector('.wrap') || document.body;
  var clone = root.cloneNode(true);
  var drop = clone.querySelectorAll('.actions,.toc,.skip,button,.nav');
  for (var i = drop.length - 1; i >= 0; i--) { drop[i].parentNode.removeChild(drop[i]); }
  var t = clone.innerText.replace(/\n{3,}/g,"\n\n").trim();
  var b = document.querySelector('.actions .act:last-child');
  if (!b) { return; }
  var o = b.textContent;
  var done = function(){ b.textContent='✔ 已复制'; setTimeout(function(){ b.textContent=o; },1600); };
  function fallback(){
    var ta=document.createElement('textarea'); ta.value=t; ta.style.position='fixed'; ta.style.opacity='0';
    document.body.appendChild(ta); ta.select();
    try{ document.execCommand('copy'); done(); }catch(e){ alert('复制失败，请手动选择文本。'); }
    document.body.removeChild(ta);
  }
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(t).then(done, fallback);
  } else { fallback(); }
}
"""

# ------------------------------------------------------------------ 预设模板
# 加一种格式 = 加一条。kind 决定用哪个块渲染器。

_ans_TEMPLATES: dict[str, dict] = {
    # #7 第一跳（两段式的 instant 段）：骨架锁死、字数上限写进模板 —— 模型只能填词，
    # 不能发挥。渲染端按 max_chars 强制截断（引擎侧 _answer_clip）。
    "instant": {
        "label": "要点直答",
        "eyebrow": "要点直答 · Instant",
        "desc": "结论 → 适用条件与限制 → 尚待解决的问题",
        "sections": [
            {"id": "answer", "label": "答案", "kind": "note", "variant": "ok", "max_chars": 120},
            {"id": "limit", "label": "限制", "kind": "text", "max_chars": 80},
            {"id": "followup", "label": "待解决", "kind": "text", "max_chars": 80},
        ],
    },
    "review": {
        "label": "综述式",
        "eyebrow": "文献检索汇总 · Review",
        "desc": "跨文献综合：主要结论 → 研究现状 → 技术路线 → 分歧与局限 → 评价",
        "sections": [
            {"id": "bottom_line", "label": "主要结论", "kind": "note", "variant": "ok"},
            {"id": "state", "label": "研究现状", "kind": "text"},
            {"id": "methods", "label": "技术路线", "kind": "cards"},
            {"id": "limits", "label": "分歧与局限", "kind": "list"},
            {"id": "takeaway", "label": "评价", "kind": "note", "variant": ""},
        ],
    },
    "method": {
        "label": "方法总结式",
        "eyebrow": "文献检索汇总 · Method",
        "desc": "单方法拆解：原理与方法 → 适用范围 → 工艺流程 → 参数与条件 → 局限性",
        "sections": [
            {"id": "what", "label": "原理与方法", "kind": "text"},
            {"id": "when", "label": "适用范围", "kind": "text"},
            # 流程链：nodes 给节点数组（或 ["甲","乙","丙"] 简写），edges 给回流/失败支路
            {"id": "steps", "label": "工艺流程", "kind": "flow"},
            {"id": "params", "label": "参数与条件", "kind": "table"},
            {"id": "figure", "label": "示意", "kind": "figure"},
            {"id": "caveats", "label": "局限性", "kind": "list"},
        ],
    },
    "compare": {
        "label": "横向对比",
        "eyebrow": "文献检索汇总 · Comparison",
        "desc": "横向对比：主要结论 → 对比表（列可标注 num/heat/bar）→ 数值对比 → 读表说明",
        "sections": [
            {"id": "bottom_line", "label": "主要结论", "kind": "note", "variant": "ok"},
            # 表格列可加：num 数字右对齐 / heat 列内热力 / bar 格内条（哪个大不用读数字）
            {"id": "matrix", "label": "对比表", "kind": "table"},
            {"id": "numbers", "label": "数值对比", "kind": "rank"},
            {"id": "reading", "label": "读表说明", "kind": "list"},
        ],
    },
    "timeline": {
        "label": "时间线",
        "eyebrow": "文献检索汇总 · Timeline",
        "desc": "按年份梳理研究脉络；有逐年数值则绘制趋势，否则列为事件",
        "sections": [
            {"id": "bottom_line", "label": "主要结论", "kind": "note", "variant": "ok"},
            # line 两种给法由渲染器自动选：{"x":[年份…],"series":[…]} 画曲线；
            # [{"year","text"}] 排事件时间轴。同一个字段，agent 不用换模板。
            {"id": "line", "label": "研究脉络", "kind": "timeline"},
        ],
    },
    # 数值型发现：读者只需要"哪个大、差几倍、有没有超标"时用这个，而不是写成段落
    "numeric": {
        "label": "数值发现",
        "eyebrow": "数值汇总 · Numbers",
        "desc": "主要结论 → 关键指标 → 数值对比 / 变化趋势 → 读图说明",
        "sections": [
            # bottom_line **必须排首位**：渲染器把首位的它提到「结论摘要」当主要结论，
            # 排在别处会让同一句结论在页面上出现两次（实测踩过）。所有模板都遵此约定。
            {"id": "bottom_line", "label": "主要结论", "kind": "note", "variant": "ok"},
            {"id": "kpis", "label": "关键指标", "kind": "scalars"},
            {"id": "numbers", "label": "数值对比", "kind": "rank"},
            {"id": "trend", "label": "变化趋势", "kind": "chart"},
            {"id": "reading", "label": "读图说明", "kind": "list"},
        ],
    },
    "concept": {
        "label": "概念速查卡",
        "eyebrow": "文献检索汇总 · Glossary",
        "desc": "术语 → 定义 → 出处",
        "sections": [
            {"id": "cards", "label": "术语", "kind": "cards"},
        ],
    },
    "dispute": {
        "label": "争议清单",
        "eyebrow": "文献检索汇总 · Open Questions",
        "desc": "多源冲突并列：争议点 → 各方立场 → 证据",
        "sections": [
            {"id": "bottom_line", "label": "主要结论", "kind": "note", "variant": "warn"},
            {"id": "issues", "label": "分歧点", "kind": "dispute"},
        ],
    },
    "derivation": {
        "label": "推导式",
        "eyebrow": "技术推导 · Derivation",
        "desc": "从约定到结果：体系与约定 → 逐步推导 → 结果 → 数值验证 → 常见误区",
        "sections": [
            {"id": "conventions", "label": "体系与约定", "kind": "text"},
            {"id": "deriv", "label": "推导", "kind": "deriv"},
            {"id": "figure", "label": "示意", "kind": "figure"},
            {"id": "result", "label": "结果", "kind": "key"},
            {"id": "code", "label": "代码接口", "kind": "code"},
            {"id": "verify", "label": "数值验证", "kind": "text"},
            {"id": "pitfalls", "label": "常见误区", "kind": "note", "variant": "warn"},
        ],
    },
    "qa": {
        "label": "概念答疑",
        "eyebrow": "概念答疑 · Q&A",
        "desc": "逐项说明：问题 → 解释 → 相关概念",
        "sections": [
            {"id": "intro", "label": "说明", "kind": "text"},
            {"id": "questions", "label": "问答", "kind": "qa"},
            {"id": "summary", "label": "结论", "kind": "key"},
        ],
    },
}

_ans_VERDICT = {
    "hit":    ("ok",   "命中"),
    "weak":   ("warn", "弱相关 · 不可当证据引用"),
    "doubt":  ("warn", "存疑 · 不可当证据引用"),
    "no_hit": ("mut",  "库内无相关资料"),
}
_ans_DEPTH = {"quick": "快速检索", "deep": "深度检索"}
_ans_SUGGEST_COLS = (("in_library", "库内可查（循引文找到）"),
                ("to_fetch", "建议补库（循引文发现）"),
                ("related", "相关文献"))


# ------------------------------------------------------------------ 渲染工具

def _ans_esc(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def _ans_sup(refs) -> str:
    """正文里的上标引注：一次引用多个时写成 [1,2]。

    每个编号都转义：`refs` 来自模型填的信封，`["<img src=x onerror=…>"]` 旧实现会
    原样拼进 HTML（2026-11-29 实测可执行，且 selfcheck 不报）。校验器另有一道越界检查，
    但校验失败不阻止出页，所以渲染层必须自保。
    """
    if not refs:
        return ""
    return '<sup class="c">[%s]</sup>' % ",".join(_ans_esc(str(r)) for r in refs)


_ans__MATH_SPAN = __import__("re").compile(r"\$([^$\n]{1,400})\$")
_ans_INLINE_TAGS = "sub|sup|i|em|b|strong"     # 只放行**无属性**的行内排版标签


def _ans__md_inline(s) -> str:
    """只处理 `code`、**bold** 与行内公式 $...$；其余按纯文本转义。

    行内公式是唯一允许「不被转义」的内容，所以先切出来占位、转义完再放回
    （放回时仍要转义 TeX 本身，浏览器解码后 MathJax 读到的才是原文）。

    另放行 `sub / sup / i / em / b / strong` 六个无属性标签：化学式与单位的上标下标
    （Fe<sub>3</sub>GaTe<sub>2</sub>、cm<sup>−2</sup>）在纯文本里只能写成平排数字，
    读者会当成正体字符。放行只认「标签名 + 立即闭合」的形态，带属性的写法依旧被转义。
    """
    import re
    s = str(s)
    spans: list = []

    def _stash(m):
        spans.append(m.group(1))
        return "\x00%d\x00" % (len(spans) - 1)

    out = _ans_esc(_ans__MATH_SPAN.sub(_stash, s))
    out = re.sub(r"&lt;(/?)(" + _ans_INLINE_TAGS + r")&gt;", r"<\1\2>", out)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"\x00(\d+)\x00",
                 lambda m: '<span class="tex">$%s$</span>' % _ans_esc(spans[int(m.group(1))]), out)
    return out


def _ans_blk_note(v, spec, env):
    variant = spec.get("variant", "")
    title = spec.get("label") if spec.get("show_title") else ""
    cls = "note" + ((" " + variant) if variant else "")
    t = '<span class="t">%s</span>' % _ans_esc(title) if title else ""
    body = _ans__md_inline(v) if isinstance(v, str) else _ans__md_inline(v.get("text", ""))
    refs = "" if isinstance(v, str) else _ans_sup(v.get("refs"))
    return '<div class="%s">%s<p>%s%s</p></div>' % (cls, t, body, refs)


def _ans_blk_text(v, spec, env):
    if isinstance(v, str):
        return '<p class="lead">%s</p>' % _ans__md_inline(v)
    return '<p class="lead">%s%s</p>' % (_ans__md_inline(v.get("text", "")), _ans_sup(v.get("refs")))


def _ans_as_list(v):
    """块入口的类型归一：字符串当单元素、dict 当单条。

    旧实现直接 `for it in v` —— agent 把单元素数组写成字符串时就会"逐字 bullet"
    （实测：`compare.reading` 整节变成每个字一个 <li>）；`cards` 则会 AttributeError
    丢掉整页。类型归一放在这里，比让每个调用方"记得传数组"可靠得多。
    """
    if v is None or v == [] or v == {}:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [v]
    try:
        return list(v)
    except TypeError:
        return [str(v)]


def _ans_blk_list(v, spec, env):
    v = _ans_as_list(v)
    lis = []
    for it in v:
        if isinstance(it, dict):
            lis.append("<li>%s%s</li>" % (_ans__md_inline(it.get("text", "")), _ans_sup(it.get("refs"))))
        else:
            lis.append("<li>%s</li>" % _ans__md_inline(it))
    return "<ul>%s</ul>" % "".join(lis)


def _ans_blk_steps(v, spec, env):
    v = _ans_as_list(v)
    lis = []
    for i, it in enumerate(v, 1):
        if isinstance(it, dict):
            lis.append('<li><span class="hl">%d</span> %s%s</li>'
                       % (i, _ans__md_inline(it.get("text", "")), _ans_sup(it.get("refs"))))
        else:
            lis.append('<li><span class="hl">%d</span> %s</li>' % (i, _ans__md_inline(it)))
    return "<ol style=\"padding-left:1.6em\">%s</ol>" % "".join(lis)


def _ans__col_num(c) -> bool:
    """该列是否按数字处理：显式 `num`/`numeric` 或 `align:"right"`。

    数字列必须右对齐 + 等宽数字，否则个位/十位/小数点不对齐，列内无法竖向比较
    （GOV.UK 表格组件为此专门有 numeric 变体）。
    """
    if not isinstance(c, dict):
        return False
    return bool(c.get("num") or c.get("numeric") or str(c.get("align") or "") == "right")


def _ans_parse_pipe_table(text):
    """Markdown 管道表 → {columns, rows}。

    agent 写表最自然的动作是直接敲一张 markdown 表（它本来就在写 markdown 答案），
    比让它在 JSON 里手工拼 columns/rows 数组快得多、也不会错行。这里把它接住。
    """
    if not isinstance(text, str) or "|" not in text:
        return None
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    rows_raw = [ln for ln in lines if ln.startswith("|") or "|" in ln]
    if len(rows_raw) < 2:
        return None

    def cells(ln):
        s = ln.strip()
        if s.startswith("|"):
            s = s[1:]
        if s.endswith("|"):
            s = s[:-1]
        return [c.strip() for c in s.split("|")]

    sep_i = None
    for i, ln in enumerate(rows_raw[:3]):
        if re.fullmatch(r"[\s|:\-]+", ln) and "-" in ln and "|" in ln:
            sep_i = i
            break
    if sep_i is None or sep_i != 1:
        return None
    cols = cells(rows_raw[0])
    if not cols:
        return None
    body = [cells(ln) for ln in rows_raw[2:]]
    body = [r for r in body if any(c for c in r)]
    if not body:
        return None
    columns = []
    for j, c in enumerate(cols):
        sample = [r[j] for r in body if j < len(r)]
        numeric = bool(sample) and all(re.fullmatch(r"[+\-−–—~]?\s*[\d.,]+\s*(?:[eE×xX*·^][+\-]?\d+)?\s*[\w%µΩ·/^⁻⁺²³]*",
                                                  s.strip() or "x") for s in sample)
        columns.append({"label": c or ("列%d" % (j + 1)), "num": numeric})
    return {"columns": columns, "rows": body}


def _ans_blk_table(v, spec, env):
    """三线表 + 列内数据可视化（heat=热力着色 / bar=格内条 / num=数字右对齐）。

    v 可以是 {columns, rows} 结构，**也可以直接是 markdown 管道表字符串** —— agent
    本来就在写 markdown，让它顺手敲一张表比让它在 JSON 里拼数组快得多，也不会错行。

    数值列（coll.num / align:"right"）自动右对齐并等宽对齐小数点；`bar` 列额外画一条
    格内条，`heat` 列按列内极值着色 —— 这样"哪个最大"不用读数字就能看出来。
    `rows` 里插一个 "-" 字符串表示分组分隔线（三线表里克制使用）。
    """
    _ans_from_md = isinstance(v, str)
    if _ans_from_md:
        parsed = _ans_parse_pipe_table(v)
        if parsed is None:
            return ('<pre><code>%s</code></pre>' % _ans_esc(v)) if "\n" in v \
                else _ans_blk_text(v, spec, env)
        v = parsed
    if not isinstance(v, dict):
        return _ans_blk_text(str(v), spec, env)
    cols = v.get("columns") or []
    # markdown 管道表没有列 spec：解析器会把数值列标成 num，这里给**第一个数值列**
    # 自动加格内条。旧行为只有显式 bar:true 才画条 —— 于是 agent 直接写 markdown 表时
    # 永远看不到可视化（自检"缺图元 cellbar"暴露的就是它）。
    if _ans_from_md and not any(isinstance(c, dict) and (c.get("bar") or c.get("heat") is not None)
                                for c in cols):
        for c in cols:
            if isinstance(c, dict) and c.get("num"):
                c["bar"] = True
                break
    book = v.get("style", "book") != "grid"
    num_cache = {}
    col_num = {}
    for j, c in enumerate(cols):
        col_num[j] = _ans__col_num(c) or bool(isinstance(c, dict) and c.get("bar"))

    def _cval(cell, j):
        """单元格数值：命中缓存；数字型格内条用数值，字符型退化成字符串长度。"""
        if isinstance(cell, dict):
            return _ans_num_or(_ans_num_parse(cell.get("value", cell.get("text"))), "hi")
        key = str(cell)
        if key not in num_cache:
            rec = _ans_num_parse(cell)
            num_cache[key] = _ans_num_or(rec, "hi") or (len(str(cell)) if str(cell).strip() else None)
        return num_cache[key]

    heat = {}
    for j in range(len(cols)):
        if not (isinstance(cols[j], dict) and (cols[j].get("heat") is not False and cols[j].get("heat"))):
            continue
        vals = [x for x in (_cval(c, j) for c in (r[j] if isinstance(r, list) and j < len(r) else None
                                                 for r in (v.get("rows") or []))) if x is not None]
        if len(vals) >= 2 and max(vals) > min(vals):
            heat[j] = (min(vals), max(vals))
    # 格内条列：按列归一化（列内最大者占满格宽）
    bar_cols = {}
    for j in range(len(cols)):
        if not (isinstance(cols[j], dict) and (cols[j].get("bar") is not False and cols[j].get("bar"))):
            continue
        vals = [x for x in (_cval(c, j) for c in (r[j] if isinstance(r, list) and j < len(r) else None
                                                 for r in (v.get("rows") or []))) if x is not None]
        mx = max(vals) if vals else 0
        bar_cols[j] = mx if mx and mx > 0 else 0

    head = []
    for j, c in enumerate(cols):
        c = c if isinstance(c, dict) else {"label": str(c)}
        head.append('<th scope="col"%s>%s<span class="ar" aria-hidden="true">↕</span></th>'
                    % (' class="num"' if (col_num.get(j) or j in bar_cols) else "",
                       _ans_esc(c.get("label", c.get("id", "")))))
    rows = []
    for row in (v.get("rows") or []):
        if isinstance(row, str) or row is None:
            if str(row).strip() in ("-", "--", "—"):
                rows.append('<tr class="sep"><td colspan="%d"></td></tr>' % max(1, len(cols)))
                continue
            rows.append("<tr><td>%s</td></tr>" % _ans__md_inline(row))
            continue
        tds = []
        for j, cell in enumerate(row):
            cj = cols[j] if j < len(cols) and isinstance(cols[j], dict) else {}
            classes = [x for x in ("k" if j == 0 and not col_num.get(0) else "",
                                   "num" if (col_num.get(j) or j in bar_cols) else "",
                                   "heat" if j in heat else "") if x]
            style = ""
            if j in heat:
                x = _cval(cell, j)
                lo, hi = heat[j]
                t = None if x is None else (0.5 if hi <= lo else (x - lo) / (hi - lo))
                bg = _ans_heat_bg(t, str(cj.get("tone") or "accent"))
                if bg:
                    style = ' style="background:%s"' % bg
            cls = (' class="%s"' % " ".join(classes)) if classes else ""
            if isinstance(cell, dict):
                base = _ans__md_inline(cell.get("text", "")) + _ans_sup(cell.get("refs"))
            else:
                base = _ans__md_inline(cell)
            inner = base
            if j in bar_cols and bar_cols[j]:
                x = _cval(cell, j)
                frac = max(3.0, min(100.0, (x / bar_cols[j]) * 100.0)) if x is not None else 0.0
                thin = ("S" if col_num.get(j) else "")
                barc = ('<span class="cellbar"><i%s style="width:%.1f%%"></i></span>'
                        % ((' class="%s"' % thin) if thin else "", frac))
                if str(base).strip():
                    inner = base + barc
                else:
                    inner = barc
            tds.append("<td%s%s>%s</td>" % (cls, style, inner))
        rows.append("<tr>%s</tr>" % "".join(tds))
    cap = '<caption>%s</caption>' % _ans__md_inline(v["caption"]) if v.get("caption") else ""
    note = '<p class="tnote">%s</p>' % _ans__md_inline(v["note"]) if v.get("note") else ""
    return ('<div class="tablewrap"><table class="%s">%s<thead><tr>%s</tr></thead>'
            '<tbody>%s</tbody></table></div>%s'
            % ("book" if book else "", cap, "".join(head), "".join(rows), note))




def _ans_blk_cards(v, spec, env):
    out = []
    for it in _ans_as_list(v):
        if not isinstance(it, dict):
            it = {"p": str(it)}
        src = it.get("src")
        srch = '<span class="src">%s%s</span>' % (_ans_esc(src), _ans_sup(it.get("refs"))) if (src or it.get("refs")) else ""
        out.append('<div class="card"><h4>%s</h4><p>%s</p>%s</div>'
                   % (_ans__md_inline(it.get("h", "")), _ans__md_inline(it.get("p", "")), srch))
    return '<div class="grid">%s</div>' % "".join(out)


def _ans_blk_timeline(v, spec, env):
    """时间轴：有逐年数值就画曲线，没有就排事件。

    一个字段两种画法，是为了省掉 agent 的一次判断：它只要把「年份 + 数值」填进来，
    渲染器自己决定这是趋势（曲线）还是事件（时间轴）。判断错了也不会崩 ——
    认得出来就画，认不出来就当事件列出来（纯字符串 "2013：…" 也接住）。
    """
    if isinstance(v, dict) and (v.get("series") or v.get("values") or v.get("lines")
                                or v.get("points")) and not v.get("events"):
        fig = _ans_blk_chart(v, spec, env)
        if fig:
            return fig
    evs = []
    if isinstance(v, dict):
        evs = v.get("events") or v.get("items") or []
    elif isinstance(v, list):
        evs = v
    lis = []
    for it in evs or []:
        if isinstance(it, dict):
            lis.append('<li><span class="yr">%s</span>%s%s</li>'
                       % (_ans_esc(it.get("year", "")), _ans__md_inline(it.get("text", "")),
                          _ans_sup(it.get("refs"))))
        else:
            s = str(it)
            m = re.match(r"^\s*((?:19|20)\d{2}[a-z]?)\s*[:：\-–—]?\s*(.*)$", s)
            if m:
                lis.append('<li><span class="yr">%s</span>%s</li>'
                           % (_ans_esc(m.group(1)), _ans__md_inline(m.group(2))))
            else:
                lis.append('<li><span class="yr">·</span>%s</li>' % _ans__md_inline(s))
    return '<ul class="tl">%s</ul>' % "".join(lis)


def _ans_blk_dispute(v, spec, env):
    out = []
    for it in _ans_as_list(v):
        if not isinstance(it, dict):
            it = {"issue": str(it)}
        pos = []
        for p in it.get("positions") or []:
            pos.append('<div class="pos"><b>%s</b> <span class="who">%s</span> %s%s</div>'
                       % (_ans_esc(p.get("claim", "")), _ans_esc(p.get("who", "")),
                          _ans__md_inline(p.get("detail", "")), _ans_sup(p.get("refs"))))
        note = '<div class="note warn">%s</div>' % _ans__md_inline(it["note"]) if it.get("note") else ""
        out.append('<div class="issue"><h4>%s</h4>%s%s</div>'
                   % (_ans_esc(it.get("issue", "")), "".join(pos), note))
    return "".join(out)


def _ans_blk_math(v, spec, env):
    """展示公式。v = TeX 字符串，或 {"tex":..,"no":"(3)","note":..}。

    公式**同时**输出两种形态：给 MathJax 的 `<span class="tex">$$..$$</span>`
    与给离线阅读的 `.math-fallback`（原始 TeX）。MathJax 没加载成功时
    body 会挂上 `no-mathjax`，CSS 自动切到 fallback —— 公式不会消失。
    """
    if isinstance(v, str):
        tex, no, note = v, None, None
    else:
        tex, no, note = v.get("tex", ""), v.get("no"), v.get("note")
    eqno = '<span class="eqno">%s</span>' % _ans_esc(no) if no else ""
    noteh = '<p class="src" style="margin-top:6px">%s</p>' % _ans__md_inline(note) if note else ""
    return ('<div class="math"><span class="tex">$$%s$$</span>'
            '<div class="math-fallback">%s</div>%s</div>%s'
            % (_ans_esc(tex), _ans_esc(tex), eqno, noteh))


_ans_FIGURE_MAX_KB = 200                                    # 单图内联上限（base64 之前）
_ans__FIGURE_MAX_CHARS = int(_ans_FIGURE_MAX_KB * 1024 * 4 / 3)  # base64 膨胀约 33%
_ans_FIGLABELS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"                 # 组图角标：A/B/C…


# 图注开头的图号（Fig. 3. / Figure 2A: / 表 1 / 图 4）——渲染时自动加粗，正文不加。
_ans__FIG_LABEL = __import__("re").compile(
    r"^((?:Fig(?:ure)?s?\.?|Tab(?:le)?\.?|图|表)\s*[0-9]+[A-Za-z]?"
    r"(?:\s*[–—-]\s*[0-9]+[A-Za-z]?)?(?:\s*[.:：])?)")


def _ans_fig_cap(html):
    """图注开头的 `Fig. 3.` 标粗：扫读时先看到图号，后面才是说明。

    只认**纯文本开头**的图号；已经自己写了 `**Fig. 3**`（渲染成 `<strong>`）的跳过，
    不叠两层粗体。
    """
    if not html or html.startswith("<"):
        return html
    m = _ans__FIG_LABEL.match(html)
    if not m:
        return html
    return "<b>%s</b>%s" % (m.group(1).strip(), html[m.end():])


def _ans_fig_src(it):
    return it.get("src") or ("data:image/%s;base64,%s" % (it.get("fmt", "png"), it.get("b64", "")))


def _ans_fig_overflow(src, it):
    """超限的单张图：降级成一句人话 + 图注，不留破图。"""
    return ('<div class="note warn"><span class="t">配图未内联</span><p>图片体积超过内联上限'
            '（%d KB &gt; %d KB），已省略。%s</p></div>'
            % (len(src) * 3 / 4 / 1024, _ans_FIGURE_MAX_KB,
               _ans__md_inline(it.get("caption") or it.get("alt") or "（无图注）")))


def _ans_fig_cell(it, label=None, hover=True):
    """一格图：角标 + 图 +（默认折叠的）图注。超限的格子单独降级，不拖累同组其它图。

    图注默认藏起来、鼠标移上去才浮在图底（`hover=False` 或图里给 `caption_always:true`
    退回常显）。理由：文献图注动辄三四百字，常显会把一张图撑成半屏小字墙；但它又是溯源
    必需的信息，所以不能真删——做成可按需展开的浮层，打印时自动展开。
    """
    src = _ans_fig_src(it)
    if len(src) > _ans__FIGURE_MAX_CHARS:
        return "<figure>%s</figure>" % _ans_fig_overflow(src, it)
    lab = ('<span class="figlab">%s</span>' % _ans_esc(label)) if label else ""
    cap = _ans_fig_cap(_ans__md_inline(it.get("caption", "")))
    alt = _ans_esc(it.get("alt", ""))
    if not cap:
        return ('<figure class="figframe">%s<img src="%s" alt="%s"></figure>'
                % (lab, _ans_esc(src), alt))
    folded = hover and not it.get("caption_always")
    if not folded:
        return ('<figure class="figframe shown">%s<img src="%s" alt="%s">'
                '<figcaption>%s%s</figcaption></figure>'
                % (lab, _ans_esc(src), alt, cap, _ans_sup(it.get("refs"))))
    return ('<figure class="figframe folded" tabindex="0" aria-label="%s">%s'
            '<img src="%s" alt="%s"><span class="fchint" aria-hidden="true">图注</span>'
            '<figcaption>%s%s</figcaption></figure>'
            % (alt or "含图注", lab, _ans_esc(src), alt, cap, _ans_sup(it.get("refs"))))


def _ans_fig_grid(n, items, cols):
    """列模板：显式 cols > 权重 w（fr 配比）> 1–3 张等分 > 4 张以上自适应。"""
    if isinstance(cols, str) and cols.strip().isdigit():
        cols = int(cols.strip())
    if isinstance(cols, int) and 1 <= cols <= 6:
        return "repeat(%d,minmax(0,1fr))" % cols
    ws = []
    for it in items:
        try:
            ws.append(max(0.2, min(6.0, float(it.get("w")))))
        except (TypeError, ValueError):
            ws.append(0.0)
    if any(ws):
        return " ".join("%.2ffr" % (w or 1.0) for w in ws)
    if n <= 3:
        return "repeat(%d,minmax(0,1fr))" % n
    return "repeat(auto-fit,minmax(min(100%,240px),1fr))"


def _ans_blk_figset(v, spec, env):
    """组图。v = {"items": [单图…], "caption":…, "refs":[..], "cols":N, "labels":true}

    每张图各自受 200 KB 内联上限约束（超限的那格降级，其余照常）；列宽由渲染器算，
    窄屏一律回落单列 —— 调用方只给图与图注，不写百分比宽度。
    """
    items = [it for it in (v.get("items") or []) if isinstance(it, dict)]
    if not items:
        return ""
    n = len(items)
    labels = v.get("labels", True)
    hover = v.get("hover", True)
    cells = []
    for i, it in enumerate(items):
        lab = it.get("label")
        if lab is None and labels and n > 1 and i < len(_ans_FIGLABELS):
            lab = _ans_FIGLABELS[i]
        cells.append(_ans_fig_cell(it, lab or None, hover=hover))
    grid = _ans_fig_grid(n, items, v.get("cols"))
    cap = v.get("caption") or v.get("text")
    figcap = ('<div class="figcap">%s%s</div>'
              % (_ans__md_inline(cap), _ans_sup(v.get("refs")))) if cap else ""
    return ('<div class="figset" data-n="%d" style="grid-template-columns:%s">%s</div>%s'
            % (n, grid, "".join(cells), figcap))


def _ans_blk_figure(v, spec, env):
    """配图。单图 v = {"src": "data:image/png;base64,...", "caption":.., "refs":[..]}

    多图两种写法：`[...]`（等分网格）或 `{"items": [...], "caption":…, "cols":N}`。
    超过上限**不内联**：base64 有 ~33% 膨胀、不能缓存、不能增量解码，单份文件动辄
    上 MB，会把"打开就有感觉"变成"打开要等"。降级成一句人话 + 图注，不留破图。
    """
    if isinstance(v, list):
        return _ans_blk_figset({"items": v}, spec, env)
    if isinstance(v, dict) and isinstance(v.get("items"), list):
        return _ans_blk_figset(v, spec, env)
    v = v if isinstance(v, dict) else {}
    src = _ans_fig_src(v)
    if len(src) > _ans__FIGURE_MAX_CHARS:
        return _ans_fig_overflow(src, v)
    return _ans_fig_cell(v, None, hover=v.get("hover", True))


def _ans_blk_code(v, spec, env):
    return '<pre><code>%s</code></pre>' % _ans_esc(v.get("text", "") if isinstance(v, dict) else v)


def _ans_blk_key(v, spec, env):
    """要点盒。v = {"title":..,"items":[str | {text,refs}]} 或直接 items 列表。"""
    if isinstance(v, dict):
        title, items = v.get("title"), _ans_as_list(v.get("items"))
    else:
        title, items = None, _ans_as_list(v)
    t = "<h4>%s</h4>" % _ans__md_inline(title) if title else ""
    lis = []
    for it in items:
        if isinstance(it, dict):
            lis.append("<li>%s%s</li>" % (_ans__md_inline(it.get("text", "")), _ans_sup(it.get("refs"))))
        else:
            lis.append("<li>%s</li>" % _ans__md_inline(it))
    return '<div class="key">%s<ul>%s</ul></div>' % (t, "".join(lis))


def _ans_blk_qa(v, spec, env):
    """问答块。v = [{"q":.., "a":[str | {text,refs}], "rel":..}]（rel = 相关概念/延伸）"""
    out = []
    for it in _ans_as_list(v):
        if not isinstance(it, dict):
            it = {"q": str(it), "a": []}
        paras = []
        for p in (it.get("a") or []):
            if isinstance(p, dict):
                paras.append("<p>%s%s</p>" % (_ans__md_inline(p.get("text", "")), _ans_sup(p.get("refs"))))
            else:
                paras.append("<p>%s</p>" % _ans__md_inline(p))
        rel = '<div class="rel">%s</div>' % _ans__md_inline(it["rel"]) if it.get("rel") else ""
        out.append('<div class="qa"><h4>%s</h4><div class="a">%s</div>%s</div>'
                   % (_ans__md_inline(it.get("q", "")), "".join(paras), rel))
    return "".join(out)


def _ans_blk_deriv(v, spec, env):
    """推导步骤：v = [{"h":.., "p":.., "tex":.., "no":"(3)", "refs":[..]}]"""
    out = []
    for i, it in enumerate(_ans_as_list(v), 1):
        if not isinstance(it, dict):
            it = {"h": str(it)}
        out.append("<h3><span class=\"hl\">%d</span> %s</h3>" % (i, _ans__md_inline(it.get("h", ""))))
        if it.get("p"):
            out.append("<p>%s%s</p>" % (_ans__md_inline(it["p"]), _ans_sup(it.get("refs"))))
        if it.get("tex"):
            out.append(_ans_blk_math({"tex": it["tex"], "no": it.get("no")}, spec, env))
    return "".join(out)


# ------------------------------------------------------------------ 可视块辅助
# 设计口径（#8）：**agent 只填数据，引擎负责一切计量**。
# 轴的上下界、刻度、条长、列热度、Top-N 排序、单位归一 —— 都在引擎侧算好。
# 理由是两侧成本不对称：引擎多算一次是零成本的纯函数，agent 多填一个字段是每轮
# 都要付的 token 与出错机会（轴界填错还会画出一张误导人的图）。
#
# 同时**宽容解析**：agent 把数字写成 "10⁶–10⁷"、"1e-3"、"$2.5\times10^4$"、
#   3.2 V 都接受；认不出来就把原文当一行文字渲染，绝不抛异常（渲染是最后一跳，
#   坏了整份答案就没了）。
_UNIT_MAP = {
    "\\%": "%", "\\mu": "µ", "\\Omega": "Ω", "\\times": "×",
    "\\pm": "±", "\\cdot": "·", "\\degree": "°", "\\circ": "°",
    "\\aa": "Å", "\\text": "", "\\mathrm": "", "\\,": " ", "\\;": " ",
}
_SUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_AXIS_SNAP = (1, 2, 2.5, 5, 10)
_AXIS_SUB = (0.1, 0.2, 0.25, 0.5, 1)


def _ans_tex_to_text(s) -> str:
    """TeX 片段 → 可读纯文本（只处理单位/数字里真会出现的那些记号）。"""
    t = str(s or "")
    for k, v in _UNIT_MAP.items():
        t = t.replace(k, v)
    t = t.replace("\\", "")
    return re.sub(r"\s+", " ", t).strip()


def _ans_fmt_num(x, as_power=False, force_sci=False) -> str:
    """数字 → 人读字符串。

    三种显示档，按"读者要拿它做什么"选：
      · as_power  整数次幂写成 10⁵ —— 对数轴刻度必须这样，否则 "1×10⁶ / 100,000 /
                  10,000" 混排，量级要逐个数字去数；
      · force_sci 一根轴跨了 4 个数量级时全部走科学计数，避免同一根轴上两种写法；
      · 默认      常规量级给千分位（10,000），极大/极小给 3 的倍数指数（1×10⁶）。
    """
    if not isinstance(x, float):
        return str(x)
    if x != x:                                                  # NaN
        return "—"
    if not math.isfinite(x):                                    # ±inf（JSON 的 1e400 也会给 inf）
        return "—"
    if x == 0:
        return "0"
    a = abs(x)
    if a < 1e-300 or a > 1e300:
        # 次正规数 / 极端值：再往下算 10**e3 会下溢成 0（除零）或溢出。直接给浮点科学计数。
        return "%.0e" % x
    sup = str.maketrans("0123456789-+", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺")
    if as_power and a > 0:
        e = math.log10(a)
        if abs(e - round(e)) < 1e-9:
            return "10%s" % str(int(round(e))).translate(sup)
    if force_sci or a >= 1e6 or a < 1e-3:
        e = int(math.floor(math.log10(a)))
        e3 = int(round(e / 3.0)) * 3
        m = x / (10.0 ** e3)
        if 0.1 <= abs(m) < 1000:
            ms = ("%.1f" % m).rstrip("0").rstrip(".")
            return "%s×10%s" % (ms, str(e3).translate(sup))
    if a >= 1000:
        return "{:,}".format(int(round(x)))
    if a >= 1:
        return ("%.3f" % x).rstrip("0").rstrip(".")
    return ("%.4f" % x).rstrip("0").rstrip(".")


def _ans_num_normalize(s):
    """把各种科学计数写法折成 float() 认得的 `1.5e4` 形式。

    **为什么是一个左到右的扫描器，而不是几条 re.sub**：可选的乘号让 `re.sub` 之间会互相
    吃掉对方的结果 —— "3.2×10^4" 里 "10^4" 先被折成 "1e4"，于是变成 "3.2×1e4"（=32000 正确，
    但中间的 "3.2×" 被留下，后续匹配收成 3.2）；"10⁶" 先折成 "10e6"（=10⁷，错 10 倍）。
    用扫描器一次看清 "尾数 [×10] 指数"，这类"规则互相嵌套"的错就不可能出现。

    扫描规则（命中即整段消费）：
      `尾数 [×|x|*|·] 10 指数` → `尾数e指数`   （跳过乘号与底数）
      `尾数 指数`             → `尾数e指数`   （"3.2⁴"、"10^6"）
    """
    s = str(s)
    out, i, n = [], 0, len(s)
    mant = re.compile(r"\d+\.?\d*|\.\d+")
    # 乘号后面必须**连着**底数，指数另算：写成 `[*×]\s*10\s*<$指数>` 会把 "4×10³ cm⁻²" 里的
    # "³" 漏给外层（实测单位被解析成 "0³ cm⁻²"），因为底数 10 与指数之间的上标被拆散了。
    times = re.compile(r"\s*[*×xX·]\s*(?=10(?![.0-9]))")
    base10 = re.compile(r"10(?![.0-9])")
    caret = re.compile(r"\s*\^\s*\{?\s*([+-]?\d{1,3})\s*\}?")
    sup = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+")

    def sup_digits(tok):
        return "".join(c.translate(_SUP_DIGITS) for c in tok)

    def exponent(text, pos):
        """"<pos> 处若是指数（^n 或上标），返回 (exponent_string, end)；否则 (None, pos)。"""
        mc = caret.match(text, pos)
        if mc:
            return mc.group(1), mc.end()
        ms = sup.match(text, pos)
        if ms:
            return sup_digits(ms.group(0)), ms.end()
        return None, pos

    while i < n:
        m = mant.match(s, i)
        if not m:
            out.append(s[i])
            i += 1
            continue
        num = m.group(0)
        j = m.end()
        mt = times.match(s, j)
        if mt:
            mb = base10.match(s, mt.end())
            if mb:
                exp, k = exponent(s, mb.end())
                if exp is not None:
                    out.append(num + "e" + exp)
                    i = k
                    continue
        exp, k = exponent(s, j)
        if exp is not None:
            # 底数就是 10（"10^6"）时把 10 折进指数；否则按 尾数×10^exp 处理
            out.append(("1e" + exp) if num in ("10", "10.0") else (num + "e" + exp))
            i = k
            continue
        out.append(num)
        i = j
    return "".join(out)


# 数字匹配。三条硬要求，每条都对应一次实测到的错值：
#   ① 尾数的写法会决定匹配停在哪：`\d*\.?\d+` 会停在 "3" 上，把 "3.2e4" 读成 3，
#      所以用 `\d+\.?\d*|\.\d+`；
#   ② 指数要**先窄后宽**：先认 `e±n`（规整后的真正形式），再认 `×10^n`（规整前的形态），
#      最后才认光秃秃的 `^n`。顺序反了，"3.2×10^4" 会被 `^n` 分支从 "3.2" 处收成 3.2；
#   ③ `×10` 形态下幂次是**必需**的，不能整体做成可选，否则匹配器接受 "…×10" 就收工。
_ANS_MANT = r"[+-]?(?:\d+\.?\d*|\.\d+)"
_ANS_EXP = (r"(?:[eE][+-]?\d{1,3}"
            r"|[*×xX·]\s*10\s*\^\s*\{?\s*[+-]?\d{1,3}\s*\}?"
            r"|\^\s*\{?\s*[+-]?\d{1,3}\s*\}?)?")
_ANS_NUM = _ANS_MANT + _ANS_EXP
_ANS_RANGE_SEP = r"(?:\.\.\.|…|至|到|~|～|[-–—])"


def _ans_num_spans(text):
    """按出现顺序找数字，返回 [(start, end, value, is_range)]。

    **在规整后的文本上匹配**（"10^6"、"3.2×10^4"、"10⁶" 都已折成 1e6 形式），
    这样一条正则就能覆盖所有科学计数写法，不必为每种写法开分支。
    """
    out = []
    i, n = 0, len(text)
    range_re = re.compile(r"(" + _ANS_NUM + r")\s*" + _ANS_RANGE_SEP + r"\s*(" + _ANS_NUM + r")")
    single_re = re.compile(_ANS_NUM)

    def f(s):
        try:
            return float(str(s).replace(",", ""))
        except (ValueError, TypeError):
            return None

    while i < n:
        m = range_re.match(text, i)
        if m:
            a, b = f(m.group(1)), f(m.group(2))
            if a is not None and b is not None:
                lo, hi = (a, b) if a <= b else (b, a)
                out.append((i, m.end(), 0.5 * (lo + hi), True, lo, hi))
                i = m.end()
                continue
        m = single_re.match(text, i)
        if m and m.group(0).strip():
            v = f(m.group(0))
            if v is not None:
                out.append((i, m.end(), v, False, v, v))
                i = m.end()
                continue
        i += 1
    return out


def _ans_num_parse(raw):
    """鲁棒数值解析。返回 {"v","nums","raw","unit","text"}；没有数字则 {"text":原文}。

    agent 会写成什么样是定不死的（"10⁶–10⁷"、"3.2 V"、"1e6"、"10^6"、"$2.5\\times10^4$"、
    ">50"、"未报告" 都会出现），所以目标不是"支持所有写法"，而是两条硬约束：
      ① 认得的写法必须解析**正确** —— 解析错比不解析更糟：图照画，只是画错；
      ② 认不得的必须**退回原文**当文字渲染，绝不编一个数出来。
    """
    out = {"v": None, "nums": [], "raw": "", "unit": "", "text": None, "is_range": False}
    if raw is None or isinstance(raw, bool):
        return out
    if isinstance(raw, (int, float)):
        v = float(raw)
        out.update(v=v, nums=[v], raw=_ans_fmt_num(v))
        return out
    if not isinstance(raw, str):
        return out

    work = clean(_ans_tex_to_text(re.sub(r"\$+", "", raw.strip())))   # $ 壳 + TeX 宏（\times→×）
    # 带花括号的指数（10^{4}）先拾平，否则 _ans_num_spans 只认 10^4。
    work = re.sub(r"\^\s*\{([+-]?\d+)\}", r"^\1", work)
    if not work:
        return out
    out["raw"] = work
    # 千分位先去掉："1,234" 里的逗号会让数字被切成两段（实测解析成 1）。
    # 只在"逗号后恰好三位数字"的位置去，避免误伤 "1,2" 这种列举。
    body = re.sub(r"(?<=\d),(?=\d{3}\b)", "", work).replace("\u2212", "-")
    norm = _ans_num_normalize(body)
    spans = _ans_num_spans(norm)
    if not spans:
        out["text"] = work
        return out
    out["nums"] = [s[2] for s in spans]
    out["v"] = spans[0][2]
    out["is_range"] = bool(spans[0][3])
    if out["is_range"]:
        # 区间的两个端点要能分别取到（画条时下界给起点、上界给右端）。
        # 不存端点、让调用方事后从文本里再猜一次，是"同一个问题解两遍而且解得不一样"。
        a, b = spans[0][2] - spans[0][4], spans[0][2] + spans[0][4]
        out["lo"], out["hi"] = (a, b) if a <= b else (b, a)
    else:
        out["is_range"] = bool(spans[0][3])
    out["lo"], out["hi"] = spans[0][4], spans[0][5]
    # 单位 = 最后一个数字之后剩下的文字（"4×10³ cm⁻²" → "cm⁻²"）：取不到再往前看
    # **必须用 norm 的索引**：spans 是在规整后的串上量出来的，而 "10⁴"→"1e4" 会改变长度
    # （实测：拿 body 去切会切出 "0³ cm⁻²"、"0^4" 这样的残段当单位）。
    tail = norm[spans[-1][1]:].strip(" \t,;:()[]{}（）、，。±·")
    if not tail and spans[0][0] > 0:
        tail = norm[:spans[0][0]].strip(" \t,;:()[]{}（）、，。±·<=≥≤>")
    if tail:
        out["unit"] = _ans_tex_to_text(tail).strip()[:12]
    return out


def _ans_fmt_with_unit(rec, unit="", dash="–") -> str:
    """(值或区间, 单位) → 显示字符串；单位优先取记录自带的。"""
    r = rec or {}
    u = r.get("unit") or unit or ""
    if r.get("text"):
        return str(r["text"])
    nums = r.get("nums") or []
    # 区间显示：`nums` 只存了一个（区间折成的中点）的旧实现永远走不到下面这个分支，
    # 于是 "852–934" 被印成 "893"。以解析记录里的 is_range/lo/hi 为准。
    if r.get("is_range") and r.get("lo") is not None and r.get("hi") is not None:
        return "%s%s%s%s" % (_ans_fmt_num(r["lo"]), dash, _ans_fmt_num(r["hi"]),
                             (" " + str(u)) if u else "")
    if len(nums) >= 2 and re.search(r"[-–—~]\s*[-+]?\d", r.get("raw") or ""):
        return "%s%s%s" % (_ans_fmt_num(nums[0]), dash, _ans_fmt_num(nums[1]))
    v = r.get("v")
    return _ans_fmt_num(v) if v is not None else ""


def _ans_num_or(rec, want="v", unit_div=None):
    """从**解析记录**里取数值：want='v' 代表值 / 'hi' 区间上界 / 'lo' 区间下界。

    注意入参是 _ans_num_parse 的返回记录，不是原始字符串也不是数字列表 ——
    早期版本从 `nums` 列表里取，`nums` 是"文本里出现的所有数字"（包含年份、阈值那些），
    max() 取到的是别处的数。端点必须由 span 直接给出。
    """
    r = rec if isinstance(rec, dict) else _ans_num_parse(rec)
    if not r or r.get("v") is None:
        return None
    v = {"v": r.get("v"), "hi": r.get("hi"), "lo": r.get("lo")}.get(want, r.get("v"))
    if v is None:
        return None
    if unit_div:
        v = v * unit_div
    return float(v)


def _ans_nice_ceil(v, frac=True):
    """把上界抬到 1/2/2.5/5/10 × 10ⁿ（轴读数必须是人能心算的数）。"""
    if v is None or v != v or v <= 0:
        return 1.0
    e = math.floor(math.log10(v))
    for m in _AXIS_SNAP:
        cand = m * (10.0 ** e)
        if cand >= v * (1 - 1e-9):
            return cand
    return 10.0 * (10.0 ** e)


def _ans_nice_ticks(lo, hi, n=5, log=False) -> list:
    """刻度数组：线性优先落在 1/2/2.5/5 的整数倍上，步长不足则退到 0.25 的倍数。"""
    if log:
        import math as _m
        a, b = max(lo, 1e-12), max(hi, 1e-12)
        e0, e1 = _m.floor(_m.log10(a)), _m.ceil(_m.log10(b))
        return [10.0 ** e for e in range(e0, e1 + 1)]
    if hi <= lo:
        return []
    span = float(hi - lo)
    for divs in (n, n - 1, n + 1, 4, 3, 6, 2):
        if divs < 2:
            continue
        coarse = span / float(divs)
        e = math.floor(math.log10(coarse))
        for m in _AXIS_SNAP:
            step = m * (10.0 ** e)
            if step * divs < span * 0.8:
                continue
            if abs(round(step / (10.0 ** e), 6) - 2.5) < 1e-9:
                continue                                       # 2.5 的倍数不给出干净刻度
            start = math.ceil(lo / step - 1e-9) * step
            ticks = []
            v = start
            while v <= hi + step * 1e-6 and len(ticks) < 30:
                ticks.append(round(v / step) * step)
                v += step
            if len(ticks) >= 3:
                return ticks
    for divs in (5, 4, 3, 6):
        step = span / float(divs)
        e = math.floor(math.log10(step))
        for m in _AXIS_SUB:
            s = m * (10.0 ** e)
            if abs(s - step) / step < 0.3:
                step = s
                break
        ticks, v, k = [], lo, 0
        while v <= hi + step * 1e-6 and k < 30:
            ticks.append(round(v / step) * step)
            v += step
            k += 1
        if len(ticks) >= 3:
            return ticks
    return [lo, (lo + hi) / 2.0, hi]


def _ans_scale_pct(v, lo, hi, log=False):
    """数值 → 0..1（用于条长与刻度定位）。log=True 时按对数轴换算。"""
    if v is None:
        return None
    if log and lo > 0 and hi > 0 and v > 0:
        span = math.log10(float(hi)) - math.log10(float(lo))
        return 0.0 if span <= 0 else (math.log10(float(v)) - math.log10(float(lo))) / span
    span = float(hi - lo)
    if span <= 0:
        return 0.0
    return (float(v) - lo) / span


_VAR_RGB = {"accent": (31, 95, 168), "accent-2": (13, 107, 82),
            "warn": (138, 90, 0), "danger": (138, 31, 31)}


def _ans_heat_bg(t, tone="accent"):
    """按强度 t∈[0,1] 生成热力底色。

    用 alpha 叠加而不是自己插值 RGB：暗色模式下 --paper 是深色，插值出来的淡色块
    会把文字埋掉；半透明叠加在两种模式下都自动适配。
    """
    if t is None:
        return ""
    tot = _VAR_RGB.get(tone, (31, 95, 168))
    al = 0.0 if t <= 0.001 else min(0.55, 0.06 + 0.49 * (t ** 0.85))
    return "rgba(%d,%d,%d,%.3f)" % (tot[0], tot[1], tot[2], al)


# ------------------------------------------------------------------ 块渲染器

def _ans_blk_bars(v, spec, env):
    """数值条：一个量级一行，条长即大小（rank / compare / 任何"谁多谁少"）。

    v 可给 items 列表，也可直接给列表。每项 {label|name, value|values|[..]|range,
    unit, obj|goal|target, thr|threshold|limit, note, tone, hi}。
    obj/thr 画成同一根条上的虚线标记（目标准线 / 超标红线），量程自动取
    max(最大值, 目标, 阈值) —— agent 不必自己定轴。
    """
    d = v if isinstance(v, dict) else {"items": v}
    items = d.get("items") or d.get("rows") or d.get("list") or []
    if not isinstance(items, list):
        return _ans_blk_list(v, spec, env)
    unit0 = d.get("unit") or ""
    if not items:
        return _ans_blk_text(str(d.get("note") or "（无数据）"), spec, env)

    recs, texts = [], []
    for it in items:
        if isinstance(it, dict):
            raw = it.get("value", it.get("values", it.get("range", it.get("v"))))
            if isinstance(raw, list) and raw and not isinstance(raw[0], (int, float)):
                texts.append({"label": it.get("label") or it.get("name") or "",
                              "text": " ".join(str(x) for x in raw)})
                continue
            rec = _ans_num_parse(raw)
            if rec.get("text") and rec.get("v") is None:
                texts.append({"label": it.get("label") or it.get("name") or "", "text": rec["text"]})
                continue
            rec["label"] = str(it.get("label") or it.get("name") or "")
            rec["unit"] = it.get("unit") or rec.get("unit") or unit0
            rec["note"] = it.get("note")
            rec["tone"] = it.get("tone") or it.get("variant") or ""
            rec["obj"] = _ans_num_parse(it.get("obj", it.get("goal", it.get("target")))).get("v")
            rec["thr"] = _ans_num_parse(it.get("thr", it.get("threshold", it.get("limit")))).get("v")
        else:
            rec = _ans_num_parse(it)
            rec["label"] = ""
            rec["unit"] = unit0
            if rec.get("v") is None:
                texts.append({"label": "", "text": rec.get("text") or str(it)})
                continue
        recs.append(rec)

    if not recs:
        return _ans_blk_list(texts, spec, env)

    vals = [r["v"] for r in recs if r.get("v") is not None]
    marks = [x for x in [r.get("obj") for r in recs] + [r.get("thr") for r in recs]
             if isinstance(x, (int, float))]
    vmax = max(vals) if vals else 1.0
    if marks:
        vmax = max(vmax, max(marks))
    log = bool(d.get("log"))
    if log:
        # 对数轴：取严格包住所有数值与标记的 10 的幂，条长才不会被压扁或溢出
        live = [v for v in (vals + marks) if v and v > 0]
        vmin = 10.0 ** math.floor(math.log10(max(min(live), 1e-12))) if live else 1.0
        top = 10.0 ** math.ceil(math.log10(max(live) if live else 10.0))
        if not (vmin < (max(live) if live else 1.0)):
            top = vmin * 10.0
    else:
        # 负值不能当 0 画：旧实现 vmin 恒 0，全负数据集的轴变成 0..|max|、
        # 单条负值宽度恒 0（-5 画出来是空条 + "-5–-5" 标签）。
        data_lo = min(vals + marks) if (vals or marks) else 0.0
        humax = max(vmax, 0.0)
        want_min, want_max = d.get("min"), d.get("max")
        vmin = float(want_min) if want_min is not None else (
            -_ans_nice_ceil(abs(min(0.0, data_lo)) * 1.04) if data_lo < 0 else 0.0)
        top = float(want_max) if want_max is not None else (
            _ans_nice_ceil(humax * 1.04) if humax > 0 else 0.0)
        if top <= vmin:
            top = vmin + 1.0
    ticks = _ans_nice_ticks(vmin, top, 5, log=log)

    rows = []
    for i, r in enumerate(recs, 1):
        v, tone = r.get("v"), (r.get("tone") or "")
        vhi, vlo = r.get("hi"), r.get("lo")
        # 单值条从轴起点画到该值；区间值从下界画到上界。区间必须看解析记录里的
        # is_range/lo/hi —— 区间在 nums 里只留了中点，所以“nums 有两个”的分支是死代码。
        if r.get("is_range") and vlo is not None and vhi is not None and vhi >= vlo:
            span_lo, span_hi, wide = vlo, vhi, True
        elif vhi is not None and v is not None and vhi > v + max(abs(v), 1e-12) * 0.02:
            # 旧判据 `vhi > v * 1.02` 对负数恒真（-5 > -5.1），负值因此被当成“宽条”
            # 且 span_lo = span_hi = v → 宽度 0。
            span_lo, span_hi = v, vhi
            wide = True
        elif v is None:
            span_lo = span_hi = None
            wide = False
        elif log:
            span_lo, span_hi = vmin, v
            wide = False
        elif v < 0:
            span_lo, span_hi = v, 0.0
            wide = False
        else:
            span_lo, span_hi = 0.0, v
            wide = False
        p_lo = _ans_scale_pct(span_lo, vmin, top, log) or 0.0
        p_hi = _ans_scale_pct(span_hi, vmin, top, log)
        p_hi = p_lo if p_hi is None else p_hi
        p_lo = max(0.0, min(p_lo, 1.0))
        p_hi = max(p_lo, min(p_hi, 1.0))
        bar = ('<span class="vbar%s%s" style="left:%.4f%%;width:%.4f%%">'
               % (" hi" if tone == "hi" else (" warn" if tone == "warn" else
                  (" bad" if tone == "bad" else (" mut" if tone == "mut" else ""))),
                  " thin" if wide else "", p_lo * 100.0, max(p_hi - p_lo, 0.0) * 100.0))
        if wide:
            # 宽条的内部标签要用**区间两端**（span_lo/span_hi），不是 v/vhi：区间记录的
            # v 是中点，直接拼会印出 "893–934"（假的实测点与假区间）。
            bar += '<span class="vl">%s</span>' % _ans_esc(
                "%s–%s" % (_ans_fmt_num(span_lo), _ans_fmt_num(span_hi)))
        bar += "</span>"
        marks_h = ""
        for key, cls in (("obj", "vobj"), ("thr", "vthr")):
            mv = r.get(key)
            if isinstance(mv, (int, float)):
                mp = _ans_scale_pct(mv, vmin, top, log)
                if mp is not None and 0.0 <= mp <= 1.0:
                    marks_h += '<span class="%s" style="left:%.4f%%"></span>' % (cls, mp * 100.0)
        num = _ans_fmt_with_unit(r, unit0)
        u = r.get("unit") or unit0
        numh = (_ans_esc(num) + ('<span class="unit">%s</span>' % _ans_esc(u)) if u else _ans_esc(num))
        if d.get("fold") and i <= len(recs) - 1 and v and recs[0].get("v"):
            topv = recs[0]["v"]
            if isinstance(topv, (int, float)) and topv:
                numh += '<span class="fold">%s×</span>' % _ans_fmt_num(round(topv / v, 1))
        lbl = _ans__md_inline(r.get("label") or "")
        if r.get("note"):
            lbl += '<span class="sub">%s</span>' % _ans__md_inline(r["note"])
        rows.append('<div class="vrow"><div class="vlbl">%s</div>'
                    '<div class="vnum">%s</div>'
                    '<div class="vtrack">%s%s</div></div>'
                    % (lbl, numh, marks_h, bar))

    for t in texts:
        rows.append('<div class="vrow"><div class="vlbl">%s</div>'
                    '<div class="vnum" style="grid-column:2/-1;text-align:left;font-weight:400">%s</div>'
                    '<div></div></div>'
                    % (_ans__md_inline(t.get("label") or ""), _ans__md_inline(t.get("text") or "")))

    axis = ""
    if ticks and d.get("axis", True):
        axis = '<div class="vaxis">%s</div>' % "".join(
            '<span class="tk%s" style="left:%.4f%%">%s</span>'
            % (" first" if abs((_ans_scale_pct(t, vmin, top, log) or 0.0)) < 0.02 else "",
               max(0.0, min(1.0, _ans_scale_pct(t, vmin, top, log) or 0.0)) * 100.0,
               _ans_esc(_ans_fmt_num(t)))
            for t in ticks)
    head = ('<div class="vrow head"><div class="vlbl">%s</div><div class="vnum">%s</div>'
            '<div class="vaxhead">%s</div></div>'
            % (_ans_esc(d.get("label") or ""), _ans_esc(d.get("value_label") or ""),
               _ans_esc(d.get("axis_label") or (d.get("unit_label") or ""))))

    stats = ""
    if d.get("stats") is not False and len(vals) >= 2:
        bits = ["n=<b>%d</b>" % len(vals)]

        def _peak(rec):
            # 区间值的“最高”取上界，不取中点：否则 852–934 会报成“最高 893”（假的实测点）。
            if rec.get("is_range") and rec.get("hi") is not None:
                return rec["hi"]
            return rec.get("v")

        top_i = max(range(len(recs)),
                    key=lambda k: _peak(recs[k]) if _peak(recs[k]) is not None else -1e18)
        top_rec = recs[top_i]
        top_v = _peak(top_rec)
        top_u = top_rec.get("unit") or unit0
        top_txt = ((_ans_fmt_num(top_v) + ((" " + str(top_u)) if top_u else ""))
                   if top_v is not None else "—")
        bits.append("最高 <b>%s</b>%s" % (_ans_esc(top_txt),
                                         ("（%s）" % _ans_esc(top_rec.get("label"))) if top_rec.get("label") else ""))
        _hi = [x for x in (_peak(r) for r in recs) if x is not None]
        _lo = [(r["lo"] if r.get("is_range") and r.get("lo") is not None else r.get("v"))
               for r in recs]
        _lo = [x for x in _lo if x is not None]
        if _hi and _lo and all(x > 0 for x in _hi) and min(_lo) > 0:
            bits.append("最大/最小 <b>%s×</b>" % _ans_fmt_num(round(max(_hi) / min(_lo), 1)))
        elif any(x < 0 for x in _lo) and any(x > 0 for x in _hi):
            bits.append("含负值")
        stats = '<div class="vstats">%s</div>' % " · ".join("<span>%s</span>" % b for b in bits)

    legend = ""
    if any(isinstance(r.get("obj"), (int, float)) for r in recs) or \
       any(isinstance(r.get("thr"), (int, float)) for r in recs):
        li = []
        if any(isinstance(r.get("obj"), (int, float)) for r in recs):
            li.append('<span><i></i>目标</span>')
        if any(isinstance(r.get("thr"), (int, float)) for r in recs):
            li.append('<span><i class="bad"></i>阈值</span>')
        legend = '<div class="vlegend">%s</div>' % "".join(li)

    note = '<p class="tnote">%s</p>' % _ans__md_inline(d["note"]) if d.get("note") else ""
    return ('<div class="vbars">%s%s%s%s%s%s</div>'
            % (stats, head, "".join(rows), axis, legend, note))


def _ans_chart_fallback(d):
    """画不出来时**把 agent 给的原值显示出来**，而不是一句"无法绘制"。

    渲染层是最后一跳：静默吞掉内容等于用户以为"这题本来就没数据"。把原值摊开，
    用户能立刻看出是 agent 填错了形状，也能读到本该看到的内容。
    """
    bits = []
    for key in ("series", "values", "points", "data", "lines"):
        v = (d or {}).get(key)
        if v is None:
            continue
        if isinstance(v, list):
            for item in v[:4]:
                if isinstance(item, dict):
                    bits.append((str(item.get("name") or item.get("label") or "") + " " +
                                 " ".join(str(x) for x in
                                          (item.get("values") or item.get("points") or [])[:8])).strip())
                elif isinstance(item, (list, tuple)):
                    bits.append(" ".join(str(x) for x in item[:8]))
                else:
                    bits.append(str(item))
        elif isinstance(v, dict):
            bits.append(" ".join(str(x) for x in (v.get("values") or [])[:8]) or str(v)[:80])
        else:
            bits.append(str(v)[:80])
    for key in ("x", "xs", "labels", "caption", "note"):
        v = (d or {}).get(key)
        if isinstance(v, list):
            bits.append("、".join(str(x) for x in v[:8]))
        elif v:
            bits.append(str(v)[:120])
    body = " ".join(b for b in bits if b.strip())
    return ('<div class="vchart-txt">%s</div>'
            % _ans__md_inline("（本块没被识别成可绘制的序列，原样列出）" + (body or "（空）")))


def _ans_chart_series(series):
    """把折线序列写成 SVG：网格 + 轴 + 折线 + 端点标注（全部由引擎算）。"""
    d = series if isinstance(series, dict) else {"values": series}
    xs = d.get("x") or d.get("xs") or d.get("labels")
    vals = d.get("values", d.get("points", d.get("data")))
    if isinstance(vals, list) and vals and isinstance(vals[0], dict):
        pts = [(p.get("x"), p.get("y")) for p in vals]
        xs = xs or [p[0] for p in pts]
        vals = [p[1] for p in pts]
    nums = []
    for raw in (vals or []):
        rec = _ans_num_parse(raw)
        nums.append(rec.get("v"))
    keep = [i for i, n in enumerate(nums) if isinstance(n, (int, float))]
    if len(keep) < 2:
        return None
    ys = [nums[i] for i in keep]
    if xs and len(xs) >= len(nums):
        labels = [str(xs[i]) for i in keep]
    else:
        labels = [str(i + 1) for i in keep]
    log = bool(d.get("log"))
    lo, hi = min(ys), max(ys)
    if log:
        # 对数轴：两端都取**严格包住数据**的 10 的幂，再把刻度裁剪到轴内。
        # 不这么做的话 ceil 出来的上界会高于数据最大值，而刻度循环仍以数据最大值
        # 为界 —— 于是一个超出轴范围的刻度（实测 "100"）会印在轴外面。
        lo = 10.0 ** math.floor(math.log10(max(lo, 1e-12)))
        hi = 10.0 ** math.ceil(math.log10(max(hi, 1e-12)))
    else:
        if lo > 0:
            lo = 0.0 if d.get("zero", True) else _ans_nice_ceil(lo) - _ans_nice_ceil(hi - lo)
            lo = max(0.0, lo)
        else:
            pad = (hi - lo) * 0.08 or 1.0
            lo, hi = lo - pad, hi + pad
        hi = _ans_nice_ceil(max(hi, lo + 1e-9) * 1.02)
    ticks = _ans_nice_ticks(lo, hi, 5, log=log)
    if ticks:
        lo, hi = min(lo, ticks[0]), max(hi, ticks[-1])

    # 绘图区留白：顶部 24 给最高那条刻度文字（15 时会被框线压住，实测"100"贴边），
    # 底部 52 给 x 标签（40 时标签贴到画布下沿）。
    W, H, pl, pr, pt, pb = 720.0, 294.0, 54.0, 15.0, 24.0, 52.0
    iw, ih = W - pl - pr, H - pt - pb
    n = len(keep)
    X = [pl + (iw * (j / float(n - 1)) if n > 1 else iw / 2.0) for j in range(n)]

    def Y(v):
        if log:
            a, b = math.log10(max(lo, 1e-12)), math.log10(max(hi, 1e-12))
            f = (math.log10(max(v, 1e-12)) - a) / (b - a) if b > a else 0.0
        else:
            f = (v - lo) / (hi - lo) if hi > lo else 0.0
        return pt + ih - f * ih

    out = ["<svg viewBox=\"0 0 %d %d\" role=\"img\" xmlns=\"http://www.w3.org/2000/svg\">"
           % (int(W), int(H))]
    out.append('<title>%s</title>' % _ans_esc(d.get("label") or d.get("title") or "数据趋势图"))
    for t in ticks:
        y = Y(t)
        # 轴外的刻度直接不出（几何检查会另外断言所有刻度都落在轴内）
        if not (pt - 0.5 <= y <= pt + ih + 0.5):
            continue
        out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#e2e6ec" stroke-width="1"/>'
                   % (pl, y, pl + iw, y))
        out.append('<text x="%.2f" y="%.2f" text-anchor="end" font-size="11.5" fill="#5e6774" '
                   'font-family="ui-monospace,Menlo,monospace">%s</text>'
                   % (pl - 9, y + 4.2, _ans_esc(_ans_fmt_num(t, as_power=log))))
    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#c6cdd9" stroke-width="1.2"/>'
               % (pl, pt + ih, pl + iw, pt + ih))
    out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#c6cdd9" stroke-width="1.2"/>'
               % (pl, pt, pl, pt + ih))
    step = 1 if n <= 9 else (2 if n <= 16 else max(1, int(round(n / 8.0))))
    for j in range(n):
        if j % step and j != n - 1:
            continue
        out.append('<text x="%.2f" y="%.2f" text-anchor="middle" font-size="11" fill="#5e6774">%s</text>'
                   % (X[j], pt + ih + 17, _ans_esc(labels[j][:14])))
    for raw, tone in ((d.get("thr", d.get("threshold", d.get("limit"))), "#b03a3a"),
                      (d.get("obj", d.get("goal", d.get("target"))), "#0d6b52")):
        rec = _ans_num_parse(raw) if raw is not None else {}
        if rec.get("v") is None:
            continue
        y = Y(rec["v"])
        if pt - 1 <= y <= pt + ih + 1:
            out.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="%s" stroke-width="2" '
                       'stroke-dasharray="6 4"/>' % (pl, y, pl + iw, y, tone))
            out.append('<text x="%.2f" y="%.2f" font-size="11" fill="%s">%s</text>'
                       % (pl + iw - 4, y - 5, tone,
                          _ans_esc(d.get("thr_label") if tone == "#b03a3a" else d.get("obj_label")
                                   or ("阈值" if tone == "#b03a3a" else "目标"))))
    dsh = {"dashed": "5 4", "dash": "5 4", "dotted": "2 3"}.get(str(d.get("style") or "").lower(), "")
    out.append('<polyline fill="none" stroke="#1f5fa8" stroke-width="2.4" stroke-linejoin="round" '
               'stroke-linecap="round"%s points="%s"/>'
               % ((' stroke-dasharray="%s"' % dsh) if dsh else "",
                  " ".join("%.2f,%.2f" % (X[j], Y(ys[j])) for j in range(n))))
    for j in range(n):
        if n > 26 and j not in (0, n - 1):
            continue
        _tip = "%s：%s" % (labels[j], _ans_fmt_num(ys[j]))
        out.append('<circle cx="%.2f" cy="%.2f" r="%s" fill="#fff" stroke="#1f5fa8" stroke-width="2" '
                   'data-tip="%s"><title>%s</title></circle>'
                   % (X[j], Y(ys[j]), "3.2" if n <= 14 else "2.4",
                      _ans_esc(_tip), _ans_esc(_tip)))
    for j in ({0, n - 1} if n > 2 else set(range(n))):
        dy = -9.0 if j == n - 1 else 16.0
        anch = "end" if j == n - 1 else ("start" if j == 0 else "middle")
        out.append('<text x="%.2f" y="%.2f" text-anchor="%s" font-size="11.6" font-weight="700" '
                   'fill="#171a1f">%s</text>'
                   % (X[j], Y(ys[j]) + dy, anch, _ans_esc(_ans_fmt_num(ys[j]))))
    if d.get("y_label"):
        out.append('<text x="%.2f" y="%.2f" font-size="11" fill="#5e6774" '
                   'transform="rotate(-90 %.2f %.2f)">%s</text>'
                   % (13.0, pt + 8, 13.0, pt + 8, _ans_esc(str(d["y_label"])[:40])))
    out.append("</svg>")
    return "".join(out)


def _ans_blk_chart(v, spec, env):
    """折线/趋势图：几组数对进去，坐标轴、刻度、端点标注全由引擎算。

    最省事：{"x":["25 µm","50 µm"],"series":[{"name":"液相分压","values":[4.5,8.7]}]}
    也接受 series 直接是数字数组，或 points:[{x,y}]，或 values:[..]（单序列）。
    """
    d = v if isinstance(v, dict) else {"series": v}
    raw = d.get("series") or d.get("lines") or d.get("values") or d.get("points")
    if isinstance(raw, dict):
        raw = [raw]
    if isinstance(raw, list) and raw and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) for x in raw):
        # 单序列的最省事写法：values:[4.5,8.7] / series:[10,20]。旧实现把这些裸数字
        # 直接当 series 传给 _ans_chart_series，`for raw in vals` 对 float 迭代 →
        # TypeError: 'float' object is not iterable，整份答案页消失。
        raw = [{"values": raw}]
    if isinstance(raw, list) and raw and not isinstance(raw[0], (dict, list, int, float)):
        # 序列里是文字：agent 给错了形状 —— 降级成文字，不画一张假图
        return _ans_chart_fallback(d)
    if not raw:
        if d.get("note"):
            return '<div class="vchart-txt">%s</div>' % _ans__md_inline(d["note"])
        return ""
    series = raw if isinstance(raw, list) else [raw]
    svgs, legend = [], []
    for i, s in enumerate(series[:3]):
        if isinstance(s, dict) and d.get("x") and not s.get("x") and not s.get("xs"):
            s = dict(s, x=d["x"])
        if isinstance(s, dict) and d.get("x_label") and not s.get("x_label"):
            s = dict(s, x_label=d["x_label"])
        if isinstance(s, dict) and d.get("y_label") and not s.get("y_label"):
            s = dict(s, y_label=d["y_label"])
        if isinstance(s, dict) and d.get("thr") is not None and "thr" not in s:
            s = dict(s, thr=d["thr"], thr_label=d.get("thr_label"))
        if isinstance(s, dict) and d.get("obj") is not None and "obj" not in s:
            s = dict(s, obj=d["obj"], obj_label=d.get("obj_label"))
        svg = _ans_chart_series(s)
        if not svg:
            continue
        if i:
            svg = svg.replace('stroke="#1f5fa8"', 'stroke="#0d6b52"')
        width = "100%" if len(series) == 1 else "calc(50%% - 6px)"
        wrap = ('<div style="flex:1 1 320px;min-width:280px">%s%s</div>'
                % (svg, ('<p class="tnote"><b>%s</b></p>'
                         % _ans__md_inline(s.get("name") or s.get("label") or ""))
                   if (s.get("name") or s.get("label")) and len(series) > 1 else ""))
        svgs.append(wrap)
        if len(series) > 1 and (s.get("name") or s.get("label")):
            legend.append('<span><i class="sw"%s></i>%s</span>'
                          % (' style="background:#0d6b52"' if i else "",
                             _ans_esc(s.get("name") or s.get("label") or "")))
    if not svgs:
        return _ans_chart_fallback(d)
    fig = ('<figure class="vchart"><div style="display:flex;gap:12px;flex-wrap:wrap">%s</div>%s%s</figure>'
           % ("".join(svgs),
              ('<div class="vlegend">%s</div>' % "".join(legend)) if legend else "",
              ('<p class="vcap">%s</p>' % _ans__md_inline(d["caption"])) if d.get("caption") else
              ('<p class="tnote">%s</p>' % _ans__md_inline(d["note"])) if d.get("note") else ""))
    return fig


def _ans_blk_kpi(v, spec, env):
    """关键数字卡：读者只想知道"所以呢"时看这一排。

    每项 {value, unit, label, range|sub, thr|threshold, dir|trend, tone, refs}。
    """
    d = v if isinstance(v, dict) else {"items": v}
    items = d.get("items") or d.get("cards") or d.get("kpis") or []
    if not isinstance(items, list):
        return _ans_blk_text(str(v), spec, env)
    cards = []
    for it in items:
        if not isinstance(it, dict):
            it = {"value": it}
        # display/text：原样显示。区间值（如 90–97）不能交给数值解析 —— 那会把区间折成
        # 中点 93.5，读者会以为这是一个实测值。数值仍走原来的解析/格式化。
        disp = it.get("display") if it.get("display") is not None else it.get("text")
        if disp is not None:
            rec = {}
            num = str(disp)
        else:
            rec = _ans_num_parse(it.get("value", it.get("v")))
            num = _ans_fmt_with_unit(rec, it.get("unit") or "")
        pre_s = ""
        tone = str(it.get("tone") or it.get("variant") or "")
        thr = _ans_num_parse(it.get("thr", it.get("threshold"))).get("v")
        obj = _ans_num_parse(it.get("obj", it.get("goal", it.get("target")))).get("v")
        thr_h = ""
        ref = thr if isinstance(thr, (int, float)) else obj
        if isinstance(ref, (int, float)) and isinstance(rec.get("v"), (int, float)) and ref > 0:
            pos = max(0.03, min(0.97, float(rec["v"]) / max(ref * 1.25, abs(float(rec["v"])), 1e-9)))
            cls = "mk" if isinstance(thr, (int, float)) else "mk2"
            lab = it.get("thr_label") or ("阈值 %s" % _ans_fmt_num(ref))
            right = pos > 0.62
            thr_h = ('<div class="kvthr"><span class="rail"></span>'
                     '<span class="%s" style="left:%.3f%%"></span>'
                     '<span class="lbl" style="%s:%.3f%%;transform:none">%s</span></div>'
                     % (cls, pos * 100.0, "right" if right else "left", pos * 100.0, _ans_esc(lab)))
        rng = it.get("range") or it.get("sub")
        slope = it.get("dir") or it.get("trend")
        slope_h = ""
        if slope:
            up = str(slope).lower() in ("up", "rise", "rising", "↑", "increase", "higher")
            down = str(slope).lower() in ("down", "fall", "falling", "↓", "decrease", "lower")
            slope_h = ('<div class="kvslope">%s</div>'
                       % _ans_esc(("↑ " if up else "↓ " if down else "→ ") + str(it.get("dir_note") or "")))
        refs = _ans_sup(it.get("refs"))
        cards.append('<div class="kpi %s"><div class="klbl">%s</div>'
                     '<div class="kval">%s%s%s</div>%s%s%s%s</div>'
                     % (_ans_esc(tone), _ans__md_inline(it.get("label") or ""),
                        ('<span class="pre">%s</span>' % _ans_esc(pre_s)) if pre_s else "",
                        _ans_esc(num),
                        ('<span class="unit">%s</span>' % _ans_esc(it.get("unit") or rec.get("unit") or ""))
                        if (it.get("unit") or rec.get("unit")) else "",
                        ('<div class="kvrange">%s</div>' % _ans__md_inline(rng)) if rng else "",
                        slope_h, thr_h,
                        ('<span class="ksrc">%s</span>' % refs) if refs else ""))
    if not cards:
        return ""
    _n = len(cards)
    _cls = " one" if _n == 1 else (" n4" if _n == 4 else "")
    return ('<div class="kpis%s">%s</div>' % (_cls, "".join(cards)))


def _ans_blk_flow(v, spec, env):
    """流程链：横向节点 + 箭头；失败/回流用虚线橙框写在下方。

    两种给法都对：
      {"nodes":["表面清洗","等离子活化","CVD 成核","单晶生长"],
       "edges":[{"from":2,"to":1,"kind":"fail","label":"成核密度不足 → 退回活化"}]}
      {"steps":[{"label":"表面清洗"},{"label":"等离子活化","state":"ok"}, ...]}
    换行时不做 SVG 连线（百分比连线一换行就错位），改用"节点 + 箭头 + 回流框"。
    """
    d = v if isinstance(v, dict) else {"nodes": v}
    nodes = d.get("nodes") or d.get("steps") or []
    if isinstance(nodes, dict):
        nodes = [nodes]
    if not isinstance(nodes, list) or not nodes:
        return _ans_blk_text(str(d.get("note") or ""), spec, env)
    edges = d.get("edges") or d.get("links") or []
    norm = []
    for it in nodes:
        if isinstance(it, dict):
            norm.append({"label": str(it.get("label") or it.get("name") or it.get("text") or ""),
                         "state": it.get("state") or it.get("tone") or "",
                         "note": it.get("note")})
        else:
            norm.append({"label": str(it), "state": "", "note": None})
    out = ['<div class="fchain">']
    for i, nd in enumerate(norm):
        if i:
            out.append('<span class="farrow" aria-hidden="true">→</span>')
        cls = "fnode"
        if nd["state"] in ("entry", "start", "first") or (i == 0 and str(d.get("mark_entry", "auto")) == "auto"):
            cls += " entry"
        elif nd["state"] in ("exit", "end", "goal", "done") or (i == len(norm) - 1 and str(d.get("mark_exit", "auto")) == "auto"):
            cls += " exit"
        inner = '<span class="n">%d</span><span class="t">%s</span>' % (i + 1, _ans__md_inline(nd["label"]))
        if nd["state"] and nd["state"] not in ("entry", "exit", "start", "end", "goal", "done", "first", "last"):
            inner += '<span class="st %s">%s</span>' % (_ans_esc(nd["state"]), _ans_esc(nd["state"]))
        if nd.get("note"):
            inner += '<span class="sub">%s</span>' % _ans__md_inline(nd["note"])
        out.append('<span class="%s">%s</span>' % (cls, inner))
    out.append("</div>")
    for e in (edges if isinstance(edges, list) else []):
        if not isinstance(e, dict):
            continue
        kind = str(e.get("kind") or e.get("type") or "fail").lower()
        a, b = e.get("from"), e.get("to")
        la = norm[a - 1]["label"] if isinstance(a, int) and 0 < a <= len(norm) else str(a or "")
        lb = norm[b - 1]["label"] if isinstance(b, int) and 0 < b <= len(norm) else str(b or "")
        txt = e.get("label") or e.get("text") or ""
        chain = ("%s ⇠ %s" % (lb, la)) if (la and lb) else ""
        out.append('<div class="fback%s"><span class="ic">%s</span><span>%s%s</span></div>'
                   % ("" if kind == "fail" else " warn2",
                      "↺" if kind == "fail" else "⇢",
                      ("<b>%s</b> · " % _ans_esc(chain)) if chain else "",
                      _ans__md_inline(txt)))
    if d.get("note"):
        out.append('<p class="fnote">%s</p>' % _ans__md_inline(d["note"]))
    return '<div class="flow">%s</div>' % "".join(out)

_ans_BLOCKS = {"note": _ans_blk_note, "text": _ans_blk_text, "list": _ans_blk_list, "steps": _ans_blk_steps,
          "table": _ans_blk_table, "cards": _ans_blk_cards, "timeline": _ans_blk_timeline,
          "dispute": _ans_blk_dispute, "math": _ans_blk_math, "figure": _ans_blk_figure,
          "code": _ans_blk_code, "key": _ans_blk_key, "qa": _ans_blk_qa, "deriv": _ans_blk_deriv,
          # #8 可视块：agent 只填数据；轴界、刻度、条长、排序、热度一律引擎侧算。
          # 别名是故意的 —— agent 记哪个名字都能用（bars/rank 同一个渲染器）。
          "bars": _ans_blk_bars, "rank": _ans_blk_bars, "chart": _ans_blk_chart,
          "line": _ans_blk_chart, "kpi": _ans_blk_kpi, "scalars": _ans_blk_kpi,
          "flow": _ans_blk_flow}


_ANS_MD_LINK = re.compile(r"\[([^\]]{1,120})\]\((https?://[^)\s]+)\)")


def _ans_note_html(text) -> str:
    """来源声明：只放行 http(s) 的 markdown 链接，其余按纯文本转义。

    这条线只服务我们自己拼的字符串（KB_REPO_URL），但仍然做白名单 —— 渲染层不假设
    输入可信（`_ans_sup` 那次已经被 `refs` 注入教育过一回）。
    """
    s = _ans_esc(text)
    return _ANS_MD_LINK.sub(
        lambda m: '<a href="%s" target="_blank" rel="noreferrer">%s</a>' % (m.group(2), m.group(1)), s)


def _ans_evidence_html(evs) -> str:
    """【参考文献】：编号 + 题目 / 期刊 / 年份 / 作者 + 来源段落的上下文（关键数值高亮）。

    编号就是 `<ol>` 的计数器，与正文上标 [n] 同号；上下文优先取 `context`（原句前后各几句），
    没有再退回 `quote` / `snippet` —— 用户要的是「这条引用出自哪篇、原文附近怎么说」，而不是
    「检索器怎么找到它」。数值高亮复用 `_num_hl_spans`，与 markdown 侧的 **…** 同一批数字。
    """
    def _hl(text) -> str:
        esc = _quant_html(_ans_esc(text))
        return _wrap_spans(esc, _num_hl_spans(esc), '<span class="hl">', "</span>")

    items = []
    for i, e in enumerate(evs or [], 1):
        title = _ans_esc(e.get("title", ""))
        if e.get("doi"):
            title = '<a href="https://doi.org/%s">%s</a>' % (_ans_esc(e["doi"]), title)
        # 期刊与年份加粗（与工具卡片同一口径）：读者先看"哪本刊、哪一年"，再看作者。
        meta = " · ".join([
            "<i>%s</i>" % _ans_esc(e.get("venue") or e.get("journal") or "期刊未记录"),
            "<b>%s</b>" % _ans_esc(e.get("year") or "年份未记录"),
            _ans_esc(e.get("authors") or "作者未记录"),
        ])
        loc = ""
        if e.get("section") or e.get("page"):
            parts = []
            if e.get("section"):
                parts.append("§" + _ans_esc(e["section"]))
            if e.get("page"):
                parts.append("p." + _ans_esc(e["page"]))
            loc = " · " + " · ".join(parts)
        flags = [f for f in (e.get("flags") or []) if isinstance(f, str) and f.strip()]
        flag_h = ('<span class="evflag">%s</span>' % " ".join(_ans_esc(f) for f in flags)) if flags else ""
        ctx = e.get("context") or e.get("quote") or e.get("snippet") or ""
        ctx_h = '<div class="ev-q">%s</div>' % _hl(_chem_subscripts(ctx)) if ctx else ""
        foot = []
        if e.get("doi"):
            foot.append("<span>DOI %s</span>" % _ans_esc(e["doi"]))
        if e.get("score") is not None:
            foot.append("<span>score %s</span>" % _ans_esc(e["score"]))
        if e.get("zotero_key"):
            foot.append('<span><a href="zotero://open-pdf/library/items/%s">Zotero 打开</a></span>'
                        % _ans_esc(e["zotero_key"]))
        footh = '<div class="ev-f">%s</div>' % " · ".join(foot) if foot else ""
        cites = ""
        cs = e.get("citations") or []
        if cs:
            lis = []
            for c in cs:
                tx = _ans_esc(c.get("text", ""))
                if c.get("lib"):
                    tx = '<span class="inlib">[库内]</span> %s' % tx
                lis.append("<li>[Ref %s] %s</li>" % (_ans_esc(c.get("n")), tx))
            cites = ('<details class="cite"><summary>↳ 引文补充（本证据的参考文献，%d 条）</summary>'
                     "<ul>%s</ul></details>" % (len(cs), "".join(lis)))
        items.append('<li id="ref-%d"><div class="ev-t"><span class="refn">[%d]</span>%s</div>'
                     '<div class="ev-m">%s%s%s</div>%s%s%s</li>'
                     % (i, i, title, meta, loc, flag_h, ctx_h, footh, cites))
    return '<ol class="ev">%s</ol>' % "".join(items)


def _ans_suggest_html(sug) -> str:
    cols = []
    for key, title in _ans_SUGGEST_COLS:
        items = (sug or {}).get(key) or []
        if not items:
            continue
        lis = []
        for it in items:
            t = _ans_esc(it.get("title", ""))
            if it.get("doi"):
                t = '<a href="https://doi.org/%s">%s</a>' % (_ans_esc(it["doi"]), t)
            tag = '<span class="tag">库内</span>' if it.get("in_lib") else ""
            why = '<span class="why">%s</span>' % _ans_esc(it["why"]) if it.get("why") else ""
            lis.append("<li>%s%s%s%s</li>" % (tag, t, _ans_sup(it.get("refs")), why))
        cols.append('<div class="col"><h3>%s <span class="n">(%d)</span></h3><ul>%s</ul></div>'
                    % (_ans_esc(title), len(items), "".join(lis)))
    if not cols:
        return ""
    return '<section id="sug"><h2><span class="num">S</span>补充建议</h2><div class="cols">%s</div></section>' % "".join(cols)


# ------------------------------------------------------------------ 主渲染

def _ans__lead_class(verdict) -> str:
    """结论块的底色按判定走 —— 库里没有资料却用"成功绿"，等于把坏消息画成好消息。"""
    return {"hit": "bluf", "weak": "bluf warn", "doubt": "bluf warn",
            "no_hit": "bluf mut"}.get(str(verdict or "hit"), "bluf")


def _ans__instant_sections(env, tpl, fields) -> list:
    """第一跳（instant）的紧凑排版：**答案就是页面主体**，其余格子退成小字行。

    为什么不用通用排版：instant 只有三个锁死的字段、预算 300 字符，套上"结论摘要 +
    每格一张卡"之后，用户在首屏看到的是一张几乎空的目录卡，答案被挤到第二屏 ——
    与"5 秒内先给可用信息"正好相反。这里让答案占据首屏，限制/追问做成两行说明。
    """
    out = []
    first = True
    for spec in tpl.get("sections", []):
        v = fields.get(spec.get("id"))
        if v in (None, "", []):
            continue
        text = v.get("text", "") if isinstance(v, dict) else str(v)
        refs = v.get("refs") if isinstance(v, dict) else None
        if first:
            out.append('<section id="s1" class="instant-lead">'
                       '<h2 class="sr-only">%s</h2>'
                       '<div class="%s"><p>%s%s</p></div></section>'
                       % (_ans_esc(spec.get("label") or ""), _ans__lead_class(env.get("verdict")),
                          _ans__md_inline(text), _ans_sup(refs)))
            first = False
        else:
            out.append('<section class="instant-row"><span class="lbl">%s</span>'
                       '<span class="val">%s%s</span></section>'
                       % (_ans_esc(spec.get("label") or ""), _ans__md_inline(text), _ans_sup(refs)))
    return out


# ── 动效层（1.6.8 / B30）──────────────────────────────────────────────────────
# 移植自 answer-style-demo.html 的三项：入场 reveal、数值条生长、目录滚动高亮。
# 约束：① 全部内联，单文件仍可断网打开；② prefers-reduced-motion 与打印时全部关闭
#      （否则打印会抓到 opacity:0 的起始帧，整页空白）；③ 不改 HTML 里的 inline 宽度，
#      verify_render 的几何断言只看静态 DOM，动效是浏览器侧的事。
_ans_CSS_MOTION = r"""
/* ---- 动效层：与 answer-style-demo.html 对齐 ---- */
/* demo 的做法：html.js 存在时才隐藏 section（无 JS 也能读），进入视口加 .in 再过渡。
   参数照抄 demo：位移 10px、.55s、cubic-bezier(.2,.8,.2,1)；hero 用 rise .7s 错峰。 */
html.kb-js main section { opacity: 0; transform: translateY(10px); }
html.kb-js main section.kb-in {
  opacity: 1; transform: none;
  transition: opacity .55s ease, transform .55s cubic-bezier(.2,.8,.2,1);
}
html.kb-js .vbars .vbar { transition: width .55s cubic-bezier(.2,.8,.2,1); }

@keyframes kbrise { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: none; } }
html.kb-js header.doc > * { animation: kbrise .7s cubic-bezier(.2,.8,.2,1) both; }
html.kb-js header.doc > *:nth-child(2) { animation-delay: .05s; }
html.kb-js header.doc > *:nth-child(3) { animation-delay: .1s; }
html.kb-js header.doc > *:nth-child(4) { animation-delay: .15s; }
html.kb-js header.doc > *:nth-child(5) { animation-delay: .2s; }

.toc a.on { color: var(--accent, #247bbf); font-weight: 600; }

/* 系统关了动画：不隐藏、不位移、不过渡（仍然完整可读） */
@media (prefers-reduced-motion: reduce) {
  html.kb-js main section { opacity: 1 !important; transform: none !important; transition: none !important; }
  html.kb-js header.doc > * { animation: none !important; }
  html.kb-js .vbars .vbar { transition: none !important; }
}
@media print {
  html.kb-js main section { opacity: 1 !important; transform: none !important; transition: none !important; }
  html.kb-js header.doc > * { animation: none !important; }
  .vbars .vbar { transition: none !important; }
}
"""

_ans_MOTION_JS = r"""
(function () {
  var mq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  if (mq && mq.matches) return;            // 系统关了动画：连 kb-js 都不加，页面保持静态

  var root = document.documentElement;
  root.classList.add('kb-js');             // 等价于 demo 的 html.js：有 JS 才启用隐藏态

  var sections = Array.prototype.slice.call(document.querySelectorAll('main section'));
  var grown = new WeakSet();

  function growBars(scope) {
    if (grown.has(scope)) return;
    grown.add(scope);
    Array.prototype.slice.call(scope.querySelectorAll('.vbars .vbar')).forEach(function (b) {
      var target = b.style.width || '0%';
      b.setAttribute('data-w', target);
      b.style.width = '0%';
      requestAnimationFrame(function () {
        requestAnimationFrame(function () { b.style.width = target; });
      });
    });
  }

  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        e.target.classList.add('kb-in');
        growBars(e.target);
        io.unobserve(e.target);
      });
    }, { threshold: 0.08 });
    sections.forEach(function (s) { io.observe(s); });
  } else {
    root.classList.remove('kb-js');
  }

  // 打印前恢复最终态：动画中途打印会得到半透明块和空条
  window.addEventListener('beforeprint', function () {
    sections.forEach(function (s) { s.classList.add('kb-in'); });
    Array.prototype.slice.call(document.querySelectorAll('.vbars .vbar')).forEach(function (b) {
      var w = b.getAttribute('data-w');
      if (w !== null) b.style.width = w;
    });
  });

  // 目录滚动高亮：rootMargin 与 demo 一致
  var links = Array.prototype.slice.call(document.querySelectorAll('.toc a'));
  if (links.length && 'IntersectionObserver' in window) {
    var byId = {};
    links.forEach(function (a) {
      var href = a.getAttribute('href') || '';
      if (href.charAt(0) === '#') byId[href.slice(1)] = a;
    });
    var spy = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        links.forEach(function (a) { a.classList.remove('on'); });
        var a = byId[e.target.id];
        if (a) a.classList.add('on');
      });
    }, { rootMargin: '-18% 0px -74% 0px' });
    sections.forEach(function (s) { if (s.id) spy.observe(s); });
  }
})();
"""


_ans_CSS_INTERACT = r"""
/* ==== 通用交互层（B30）：hover 抬升 / 数据浮层 / 点击高亮 ==== */
.kb-tip{position:fixed;z-index:9999;max-width:min(320px,80vw);padding:7px 10px;border-radius:8px;
  background:rgba(23,26,31,.95);color:#fff;font-size:12.5px;line-height:1.45;pointer-events:none;
  opacity:0;transform:translateY(4px);transition:opacity .14s ease,transform .14s ease;
  box-shadow:0 8px 24px rgba(16,24,40,.22);white-space:normal}
.kb-tip.on{opacity:1;transform:none}
[data-tip]{cursor:help}
.kb-active{outline:2px solid var(--accent);outline-offset:2px;border-radius:6px}
@media (hover:hover) and (prefers-reduced-motion:no-preference){
  .kb-motion .kpi,.kb-motion .card,.kb-motion .qa,.kb-motion .fnode,
  .kb-motion .vrow,.kb-motion .ev>li,.kb-motion .act,.kb-motion .badge{
    transition:transform .18s ease,box-shadow .18s ease,border-color .18s ease,background-color .18s ease,filter .18s ease;
  }
  .kb-motion .kpi:hover,.kb-motion .card:hover,.kb-motion .qa:hover{
    transform:translateY(-2px);box-shadow:0 10px 24px rgba(16,24,40,.10);border-color:var(--line-strong);
  }
  .kb-motion .vrow:hover{background:var(--accent-soft);border-radius:6px}
  .kb-motion .vrow:hover .vbar{filter:saturate(1.25) brightness(1.04)}
  .kb-motion .fnode:hover{transform:translateY(-1px) scale(1.03);border-color:var(--accent);
    box-shadow:0 6px 16px rgba(16,24,40,.12)}
  .kb-motion .ev>li:hover{transform:translateX(2px);border-color:var(--line-strong)}
  .kb-motion table tbody tr:hover{background:var(--accent-soft)}
  .kb-motion .act:hover{transform:translateY(-1px);box-shadow:0 4px 12px rgba(16,24,40,.12)}
  .kb-motion .badge:hover{transform:translateY(-1px);border-color:var(--accent)}
}
@media print{.kb-tip{display:none!important}.kb-active{outline:none!important}
  .kpi,.card,.qa,.fnode,.vrow,.ev>li,.act,.badge{transform:none!important;box-shadow:none!important}}
"""

_ans_JS_INTERACT = r"""
(function () {
  var doc = document;
  var tip = doc.createElement('div');
  tip.className = 'kb-tip'; tip.id = 'kb-tip'; tip.setAttribute('role', 'tooltip');
  doc.body.appendChild(tip);
  var cur = null, timer = null;

  function clean(s) { return String(s || '').replace(/\s+/g, ' ').trim().slice(0, 260); }
  function tipText(el) {
    var t = el.getAttribute('data-tip');
    if (!t) {
      var row = el.closest ? el.closest('.vrow') : null;
      t = row ? row.textContent : el.textContent;
      t = clean(t);
    }
    return clean(t);
  }
  function place() {
    if (!cur) return;
    var r = cur.getBoundingClientRect();
    var tw = tip.offsetWidth, th = tip.offsetHeight;
    var x = r.left + r.width / 2 - tw / 2;
    var y = r.top - th - 8;
    if (y < 8) y = r.bottom + 8;
    x = Math.max(8, Math.min(x, window.innerWidth - tw - 8));
    tip.style.left = x + 'px';
    tip.style.top = y + 'px';
  }
  function show(el) {
    var t = tipText(el);
    if (!t) return;
    cur = el; tip.textContent = t; tip.classList.add('on'); place();
  }
  function hide() { cur = null; tip.classList.remove('on'); }

  var sel = '[data-tip],svg circle,.kpi,.card,.qa,.vrow,.vbar,.fnode,.ev>li,td,sup.ref,.badge,.act,ol.tl>li,ul.tl>li';
  Array.prototype.forEach.call(doc.querySelectorAll(sel), function (el) {
    if (!el.getAttribute('data-tip')) {
      var t = tipText(el);
      if (t) el.setAttribute('data-tip', t);
    }
    el.addEventListener('mouseenter', function () {
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () { show(el); }, 80);
    });
    el.addEventListener('mouseleave', function () {
      if (timer) clearTimeout(timer);
      hide();
    });
    el.addEventListener('focus', function () { show(el); });
    el.addEventListener('blur', hide);
  });
  window.addEventListener('scroll', hide, { passive: true });
  window.addEventListener('resize', hide);

  Array.prototype.forEach.call(
    doc.querySelectorAll('.kpi,.card,.vrow,.fnode,.qa,.ev>li'),
    function (el) {
      el.addEventListener('click', function (e) {
        if (e.target.closest && e.target.closest('a,button')) return;
        el.classList.toggle('kb-active');
      });
    }
  );
})();
"""

_ans_CSS_SECTION = r"""
/* ==== 整块 section 悬停：结论摘要 / 正文大卡整体抬升 ==== */
@media (hover:hover) and (prefers-reduced-motion:no-preference){
  .kb-motion main > section{
    transition: opacity .45s ease, transform .22s ease, box-shadow .22s ease,
                border-color .22s ease, background-color .22s ease;
    will-change: transform;
  }
  .kb-motion main > section:hover{
    transform: translateY(-2px);
    box-shadow: 0 14px 32px rgba(16,24,40,.12);
    border-color: var(--line-strong);
    position: relative;
    z-index: 2;
  }
}
@media print{
  .kb-motion main > section{transform:none!important;box-shadow:none!important}
}
"""

_ans_CSS_DEMOALL = r"""
  :root{
    color-scheme:light;
    --bg:#e7e1d5;
    --paper:#fbf9f4;
    --card:#fffdf8;
    --hover:#f5f1e7;
    --ink:#191c1e;
    --ink-2:#3b4144;
    --muted:#757065;
    --line:#ddd5c6;
    --line-2:#ece6d9;
    --accent:#0d5c50;
    --accent-2:#0a4a40;
    --tint:#e6efe9;
    --gold:#a9832f;
    --warn:#8f3a2c;
    --link-line:rgba(13,92,80,.28);
    --shadow:0 40px 90px -60px rgba(45,38,24,.55);
    --serif:"Times New Roman",Times,"Microsoft YaHei","微软雅黑","Segoe UI Symbol","PingFang SC","Hiragino Sans GB",serif;
    --sans:"Times New Roman",Times,"Microsoft YaHei","微软雅黑","Segoe UI Symbol","PingFang SC","Hiragino Sans GB",sans-serif;
    --mono:"Times New Roman",Times,"Microsoft YaHei","微软雅黑","Segoe UI Symbol","PingFang SC","Hiragino Sans GB",monospace;
  }
  [data-theme="night"]{
    color-scheme:dark;
    --bg:#0c0e0c;
    --paper:#151713;
    --card:#1a1c17;
    --hover:#1f221c;
    --ink:#f0eadb;
    --ink-2:#cfc7b5;
    --muted:#98907f;
    --line:#2b2e27;
    --line-2:#232620;
    --accent:#83c7b2;
    --accent-2:#a9dcc9;
    --tint:#1c2a24;
    --gold:#d4ac64;
    --warn:#e0907c;
    --link-line:rgba(131,199,178,.35);
    --shadow:0 40px 90px -30px rgba(0,0,0,.9);
  }

  *{box-sizing:border-box}
  html{scroll-behavior:smooth}
  body{
    margin:0;background:var(--bg);color:var(--ink);
    font:15.5px/1.75 var(--sans);
    -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;
    transition:background-color .35s ease,color .35s ease;
  }
  html.locked{overflow:hidden}
  html.locked body{padding-right:var(--sbw,0px)}
  ::selection{background:rgba(13,92,80,.18)}
  [data-theme="night"] ::selection{background:rgba(131,199,178,.25)}
  a{color:var(--accent);text-decoration:none;border-bottom:1px solid var(--link-line);transition:border-color .18s ease}
  a:hover{border-bottom-color:var(--accent)}
  sup{font-size:.62em;line-height:0}
  :focus-visible{outline:2px solid var(--accent);outline-offset:3px;border-radius:2px}
  kbd{font:10px var(--mono);border:1px solid var(--line);border-radius:4px;padding:1px 5px;color:var(--muted);background:var(--paper);letter-spacing:0}

  /* 阅读进度 */
  .progress{position:fixed;inset:0 0 auto 0;height:2px;z-index:60;background:transparent;pointer-events:none}
  .progress i{display:block;height:100%;width:0;background:var(--accent);transition:width .12s linear}

  .sheet{
    max-width:1140px;margin:44px auto 64px;background:var(--paper);
    border:1px solid var(--line);box-shadow:0 1px 0 rgba(255,255,255,.85) inset,var(--shadow);
    padding:40px 60px 40px;
    transition:background-color .35s ease,border-color .35s ease,box-shadow .35s ease;
  }

  /* 页眉 */
  .rail{
    display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;
    font:10.5px/1.4 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--muted);
    border-bottom:1px solid var(--line);padding-bottom:13px;
  }
  .brand{display:flex;align-items:center;gap:10px;letter-spacing:.12em}
  .mark{
    display:inline-grid;place-items:center;width:20px;height:20px;border-radius:3px;
    background:var(--accent);color:var(--paper);font:600 11px/1 var(--serif);letter-spacing:0;
  }
  .brand b{color:var(--ink-2);font-weight:500}
  .brand .sep{opacity:.5}
  .rail-right{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .fmt{opacity:.75;margin-left:6px;font-size:10px}

  .iconbtn{
    display:inline-flex;align-items:center;gap:6px;
    border:1px solid var(--line);background:var(--card);color:var(--muted);
    font:10.5px var(--mono);letter-spacing:.03em;
    padding:5px 9px;border-radius:8px;cursor:pointer;
    transition:color .18s ease,border-color .18s ease,background .18s ease,transform .12s ease;
  }
  .iconbtn:hover{color:var(--accent);border-color:var(--link-line);background:var(--paper)}
  .iconbtn:active{transform:translateY(1px)}
  .iconbtn svg{width:13px;height:13px;stroke:currentColor;fill:none;stroke-width:1.6;stroke-linecap:round;stroke-linejoin:round}
  .iconbtn kbd{border-color:var(--line-2)}

  /* 标题区 */
  .hero{padding:32px 0 26px}
  .eyebrow{margin:0;font:10.5px/1.4 var(--mono);letter-spacing:.2em;text-transform:uppercase;color:var(--accent)}
  h1{
    font-family:var(--serif);font-weight:600;letter-spacing:-.012em;text-wrap:balance;
    font-size:clamp(30px,4.3vw,50px);line-height:1.14;margin:14px 0 14px;max-width:20em;
  }
  .deck{max-width:44em;margin:0;color:var(--ink-2);font-size:17px;line-height:1.7;text-wrap:pretty}
  .chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:18px}
  .chip{
    display:inline-flex;align-items:center;gap:6px;
    font:10.5px/1.5 var(--mono);color:var(--muted);
    border:1px solid var(--line);border-radius:999px;padding:3px 10px;background:var(--card);
  }
  .chip .dot{width:5px;height:5px;border-radius:50%;background:var(--accent);opacity:.65}
  .chip.accent{color:var(--accent);border-color:var(--link-line);background:var(--tint)}

  @media (prefers-reduced-motion: no-preference){
    .hero > *{animation:rise .7s cubic-bezier(.2,.8,.2,1) both}
    .hero > *:nth-child(2){animation-delay:.05s}
    .hero > *:nth-child(3){animation-delay:.1s}
    .hero > *:nth-child(4){animation-delay:.15s}
    @keyframes rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
  }

  /* 布局 */
  .layout{display:grid;grid-template-columns:176px minmax(0,1fr);gap:52px;margin-top:30px}
  aside{position:sticky;top:26px;align-self:start}
  .aside-label{margin:0 0 10px;font:10px/1.4 var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--muted)}
  .toc{display:flex;flex-direction:column;border-top:1px solid var(--line-2)}
  .toc a{
    display:flex;gap:10px;align-items:baseline;padding:7px 0 7px 8px;
    border-bottom:1px solid var(--line-2);border-left:2px solid transparent;
    color:var(--ink-2);font-size:13px;
    transition:color .18s ease,border-color .18s ease,padding .18s ease;
  }
  .toc a:hover{color:var(--accent);border-left-color:var(--line)}
  .toc a.active{color:var(--accent);border-left-color:var(--accent);padding-left:12px}
  .toc .n{font:12px var(--mono);color:var(--muted);min-width:21px}
  .toc a.active .n{color:var(--accent)}

  .readrail{margin:14px 0 24px}
  .readbar{height:2px;background:var(--line-2);overflow:hidden;border-radius:2px}
  .readbar i{display:block;height:100%;width:0;background:var(--accent);transition:width .15s linear}
  .readpct{margin-top:6px;font:10px var(--mono);letter-spacing:.08em;color:var(--muted);display:flex;justify-content:space-between}

  .aside-meta{border-top:1px solid var(--line-2);padding-top:14px}
  .aside-meta dl{margin:0;display:grid;grid-template-columns:1fr;gap:6px}
  .aside-meta dt{font:10px var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
  .aside-meta dd{margin:0 0 6px;font:12px var(--mono);color:var(--ink-2)}
  .aside-note{margin:20px 0 0;font-size:11.5px;line-height:1.6;color:var(--muted);border-top:1px solid var(--line-2);padding-top:12px}

  main{min-width:0}
  section{padding:34px 0;border-top:1px solid var(--line)}
  section:first-child{border-top:0;padding-top:4px}
  section.pre{opacity:0;transform:translateY(10px)}
  section.in{opacity:1;transform:none;transition:opacity .55s ease,transform .55s cubic-bezier(.2,.8,.2,1)}
  .sec-head{display:flex;align-items:baseline;gap:12px;margin-bottom:18px}
  .sec-num{font:14px/1 var(--mono);letter-spacing:.08em;color:var(--accent);padding-top:1px}
  h2{font-family:var(--serif);font-weight:600;font-size:24px;letter-spacing:-.005em;margin:0}
  .sec-note{font-size:11.5px;color:var(--muted);margin-left:auto;font-family:var(--mono);letter-spacing:.04em}
  .linkbtn{border:0;background:none;padding:0;font:inherit;color:var(--accent);cursor:pointer;border-bottom:1px solid var(--link-line)}
  .linkbtn:hover{border-bottom-color:var(--accent)}

  .conclusion{
    margin:0;padding:4px 0 4px 22px;border-left:2px solid var(--accent);
    font-family:var(--serif);font-size:21px;line-height:1.62;color:var(--ink);max-width:30em;
  }
  .note{margin:14px 0 0;font-size:13px;color:var(--muted)}
  .note b{color:var(--ink-2);font-weight:600}

  .cite{border:0;background:none;padding:0 1px;font:10px var(--mono);color:var(--accent);cursor:pointer;vertical-align:baseline;line-height:0}
  .cite:hover{text-decoration:underline}

  .kpis{
    display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));
    border-top:1px solid var(--line-2);border-bottom:1px solid var(--line-2);margin-top:26px;
  }
  .kpi{padding:16px 18px 15px;border-left:1px solid var(--line-2)}
  .kpi:first-child{border-left:0;padding-left:0}
  .kpi .label{font:10px var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--muted)}
  .kpi .value{font-family:var(--serif);font-size:33px;line-height:1.15;margin-top:7px;letter-spacing:-.01em;font-variant-numeric:tabular-nums}
  .kpi .unit{font-family:var(--sans);font-size:12.5px;color:var(--muted);margin-left:5px;letter-spacing:0}
  .kpi .delta{font:11px var(--mono);color:var(--accent);margin-top:5px}
  .kpi .delta.mut{color:var(--muted)}

  /* 表格 */
  .table-wrap{overflow-x:auto;margin-top:2px}
  table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;min-width:560px;border-top:1px solid var(--ink-2)}
  th{
    font:10.5px var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted);
    text-align:left;padding:10px 12px 9px;border-bottom:1px solid var(--ink-2);white-space:nowrap;
  }
  th.num,td.num{text-align:right}
  .sort{
    display:inline-flex;align-items:center;gap:6px;border:0;background:none;padding:0;
    font:inherit;letter-spacing:inherit;text-transform:inherit;color:inherit;cursor:pointer;
  }
  .sort:hover{color:var(--accent)}
  .sort .ar{font-size:9px;opacity:.35;transition:opacity .18s ease,transform .2s ease}
  th[aria-sort="ascending"] .ar,th[aria-sort="descending"] .ar{opacity:1;color:var(--accent)}
  th[aria-sort="descending"] .ar{transform:rotate(180deg)}

  td{padding:11px 12px;border-bottom:1px solid var(--line-2);vertical-align:baseline;transition:opacity .18s ease}
  tbody tr:last-child td{border-bottom:1px solid var(--ink-2)}
  td:first-child,th:first-child{padding-left:0}
  td.num{font:13px var(--mono);color:var(--ink-2)}
  tbody tr{cursor:pointer;transition:opacity .18s ease}
  tbody tr:hover td{background:var(--hover)}
  tbody tr:hover td:first-child{box-shadow:inset 2px 0 0 var(--accent)}
  tbody tr:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
  tbody tr.dim td{opacity:.32}
  .hl{font-weight:600;color:var(--ink)}
  .heat-1{background:rgba(13,92,80,.06)}
  .heat-2{background:rgba(13,92,80,.13)}
  .heat-3{background:rgba(13,92,80,.21)}
  [data-theme="night"] .heat-1{background:rgba(131,199,178,.08)}
  [data-theme="night"] .heat-2{background:rgba(131,199,178,.15)}
  [data-theme="night"] .heat-3{background:rgba(131,199,178,.23)}
  tbody tr:hover td.heat-1,tbody tr:hover td.heat-2,tbody tr:hover td.heat-3{background:var(--hover)}

  /* 图 */
  svg{display:block;width:100%;height:auto;max-width:720px;overflow:visible}
  svg text{font-family:var(--mono)}
  .svglabel{font-size:11px;fill:var(--muted);letter-spacing:.02em}
  .svgval{font-size:12px;fill:var(--ink-2)}
  .svgtitle{font-size:10.5px;fill:var(--muted);letter-spacing:.14em;text-transform:uppercase}
  .gold{fill:var(--gold)}
  .grid{stroke:var(--line-2);stroke-width:1}
  .axis{stroke:var(--muted);stroke-width:1}
  .series{fill:none;stroke:var(--accent);stroke-width:2;stroke-linejoin:round}
  html.js .series{stroke-dasharray:1;stroke-dashoffset:1;transition:stroke-dashoffset 1.3s cubic-bezier(.2,.8,.2,1)}
  html.js section.in .series{stroke-dashoffset:0}
  .area-a{stop-color:var(--accent);stop-opacity:.18}
  .area-b{stop-color:var(--accent);stop-opacity:0}
  .dot{fill:var(--paper);stroke:var(--accent);stroke-width:2;transition:r .15s ease}
  .hit{fill:transparent}
  .pt{cursor:crosshair;transition:opacity .5s ease;transition-delay:var(--d,0s)}
  html.js .pt{opacity:0}
  html.js section.in .pt{opacity:1}
  .pt:hover .dot,.pt:focus-visible .dot{r:5.5;stroke-width:2.5}
  .pt:focus-visible .dot{stroke:var(--gold);stroke-width:3}
  .pt:focus-visible{outline:none}
  .tip{opacity:0;transition:opacity .15s ease;pointer-events:none}
  .tip.on{opacity:1}
  .tip rect{fill:var(--ink)}
  .tip text{fill:var(--paper);font-size:11px}
  .target{stroke:var(--gold);stroke-width:1;stroke-dasharray:3 4}
  .track{fill:var(--line-2)}
  .bar{fill:var(--ink-2);transition:width .55s cubic-bezier(.2,.8,.2,1)}
  .bar.acc{fill:var(--accent)}
  .brow{transition:opacity .18s ease;cursor:pointer}
  .brow:hover .svglabel,.brow:focus-visible .svglabel{fill:var(--ink-2)}
  .brow:focus-visible{outline:none}
  .brow:focus-visible .track{stroke:var(--accent);stroke-width:1}
  .brow.dim{opacity:.3}
  .off{display:none}

  .chart-head{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;margin:0 0 10px}
  .seg{display:inline-flex;gap:2px;padding:2px;border:1px solid var(--line);border-radius:999px;background:var(--card)}
  .seg button{border:0;background:transparent;color:var(--muted);font:11px var(--mono);padding:4px 12px;border-radius:999px;cursor:pointer;transition:background .18s ease,color .18s ease}
  .seg button[aria-pressed="true"]{background:var(--ink);color:var(--paper)}
  .chart-hint{font:10.5px var(--mono);color:var(--muted);letter-spacing:.04em}

  /* 流程 */
  .flow{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin-top:4px}
  .node{
    display:inline-block;border:1px solid var(--line);border-radius:999px;padding:6px 14px;background:var(--card);
    font-size:13px;color:var(--ink-2);white-space:nowrap;transition:border-color .18s ease,transform .18s ease;
  }
  .node:hover{border-color:var(--accent);transform:translateY(-1px)}
  .node.acc{border-color:var(--link-line);background:var(--tint);color:var(--accent-2);font-weight:600}
  .arrow{color:#b9b09f;font-family:var(--mono);font-size:12px}
  .branch{margin:14px 0 0;padding-left:14px;border-left:1px dashed #c9bda8;font:11.5px/1.6 var(--mono);color:var(--warn);max-width:44em}

  /* 时间线 */
  .tl{list-style:none;margin:4px 0 0;padding:0}
  .tl li{display:grid;grid-template-columns:58px 1fr;gap:18px;padding:13px 0;border-top:1px solid var(--line-2)}
  .tl li:first-child{border-top:0;padding-top:0}
  .tl .yr{font:11px/1.6 var(--mono);color:var(--accent);letter-spacing:.04em}
  .tl .tt{margin:0;font-weight:600;color:var(--ink);font-size:14px}
  .tl .td{margin:2px 0 0;font-size:13px;color:var(--muted)}

  /* 来源 */
  .refs{list-style:none;margin:0;padding:0;counter-reset:r}
  .ref{counter-increment:r;border-top:1px solid var(--line-2)}
  .ref:first-child{border-top:0}
  .ref summary{display:grid;grid-template-columns:34px 1fr 18px;gap:10px;align-items:baseline;padding:12px 0;cursor:pointer;list-style:none}
  .ref summary::-webkit-details-marker{display:none}
  .ref summary::marker{content:""}
  .ref .rn{font:11px/1.9 var(--mono);color:var(--muted)}
  .ref .rn::before{content:"[" counter(r) "]"}
  .ref .rt{display:block;margin:0;font-family:var(--serif);font-size:15px;line-height:1.5;color:var(--ink)}
  .ref .rm{display:block;margin:3px 0 0;font:11px/1.7 var(--mono);color:var(--muted)}
  .ref-main{display:block}
  .ref .chev{font:12px var(--mono);color:var(--muted);transition:transform .2s ease}
  .ref[open] .chev{transform:rotate(45deg)}
  .ref summary:hover .rt{color:var(--accent)}
  .ref-body{padding:0 0 16px 44px;font-size:13.5px;color:var(--ink-2)}
  .ref-body p{margin:0 0 10px}
  .ref-actions{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .copy{border:1px solid var(--line);background:var(--card);color:var(--muted);font:10.5px var(--mono);padding:3px 9px;border-radius:999px;cursor:pointer;transition:color .18s ease,border-color .18s ease}
  .copy:hover{color:var(--accent);border-color:var(--accent)}
  .copy.ok{color:var(--accent);border-color:var(--accent)}

  .colophon{
    margin-top:10px;border-top:1px solid var(--line);padding-top:16px;
    display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;
    font:10.5px/1.7 var(--mono);color:var(--muted);
  }
  .colophon .dash{flex:1;border-bottom:1px dotted var(--line);height:1em;min-width:24px}
  .keys{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
  .keys span{white-space:nowrap}

  /* 抽屉 */
  .drawer-bg{position:fixed;inset:0;z-index:80;background:rgba(15,13,9,.34);backdrop-filter:blur(3px);-webkit-backdrop-filter:blur(3px);opacity:0;pointer-events:none;transition:opacity .3s ease}
  .drawer-bg.on{opacity:1;pointer-events:auto}
  .drawer{
    position:fixed;top:0;right:0;height:100%;width:min(390px,94vw);z-index:90;
    background:var(--paper);border-left:1px solid var(--line);box-shadow:-30px 0 80px -40px rgba(0,0,0,.5);
    transform:translateX(102%);transition:transform .4s cubic-bezier(.2,.8,.2,1);
    display:flex;flex-direction:column;
  }
  .drawer.on{transform:none}
  .drawer-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:18px 22px;border-bottom:1px solid var(--line-2)}
  .drawer-head .k{font:10px var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--muted)}
  .drawer-body{padding:20px 22px 30px;overflow:auto}
  .d-eyebrow{margin:0 0 6px;font:10px var(--mono);letter-spacing:.18em;text-transform:uppercase;color:var(--accent)}
  .d-title{margin:0 0 6px;font-family:var(--serif);font-size:30px;line-height:1.2}
  .d-big{margin:10px 0 18px;font-family:var(--serif);font-size:42px;line-height:1.05;letter-spacing:-.01em}
  .d-big .u{font-family:var(--mono);font-size:12px;color:var(--muted);margin-left:6px;letter-spacing:0}
  .d-list{display:grid;grid-template-columns:92px 1fr;gap:9px 12px;margin:0 0 18px;padding:16px 0;border-top:1px solid var(--line-2);border-bottom:1px solid var(--line-2)}
  .d-list dt{margin:0;font:10px var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
  .d-list dd{margin:0;font-size:13.5px;color:var(--ink-2)}
  .d-note{font-size:13px;line-height:1.7;color:var(--muted);margin:0 0 18px}
  .d-actions{display:flex;gap:8px;flex-wrap:wrap}
  .btn{
    display:inline-flex;align-items:center;gap:7px;border:1px solid var(--line);background:var(--card);
    color:var(--ink-2);font:11.5px var(--mono);padding:6px 12px;border-radius:8px;cursor:pointer;
    transition:color .18s ease,border-color .18s ease,background .18s ease;
  }
  .btn:hover{color:var(--accent);border-color:var(--link-line);background:var(--paper)}
  .btn.primary{background:var(--accent);border-color:var(--accent);color:var(--paper)}
  .btn.primary:hover{background:var(--accent-2);color:var(--paper)}

  /* 命令面板 */
  .palette-bg{position:fixed;inset:0;z-index:100;background:rgba(15,13,9,.4);backdrop-filter:blur(4px);-webkit-backdrop-filter:blur(4px);opacity:0;pointer-events:none;transition:opacity .25s ease}
  .palette-bg.on{opacity:1;pointer-events:auto}
  .palette{
    position:fixed;top:11vh;left:50%;z-index:110;width:min(620px,92vw);
    transform:translateX(-50%) translateY(-8px) scale(.99);opacity:0;pointer-events:none;
    background:var(--paper);border:1px solid var(--line);border-radius:12px;
    box-shadow:0 50px 120px -50px rgba(0,0,0,.65);
    transition:opacity .2s ease,transform .2s cubic-bezier(.2,.8,.2,1);
    overflow:hidden;
  }
  .palette.on{opacity:1;pointer-events:auto;transform:translateX(-50%) translateY(0) scale(1)}
  .palette input{
    width:100%;border:0;background:none;padding:16px 18px;font:15px var(--sans);color:var(--ink);
    outline:none;border-bottom:1px solid var(--line-2);
  }
  .palette input::placeholder{color:var(--muted)}
  .palette ul{list-style:none;margin:0;padding:6px;max-height:46vh;overflow:auto}
  .palette li{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 12px;border-radius:8px;font-size:13.5px;color:var(--ink-2);cursor:pointer}
  .palette li .k{font:10.5px var(--mono);color:var(--muted)}
  .palette li[aria-selected="true"]{background:var(--hover);color:var(--ink)}
  .palette li[aria-selected="true"] .k{color:var(--accent)}
  .palette-foot{display:flex;gap:14px;padding:9px 16px;border-top:1px solid var(--line-2);font:10px var(--mono);color:var(--muted)}

  /* 引用卡 */
  .citecard{
    position:fixed;z-index:105;width:300px;background:var(--paper);border:1px solid var(--line);border-radius:10px;
    box-shadow:0 28px 70px -34px rgba(0,0,0,.55);padding:13px 15px;
    opacity:0;pointer-events:none;transform:translateY(4px);transition:opacity .15s ease,transform .15s ease;
  }
  .citecard.on{opacity:1;pointer-events:auto;transform:none}
  .citecard .t{font-family:var(--serif);font-size:14px;line-height:1.45;margin:0}
  .citecard .m{font:10.5px var(--mono);color:var(--muted);margin:4px 0 10px}
  .citecard .btn{padding:4px 9px;font-size:10.5px}

  .toast{
    position:fixed;left:50%;bottom:26px;z-index:120;transform:translate(-50%,10px);
    background:var(--ink);color:var(--paper);font:11.5px var(--mono);letter-spacing:.02em;
    padding:8px 14px;border-radius:999px;opacity:0;pointer-events:none;
    transition:opacity .2s ease,transform .2s ease;
  }
  .toast.on{opacity:1;transform:translate(-50%,0)}

  ::view-transition-old(root),::view-transition-new(root){animation:none;mix-blend-mode:normal}

  @media (max-width:940px){
    .sheet{margin:0;border:0;padding:24px 18px 26px;box-shadow:none}
    .layout{grid-template-columns:1fr;gap:18px}
    aside{position:static;order:-1;border-bottom:1px solid var(--line);padding-bottom:14px}
    .toc{flex-direction:row;flex-wrap:wrap;gap:0 14px;border-top:0}
    .toc a{border-bottom:1px solid var(--line-2);border-left:0;padding:5px 0}
    .toc a.active{padding-left:0;border-left:0;box-shadow:inset 0 -2px 0 var(--accent)}
    .readrail,.aside-meta,.aside-note{display:none}
    .hero{padding-top:20px}
    h1{font-size:clamp(27px,7vw,38px)}
    .conclusion{font-size:19px}
    .kpi:first-child{padding-left:16px}
    .fmt{display:none}
    .drawer{width:min(360px,96vw)}
    .ref-body{padding-left:44px}
  }

  @media (prefers-reduced-motion: reduce){
    *{animation:none !important;transition:none !important}
    html{scroll-behavior:auto}
  }

  @media print{
    body{background:#fff}
    .progress,.toc,.readrail,.aside-note,.seg,.chart-hint,.copy,.rail-right,.drawer,.drawer-bg,.palette,.palette-bg,.citecard,.toast{display:none !important}
    .sheet{margin:0;border:0;box-shadow:none;max-width:none}
    html.js .series{stroke-dashoffset:0}
    html.js .pt{opacity:1}
    section{break-inside:avoid}
  }

/* ============ 兼容层：把引擎自有块对齐到 demo 的观感 ============ */
/* `.wrap` 承担 demo 的 `.sheet` 角色 */
.wrap{max-width:1080px;margin:32px auto 56px;padding:0 48px 40px;background:var(--paper);
  border:1px solid var(--line-2);box-shadow:var(--shadow);border-radius:2px}
.wrap > .rail{display:flex;align-items:center;justify-content:space-between;gap:16px;
  padding:14px 0;border-bottom:1px solid var(--line-2);font:11.5px var(--mono);
  letter-spacing:.08em;text-transform:uppercase;color:var(--muted)}
.wrap > .rail .brand{display:flex;align-items:center;gap:8px;color:var(--ink-2);
  text-transform:none;letter-spacing:0;font-size:13px}
.wrap > .rail .brand .mark{display:grid;place-items:center;width:20px;height:20px;border-radius:5px;
  background:var(--accent);color:var(--paper);font:600 11px var(--sans)}
.wrap > .rail .brand .sep{color:var(--line)}
.wrap > .hero{padding:38px 0 10px}
.wrap > .hero .eyebrow{margin:0;font:11px var(--mono);letter-spacing:.14em;
  text-transform:uppercase;color:var(--muted)}
.wrap > .hero h1{font-family:var(--serif);font-weight:600;font-size:clamp(30px,4.2vw,46px);
  line-height:1.14;letter-spacing:-.012em;margin:14px 0;max-width:20em;text-wrap:balance}
.wrap > .hero .deck{margin:0;color:var(--ink-2);font-size:17px;line-height:1.7;max-width:44em}
.wrap > .hero .chips{display:flex;flex-wrap:wrap;gap:8px;margin:20px 0 0}
.wrap > .hero .actions{margin-top:18px;display:flex;gap:8px}
.layout{display:grid;grid-template-columns:minmax(0,1fr);gap:0}
@media (min-width:900px){.layout{grid-template-columns:190px minmax(0,1fr);gap:44px}}
.layout > aside{padding:26px 0 0}
.aside-label{font:10.5px var(--mono);letter-spacing:.14em;text-transform:uppercase;
  color:var(--muted);margin:0 0 8px}
.aside-meta{margin-top:22px;font-size:11.5px;color:var(--muted)}
.aside-meta dt{font:10px var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.aside-meta dd{margin:2px 0 10px;color:var(--ink-2)}
.aside-note{margin:18px 0 0;font-size:11px;line-height:1.6;color:var(--muted);
  border-top:1px solid var(--line-2);padding-top:12px}
.layout > main{padding:26px 0 0;min-width:0}
/* KPI 卡 */
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:0 24px;
  margin:18px 0 0;border-top:1px solid var(--line-2)}
.kpi{padding:14px 0 16px;border-bottom:1px solid var(--line-2)}
.kpi .klbl{font:10.5px var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.kpi .kval{font-family:var(--serif);font-size:30px;line-height:1.2;margin-top:6px;
  letter-spacing:-.01em;font-variant-numeric:tabular-nums}
.kpi .kval .unit{font:12.5px var(--sans);color:var(--muted);margin-left:5px;letter-spacing:0}
.kpi .kvrange{font-size:12px;color:var(--muted);margin-top:4px}
.kpi .kvslope{font:12px var(--mono);color:var(--ink-2)}
/* 数值条 */
.vbars{margin:16px 0 0}
.vbars .vrow{display:flex;align-items:center;gap:10px;margin:6px 0}
.vbars .vlbl{width:9.5em;flex:none;font-size:13px;color:var(--ink-2)}
.vbars .vtrack{position:relative;flex:1;height:10px;background:var(--line-2);
  border-radius:999px;overflow:hidden}
.vbars .vbar{position:absolute;top:0;left:0;height:100%;background:var(--accent);border-radius:999px}
.vbars .vnum{font:12px var(--mono);color:var(--muted);min-width:4.5em;text-align:right}
/* 图表 / 表格 */
figure.vchart{margin:16px 0 0}
figure.vchart svg{width:100%;height:auto;display:block;max-width:100%}
figure.vchart figcaption{font:11.5px var(--mono);color:var(--muted);margin-top:8px;letter-spacing:.04em}
.tablewrap{overflow-x:auto;margin:16px 0 0}
.tnote{font:11.5px var(--mono);color:var(--muted);margin-top:8px;letter-spacing:.03em}
/* 流程 / 时间线 / 要点 / 卡片 / 来源 */
.flow{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin:6px 0 0}
.flow .fnode{display:inline-block;border:1px solid var(--line);background:var(--paper);
  border-radius:999px;padding:6px 12px;font-size:13px}
.flow .farrow{color:var(--muted);font-family:var(--mono)}
ul.tl{list-style:none;padding:0;margin:6px 0 0;border-left:1px solid var(--line);padding-left:16px}
ul.tl > li{position:relative;padding:0 0 16px}
ul.tl > li:before{content:"";position:absolute;left:-21px;top:6px;width:7px;height:7px;
  border-radius:50%;background:var(--accent)}
.key{border-left:2px solid var(--accent);padding:2px 0 2px 14px;margin:14px 0}
.key h4{margin:0 0 6px;font:600 10.5px var(--mono);letter-spacing:.12em;
  text-transform:uppercase;color:var(--muted)}
.key ul{margin:0;padding-left:18px;font-size:14px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;
  margin:6px 0 0}
.grid .card{border-top:2px solid var(--accent);padding:10px 0 0;background:none}
.grid .card h4{margin:0 0 4px;font-size:14px}
.grid .card p{margin:0;font-size:13.5px;color:var(--ink-2)}
ol.ev{list-style:none;padding:0;margin:0}
ol.ev > li{padding:14px 0;border-top:1px solid var(--line-2)}
ol.ev > li:first-child{border-top:0}
.bluf{background:var(--hover);border-left:2px solid var(--accent);padding:14px 18px}
.bluf .t{font:600 11px var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.bluf p{margin:6px 0 0;font-family:var(--serif);font-size:17px;line-height:1.6}
/* ============ 交互层 2 ============ */
.progress{position:fixed;left:0;top:0;height:2px;width:100%;z-index:60;background:transparent}
.progress i{display:block;height:100%;width:0;background:var(--accent);transition:width .12s linear}
sup.c{cursor:pointer;border-bottom:1px solid var(--link-line);padding:0 1px}
sup.c:hover{color:var(--accent);border-bottom-color:var(--accent)}
ol.ev > li.flash{animation:kbflash 1.1s ease}
@keyframes kbflash{0%{background:var(--tint)}100%{background:transparent}}
table th[data-sort]{cursor:pointer;user-select:none}
table th[data-sort] .ar{font-size:9px;opacity:.35;margin-left:4px}
table th[data-sort].asc .ar,table th[data-sort].desc .ar{opacity:1;color:var(--accent)}
html{scroll-behavior:smooth}
@media (prefers-reduced-motion: reduce){html{scroll-behavior:auto}}
/* ============ 块级 hover 位移 ============ */
@media (hover:hover) and (prefers-reduced-motion:no-preference){
  table td:first-child{transition:padding-left .16s ease, box-shadow .16s ease}
  table tr{transition:background-color .16s ease}
  table tr:hover{background:var(--surface-4,var(--hover))}
  table tr:hover td:first-child{padding-left:16px;box-shadow:inset 3px 0 0 var(--accent)}
  .grid .card,.kpi,.key,.flow .fnode,figure.vchart,.vbars .vrow,ol.ev > li{
    transition:transform .18s ease,box-shadow .18s ease,border-color .18s ease,
               background-color .18s ease}
  .grid .card:hover,.kpi:hover,.key:hover{transform:translateY(-2px);
    box-shadow:0 10px 24px rgba(16,24,40,.10);border-color:var(--line-strong)}
  .flow .fnode:hover{transform:translateY(-2px);border-color:var(--accent);color:var(--accent)}
  .vbars .vrow:hover{transform:translateX(3px)}
  figure.vchart:hover{transform:translateY(-1px)}
  ol.ev > li:hover{transform:translateX(3px);background:var(--hover)}
}
@media print{
  table tr,.grid .card,.kpi,.key,.flow .fnode,.vbars .vrow,ol.ev > li,figure.vchart{
    transform:none!important;box-shadow:none!important}
  .progress{display:none!important}
}
"""

_ans_JS_FX2 = r"""
(function () {
  try {
    var prog = document.getElementById('kb-prog');
    if (prog) {
      var upd = function () {
        var h = document.documentElement;
        var max = (h.scrollHeight - h.clientHeight) || 1;
        prog.style.width = Math.min(100, Math.max(0, h.scrollTop / max * 100)) + '%';
      };
      window.addEventListener('scroll', upd, { passive: true });
      window.addEventListener('resize', upd);
      upd();
    }
  } catch (e) {}

  try {
    document.querySelectorAll('sup.c').forEach(function (sup) {
      sup.setAttribute('role', 'button');
      sup.setAttribute('tabindex', '0');
      var jump = function () {
        var n = (sup.textContent || '').replace(/[^0-9,]/g, '').split(',')[0];
        var ev = document.getElementById('ev');
        var items = document.querySelectorAll('ol.ev > li');
        var target = items[parseInt(n, 10) - 1];
        if (ev) ev.scrollIntoView({ behavior: 'smooth', block: 'start' });
        if (target) { target.classList.remove('flash'); void target.offsetWidth; target.classList.add('flash'); }
      };
      sup.addEventListener('click', jump);
      sup.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); jump(); }
      });
    });
  } catch (e) {}

  try {
    Array.prototype.slice.call(document.querySelectorAll('table')).forEach(function (tbl) {
      var head = tbl.tHead ? tbl.tHead.rows[0] : null;
      var body = tbl.tBodies[0];
      if (!head || !body) return;
      Array.prototype.slice.call(head.cells).forEach(function (th, idx) {
        th.setAttribute('data-sort', '1');
        th.setAttribute('title', '点击排序');
        th.setAttribute('aria-sort', 'none');
        var ar = th.querySelector('.ar');
        if (!ar) {
          ar = document.createElement('span');
          ar.className = 'ar';
          ar.setAttribute('aria-hidden', 'true');
          ar.textContent = '↕';
          th.appendChild(ar);
        }
        th.addEventListener('click', function () {
          var dir = th.classList.contains('asc') ? -1 : 1;
          Array.prototype.slice.call(head.cells).forEach(function (o) {
            o.classList.remove('asc'); o.classList.remove('desc');
            o.setAttribute('aria-sort', 'none');
            var oa = o.querySelector('.ar');
            if (oa) oa.textContent = '↕';
          });
          th.classList.add(dir === 1 ? 'asc' : 'desc');
          th.setAttribute('aria-sort', dir === 1 ? 'ascending' : 'descending');
          ar.textContent = dir === 1 ? '↑' : '↓';
          var num = function (s) { var m = String(s).replace(/,/g, '').match(/-?\d+(\.\d+)?/); return m ? parseFloat(m[0]) : null; };
          Array.prototype.slice.call(body.rows).sort(function (a, b) {
            var va = a.cells[idx] ? a.cells[idx].textContent.trim() : '';
            var vb = b.cells[idx] ? b.cells[idx].textContent.trim() : '';
            var na = num(va), nb = num(vb);
            if (na !== null && nb !== null) return (na - nb) * dir;
            return va.localeCompare(vb, 'zh') * dir;
          }).forEach(function (r) { body.appendChild(r); });
        });
      });
    });
  } catch (e) {}

  try {
    var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (!reduce && 'IntersectionObserver' in window) {
      var animate = function (el) {
        var node = el.firstChild;
        if (!node || node.nodeType !== 3) return;
        var txt = node.nodeValue || '';
        var m = txt.match(/^(\D*?)(\d[\d,]*)(.*)$/);
        if (!m) return;
        var target = parseFloat(m[2].replace(/,/g, ''));
        if (!isFinite(target) || target < 10) return;
        var t0 = performance.now(), dur = 820;
        var step = function (now) {
          var p = Math.min(1, (now - t0) / dur);
          node.nodeValue = m[1] + Math.round(target * (1 - Math.pow(1 - p, 3))) + m[3];
          if (p < 1) requestAnimationFrame(step);
          else node.nodeValue = m[1] + m[2] + m[3];
        };
        requestAnimationFrame(step);
      };
      var io = new IntersectionObserver(function (es) {
        es.forEach(function (e) {
          if (!e.isIntersecting) return;
          animate(e.target);
          io.unobserve(e.target);
        });
      }, { threshold: 0.4 });
      document.querySelectorAll('.kpi .kval').forEach(function (el) { io.observe(el); });
    }
  } catch (e) {}
})();
"""

_ans_DEMO_RAIL = (
    '<div class="rail"><span class="brand"><span class="mark">K</span><b>知识库答案页</b>'
    '<span class="sep">·</span>%s</span><span class="rail-right"><span class="fmt">FORMAT / %s</span>'
    '</span></div>')


def _ans_demo_shell(body: str, env: dict) -> str:
    """把旧 body 重排成 demo 骨架：rail → hero → layout(aside 目录+进度+检索信息) → main。"""
    body = '<div class="progress" aria-hidden="true"><i id="kb-prog"></i></div>' + body
    body = body.replace('<header class="doc">', '<header class="hero">', 1)
    body = body.replace('<p class="sub">', '<p class="deck">', 1)
    body = body.replace('<div class="metarow">', '<div class="chips">', 1)
    body = re.sub(r'<span class="badge(?: [a-z-]+)?"', '<span class="chip"', body)
    body = body.replace('<span class="chip">', '<span class="chip"><span class="dot"></span>', 1)
    body = body.replace('class="act"', 'class="iconbtn"')

    m_toc = re.search(r'<nav class="toc">([\s\S]*?)</nav>', body)
    toc_html = m_toc.group(1) if m_toc else ""
    if m_toc:
        body = body[:m_toc.start()] + body[m_toc.end():]
    toc_html = re.sub(
        r'<a href="#([^"]+)">(\d+) · ([^<]*)</a>',
        lambda m: '<a href="#%s"><span class="n">%s</span>%s</a>' % (m.group(1), m.group(2).zfill(2), m.group(3)),
        toc_html)

    body = body.replace(
        '<section id="s0"><h2><span class="num">00</span>结论摘要</h2>',
        '<section id="s0"><div class="sec-head"><span class="sec-num">00</span>'
        '<h2>结论摘要</h2><span class="sec-note">summary</span></div>', 1)
    body = re.sub(
        r'<section id="(s\d+)"><h2><span class="num">([^<]+)</span>([^<]+)</h2>',
        r'<section id="\1"><div class="sec-head"><span class="sec-num">\2</span>'
        r'<h2>\3</h2><span class="sec-note">section</span></div>',
        body)
    body = body.replace(
        '<section id="ev"><h2><span class="num">E</span>知识库来源</h2>',
        '<section id="ev"><div class="sec-head"><span class="sec-num">E</span>'
        '<h2>知识库来源</h2><span class="sec-note">references</span></div>', 1)

    m_head = re.search(r'<header class="hero">[\s\S]*?</header>', body)
    if m_head:
        head = m_head.group(0)
        m_eb = re.search(r'<p class="eyebrow">([^<]*)</p>', head)
        eyebrow = m_eb.group(1) if m_eb else ""
        body = body[:m_head.start()] + (_ans_DEMO_RAIL % (eyebrow, "ANSWER")) + head + body[m_head.end():]

    # 左侧栏（目录/已读/检索信息）整条撤掉，宽度让给正文：短答案里那 190 px 只放着
    # 三四行字，正文反而被挤窄。目录改成正文顶部一个折叠条（默认收起，点开是一排
    # 跳转胶囊）；已读百分比由顶部那条细进度条承担；检索/证据/渲染数字页脚里已有。
    nav = ""
    n_sec = len(re.findall(r"<a ", toc_html)) if toc_html else 0
    if n_sec >= 3:                       # 一两节的短答案不需要目录
        nav = ('<details class="tocbox"><summary>目录 · %d 节</summary>'
               '<nav class="toc">%s</nav></details>' % (n_sec, toc_html))
        m_hero = re.search(r'<header class="hero">[\s\S]*?</header>', body)
        if m_hero:                       # 目录落在标题区之后，别抢正文开头
            body = body[:m_hero.end()] + nav + body[m_hero.end():]
        else:
            body = body.replace('<main id="main">', '<main id="main">' + nav, 1)
    return body


def _ans_elapsed(ms):
    """毫秒 → 人读的耗时：1 s 以下给 ms，以上给秒（一位小数）。"""
    try:
        v = float(ms)
    except (TypeError, ValueError):
        return ""
    if v >= 1000:
        return "%.1f s" % (v / 1000.0)
    return "%d ms" % int(round(v))


_ANS_PALETTE_LABELS = (("blue", "蓝"), ("green", "绿"), ("ink", "墨"), ("warm", "暖"))

# 四套预设只改主色系；夜间模式固定蓝，所以选择器用 :not([data-theme="night"])。
_ans_CSS_PALETTE = r"""
  html[data-palette="blue"]:not([data-theme="night"]){--accent:#1f5fa8;--accent-2:#174b86;--accent-soft:#eaf2fb;--tint:#e8f0fa;--link-line:rgba(31,95,168,.28)}
  html[data-palette="ink"]:not([data-theme="night"]){--accent:#2f3438;--accent-2:#22262a;--accent-soft:#eef0f1;--tint:#f0f1f2;--link-line:rgba(47,52,56,.28)}
  html[data-palette="warm"]:not([data-theme="night"]){--accent:#8a5a1f;--accent-2:#6e4617;--accent-soft:#f7efe2;--tint:#f6efe4;--link-line:rgba(138,90,31,.28)}
  .palpick{display:flex;justify-content:center;align-items:center;gap:8px;margin:0 0 10px;font:12px var(--mono);color:var(--muted)}
  .palpick select{font:12px var(--mono);color:var(--ink-2);background:var(--card);border:1px solid var(--line);border-radius:6px;padding:3px 6px}
  @media print{.palpick{display:none!important}}
"""

_ans_CSS_TABLE = r"""
  /* 表格：长表保持表头可见，窄屏横向滚动；排序箭头由 th 里的 .ar 提供 */
  .tablewrap{overflow:auto;max-height:min(76vh,820px);-webkit-overflow-scrolling:touch}
  thead th{position:sticky;top:0;z-index:2;background:var(--paper)}
  table th .ar{display:inline-block;margin-left:5px;font-size:10px;opacity:.4}
  table th.asc .ar,table th.desc .ar{opacity:1;color:var(--accent)}
  @media print{.tablewrap{overflow:visible;max-height:none} thead th{position:static}}
"""

_ans_CSS_NAV = r"""
  /* 左栏撤掉后正文直接挂 .wrap 下，补回原来 `.layout > main` 的上内边距 */
  .wrap > main{padding:22px 0 0;min-width:0}
  /* 栏宽从 ~700px 放到 ~975px 后，整段散文一行太长了。段落与列表限宽 46–48em，
     表格 / 图 / 流程链 / 卡片仍占满栏宽——要宽幅的是这些，不是整行文字。 */
  main section > p,main section > blockquote{max-width:48em}
  main section li{max-width:46em}
  /* 顶部折叠目录：默认收起，只占一行高；点开是一排跳转胶囊 */
  .tocbox{margin:22px 0 0;border:1px solid var(--line-2);border-radius:8px;
    background:var(--surface-2)}
  .tocbox > summary{cursor:pointer;list-style:none;padding:9px 14px;
    font:11.5px var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
  .tocbox > summary::-webkit-details-marker{display:none}
  .tocbox > summary::after{content:"展开";float:right;text-transform:none;letter-spacing:0;
    font-size:11.5px;color:var(--accent)}
  .tocbox[open] > summary::after{content:"收起"}
  .tocbox > summary:hover{color:var(--ink-2)}
  .tocbox[open] > summary{border-bottom:1px solid var(--line-2)}
  .tocbox .toc{display:flex;flex-wrap:wrap;gap:7px 9px;margin:0;padding:12px 14px;
    flex-direction:row;border-top:0}
  .tocbox .toc a{display:inline-flex;align-items:center;gap:7px;border:1px solid var(--line);
    border-radius:6px;padding:4px 10px;background:var(--paper);font-size:12.6px;
    color:var(--ink-2);border-left:1px solid var(--line)}
  .tocbox .toc a:hover{border-color:var(--accent);color:var(--accent);background:var(--accent-soft)}
  .tocbox .toc a.active,.tocbox .toc a.on{border-color:var(--accent);color:var(--accent);
    background:var(--accent-soft);padding-left:10px}
  .tocbox .toc a .n{font:10.5px var(--mono);color:var(--muted)}
  .tocbox .toc a.on .n,.tocbox .toc a.active .n{color:var(--accent)}
  @media print{.tocbox{display:none}}
"""

_ans_CSS_FIGURE = r"""
  /* 真实插图（figure 块：文献原图、仪器照片、截图）。figure / figure img /
     figcaption 的规则原先只写在 _ans_CSS 与 _ans_CSS_BLOCKS 里，demo 重构后这两块
     不再拼进产物 —— 于是 <img> 没有任何宽度约束，按原始像素渲染（实测 1130 px 的
     图塞进 668 px 正文栏，整页出现横向滚动，右侧被切掉）。这里按 demo 层补一份最小
     规则：宽度跟栏宽走、高度按比例、图注左对齐小字。 */
  figure:not(.vchart){margin:22px 0;text-align:center}
  figure:not(.vchart) img{display:block;max-width:100%;max-height:min(64vh,620px);
    height:auto;margin:0 auto;
    border:1px solid var(--line-2);border-radius:8px;background:var(--paper)}
  figure:not(.vchart) figcaption{margin-top:9px;font-size:12.8px;line-height:1.72;
    color:var(--muted);text-align:left}
  figure:not(.vchart) figcaption b{color:var(--ink-2)}

  /* 图注折叠：文献图注三四百字，常显会把一张图撑成半屏小字墙；但它又是溯源必需的信息。
     所以默认只留一个小圆点/「图注」角标，悬停（或键盘聚焦、触屏点一下）在图底浮出
     半透明面板，打印时自动展开。 */
  .figframe{position:relative;display:block;width:fit-content;max-width:100%;
    margin:22px auto;vertical-align:top}
  .figframe.shown{width:auto}
  .figset .figframe{width:100%;margin:0}
  .figframe img{display:block;margin:0 auto}
  .figframe.folded{cursor:help;outline:none}
  .figframe .fchint{position:absolute;right:8px;bottom:8px;z-index:2;
    padding:2px 7px;border-radius:5px;
    background:color-mix(in srgb,var(--paper) 88%,transparent);
    border:1px solid var(--line-2);color:var(--muted);
    font:600 10.5px var(--sans);letter-spacing:.02em;
    transition:opacity .14s ease;pointer-events:none}
  .figframe.folded figcaption{position:absolute;left:0;right:0;bottom:0;z-index:3;
    max-height:min(52%,320px);overflow:auto;overscroll-behavior:contain;
    margin:0;padding:11px 13px 12px;border-radius:8px;
    background:color-mix(in srgb,var(--paper) 90%,transparent);
    -webkit-backdrop-filter:blur(7px) saturate(1.04);backdrop-filter:blur(7px) saturate(1.04);
    border:1px solid var(--line-2);
    box-shadow:0 12px 32px rgba(16,24,32,.14),0 2px 6px rgba(16,24,32,.06);
    color:var(--ink-2);text-align:left;
    opacity:0;visibility:hidden;transform:translateY(6px);
    transition:opacity .16s ease,transform .16s ease,visibility .16s}
  .figframe.folded:hover figcaption,
  .figframe.folded:focus figcaption,
  .figframe.folded:focus-within figcaption{opacity:1;visibility:visible;transform:none}
  .figframe.folded:hover .fchint,
  .figframe.folded:focus .fchint,
  .figframe.folded:focus-within .fchint{opacity:0}

  /* 组图：列宽由渲染器按张数/权重算好写成 inline grid-template-columns，
     这里只管间距、角标与窄屏回落。窄屏用 !important 压掉 inline 值。 */
  .figset{display:grid;gap:14px;align-items:start;margin:22px 0;text-align:center}
  .figset figure{margin:0}
  .figset figure img{max-height:min(48vh,420px)}
  .figset .figlab{display:inline-flex;align-items:center;justify-content:center;
    min-width:19px;height:19px;margin:0 auto 7px;padding:0 5px;border-radius:5px;
    background:var(--tint);color:var(--accent);font:700 11.5px var(--sans);
    letter-spacing:.02em;vertical-align:middle}
  .figset .figcap{margin-top:11px;font-size:12.8px;line-height:1.72;
    color:var(--muted);text-align:left}
  @media (max-width:1100px){.figset[data-n="3"],.figset[data-n="4"]{
    grid-template-columns:repeat(2,minmax(0,1fr))!important}}
  @media (max-width:820px){.figset[data-n]{grid-template-columns:minmax(0,1fr)!important}}

  /* 触屏没有 hover：别让图注变成"永远打不开"的隐藏内容，直接常显 */
  @media (hover:none){.figframe.folded figcaption{position:static;opacity:1;visibility:visible;
    transform:none;max-height:none;margin-top:9px;padding:0;border:0;background:none;
    -webkit-backdrop-filter:none;backdrop-filter:none}
    .figframe .fchint{display:none}}
  @media print{figure:not(.vchart) img{border-color:#ccc;max-height:74vh}
    .figset{grid-template-columns:repeat(2,minmax(0,1fr))!important}
    .figframe.folded figcaption{position:static;opacity:1;visibility:visible;transform:none;
      max-height:none;margin-top:9px;padding:0;border:0;background:none;
      -webkit-backdrop-filter:none;backdrop-filter:none}
    .figframe .fchint{display:none}}
"""

_ans_CSS_KPI = r"""
  /* KPI 卡：demo 样式用上下细线拼成表格，4 个指标会排成 3+1，第二行右边两块是
     空白网格，看起来像一张没画完的表。改回独立卡片后，任意数量换行都不出现空洞。 */
  .kpis{grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;border-top:0}
  .kpis.n4{grid-template-columns:repeat(2,minmax(0,1fr))}
  @media (min-width:1100px){.kpis.n4{grid-template-columns:repeat(4,minmax(0,1fr))}}
  .kpi{background:var(--surface-2);border:1px solid var(--line-2);border-radius:10px;
    padding:14px 16px}
"""

_ans_CSS_BARS = r"""
  /* 数值条的定位/间距：demo 样式只覆盖了 vtrack/vbar/vnum，vaxis 与单位/倍数间距
     仍靠旧 CSS，而旧 CSS 在 demo 重构后不再拼进产物 —— 结果轴标签全挤成一行、
     "300,000cm⁻²1×" 粘在一起。这里补一份最小规则，放在 demo CSS 之后。 */
  .vbars .vaxis{position:relative;height:24px;margin-top:2px}
  .vbars .vaxis .tk{position:absolute;top:5px;transform:translateX(-50%);white-space:nowrap;
    font:11.4px var(--mono);color:var(--muted)}
  .vbars .vaxis .tk.first{transform:none}
  .vbars .vstats{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 12px}
  .vbars .vstats span{white-space:nowrap}
  .vbars .vnum{display:flex;align-items:baseline;justify-content:flex-end;gap:5px;min-width:8.5em;
    font:12px var(--mono);color:var(--muted);text-align:right}
  .vbars .vnum .unit,.vbars .vnum .fold{white-space:nowrap;font-size:12px;color:var(--muted)}
  .ev-f{display:flex;flex-wrap:wrap;gap:4px 14px}
"""

_ans_JS_PALETTE = r"""
(function(){var s=document.getElementById('kb-palette');if(!s)return;var k='kb-palette';
try{var v=localStorage.getItem(k);if(v){document.documentElement.dataset.palette=v;s.value=v;}}catch(e){}
s.addEventListener('change',function(){document.documentElement.dataset.palette=s.value;
try{localStorage.setItem(k,s.value);}catch(e){}});})();
"""


def _ans_load_theme(req):
    """工作区主题：`.kb-rag/answer-theme.json`，其次 `state.json` 的 theme 字段。

    只在信封没带 theme 时调用。读不到就返回空 dict —— 主题坏掉不能连带把答案渲染弄挂。
    """
    paths = []
    kb_root = str((req or {}).get("kb_root") or ".kb")
    try:
        paths.append(Path(kb_root).expanduser().resolve().parent / ".kb-rag" / "answer-theme.json")
    except Exception:                                            # noqa: BLE001
        pass
    paths.append(Path.cwd() / ".kb-rag" / "answer-theme.json")
    seen = set()
    for p in paths:
        if str(p) in seen:
            continue
        seen.add(str(p))
        try:
            obj = json.loads(p.read_text(encoding="utf-8-sig"))
        except Exception:                                        # noqa: BLE001
            continue
        if isinstance(obj, dict):
            t = obj.get("theme") if isinstance(obj.get("theme"), dict) else obj
            if isinstance(t, dict):
                return t
    for p in (Path.cwd() / ".kb-rag" / "state.json",):
        try:
            obj = json.loads(p.read_text(encoding="utf-8-sig"))
            t = obj.get("theme") if isinstance(obj, dict) else None
            if isinstance(t, dict):
                return t
        except Exception:                                        # noqa: BLE001
            pass
    return {}


def _ans_theme_css(theme):
    """theme dict → (palette, 额外 CSS)。非法键/值静默丢弃，不阻断渲染。"""
    theme = theme if isinstance(theme, dict) else {}
    palette = str(theme.get("palette") or "").strip().lower()
    if palette not in ("blue", "green", "ink", "warm"):
        palette = ""
    parts = []
    accent = str(theme.get("accent") or "").strip()
    if re.match(r"^#[0-9A-Fa-f]{3,8}$", accent):
        parts.append(":root{--accent:%s}" % accent)
    ov = theme.get("overrides")
    if isinstance(ov, dict):
        decls = []
        for k, v in ov.items():
            k, v = str(k), str(v)
            if re.match(r"^--[A-Za-z0-9-]+$", k) and re.match(r"^[#A-Za-z0-9(),.%\s\-]+$", v):
                decls.append("%s:%s" % (k, v))
        if decls:
            parts.append(":root{%s}" % ";".join(decls))
    custom = theme.get("css")
    if isinstance(custom, str) and custom.strip():
        # 大小写不敏感地转义 `</style`：HTML 分词器对结束标签名不分大小写，
        # 但 `str.replace` 是敏感的 —— `</StYlE>` 能直接冲出 <style> 注入 <script>
        # （2026-11-29 实测：注入生效且 selfcheck 返回空）。
        parts.append(re.sub(r"</(?=style)", r"<\\/", custom, flags=re.I)[:20000])
    return palette, "\n".join(parts)


# ── 排版令牌（改字体/字号只改这里）──────────────────────────────────────────────
# 为什么单列一张表：引用块、元信息行、编号、来源声明各自散落着 font-family/size/line-height
# 时，改一次风格要在四五处 CSS 里找；调字号又会顺手改错层级。这里把**排版**收成数据，
# 下面的 `_ans_type_css()` 只负责把令牌渲染成 CSS 变量 + 规则：
#   · 想换字体 → 改 serif/sans；
#   · 想调大小/行高/对齐 → 改 quote_size / quote_lh / quote_align；
#   · 想让预览与页面同步 → 跑 `python tools/kb_type_preview.py`（同一个令牌表出样张）。
_ANS_TYPE = {
    # 西文在前、中文兜底：论文正文＝Times 系列 + 宋体
    "serif": '"Times New Roman","Nimbus Roman",Galaxy,Georgia,"Songti SC","SimSun",serif',
    "sans": '-apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif',
    "quote_size": "14.6px",      # 原文段落字号
    "quote_lh": "1.78",          # 原文段落行高（论文正文偏松）
    "quote_align": "justify",    # 两端对齐
    "meta_size": "12.6px",       # 期刊/年份/作者行
    "refn_size": "13px",         # [n] 编号
    "refn_weight": "700",
    "title_size": "14.2px",      # 题目行
    "title_weight": "600",
    "note_size": "12.6px",       # 来源声明 / 小节说明
}


def _ans_type_css() -> str:
    """把 `_ANS_TYPE` 渲染成 CSS 变量 + 引用块的排版规则（排在样式表最后一层）。"""
    t = dict(_ANS_TYPE)
    return """
:root{--kb-serif:%(serif)s;--kb-sans:%(sans)s;
  --kb-quote-size:%(quote_size)s;--kb-quote-lh:%(quote_lh)s;--kb-meta-size:%(meta_size)s;
  --kb-refn-size:%(refn_size)s;--kb-title-size:%(title_size)s;--kb-note-size:%(note_size)s}
#refs .ev-q{font-family:var(--kb-serif);font-size:var(--kb-quote-size);line-height:var(--kb-quote-lh);
  text-align:%(quote_align)s;hyphens:auto}
#refs .ev-t{font-size:var(--kb-title-size);font-weight:%(title_weight)s}
#refs .ev-m{font-size:var(--kb-meta-size)}
#refs .refn{font-size:var(--kb-refn-size);font-weight:%(refn_weight)s}
#refs .ev-note,.srcnote{font-size:var(--kb-note-size)}
""" % t


_ans_CSS_REFS = r"""
/* 参考文献（引用格式 v3）：编号与正文上标同号；数值高亮走 --mark。
   必须排在样式表最后 —— compat 层有 .hl{font-weight:600;color:var(--ink)} 与
   ol.ev > li{padding:14px 0}，会把高亮底色和编号位置一起盖掉。
   **字号/字体/行高不写在这里**：全部来自 _ANS_TYPE（见上面的 _ans_type_css）。 */
#refs h2 .num{margin-right:.42em}
#refs .ev-m{margin-left:2.1em}
#refs ol.ev > li{padding-left:0}
#refs ol.ev > li::before{content:none}
#refs .refn{font-family:var(--mono);color:var(--accent);margin-right:7px}
.srcnote{color:var(--ink-3);margin:20px 0 6px;line-height:1.6}
.srcnote a{color:var(--accent);border-bottom:1px solid rgba(74,158,255,.45)}
#refs .hl,.ev-q .hl{background:var(--mark,#fff2c2);color:var(--mark-ink,#5a4300);
  padding:0 2px;border-radius:3px;font-weight:600}
/* 原文段落：论文正文字体（西文 Times / 中文宋体），字号与行高来自令牌表。 */
#refs .ev-q{margin:8px 0 0;padding:9px 14px;border-left:3px solid var(--line);
  background:var(--surface-4,#f7f9fc);border-radius:0 6px 6px 0}
"""

_ans_CSS_COMPAT = r"""
/* ---- demo 重构漏拼的老规则（2026-11-29 补齐）---------------------------------
   .cellbar  = 表格格内条：不声明 display/height 时宽度恒 0，屏幕上什么也没有；
   .skip     = “跳到正文”：不声明时它就是个普通链接，每页左上角常驻一行；
   layout-doc = body class 里的 doc 档：没有规则时与 card 完全一样。 */
td .cellbar{display:block;position:relative;height:14px;min-width:54px}
td .cellbar i{display:block;height:14px;border-radius:3px;
  background:linear-gradient(90deg,var(--accent),#4b86c9);opacity:.85}
td .cellbar i.S{background:var(--ink-2);opacity:.72;border-radius:2px;height:9px;margin-top:2px}
.skip{position:absolute;left:-9999px}
.skip:focus{position:static;display:inline-block;margin:8px;padding:8px 14px;background:#fff;
  border:2px solid var(--accent);border-radius:8px}
body.layout-doc h2 .num{background:none;color:var(--ink-2)}
@media print{td .cellbar i{-webkit-print-color-adjust:exact;print-color-adjust:exact}}
"""


def _ans_render(env: dict) -> str:
    """kb-answer v1 信封 → 自包含 HTML。同一输入必须产生同一字节。"""
    tpl_id = env.get("template") or "review"
    tpl = _ans_TEMPLATES.get(tpl_id, _ans_TEMPLATES["review"])
    fields = env.get("fields") or {}
    # 第一跳（instant）走紧凑排版，见 _instant_sections 的说明
    compact = tpl_id == "instant" or env.get("compact") is True
    # 配色：信封 theme 优先，其次工作区文件（_answer_finish 已填进 env）；没写就是默认绿。
    _palette, _theme_css = _ans_theme_css(env.get("theme"))
    _pal_name = _palette or "green"

    # ---- 头部 ----
    badges = []
    vk, vl = _ans_VERDICT.get(env.get("verdict") or "hit", ("ok", "命中"))
    badges.append('<span class="badge %s">%s</span>' % (vk, _ans_esc(vl)))
    badges.append('<span class="badge"><b>%s</b></span>' % _ans_esc(tpl["label"]))
    if env.get("depth"):
        badges.append('<span class="badge">%s</span>' % _ans_esc(_ans_DEPTH.get(env["depth"], env["depth"])))
    if env.get("hits") is not None:
        badges.append('<span class="badge">命中 <b>%s</b> 块</span>' % _ans_esc(env["hits"]))
    if env.get("ms") is not None:
        badges.append('<span class="badge"><b>%s</b> ms</span>' % _ans_esc(env["ms"]))
    if env.get("reranker"):
        badges.append('<span class="badge">精排 <b>%s</b></span>' % _ans_esc(str(env["reranker"]).split(" ")[0]))

    h = []
    if env.get("nav"):
        h.append('<div class="nav">%s</div>' % " · ".join(
            '<a href="%s">%s</a>' % (_ans_esc(x.get("href", "#")), _ans_esc(x.get("text", "")))
            for x in env["nav"]))
    h.append('<main id="main">')                      # 语义地标：打印时展开链接 URL 靠它定位
    h += ['<header class="doc">',
          '<div class="eyebrow">%s</div>' % _ans_esc(env.get("eyebrow") or tpl["eyebrow"]),
          "<h1>%s</h1>" % _ans_esc(env.get("query", "")),
          '<p class="sub">%s</p>' % _ans_esc(env.get("sub") or tpl["desc"]),
          '<div class="metarow">%s</div>' % "".join(badges),
          '<div class="actions">',
          '<button class="act" onclick="window.print()">🖨 打印 / 导出 PDF</button>',
          '<button class="act" onclick="copyAll()">📋 复制全文为 Markdown</button>',
          "</div>", "</header>"]

    # ---- 00 结论摘要 ----
    # 模板若把 bottom_line 放首位（且是 note），就提到 00 里当"主要结论"，
    # 正文从 01 开始编号——与参考样例的结构一致，避免同一句结论出现两次。
    specs = list(tpl["sections"])
    head_spec = None
    if specs and specs[0]["id"] == "bottom_line" and specs[0]["kind"] == "note":
        head_spec = specs.pop(0)

    toc_items = []
    body_sections = []
    n = 0
    for spec in specs:
        v = fields.get(spec["id"])
        if v in (None, "", []):
            continue
        n += 1
        sid = "s%d" % n
        toc_items.append((sid, "%d · %s" % (n, spec["label"])))
        body_sections.append((sid, "%02d" % n, spec["label"], _ans_BLOCKS[spec["kind"]](v, spec, env)))

    if compact:
        # 第一跳：不建目录、不做每格一卡，答案直接落在首屏
        h += _ans__instant_sections(env, tpl, fields)
    else:
        hv = fields.get(head_spec["id"]) if head_spec else None
        # 模板首位没有 bottom_line、也没传 summary 时，00 节只剩目录：标题写着"结论摘要"
        # 却没有摘要，是页面上的假节。这时目录单独成块，正文从 01 开始。
        _has_lead = hv not in (None, "", []) or bool(env.get("summary"))
        if _has_lead:
            h.append('<section id="s0"><h2><span class="num">00</span>结论摘要</h2>')
        if hv not in (None, "", []):
            # 结论块不同于提示框：它是页面第二视觉层（仅次于标题）；底色按判定走，
            # 否则"库里没有"会顶着成功绿。所以走 bluf 变体。
            h.append(_ans_BLOCKS[head_spec["kind"]](
                hv, dict(head_spec, show_title=True, variant=_ans__lead_class(env.get("verdict"))), env))
        elif env.get("summary"):
            # summary = 引擎预填的主要结论。模板首位有 bottom_line 时以模型填的字段为准，
            # 字段为空才回落到这里（L3 预填 → L2 填空的降级阶梯）。
            h.append('<div class="bluf"><span class="t">主要结论</span><p>%s%s</p></div>'
                     % (_ans__md_inline(env["summary"]), _ans_sup(env.get("summary_refs"))))
        if toc_items:
            h.append('<nav class="toc">%s</nav>' % "".join(
                '<a href="#%s">%s</a>' % (i, _ans_esc(t)) for i, t in toc_items))
        if _has_lead:
            h.append("</section>")

        for sid, num, label, html_body in body_sections:
            h.append('<section id="%s"><h2><span class="num">%s</span>%s</h2>%s</section>'
                     % (sid, num, _ans_esc(label), html_body))

    h.append(_ans_suggest_html(env.get("suggest")))

    evs = env.get("evidence") or []
    if evs:
        h.append('<section id="refs"><h2><span class="num">R</span>参考文献</h2>'
                 '<p class="ev-note">编号 [n] 与正文引注一一对应；每条给出题目、期刊、年份、作者'
                 '与来源段落的前后几句，关键数值已高亮。</p>%s</section>'
                 % _ans_evidence_html(evs))

    if env.get("source_note"):
        # 来源声明里的 [kb-rag](repo) 是给聊天用的 markdown；页面里转成真链接。
        h.append('<p class="srcnote">%s</p>' % _ans_note_html(env["source_note"]))
    h.append("</main>")
    _foot_time = []
    if env.get("ms") is not None:
        _foot_time.append("检索 %s" % _ans_elapsed(env["ms"]))
    _tim = env.get("timing") if isinstance(env.get("timing"), dict) else {}
    if isinstance(_tim.get("recall_ms"), int):
        _foot_time.append("召回 %s" % _ans_elapsed(_tim["recall_ms"]))
    if isinstance(_tim.get("rerank_ms"), int):
        _foot_time.append("精排 %s" % _ans_elapsed(_tim["rerank_ms"]))
    if env.get("render_ms") is not None:
        _foot_time.append("渲染 %s" % _ans_elapsed(env["render_ms"]))
    _pal_opts = "".join('<option value="%s"%s>%s</option>'
                        % (k, ' selected' if k == _pal_name else '', label)
                        for k, label in _ANS_PALETTE_LABELS)
    h.append('<footer class="doc"><div class="palpick"><label for="kb-palette">配色</label>'
             '<select id="kb-palette" aria-label="配色">%s</select></div>%s<br>%s%s</footer>'
             % (_pal_opts,
                _ans_esc(env.get("footer") or
                    "由 kb-rag 引擎从 kb-answer 信封确定性渲染 · 协议 kb-answer v%s · 模板 %s"
                    % (env.get("version", 1), tpl_id)),
                "Ctrl/Cmd + P 可直接打印或导出为 PDF 分享",
                ("<br>%s" % " · ".join(_foot_time)) if _foot_time else ""))

    body = _ans_demo_shell("\n".join(h), env)
    layout = env.get("layout") or "card"
    if layout not in ("card", "doc"):
        # layout/template 会直接拼进 <body class>：带引号的值能注入事件属性
        # （实测 `<body class="layout-card" onmouseover="alert(2) tpl-x" onload="alert(1)">`）。
        layout = "card"
    tpl_cls = re.sub(r"[^a-z0-9_-]", "", str(tpl_id).lower()) or "review"
    # CSS_V2 追加在最后：同特异性下后写的胜出，覆盖层才能盖住布局 CSS
    css = (_ans_CSS_DEMOALL + _ans_CSS_MOTION + _ans_CSS_INTERACT
           + _ans_CSS_SECTION + _ans_CSS_PALETTE + _ans_CSS_BARS + _ans_CSS_KPI
           + _ans_CSS_TABLE + _ans_CSS_FIGURE + _ans_CSS_NAV + _ans_CSS_COMPAT + _ans_CSS_REFS + _ans_type_css()
           + "\n" + _theme_css)
    # 只有真的出现公式时才引入 MathJax —— 不带公式的输出保持零外部请求
    use_math = 'class="tex"' in body
    head_extra = _ans_MATH_HEAD if use_math else ""
    # JS 被禁用时 math-pending 会一直挂着 → 公式既非 MathJax 也非兜底，等于消失。
    # <noscript> 里补一条样式翻回来（渐进增强该有的样子）。
    noscript = ("<noscript><style>.math-pending .tex{visibility:visible}"
                ".math-pending .math-fallback{display:block}</style></noscript>\n") if use_math else ""

    return ("<!DOCTYPE html>\n<html lang=\"zh-CN\" data-palette=\"%s\">\n<head>\n<meta charset=\"UTF-8\">\n"
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            '<meta name="color-scheme" content="light dark">\n'
            "<title>%s · kb-answer</title>\n<style>\n%s\n</style>\n%s%s</head>\n"
            '<body%s>\n<a class="skip" href="#main">跳到正文</a>\n<div class="wrap">\n%s\n</div>\n'
            "<script>\n%s\n</script>\n</body>\n</html>\n"
            % (_pal_name, _ans_esc(env.get("query", "")[:60]), css, head_extra, noscript,
               (' class="math-pending layout-%s tpl-%s"' % (layout, tpl_cls)) if use_math
               else (' class="layout-%s tpl-%s"' % (layout, tpl_cls)), body,
               _ans_JS + "\n" + _ans_MOTION_JS + "\n" + _ans_JS_INTERACT + "\n" + _ans_JS_FX2
               + "\n" + _ans_JS_PALETTE))


def _ans_validate(env: dict) -> list:
    """渲染前的引注校验：[n] 必须落在 evidence 下标范围内（1 基）。

    这是 kb-answer 协议「渲染端裁剪」的一半——模型可能引用不存在的编号，
    渲染层必须挡住：**错号比没有引用更糟**，它会让溯源链断在最关键的一步。
    返回错误列表，空列表 = 通过。
    """
    n_ev = len(env.get("evidence") or [])
    used: list = []

    def walk(o):
        if isinstance(o, dict):
            r = o.get("refs")
            if isinstance(r, list):
                used.extend(r)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for key in ("fields", "suggest"):
        walk(env.get(key))
    # summary_refs 不经过 fields，旧实现完全漏校：越界编号会被渲染成指向不存在来源的上标。
    for x in (env.get("summary_refs") or []):
        used.append(x)
    # 混合类型（"1" 与 0 同时出现）直接 sorted 会 TypeError，而这是**校验器**——
    # 输入本来就可能脏，排序键退化成 (类型名, 字符串)，照样能列出越界项。
    bad = sorted({x for x in used if not isinstance(x, int) or isinstance(x, bool)
                  or x < 1 or x > n_ev},
                 key=lambda v: (type(v).__name__, str(v)))
    if bad:
        return ["引注 [%s] 越界：本信封只有 %d 条证据" % (",".join(str(b) for b in bad), n_ev)]
    return []


# 只有这几类块的字符串是「原样 HTML」（不转义）：表格单元格、图注、代码。
# 其余块的内容都会过 _md_inline（转义一切，只放行 $..$ / `..` / **..**）。
# table 现在还要接受 markdown 管道表（内含 | 与缩进），它必须能走到 _ans_parse_pipe_table。
_ans_RAW_HTML_KINDS = {"table", "figure", "code"}
_ans__HTMLISH = __import__("re").compile(r"<\s*/?\s*[a-zA-Z]")


def _ans_validate_content(env: dict) -> list:
    """检测「内容里预埋 HTML」——它会被 _md_inline 转义成字面文本，静默毁掉排版。

    典型踩法：在 text 字段里写 `<sup class="c">[1]</sup>` 想加引注。正确做法是
    把编号放进同级的 `refs` 列表，由渲染器生成上标。
    """
    tpl = _ans_TEMPLATES.get(env.get("template") or "review") or {}
    kinds = {s["id"]: s.get("kind") for s in tpl.get("sections", [])}
    errs = []

    def walk(o, kind, path):
        if isinstance(o, dict):
            for k, v in o.items():
                walk(v, kind, "%s.%s" % (path, k))
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, kind, "%s[%d]" % (path, i))
        elif isinstance(o, str) and kind not in _ans_RAW_HTML_KINDS and _ans__HTMLISH.search(o):
            errs.append("%s 里出现 HTML 标签，会被转义成字面文本：%s"
                        % (path or "内容", o[max(0, _ans__HTMLISH.search(o).start()):][:48]))

    for fid, val in (env.get("fields") or {}).items():
        walk(val, kinds.get(fid, "text"), "fields.%s" % fid)
    walk(env.get("suggest"), "suggest", "suggest")
    walk(env.get("summary"), "text", "summary")          # 也过 _md_inline，别忘了它
    return errs


def _ans_selfcheck(page: str) -> list:
    errs = []
    from html.parser import HTMLParser
    void = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
            "meta", "param", "source", "track", "wbr"}

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack = []

        def handle_starttag(self, tag, attrs):
            if tag not in void:
                self.stack.append(tag)

        def handle_endtag(self, tag):
            if tag in void:
                return
            if not self.stack:
                errs.append("多余的 </%s>" % tag)
            elif self.stack[-1] != tag:
                errs.append("未配平：期望 </%s>，实际 </%s>" % (self.stack[-1], tag))
                if tag in self.stack:
                    while self.stack and self.stack.pop() != tag:
                        pass
            else:
                self.stack.pop()

    p = P()
    p.feed(page)
    if p.stack:
        errs.append("未闭合：%s" % ", ".join(p.stack))

    # 外部请求：只允许 data: 内嵌图；MathJax 仅在页面真的含公式时放行
    use_math = 'class="tex"' in page
    for m in __import__("re").finditer(r'\ssrc="([^"]*)"', page):
        u = m.group(1)
        if u.startswith("data:"):
            continue
        if use_math and u == _ans_MATHJAX_URL:
            continue
        errs.append("外部资源 src=%s" % u[:70])
    # 出网请求：先剥掉两类**不是请求**的 http(s) 出现，否则自检会咬自己的尾巴：
    #   · <a href="https://doi.org/..."> —— 用户点击的外链，页面本身不会去取；
    #   · xmlns="http://www.w3.org/2000/svg" —— SVG 命名空间声明，只是标识符。
    # 早期版本直接搜 "http://"，结果只要正文提到一个 http 地址就报错（实测被引文里的
    # http://arxiv.org 触发），于是这条自检只能被无视 —— 一个总在叫的警报比没有更糟。
    probe = __import__("re").sub(r'<a\b[^>]*>', "<a>", page)
    probe = probe.replace('xmlns="http://www.w3.org/2000/svg"', "xmlns=svg")
    # MathJax 的 head 是公式页的合法外链（上面 src 循环已白名单），但它同样含 http(s) 与
    # <script>：第二段扫描会咬到自己——旧实现导致**每个**公式页都报一条“出现外部依赖”，
    # 真正的告警反而被忽视。先剥掉再扫。
    probe = probe.replace(_ans_MATH_HEAD, "")
    for bad in ("<link", "@import", "url(", "http://", "https://"):
        if __import__("re").search(__import__("re").escape(bad), probe, __import__("re").I):
            errs.append("出现外部依赖：%s" % bad)
    # 内联脚本白名单：引擎自带的交互脚本 1 段 +（仅公式页）MathJax 的 head。
    # 其他 <script> 一律当注入报出：</style> 逃逸、refs 里预埋的 HTML 都走这条路。
    _re = __import__("re")
    # 白名单按实际组件算，不写死：引擎交互脚本 1 段 +（仅公式页）MathJax head 里的 3 段。
    # 写死 2 会让所有公式页误报（实测：白名单 2、实际 4），又变成“总在叫的警报”。
    allowed_scripts = 1
    if use_math:
        allowed_scripts += len(_re.findall(r"<script\b", _ans_MATH_HEAD, _re.I))
    n_scripts = len(_re.findall(r"<script\b", page, _re.I))
    if n_scripts > allowed_scripts:
        errs.append("出现非引擎自带的内联脚本（%d 段，白名单 %d；疑似注入）"
                    % (n_scripts, allowed_scripts))
    return errs
# ==== END kb-answer HTML renderer ====


# ---------------------------------------------------------------- main


_CALL_LOG_VERSION_DIR = "v1"
_CALL_LOG_MAX_BYTES = 64 * 1024
_CALL_LOG_MAX_GROUPS = 16
_CALL_LOG_LOCK_WAIT_S = 0.005
_CALL_LOG_FILE_RE = re.compile(r"^([0-9a-f]{16}-[0-9a-f]{16})(?:\.1)?\.csv$")
_CALL_LOG_COMMAND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_CALL_LOG_HOME_ROOT_COMMANDS = frozenset(("queue_add", "queue_status", "queue_run", "fetch"))
_CALL_LOG_NO_ROOT_COMMANDS = frozenset(("reload", "websearch", "answer"))


def _call_log_origin():
    """Origin marker passed by the DSH plugin / MCP client; CLI is the default."""
    for arg in sys.argv[1:]:
        if arg == "--kb-origin=mcp":
            return "m"
        if arg == "--kb-origin=dsh":
            return "d"
    return "c"


def _call_log_norm_path(value):
    path = os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(value))))
    if os.name == "nt":
        path = os.path.normcase(path)
    return path


def _call_log_scope_root(command, req):
    """Effective library root for grouping; never stored in clear text."""
    if command in _CALL_LOG_NO_ROOT_COMMANDS:
        return ""
    raw = req.get("kb_root") if isinstance(req, dict) else None
    if isinstance(raw, str) and raw.strip():
        value = raw.strip()
    elif command in _CALL_LOG_HOME_ROOT_COMMANDS:
        value = str(Path.home() / ".kb-rag")
    else:
        value = resolve_kb_root(None, auto_init=False)
    try:
        return _call_log_norm_path(value)
    except Exception:
        return ""


def _call_log_digest(value, key):
    return hashlib.blake2s(value.encode("utf-8", "surrogatepass"), key=key, digest_size=8).hexdigest()


def _call_log_ensure_dir(path):
    missing = []
    cur = path
    while not cur.exists():
        missing.append(cur)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    for item in reversed(missing):
        try:
            os.mkdir(item, 0o700)
        except FileExistsError:
            pass


@contextlib.contextmanager
def _call_log_lock(log_dir):
    """Bounded best-effort exclusive lock. Never hold it during engine work."""
    fd = None
    try:
        fd = os.open(str(log_dir / ".lock"),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        deadline = time.monotonic() + _CALL_LOG_LOCK_WAIT_S
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    if os.fstat(fd).st_size == 0:
                        os.write(fd, b"\0")
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.0005)
        try:
            yield
        finally:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _call_log_key(log_dir):
    path = log_dir / ".key"
    try:
        key = path.read_bytes()
        return key if len(key) == 16 else None
    except FileNotFoundError:
        pass
    except OSError:
        return None
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL
                     | getattr(os, "O_BINARY", 0), 0o600)
        try:
            os.write(fd, os.urandom(16))
        finally:
            os.close(fd)
    except FileExistsError:
        pass
    except OSError:
        return None
    try:
        key = path.read_bytes()
        return key if len(key) == 16 else None
    except OSError:
        return None


def _call_log_groups(log_dir):
    groups = {}
    try:
        entries = list(os.scandir(str(log_dir)))
    except OSError:
        return groups
    for entry in entries:
        match = _CALL_LOG_FILE_RE.match(entry.name)
        if not match:
            continue
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            stat = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        group = match.group(1)
        if group not in groups:
            groups[group] = [stat.st_mtime_ns, [entry.name]]
        else:
            groups[group][0] = max(groups[group][0], stat.st_mtime_ns)
            groups[group][1].append(entry.name)
    return groups


def _call_log_make_room(log_dir, keep_group):
    groups = _call_log_groups(log_dir)
    if keep_group in groups:
        return True
    while len(groups) >= _CALL_LOG_MAX_GROUPS:
        oldest = None
        for name in groups:
            if name == keep_group:
                continue
            if oldest is None or groups[name][0] < groups[oldest][0]:
                oldest = name
        if oldest is None:
            return False
        for name in groups[oldest][1]:
            try:
                os.unlink(str(log_dir / name))
            except OSError:
                return False
        del groups[oldest]
    return True


def _call_log_write_line(log_dir, group_name, line):
    if len(line) > _CALL_LOG_MAX_BYTES:
        return False
    primary = log_dir / group_name
    backup = log_dir / (group_name[:-4] + ".1.csv")
    if not _call_log_make_room(log_dir, group_name):
        return False
    try:
        fd = os.open(str(primary),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        return False
    try:
        size = os.fstat(fd).st_size
        if size > 0:
            os.lseek(fd, size - 1, os.SEEK_SET)
            if os.read(fd, 1) != b"\n":
                os.lseek(fd, 0, os.SEEK_SET)
                data = bytearray()
                while True:
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    data += chunk
                idx = data.rfind(b"\n")
                size = idx + 1 if idx >= 0 else 0
                os.ftruncate(fd, size)
        if size + len(line) > _CALL_LOG_MAX_BYTES:
            os.close(fd)
            fd = None
            try:
                os.replace(str(primary), str(backup))
            except OSError:
                return False
            fd = os.open(str(primary),
                         os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
        os.lseek(fd, 0, os.SEEK_END)
        view = memoryview(line)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                return False
            view = view[written:]
        return True
    except OSError:
        return False
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def _call_log_append(command, req, status, ms):
    """Append one compact record, swallowing every logging failure."""
    try:
        if not _CALL_LOG_ENABLED or not _CALL_LOG_ROOT_DIR:
            return
        if not isinstance(command, str) or not _CALL_LOG_COMMAND_RE.match(command):
            return
        log_root = Path(_CALL_LOG_ROOT_DIR)
        if not log_root.is_absolute():
            return
        log_text = str(log_root)
        if log_text.startswith("\\\\") or log_text.startswith("//"):
            return
        log_dir = log_root / _CALL_LOG_VERSION_DIR
        try:
            duration = int(ms)
        except Exception:
            duration = 0
        duration = max(0, min(99999999, duration))
        result = int(status) if status in (0, 1, 2) else 2
        origin = _call_log_origin()
        line = ("%d,%s,%s,%d,%d\n"
                % (int(time.time()), origin, command, result, duration)).encode("ascii")
        if len(line) > _CALL_LOG_MAX_BYTES:
            return
        _call_log_ensure_dir(log_dir)
        with _call_log_lock(log_dir):
            key = _call_log_key(log_dir)
            if key is None:
                return
            try:
                cwd = _call_log_norm_path(os.getcwd())
            except Exception:
                cwd = ""
            root = _call_log_scope_root(command, req)
            group_name = "%s-%s.csv" % (
                _call_log_digest(cwd, key),
                _call_log_digest(root if root else "<no-kb>", key),
            )
            _call_log_write_line(log_dir, group_name, line)
    except Exception:
        return


def _invoke_logged(command, req, handler):
    """Run a top-level command and record it; logging must never affect the result."""
    if not _CALL_LOG_ENABLED:
        return handler(req)
    t0 = time.perf_counter_ns()
    try:
        resp = handler(req)
    except BaseException:
        try:
            _call_log_append(command, req, 2,
                             (time.perf_counter_ns() - t0) // 1000000)
        except Exception:
            pass
        raise
    try:
        failed = isinstance(resp, dict) and resp.get("ok") is False
        _call_log_append(command, req, 1 if failed else 0,
                         (time.perf_counter_ns() - t0) // 1000000)
    except Exception:
        pass
    return resp


def _expand_req_paths(req):
    """展开请求里用户显式传入的 ~ 路径；不处理其它字段。"""
    if not isinstance(req, dict):
        return req
    out = dict(req)
    for key in ("kb_root", "zotero_db"):
        value = out.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = os.path.expanduser(value)
    return out


def main():
    if len(sys.argv) < 2:
        sys.stdout.write(json.dumps({"ok": False, "error": "usage: kb_engine.py "
                                     "<ingest|ingest_async|status|search|rag|verify|figures|answer|stats|"
                                     "zotero|dedup|clear|fetch|websearch|meta_fix|classify|reload|state|models|"
                                     "models_download|run_job|serve|queue_add|queue_status|queue_run|library|root>"}))
        return 1
    command = sys.argv[1]
    if command == "serve":
        cmd_serve()
        return 0
    if command == "run_job":          # 后台任务子进程入口（argv 传 job 文件，不走 stdin）
        _ensure_root_runtime()
        run_async_job(sys.argv[2] if len(sys.argv) > 2 else "")
        return 0
    if command == "models_download":  # 首次准备：argv 传 JSON（子进程不该依赖 stdin）
        try:
            req = json.loads(sys.argv[2] if len(sys.argv) > 2 else "{}")
        except Exception as e:
            sys.stdout.write(json.dumps({"ok": False, "error": "bad argv JSON: %s" % e}))
            return 1
        req = _expand_req_paths(req)
        _ensure_root_runtime()
        try:
            resp = _invoke_logged("models_download", req, cmd_models_download)
        except Exception as e:
            resp = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        sys.stdout.write(json.dumps(resp, ensure_ascii=True))
        return 0 if resp.get("ok") else 1
    handler = {"ingest": cmd_ingest, "ingest_async": cmd_ingest_async, "status": cmd_status,
               "search": cmd_search, "rag": cmd_rag, "verify": cmd_verify, "answer": cmd_answer,
               "figures": cmd_figures,
               "stats": cmd_stats, "zotero": cmd_zotero,
               "dedup": cmd_dedup, "clear": cmd_clear, "fetch": cmd_fetch,
               "queue_add": cmd_queue_add, "queue_status": cmd_queue_status, "queue_run": cmd_queue_run,
               "websearch": cmd_websearch,
               "reload": cmd_reload, "state": cmd_state,
               "models": cmd_models, "models_download": cmd_models_download,
               "meta_fix": cmd_meta_fix, "classify": cmd_classify,
               "root": cmd_root,
               "library": cmd_library}.get(command)
    if handler is None:
        sys.stdout.write(json.dumps({"ok": False, "error": f"unknown command: {command}"}))
        return 1
    try:
        # 一次性调用（宿主在守护进程忙时绕开它，见 lib/index.js 的 runOnce）用 argv 传请求：
        # `kb_engine.py stats '{"kb_root":"…"}'`。宿主不必依赖 stdin 管道，就少一条
        # “管道未关闭/编码不对”的失败面。argv 给了 JSON 就不再读 stdin。
        root_action = None
        if command == "root" and len(sys.argv) > 2 and sys.argv[2] in ("show", "init", "ensure", "set"):
            root_action = sys.argv[2]
            argv_req = sys.argv[3] if len(sys.argv) > 3 else "{}"
        else:
            argv_req = sys.argv[2] if len(sys.argv) > 2 else ""
        if argv_req.strip().startswith("{"):
            req = json.loads(argv_req)
        else:
            raw = sys.stdin.buffer.read()
            req = json.loads(raw.decode("utf-8")) if raw.strip() else {}
        if root_action is not None and isinstance(req, dict):
            req.setdefault("action", root_action)
    except Exception as e:
        sys.stdout.write(json.dumps({"ok": False, "error": f"bad request JSON: {e}"}))
        return 1
    req = _expand_req_paths(req)
    if command != "root":
        _ensure_root_runtime()
    # `root` commands must not pre-seed HF_HUB_CACHE from the config they are
    # about to inspect or edit; they resolve paths without mutating env first.
    try:
        resp = _invoke_logged(command, req, handler)
        resp.setdefault("ok", True)
        resp["engine"] = VERSION
        sys.stdout.write(json.dumps(resp, ensure_ascii=True))
        return 0
    except Exception as e:
        sys.stdout.write(json.dumps(
            {"ok": False, "error": f"{type(e).__name__}: {e}"}, ensure_ascii=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
