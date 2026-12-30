"""Data boundaries, deterministic checks, and local run storage."""

import hashlib
import json
import math
import os
import re
import sqlite3
import tempfile
from collections import Counter
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path

MAX_FILE = 16 * 1024 * 1024
MAX_TEXT = 256 * 1024
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
STATUSES = ("pass", "fail", "error", "unchecked")


class Invalid(ValueError):
    pass


class Conflict(Invalid):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value), "Use an ID with 1–80 letters, digits, underscores, or hyphens.")
    return value


def text(value, name, limit=MAX_TEXT):
    require(isinstance(value, str), f"Invalid {name}.")
    try:
        require(len(value.encode("utf-8")) <= limit, f"Oversized {name}.")
    except UnicodeError as exc:
        raise Invalid(f"Invalid Unicode in {name}.") from exc
    return value


def shape(value, required, optional=()):
    require(isinstance(value, dict), "Expected a JSON object.")
    require(set(required) <= value.keys(), f"Missing fields: {', '.join(sorted(set(required) - value.keys()))}.")
    require(value.keys() <= set(required) | set(optional), "Unknown fields in JSON object.")


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def artifact_json(value):
    raw = (json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode()
    require(len(raw) <= MAX_FILE, "JSON artifact exceeds 16 MiB. Use fewer cases.")
    return raw


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def now():
    return datetime.now(UTC).isoformat()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON object key.")
        result[key] = value
    return result


def parse_json(raw):
    try:
        value = json.loads(raw, object_pairs_hook=_pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(Invalid("Non-finite JSON number.")))
        # Also rejects numbers such as 1e999, which the JSON parser turns into infinity.
        canonical(value)
        return value
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise Invalid("Invalid JSON. Use finite numbers and unique object keys.") from exc


def read_json(path):
    try:
        require(Path(path).is_file(), "Expected a regular JSON file.")
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_FILE + 1)
        require(len(raw) <= MAX_FILE, "JSON file exceeds 16 MiB.")
        return parse_json(raw)
    except OSError as exc:
        raise Invalid(f"Cannot read {Path(path).name}.") from exc


def metadata(value):
    require(isinstance(value, dict), "Metadata must be a JSON object.")
    require(len(canonical(value)) <= 32768, "Metadata exceeds 32 KiB.")
    return value


def validate_skill(skill):
    shape(skill, ("text", "sha256", "files_sha256", "snapshot_sha256", "version"))
    text(skill["text"], "skill text", 2 * 1024 * 1024)
    if skill["version"] is not None:
        text(skill["version"], "skill version", 200)
    require(skill["sha256"] == hashlib.sha256(skill["text"].encode()).hexdigest(), "Skill text hash mismatch.")
    manifest = skill["files_sha256"]
    require(isinstance(manifest, dict) and 0 < len(manifest) <= 256, "Invalid skill manifest.")
    for name, digest in manifest.items():
        require(isinstance(name, str) and not name.startswith("/") and all(part not in ("", ".", "..") for part in name.split("/")), "Invalid skill manifest path.")
        require(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest), "Invalid skill file hash.")
    require(manifest.get("SKILL.md") == skill["sha256"] and fingerprint(manifest) == skill["snapshot_sha256"], "Skill manifest hash mismatch.")


def validate_provenance(run):
    text(run["created_at"], "run time", 100)
    try:
        require(datetime.fromisoformat(run["created_at"]).tzinfo is not None, "Run time needs a timezone.")
    except ValueError as exc:
        raise Invalid("Invalid run time.") from exc
    metadata(run["metadata"])
    runner = run["runner"]
    require(isinstance(runner, dict), "Invalid runner metadata.")
    if run["skill"] is None:
        require(runner.get("kind") == "harbor" and runner.get("condition") == "baseline", "Only a Harbor baseline can omit the skill.")
    else:
        validate_skill(run["skill"])
    if runner.get("kind") == "import":
        shape(runner, ("kind",))
    elif runner.get("kind") == "command":
        shape(runner, ("kind", "executable", "argv_sha256", "timeout_seconds", "output_limit_bytes"))
        text(runner["executable"], "executable name", 1000)
        require("/" not in runner["executable"] and "\\" not in runner["executable"], "Store only the executable basename.")
        require(isinstance(runner["argv_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", runner["argv_sha256"]), "Invalid argv hash.")
        timeout = runner["timeout_seconds"]
        require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 300, "Invalid stored timeout.")
        require(type(runner["output_limit_bytes"]) is int and runner["output_limit_bytes"] == 256 * 1024, "Invalid stored output limit.")
    elif runner.get("kind") == "harbor":
        shape(runner, ("kind", "version", "experiment_id", "condition", "agent", "model"), ("pi_sdk",))
        if "pi_sdk" in runner:
            shape(runner["pi_sdk"], ("version", "thinking", "auth", "timeout_seconds"))
            require(runner["agent"] == "pi" and runner["pi_sdk"] == {
                "version": "1.7.0", "thinking": "low", "auth": "scoped-oauth", "timeout_seconds": 90}, "Invalid scoped Pi runner metadata.")
        identifier(runner["experiment_id"])
        identifier(runner["condition"])
        identifier(runner["agent"])
        text(runner["version"], "Harbor version", 50)
        if runner["model"] is not None:
            text(runner["model"], "model version", 200)
        require((runner["condition"] == "baseline") == (run["skill"] is None), "Harbor condition and skill do not match.")
    else:
        raise Invalid("Unknown runner kind.")


