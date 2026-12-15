# kb-paper: evidence-driven manuscript pipeline

kb-paper is the writing layer that ships with kb-rag. It takes a manuscript from intake to a
submittable Word / LaTeX deliverable while keeping every sentence traceable to a source sentence,
a PDF page and a DOI.

It does not produce literature and it does not replace writing skill: **kb-rag supplies the
evidence, the research profile supplies the constraints, kb-paper supplies the process and the
gates.**

---

## Why it exists

Retrieval returns a `quote`. Writing needs the layer in between: *may this sentence enter the
manuscript, and who is accountable for it?* kb-paper makes that layer explicit:

```
kb query → evidence card (quote + locator + verify verdict) → claim map
        → argument structure → section drafts → polish → audit → deliverable + HANDOFF
```

Each stage produces exactly one kind of file; each stage exit is checked by a script (`gate.py`),
not by the model's confidence. A failed gate blocks the next stage.

---

## Stages and gates

| Stage | Produces | Exit gate |
|---|---|---|
| S0 intake | `00-brief.md`, `profile/research-profile.md` | G0 |
| S1 corpus | `01-corpus.md`, `gaps.md` | G1 |
| S2 evidence | `02-evidence/EV-*.json`, `claim-map.yaml` | G-EVID |
| S3 argument | `outline.md`, `section-*.md` | G-STRUCT |
| S4 draft | `04-drafts/SEC-*.md` | G-LANG |
| S5 polish | `05-polished/SEC-*.md` | G-TERM |
| S6 audit | `06-audit/*.report.md` | G-REF |
| S7 deliver | `07-deliver/*`, `HANDOFF.md` | G-DELIVER |

The rules behind the gates are numbered (`E1` no claim without a card, `E2` value + unit + condition
and a `kb_verify` verdict, `E4` no upgrading an author's inference to a measurement, `E5` say
"not in the library" instead of guessing, `C1` the real library is read-only, `T1` a reproducibility
handoff). See [constitution.md](skills/kb-paper/core/constitution.md).

---

## Install

kb-paper is installed with kb-rag into `<DSH_HOME>/skills/kb-paper/`. It needs:

- Python 3.10+ (the kb-rag installer's private venv is fine);
- `PyYAML` for the gates;
- `python-docx` only for Word delivery.

```bash
npx dsh-kb-rag install --agent codex --with-paper
# or: install.cmd -WithPaper / scripts/install.sh --with-paper
```

Missing `PyYAML` makes `gate.py` exit 2 with an install hint; retrieval and Q&A are unaffected.

---

## Quick start

In the directory that will hold the paper project:

```bash
# 1) scaffold: 8 stage directories, templates, state.yaml
python <skill-dir>/scripts/init_paper_dir.py graphene-cvd --root .

# 2) fill <paper-id>/00-brief.md and profile/research-profile.md
#    target journal, paper type, language, length budget, claim_scope, evidence boundary

# 3) pass S0
python <skill-dir>/scripts/gate.py graphene-cvd --stage S0

# 4) advance stage by stage; read state.yaml first, then load only the current stage file
python <skill-dir>/scripts/gate.py graphene-cvd --stage S2
python <skill-dir>/scripts/gate.py graphene-cvd --all
```

`<skill-dir>` is the skill's base directory, reported when the skill is loaded.

---

## What a project looks like

```
<paper-id>/
├── state.yaml
├── profile/research-profile.md
├── 00-brief.md
├── 01-corpus.md / gaps.md
├── 02-evidence/EV-*.json / index.yaml
├── 03-argument/outline.md / claim-map.yaml / section-*.md
├── 04-drafts/SEC-*.md
├── 05-polished/SEC-*.md
├── 06-audit/*.report.md
├── 07-deliver/manuscript.* / figures/ / HANDOFF.md
└── refs/                 # external PDFs, pending consent before ingest
```

---

## Optional writing skills

S4 drafting, S5 polishing and S6 audit can hand off to external writing skills (for example the
`nature-*` family or `research-paper-writing`) when they are installed. **They are not required**:
each stage file includes an internal checklist, and the gates do not depend on them. The handoff
contract is in [writing-skills.md](skills/kb-paper/adapters/writing-skills.md).

---

## Limits

- PDFs without a text layer need OCR before ingestion.
- An evidence card's `kb_quote` must come from `kb_rag`; the library is never rewritten by the
  pipeline (C1).
- Journal routes are checklists, not hard-coded limits: record the current author-guideline date in
  `00-brief.md` (C2).
- The skill is installed as a DSH session skill; its scripts are plain Python and can be run
  manually from any host.

---

## Files

- [SKILL.md](skills/kb-paper/SKILL.md) — router: when to use, first action, stage table, hard rules
- [README.md](skills/kb-paper/README.md) — user guide
- [core/](skills/kb-paper/core/) — constitution, artifact contract, state machine
- [stages/](skills/kb-paper/stages/) — S0–S7, one file per stage
- [scripts/](skills/kb-paper/scripts/) — `init_paper_dir.py`, `gate.py`
- [evals/gate_selftest.py](skills/kb-paper/evals/gate_selftest.py) — red-team self-test (11/11)
