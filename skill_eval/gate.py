"""Explicit retained suites, fresh compatible control/candidate trials, private reports."""

import math
import sys

from . import comparison, harbor, replay, suite
from .capture import Drafts, read_selected
from .core import (
    Invalid,
    fingerprint,
    identifier,
    now,
    parse_json,
    require,
    save_new_json,
    shape,
    versioned,
)

MAX_CASES = 8
WARNING = ("Single fresh control/candidate pair per approved case; not a production estimate. "
           "Source is declared, not verified. Context is reconstructed. No uploads or label changes. "
           "Process deadlines and trial counts bound execution, not tokens or dollars. "
           "Guest Pi and tools use public network; verifier is offline; nop is offline diagnostics only.")


def folder(store, name, create=False):
    private = Drafts(store.root)
    private._private(store.root)
    root = store.root / "gates"
    private._private(root, create=True)
    path = root / identifier(name)
    if create:
        path.mkdir(mode=0o700)
    private._private(path)
    return path


def execution(views):
    values = {}
    for side, view in zip(("control", "candidate"), views, strict=True):
        selected = comparison.selected(view)
        selected["skill"] = {key: selected["skill"][key] for key in ("snapshot_sha256", "files_sha256")}
        values[side] = selected
    return values


def prepare(store, name, spec):
    shape(spec, ("suites", "control", "candidate", "agent", "model", "job_timeout"), ("pi_oauth",))
    require(isinstance(spec["suites"], list) and 1 <= len(spec["suites"]) <= MAX_CASES, "Select 1–8 approved retained suites explicitly.")
    timeout = spec["job_timeout"]
    require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 300,
            "Gate job timeout must be more than 0 and at most 300 seconds per trial.")
    require(len(identifier(name)) <= 55, "Gate name must be at most 55 characters.")
    selections, seen = [], set()
    # Validate every selected case before reserving any trials. No historical host paths.
    for item in spec["suites"]:
        shape(item, ("name", "suite_sha256"))
        value = suite.load(store, item["name"])
        require(item["suite_sha256"] == value["suite_sha256"], "Selected suite changed. Inspect and select its exact digest.")
        case = value["case"]
        case_id = case["draft"]["draft_id"]
        require(case_id not in seen, "Select each case ID once; do not mix versions of a case.")
        seen.add(case_id)
        context = suite.location(store, item["name"]) / "context"
        common = {"environment": case["context"]["environment"], "context": "reconstructed", "source": case["context"]["source"],
                  "requirements": [], "files": [{"source": str(context / key), "target": key} for key in sorted(case["context"]["files_sha256"])],
                  "required_files": sorted(case["context"]["files_sha256"]),
                  **{key: spec[key] for key in ("agent", "model", "job_timeout")}, "pi_oauth": spec.get("pi_oauth", False)}
        sides = []
        for side in ("control", "candidate"):
            selection = {**common, "skill": spec[side]}
            report, _files, _skills, qualified = replay.inspect(store.root, case_id, selection)
            require(report["ready"] and qualified == case["qualification"],
                    "Retained case needs the identical current approved qualification and replayable context/settings.")
            sides.append((selection, report["readiness_sha256"]))
        selections.append((item, value, sides))
    path = folder(store, name, create=True)
    entries = []
    for index, (item, value, sides) in enumerate(selections):
        views = [replay.prepare(store, value["case"]["draft"]["draft_id"], selection,
                                f"{name}-{index}-{side}", digest)
                 for side, (selection, digest) in zip(("control", "candidate"), sides, strict=True)]
        pair_id = f"{name}-{index}"
        comparison.prepare(store, views[0]["plan_id"], views[1]["plan_id"], pair_id)
        entries.append({"suite": item, "case_version_sha256": value["case"]["version_sha256"],
                        "pair_id": pair_id, "pair_sha256": fingerprint(comparison.load_pair(store, pair_id)[0]),
                        "execution": execution(views), "criterion_ids": [value["case"]["expectation"]["check"]["id"]]})
    plan = {"schema_version": 1, "gate_id": name, "created_at": now(), "entries": entries,
            "conditions": ["control", "candidate"], "trials": 2 * len(entries),
            "max_process_seconds": 2 * len(entries) * timeout, "warning": WARNING}
    save_new_json(path / "plan.json", plan)
    save_new_json(path / "seal.json", {"plan_sha256": fingerprint(plan)})
    return load(store, name)[0]


