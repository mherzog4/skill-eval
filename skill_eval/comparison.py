"""An explicit pair of sealed single-replay plans. HTTP never executes this pair."""

from . import harbor, replay
from .capture import Drafts, read_selected
from .core import (
    Conflict,
    compare,
    fingerprint,
    identifier,
    now,
    parse_json,
    require,
    save_new_json,
    shape,
    text,
    versioned,
)
from .diagnostics import for_record

WARNING = ("Single-trial evidence is limited: one trial per selected skill, no implicit baseline. "
           "This is not a statistical or causal guarantee, production estimate, or human pilot. "
           "Source is user-declared. Context is reconstructed, not historical replay. "
           "Skill reads are observations, not proof that a skill caused an outcome. "
           "Decisions, human outcome labels, and automatic checks remain separate. No upload.")


def folder(store, name, create=False):
    private = Drafts(store.root)
    private._private(store.root)
    root = store.root / "comparisons"
    private._private(root, create=True)
    path = root / identifier(name)
    if create:
        path.mkdir(mode=0o700)
    private._private(path)
    return path


def selected(view):
    plan = view["plan"]
    return {"plan_id": view["plan_id"], "plan_sha256": view["plan_sha256"],
            "run_id": plan["conditions"][0]["run_id"],
            "case_sha256": fingerprint(plan["dataset"]["cases"][0]),
            "skill": plan["conditions"][0]["skill"], "agent": plan["agent"], "model": plan["model"],
            "environment": plan["replay"]["readiness"]["selection"]["environment"], "job_timeout": plan["job_timeout"],
            "network_policy": plan["replay"]["readiness"]["network_policy"],
            **({"discovery": plan["replay"]["readiness"]["discovery"]} if "discovery" in plan["replay"]["readiness"] else {})}


def compatible(old, new):
    require(old["plan_id"] != new["plan_id"], "Select two distinct replay plans explicitly.")
    left, right = old["plan"], new["plan"]
    require(left["dataset"] == right["dataset"],
            "Incompatible comparison: changed or missing case fingerprints are excluded. Select identical approved inputs, checks, source and context.")
    require(left["replay"]["qualified_case"] == right["replay"]["qualified_case"], "Incompatible qualification versions.")
    require(all(left.get(key) == right.get(key) for key in ("agent", "model", "job_timeout", "pi_oauth", "harbor_version")),
            "Incompatible agent/model/environment settings. Select equal declared settings.")
    a, b = (plan["replay"]["readiness"].get("discovery") for plan in (left, right))
    if a is not None or b is not None:
        require(a is not None and b is not None, "Do not mix injected and installed discovery plans.")
        assert a is not None and b is not None
        require(a["mode"] == "baseline" and b["mode"] in ("natural", "forced") and
                {k: v for k, v in a.items() if k not in ("mode", "label", "installation")} ==
                {k: v for k, v in b.items() if k not in ("mode", "label", "installation")},
                "Discovery comparison requires OLD baseline and NEW natural or separately approved forced diagnostic with equal controls/settings.")


def prepare(store, old_id, new_id, name):
    old, new = replay.load_plan(store, old_id), replay.load_plan(store, new_id)
    compatible(old, new)
    plan = {"schema_version": 1, "comparison_id": identifier(name), "created_at": now(),
            "old": selected(old), "new": selected(new), "conditions": ["old", "new"], "trials": 2}
    path = folder(store, name, create=True)
    save_new_json(path / "pair.json", plan)
    save_new_json(path / "seal.json", {"pair_sha256": fingerprint(plan)})
    return ComparisonReview(store, name).view()


