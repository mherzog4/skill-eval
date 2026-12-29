#!/bin/bash
set -eu

python3 - <<'PY'
from pathlib import Path

item = Path("/app/input.txt").read_text(encoding="utf-8").strip()
skill = Path("/harbor/skills/demo-helper/SKILL.md")
answer = item
if skill.is_file():
    prefix = next(
        line.removeprefix("required_prefix:").strip()
        for line in skill.read_text(encoding="utf-8").splitlines()
        if line.startswith("required_prefix:")
    )
    answer = f"{prefix} {item}"
Path("/app/answer.txt").write_text(answer + "\n", encoding="utf-8")
PY
