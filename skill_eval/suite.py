"""One retained, approved case version and bounded relative context. No execution or upload."""

import hashlib
import os

from . import harbor
from .capture import Drafts, read_selected, safe_path
from .core import (
    fingerprint,
    identifier,
    parse_json,
    require,
    save_new_json,
    shape,
    text,
    versioned,
)
from .qualification import QualifiedCases, present, validate

WARNING = ("Retained approved expectation and reconstructed context, not historical replay. "
           "Rebinding equal bytes preserves the case version, not execution consent. "
           "Changed inputs/checks need a new version and affected approvals. No upload.")


def manifest(blobs):
    return {"files_sha256": {name: hashlib.sha256(raw).hexdigest() for name, (raw, _mode) in blobs.items()},
            "executable_files": harbor.executables(blobs)}


def location(store, name):
    private = Drafts(store.root)
    private._private(store.root)
    root = store.root / "suites"
    private._private(root, create=True)
    return root / identifier(name)


def validate_discovery(provenance):
    from .discovery import OBSERVATION_LIMIT, contract

    plans = provenance["plans"]
    shape(plans, ("old", "new"))
    for plan in plans.values():
        shape(plan, ("plan_id", "plan_sha256", "run_id", "case_sha256", "agent", "model", "environment", "job_timeout", "network_policy"), ("discovery",))
    if not any("discovery" in plan for plan in plans.values()):
        require("activation" not in provenance, "Activation requires retained discovery contracts.")
        return
    require(all("discovery" in plan for plan in plans.values()) and "activation" in provenance,
            "Retain discovery contracts and activation observations for both arms.")
    shape(provenance["activation"], ("old", "new"))
    shape(provenance["skills"], ("old", "new"))
    for side in ("old", "new"):
        selected = plans[side]["discovery"]
        require(isinstance(selected, dict) and all(key in selected for key in ("mode", "control", "name")),
                "Invalid retained discovery contract.")
        expected = contract({key: selected[key] for key in ("mode", "control", "name")})
        require(fingerprint(selected) == fingerprint(expected), "Invalid retained discovery contract.")
        require(selected["mode"] == "baseline" if side == "old" else selected["mode"] in ("natural", "forced"),
                "Invalid retained discovery arm.")
        skill = provenance["skills"][side]
        require((skill is None) == (side == "old"), "Discovery baseline must have no skill; treatment requires a snapshot.")
        if skill is not None:
            shape(skill, ("snapshot_sha256", "files_sha256"))
            require(isinstance(skill["files_sha256"], dict), "Invalid retained skill files.")
        activation = provenance["activation"][side]
        shape(activation, ("status", "skill_files_read", "discovery", "listing", "body_read", "forced_context", "observation_limit"))
        require(activation["observation_limit"] == OBSERVATION_LIMIT, "Invalid retained observation limit.")
        for key in ("status", "discovery", "listing", "body_read", "forced_context"):
            require(activation[key] in ("unknown", "observed"), "Invalid retained activation observation.")
        reads = activation["skill_files_read"]
        require(isinstance(reads, list) and len(reads) <= 64, "Invalid retained skill reads.")
        root = f'/skill-eval-installed/skills/{selected["name"]}/'
        for path in reads:
            require(isinstance(path, str) and len(path) <= 1000 and path.startswith(root) and
                    skill is not None and path[len(root):] in skill["files_sha256"] and
                    ".." not in path.split("/") and not any(ord(char) < 32 for char in path),
                    "Retained read is outside the selected snapshot.")
        require(activation["status"] == ("observed" if reads else "unknown") and
                activation["body_read"] == ("observed" if any(path.endswith("/SKILL.md") for path in reads) else "unknown") and
                activation["discovery"] == activation["listing"] and
                activation["forced_context"] == (activation["discovery"] if selected["mode"] == "forced" else "unknown") and
                (side != "old" or all(activation[key] == "unknown" for key in ("discovery", "listing", "forced_context"))),
                "Inconsistent retained activation observations.")
    require(all(plans["old"]["discovery"][key] == plans["new"]["discovery"][key] for key in ("control", "name")),
            "Retained discovery controls must match.")