def load_pair(store, name):
    path = folder(store, name)
    plan = parse_json(read_selected(path / "pair.json"))
    versioned(plan, ("comparison_id", "created_at", "old", "new", "conditions", "trials"))
    for side in ("old", "new"):
        shape(plan[side], ("plan_id", "plan_sha256", "run_id", "case_sha256", "skill", "agent", "model", "environment", "job_timeout", "network_policy"), ("discovery",))
    require(parse_json(read_selected(path / "seal.json")) == {"pair_sha256": fingerprint(plan)}, "Comparison plan changed.")
    require(plan["comparison_id"] == name and plan["trials"] == 2 and plan["conditions"] == ["old", "new"], "Invalid comparison plan.")
    views = [replay.load_plan(store, plan[side]["plan_id"]) for side in ("old", "new")]
    compatible(*views)
    require(all(plan[side] == selected(view) for side, view in zip(("old", "new"), views, strict=True)), "Selected plan changed. Create a new comparison.")
    return plan, views


def artifact(store, selection):
    path = store.runs / selection["run_id"] / "run.json"
    if not path.exists():
        return None, {"status": "unrecorded", "output": None, "activation": {"status": "unknown"}}
    run = store.load(selection["run_id"])
    require(run["metadata"].get("replay_plan_sha256") == selection["plan_sha256"] and
            run["records"][0]["case_sha256"] == selection["case_sha256"] and run["skill"] == selection["skill"],
            "Run does not match the selected replay plan.")
    record = run["records"][0]
    summary = record["result"]["metadata"].get("harbor", {}).get("pi_sdk")
    from .discovery import OBSERVATION_LIMIT
    reads = summary.get("skill_files_read", []) if summary is not None else []
    observed = summary.get("discovery", {}) if summary is not None else {}
    activation = {"status": "observed" if reads else "unknown", "skill_files_read": reads,
                  "discovery": "observed" if observed.get("discovered_paths") else "unknown",
                  "listing": "observed" if observed.get("listed_paths") else "unknown",
                  "body_read": "observed" if any(path.endswith("/SKILL.md") for path in reads) else "unknown",
                  "forced_context": "observed" if observed.get("forced_context") else "unknown",
                  "observation_limit": OBSERVATION_LIMIT}
    return run, {"status": "recorded", "output": record["result"]["output"], "evaluation": record["evaluation"],
                 "first_failure": next((check for check in record["evaluation"]["checks"] if check["status"] != "pass"), None),
                 "runtime": for_record(record) if record["result"]["status"] == "error" else None,
                 "activation": activation, "human_labels": store.labels(run),
                 "provenance": {"run_sha256": fingerprint(run), "runner": run["runner"],
                                "plan_sha256": selection["plan_sha256"], "case_sha256": record["case_sha256"],
                                "result_metadata": record["result"]["metadata"]}}


class ComparisonReview:
    def __init__(self, store, name):
        self.store, self.name = store, identifier(name)

    def view(self):
        plan, views = load_pair(self.store, self.name)
        old, a = artifact(self.store, plan["old"])
        new, b = artifact(self.store, plan["new"])
        evidence = {"pair_sha256": fingerprint(plan), "runs": [fingerprint(run) if run else None for run in (old, new)]}
        approval = None
        path = folder(self.store, self.name) / "execution.json"
        if path.exists() or path.is_symlink():
            approval = parse_json(read_selected(path))
            shape(approval, ("pair_sha256", "trust_plan_sha256", "approve_cost_sha256", "approved_at"))
            require(all(approval[key] == fingerprint(plan) for key in ("pair_sha256", "trust_plan_sha256", "approve_cost_sha256")),
                    "Execution approval does not match this exact pair.")
        decision = None
        path = folder(self.store, self.name) / "decision.json"
        if path.exists() or path.is_symlink():
            decision = parse_json(read_selected(path))
            shape(decision, ("choice", "note", "created_at", "evidence"))
            require(decision["choice"] in ("adopt", "reject", "defer") and decision["evidence"] == evidence,
                    "Decision evidence changed. Refuse to reuse the decision.")
            require(bool(text(decision["note"], "decision note", 8000).strip()), "Missing decision note.")
        value = {"artifacts": {"old": a, "new": b}, "comparison": compare(old, new) if old and new else None,
                 "decision": decision, "execution_approval": approval, **plan, "pair_sha256": fingerprint(plan), "evidence": evidence,
                 "approved_case": views[0]["plan"]["replay"]["qualified_case"],
                 "task_input": views[0]["plan"]["dataset"]["cases"][0], "warning": WARNING}
        value["state_sha256"] = fingerprint(value)
        return value

    def update(self, route, body):
        require(route == "/api/comparison/decision", "Unknown comparison action.")
        shape(body, ("state_sha256", "choice", "note"))
        value = self.view()
        if body["state_sha256"] != value["state_sha256"] or value["decision"] is not None:
            raise Conflict("Comparison changed or decision already recorded. Reload before saving.")
        require(value["comparison"] is not None, "Both selected results are required before a decision.")
        require(body["choice"] in ("adopt", "reject", "defer"), "Choose adopt, reject, or defer; this is not an outcome label.")
        require(bool(text(body["note"], "decision note", 8000).strip()), "Explain the change decision.")
        decision = {"choice": body["choice"], "note": body["note"], "created_at": now(), "evidence": value["evidence"]}
        try:
            save_new_json(folder(self.store, self.name) / "decision.json", decision)
        except FileExistsError as exc:
            raise Conflict("Decision already recorded. Reload.") from exc
        return self.view()


