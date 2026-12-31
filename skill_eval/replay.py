"""Qualified single-case replay. Planning only reads explicitly selected local files."""

import hashlib
import math
import sys
import tempfile
from pathlib import Path

from . import discovery as installed_discovery
from . import harbor
from .capture import read_selected, safe_path
from .core import Invalid, fingerprint, parse_json, require, save_new_json, shape
from .qualification import QualifiedCases

ENVIRONMENT = "python-3.11-bookworm"
LIMITS = ("Reconstructed context, not exact historical replay. Original environment, model and skill versions "
          "are unavailable or unverified. Passive readiness/planning never run auth, Docker, provider, setup, or skill instructions. "
          "Readiness is an input review, not an execution probe. Selected agent/model availability is not probed. "
          "Pi runs in the container: its model client and task tools share public network access. The verifier has no network.")


def inspect(root, draft_id, spec):
    """Return review evidence plus bounded snapshots; never resolve credentials or run code."""
    issues, files, skills, qualified, discovery = [], {}, {}, None, None
    try:
        shape(spec, ("environment", "context", "source", "requirements", "files", "required_files", "skill", "agent", "model", "job_timeout"), ("pi_oauth", "discovery"))
        require(spec["source"] in ("real", "synthetic"), "Declare the selected case source as real or synthetic; capture does not verify its origin.")
        require(spec["environment"] == ENVIRONMENT and spec["context"] == "reconstructed",
                "Only the reconstructed python-3.11-bookworm environment is supported; original context is unavailable.")
        require(spec["requirements"] == [], "Unsupported environment requirements. Only Python, shell and selected files are supported; no extra task setup.")
        qualified = QualifiedCases(root).load(draft_id)
        require(qualified["gate_eligible"], "A human-approved qualified case is required.")
        require(qualified["proposal"]["check"]["check"]["kind"] in ("contains", "not_contains", "json_equals"),
                "Replay supports deterministic artifact text/JSON checks only.")
        harbor.identifier(spec["agent"])
        require(spec["agent"] in ("pi", "nop"), "Unsupported replay agent. Use scoped Pi with public agent/tool network access, or offline nop for diagnostics; no oracle solution is supplied.")
        require(type(spec.get("pi_oauth", False)) is bool, "Invalid scoped Pi selection.")
        require((spec["agent"] == "pi") == spec.get("pi_oauth", False), "Pi replay requires explicit pi_oauth scoped access; other agents cannot use it.")
        model = spec["model"]
        require(model is None or (isinstance(model, str) and bool(model) and len(model) <= 200 and "\0" not in model), "Invalid model identifier.")
        require(spec["agent"] == "nop" or model is not None, "Select an explicit agent/model.")
        if spec.get("pi_oauth"):
            require(isinstance(model, str) and model.startswith("openai-codex/") and model.split("/", 1)[1],
                    "Scoped Pi replay requires an openai-codex model.")
        timeout = spec["job_timeout"]
        require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 3600, "Select a timeout from more than 0 to 3600 seconds.")
        require(isinstance(spec["files"], list) and 1 <= len(spec["files"]) <= 32, "Select 1–32 required task files.")
        require(isinstance(spec["required_files"], list) and 1 <= len(spec["required_files"]) <= 32, "List required task files explicitly.")
        required = [str(harbor.relative(name)) for name in spec["required_files"]]
        require(len(set(required)) == len(required), "Duplicate required file.")
        for item in spec["files"]:
            shape(item, ("source", "target"))
            name = str(harbor.relative(item["target"]))
            require(name != "answer.txt" and not name.startswith("answer.txt/"), "answer.txt is reserved for newly collected output, not an input.")
            require(name not in files, "Duplicate selected target.")
            raw = read_selected(item["source"], 2 * 1024 * 1024)
            files[name] = (raw, 0o755 if safe_path(item["source"]).stat().st_mode & 0o111 else 0o644)
        require(sum(len(raw) for raw, _mode in files.values()) <= 2 * 1024 * 1024, "Selected files exceed 2 MiB.")
        missing = sorted(set(required) - files.keys())
        require(not missing, "Missing required files: " + ", ".join(missing))
        require(set(files) == set(required), "Select only explicitly required files.")
        for name in files:
            require(not any(parent.as_posix() in files for parent in Path(name).parents if str(parent) != "."), "Selected file paths overlap.")
        if "discovery" in spec:
            discovery = installed_discovery.contract(spec["discovery"])
            require(spec.get("pi_oauth") is True, "Installed discovery requires scoped Pi.")
        if discovery is not None and discovery["mode"] == "baseline":
            require(spec["skill"] is None, "Discovery baseline must have no selected or job-injected skill.")
        else:
            require(isinstance(spec["skill"], str) and bool(spec["skill"].strip()), "Supply a selected skill directory; missing selection is not an empty treatment.")
            skills = harbor.tree(safe_path(spec["skill"]))
            require("SKILL.md" in skills, "Selected skill snapshot needs SKILL.md.")
            skills["SKILL.md"][0].decode("utf-8")
            if discovery is not None:
                installed_discovery.validate_skill(skills, discovery["name"])
    except (Invalid, OSError, UnicodeError) as exc:
        issues.append(str(exc) if isinstance(exc, Invalid) else "Missing, unreadable, or invalid selected file/skill. Supply regular local files.")
    report = {"schema_version": 1, "draft_id": draft_id, "ready": not issues, "issues": issues,
              "historical_replay": "unavailable", "original_versions": "unavailable or unverified",
              "source_basis": "user declaration, not independently verified",
              "warning": LIMITS, "conditions": ["replay"], "trials": 1, "selection": spec,
              "network_policy": {"agent": "public" if isinstance(spec, dict) and spec.get("agent") == "pi" else "no-network", "verifier": "no-network"},
              "qualification_sha256": fingerprint(qualified),
              "files_sha256": {name: hashlib.sha256(raw).hexdigest() for name, (raw, _mode) in files.items()},
              "file_executables": harbor.executables(files),
              "skill_files_sha256": {name: hashlib.sha256(raw).hexdigest() for name, (raw, _mode) in skills.items()},
              "skill_executables": harbor.executables(skills)}
    if discovery is not None:
        report["discovery"] = discovery
        if discovery["mode"] == "baseline":
            report["conditions"] = ["baseline"]
    report["readiness_sha256"] = fingerprint(report)
    return report, files, skills, qualified


