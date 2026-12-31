"""Skill comparisons on Harbor's local Docker backend. No Harbor SDK dependency."""

import hashlib
import json
import math
import shutil
import sys
import time
import tomllib
import uuid
from datetime import datetime
from itertools import islice
from pathlib import Path, PurePosixPath

from .core import (
    MAX_TEXT,
    Invalid,
    artifact_json,
    build_run,
    compare,
    dataset,
    fingerprint,
    identifier,
    metadata,
    now,
    read_json,
    require,
    result,
    save_new_json,
    shape,
    skill_snapshot,
    summarize,
    text,
    validate_provenance,
    validate_skill,
    versioned,
)
from .diagnostics import (
    NATIVE_EXCEPTIONS,
    DiagnosticError,
    diagnostic,
    error_result,
    process_failure,
)
from .runner import run_process

HARBOR_VERSION = "0.18.0"
HARBOR_ARGV = ["uv", "tool", "run", "--python", "3.13", "--from", f"harbor=={HARBOR_VERSION}", "harbor"]
FIXTURE = Path(__file__).parent / "harbor_data"
WARNING = ("The baseline has no job-injected skill. Keep task images free of bundled or native skills. "
           "One trial per task is a diagnostic comparison, not a causal or production estimate.")


def relative(value):
    text(value, "relative path", 1000)
    require(bool(value) and not any(c in value for c in ("\\", ":", "\0")) and
            not value.startswith("/") and all(part not in ("", ".", "..") for part in value.split("/")),
            "Use a relative path without empty, dot, or parent components.")
    return PurePosixPath(value)


def local_file(root, name):
    path = Path(root)
    require(not path.is_symlink(), "Symlinks are not supported in benchmark data.")
    for part in relative(name).parts:
        path /= part
        require(not path.is_symlink(), "Symlinks are not supported in benchmark data.")
    return path


def read_text(root, name, limit=MAX_TEXT):
    path = local_file(root, name)
    require(path.is_file(), "Expected a regular benchmark file.")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "Benchmark text exceeds its size limit.")
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise Invalid("Benchmark text must use UTF-8.") from exc


def tree(folder):
    folder = Path(folder)
    require(folder.is_dir() and not folder.is_symlink(), "Supply a regular benchmark directory.")
    files = list(islice(folder.rglob("*"), 257))
    require(len(files) <= 256, "Benchmark directory exceeds 256 entries.")
    blobs, size = {}, 0
    for file in sorted(files):
        require(not file.is_symlink(), "Benchmark symlinks are not supported.")
        if file.is_dir():
            continue
        require(file.is_file(), "Benchmark entries must be regular files.")
        name = file.relative_to(folder).as_posix()
        relative(name)
        with file.open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        size += len(raw)
        require(size <= 2 * 1024 * 1024, "Each task or skill folder is limited to 2 MiB.")
        blobs[name] = (raw, 0o755 if file.stat().st_mode & 0o111 else 0o644)
    return blobs


def executables(blobs):
    return sorted(name for name, (_raw, mode) in blobs.items() if mode & 0o111)


def copy_blobs(blobs, destination):
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    for name, (raw, mode) in blobs.items():
        file = destination / relative(name)
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as stream:
            stream.write(raw)
        file.chmod(mode)


def write_new(path, value):
    raw = artifact_json(value)
    with path.open("xb") as stream:
        stream.write(raw)


def experiment_dir(store, experiment_id):
    root = store.root / "experiments"
    require(not root.is_symlink(), "Experiments directory cannot be a symlink.")
    root.mkdir(exist_ok=True, mode=0o700)
    path = root / identifier(experiment_id)
    require(not path.is_symlink(), "Experiment directory cannot be a symlink.")
    return path


