"""Exact sequential schedules of sealed one-case replay trials. No second evaluator."""

import math
import signal
import sys
import time

from . import comparison, discovery, harbor, replay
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
    versioned,
)

WARNING = ("Independent generated attempts, not repeated ratings. Descriptive counts only; no confidence or causal claim. "
           "Cost and OAuth usage are estimates, not bill caps or billing records. Provider token limits are unsupported. "
           "Source is user-declared; reconstructed context is not historical replay. "
           "Technical validation only; 100x and human pilot remain unvalidated. No upload.")


def folder(store, name, create=False):
    private = Drafts(store.root)
    private._private(store.root)
    root = store.root / "repeats"
    private._private(root, create=True)
    path = root / identifier(name)
    if create:
        path.mkdir(mode=0o700)
    private._private(path)
    return path


def prepare(store, pairs, name, attempts, order, max_trials, total_seconds):
    require(type(attempts) is int and 2 <= attempts <= 50, "Use 2–50 independent attempts per condition.")
    require(1 <= len(pairs) <= 25 and len(set(pairs)) == len(pairs), "Select 1–25 distinct comparison pairs explicitly.")
    require(order in ("old,new", "new,old"), "Select exact old,new or new,old condition order.")
    trials = len(pairs) * attempts * 2
    require(type(max_trials) is int and trials <= max_trials <= 100, "Exact schedule exceeds max-trials; total limit is 100 trials. No partial plan.")
    require(math.isfinite(total_seconds) and 0 < total_seconds <= 86400, "Use a monotonic total budget of more than 0 to 86400 seconds.")
    sources = [comparison.load_pair(store, pair) for pair in pairs]
    # Duplicate cases would inflate the per-case denominator.
    require(len({views[0]["plan"]["dataset"]["cases"][0]["id"] for _pair, views in sources}) == len(sources), "Select each compatible case once.")
    discovery.schedule([view for _pair, views in sources for view in views])
    name = identifier(name)
    suffix = sources[0][1][0]["plan"]["conditions"][0]["name"]
    identifier(f"{name}-p{len(pairs)}-a{attempts}-new-{suffix}")
    path = folder(store, name, create=True)
    schedule = []
    for index, (pair, views) in enumerate(sources, 1):
        for attempt in range(1, attempts + 1):
            attempt_id = f"p{index}-a{attempt}"
            for side in order.split(","):
                view = replay.clone(store, views[0 if side == "old" else 1], f"{name}-{attempt_id}-{side}", name)
                schedule.append({"ordinal": len(schedule) + 1, "pair_id": pair["comparison_id"],
                                 "case_id": view["plan"]["dataset"]["cases"][0]["id"],
                                 "attempt_id": attempt_id, "condition": side, "selection": comparison.selected(view)})
    plan = {"schema_version": 1, "repeat_id": name, "created_at": now(), "attempts": attempts,
            "order": order.split(","), "max_concurrency": 1, "trials": trials,
            "budget": {"max_trials": max_trials, "total_seconds": total_seconds}, "schedule": schedule}
    save_new_json(path / "schedule.json", plan)
    save_new_json(path / "seal.json", {"schedule_sha256": fingerprint(plan)})
    return RepeatReview(store, name).view()