def configure(commands):
    command = commands.add_parser("comparison", help="Select old/new sealed replay plans; no implicit baseline.")
    actions = command.add_subparsers(dest="comparison_action", required=True)
    plan = actions.add_parser("plan")
    plan.add_argument("old")
    plan.add_argument("new")
    plan.add_argument("--name", required=True)
    for action in ("show", "run", "decide", "retain"):
        command = actions.add_parser(action)
        command.add_argument("name")
        if action == "show":
            command.add_argument("--port", type=int)
        elif action == "run":
            command.add_argument("--trust-plan", required=True)
            command.add_argument("--approve-cost", required=True)
        else:
            command.add_argument("--expect-state", required=True)
            if action == "decide":
                command.add_argument("--choice", required=True, choices=("adopt", "reject", "defer"))
                command.add_argument("--note", required=True)
            else:
                command.add_argument("--suite", required=True)


def dispatch(args, store):
    from .cli import emit
    action = args.comparison_action
    if action == "plan":
        emit(prepare(store, args.old, args.new, args.name))
        return 0
    review = ComparisonReview(store, args.name)
    value = review.view()
    if action == "show" and args.port is not None:
        from .review import create_server
        with create_server(None, None, args.port, comparison=review) as server:
            print(f"Comparison review: http://127.0.0.1:{server.server_port}", flush=True)
            print("No HTTP execution. Decisions do not change checks or human labels.", flush=True)
            server.serve_forever()
        return 0
    if action == "run":
        require(args.trust_plan == value["pair_sha256"] and args.approve_cost == value["pair_sha256"],
                "Execution needs separate trust-plan and approve-cost approvals for this exact pair SHA256.")
        require(all(item["status"] == "unrecorded" for item in value["artifacts"].values()),
                "A selected trial already exists. No implicit retry or extra trial is permitted.")
        _pair, views = load_pair(store, args.name)
        try:
            save_new_json(folder(store, args.name) / "execution.json", {
                "pair_sha256": value["pair_sha256"], "trust_plan_sha256": args.trust_plan,
                "approve_cost_sha256": args.approve_cost, "approved_at": now()})
        except FileExistsError as exc:
            raise Conflict("This pair was already started. Inspect its results; no implicit restart is permitted.") from exc
        import sys
        print("CAUTION: This exact pair executes trusted Harbor/Docker and skill code. Selected models can spend money.", file=sys.stderr)
        for view in views:
            load_pair(store, args.name)
            if harbor.execution_failed(harbor.execute(store, view["plan"])):
                break
        value = review.view()
    elif action == "decide":
        value = review.update("/api/comparison/decision", {"state_sha256": args.expect_state, "choice": args.choice, "note": args.note})
    elif action == "retain":
        from .suite import retain
        value = retain(store, review, args.suite, args.expect_state)
    emit(value)
    return 1 if action == "run" and any(item["status"] != "recorded" or item["evaluation"]["status"] != "pass"
                                      for item in value["artifacts"].values()) else 0