def versioned(value, required, optional=()):
    shape(value, ["schema_version", *required], optional)
    require(type(value["schema_version"]) is int and value["schema_version"] == 1, "Expected schema_version 1.")


def validate_check(check):
    require(isinstance(check, dict), "Each check must be an object.")
    identifier(check.get("id"))
    kind = check.get("kind")
    if kind in ("contains", "not_contains"):
        shape(check, ("id", "kind", "text"))
        text(check["text"], "check text")
        require(bool(check["text"]), "Check text cannot be empty.")
    elif kind == "json_equals":
        shape(check, ("id", "kind", "path", "value"))
        require(isinstance(check["path"], list) and len(check["path"]) <= 32, "Invalid JSON path.")
        for part in check["path"]:
            require(isinstance(part, str) or (type(part) is int and part >= 0), "Use string keys or nonnegative array indices.")
    elif kind == "harbor_reward":
        shape(check, ("id", "kind", "reward"))
        require(bool(text(check["reward"], "reward key", 200)), "Reward key cannot be empty.")
    elif kind == "tool_called":
        shape(check, ("id", "kind", "tool"), ("arguments",))
        text(check["tool"], "tool name", 200)
        require(bool(check["tool"]), "Tool name cannot be empty.")
        if "arguments" in check:
            require(isinstance(check["arguments"], dict), "Tool arguments must be an object.")
    else:
        raise Invalid("Unknown check kind.")
    return check


def dataset(value):
    versioned(value, ("sampling", "cases"))
    require(value["sampling"] in ("synthetic", "representative", "failure_selected", "other"), "Invalid sampling value.")
    require(isinstance(value["cases"], list) and 0 < len(value["cases"]) <= 1000, "Supply 1–1000 cases.")
    seen = set()
    cases = []
    for item in value["cases"]:
        shape(item, ("id", "input", "source"), ("metadata", "checks"))
        case_id = identifier(item["id"])
        require(case_id not in seen, "Duplicate case ID.")
        seen.add(case_id)
        require(item["source"] in ("real", "synthetic"), "Case source must be real or synthetic.")
        require(value["sampling"] != "synthetic" or item["source"] == "synthetic", "Synthetic datasets cannot contain real cases.")
        checks = item.get("checks", [])
        require(isinstance(checks, list) and len(checks) <= 100, "Supply at most 100 checks per case.")
        check_ids = set()
        for check in checks:
            validate_check(check)
            require(check["id"] not in check_ids, "Duplicate check ID in a case.")
            check_ids.add(check["id"])
        require(len(canonical(item["input"])) <= MAX_TEXT, "Case input exceeds 256 KiB.")
        cases.append({**item, "metadata": metadata(item.get("metadata", {})), "checks": checks})
    return {**value, "cases": cases}


def result(value):
    shape(value, ("case_id", "status"), ("output", "steps", "metadata", "error"))
    identifier(value["case_id"])
    require(value["status"] in ("ok", "error"), "Result status must be ok or error.")
    if value["status"] == "ok":
        require("output" in value and "error" not in value, "Successful results need output and no error.")
    else:
        require("error" in value and bool(text(value["error"], "runner error")), "Error results need an error message.")
    output = text(value.get("output", ""), "output")
    steps = value.get("steps", [])
    require(isinstance(steps, list) and len(steps) <= 500, "Supply at most 500 visible steps.")
    for step in steps:
        require(isinstance(step, dict), "Invalid visible step.")
        if step.get("kind") == "assistant":
            shape(step, ("kind", "content"))
            text(step["content"], "assistant content")
        elif step.get("kind") == "tool":
            shape(step, ("kind", "tool", "arguments", "result"), ("error",))
            text(step["tool"], "tool name", 200)
            require(isinstance(step["arguments"], dict), "Tool arguments must be an object.")
            if "error" in step:
                text(step["error"], "tool error")
        else:
            raise Invalid("Only visible assistant and tool steps are supported.")
    require(len(canonical(steps)) <= MAX_TEXT, "Visible steps exceed 256 KiB.")
    return {**value, "output": output, "steps": steps, "metadata": metadata(value.get("metadata", {}))}