def command(store, plan, condition, *, jobs_dir=None):
    from .pi_oauth import AGENT_IMPORT, ENVIRONMENT_IMPORT
    root = experiment_dir(store, plan["experiment_id"])
    agent = AGENT_IMPORT if plan.get("pi_oauth") else plan["agent"]
    environment = ENVIRONMENT_IMPORT if plan.get("pi_oauth") else "docker"
    argv = [*HARBOR_ARGV, "run", "--path", str(root / "tasks"), "--agent=" + agent,
            "--env=" + environment, "--n-concurrent=" + str(plan["concurrency"]), "--n-attempts=1", "--max-retries=0",
            "--jobs-dir", str(jobs_dir if jobs_dir is not None else root / "jobs"), "--job-name=" + condition["name"], "--quiet"]
    if plan["model"] is not None:
        argv.append("--model=" + plan["model"])
    if condition["skill"] is not None:
        argv.extend(["--skill", str(root / "skills" / condition["name"] / condition["skill_dir"])])
    return argv


def prepare(store, suite, experiment_id, variants, agent, model, concurrency=1, timeout=600, pi_oauth=False, *, replay=None):
    identifier(agent)
    require(type(pi_oauth) is bool, "Invalid Pi OAuth selection.")
    if pi_oauth:
        require(agent == "pi" and isinstance(model, str) and model.startswith("openai-codex/") and model.split("/", 1)[1],
                "Use --pi-oauth with --agent pi and an openai-codex model.")
        require(concurrency == 1, "Scoped Pi OAuth currently requires sequential trials.")
    require(type(concurrency) is int and 1 <= concurrency <= 8, "Use 1–8 concurrent Harbor trials.")
    require(math.isfinite(timeout) and 0 < timeout <= 3600, "Use a job timeout of more than 0 and at most 3600 seconds.")
    if model is not None:
        require(bool(text(model, "model version", 200)) and "\0" not in model, "Supply a model version without credentials.")
    require(agent in ("oracle", "nop") or model is not None, "Supply --model for a model-backed agent.")
    if replay is not None:
        shape(replay, ("readiness", "qualified_case"))
    baseline = replay is not None and replay["readiness"].get("discovery", {}).get("mode") == "baseline"
    require(isinstance(variants, list) and (len(variants) == 0 if baseline else 1 <= len(variants) <= 8), "Supply explicit skill variants, or an empty discovery baseline.")
    if replay is not None:
        require((baseline or (len(variants) == 1 and variants[0].startswith("replay="))) and concurrency == 1,
                "Replay requires exactly one explicit replay condition.")
    sources = {}
    for variant in variants:
        name, separator, path = variant.partition("=")
        identifier(name)
        require(separator and path and name != "baseline" and name not in sources, "Use unique NAME=PATH variants. baseline is reserved.")
        source = Path(path)
        require(not source.is_symlink(), "Skill symlinks are not supported.")
        folder = source if source.is_dir() else source.parent
        identifier(folder.name)
        if source.is_dir():
            blobs = tree(source)
        else:
            require(source.name == "SKILL.md", "Supply a skill folder or SKILL.md.")
            raw = read_text(folder, "SKILL.md", 2 * 1024 * 1024).encode()
            blobs = {"SKILL.md": (raw, 0o755 if source.stat().st_mode & 0o111 else 0o644)}
        require("SKILL.md" in blobs, "Variant needs a SKILL.md file.")
        sources[name] = (folder.name, blobs)
    suite = Path(suite)
    require(suite.is_dir() and not suite.is_symlink(), "Supply a benchmark directory.")
    manifest = read_json(local_file(suite, "benchmark.json"))
    versioned(manifest, ("sampling", "tasks"))
    require(isinstance(manifest["tasks"], list) and 0 < len(manifest["tasks"]) <= 100, "Supply 1–100 Harbor tasks.")
    cases, task_blobs, artifacts = [], {}, {}
    for task in manifest["tasks"]:
        shape(task, ("id", "path", "source", "reward", "artifact"), ("metadata",))
        case_id = identifier(task["id"])
        require(case_id not in task_blobs, "Duplicate benchmark task ID.")
        blobs = tree(local_file(suite, task["path"]))
        require("instruction.md" in blobs and "task.toml" in blobs, "Each task needs instruction.md and task.toml.")
        require([name for name in blobs if PurePosixPath(name).name == "task.toml"] == ["task.toml"], "Nested Harbor tasks are not supported.")
        try:
            config = tomllib.loads(blobs["task.toml"][0].decode("utf-8"))
            instruction = blobs["instruction.md"][0].decode("utf-8")
        except (UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise Invalid("Invalid task text or TOML.") from exc
        require(not config.get("steps"), "Multi-step Harbor tasks are not supported in this bridge yet.")
        environment = config.get("environment", {})
        require(isinstance(environment, dict), "Task environment must be a TOML table.")
        require(not environment.get("skills_dir"), "Remove bundled task skills for a no-injected-skill comparison.")
        relative(task["artifact"])
        hashes = {name: hashlib.sha256(raw).hexdigest() for name, (raw, _mode) in blobs.items()}
        cases.append({"id": case_id, "input": {"instruction": instruction, "task_files_sha256": hashes,
                                             "task_executable_files": executables(blobs), "artifact": task["artifact"]},
                      "source": task["source"], "metadata": metadata(task.get("metadata", {})),
                      "checks": [{"id": "task-verifier", "kind": "harbor_reward", "reward": task["reward"]}]})
        task_blobs[case_id] = blobs
        artifacts[case_id] = task["artifact"]
    data = dataset({"schema_version": 1, "sampling": manifest["sampling"], "cases": cases})
    root = experiment_dir(store, experiment_id)
    names = ["baseline"] if baseline else list(sources) if replay is not None else ["baseline", *sources]
    for name in names:
        run_id = identifier(experiment_id + "-" + name)
        require(not (store.runs / run_id).exists(), "An experiment run ID already exists.")
    try:
        root.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise Invalid("Experiment ID already exists. Choose a new ID.") from exc
    for case_id, blobs in task_blobs.items():
        copy_blobs(blobs, root / "tasks" / case_id)
    conditions = [{"name": "baseline", "run_id": experiment_id + "-baseline", "skill": None,
                   "skill_dir": None, "skill_executable_files": []}]
    if replay is not None:
        require(len(data["cases"]) == 1, "Replay requires exactly one case.")
        data["cases"][0]["checks"] = [replay["qualified_case"]["proposal"]["check"]["check"]]
        data = dataset(data)
        conditions = []
        if baseline:
            (root / "skills").mkdir(mode=0o700)
            conditions = [{"name": "baseline", "run_id": experiment_id + "-baseline", "skill": None,
                           "skill_dir": None, "skill_executable_files": []}]
    for name, (folder_name, blobs) in sources.items():
        target = root / "skills" / name / folder_name
        copy_blobs(blobs, target)
        conditions.append({"name": name, "run_id": experiment_id + "-" + name,
                           "skill": skill_snapshot(target), "skill_dir": folder_name,
                           "skill_executable_files": executables(blobs)})
    for condition in conditions:
        metadata({"experiment_id": experiment_id, "condition": condition["name"],
                  "skill_executable_files": condition["skill_executable_files"], "warning": WARNING})
        store.reserve(condition["run_id"])
    plan = {"schema_version": 1, "experiment_id": experiment_id, "created_at": now(), "harbor_version": HARBOR_VERSION,
            "agent": agent, "model": model, "concurrency": concurrency, "job_timeout": timeout,
            "dataset": data, "dataset_sha256": fingerprint(data), "artifacts": artifacts, "conditions": conditions}
    if replay is not None:
        plan["replay"] = replay
    if pi_oauth:
        plan["pi_oauth"] = True
    write_new(root / "experiment.json", plan)
    return plan


def load_plan(store, experiment_id):
    root = experiment_dir(store, experiment_id)
    plan = read_json(local_file(root, "experiment.json"))
    versioned(plan, ("experiment_id", "created_at", "harbor_version", "agent", "model", "concurrency", "job_timeout",
                    "dataset", "dataset_sha256", "artifacts", "conditions"), ("pi_oauth", "replay", "repeat_id"))
    require(type(plan.get("pi_oauth", False)) is bool, "Invalid stored Pi OAuth selection.")
    if plan.get("pi_oauth"):
        require(plan["agent"] == "pi" and isinstance(plan["model"], str) and plan["model"].startswith("openai-codex/")
                and plan["model"].split("/", 1)[1] and plan["concurrency"] == 1, "Invalid scoped Pi OAuth plan.")
    require(plan["experiment_id"] == experiment_id and plan["harbor_version"] == HARBOR_VERSION, "Experiment ID or Harbor version mismatch.")
    data = dataset(plan["dataset"])
    require(fingerprint(data) == plan["dataset_sha256"], "Experiment dataset fingerprint mismatch.")
    require(isinstance(plan["artifacts"], dict) and set(plan["artifacts"]) == {c["id"] for c in data["cases"]}, "Artifact map does not match the cases.")
    for case in data["cases"]:
        shape(case["input"], ("instruction", "task_files_sha256", "task_executable_files", "artifact"))
        text(case["input"]["instruction"], "task instruction")
        require(isinstance(case["input"]["task_files_sha256"], dict), "Invalid task file manifest.")
        artifact = plan["artifacts"][case["id"]]
        relative(artifact)
        require(artifact == case["input"]["artifact"], "Artifact selection does not match the case fingerprint.")
        if "replay" in plan:
            shape(plan["replay"], ("readiness", "qualified_case"))
            qualified = plan["replay"]["qualified_case"]
            require(qualified.get("gate_eligible") is True and case["id"] == qualified["draft_id"] and
                    case["checks"] == [qualified["proposal"]["check"]["check"]] and
                    case["checks"][0]["kind"] in ("contains", "not_contains", "json_equals"),
                    "Replay must retain the original qualified artifact criterion.")
        else:
            require(len(case["checks"]) == 1 and case["checks"][0]["kind"] == "harbor_reward", "Expected one Harbor verifier criterion per task.")
    require(type(plan["concurrency"]) is int and 1 <= plan["concurrency"] <= 8, "Invalid experiment concurrency.")
    timeout = plan["job_timeout"]
    require(type(timeout) in (int, float) and math.isfinite(timeout) and 0 < timeout <= 3600, "Invalid experiment timeout.")
    replay = "replay" in plan
    if "repeat_id" in plan:
        identifier(plan["repeat_id"])
        require(replay, "Repeat trials require a sealed replay.")
    require(isinstance(plan["conditions"], list) and
            (len(plan["conditions"]) == 1 if replay else 2 <= len(plan["conditions"]) <= 9), "Invalid experiment conditions.")
    if replay:
        require(len(data["cases"]) == 1 and plan["concurrency"] == 1, "Replay requires one case and one trial.")
    names = set()
    for condition in plan["conditions"]:
        shape(condition, ("name", "run_id", "skill", "skill_dir", "skill_executable_files"))
        name = identifier(condition["name"])
        require(name not in names and condition["run_id"] == identifier(experiment_id + "-" + name), "Duplicate condition or invalid run ID.")
        names.add(name)
        require(isinstance(condition["skill_executable_files"], list), "Invalid skill executable manifest.")
        if condition["skill"] is not None:
            identifier(condition["skill_dir"])
            validate_skill(condition["skill"])
        else:
            require(name == "baseline" and condition["skill_dir"] is None and not condition["skill_executable_files"], "Only the baseline can omit a skill.")
        validate_provenance(build_run(condition["run_id"], condition["skill"], data, {}, runner_info(plan, condition), {}))
    baseline = replay and plan["replay"]["readiness"].get("discovery", {}).get("mode") == "baseline"
    require(plan["conditions"][0]["name"] == ("replay" if replay and not baseline else "baseline"),
            "The first condition must be the baseline, or the sole explicit replay condition.")
    return plan


def runner_info(plan, condition):
    runner = {"kind": "harbor", "version": HARBOR_VERSION, "experiment_id": plan["experiment_id"],
              "condition": condition["name"], "agent": plan["agent"], "model": plan["model"]}
    if plan.get("pi_oauth"):
        runner["pi_sdk"] = {"version": "1.7.0", "thinking": "low", "auth": "scoped-oauth", "timeout_seconds": 90}
    return runner


def verify_snapshots(store, plan):
    root = experiment_dir(store, plan["experiment_id"])
    entries = list(islice(local_file(root, "tasks").iterdir(), 102))
    require({entry.name for entry in entries} == {case["id"] for case in plan["dataset"]["cases"]}
            and all(entry.is_dir() and not entry.is_symlink() for entry in entries),
            "The task snapshot root must contain only the declared task directories.")
    for case in plan["dataset"]["cases"]:
        blobs = tree(local_file(root, "tasks/" + case["id"]))
        hashes = {name: hashlib.sha256(raw).hexdigest() for name, (raw, _mode) in blobs.items()}
        require(hashes == case["input"]["task_files_sha256"] and executables(blobs) == case["input"]["task_executable_files"],
                "A task snapshot changed. Refuse to compare changed inputs.")
        require(blobs.get("instruction.md", (b"", 0))[0].decode("utf-8") == case["input"]["instruction"], "Task instruction does not match its snapshot.")
    for condition in plan["conditions"]:
        if condition["skill"] is not None:
            path = local_file(root, "skills/" + condition["name"] + "/" + condition["skill_dir"])
            require(skill_snapshot(path) == condition["skill"] and executables(tree(path)) == condition["skill_executable_files"],
                    "A skill snapshot changed. Use a new experiment.")


def pi_summary(native):
    context = native.get("agent_result")
    require(isinstance(context, dict) and isinstance(context.get("metadata"), dict), "Missing Pi execution summary.")
    summary = context["metadata"].get("pi")
    if isinstance(summary, dict) and summary.get("failure_code") in ("access_expired", "discovery_unavailable"):
        raise DiagnosticError(summary["failure_code"])
    shape(summary, ("ok", "input_tokens", "output_tokens", "cache_tokens", "cost_usd", "skill_files_read", "tool_calls", "stop_reason", "thinking"), ("discovery",))
    require(summary["ok"] is True and summary["stop_reason"] == "stop" and summary["thinking"] == "low", "Pi did not finish successfully.")
    for key in ("input_tokens", "output_tokens", "cache_tokens"):
        require(type(summary[key]) is int and 0 <= summary[key] <= 10**9, "Invalid Pi usage count.")
    cost = summary["cost_usd"]
    require(type(cost) in (int, float) and math.isfinite(cost) and cost >= 0, "Invalid Pi cost estimate.")
    reads = summary["skill_files_read"]
    require(isinstance(reads, list) and len(reads) <= 64, "Invalid Pi skill reads.")
    for path in reads:
        require(isinstance(path, str) and path.startswith(("/harbor/skills/", "/skill-eval-installed/skills/")) and len(path) <= 1000
                and ".." not in PurePosixPath(path).parts and not any(ord(c) < 32 for c in path), "Invalid Pi skill path.")
    calls = summary["tool_calls"]
    require(isinstance(calls, dict) and set(calls) <= {"read", "bash", "edit", "write"}
            and all(type(count) is int and 0 <= count <= 1000 for count in calls.values()), "Invalid Pi tool counts.")
    if "discovery" in summary:
        from .discovery import validate_observation
        validate_observation(summary["discovery"], reads)
    return summary


def trial_result(store, plan, condition, trial, case):
    native = read_json(local_file(trial, "result.json"))
    require(isinstance(native, dict) and native.get("task_name") == case["id"] and native.get("trial_name") == trial.name, "Harbor trial identity mismatch.")
    require(isinstance(native.get("finished_at"), str), "Harbor trial did not finish.")
    text(native["finished_at"], "Harbor completion time", 100)
    if native.get("started_at") is not None:
        text(native["started_at"], "Harbor start time", 100)
    try:
        datetime.fromisoformat(native["finished_at"])
    except ValueError as exc:
        raise Invalid("Invalid Harbor completion time.") from exc
    config = native.get("config", {})
    expected = experiment_dir(store, plan["experiment_id"]) / "tasks" / case["id"]
    require(isinstance(config, dict) and isinstance(config.get("task"), dict) and
            config["task"].get("path") == str(expected), "Harbor trial task does not match its snapshot.")
    agent = config.get("agent", {})
    from .pi_oauth import AGENT_IMPORT
    expected_agent = AGENT_IMPORT if plan.get("pi_oauth") else plan["agent"]
    require(isinstance(agent, dict) and agent.get("name") == expected_agent and agent.get("import_path") is None
            and agent.get("model_name") == plan["model"], "Harbor trial agent/model mismatch.")
    expected_skills = [] if condition["skill"] is None else [str(experiment_dir(store, plan["experiment_id"]) / "skills" / condition["name"] / condition["skill_dir"])]
    require(agent.get("skills", []) == expected_skills, "Harbor trial skills do not match the condition.")
    context = native.get("agent_result")
    if plan.get("pi_oauth") and isinstance(context, dict):
        pi = context.get("metadata", {}).get("pi") if isinstance(context.get("metadata"), dict) else None
        if isinstance(pi, dict) and pi.get("failure_code") in ("access_expired", "discovery_unavailable"):
            raise DiagnosticError(pi["failure_code"])
    exception = native.get("exception_info")
    if exception is not None:
        kind = exception.get("exception_type") if isinstance(exception, dict) else None
        raise DiagnosticError(NATIVE_EXCEPTIONS.get(kind, "unknown") if isinstance(kind, str) else "unknown")
    require("exception_info" in native, "Harbor trial has no completion evidence.")
    if native.get("reward_valid", True) is not True:
        raise DiagnosticError("invalid_reward")
    if local_file(trial, "agent/exit-code.txt").exists():
        require(read_text(trial, "agent/exit-code.txt", 100).strip() == "0", "Harbor agent exited unsuccessfully.")
    verifier = native.get("verifier_result")
    if not isinstance(verifier, dict) or not isinstance(verifier.get("rewards"), dict):
        raise DiagnosticError("invalid_reward")
    key = "reward" if "replay" in plan else case["checks"][0]["reward"]
    reward = verifier["rewards"].get(key)
    if not (type(reward) in (int, float) and math.isfinite(reward) and reward in (0, 1)):
        raise DiagnosticError("invalid_reward")
    if "replay" in plan and reward != 1:
        raise DiagnosticError("missing_output")
    artifact = "artifacts/" + plan["artifacts"][case["id"]]
    if not local_file(trial, artifact).exists():
        raise DiagnosticError("missing_output")
    output = read_text(trial, artifact)
    info = native.get("agent_info")
    if info is None:
        info = {}
    require(isinstance(info, dict), "Invalid Harbor agent information.")
    agent_info = {key: text(info[key], "agent " + key, 200) for key in ("name", "version") if key in info}
    model_info = info.get("model_info")
    if model_info is not None:
        require(isinstance(model_info, dict), "Invalid Harbor model information.")
        agent_info["model_info"] = {key: text(model_info[key], "model " + key, 200)
                                     for key in ("name", "provider") if model_info.get(key) is not None}
    harbor = {"trial_name": trial.name, "trial_result_sha256": fingerprint(native),
              "rewards": {key: reward}, "agent_info": agent_info,
              "started_at": native.get("started_at"), "finished_at": native["finished_at"]}
    if plan.get("pi_oauth"):
        harbor["pi_sdk"] = pi_summary(native)
        observation = harbor["pi_sdk"].get("discovery")
        selected = plan.get("replay", {}).get("readiness", {}).get("discovery")
        if observation is not None and selected is not None:
            from .discovery import validate_observation
            validate_observation(observation, harbor["pi_sdk"]["skill_files_read"], selected, condition["skill"])
    return result({"case_id": case["id"], "status": "ok", "output": output, "steps": [], "metadata": {"harbor": harbor}})


def condition_run(store, plan, condition, failure=None):
    root = experiment_dir(store, plan["experiment_id"])
    rows = {}
    if failure is None:
        job = local_file(root, "jobs/" + condition["name"])
        trials = list(islice(job.iterdir(), 202)) if job.is_dir() else []
        require(len(trials) <= 201, "Too many Harbor trial entries.")
        cases = {case["id"]: case for case in plan["dataset"]["cases"]}
        for trial in trials:
            require(not trial.is_symlink(), "Harbor result symlinks are not supported.")
            if not trial.is_dir():
                continue
            native = read_json(local_file(trial, "result.json"))
            require(isinstance(native, dict) and native.get("task_name") in cases, "Unknown Harbor trial task.")
            case_id = native["task_name"]
            require(case_id not in rows, "Multiple trials for one task are not supported. Use one attempt.")
            try:
                rows[case_id] = trial_result(store, plan, condition, trial, cases[case_id])
            except DiagnosticError as exc:
                rows[case_id] = error_result(case_id, exc.code)
            except (Invalid, OSError):
                rows[case_id] = error_result(case_id, "unknown")
    else:
        rows = {case["id"]: error_result(case["id"], failure) for case in plan["dataset"]["cases"]}
    run = build_run(condition["run_id"], condition["skill"], plan["dataset"], rows, runner_info(plan, condition),
                    {"experiment_id": plan["experiment_id"], "condition": condition["name"],
                     "skill_executable_files": condition["skill_executable_files"],
                     "warning": plan["replay"]["readiness"]["warning"] if "replay" in plan else WARNING,
                     **({"replay_plan_sha256": fingerprint(plan),
                         "qualification_sha256": plan["replay"]["readiness"]["qualification_sha256"]} if "replay" in plan else {})})
    return run


def import_experiment(store, experiment_id):
    plan = load_plan(store, experiment_id)
    require("repeat_id" not in plan, "Scheduled trials can only be recorded by their repeat scheduler.")
    if "replay" in plan:
        from .replay import load_plan as load_replay_plan
        require(load_replay_plan(store, experiment_id)["plan"] == plan,
                "Replay import requires the unchanged sealed plan and current qualification approval.")
    verify_snapshots(store, plan)
    for condition in plan["conditions"]:
        path = local_file(store.runs / condition["run_id"], "run.json")
        require(not path.exists(), "Experiment already has imported runs. Use a new experiment ID.")
    runs = [condition_run(store, plan, condition) for condition in plan["conditions"]]
    for run in runs:
        artifact_json(run)
    for run in runs:
        store.save(run)
    return runs


def execution_failed(runs):
    return any(record["result"]["status"] == "error" or record["evaluation"]["status"] == "error"
               for run in runs for record in run["records"])


def execute(store, plan, *, repeat_id=None, deadline=None, clock=time.monotonic):
    require(plan.get("repeat_id") == repeat_id, "Scheduled replay execution requires its repeat scheduler; no standalone run or retry.")

    def remaining():
        seconds = plan["job_timeout"] if deadline is None else min(plan["job_timeout"], deadline - clock())
        require(seconds > 0, "Total execution budget exhausted.")
        return seconds

    require(load_plan(store, plan["experiment_id"]) == plan, "Execution requires the unchanged stored plan.")
    if "replay" in plan:
        from .replay import load_plan as load_replay_plan
        require(load_replay_plan(store, plan["experiment_id"])["plan"] == plan,
                "Replay execution requires the unchanged sealed plan.")
    verify_snapshots(store, plan)
    runs, failure = [], None
    root = experiment_dir(store, plan["experiment_id"])
    for condition in plan["conditions"]:
        require(not local_file(store.runs / condition["run_id"], "run.json").exists(), "Experiment already has imported runs.")
    # Permanent claim: interruption must never make an approved trial available again.
    try:
        save_new_json(root / "execution.json", {"plan_sha256": fingerprint(plan), "claimed_at": now()})
    except FileExistsError as exc:
        raise Invalid("Experiment execution already claimed. No retry or concurrent start is permitted.") from exc
    for condition in plan["conditions"]:
        if failure is None:
            duration = 0
            try:
                if plan.get("pi_oauth"):
                    from .pi_oauth import scoped_pi
                    options = {} if deadline is None else {"timeout": min(45, remaining())}
                    with scoped_pi(plan["model"], **options) as handoff:
                        env = dict(handoff.env)
                        env.pop("SKILL_EVAL_DISCOVERY", None)
                        selected = plan.get("replay", {}).get("readiness", {}).get("selection", {}).get("discovery")
                        if selected is not None:
                            env["SKILL_EVAL_DISCOVERY"] = json.dumps(selected)
                        completed = run_process(command(store, plan, condition, jobs_dir=handoff.jobs), b"", remaining(), env=env, graceful=deadline is None)
                        handoff.stop_containers()
                        privacy_error = handoff.publish(condition["name"], root / "jobs" / condition["name"])
                        if privacy_error:
                            raise DiagnosticError("unknown")
                else:
                    completed = run_process(command(store, plan, condition), b"", remaining())
                duration = completed["duration_ms"]
                failure = process_failure(completed["error"]) if completed["error"] else None
            except DiagnosticError as exc:
                failure = exc.code
            except (Invalid, OSError):
                failure = "unknown"
            write_new(root / (condition["name"] + "-command.json"),
                      {"error": diagnostic(failure)["detail"] if failure else None, "duration_ms": duration,
                       "diagnostic_code": failure, "stdout": "", "stderr": ""})
        verify_snapshots(store, plan)
        run = condition_run(store, plan, condition, failure)
        store.save(run)
        runs.append(run)
        if execution_failed([run]):
            failure = "not_started"
    return runs


def experiment_report(store, runs):
    return {"experiment_id": runs[0]["runner"]["experiment_id"],
            "runs": [summarize(run, store.labels(run)) for run in runs],
            "comparisons": [compare(runs[0], run) for run in runs[1:]], "warning": WARNING}


def configure(commands):
    harbor = commands.add_parser("harbor", help="Run skill comparisons on Harbor's local Docker backend.")
    actions = harbor.add_subparsers(dest="harbor_action", required=True)
    command_parser = actions.add_parser("init", help="Copy a synthetic, no-key Harbor task and demo skill.")
    command_parser.add_argument("directory")
    command_parser = actions.add_parser("readiness", help="Inspect readiness without tasks or model calls.")
    command_parser.add_argument("experiment_id")
    command_parser.add_argument("--approve-readiness", action="store_true",
                                help="Allow a Docker probe and, for a Pi OAuth plan, credential resolution/refresh. No task runs.")
    command_parser = actions.add_parser("import", help="Import a prepared experiment without execution.")
    command_parser.add_argument("experiment_id")
    for action in ("plan", "run"):
        command_parser = actions.add_parser(action)
        command_parser.add_argument("suite", help="Directory with benchmark.json and Harbor tasks.")
        command_parser.add_argument("--name", default=None, help="New experiment ID.")
        command_parser.add_argument("--variant", action="append", required=True, help="Unique NAME=PATH skill variant. Repeat to compare versions.")
        command_parser.add_argument("--agent", required=True, help="Harbor agent name, such as codex, claude-code, pi, or oracle.")
        command_parser.add_argument("--model", help="Pinned model identifier. No credentials in arguments.")
        command_parser.add_argument("--concurrency", type=int, default=1)
        command_parser.add_argument("--job-timeout", type=float, default=600)
        command_parser.add_argument("--pi-oauth", action="store_true", help="Use explicit, temporary openai-codex access through the installed Pi 1.7.0 SDK. Agent limit: 90 seconds.")
        if action == "run":
            command_parser.add_argument("--trust-harbor", action="store_true", help="Allow trusted task code, Docker, and any selected model costs.")


def dispatch(args, store):
    from .cli import check_exit, emit
    if args.harbor_action == "init":
        require(not Path(args.directory).exists() and not Path(args.directory).is_symlink(), "Destination already exists.")
        shutil.copytree(FIXTURE, args.directory)
        emit({"created": str(Path(args.directory)), "note": "Synthetic scripted-oracle demo. No model quality claim."})
        return 0
    if args.harbor_action == "readiness":
        from .readiness import inspect_readiness
        report = inspect_readiness(store, args.experiment_id, args.approve_readiness, run_process)
        emit(report)
        return 1 if any(check["status"] == "error" for check in report["checks"]) else 0
    if args.harbor_action == "import":
        runs = import_experiment(store, args.experiment_id)
    else:
        require(args.harbor_action == "plan" or args.trust_harbor, "Harbor execution needs --trust-harbor. Plan and import never execute code.")
        plan = prepare(store, args.suite, args.name or "study-" + uuid.uuid4().hex[:8], args.variant,
                       args.agent, args.model, args.concurrency, args.job_timeout, args.pi_oauth)
        if args.harbor_action == "plan":
            emit({"experiment_id": plan["experiment_id"], "trials": len(plan["dataset"]["cases"]) * len(plan["conditions"]),
                  "commands": [command(store, plan, condition) for condition in plan["conditions"]], "warning": WARNING})
            return 0
        print("CAUTION: Harbor executes trusted task and verifier code. Model agents can spend money. No cloud sandbox or upload is selected.", file=sys.stderr)
        runs = execute(store, plan)
    emit(experiment_report(store, runs))
    if any(record["evaluation"]["status"] == "error" for run in runs for record in run["records"]):
        return 1
    return max(check_exit(run) for run in (runs[1:] or runs))
