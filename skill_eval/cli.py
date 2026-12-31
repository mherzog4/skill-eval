"""Command-line entry point."""

import argparse
import json
import math
import sqlite3
import sys
import uuid
from pathlib import Path

from .core import (
    Invalid,
    Store,
    build_run,
    calibrate,
    compare,
    dataset,
    fingerprint,
    imported,
    metadata,
    read_json,
    require,
    skill_snapshot,
    summarize,
)
from .runner import command_metadata, run_command

DEMO = Path(__file__).parent / "demo_data"


def emit(value):
    print(json.dumps(value, indent=2, ensure_ascii=True, allow_nan=False))


def check_exit(run):
    statuses = {record["evaluation"]["status"] for record in run["records"]}
    return 1 if statuses & {"fail", "error"} else 3 if "unchecked" in statuses else 0


def execute(store, run_id, skill, data, argv, timeout, meta):
    require(math.isfinite(timeout) and 0 < timeout <= 300, "Use a timeout of more than 0 and at most 300 seconds.")
    store.reserve(run_id)
    rows = {}
    for case in data["cases"]:
        rows[case["id"]] = run_command(argv, {"schema_version": 1, "skill": skill, "case": case}, timeout)
    run = build_run(run_id, skill, data, rows, command_metadata(argv, timeout), meta)
    store.save(run)
    return run


def parser():
    root = argparse.ArgumentParser(description="Evaluate observed skill behavior with local runs and human review.")
    root.add_argument("--store", default=".skill-eval", help="Local data directory (default: .skill-eval).")
    commands = root.add_subparsers(dest="action", required=True)
    from .harbor import configure
    configure(commands)
    from .capture import configure as configure_capture
    configure_capture(commands)
    from .qualification import configure as configure_qualification
    configure_qualification(commands)
    from .replay import configure as configure_replay
    configure_replay(commands)
    from .comparison import configure as configure_comparison
    configure_comparison(commands)
    from .suite import configure as configure_suite
    configure_suite(commands)
    from .repeat import configure as configure_repeat
    configure_repeat(commands)
    from .gate import configure as configure_gate
    configure_gate(commands)
    demo = commands.add_parser("demo", help="Run the bundled synthetic demo. No API key is needed.")
    demo.add_argument("--prefix", default=None, help="Run ID prefix. Existing IDs are never replaced.")
    for action in ("import", "run"):
        command = commands.add_parser(action, help="Import JSON results." if action == "import" else "Execute a trusted argv adapter.")
        command.add_argument("skill", help="Skill folder or SKILL.md. Never executed by this tool.")
        command.add_argument("cases", help="Dataset JSON file.")
        if action == "import":
            command.add_argument("results", help="Agent results JSON file.")
        command.add_argument("--run-id", default=None)
        command.add_argument("--skill-version", default=None)
        command.add_argument("--metadata", help="JSON file with model, runner, or other run metadata.")
        if action == "run":
            command.add_argument("--trust-command", action="store_true", help="Allow local code execution. This is not a sandbox.")
            command.add_argument("--timeout", type=float, default=30)
            command.add_argument("--command", nargs=argparse.REMAINDER, required=True, help="Explicit argv. Put this option last. Never put secrets here.")
    for action in ("report", "check", "labels", "review", "label"):
        command = commands.add_parser(action)
        command.add_argument("run_id")
        if action == "review":
            command.add_argument("--port", type=int, default=8765)
        if action == "label":
            command.add_argument("case_id")
            command.add_argument("--verdict", choices=("pass", "fail", "unreviewed"), required=True)
            command.add_argument("--note", default="")
            command.add_argument("--category", action="append", default=[])
            command.add_argument("--revision", type=int, default=0, help="Expected label revision. Use labels to read it.")
    command = commands.add_parser("compare")
    command.add_argument("before")
    command.add_argument("after")
    command.add_argument("--ci", action="store_true", help="Fail on regressions. Return 3 for incomplete comparisons.")
    command = commands.add_parser("calibrate", help="Compare supplied judge predictions with supplied human labels.")
    command.add_argument("humans")
    command.add_argument("predictions")
    command.add_argument("--split", choices=("train", "dev", "test"), default="dev")
    return root