def imported(value, cases):
    versioned(value, ("results",), ("metadata",))
    require(isinstance(value["results"], list), "Results must be a list.")
    expected = {case["id"] for case in cases}
    rows = {}
    for item in value["results"]:
        row = result(item)
        require(row["case_id"] in expected, "Result has an unknown case ID.")
        require(row["case_id"] not in rows, "Duplicate result case ID.")
        rows[row["case_id"]] = row
    return rows, metadata(value.get("metadata", {}))


def skill_snapshot(path, version=None):
    path = Path(path)
    require(not path.is_symlink(), "Skill symlinks are not supported.")
    folder = path if path.is_dir() else path.parent
    main = folder / "SKILL.md" if path.is_dir() else path
    require(main.name == "SKILL.md" and main.is_file() and not main.is_symlink(), "Supply a skill folder or SKILL.md.")
    files = sorted(islice(folder.rglob("*"), 257)) if path.is_dir() else [main]
    require(len(files) <= 256, "Skill folder exceeds 256 entries. Supply a smaller folder.")
    manifest = {}
    total = 0
    raw_main = None
    for file in files:
        require(not file.is_symlink(), "Skill symlinks are not supported.")
        if file.is_dir():
            continue
        require(file.is_file(), "Only regular skill files are supported.")
        with file.open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        total += len(raw)
        require(total <= 2 * 1024 * 1024, "Skill snapshot exceeds 2 MiB.")
        manifest[file.relative_to(folder).as_posix()] = hashlib.sha256(raw).hexdigest()
        if file == main:
            raw_main = raw
    if raw_main is None:
        raise Invalid("SKILL.md is missing from the snapshot.")
    try:
        content = raw_main.decode("utf-8")
    except UnicodeError as exc:
        raise Invalid("SKILL.md must contain UTF-8 text.") from exc
    if version is not None:
        text(version, "skill version", 200)
    return {"text": content, "sha256": hashlib.sha256(raw_main).hexdigest(),
            "files_sha256": manifest, "snapshot_sha256": fingerprint(manifest), "version": version}


def evaluate(case, row):
    checks = []
    for check in case["checks"]:
        status, detail = "error", "Runner did not complete."
        if row["status"] == "ok":
            try:
                kind = check["kind"]
                if kind == "contains":
                    passed = check["text"] in row["output"]
                elif kind == "not_contains":
                    passed = check["text"] not in row["output"]
                elif kind == "json_equals":
                    try:
                        target = parse_json(row["output"])
                    except Invalid:
                        raise LookupError("Output is not valid JSON.") from None
                    for part in check["path"]:
                        if isinstance(target, dict) and isinstance(part, str):  # noqa: SIM114 - Narrow both types.
                            target = target[part]
                        elif isinstance(target, list) and type(part) is int:
                            target = target[part]
                        else:
                            raise LookupError("JSON path does not match the output.")
                    passed = canonical(target) == canonical(check["value"])
                elif kind == "harbor_reward":
                    harbor = row.get("metadata", {}).get("harbor")
                    require(isinstance(harbor, dict) and isinstance(harbor.get("rewards"), dict), "Missing Harbor rewards.")
                    reward = harbor["rewards"].get(check["reward"])
                    require(type(reward) in (int, float) and math.isfinite(reward) and reward in (0, 1), "Harbor criterion must return binary 0 or 1.")
                    passed = reward == 1
                elif kind == "tool_called":
                    passed = any(step["kind"] == "tool" and step["tool"] == check["tool"]
                                 and "error" not in step and ("arguments" not in check or
                                 canonical(step["arguments"]) == canonical(check["arguments"])) for step in row["steps"])
                else:
                    raise Invalid("Unknown check kind.")
                status, detail = ("pass" if passed else "fail"), "Criterion met." if passed else "Criterion not met."
            except (LookupError, IndexError):
                status, detail = "fail", "Output does not meet the JSON criterion."
            except (Invalid, TypeError, ValueError, RecursionError):
                status, detail = "error", "Evaluator could not complete."
        checks.append({"id": check["id"], "status": status, "detail": detail})
    statuses = {check["status"] for check in checks}
    status = ("error" if row["status"] == "error" or "error" in statuses else
              "fail" if "fail" in statuses else "pass" if checks else "unchecked")
    return {"status": status, "checks": checks}


