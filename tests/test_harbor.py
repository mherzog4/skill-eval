"""Harbor bridge tests with synthetic files only; no external commands run."""

import copy
import hashlib
import http.client
import io
import json
import shutil
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from skill_eval import cli, harbor
from skill_eval.core import (
    Invalid,
    Store,
    compare,
    evaluate,
    fingerprint,
    read_json,
    result,
)
from skill_eval.harbor import execute as execute_experiment
from skill_eval.review import create_server


class HarborTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.suite = self.root / "suite"
        shutil.copytree(harbor.FIXTURE, self.suite)
        self.skill = self.suite / "skills" / "demo-helper"
        self.store = Store(self.root / "store")
        self.sequence = 0
        # Guard both the imported alias and the original function against execution.
        self.process = self.enterContext(patch(
            "skill_eval.harbor.run_process", side_effect=AssertionError("Unexpected execution")
        ))
        self.runner_process = self.enterContext(patch(
            "skill_eval.runner.run_process", side_effect=AssertionError("Unexpected execution")
        ))

    def prepare(self, experiment_id=None, **kwargs):
        self.sequence += 1
        options = {"variants": [f"candidate={self.skill}"], "agent": "oracle", "model": None}
        options.update(kwargs)
        return harbor.prepare(self.store, self.suite, experiment_id or f"study-{self.sequence}", **options)

    def experiment(self, plan):
        return self.store.root / "experiments" / plan["experiment_id"]

    def snapshot(self, plan, condition=None):
        condition = condition or plan["conditions"][1]
        return self.experiment(plan) / "skills" / condition["name"] / condition["skill_dir"]

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")

    def trial(self, plan, condition, reward: float = 1, case=None, name=None):
        case = case or plan["dataset"]["cases"][0]
        name = name or case["id"] + "__synthetic"
        trial = self.experiment(plan) / "jobs" / condition["name"] / name
        native = {
            "task_name": case["id"],
            "trial_name": name,
            "started_at": "2025-01-01T00:00:00+00:00",
            "finished_at": "2025-01-01T00:00:01+00:00",
            "exception_info": None,
            "config": {
                "task": {"path": str(self.experiment(plan) / "tasks" / case["id"])},
                "agent": {
                    "name": plan["agent"],
                    "model_name": plan["model"],
                    "skills": [] if condition["skill"] is None else [str(self.snapshot(plan, condition))],
                },
            },
            "verifier_result": {"rewards": {"reward": reward}},
        }
        self.write_json(trial / "result.json", native)
        artifact = trial / "artifacts" / plan["artifacts"][case["id"]]
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("Synthetic answer.\n", encoding="utf-8")
        return trial, native

    def fill(self, plan, baseline: float = 0, candidate: float = 1):
        for condition in plan["conditions"]:
            for case in plan["dataset"]["cases"]:
                self.trial(plan, condition, baseline if condition["name"] == "baseline" else candidate, case)

    def invoke(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main(["--store", str(self.store.root), "harbor", *map(str, args)])
        return status, stdout.getvalue(), stderr.getvalue()

    def assert_error_run(self, run):
        self.assertTrue(run["records"])
        for record in run["records"]:
            self.assertEqual(record["result"]["status"], "error")
            self.assertEqual(record["evaluation"]["status"], "error")
        self.assertEqual(self.store.load(run["run_id"]), run)

    def test_prepare_snapshots_reservations_and_plan_round_trip(self):
        (self.skill / "reference.txt").write_text("Synthetic reference.\n", encoding="utf-8")
        plan = self.prepare("snapshot-study", concurrency=2, timeout=45)
        self.assertEqual(harbor.load_plan(self.store, "snapshot-study"), plan)
        self.assertEqual(read_json(self.experiment(plan) / "experiment.json"), plan)
        self.assertEqual(plan["harbor_version"], "0.18.0")
        self.assertEqual(plan["dataset_sha256"], fingerprint(plan["dataset"]))
        self.assertEqual(plan["dataset"]["sampling"], "synthetic")
        self.assertEqual((plan["agent"], plan["model"], plan["concurrency"], plan["job_timeout"]),
                         ("oracle", None, 2, 45))
        baseline, candidate = plan["conditions"]
        self.assertIsNone(baseline["skill"])
        self.assertIsNone(baseline["skill_dir"])
        raw = (self.skill / "SKILL.md").read_bytes()
        self.assertEqual(candidate["skill"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(candidate["skill"]["text"], raw.decode())
        self.assertEqual(candidate["skill"]["files_sha256"]["reference.txt"],
                         hashlib.sha256(b"Synthetic reference.\n").hexdigest())
        self.assertEqual(candidate["skill"]["snapshot_sha256"], fingerprint(candidate["skill"]["files_sha256"]))
        for condition in plan["conditions"]:
            self.assertTrue((self.store.runs / condition["run_id"]).is_dir())
            self.assertFalse((self.store.runs / condition["run_id"] / "run.json").exists())
            with self.assertRaises(Invalid):
                self.store.reserve(condition["run_id"])
        for case in plan["dataset"]["cases"]:
            self.assertEqual(case["source"], "synthetic")
            for name, digest in case["input"]["task_files_sha256"].items():
                raw = (self.experiment(plan) / "tasks" / case["id"] / name).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        self.process.assert_not_called()
        self.runner_process.assert_not_called()

    def test_command_is_explicit_pinned_docker_and_candidate_only_skill(self):
        plan = self.prepare()
        root = self.experiment(plan)
        common = ["uv", "tool", "run", "--python", "3.13", "--from", "harbor==0.18.0", "harbor", "run",
                  "--path", str(root / "tasks"), "--agent=oracle", "--env=docker",
                  "--n-concurrent=1", "--n-attempts=1", "--max-retries=0", "--jobs-dir", str(root / "jobs")]
        baseline, candidate = plan["conditions"]
        self.assertEqual(harbor.command(self.store, plan, baseline), common + ["--job-name=baseline", "--quiet"])
        self.assertEqual(harbor.command(self.store, plan, candidate),
                         common + ["--job-name=candidate", "--quiet", "--skill", str(self.snapshot(plan))])
        modeled = self.prepare(agent="synthetic-agent", model="synthetic-model-v1")
        for condition in modeled["conditions"]:
            self.assertIn("--model=synthetic-model-v1", harbor.command(self.store, modeled, condition))

    def test_import_compares_and_supports_store_load_and_labels(self):
        plan = self.prepare()
        self.fill(plan)
        baseline, candidate = harbor.import_experiment(self.store, plan["experiment_id"])
        self.assertIsNone(baseline["skill"])
        self.assertEqual(candidate["skill"], plan["conditions"][1]["skill"])
        for run, status in ((baseline, "fail"), (candidate, "pass")):
            self.assertEqual(self.store.load(run["run_id"]), run)
            for record in run["records"]:
                self.assertEqual(record["evaluation"]["status"], status)
                self.assertEqual(record["result"]["output"], "Synthetic answer.\n")
                native = read_json(self.experiment(plan) / "jobs" / run["runner"]["condition"] /
                                   record["result"]["metadata"]["harbor"]["trial_name"] / "result.json")
                self.assertEqual(record["result"]["metadata"]["harbor"]["trial_result_sha256"], fingerprint(native))
            case_id = run["records"][0]["case_id"]
            label = self.store.label(run, case_id, {"verdict": "pass", "note": "Synthetic review.",
                                                   "categories": [], "revision": 0})
            self.assertEqual(self.store.labels(self.store.load(run["run_id"]))[case_id], label)
        difference = compare(baseline, candidate)
        ids = sorted(case["id"] for case in plan["dataset"]["cases"])
        self.assertEqual(difference["matched_denominator"], len(ids))
        self.assertEqual(difference["improvements"], ids)
        self.assertFalse(difference["dataset_changed"])
        self.assertEqual(difference["changed_cases_excluded"], [])
        self.assertEqual(difference["transitions"], [{"case_id": case_id, "before": "fail", "after": "pass"} for case_id in ids])
        self.process.assert_not_called()
        self.runner_process.assert_not_called()

    def test_baseline_opens_review_without_a_skill_snapshot(self):
        plan = self.prepare()
        self.fill(plan)
        baseline, _ = harbor.import_experiment(self.store, plan["experiment_id"])
        with create_server(self.store, baseline) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request("GET", "/api/run")
                response = connection.getresponse()
                payload = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertIsNone(payload["run"]["skill"])
                self.assertIsNone(json.loads(payload["display"][0]["provenance"])["skill_sha256"])
                self.assertEqual(payload["labels"], {})
            finally:
                connection.close()
                server.shutdown()
                thread.join(timeout=2)

    def test_no_clobber_on_prepare_or_reimport(self):
        plan = self.prepare("same-study")
        plan_path = self.experiment(plan) / "experiment.json"
        original = plan_path.read_bytes()
        with self.assertRaises(Invalid):
            self.prepare("same-study")
        self.assertEqual(plan_path.read_bytes(), original)
        self.fill(plan)
        runs = harbor.import_experiment(self.store, plan["experiment_id"])
        saved = [(self.store.runs / run["run_id"] / "run.json").read_bytes() for run in runs]
        with self.assertRaises(Invalid):
            harbor.import_experiment(self.store, plan["experiment_id"])
        for run, raw in zip(runs, saved, strict=True):
            self.assertEqual((self.store.runs / run["run_id"] / "run.json").read_bytes(), raw)

    def test_preexisting_run_id_prevents_prepare(self):
        self.store.reserve("reserved-candidate")
        with self.assertRaises(Invalid):
            self.prepare("reserved")
        self.assertFalse((self.store.root / "experiments" / "reserved").exists())
        self.assertFalse((self.store.runs / "reserved-baseline").exists())

    def test_executable_helpers_are_preserved_and_mode_changes_reject_import(self):
        helper = self.skill / "helper.sh"
        helper.write_text("#!/bin/sh\nprintf 'Synthetic helper'\n", encoding="utf-8")
        helper.chmod(0o777)
        task_helper = self.suite / "tasks" / "format-item" / "environment" / "helper.sh"
        task_helper.write_text("#!/bin/sh\nprintf 'Synthetic task helper'\n", encoding="utf-8")
        task_helper.chmod(0o755)
        plan = self.prepare()
        copied = self.snapshot(plan) / "helper.sh"
        self.assertEqual(copied.stat().st_mode & 0o777, 0o755)
        self.assertEqual(plan["conditions"][1]["skill_executable_files"], ["helper.sh"])
        self.assertIn("environment/helper.sh", plan["dataset"]["cases"][0]["input"]["task_executable_files"])
        self.fill(plan)
        copied.chmod(0o644)
        with self.assertRaises(Invalid):
            harbor.import_experiment(self.store, plan["experiment_id"])

    def test_large_executable_manifest_rejects_before_execution(self):
        for index in range(180):
            file = self.skill / ("helper-" + "x" * 200 + str(index) + ".sh")
            file.write_bytes(b"#!/bin/sh\n")
            file.chmod(0o755)
        with self.assertRaises(Invalid):
            self.prepare()
        self.process.assert_not_called()

    def test_source_edits_do_not_change_snapshots_or_import(self):
        plan = self.prepare()
        source_task = self.suite / "tasks" / "format-item" / "instruction.md"
        snapshot_task = self.experiment(plan) / "tasks" / "format-item" / "instruction.md"
        before = snapshot_task.read_bytes()
        source_task.write_text("Changed synthetic instruction.\n", encoding="utf-8")
        (self.skill / "SKILL.md").write_text("Changed synthetic skill.\n", encoding="utf-8")
        self.assertEqual(snapshot_task.read_bytes(), before)
        self.assertEqual((self.snapshot(plan) / "SKILL.md").read_text(), plan["conditions"][1]["skill"]["text"])
        self.fill(plan)
        self.assertEqual(harbor.import_experiment(self.store, plan["experiment_id"])[1]["records"][0]["evaluation"]["status"], "pass")

    def test_snapshot_changes_reject_import_before_saving(self):
        for target in ("skill", "task", "extra-skill-file", "extra-task-file"):
            with self.subTest(target=target):
                plan = self.prepare()
                self.fill(plan)
                if target == "skill":
                    path = self.snapshot(plan) / "SKILL.md"
                elif target == "task":
                    path = self.experiment(plan) / "tasks" / "format-item" / "instruction.md"
                elif target == "extra-skill-file":
                    path = self.snapshot(plan) / "extra.txt"
                else:
                    path = self.experiment(plan) / "tasks" / "format-item" / "extra.txt"
                path.write_text("Synthetic snapshot edit.\n", encoding="utf-8")
                with self.assertRaises(Invalid):
                    harbor.import_experiment(self.store, plan["experiment_id"])
                for condition in plan["conditions"]:
                    self.assertFalse((self.store.runs / condition["run_id"] / "run.json").exists())

    def test_load_plan_rejects_invalid_identity_hash_paths_and_conditions(self):
        plan = self.prepare()
        path = self.experiment(plan) / "experiment.json"
        mutations = {
            "version": lambda p: p.update(harbor_version="0.0.0"),
            "id": lambda p: p.update(experiment_id="another-study"),
            "schema": lambda p: p.update(schema_version=2),
            "dataset hash": lambda p: p.update(dataset_sha256="0" * 64),
            "artifact map": lambda p: p.update(artifacts={}),
            "artifact traversal": lambda p: p["artifacts"].update({"format-item": "../answer.txt"}),
            "artifact mismatch": lambda p: p["artifacts"].update({"format-item": "different.txt"}),
            "duplicate condition": lambda p: p["conditions"].append(copy.deepcopy(p["conditions"][1])),
            "run id": lambda p: p["conditions"][1].update(run_id="unowned"),
            "baseline order": lambda p: p["conditions"].reverse(),
            "candidate missing skill": lambda p: p["conditions"][1].update(skill=None, skill_dir=None),
            "skill directory traversal": lambda p: p["conditions"][1].update(skill_dir="../demo-helper"),
            "skill hash": lambda p: p["conditions"][1]["skill"].update(sha256="0" * 64),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                changed = copy.deepcopy(plan)
                mutate(changed)
                self.write_json(path, changed)
                with self.assertRaises(Invalid):
                    harbor.load_plan(self.store, plan["experiment_id"])
        self.write_json(path, plan)
        self.assertEqual(harbor.load_plan(self.store, plan["experiment_id"]), plan)

    def test_rejects_duplicate_or_invalid_variant_names_and_experiment_ids(self):
        for variants in ([], [f"candidate={self.skill}"] * 2, [f"baseline={self.skill}"],
                         [f"../candidate={self.skill}"], [f"bad/name={self.skill}"], ["candidate="], [str(self.skill)]):
            with self.subTest(variants=variants), self.assertRaises(Invalid):
                self.prepare(variants=variants)
        for name in ("../study", "bad/name", ".", ""):
            with self.subTest(name=name), self.assertRaises(Invalid):
                harbor.prepare(self.store, self.suite, name, [f"candidate={self.skill}"], "oracle", None)

    def test_rejects_duplicate_tasks_and_manifest_path_traversal(self):
        path = self.suite / "benchmark.json"
        manifest = read_json(path)
        for label in ("duplicate task", "task traversal", "artifact traversal"):
            with self.subTest(label=label):
                changed = copy.deepcopy(manifest)
                if label == "duplicate task":
                    changed["tasks"].append(copy.deepcopy(changed["tasks"][0]))
                elif label == "task traversal":
                    changed["tasks"][0]["path"] = "../outside"
                else:
                    changed["tasks"][0]["artifact"] = "../answer.txt"
                self.write_json(path, changed)
                with self.assertRaises(Invalid):
                    self.prepare()
        self.write_json(path, manifest)

    def test_invalid_task_environment_rejects_before_execution(self):
        config = self.suite / "tasks" / "format-item" / "task.toml"
        config.write_text('version = "1.0"\nenvironment = []\n', encoding="utf-8")
        with self.assertRaises(Invalid):
            self.prepare()
        self.process.assert_not_called()

    def test_relative_paths_reject_unsafe_components(self):
        for name in ("", ".", "..", "../answer.txt", "/answer.txt", "a//b", "a/./b", "a/../b", "a\\b", "a:b", "a\0b"):
            with self.subTest(name=name), self.assertRaises(Invalid):
                harbor.relative(name)
        self.assertEqual(str(harbor.relative("artifacts/answer.txt")), "artifacts/answer.txt")

    def test_prepare_rejects_symlinked_suite_skill_and_task_files(self):
        suite_link = self.root / "suite-link"
        suite_link.symlink_to(self.suite, target_is_directory=True)
        with self.assertRaises(Invalid):
            harbor.prepare(self.store, suite_link, "linked-suite", [f"candidate={self.skill}"], "oracle", None)
        skill_link = self.root / "skill-link"
        skill_link.symlink_to(self.skill, target_is_directory=True)
        with self.assertRaises(Invalid):
            self.prepare(variants=[f"candidate={skill_link}"])
        target = self.root / "synthetic.txt"
        target.write_text("Synthetic linked content.\n", encoding="utf-8")
        for folder in (self.skill, self.suite / "tasks" / "format-item"):
            link = folder / "linked.txt"
            link.symlink_to(target)
            with self.subTest(folder=folder.name), self.assertRaises(Invalid):
                self.prepare()
            link.unlink()

    def test_import_requires_prepared_plan_and_ignores_unowned_jobs(self):
        with self.assertRaises(Invalid):
            harbor.import_experiment(self.store, "unprepared")
        plan = self.prepare()
        self.fill(plan)
        unowned = self.experiment(plan) / "jobs" / "unowned" / "not-a-trial" / "result.json"
        unowned.parent.mkdir(parents=True)
        unowned.write_text("Not a native result.", encoding="utf-8")
        external = self.store.root / "jobs" / "baseline" / "not-a-trial" / "result.json"
        external.parent.mkdir(parents=True)
        external.write_text("Not a native result.", encoding="utf-8")
        runs = harbor.import_experiment(self.store, plan["experiment_id"])
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1]["records"][0]["evaluation"]["status"], "pass")
        self.process.assert_not_called()

    def test_missing_owned_jobs_become_error_runs(self):
        plan = self.prepare()
        self.trial(plan, plan["conditions"][1])
        baseline, candidate = harbor.import_experiment(self.store, plan["experiment_id"])
        self.assert_error_run(baseline)
        self.assertEqual(candidate["records"][0]["evaluation"]["status"], "pass")

    def test_invalid_native_rewards_and_agent_errors_cannot_pass(self):
        mutations = {
            "missing verifier": lambda n: n.pop("verifier_result"),
            "invalid verifier": lambda n: n.update(verifier_result=[]),
            "missing rewards": lambda n: n.update(verifier_result={}),
            "invalid rewards": lambda n: n.update(verifier_result={"rewards": []}),
            "missing reward key": lambda n: n["verifier_result"].update(rewards={"other": 1}),
            "null": lambda n: n["verifier_result"]["rewards"].update(reward=None),
            "string": lambda n: n["verifier_result"]["rewards"].update(reward="1"),
            "nonbinary": lambda n: n["verifier_result"]["rewards"].update(reward=0.5),
            "negative": lambda n: n["verifier_result"]["rewards"].update(reward=-1),
            "above one": lambda n: n["verifier_result"]["rewards"].update(reward=2),
            "true": lambda n: n["verifier_result"]["rewards"].update(reward=True),
            "false": lambda n: n["verifier_result"]["rewards"].update(reward=False),
            "exception": lambda n: n.update(exception_info={"exception_type": "SyntheticAgentError"}),
            "invalid reward flag": lambda n: n.update(reward_valid=False),
            "invalid agent information": lambda n: n.update(agent_info=[]),
            "invalid completion time": lambda n: n.update(finished_at="not a time"),
            "unfinished": lambda n: n.update(finished_at=None),
            "trial identity": lambda n: n.update(trial_name="different-trial"),
            "agent": lambda n: n["config"]["agent"].update(name="nop"),
            "model": lambda n: n["config"]["agent"].update(model_name="synthetic-model-v2"),
            "skills": lambda n: n["config"]["agent"].update(skills=[]),
            "task path": lambda n: n["config"]["task"].update(path="tasks/format-item"),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                plan = self.prepare()
                self.fill(plan)
                trial, native = self.trial(plan, plan["conditions"][1])
                mutate(native)
                self.write_json(trial / "result.json", native)
                self.assert_error_run(harbor.import_experiment(self.store, plan["experiment_id"])[1])

    def test_baseline_injected_skill_is_an_error(self):
        plan = self.prepare()
        self.fill(plan)
        trial, native = self.trial(plan, plan["conditions"][0])
        native["config"]["agent"]["skills"] = [str(self.snapshot(plan))]
        self.write_json(trial / "result.json", native)
        self.assert_error_run(harbor.import_experiment(self.store, plan["experiment_id"])[0])

    def test_missing_artifact_and_nonzero_agent_exit_are_errors(self):
        for label in ("missing artifact", "nonzero exit"):
            with self.subTest(label=label):
                plan = self.prepare()
                self.fill(plan)
                trial, _ = self.trial(plan, plan["conditions"][1])
                if label == "missing artifact":
                    (trial / "artifacts" / "answer.txt").unlink()
                else:
                    (trial / "agent").mkdir()
                    (trial / "agent" / "exit-code.txt").write_text("7\n", encoding="utf-8")
                self.assert_error_run(harbor.import_experiment(self.store, plan["experiment_id"])[1])

    def test_zero_agent_exit_and_float_binary_reward_are_valid(self):
        plan = self.prepare()
        self.fill(plan, baseline=0.0, candidate=1.0)
        trial, _ = self.trial(plan, plan["conditions"][1], 1.0)
        (trial / "agent").mkdir()
        (trial / "agent" / "exit-code.txt").write_text("0\n", encoding="utf-8")
        runs = harbor.import_experiment(self.store, plan["experiment_id"])
        self.assertEqual([run["records"][0]["evaluation"]["status"] for run in runs], ["fail", "pass"])

    def test_duplicate_trials_and_unknown_tasks_reject_import(self):
        for label in ("duplicate", "unknown task"):
            with self.subTest(label=label):
                plan = self.prepare()
                self.fill(plan)
                trial, native = self.trial(plan, plan["conditions"][0], name="extra-trial")
                if label == "unknown task":
                    native["task_name"] = "unknown-case"
                    self.write_json(trial / "result.json", native)
                with self.assertRaises(Invalid):
                    harbor.import_experiment(self.store, plan["experiment_id"])

    def test_import_rejects_symlinked_jobs_trials_results_and_artifacts(self):
        for target in ("job", "trial", "result", "artifact", "snapshot", "plan"):
            with self.subTest(target=target):
                plan = self.prepare()
                self.fill(plan)
                trial = self.experiment(plan) / "jobs" / "baseline" / "format-item__synthetic"
                path = {
                    "job": trial.parent,
                    "trial": trial,
                    "result": trial / "result.json",
                    "artifact": trial / "artifacts" / "answer.txt",
                    "snapshot": self.snapshot(plan) / "SKILL.md",
                    "plan": self.experiment(plan) / "experiment.json",
                }[target]
                moved = self.root / (plan["experiment_id"] + "-linked-content")
                path.rename(moved)
                path.symlink_to(moved, target_is_directory=moved.is_dir())
                if target == "artifact":
                    runs = harbor.import_experiment(self.store, plan["experiment_id"])
                    self.assert_error_run(runs[0])
                else:
                    with self.assertRaises(Invalid):
                        harbor.import_experiment(self.store, plan["experiment_id"])

    def test_plan_and_import_cli_never_execute(self):
        status, output, error = self.invoke("plan", self.suite, "--name", "cli-plan",
                                            "--variant", f"candidate={self.skill}", "--agent", "oracle")
        self.assertEqual(status, 0, error)
        report = json.loads(output)
        self.assertEqual(report["experiment_id"], "cli-plan")
        plan = harbor.load_plan(self.store, "cli-plan")
        self.assertEqual(report["trials"], len(plan["dataset"]["cases"]) * 2)
        self.assertEqual(report["commands"], [harbor.command(self.store, plan, c) for c in plan["conditions"]])
        self.fill(plan)
        status, output, error = self.invoke("import", "cli-plan")
        self.assertEqual(status, 0, error)
        self.assertEqual(json.loads(output)["comparisons"][0]["matched_denominator"], len(plan["dataset"]["cases"]))
        self.process.assert_not_called()
        self.runner_process.assert_not_called()

    def test_unlisted_tasks_block_execution_before_any_command(self):
        for kind in ("directory", "file", "symlink"):
            with self.subTest(kind=kind):
                plan = self.prepare()
                target = self.experiment(plan) / "tasks" / "unlisted"
                if kind == "directory":
                    shutil.copytree(self.experiment(plan) / "tasks" / "format-item", target)
                elif kind == "file":
                    target.write_text("Unexpected entry.")
                else:
                    target.symlink_to(self.experiment(plan) / "tasks" / "format-item", target_is_directory=True)
                with self.assertRaises(Invalid):
                    execute_experiment(self.store, plan)
        self.process.assert_not_called()

    def test_nested_task_configuration_rejects_prepare(self):
        folder = self.suite / "tasks" / "format-item" / "nested"
        folder.mkdir()
        (folder / "task.toml").write_text('version = "1.0"\n')
        with self.assertRaises(Invalid):
            self.prepare()

    def test_malformed_later_condition_does_not_partially_save_import(self):
        plan = self.prepare()
        self.fill(plan)
        trial, native = self.trial(plan, plan["conditions"][1])
        (trial / "result.json").write_text("Invalid JSON.")
        with self.assertRaises(Invalid):
            harbor.import_experiment(self.store, plan["experiment_id"])
        for condition in plan["conditions"]:
            self.assertFalse((self.store.runs / condition["run_id"] / "run.json").exists())
        self.write_json(trial / "result.json", native)
        runs = harbor.import_experiment(self.store, plan["experiment_id"])
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1]["records"][0]["evaluation"]["status"], "pass")

    def test_run_requires_trust_before_prepare_or_execution(self):
        with patch("skill_eval.harbor.prepare", side_effect=AssertionError("Unexpected prepare")) as prepare:
            status, _, error = self.invoke("run", self.suite, "--name", "untrusted",
                                            "--variant", f"candidate={self.skill}", "--agent", "oracle")
        self.assertEqual(status, 2)
        self.assertIn("--trust-harbor", error)
        prepare.assert_not_called()
        self.process.assert_not_called()
        self.assertFalse((self.store.root / "experiments" / "untrusted").exists())

    def test_execute_stops_later_conditions_after_command_failure_and_saves_errors(self):
        plan = self.prepare(variants=[f"candidate={self.skill}", f"second={self.skill}"])
        self.fill(plan)  # Even plausible stale native results must not hide a failed command.
        self.process.side_effect = None
        self.process.return_value = {"stdout": b"Synthetic output.\n", "stderr": b"Synthetic failure.\n",
                                     "duration_ms": 4, "error": "Command exited with status 7."}
        runs = execute_experiment(self.store, plan)
        self.process.assert_called_once_with(harbor.command(self.store, plan, plan["conditions"][0]), b"", 600)
        self.assertEqual(len(runs), 3)
        for run in runs:
            self.assert_error_run(run)
        log = read_json(self.experiment(plan) / "baseline-command.json")
        self.assertEqual(log["diagnostic_code"], "command_failed")
        self.assertEqual(log["error"], "The Harbor command exited unsuccessfully; its phase is unknown.")
        self.assertEqual((log["stdout"], log["stderr"]), ("", ""))
        self.assertFalse((self.experiment(plan) / "candidate-command.json").exists())
        self.assertFalse((self.experiment(plan) / "second-command.json").exists())

    def test_execute_stops_after_native_error_but_not_zero_reward(self):
        for native_error, calls in ((False, 2), (True, 1)):
            with self.subTest(native_error=native_error):
                plan = self.prepare()
                self.fill(plan)
                if native_error:
                    trial, native = self.trial(plan, plan["conditions"][0])
                    native["exception_info"] = {"exception_type": "SyntheticAgentError"}
                    self.write_json(trial / "result.json", native)
                self.process.reset_mock()
                self.process.side_effect = None
                self.process.return_value = {"stdout": b"", "stderr": b"", "duration_ms": 1, "error": None}
                runs = execute_experiment(self.store, plan)
                self.assertEqual(self.process.call_count, calls)
                if native_error:
                    for run in runs:
                        self.assert_error_run(run)
                else:
                    self.assertEqual([run["records"][0]["evaluation"]["status"] for run in runs], ["fail", "pass"])

    def test_run_cli_exit_semantics_with_fake_native_results(self):
        scenarios = (("baseline-zero", 0, 1, 1, None, 0),
                     ("candidate-fail", 1, 0, 1, None, 1),
                     ("second-fail", 0, 1, 0, None, 1),
                     ("baseline-error", 1, 1, 1, "baseline", 1),
                     ("candidate-error", 0, 1, 1, "candidate", 1),
                     ("second-error", 0, 1, 1, "second", 1))
        for name, baseline, candidate, second, errored, expected in scenarios:
            with self.subTest(name=name):
                def fake_process(argv, payload, timeout, name=name, baseline=baseline,
                                 candidate=candidate, second=second, errored=errored):
                    self.assertEqual(payload, b"")
                    self.assertEqual(timeout, 600)
                    plan = harbor.load_plan(self.store, name)
                    condition_name = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--job-name="))
                    condition = next(c for c in plan["conditions"] if c["name"] == condition_name)
                    reward = {"baseline": baseline, "candidate": candidate, "second": second}[condition_name]
                    for case in plan["dataset"]["cases"]:
                        trial, native = self.trial(plan, condition, reward, case)
                        if condition_name == errored:
                            native["verifier_result"]["rewards"]["reward"] = True
                            self.write_json(trial / "result.json", native)
                    return {"stdout": b"", "stderr": b"", "duration_ms": 1, "error": None}

                self.process.reset_mock()
                self.process.side_effect = fake_process
                status, output, error = self.invoke("run", self.suite, "--name", name,
                                                    "--variant", f"candidate={self.skill}",
                                                    "--variant", f"second={self.skill}",
                                                    "--agent", "oracle", "--trust-harbor")
                self.assertEqual(status, expected, error + output)
                report = json.loads(output)
                self.assertEqual(len(report["runs"]), 3)
                self.assertEqual(self.process.call_count, {"baseline": 1, "candidate": 2, "second": 3, None: 3}[errored])
                self.assertIn("CAUTION", error)
                for condition in ("baseline", "candidate", "second"):
                    self.store.load(name + "-" + condition)

    def test_run_cli_command_failure_returns_one_and_persists_errors(self):
        self.process.side_effect = None
        self.process.return_value = {"stdout": b"", "stderr": b"Synthetic failure.\n",
                                     "duration_ms": 1, "error": "Command exited with status 7."}
        status, output, error = self.invoke("run", self.suite, "--name", "command-failure",
                                            "--variant", f"candidate={self.skill}",
                                            "--agent", "oracle", "--trust-harbor")
        self.assertEqual(status, 1, error + output)
        self.assertEqual(len(json.loads(output)["runs"]), 2)
        self.process.assert_called_once()
        for condition in ("baseline", "candidate"):
            self.assert_error_run(self.store.load("command-failure-" + condition))

    def test_harbor_reward_checker_is_strict_and_error_aware(self):
        case = {"checks": [{"id": "task-verifier", "kind": "harbor_reward", "reward": "reward"}]}
        for reward, expected in ((0, "fail"), (1, "pass"), (0.0, "fail"), (1.0, "pass"),
                                 (None, "error"), (True, "error"), (False, "error"), ("1", "error"),
                                 (0.5, "error"), (-1, "error"), (2, "error"),
                                 (float("nan"), "error"), (float("inf"), "error")):
            with self.subTest(reward=reward):
                row = {"status": "ok", "metadata": {"harbor": {"rewards": {"reward": reward}}}}
                self.assertEqual(evaluate(case, row)["status"], expected)
        for meta in ({}, {"harbor": {}}, {"harbor": {"rewards": {}}}):
            self.assertEqual(evaluate(case, {"status": "ok", "metadata": meta})["status"], "error")
        row = result({"case_id": "format-item", "status": "error", "error": "Synthetic agent error.",
                      "metadata": {"harbor": {"rewards": {"reward": 1}}}})
        self.assertEqual(evaluate(case, row)["status"], "error")


if __name__ == "__main__":
    unittest.main()