def read_bundle(path):
    path = safe_path(path)
    value = parse_json(read_selected(path / "suite.json"))
    versioned(value, ("kind", "case", "provenance"))
    require(value["kind"] == "retained_case_suite", "Expected a retained case suite.")
    case = value["case"]
    shape(case, ("draft", "qualification", "expectation", "context", "version_sha256"))
    require(case["version_sha256"] == fingerprint({k: v for k, v in case.items() if k != "version_sha256"}),
            "Case version changed. New inputs/checks require new approval.")
    qualified = case["qualification"]
    versioned(qualified, ("kind", "draft_id", "draft_sha256", "revision", "proposal", "evidence", "approval", "state_sha256", "status", "gate_eligible"))
    versioned(case["draft"], ("kind", "status", "draft_id", "created_at", "source", "items", "failure"))
    draft = case["draft"]
    identifier(draft["draft_id"])
    require(draft["kind"] == "failure_draft" and draft["status"] == "draft", "Invalid retained draft.")
    shape(draft["source"], ("format", "pi_version"))
    require(draft["source"]["format"] == "pi-json-events" and draft["source"]["pi_version"] in (None, "1.7.0"),
            "Unsupported retained draft source.")
    text(draft["created_at"], "draft time", 100)
    require(bool(text(draft["failure"], "failure description", 8000).strip()), "Missing failure description.")
    require(isinstance(draft["items"], list) and len(draft["items"]) <= 15032, "Invalid retained draft items.")
    seen = set()
    for item in draft["items"]:
        shape(item, ("id", "kind", "text"))
        identifier(item["id"])
        require(item["id"] not in seen, "Duplicate retained draft item.")
        seen.add(item["id"])
        require(item["kind"] in ("task", "assistant", "version", "tool_call", "tool_result", "artifact"),
                "Invalid retained draft item kind.")
        text(item["text"], "draft text")
    raw = {k: v for k, v in qualified.items() if k not in ("state_sha256", "status", "gate_eligible")}
    require(present(validate(raw, case["draft"])) == qualified and qualified["gate_eligible"], "Invalid or stale qualification.")
    require(case["expectation"] == {"outcome": qualified["proposal"]["spec"]["outcome"], "check": qualified["proposal"]["check"]["check"]},
            "Retained expectation changed.")
    context = case["context"]
    shape(context, ("environment", "context", "source", "source_basis", "files_sha256", "executable_files"))
    require(context["environment"] == "python-3.11-bookworm" and context["context"] == "reconstructed" and
            context["source"] in ("real", "synthetic") and context["source_basis"] == "user declaration, not independently verified",
            "Invalid retained environment/source declaration.")
    blobs = harbor.tree(safe_path(path / "context"))
    require(1 <= len(blobs) <= 32, "Retain 1–32 context files, at most 2 MiB.")
    require(manifest(blobs) == {key: context[key] for key in ("files_sha256", "executable_files")},
            "Retained context changed. New inputs need a new version and approval.")
    provenance = value["provenance"]
    shape(provenance, ("pair_sha256", "runs", "skills", "plans", "decision", "comparison", "execution_approval"), ("activation",))
    validate_discovery(provenance)
    shape(provenance["decision"], ("choice", "note", "created_at", "evidence"))
    require(bool(text(provenance["decision"]["note"], "decision note", 8000).strip()), "Missing retained decision note.")
    require(provenance["decision"]["evidence"] == {"pair_sha256": provenance["pair_sha256"], "runs": provenance["runs"]} and
            provenance["decision"]["choice"] in ("adopt", "reject", "defer"), "Invalid retained decision provenance.")
    require(parse_json(read_selected(path / "seal.json")) == {"suite_sha256": fingerprint(value)}, "Suite changed. Do not reuse its approval.")
    return value, blobs


def load(store, name):
    path = location(store, name)
    Drafts(store.root)._private(path)
    value, _blobs = read_bundle(path)
    # Portable directories can be shared by their owner; local retained storage cannot.
    for file in (path / "suite.json", path / "seal.json", path / "context", *(path / "context").rglob("*")):
        safe_path(file)
        require(file.stat().st_uid == os.getuid() and file.stat().st_mode & 0o077 == 0, "Retained storage must be owner-only.")
    return {**value, "suite_sha256": fingerprint(value), "warning": WARNING}


def write_bundle(path, value, blobs):
    path = safe_path(path)
    require(not path.exists(), "Destination exists. Choose a new local directory.")
    path.mkdir(mode=0o700)
    harbor.copy_blobs(blobs, path / "context")
    for file in (path / "context").rglob("*"):
        file.chmod(0o700 if file.is_dir() or file.stat().st_mode & 0o111 else 0o600)
    save_new_json(path / "suite.json", value)
    save_new_json(path / "seal.json", {"suite_sha256": fingerprint(value)})