def save_new_json(target, value):
    """Write an owner-only JSON artifact without replacing an existing name."""
    raw = artifact_json(value)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target)
    finally:
        os.unlink(temporary)


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.runs = self.root / "runs"
        require(not self.runs.is_symlink(), "The runs directory cannot be a symlink.")
        self.runs.mkdir(exist_ok=True, mode=0o700)

    def reserve(self, run_id):
        path = self.runs / identifier(run_id)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise Invalid("Run ID already exists. Choose a new ID.") from exc
        return path

    def save(self, run):
        path = self.runs / identifier(run["run_id"])
        require(path.is_dir() and not path.is_symlink(), "Run directory is not available.")
        target = path / "run.json"
        require(not target.exists() and not target.is_symlink(), "Run artifact already exists.")
        save_new_json(target, run)

    def load(self, run_id):
        path = self.runs / identifier(run_id)
        require(not path.is_symlink() and not (path / "run.json").is_symlink(), "Run symlinks are not supported.")
        run = read_json(path / "run.json")
        versioned(run, ("run_id", "created_at", "skill", "dataset", "dataset_sha256", "metadata", "runner", "records"))
        require(run["run_id"] == run_id, "Run ID does not match its directory.")
        validate_provenance(run)
        data = dataset(run["dataset"])
        require(fingerprint(data) == run["dataset_sha256"], "Dataset fingerprint mismatch.")
        require(isinstance(run["records"], list) and len(run["records"]) == len(data["cases"]), "Run record count mismatch.")
        for case, record in zip(data["cases"], run["records"], strict=True):
            shape(record, ("case_id", "case_sha256", "result", "evaluation"))
            require(record["case_id"] == case["id"] and record["case_sha256"] == fingerprint(case), "Case fingerprint mismatch.")
            row = result(record["result"])
            require(row["case_id"] == case["id"], "Result ID mismatch.")
            require(record["evaluation"] == evaluate(case, row), "Stored evaluation does not match its checks.")
        return run

    @contextmanager
    def _db(self):
        path = self.root / "reviews.sqlite3"
        require(not any(Path(str(path) + suffix).is_symlink() for suffix in ("", "-wal", "-shm", "-journal")), "Review database cannot be a symlink.")
        if not path.exists():
            with suppress(FileExistsError):
                path.touch(mode=0o600, exist_ok=False)
        db = sqlite3.connect(path, timeout=5)
        try:
            with db:
                db.execute("CREATE TABLE IF NOT EXISTS labels (run_id TEXT, case_id TEXT, artifact TEXT, revision INTEGER, payload TEXT, PRIMARY KEY (run_id, case_id))")
                yield db
        finally:
            db.close()

    def labels(self, run):
        with self._db() as db:
            rows = db.execute("SELECT case_id, artifact, revision, payload FROM labels WHERE run_id = ?", (run["run_id"],)).fetchall()
        labels = {}
        digest = fingerprint(run)
        for case_id, artifact, revision, payload in rows:
            require(artifact == digest, "Run changed after review. Refuse to reuse old labels.")
            labels[case_id] = {**parse_json(payload), "revision": revision}
        return labels

    def label(self, run, case_id, payload):
        require(case_id in {case["id"] for case in run["dataset"]["cases"]}, "Unknown case ID.")
        shape(payload, ("verdict", "note", "categories", "revision"))
        require(payload["verdict"] in ("pass", "fail", None), "Use pass, fail, or null for an unreviewed case.")
        text(payload["note"], "review note", 8000)
        require(isinstance(payload["categories"], list) and len(payload["categories"]) <= 30, "Use at most 30 failure categories.")
        require(all(isinstance(tag, str) and tag.strip() and len(tag) <= 100 for tag in payload["categories"]), "Invalid failure category.")
        require(len(set(payload["categories"])) == len(payload["categories"]), "Duplicate failure category.")
        require(not payload["categories"] or payload["verdict"] == "fail", "Only failed cases can have failure categories.")
        require(type(payload["revision"]) is int and payload["revision"] >= 0, "Invalid label revision.")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT artifact, revision FROM labels WHERE run_id=? AND case_id=?", (run["run_id"], case_id)).fetchone()
            digest = fingerprint(run)
            if old and old[0] != digest:
                raise Conflict("Run changed after review.")
            revision = old[1] if old else 0
            if revision != payload["revision"]:
                raise Conflict("Another review changed this label. Reload before you save.")
            saved = {"verdict": payload["verdict"], "note": payload["note"],
                     "categories": payload["categories"], "updated_at": now()}
            db.execute("INSERT INTO labels VALUES (?, ?, ?, ?, ?) ON CONFLICT(run_id,case_id) DO UPDATE SET revision=excluded.revision,payload=excluded.payload",
                       (run["run_id"], case_id, digest, revision + 1, canonical(saved)))
        return {**saved, "revision": revision + 1}