def load_plan(store, name):
    path = folder(store, name)
    plan = parse_json(read_selected(path / "schedule.json"))
    versioned(plan, ("repeat_id", "created_at", "attempts", "order", "max_concurrency", "trials", "budget", "schedule"))
    require(plan["repeat_id"] == name and parse_json(read_selected(path / "seal.json")) == {"schedule_sha256": fingerprint(plan)},
            "Repeat schedule changed. Create a new plan.")
    shape(plan["budget"], ("max_trials", "total_seconds"))
    require(type(plan["attempts"]) is int and 2 <= plan["attempts"] <= 50 and
            plan["order"] in (["old", "new"], ["new", "old"]), "Invalid attempt count or condition order.")
    seconds = plan["budget"]["total_seconds"]
    require(type(seconds) in (int, float) and math.isfinite(seconds) and 0 < seconds <= 86400, "Invalid total time budget.")
    require(plan["max_concurrency"] == 1 and type(plan["trials"]) is int and type(plan["budget"]["max_trials"]) is int and
            4 <= plan["trials"] <= plan["budget"]["max_trials"] <= 100 and isinstance(plan["schedule"], list) and
            len(plan["schedule"]) == plan["trials"] and plan["trials"] % (2 * plan["attempts"]) == 0, "Invalid repeat schedule bounds.")
    views, run_ids = [], set()
    for index, item in enumerate(plan["schedule"]):
        shape(item, ("ordinal", "pair_id", "case_id", "attempt_id", "condition", "selection"))
        shape(item["selection"], ("plan_id", "plan_sha256", "run_id", "case_sha256", "skill", "agent", "model", "environment", "job_timeout", "network_policy"), ("discovery",))
        identifier(item["pair_id"])
        pair_index, within_pair = divmod(index, 2 * plan["attempts"])
        require(item["ordinal"] == index + 1 and item["condition"] == plan["order"][index % 2] and
                item["attempt_id"] == f"p{pair_index + 1}-a{within_pair // 2 + 1}" and item["selection"]["run_id"] not in run_ids,
                "Schedule order, attempt identity or unique run changed.")
        view = replay.load_plan(store, item["selection"]["plan_id"])
        require(view["plan"].get("repeat_id") == name and comparison.selected(view) == item["selection"] and
                item["case_id"] == view["plan"]["dataset"]["cases"][0]["id"], "Scheduled replay changed.")
        first = plan["schedule"][index - within_pair]
        require(item["case_id"] == first["case_id"] and item["pair_id"] == first["pair_id"], "Scheduled case grouping changed.")
        run_ids.add(item["selection"]["run_id"])
        views.append(view)
    for offset in range(0, len(views), 2):
        arms = dict(zip(plan["order"], views[offset:offset + 2], strict=True))
        comparison.compatible(arms["old"], arms["new"])
    discovery.schedule(views)
    return plan, views


def execute(store, name, trust, cost, *, clock=time.monotonic):
    plan, views = load_plan(store, name)
    sha = fingerprint(plan)
    require(trust == sha and cost == sha, "Execution needs separate --trust-plan and --approve-cost for this exact schedule SHA256.")
    path = folder(store, name)
    require(all(not (store.runs / item["selection"]["run_id"] / "run.json").exists() for item in plan["schedule"]),
            "Scheduled evidence already exists. No additional trial is permitted.")
    started = clock()
    try:
        save_new_json(path / "execution.json", {"schedule_sha256": sha, "trust_plan_sha256": trust,
                      "approve_cost_sha256": cost, "approved_at": now()})
    except FileExistsError as exc:
        raise Conflict("Schedule already started. No resume, retry or concurrent start is permitted.") from exc
    deadline = started + plan["budget"]["total_seconds"]
    stop = "completed"
    previous = signal.signal(signal.SIGTERM, harbor_terminate)
    print("CAUTION: This exact schedule runs trusted Harbor/Docker and skill code. Model calls can spend money. No bill cap.", file=sys.stderr)
    try:
        for item, view in zip(plan["schedule"], views, strict=True):
            if clock() >= deadline:
                stop = "budget_exhausted"
                break
            # Claim before dispatch: a crash cannot make this slot available again.
            save_new_json(path / f'{item["ordinal"]}-start.json', {"ordinal": item["ordinal"], "schedule_sha256": sha,
                          "elapsed_seconds": max(0, clock() - started)})
            runs = harbor.execute(store, view["plan"], repeat_id=name, deadline=deadline, clock=clock)
            if any(record["evaluation"]["status"] == "error" for run in runs for record in run["records"]):
                stop = "budget_exhausted" if clock() >= deadline else "stopping_error"
                break
        if stop == "completed" and clock() >= deadline:
            stop = "budget_exhausted"
    except (KeyboardInterrupt, SystemExit):
        stop = "interrupted"
        raise
    except Exception:
        stop = "stopping_error"
        raise
    finally:
        signal.signal(signal.SIGTERM, previous)
        save_new_json(path / "finish.json", {"schedule_sha256": sha, "stop_reason": stop,
                      "elapsed_seconds": max(0, clock() - started)})
    return RepeatReview(store, name).view()