def prepare(store, draft_id, spec, name, expected):
    report, files, skills, qualified = inspect(store.root, draft_id, spec)
    require(report["ready"], "Replay is not ready: " + "; ".join(report["issues"]))
    require(expected == report["readiness_sha256"], "Readiness changed. Review selected inputs again.")
    with tempfile.TemporaryDirectory(prefix="replay-", dir=store.root) as temporary:
        suite = Path(temporary)
        task = suite / "task"
        instruction = qualified["proposal"]["task"]["text"] + "\n\nWrite the final UTF-8 artifact to /app/answer.txt. Selected inputs are in /app."
        config = ('version = "1.0"\nartifacts = [{ source = "/app/answer.txt", destination = "answer.txt" }]\n'
                  f'[environment]\nnetwork_mode = "{report["network_policy"]["agent"]}"\ncpus = 1\nmemory_mb = 512\nbuild_timeout_sec = 120\n'
                  '[agent]\ntimeout_sec = 90\n[verifier]\nnetwork_mode = "no-network"\ntimeout_sec = 30\n')
        # The verifier only signals artifact availability. The host evaluates the qualified criterion.
        verifier = ('#!/bin/bash\nset -eu\nmkdir -p /logs/verifier\n'
                    'if test -f /app/answer.txt; then echo \'{"reward":1}\'; else echo \'{"reward":0}\'; fi > /logs/verifier/reward.json\n')
        harbor.copy_blobs({"instruction.md": (instruction.encode(), 0o644), "task.toml": (config.encode(), 0o644),
                           "environment/Dockerfile": (b"FROM python:3.11.14-slim-bookworm\nWORKDIR /app\nCOPY inputs/ /app/\n", 0o644),
                           "tests/test.sh": (verifier.encode(), 0o755),
                           **{"environment/inputs/" + key: value for key, value in files.items()}}, task)
        skill = suite / "selected-skill"
        harbor.copy_blobs(skills, skill)
        harbor.write_new(suite / "benchmark.json", {"schema_version": 1, "sampling": "failure_selected", "tasks": [
            {"id": draft_id, "path": "task", "source": spec["source"], "reward": "reward", "artifact": "answer.txt"}]})
        variants = ["replay=" + str(skill)] if skills else []
        plan = harbor.prepare(store, suite, name, variants, spec["agent"], spec["model"],
                              timeout=spec["job_timeout"], pi_oauth=spec.get("pi_oauth", False),
                              replay={"readiness": report, "qualified_case": qualified})
        seal = harbor.experiment_dir(store, name) / "replay-seal.json"
        save_new_json(seal, {"schema_version": 1, "plan_sha256": fingerprint(plan)})
        seal.chmod(0o400)
        (seal.parent / "experiment.json").chmod(0o400)
    return load_plan(store, name)


def load_plan(store, plan_id):
    """Stable, passive replay loader. Reject changed snapshots or qualification evidence."""
    plan = harbor.load_plan(store, plan_id)
    require("replay" in plan, "Not a replay plan.")
    seal = parse_json(read_selected(harbor.experiment_dir(store, plan_id) / "replay-seal.json"))
    require(seal == {"schema_version": 1, "plan_sha256": fingerprint(plan)}, "Replay plan changed. Create a new plan.")
    harbor.verify_snapshots(store, plan)
    replay = plan["replay"]
    qualified = QualifiedCases(store.root).load(replay["qualified_case"]["draft_id"])
    require(qualified == replay["qualified_case"] and qualified["gate_eligible"], "Qualification changed. Create a new replay plan.")
    report = replay["readiness"]
    require(report["ready"] is True and report["qualification_sha256"] == fingerprint(qualified) and
            report["readiness_sha256"] == fingerprint({k: v for k, v in report.items() if k != "readiness_sha256"}),
            "Replay readiness evidence changed. Create a new plan.")
    return {"schema_version": 1, "plan_id": plan_id, "plan_sha256": fingerprint(plan), "trials": 1,
            "plan": plan, "trial_manifest": [{"case_id": qualified["draft_id"], "condition": plan["conditions"][0]["name"], "attempt": 1,
                                               "run_id": plan["conditions"][0]["run_id"]}],
            "commands": [harbor.command(store, plan, plan["conditions"][0])], "warning": LIMITS}