def build_run(run_id, skill, data, rows, runner, meta):
    records = []
    for case in data["cases"]:
        row = rows.get(case["id"], {"case_id": case["id"], "status": "error", "error": "No result was supplied.", "output": "", "steps": [], "metadata": {}})
        records.append({"case_id": case["id"], "case_sha256": fingerprint(case), "result": row, "evaluation": evaluate(case, row)})
    return {"schema_version": 1, "run_id": run_id, "created_at": now(), "skill": skill,
            "dataset": data, "dataset_sha256": fingerprint(data), "runner": runner, "metadata": metadata(meta), "records": records}


def counts(values, names=STATUSES):
    tally = Counter(values)
    return {name: tally[name] for name in names}


def summarize(run, labels):
    from .diagnostics import for_record
    records = run["records"]
    total = len(records)
    human = counts((labels.get(r["case_id"], {}).get("verdict") or "unreviewed" for r in records), ("pass", "fail", "unreviewed"))
    categories = Counter(tag for label in labels.values() if label["verdict"] == "fail" for tag in label["categories"])
    checks = {}
    slices = {}
    for case, record in zip(run["dataset"]["cases"], records, strict=True):
        for check in record["evaluation"]["checks"]:
            bucket = checks.setdefault(check["id"], [])
            bucket.append(check["status"])
        for key, value in {"source": case["source"], **{"metadata." + k: v for k, v in case["metadata"].items()}}.items():
            slice_key = (key, canonical(value))
            slices.setdefault(slice_key, []).append(record)
    return {"run_id": run["run_id"], "total_cases": total,
            "diagnostics": [{"case_id": record["case_id"], "diagnostic": for_record(record)} for record in records],
            "automated": counts(r["evaluation"]["status"] for r in records), "human": human,
            "reviewed_denominator": human["pass"] + human["fail"],
            "failure_categories": {tag: {"count": n, "human_fail_denominator": human["fail"]} for tag, n in sorted(categories.items())},
            "criteria": {key: {"denominator": len(values), **counts(values)} for key, values in sorted(checks.items())},
            "slices": [{"field": key, "value": parse_json(value), "denominator": len(rows),
                        "automated": counts(r["evaluation"]["status"] for r in rows),
                        "human": counts((labels.get(r["case_id"], {}).get("verdict") or "unreviewed" for r in rows), ("pass", "fail", "unreviewed"))}
                       for (key, value), rows in sorted(slices.items())],
            "sampling": run["dataset"]["sampling"],
            "warning": "These counts describe this dataset, not a production success estimate. Categories can overlap. Automated passes cover only the listed criteria."}


def compare(before, after):
    left = {r["case_id"]: r for r in before["records"]}
    right = {r["case_id"]: r for r in after["records"]}
    shared = left.keys() & right.keys()
    changed = sorted(key for key in shared if left[key]["case_sha256"] != right[key]["case_sha256"])
    matched = sorted(shared - set(changed))
    regressions, improvements, transitions, criteria = [], [], [], []
    for key in matched:
        old, new = left[key]["evaluation"], right[key]["evaluation"]
        transitions.append({"case_id": key, "before": old["status"], "after": new["status"]})
        if old["status"] == "pass" and new["status"] in ("fail", "error"):
            regressions.append(key)
        if old["status"] in ("fail", "error") and new["status"] == "pass":
            improvements.append(key)
        for a, b in zip(old["checks"], new["checks"], strict=True):
            if a["status"] != b["status"]:
                criteria.append({"case_id": key, "check_id": a["id"], "before": a["status"], "after": b["status"]})
    return {"before": before["run_id"], "after": after["run_id"], "matched_denominator": len(matched),
            "regressions": regressions, "improvements": improvements, "transitions": transitions,
            "criterion_changes": criteria, "changed_cases_excluded": changed,
            "only_before": sorted(left.keys() - right.keys()), "only_after": sorted(right.keys() - left.keys()),
            "dataset_changed": before["dataset_sha256"] != after["dataset_sha256"],
            "warning": "Only identical case fingerprints are compared. Changed inputs, checks, source, or metadata exclude a case. Review unmatched cases before you accept a comparison."}


