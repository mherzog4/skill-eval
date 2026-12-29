#!/bin/bash
set -eu

python3 - <<'PY'
import json
from pathlib import Path

try:
    answer = Path("/app/answer.txt").read_bytes()
except FileNotFoundError:
    answer = b""
reward = int(answer == b"DEMO: widget\n")
logs = Path("/logs/verifier")
logs.mkdir(parents=True, exist_ok=True)
(logs / "reward.json").write_text(json.dumps({"reward": reward}) + "\n", encoding="utf-8")
PY