def harbor_terminate(signum, _frame):
    raise SystemExit(128 + signum)


class RepeatReview:
    """Read-only HTTP report; each scheduled trial retains its own run and output."""

    def __init__(self, store, name):
        self.store, self.name = store, identifier(name)

    def view(self):
        plan, views = load_plan(self.store, self.name)
        discovery_report = discovery.schedule(views)
        rows, runs = [], []
        counts = dict.fromkeys(("pass", "fail", "error", "unchecked", "skipped"), 0)
        for item in plan["schedule"]:
            run, artifact = comparison.artifact(self.store, item["selection"])
            status = artifact["evaluation"]["status"] if run else "skipped"
            counts[status] += 1
            rows.append({**item, "status": status, "artifact": artifact})
            runs.append(run)
        comparisons = []
        for offset in range(0, len(rows), 2):
            arms = {row["condition"]: run for row, run in zip(rows[offset:offset + 2], runs[offset:offset + 2], strict=True)}
            comparisons.append({"case_id": rows[offset]["case_id"], "attempt_id": rows[offset]["attempt_id"],
                                "comparison": compare(arms["old"], arms["new"]) if all(arms.values()) else None})
        matched = sum(item["comparison"] is not None for item in comparisons)
        cases = []
        for case in dict.fromkeys(row["case_id"] for row in rows):
            conditions = {}
            for side in ("old", "new"):
                selected = [row for row in rows if row["case_id"] == case and row["condition"] == side]
                conditions[side] = {"counts": {key: sum(row["status"] == key for row in selected) for key in counts},
                                    "distinct_outputs": len({fingerprint(row["artifact"]["output"]) for row in selected if row["artifact"]["output"] is not None})}
            attempts = [item for item in comparisons if item["case_id"] == case]
            case_matched = sum(item["comparison"] is not None for item in attempts)
            cases.append({"case_id": case, "conditions": conditions, "matched_attempts": case_matched,
                          "unmatched_attempts": len(attempts) - case_matched})
        path = folder(self.store, self.name)
        sha = fingerprint(plan)
        approval = parse_json(read_selected(path / "execution.json")) if (path / "execution.json").exists() else None
        if approval is not None:
            shape(approval, ("schedule_sha256", "trust_plan_sha256", "approve_cost_sha256", "approved_at"))
            require(all(approval[key] == sha for key in ("schedule_sha256", "trust_plan_sha256", "approve_cost_sha256")), "Schedule approval changed.")
        finish = parse_json(read_selected(path / "finish.json")) if (path / "finish.json").exists() else None
        if finish is not None:
            shape(finish, ("schedule_sha256", "stop_reason", "elapsed_seconds"))
            require(finish["stop_reason"] in ("completed", "budget_exhausted", "stopping_error", "interrupted") and
                    type(finish["elapsed_seconds"]) in (int, float) and math.isfinite(finish["elapsed_seconds"]) and
                    finish["elapsed_seconds"] >= 0, "Invalid stopping record.")
        require(finish is None or finish["schedule_sha256"] == sha, "Schedule finish record changed.")
        starts = []
        for row in rows:
            file = path / f'{row["ordinal"]}-start.json'
            event = parse_json(read_selected(file)) if file.exists() else None
            if event is not None:
                shape(event, ("ordinal", "schedule_sha256", "elapsed_seconds"))
            require(event is None or (event["schedule_sha256"] == sha and event["ordinal"] == row["ordinal"]), "Trial claim changed.")
            row["started"] = event is not None
            row["unfinished"] = row["status"] == "skipped"
            row["unfinished_reason"] = ("started_without_completed_evidence" if event else "not_started") if row["unfinished"] else None
            if event:
                starts.append(event)
        usage = dict.fromkeys(("input_tokens", "output_tokens", "cache_tokens", "cost_usd"), 0)
        known = 0
        for run in runs:
            summary = run["records"][0]["result"]["metadata"].get("harbor", {}).get("pi_sdk") if run else None
            if summary:
                known += 1
                for key in usage:
                    usage[key] += summary[key]
        return {**plan, **({"discovery": discovery_report} if discovery_report is not None else {}),
                "schedule_sha256": sha, "results": rows, "counts": counts,
                "execution_approval": approval, "execution": finish,
                "state": finish["stop_reason"] if finish else "started_or_interrupted" if approval else "planned",
                "budget_consumption": {"started_trials": len(starts), "remaining_trial_slots": plan["trials"] - len(starts),
                                       "completed_trials": sum(run is not None for run in runs),
                                       "elapsed_seconds": finish["elapsed_seconds"] if finish else None,
                                       "total_seconds_remaining": max(0, plan["budget"]["total_seconds"] - finish["elapsed_seconds"]) if finish else None},
                "usage": {"estimates": usage if known else None, "known_trials": known, "unknown_trials": len(starts) - known,
                          "basis": "Subtotal of reported estimates only; missing usage is unknown, not zero. Not billing records or bill caps."},
                "matched_attempts": matched, "unmatched_attempts": len(comparisons) - matched,
                "comparisons": comparisons, "cases": cases, "warning": WARNING}


