#!/usr/bin/env python3
"""Read-only consistency check for THIRD_PARTY_NOTICES.md against the lock files.

Verifies that every pinned wheel in scripts/lib/requirements-win-py312.lock and
both models/revisions in scripts/lib/models.lock.json have a row in the notice,
that the notice's direct requirements are mentioned, and that the appendix has
no stale rows. Never writes files and never uses the network.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTICE = ROOT / "THIRD_PARTY_NOTICES.md"
WHEELS_LOCK = ROOT / "scripts" / "lib" / "requirements-win-py312.lock"
MODELS_LOCK = ROOT / "scripts" / "lib" / "models.lock.json"
REQUIREMENTS = ["requirements.txt", "requirements-paper.txt"]
APPENDIX_HEADING = "## 7. 全量附录"
ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|\s*\[([^\]]+)\]\([^)]*\)\s*\|\s*([^|]+?)\s*\|")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def main() -> int:
    errors: list[str] = []
    if not NOTICE.is_file():
        print("FAIL: missing THIRD_PARTY_NOTICES.md", file=sys.stderr)
        return 1
    text = NOTICE.read_text(encoding="utf-8")

    wheels: list[tuple[str, str]] = []
    for line in WHEELS_LOCK.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        requirement, digest = line.split(" --hash=sha256:")
        name, version = requirement.split("==")
        if len(digest) != 64:
            errors.append(f"bad wheel hash for {requirement}")
        wheels.append((name, version))
    models = json.loads(MODELS_LOCK.read_text(encoding="utf-8"))

    if APPENDIX_HEADING not in text:
        errors.append(f"missing appendix heading {APPENDIX_HEADING!r}")
        appendix = ""
    else:
        appendix = text.split(APPENDIX_HEADING, 1)[1]

    rows: list[tuple[int, str, str]] = []
    for line in appendix.splitlines():
        match = ROW_RE.match(line)
        if match:
            rows.append((int(match.group(1)), match.group(2), match.group(3).strip()))

    if len(rows) != len(wheels):
        errors.append(f"appendix has {len(rows)} rows; lock has {len(wheels)} wheels")
    expected = [(name, version) for name, version in wheels]
    found = [(name, version) for _, name, version in rows]
    for name, version in expected:
        if (name, version) not in found:
            errors.append(f"missing or mismatched appendix row: {name}=={version}")
    known = {normalize(name) for name, _ in expected}
    for _, name, version in rows:
        if normalize(name) not in known:
            errors.append(f"stale appendix row: {name}=={version}")
    numbers = [index for index, _, _ in rows]
    if numbers != list(range(1, len(rows) + 1)):
        errors.append("appendix row numbers are not consecutive from 1")

    for role, model in models.items():
        name, revision = model.get("name", ""), model.get("revision", "")
        if name not in text:
            errors.append(f"model {name!r} ({role}) not mentioned in notice")
        if revision not in text:
            errors.append(f"model revision for {name!r} not mentioned in notice")

    for req_file in REQUIREMENTS:
        for line in (ROOT / req_file).read_text(encoding="utf-8").splitlines():
            req = line.split("#", 1)[0].strip()
            if not req:
                continue
            name = re.split(r"[<>=!~ \[]", req, 1)[0]
            if not re.search(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_.-])", text, re.I):
                errors.append(f"direct requirement {name!r} from {req_file} not mentioned")

    if errors:
        for error in errors:
            print("FAIL:", error, file=sys.stderr)
        return 1
    print(f"OK: {len(rows)} locked wheels and {len(models)} models covered; direct requirements mentioned")
    return 0


if __name__ == "__main__":
    sys.exit(main())
