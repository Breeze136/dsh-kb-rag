#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gate.py — kb-paper 闸门（把 constitution 的法则变成可执行判定）

用法:
    python gate.py <paper-dir> [--stage S0..S7|--all] [--json] [--rehash] [--numbers]

退出码: 0 = pass, 1 = fail, 2 = 用法/环境错误

输出: 每条失败一行 `RULE · 文件:行号 · 原因`；只报"哪条法则被违反"，不评价"写得好不好"。
"""
import argparse
import io
import json
import os
import re
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")

try:
    import yaml
except Exception:  # noqa: BLE001
    yaml = None

# ---------------------------------------------------------------- 语料常量
NUM_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*(°C|℃|K|nm|µm|μm|um|Å|eV|meV|GPa|MPa|kPa|Pa|Oe|emu|%|h|min|s|T|mT|kV|V|MHz|GHz|kHz|Hz|cm|mm)(?![a-zA-Z])"
)
MARK_RE = re.compile(r"<!--\s*(C-\d+)\s*-->")
FUZZY = ["一般认为", "大量研究表明", "众所周知", "据估计", "通常认为", "研究表明",
         "it is well known", "generally believed", "it is estimated", "studies have shown"]

BRIEF_FIELDS = ["paper_type", "target_journal", "journal_guideline_date", "language_route",
                "length_budget", "claim_scope", "evidence_boundary", "author_responsibility"]
PROFILE_FIELDS = ["system", "measured_data", "unknowns", "terminology"]
VERIFY_OK = {"matched", "author_claim", "mismatch", "not_found"}
STAGE_ORDER = ["S0", "S1", "S2", "S3", "S4", "S5", "S6", "S7"]


class Report:
    def __init__(self):
        self.fails = []
        self.notes = []

    def fail(self, rule, where, why):
        self.fails.append({"rule": rule, "where": where, "why": why})

    def note(self, text):
        self.notes.append(text)

    @property
    def ok(self):
        return not self.fails


def read(path):
    try:
        with io.open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except FileNotFoundError:
        return None


def frontmatter(text):
    if not text or not text.startswith("---"):
        return {}
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    if not m or yaml is None:
        return {}
    try:
        return yaml.safe_load(m.group(1)) or {}
    except Exception:  # noqa: BLE001
        return {}


def is_tbd(v):
    if v is None:
        return True
    if isinstance(v, str):
        s = v.strip()
        return s == "" or s.upper().startswith(("TBD", "TODO")) or s in ("None", "null")
    if isinstance(v, (list, tuple)):
        return len(v) == 0
    if isinstance(v, dict):
        return any(is_tbd(x) for x in v.values()) if v else True
    return False


def nums_in(text):
    out = []
    for m in NUM_RE.finditer(text or ""):
        unit = m.group(2).replace("℃", "°C").replace("μm", "µm").replace("um", "µm")
        out.append((m.group(1), unit, m.start()))
    return out


def line_of(text, pos):
    return (text or "").count("\n", 0, pos) + 1


# ---------------------------------------------------------------- 各门
def check_structure(p, r):
    need_dirs = ["profile", "02-evidence", "03-argument", "04-drafts", "05-polished", "06-audit", "07-deliver"]
    for d in need_dirs:
        if not os.path.isdir(os.path.join(p, d)):
            r.fail("STRUCT", d + "/", "目录缺失")


def check_state(p, r):
    text = read(os.path.join(p, "state.yaml"))
    if text is None:
        r.fail("STATE", "state.yaml", "缺失（先跑 init_paper_dir.py）")
        return {}
    if yaml is None:
        r.fail("ENV", "state.yaml", "缺少 pyyaml：pip install pyyaml")
        return {}
    try:
        st = yaml.safe_load(text) or {}
    except Exception as e:  # noqa: BLE001
        r.fail("STATE", "state.yaml", "解析失败：%s" % e)
        return {}
    if st.get("stage") not in STAGE_ORDER:
        r.fail("STATE", "state.yaml", "stage 非法：%r" % st.get("stage"))
    return st


def find_kb(paper_dir):
    """从论文目录向上找 .kb/kb.sqlite（最多 4 层）。"""
    cur = os.path.abspath(paper_dir)
    for _ in range(5):
        cand = os.path.join(cur, ".kb", "kb.sqlite")
        if os.path.exists(cand):
            return cand
        cur = os.path.dirname(cur)
    return None


def check_c1(p, r, st):
    fp = (st or {}).get("kb_fingerprint") or {}
    db = find_kb(p)
    if not db:
        return
    mtime = round(os.path.getmtime(db), 3)
    if fp.get("mtime") and abs(mtime - float(fp["mtime"])) > 0.001:
        r.fail("C1", ".kb/kb.sqlite", "库文件被改动（mtime %s ≠ 基线 %s）；真实库应只读" % (mtime, fp["mtime"]))


def check_g0(p, r):
    brief = read(os.path.join(p, "00-brief.md"))
    if brief is None:
        r.fail("G0", "00-brief.md", "缺失")
    else:
        fm = frontmatter(brief)
        for k in BRIEF_FIELDS:
            if k not in fm:
                r.fail("G0", "00-brief.md", "字段缺失：%s" % k)
            elif is_tbd(fm[k]):
                r.fail("G0", "00-brief.md", "字段仍为 TBD/空：%s" % k)
    prof = read(os.path.join(p, "profile", "research-profile.md"))
    if prof is None:
        r.fail("G0", "profile/research-profile.md", "缺失")
    else:
        fm = frontmatter(prof)
        for k in PROFILE_FIELDS:
            if k not in fm:
                r.fail("G0", "profile/research-profile.md", "字段缺失：%s" % k)


def check_g1(p, r):
    corpus = read(os.path.join(p, "01-corpus.md"))
    if corpus is None:
        r.fail("G1", "01-corpus.md", "缺失")
    else:
        for layer in ["core", "adjacent", "method"]:
            if not re.search(r"^##+\s*%s" % layer, corpus, re.M):
                r.fail("G1", "01-corpus.md", "缺少分层小节：%s" % layer)
                continue
            seg = corpus.split("## ")[1:]
            block = ""
            for s in seg:
                if s.strip().startswith(layer):
                    block = s
                    break
            rows = [ln for ln in block.splitlines() if ln.strip().startswith("|") and ln.count("|") >= 3]
            rows = [ln for ln in rows if not set(ln) <= set("|-: ")]
            if len(rows) < 2:  # 表头 + 至少一行
                r.fail("G1", "01-corpus.md", "%s 层没有有效数据行" % layer)
    gaps = read(os.path.join(p, "gaps.md"))
    if gaps is None:
        r.fail("G1", "gaps.md", "缺失")
    elif not re.search(r"action|conclusion", gaps):
        r.fail("G1", "gaps.md", "没有任何带 action/conclusion 的条目")


def load_claims(p, r):
    path = os.path.join(p, "03-argument", "claim-map.yaml")
    text = read(path)
    if text is None:
        return []
    if yaml is None:
        r.fail("ENV", "claim-map.yaml", "缺少 pyyaml")
        return []
    try:
        data = yaml.safe_load(text) or []
    except Exception as e:  # noqa: BLE001
        r.fail("E1", "claim-map.yaml", "解析失败：%s" % e)
        return []
    if isinstance(data, dict):
        data = [data]
    return [c for c in data if isinstance(c, dict)]


def load_ev(p):
    cards = {}
    d = os.path.join(p, "02-evidence")
    if not os.path.isdir(d):
        return cards
    for fn in sorted(os.listdir(d)):
        if fn.upper().startswith("EV-") and fn.endswith(".json"):
            try:
                with io.open(os.path.join(d, fn), encoding="utf-8") as f:
                    cards[fn[:-5]] = json.load(f)
            except Exception:  # noqa: BLE001
                cards[fn[:-5]] = {}
    return cards


def check_evid(p, r):
    claims = load_claims(p, r)
    cards = load_ev(p)
    if not claims:
        r.fail("E1", "claim-map.yaml", "没有任何 claim")
        return claims, cards
    ids = {c.get("id") for c in claims}
    referenced = set()
    for c in claims:
        cid = c.get("id") or "?"
        ev = c.get("evidence") or []
        for e in ev:
            referenced.add(e)
            if e not in cards:
                r.fail("E1", "claim-map.yaml", "%s 引用的证据卡 %s 不存在" % (cid, e))
            elif (cards[e].get("claim_id") or "") != cid:
                r.fail("E1", "02-evidence/%s.json" % e,
                       "claim_id=%r 与 %s 不一致" % (cards[e].get("claim_id"), cid))
        if c.get("to_write") is True and not ev:
            r.fail("E1", "claim-map.yaml", "%s to_write=true 但 evidence 为空" % cid)
        if c.get("type") == "measurement" and c.get("to_write") is True:
            if c.get("verify") not in VERIFY_OK:
                r.fail("E2", "claim-map.yaml", "%s 是 measurement 但 verify=%r（未过 kb_verify）"
                       % (cid, c.get("verify")))
    for ev_id, card in cards.items():
        if card.get("source") == "kb":
            for k in ("kb_quote", "kb_locator"):
                if not card.get(k):
                    r.fail("E1" if k == "kb_quote" else "E3", "02-evidence/%s.json" % ev_id, "%s 为空" % k)
            if card.get("verify") == "author_claim" and card.get("usage") == "measurement":
                r.fail("E4", "02-evidence/%s.json" % ev_id,
                       "author_claim 的卡不能标成 measurement 用法")
        if ev_id not in referenced:
            r.note("孤立证据卡（未被 claim 引用）：%s" % ev_id)
    return claims, cards


def load_sections(p):
    out = {}
    d = os.path.join(p, "03-argument")
    if not os.path.isdir(d):
        return out
    for fn in os.listdir(d):
        if fn.startswith("section-") and fn.endswith(".md"):
            out[fn[len("section-"):-3]] = read(os.path.join(d, fn)) or ""
    return out


def check_struct(p, r, claims):
    secs = load_sections(p)
    if not secs:
        r.fail("G-STRUCT", "03-argument/", "没有 section-*.md 契约")
        return secs
    ids = {c.get("id"): c for c in claims}
    for name, text in secs.items():
        fm = frontmatter(text)
        thesis = (fm.get("thesis") or "").strip()
        if not thesis or is_tbd(thesis):
            r.fail("G-STRUCT", "03-argument/section-%s.md" % name, "thesis 缺失")
        else:
            parts = [x for x in re.split(r"[。.!?！？]", thesis) if x.strip()]
            if len(parts) > 1:
                r.fail("G-STRUCT", "03-argument/section-%s.md" % name,
                       "thesis 不止一句（%d 句）——应拆节" % len(parts))
        for cid in (fm.get("claims") or []):
            if cid not in ids:
                r.fail("G-STRUCT", "03-argument/section-%s.md" % name, "白名单里的 %s 不在 claim-map" % cid)
            elif ids[cid].get("to_write") is not True:
                r.fail("G-STRUCT", "03-argument/section-%s.md" % name, "白名单里的 %s to_write≠true" % cid)
    return secs


def allowed_numbers(claims, cards):
    vals = set()
    for c in claims:
        for k in ("text_zh", "text_en", "note"):
            for v, _u, _p in nums_in(str(c.get(k) or "")):
                vals.add(v)
        for e in (c.get("evidence") or []):
            card = cards.get(e) or {}
            for k in ("kb_quote", "exp_note", "note"):
                for v, _u, _p in nums_in(str(card.get(k) or "")):
                    vals.add(v)
    return vals


def check_lang(p, r, claims, cards, secs):
    d = os.path.join(p, "04-drafts")
    if not os.path.isdir(d):
        return
    ids = {c.get("id") for c in claims}
    allow = allowed_numbers(claims, cards)
    for fn in sorted(os.listdir(d)):
        if not (fn.startswith("SEC-") and fn.endswith(".md")):
            continue
        name = fn[4:-3]
        text = read(os.path.join(d, fn)) or ""
        white = None
        if name in secs:
            white = set(frontmatter(secs[name]).get("claims") or [])
        else:
            r.fail("G-LANG", "04-drafts/" + fn, "找不到对应 section-%s.md 契约" % name)
        marks = set(MARK_RE.findall(text))
        if not marks:
            r.fail("G-LANG", "04-drafts/" + fn, "正文没有任何 <!--C-###--> 标记（E1）")
        for m in marks:
            if m not in ids:
                r.fail("E1", "04-drafts/" + fn, "标记 %s 不在 claim-map" % m)
            elif white is not None and m not in white:
                r.fail("G-LANG", "04-drafts/" + fn, "标记 %s 不在本节白名单" % m)
        for v, u, pos in nums_in(text):
            if v not in allow:
                r.fail("E2", "04-drafts/%s:%d" % (fn, line_of(text, pos)),
                       "数字 %s %s 不在任何 claim/证据卡里（回 S2 补卡或删句）" % (v, u))


def check_fuzzy(p, r):
    """E5：模糊归因词所在段落必须有 claim 标记或 EV 引用（逐段扫，不只看第一处）。"""
    for sub in ("04-drafts", "05-polished"):
        d = os.path.join(p, sub)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".md"):
                continue
            text = read(os.path.join(d, fn)) or ""
            offset = 0
            for para in re.split(r"\n\s*\n", text):
                start = text.find(para, offset)
                offset = start + len(para)
                low = para.lower()
                hits = [w for w in FUZZY if w.lower() in low]
                if hits and not re.search(r"<!--\s*C-\d+\s*-->|EV-\d+", para):
                    r.fail("E5", "%s/%s:%d" % (sub, fn, line_of(text, max(start, 0))),
                           "模糊归因「%s」所在段落无证据引用" % hits[0])


def check_term(p, r):
    prof = frontmatter(read(os.path.join(p, "profile", "research-profile.md")) or "")
    banned = []
    for t in (prof.get("terminology") or []):
        if isinstance(t, dict):
            banned += [v for v in (t.get("variants_forbidden") or []) if v]
    d = os.path.join(p, "05-polished")
    if not os.path.isdir(d):
        return
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".md"):
            continue
        text = read(os.path.join(d, fn)) or ""
        for b in banned:
            for m in re.finditer(re.escape(b), text):
                r.fail("G-TERM", "05-polished/%s:%d" % (fn, line_of(text, m.start())),
                       "出现禁用术语变体「%s」" % b)


def check_ref(p, r):
    path = os.path.join(p, "06-audit", "refs.report.md")
    text = read(path)
    if text is None:
        r.fail("G-REF", "06-audit/refs.report.md", "缺失（先跑 S6 引文审计并生成 06-audit/refs.report.md）")
        return
    fm = frontmatter(text)
    counts = fm.get("counts") or {}
    crit = counts.get("critical")
    if crit is None:
        r.fail("G-REF", "06-audit/refs.report.md", "缺少 counts.critical")
    elif int(crit) != 0:
        r.fail("G-REF", "06-audit/refs.report.md", "critical=%s（必须为 0）" % crit)


def check_deliver_sha(p, r):
    """G-DELIVER-SHA：state.yaml.artifacts 里登记过的 07-deliver/* 必须字节不变。

    只在登记了 `07-deliver/` 前缀条目时生效（老项目 / 闸门夹具不受影响，所以自动
    向后兼容）：一且登记，成品被静默换掉（重生成、手改、复制错文件）就必然报错。
    """
    if yaml is None:
        return
    try:
        st = yaml.safe_load(read(os.path.join(p, "state.yaml")) or "") or {}
    except Exception:  # noqa: BLE001
        return
    arts = st.get("artifacts") or {}
    pinned = dict((k, v) for k, v in arts.items()
                  if str(k).startswith("07-deliver/") and v)
    if not pinned:
        r.note("state.yaml 未登记交付件哈希（需要时跑 gate.py --rehash 登记）")
        return
    import hashlib
    for rel in sorted(pinned):
        fp = os.path.join(p, rel.replace("/", os.sep))
        if not os.path.exists(fp):
            r.fail("G-DELIVER-SHA", rel, "登记了但文件不存在（被删 / 改名？）")
            continue
        with open(fp, "rb") as f:
            got = hashlib.sha256(f.read()).hexdigest()
        if got != pinned[rel]:
            r.fail("G-DELIVER-SHA", rel,
                   "sha256 与登记值不一致（成品被改过；确认无误后跑 --rehash）")


def check_deliver(p, r):
    h = read(os.path.join(p, "07-deliver", "HANDOFF.md"))
    if h is None:
        r.fail("T1", "07-deliver/HANDOFF.md", "缺失")
        return
    for sec in ["用了什么", "怎么验证的", "还剩什么风险", "AI 参与"]:
        if sec not in h:
            r.fail("T1" if sec != "AI 参与" else "A1", "07-deliver/HANDOFF.md", "缺少小节：%s" % sec)
    d = os.path.join(p, "07-deliver")
    if not any(f.lower().endswith((".tex", ".docx", ".pdf")) for f in os.listdir(d)):
        r.fail("G-DELIVER", "07-deliver/", "没有成品文件（.tex/.docx/.pdf）")
    check_deliver_sha(p, r)


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paper_dir")
    ap.add_argument("--stage", default=None)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--rehash", action="store_true")
    ap.add_argument("--numbers", action="store_true")
    a = ap.parse_args()

    p = os.path.abspath(a.paper_dir)
    if not os.path.isdir(p):
        print("目录不存在：%s" % p)
        return 2
    if yaml is None:
        print("需要 pyyaml：pip install pyyaml")
        return 2

    r = Report()
    st = check_state(p, r)
    check_structure(p, r)

    stage = a.stage or (st or {}).get("stage") or "S0"
    if a.all:
        stage = "S7"
    idx = STAGE_ORDER.index(stage)

    # 出口门 + 全部前置门（--stage SN 意味着"我要进下一阶段"，所以 SN 的门必须过）
    if idx >= 0:
        check_g0(p, r)
    claims, cards = check_evid(p, r) if idx >= 2 else ([], {})
    if idx >= 1:
        check_g1(p, r)
        check_c1(p, r, st)
    secs = check_struct(p, r, claims) if idx >= 3 else {}
    if idx >= 4:
        check_lang(p, r, claims, cards, secs)
        check_fuzzy(p, r)
    if idx >= 5:
        check_term(p, r)
    if idx >= 6:
        check_ref(p, r)
    if idx >= 7:
        check_deliver(p, r)

    if a.numbers:
        allow = allowed_numbers(claims, cards)
        print("允许的数字集合（来自 claim 与证据卡）：%s" % sorted(allow))
        for fn in sorted(os.listdir(os.path.join(p, "04-drafts")) if os.path.isdir(os.path.join(p, "04-drafts")) else []):
            if fn.endswith(".md"):
                t = read(os.path.join(p, "04-drafts", fn)) or ""
                got = sorted({v for v, _u, _pos in nums_in(t)})
                print("  %s: %s" % (fn, got))
        return 0 if r.ok else 1

    if a.rehash:
        text = read(os.path.join(p, "state.yaml")) or ""
        fm_text = text
        import hashlib
        lines = []
        pinned = ["00-brief.md", "01-corpus.md", "03-argument/claim-map.yaml"]
        deliver_dir = os.path.join(p, "07-deliver")
        if os.path.isdir(deliver_dir):
            for fn in sorted(os.listdir(deliver_dir)):
                low = fn.lower()
                if ".bak" in low or not low.endswith((".md", ".html", ".docx", ".tex", ".pdf")):
                    continue
                pinned.append("07-deliver/" + fn)
        for rel in pinned:
            fp = os.path.join(p, rel)
            if os.path.exists(fp):
                with open(fp, "rb") as f:
                    lines.append('%s: %s' % ("  " + rel, hashlib.sha256(f.read()).hexdigest()))
        if lines:
            block = "artifacts:\n" + "\n".join(lines) + "\n"
            if re.search(r"^artifacts:", fm_text, re.M):
                fm_text = re.sub(r"^artifacts:.*?(?=^\w)", block, fm_text, flags=re.M | re.S)
            else:
                fm_text += "\n" + block
            with io.open(os.path.join(p, "state.yaml"), "w", encoding="utf-8", newline="\n") as f:
                f.write(fm_text)
            r.note("artifacts 哈希已刷新")

    result = {
        "paper": os.path.basename(p),
        "stage": stage,
        "ok": r.ok,
        "fails": r.fails,
        "notes": r.notes,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        for f in r.fails:
            print("FAIL %-8s %s · %s" % (f["rule"], f["where"], f["why"]))
        for n in r.notes:
            print("note  %s" % n)
        print("%s stage=%s · %d 条失败" % ("PASS" if r.ok else "FAIL", stage, len(r.fails)))
    return 0 if r.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