def retain(store, review, name, expected):
    from .comparison import load_pair
    value = review.view()
    require(expected == value["state_sha256"], "Comparison changed. Reload before retaining.")
    require(value["decision"] is not None, "Record a separate change decision before retaining this case.")
    _pair, views = load_pair(store, review.name)
    plan = views[0]["plan"]
    qualified = plan["replay"]["qualified_case"]
    report = plan["replay"]["readiness"]
    context = harbor.tree(harbor.experiment_dir(store, views[0]["plan_id"]) / "tasks" / qualified["draft_id"] / "environment" / "inputs")
    require(manifest(context) == {"files_sha256": report["files_sha256"], "executable_files": report["file_executables"]},
            "Context changed after plan review. Refuse to retain it as approved.")
    case = {"draft": Drafts(store.root).load(qualified["draft_id"]), "qualification": qualified,
            "expectation": {"outcome": qualified["proposal"]["spec"]["outcome"], "check": qualified["proposal"]["check"]["check"]},
            "context": {"environment": report["selection"]["environment"], "context": "reconstructed",
                        "source": report["selection"]["source"], "source_basis": report["source_basis"], **manifest(context)}}
    case["version_sha256"] = fingerprint(case)
    suite = {"schema_version": 1, "kind": "retained_case_suite", "case": case,
             "provenance": {**value["evidence"], "execution_approval": value["execution_approval"],
                 "plans": {side: {key: value[side][key] for key in ("plan_id", "plan_sha256", "run_id", "case_sha256", "agent", "model", "environment", "job_timeout", "network_policy", "discovery") if key in value[side]} for side in ("old", "new")},
                 **({"activation": {side: value["artifacts"][side]["activation"] for side in ("old", "new")}}
                    if "discovery" in value["new"] else {}),
                 "skills": {side: None if value[side]["skill"] is None else
                            {"snapshot_sha256": value[side]["skill"]["snapshot_sha256"],
                             "files_sha256": value[side]["skill"]["files_sha256"]} for side in ("old", "new")},
                 "decision": value["decision"], "comparison": value["comparison"]}}
    write_bundle(location(store, name), suite, context)
    return load(store, name)


def configure(commands):
    command = commands.add_parser("suite", help="Explicit local portable regression case; no execution or upload.")
    actions = command.add_subparsers(dest="suite_action", required=True)
    command = actions.add_parser("show")
    command.add_argument("name")
    for action in ("export", "import", "rebind"):
        command = actions.add_parser(action)
        if action != "import":
            command.add_argument("name")
        command.add_argument("directory")
        command.add_argument("--expect-suite", required=True)
        if action == "import":
            command.add_argument("--name", required=True)


def dispatch(args, store):
    from .cli import emit
    action = args.suite_action
    if action == "import":
        value, blobs = read_bundle(args.directory)
        require(args.expect_suite == fingerprint(value), "Suite digest changed. Inspect the selected local export.")
        destination = location(store, args.name)
        require(not destination.exists() and not destination.is_symlink(), "Suite already exists. Import never replaces local records.")
        QualifiedCases(store.root).import_snapshot(value["case"]["draft"], value["case"]["qualification"])
        write_bundle(destination, value, blobs)
    value = load(store, args.name)
    if action in ("export", "rebind"):
        require(args.expect_suite == value["suite_sha256"], "Suite changed. Review before using it.")
        if action == "export":
            raw, blobs = read_bundle(location(store, args.name))
            write_bundle(args.directory, raw, blobs)
        else:
            directory = safe_path(args.directory)
            blobs = harbor.tree(directory)
            context = value["case"]["context"]
            require(manifest(blobs) == {key: context[key] for key in ("files_sha256", "executable_files")},
                    "Rebind requires equal file bytes, relative names and executable bits. Changes need a new version and approval.")
            value = {"suite_sha256": value["suite_sha256"], "case_version_sha256": value["case"]["version_sha256"],
                     "files": [{"source": str(directory / name), "target": name} for name in sorted(blobs)],
                     "historical_replay": "unavailable", "requires_new_plan_approval": True, "warning": WARNING}
    emit(value)
    return 0