def clone(store, view, name, repeat_id):
    """Copy approved sealed snapshots, never the original host selections."""
    import copy
    plan = copy.deepcopy(view["plan"])
    source = harbor.experiment_dir(store, plan["experiment_id"])
    target = harbor.experiment_dir(store, name)
    condition = plan["conditions"][0]
    run_id = harbor.identifier(name + "-" + condition["name"])
    require(not target.exists() and not (store.runs / run_id).exists(), "Repeat trial ID already exists.")
    target.mkdir(mode=0o700)
    harbor.copy_blobs(harbor.tree(source / "tasks"), target / "tasks")
    harbor.copy_blobs(harbor.tree(source / "skills"), target / "skills")
    plan.update(experiment_id=name, created_at=harbor.now(), repeat_id=repeat_id)
    condition["run_id"] = run_id
    store.reserve(run_id)
    save_new_json(target / "experiment.json", plan)
    save_new_json(target / "replay-seal.json", {"schema_version": 1, "plan_sha256": fingerprint(plan)})
    (target / "experiment.json").chmod(0o400)
    (target / "replay-seal.json").chmod(0o400)
    return load_plan(store, name)


class ReplayReview:
    """Read-only HTTP state. It has no command execution or mutation method."""

    def __init__(self, store, *, draft_id=None, selection=None, plan_id=None):
        self.store, self.draft_id, self.selection, self.plan_id = store, draft_id, selection, plan_id
        self.view()

    def view(self):
        if self.plan_id is not None:
            return load_plan(self.store, self.plan_id)
        return inspect(self.store.root, self.draft_id, self.selection)[0]


def configure(commands):
    command = commands.add_parser("replay", help="Review and replay one approved qualified case through Harbor.")
    actions = command.add_subparsers(dest="replay_action", required=True)
    for action in ("readiness", "plan"):
        command = actions.add_parser(action, help="Passive selected-input review; no auth or execution.")
        command.add_argument("draft_id")
        command.add_argument("selection", help="Explicit environment, required files, skill, agent/model JSON.")
        if action == "readiness":
            command.add_argument("--port", type=int, help="Read-only local browser review.")
        if action == "plan":
            command.add_argument("--name", required=True)
            command.add_argument("--expect-readiness", required=True)
    for action in ("show", "run"):
        command = actions.add_parser(action, help="Inspect a replay plan." if action == "show" else "Execute exactly the reviewed plan through Harbor.")
        command.add_argument("plan_id")
        if action == "show":
            command.add_argument("--port", type=int, help="Read-only local browser plan review.")
        if action == "run":
            command.add_argument("--trust-plan", help="Explicitly trust task, environment and skill code for this plan SHA-256.")
            command.add_argument("--approve-cost", help="Explicitly approve model costs for this same plan SHA-256.")


def dispatch(args, store):
    from .cli import emit
    if args.replay_action in ("readiness", "show") and args.port is not None:
        from .review import create_server
        review = (ReplayReview(store, plan_id=args.plan_id) if args.replay_action == "show" else
                  ReplayReview(store, draft_id=args.draft_id, selection=parse_json(read_selected(args.selection, 65536))))
        with create_server(None, None, args.port, replay=review) as server:
            print(f"Replay review: http://127.0.0.1:{server.server_port}", flush=True)
            print("Read-only. Stop with Ctrl+C. Execution is available only through the CLI with two plan-bound approvals.", flush=True)
            server.serve_forever()
        return 0
    if args.replay_action in ("show", "run"):
        view = load_plan(store, args.plan_id)
        if args.replay_action == "show":
            emit(view)
            return 0
        require(args.trust_plan == view["plan_sha256"] and args.approve_cost == view["plan_sha256"],
                "Execution needs --trust-plan SHA256 AND --approve-cost SHA256 for this exact plan.")
        print("CAUTION: Trusted Harbor/Docker and skill code execution; selected models can spend money.", file=sys.stderr)
        runs = harbor.execute(store, view["plan"])
        from .cli import check_exit
        from .core import summarize
        emit({"plan_sha256": view["plan_sha256"], "run": summarize(runs[0], store.labels(runs[0])), "warning": LIMITS})
        return check_exit(runs[0])
    spec = parse_json(read_selected(args.selection, 65536))
    if args.replay_action == "plan":
        emit(prepare(store, args.draft_id, spec, args.name, args.expect_readiness))
        return 0
    report, _files, _skills, _qualified = inspect(store.root, args.draft_id, spec)
    emit(report)
    return 0 if report["ready"] else 1