def configure(commands):
    command = commands.add_parser("repeat", help="Exact bounded OLD/NEW generated attempts; CLI execution only.")
    actions = command.add_subparsers(dest="repeat_action", required=True)
    plan = actions.add_parser("plan")
    plan.add_argument("--pair", action="append", required=True)
    plan.add_argument("--name", required=True)
    plan.add_argument("--attempts", type=int, required=True)
    plan.add_argument("--order", choices=("old,new", "new,old"), required=True)
    plan.add_argument("--max-trials", type=int, required=True)
    plan.add_argument("--total-seconds", type=float, required=True)
    plan.add_argument("--max-concurrency", type=int, default=1)
    for flag in ("--max-tokens", "--max-input-tokens", "--max-output-tokens", "--max-cost-usd"):
        plan.add_argument(flag, help="Unsupported; refused explicitly, not silently ignored.")
    for action in ("show", "run"):
        command = actions.add_parser(action)
        command.add_argument("name")
        if action == "show":
            command.add_argument("--port", type=int)
        else:
            command.add_argument("--trust-plan", required=True)
            command.add_argument("--approve-cost", required=True)


def dispatch(args, store, *, clock=None):
    from .cli import emit
    if args.repeat_action == "plan":
        require(args.max_concurrency == 1, "Only sequential max-concurrency=1 is supported.")
        require(all(getattr(args, key) is None for key in ("max_tokens", "max_input_tokens", "max_output_tokens")),
                "Provider token limits are unsupported by this runner/provider path. Refuse the request; no trial started.")
        require(args.max_cost_usd is None, "Cost/OAuth usage is estimated, not a bill cap. Dollar-cap requests are unsupported; no trial started.")
        value = prepare(store, args.pair, args.name, args.attempts, args.order, args.max_trials, args.total_seconds)
    elif args.repeat_action == "run":
        value = execute(store, args.name, args.trust_plan, args.approve_cost, clock=clock or time.monotonic)
    else:
        review = RepeatReview(store, args.name)
        if args.port is not None:
            from .review import create_server
            with create_server(None, None, args.port, repeat=review) as server:
                print(f"Repeat report: http://127.0.0.1:{server.server_port}", flush=True)
                print("Read-only. No HTTP execution. Stop with Ctrl+C.", flush=True)
                server.serve_forever()
            return 0
        value = review.view()
    emit(value)
    return int(args.repeat_action == "run" and (value["counts"]["fail"] > 0 or value["counts"]["error"] > 0 or value["counts"]["skipped"] > 0))