def load(store, name):
    path = folder(store, name)
    plan = parse_json(read_selected(path / "plan.json"))
    versioned(plan, ("gate_id", "created_at", "entries", "conditions", "trials", "max_process_seconds", "warning"))
    require(parse_json(read_selected(path / "seal.json")) == {"plan_sha256": fingerprint(plan)}, "Gate plan changed.")
    require(plan["gate_id"] == name and isinstance(plan["entries"], list) and 1 <= len(plan["entries"]) <= MAX_CASES and
            plan["conditions"] == ["control", "candidate"] and plan["trials"] == 2 * len(plan["entries"]), "Invalid gate bounds.")
    pairs, seconds, seen = [], [], set()
    for entry in plan["entries"]:
        shape(entry, ("suite", "case_version_sha256", "pair_id", "pair_sha256", "execution", "criterion_ids"))
        shape(entry["suite"], ("name", "suite_sha256"))
        value = suite.load(store, entry["suite"]["name"])
        require(value["suite_sha256"] == entry["suite"]["suite_sha256"] and
                value["case"]["version_sha256"] == entry["case_version_sha256"], "Selected case version changed.")
        pair, views = comparison.load_pair(store, entry["pair_id"])
        require(fingerprint(pair) == entry["pair_sha256"] and pair["comparison_id"] not in seen, "Selected compatible pair changed or duplicated.")
        seen.add(pair["comparison_id"])
        require(entry["execution"] == execution(views) and
                entry["criterion_ids"] == [value["case"]["expectation"]["check"]["id"]], "Reviewed execution or criteria changed.")
        for view in views:
            p = view["plan"]
            context = value["case"]["context"]
            report = p["replay"]["readiness"]
            require(p["replay"]["qualified_case"] == value["case"]["qualification"] and
                    report["files_sha256"] == context["files_sha256"] and report["file_executables"] == context["executable_files"] and
                    report["selection"]["source"] == context["source"] and p["job_timeout"] <= 300,
                    "Incompatible retained inputs, checks, or execution settings.")
            seconds.append(p["job_timeout"])
        pairs.append((pair, views))
    require(math.fsum(seconds) == plan["max_process_seconds"], "Gate process bounds changed.")
    return {**plan, "plan_sha256": fingerprint(plan)}, pairs


def report(store, name):
    plan, pairs = load(store, name)
    approval_path = folder(store, name) / "execution.json"
    approved = approval_path.exists() or approval_path.is_symlink()
    if approved:
        approval = parse_json(read_selected(approval_path))
        shape(approval, ("plan_sha256", "trust_plan_sha256", "approve_cost_sha256", "approved_at"))
        require(all(approval[key] == plan["plan_sha256"] for key in ("plan_sha256", "trust_plan_sha256", "approve_cost_sha256")),
                "Gate execution approval changed.")
    cases = []
    for entry, (pair, views) in zip(plan["entries"], pairs, strict=True):
        evaluations, evidence, runtime = [], {}, False
        for side, key, view in zip(("control", "candidate"), ("old", "new"), views, strict=True):
            selected = pair[key]
            run_path = store.runs / selected["run_id"] / "run.json"
            evaluation = None
            evidence[side] = {"plan_sha256": selected["plan_sha256"], "run_id": selected["run_id"], "run_sha256": None,
                              "status": "unrecorded"}
            if run_path.exists():
                run = store.load(selected["run_id"])
                require(run["metadata"].get("replay_plan_sha256") == selected["plan_sha256"] and
                        run["dataset"] == view["plan"]["dataset"] and run["skill"] == selected["skill"], "Run does not match approved compatible evidence.")
                evaluation = run["records"][0]["evaluation"]
                runtime |= run["records"][0]["result"]["status"] == "error" or evaluation["status"] == "error"
                evidence[side]["run_sha256"] = fingerprint(run)
                evidence[side]["status"] = "recorded"
            evaluations.append(evaluation)
        left, right = evaluations
        criteria = []
        if left is not None and right is not None:
            for a, b in zip(left["checks"], right["checks"], strict=True):
                require(a["id"] == b["id"], "Incompatible criterion coverage.")
                criteria.append({"criterion_id": a["id"], "control": a["status"], "candidate": b["status"]})
        regression = any(c["control"] == "pass" and c["candidate"] == "fail" for c in criteria)
        covered = approved and left is not None and right is not None and bool(criteria) and all(c["control"] == "pass" and c["candidate"] in ("pass", "fail") for c in criteria)
        status = "runtime_error" if runtime else "insufficient_coverage" if not covered else "regression" if regression else "pass"
        cases.append({"case_id": views[0]["plan"]["dataset"]["cases"][0]["id"],
                      "case_version_sha256": entry["case_version_sha256"], "pair_sha256": entry["pair_sha256"],
                      "status": status, "criteria": criteria, "evidence": evidence})
    statuses = {case["status"] for case in cases}
    status = next((s for s in ("runtime_error", "regression", "insufficient_coverage") if s in statuses), "pass")
    return {"schema_version": 1, "gate_id": name, "plan_sha256": plan["plan_sha256"], "status": status,
            "execution_approved": approved,
            "exit_code": {"pass": 0, "regression": 1, "runtime_error": 1, "insufficient_coverage": 3}[status],
            "counts": {s: sum(c["status"] == s for c in cases) for s in ("pass", "regression", "runtime_error", "insufficient_coverage")},
            "cases": cases, "warning": WARNING}