def main(argv=None, *, clock=None):
    args = parser().parse_args(argv)
    try:
        if args.action == "calibrate":
            emit(calibrate(read_json(args.humans), read_json(args.predictions), args.split))
            return 0
        if args.action == "qualify":
            from .qualification import dispatch as dispatch_qualification
            return dispatch_qualification(args)
        if args.action in ("capture", "draft"):
            from .capture import dispatch
            return dispatch(args)
        if args.action in ("replay", "comparison", "suite", "repeat", "gate"):
            from .capture import safe_path
            safe_path(args.store)
        store = Store(args.store)
        if args.action == "repeat":
            from .repeat import dispatch as dispatch_repeat
            return dispatch_repeat(args, store, clock=clock)
        if args.action == "gate":
            from .gate import dispatch as dispatch_gate
            return dispatch_gate(args, store)
        if args.action == "replay":
            from .replay import dispatch as dispatch_replay
            return dispatch_replay(args, store)
        if args.action == "suite":
            from .suite import dispatch as dispatch_suite
            return dispatch_suite(args, store)
        if args.action == "comparison":
            from .comparison import dispatch as dispatch_comparison
            return dispatch_comparison(args, store)
        if args.action == "harbor":
            from .harbor import dispatch
            return dispatch(args, store)
        if args.action == "demo":
            prefix = args.prefix or "demo-" + uuid.uuid4().hex[:8]
            data = dataset(read_json(DEMO / "cases.json"))
            skill = skill_snapshot(DEMO / "SKILL.md", "synthetic-demo-v1")
            # Reserve neither ID if either already exists, before the first adapter runs.
            for suffix in ("before", "after"):
                require(not (store.runs / f"{prefix}-{suffix}").exists(), "Demo ID already exists. Use a new prefix.")
            runs = [execute(store, f"{prefix}-{mode}", skill, data,
                            [sys.executable, "-m", "skill_eval.demo_runner", "--mode", mode], 5,
                            {"model": "none", "fixture": "synthetic"}) for mode in ("before", "after")]
            emit({"before": summarize(runs[0], {}), "after": summarize(runs[1], {}), "comparison": compare(*runs)})
            return 0
        if args.action in ("run", "import"):
            data = dataset(read_json(args.cases))
            skill = skill_snapshot(args.skill, args.skill_version)
            meta = metadata(read_json(args.metadata)) if args.metadata else {}
            run_id = args.run_id or "run-" + uuid.uuid4().hex
            if args.action == "run":
                require(args.trust_command, "Command execution needs --trust-command. Imported results never execute code.")
                print("CAUTION: This command runs trusted local code with your permissions. It is not a sandbox. Do not put secrets in argv.", file=sys.stderr)
                run = execute(store, run_id, skill, data, args.command, args.timeout, meta)
            else:
                rows, agent_meta = imported(read_json(args.results), data["cases"])
                require(not (meta.keys() & agent_meta.keys()), "Run metadata keys conflict with imported metadata.")
                store.reserve(run_id)
                run = build_run(run_id, skill, data, rows, {"kind": "import"}, {**agent_meta, **meta})
                store.save(run)
            emit(summarize(run, {}))
            return check_exit(run)
        if args.action == "compare":
            diff = compare(store.load(args.before), store.load(args.after))
            emit(diff)
            if args.ci:
                if diff["regressions"] or any(c["before"] == "pass" and c["after"] in ("fail", "error") for c in diff["criterion_changes"]):
                    return 1
                if (not diff["matched_denominator"] or diff["dataset_changed"] or
                        any(t["before"] == "unchecked" or t["after"] == "unchecked" for t in diff["transitions"])):
                    return 3
            return 0
        run = store.load(args.run_id)
        if args.action == "label":
            emit(store.label(run, args.case_id, {"verdict": None if args.verdict == "unreviewed" else args.verdict,
                                               "note": args.note, "categories": args.category, "revision": args.revision}))
        elif args.action == "labels":
            emit({"schema_version": 1, "run_id": run["run_id"], "artifact_sha256": fingerprint(run), "labels": store.labels(run)})
        elif args.action == "review":
            from .review import serve
            serve(store, run, args.port)
        else:
            emit(summarize(run, store.labels(run)))
            return check_exit(run) if args.action == "check" else 0
        return 0
    except (Invalid, OSError, sqlite3.Error, ValueError, TypeError, RecursionError) as exc:
        if isinstance(exc, Invalid):
            message = str(exc)
        else:
            message = "Cannot complete the operation. Check the input schema and local file permissions."
        print(f"Error: {message}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