def calibrate(humans, predictions, split):
    versioned(humans, ("criterion", "labels"))
    versioned(predictions, ("criterion", "judge", "prompt_sha256", "predictions"))
    text(humans["criterion"], "criterion", 200)
    require(bool(humans["criterion"]) and humans["criterion"] == predictions["criterion"], "Calibration criteria must match.")
    text(predictions["judge"], "judge version", 200)
    require(bool(predictions["judge"]), "Supply the judge model/version.")
    require(isinstance(predictions["prompt_sha256"], str) and re.fullmatch(r"[a-f0-9]{64}", predictions["prompt_sha256"]), "Supply the judge prompt SHA-256.")
    require(split in ("train", "dev", "test"), "Invalid split.")
    require(isinstance(humans["labels"], list) and isinstance(predictions["predictions"], list), "Supply label and prediction lists.")
    labels, seen_content = {}, {}
    for label in humans["labels"]:
        shape(label, ("case_id", "case_sha256", "split", "verdict"))
        key = identifier(label["case_id"])
        require(key not in labels, "Case appears more than once. Splits must be disjoint.")
        require(label["split"] in ("train", "dev", "test"), "Invalid human split.")
        require(label["verdict"] in ("pass", "fail"), "Invalid human label.")
        digest = label["case_sha256"]
        require(isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest), "Invalid case fingerprint.")
        require(digest not in seen_content, "Duplicate case content. Splits must not share examples.")
        seen_content[digest] = label["split"]
        labels[key] = label
    guesses = {}
    for prediction in predictions["predictions"]:
        shape(prediction, ("case_id", "case_sha256", "verdict"))
        key = identifier(prediction["case_id"])
        require(key not in guesses and key in labels, "Duplicate or unknown prediction case ID.")
        require(prediction["case_sha256"] == labels[key]["case_sha256"], "Prediction fingerprint does not match its human label.")
        require(prediction["verdict"] in ("pass", "fail", "error", "unchecked"), "Invalid judge prediction.")
        guesses[key] = prediction["verdict"]
    confusion = {"true_pass": 0, "false_fail": 0, "true_fail": 0, "false_pass": 0}
    disagreements, missing, errors, unchecked = [], [], [], []
    selected = {key: label for key, label in labels.items() if label["split"] == split}
    for key, label in selected.items():
        guess = guesses.get(key)
        if guess is None:
            missing.append(key)
            continue
        if guess in ("error", "unchecked"):
            (errors if guess == "error" else unchecked).append(key)
            continue
        name = ("true_pass" if guess == "pass" else "false_fail") if label["verdict"] == "pass" else ("true_fail" if guess == "fail" else "false_pass")
        confusion[name] += 1
        if guess != label["verdict"]:
            disagreements.append({"case_id": key, "human": label["verdict"], "judge": guess})
    pass_n = confusion["true_pass"] + confusion["false_fail"]
    fail_n = confusion["true_fail"] + confusion["false_pass"]
    return {"criterion": humans["criterion"], "judge": predictions["judge"], "prompt_sha256": predictions["prompt_sha256"],
            "status": "unvalidated_diagnostic", "split": split,
            "split_sizes": dict(Counter(label["split"] for label in labels.values())),
            "selected_humans": len(selected), "paired_denominator": pass_n + fail_n,
            "human_pass_denominator": pass_n, "human_fail_denominator": fail_n, "confusion": confusion,
            "tpr": confusion["true_pass"] / pass_n if pass_n else None,
            "tnr": confusion["true_fail"] / fail_n if fail_n else None,
            "disagreements": disagreements, "missing_predictions": missing, "errors": errors, "unchecked": unchecked,
            "warning": "Rates use paired valid predictions only. Null rates have no examples in that class. Keep train, dev, and test separate. Refine on dev only. Freeze the judge before a held-out test. This tool cannot verify prompt leakage, label quality, or sample independence. No automatic validation or bias correction."}