def emit_report(value):
    from .cli import emit
    emit(value)
    counts = ", ".join(f"{key}={count}" for key, count in value["counts"].items())
    print(f"Gate {value['status']}: {counts}. Exit {value['exit_code']}. No raw artifacts included.", file=sys.stderr)
    for case in value["cases"]:
        if case["status"] != "pass":
            print(f"  {case['case_id']}: {case['status']}; pair={case['pair_sha256']}; criteria=" + ",".join(c["criterion_id"] for c in case["criteria"]), file=sys.stderr)
    return value["exit_code"]


def configure(commands):
    command = commands.add_parser("gate", help="Explicit approved retained regression suites; CLI execution only.")
    actions = command.add_subparsers(dest="gate_action", required=True)
    command = actions.add_parser("plan")
    command.add_argument("selection")
    command.add_argument("--name", required=True)
    for action in ("show", "run", "report"):
        command = actions.add_parser(action)
        command.add_argument("name")
        if action == "run":
            command.add_argument("--trust-plan")
            command.add_argument("--approve-cost")


def dispatch(args, store):
    from .cli import emit
    if args.gate_action == "plan":
        emit(prepare(store, args.name, parse_json(read_selected(args.selection, 65536))))
        return 0
    if args.gate_action == "report":
        return emit_report(report(store, args.name))
    plan, pairs = load(store, args.name)
    if args.gate_action == "show":
        # Include sealed replay IDs: replay show exposes full skills/settings/commands for inspection.
        emit(plan)
        return 0
    require(args.trust_plan == plan["plan_sha256"] and args.approve_cost == plan["plan_sha256"],
            "Execution requires --trust-plan AND --approve-cost for this exact gate plan SHA256.")
    for pair, _views in pairs:
        require(not (comparison.folder(store, pair["comparison_id"]) / "execution.json").exists() and
                all(not (store.runs / pair[side]["run_id"] / "run.json").exists() for side in ("old", "new")),
                "A selected pair already started. No retry or reuse is permitted.")
    try:
        save_new_json(folder(store, args.name) / "execution.json", {"plan_sha256": plan["plan_sha256"],
                      "trust_plan_sha256": args.trust_plan, "approve_cost_sha256": args.approve_cost, "approved_at": now()})
    except FileExistsError as exc:
        raise Invalid("Gate already started. Inspect its report; no implicit restart.") from exc
    print("CAUTION: Trusted Harbor/Docker and skill code; selected models can spend money.", file=sys.stderr)
    for pair, views in pairs:
        load(store, args.name)
        digest = fingerprint(pair)
        save_new_json(comparison.folder(store, pair["comparison_id"]) / "execution.json",
                      {"pair_sha256": digest, "trust_plan_sha256": digest, "approve_cost_sha256": digest, "approved_at": now()})
        for view in views:
            load(store, args.name)
            if harbor.execution_failed(harbor.execute(store, view["plan"])):
                return emit_report(report(store, args.name))
    return emit_report(report(store, args.name))
