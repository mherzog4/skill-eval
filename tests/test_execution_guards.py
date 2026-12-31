"""Execution bounds through public CLI and synthetic external Harbor processes only."""

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

from skill_eval import harbor
from skill_eval.core import Store
from tests import test_comparison


class ExecutionGuardsTests(unittest.TestCase):
    setUp = test_comparison.ComparisonTests.setUp
    cli = test_comparison.ComparisonTests.cli
    draft = test_comparison.ComparisonTests.draft
    proposal = test_comparison.ComparisonTests.proposal
    propose = test_comparison.ComparisonTests.propose
    approve = test_comparison.ComparisonTests.approve
    plan = test_comparison.ComparisonTests.plan
    base_selection = test_comparison.ComparisonTests.base_selection
    selected_inputs = test_comparison.ComparisonTests.selection
    pair = test_comparison.ComparisonTests.pair
    execute = test_comparison.ComparisonTests.execute
    directory: Path
    store: Path
    export: Path

    def selection(self):
        path, spec = self.selected_inputs()
        if getattr(self, "provider", False):
            spec.update(agent="pi", model="openai-codex/synthetic", pi_oauth=True)
            path.write_text(json.dumps(spec))
        return path, spec

    def fake(self, plan):
        self.execute(plan)  # Install the existing fake, without execution consent.
        path = self.directory / "fake_harbor.py"
        path.write_text(path.read_text().replace("if mode == 'process-error':", """if mode == 'blocked':
    import time
    release = Path(log + '.release')
    end = time.monotonic() + 8
    while not release.exists() and time.monotonic() < end:
        time.sleep(0.01)
if mode == 'process-error':""").replace("if mode == 'native-error':", """if mode == 'semantic-fail':
    output = 'wrong answer'
if mode == 'candidate-error' and '-0-candidate' in str(root):
    mode = 'native-error'
native['agent_result'] = {'metadata': {'pi': {
    'ok': True, 'input_tokens': 1, 'output_tokens': 1, 'cache_tokens': 0, 'cost_usd': 0,
    'skill_files_read': [], 'tool_calls': {}, 'stop_reason': 'stop', 'thinking': 'low'}}}
if mode == 'native-error':"""))

    def command(self, mode, *args):
        # Keep the real CLI/evaluator; replace only external Harbor and provider access.
        driver = """import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import shutil, tempfile
from skill_eval import cli, harbor, pi_oauth
from skill_eval.diagnostics import DiagnosticError
@contextmanager
def provider(model, **options):
    log = Path(sys.argv[4] + '.auth')
    with log.open('a') as stream:
        stream.write('synthetic provider entry\\n')
    if sys.argv[3] == 'interrupted':
        raise KeyboardInterrupt
    if sys.argv[3] == 'auth-error':
        raise DiagnosticError('access_expired')
    with tempfile.TemporaryDirectory(dir=log.parent) as temporary:
        jobs = Path(temporary) / 'jobs'
        def publish(name, target):
            shutil.copytree(jobs / name, target)
        yield SimpleNamespace(env={}, jobs=jobs, stop_containers=lambda: None, publish=publish)
        if sys.argv[3] == 'cleanup-error':
            raise DiagnosticError('unknown')
pi_oauth.scoped_pi = provider
harbor.HARBOR_ARGV = [sys.executable, *sys.argv[1:5]]
sys.exit(cli.main(sys.argv[5:]))
"""
        return [sys.executable, "-c", driver, str(self.directory / "fake_harbor.py"),
                "correct answer", mode, str(self.directory / "calls.jsonl"),
                "--store", str(self.store), *map(str, args)]

    def invoke(self, mode, *args):
        return subprocess.run(self.command(mode, *args), capture_output=True, text=True, timeout=12)

    def approvals(self, sha):
        return ("--trust-plan", sha, "--approve-cost", sha)

    def calls(self):
        path = self.directory / "calls.jsonl"
        return path.read_text().splitlines() if path.exists() else []

    def test_concurrent_direct_replay_cannot_start_a_second_process(self):
        plan, _spec = self.plan()
        self.fake(plan)
        args = ("replay", "run", "one", *self.approvals(plan["plan_sha256"]))
        first = subprocess.Popen(self.command("blocked", *args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            end = time.monotonic() + 5
            while not self.calls() and first.poll() is None and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual(len(self.calls()), 1)
            second = self.invoke("process-error", *args)
            self.assertEqual(second.returncode, 2, second.stdout + second.stderr)
            self.assertEqual(len(self.calls()), 1)
        finally:
            (self.directory / "calls.jsonl.release").touch()
            out, err = first.communicate(timeout=10)
        self.assertEqual(first.returncode, 0, out + err)
        claim = self.store / "experiments" / "one" / "execution.json"
        self.assertEqual(claim.stat().st_mode & 0o777, 0o600)
        again = self.invoke("ok", *args)
        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertEqual(len(self.calls()), 1)

    def test_concurrent_pair_cannot_bypass_direct_replay_claim(self):
        pair, old, _new = self.pair()
        self.fake(old)
        first = subprocess.Popen(self.command("blocked", "replay", "run", "old", *self.approvals(old["plan_sha256"])),
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            end = time.monotonic() + 5
            while not self.calls() and first.poll() is None and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual(len(self.calls()), 1)
            result = self.invoke("ok", "comparison", "run", "change", *self.approvals(pair["pair_sha256"]))
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(len(self.calls()), 1)
        finally:
            (self.directory / "calls.jsonl.release").touch()
            out, err = first.communicate(timeout=10)
        self.assertEqual(first.returncode, 0, out + err)
        view = self.cli("comparison", "show", "change")
        self.assertEqual(view["artifacts"]["old"]["evaluation"]["status"], "pass")
        self.assertEqual(view["artifacts"]["new"]["status"], "unrecorded")

    def test_pair_stops_on_runtime_error_and_reports_unrecorded_arm(self):
        pair, old, _new = self.pair()
        self.fake(old)
        result = self.invoke("native-error", "comparison", "run", "change", *self.approvals(pair["pair_sha256"]))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(value["artifacts"]["old"]["evaluation"]["status"], "error")
        self.assertEqual(value["artifacts"]["new"]["status"], "unrecorded")
        self.assertIsNone(value["comparison"])
        self.assertEqual(self.cli("comparison", "show", "change"), value)

    def retain(self, pair, name):
        result = self.invoke("ok", "comparison", "run", pair["comparison_id"], *self.approvals(pair["pair_sha256"]))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        view = json.loads(result.stdout)
        view = self.cli("comparison", "decide", pair["comparison_id"], "--expect-state", view["state_sha256"],
                        "--choice", "defer", "--note", "Retain synthetic evidence.")
        kept = self.cli("comparison", "retain", pair["comparison_id"], "--suite", name, "--expect-state", view["state_sha256"])
        return {"name": name, "suite_sha256": kept["suite_sha256"]}

    def multicase(self):
        pair, old, _new = self.pair()
        self.fake(old)
        suites = [self.retain(pair, "first")]
        edits = self.directory / "edits.json"
        preview = self.cli("capture", self.export, "--edits", edits)
        self.cli("capture", self.export, "--edits", edits, "--approve", "--expect-preview", preview["preview_sha256"], "--draft-id", "case-2")
        path = self.directory / "proposal.json"
        path.write_text(json.dumps(self.proposal(correct_result={"case_id": "case-2", "status": "ok", "output": "correct answer"})))
        state = self.cli("qualify", "show", "case-2")
        state = self.cli("qualify", "propose", "case-2", path, "--revision", state["revision"], "--expect-state", state["state_sha256"])
        self.cli("qualify", "approve", "case-2", "--revision", state["revision"], "--expect-state", state["state_sha256"],
                 "--approve", "--note", "Approve synthetic case.")
        selection = self.directory / "selection.json"
        spec = json.loads(selection.read_text())
        for side, skill in (("old", "synthetic-skill"), ("new", "new-skill")):
            spec["skill"] = str(self.directory / skill)
            selection.write_text(json.dumps(spec))
            ready = self.cli("replay", "readiness", "case-2", selection)
            self.cli("replay", "plan", "case-2", selection, "--name", "second-" + side, "--expect-readiness", ready["readiness_sha256"])
        pair = self.cli("comparison", "plan", "second-old", "second-new", "--name", "second")
        suites.append(self.retain(pair, "second"))
        path = self.directory / "gate.json"
        path.write_text(json.dumps({"suites": suites, "control": str(self.directory / "synthetic-skill"),
                                    "candidate": str(self.directory / "new-skill"), "agent": spec["agent"],
                                    "model": spec["model"], "pi_oauth": spec.get("pi_oauth", False), "job_timeout": 2}))
        (self.directory / "calls.jsonl").unlink()
        return path

    def test_multicase_gate_stops_after_error_and_preserves_completed_evidence(self):
        path = self.multicase()
        plan = self.cli("gate", "plan", path, "--name", "release")
        result = self.invoke("candidate-error", "gate", "run", "release", *self.approvals(plan["plan_sha256"]))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        value = json.loads(result.stdout)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(value["status"], "runtime_error")
        first, second = value["cases"]
        self.assertIsNotNone(first["evidence"]["control"]["run_sha256"])
        self.assertIsNotNone(first["evidence"]["candidate"]["run_sha256"])
        self.assertEqual(second["status"], "insufficient_coverage")
        self.assertTrue(all(item["run_sha256"] is None for item in second["evidence"].values()))
        self.assertEqual(self.cli("gate", "report", "release", expected=1), value)
        self.assertTrue(all(item["status"] == "unrecorded" for item in second["evidence"].values()))

    def test_pair_stops_before_next_auth_on_auth_and_cleanup_errors(self):
        self.provider = True
        pair, old, _new = self.pair()
        self.fake(old)
        for index, mode in enumerate(("auth-error", "cleanup-error")):
            with self.subTest(mode=mode):
                if index:
                    # Fresh trials from the same explicitly selected inputs.
                    selection = self.directory / "selection.json"
                    for side in ("old", "new"):
                        ready = self.cli("replay", "readiness", "case-1", selection)
                        self.cli("replay", "plan", "case-1", selection, "--name", f"cleanup-{side}",
                                 "--expect-readiness", ready["readiness_sha256"])
                    pair = self.cli("comparison", "plan", "cleanup-old", "cleanup-new", "--name", "cleanup")
                result = self.invoke(mode, "comparison", "run", pair["comparison_id"], *self.approvals(pair["pair_sha256"]))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                value = json.loads(result.stdout)
                self.assertEqual(value["artifacts"]["old"]["evaluation"]["status"], "error")
                self.assertEqual(value["artifacts"]["new"]["status"], "unrecorded")
                auth = self.directory / "calls.jsonl.auth"
                self.assertEqual(len(auth.read_text().splitlines()), index + 1)
                self.assertEqual(len(self.calls()), index)

    def test_interruption_before_results_keeps_owner_only_claim_without_retry(self):
        self.provider = True
        plan, _spec = self.plan()
        self.fake(plan)
        args = ("replay", "run", "one", *self.approvals(plan["plan_sha256"]))
        first = self.invoke("interrupted", *args)
        self.assertEqual(first.returncode, 130, first.stdout + first.stderr)
        claim = self.store / "experiments" / "one" / "execution.json"
        self.assertEqual(claim.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.store / "runs" / "one-replay" / "run.json").exists())
        second = self.invoke("ok", *args)
        self.assertEqual(second.returncode, 2, second.stdout + second.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(len((self.directory / "calls.jsonl.auth").read_text().splitlines()), 1)

    def test_conflicting_claims_fail_before_auth_or_process(self):
        self.provider = True
        plan, _spec = self.plan()
        self.fake(plan)
        claim = self.store / "experiments" / "one" / "execution.json"
        target = self.directory / "untouched"
        target.write_text("Do not replace")
        for kind in ("stale", "directory", "symlink"):
            with self.subTest(kind=kind):
                if kind == "stale":
                    claim.write_text("interrupted or conflicting claim")
                elif kind == "directory":
                    claim.mkdir()
                else:
                    claim.symlink_to(target)
                try:
                    result = self.invoke("ok", "replay", "run", "one", *self.approvals(plan["plan_sha256"]))
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertEqual(self.calls(), [])
                    self.assertFalse((self.directory / "calls.jsonl.auth").exists())
                    self.assertEqual(target.read_text(), "Do not replace")
                finally:
                    if kind == "directory":
                        claim.rmdir()
                    else:
                        claim.unlink()

    def test_stale_plan_is_not_claimed_and_external_import_is_still_allowed(self):
        plan, _spec = self.plan()
        self.fake(plan)
        root = self.store / "experiments" / "one"
        snapshot = root / "tasks" / "case-1" / "instruction.md"
        original = snapshot.read_bytes()
        snapshot.write_text("Changed after approval")
        result = self.invoke("ok", "replay", "run", "one", *self.approvals(plan["plan_sha256"]))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse((root / "execution.json").exists())
        self.assertEqual(self.calls(), [])
        snapshot.write_bytes(original)
        # Execute only the external fixture command, then use the public import API.
        command = plan["commands"][0]
        external = [sys.executable, str(self.directory / "fake_harbor.py"), "correct answer", "ok",
                    str(self.directory / "calls.jsonl"), *command[command.index("harbor") + 2:]]
        completed = subprocess.run(external, capture_output=True, text=True, timeout=5)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        runs = harbor.import_experiment(Store(self.store), "one")
        self.assertEqual(runs[0]["records"][0]["evaluation"]["status"], "pass")
        self.assertFalse((root / "execution.json").exists())
        self.assertEqual(self.invoke("ok", "replay", "run", "one", *self.approvals(plan["plan_sha256"])).returncode, 2)
        self.assertEqual(len(self.calls()), 1)

    def test_multicase_gate_stops_on_first_arm_runtime_errors_but_not_criterion_failure(self):
        path = self.multicase()
        for index, mode in enumerate(("native-error", "process-error", "timeout", "semantic-fail")):
            with self.subTest(mode=mode):
                name = f"release-{index}"
                plan = self.cli("gate", "plan", path, "--name", name)
                result = self.invoke(mode, "gate", "run", name, *self.approvals(plan["plan_sha256"]))
                self.assertEqual(result.returncode, 3 if mode == "semantic-fail" else 1, result.stdout + result.stderr)
                value = json.loads(result.stdout)
                self.assertEqual(len(self.calls()), 4 if mode == "semantic-fail" else 1)
                self.assertEqual(value["status"], "insufficient_coverage" if mode == "semantic-fail" else "runtime_error")
                if mode != "semantic-fail":
                    self.assertEqual(value["cases"][0]["evidence"]["candidate"]["status"], "unrecorded")
                    self.assertTrue(all(item["status"] == "unrecorded" for item in value["cases"][1]["evidence"].values()))
                (self.directory / "calls.jsonl").unlink()

    def test_multicase_gate_stops_before_next_auth_after_auth_or_cleanup_error(self):
        self.provider = True
        path = self.multicase()
        auth = self.directory / "calls.jsonl.auth"
        auth.unlink()
        for mode in ("auth-error", "cleanup-error"):
            with self.subTest(mode=mode):
                plan = self.cli("gate", "plan", path, "--name", mode)
                result = self.invoke(mode, "gate", "run", mode, *self.approvals(plan["plan_sha256"]))
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                value = json.loads(result.stdout)
                self.assertEqual(value["status"], "runtime_error")
                self.assertEqual(len(auth.read_text().splitlines()), 1)
                self.assertEqual(len(self.calls()), 0 if mode == "auth-error" else 1)
                self.assertEqual(value["cases"][0]["evidence"]["candidate"]["status"], "unrecorded")
                self.assertTrue(all(item["status"] == "unrecorded" for item in value["cases"][1]["evidence"].values()))
                auth.unlink()

    def test_repeat_scheduler_cannot_bypass_shared_claim(self):
        _pair, old, _new = self.pair()
        self.fake(old)
        value = self.cli("repeat", "plan", "--pair", "change", "--name", "study", "--attempts", 2,
                         "--order", "old,new", "--max-trials", 4, "--total-seconds", 30)
        plan_id = value["schedule"][0]["selection"]["plan_id"]
        claim = self.store / "experiments" / plan_id / "execution.json"
        claim.write_text("Interrupted shared execution; no run was saved.")
        result = self.invoke("ok", "repeat", "run", "study", *self.approvals(value["schedule_sha256"]))
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(self.calls(), [])
        report = self.cli("repeat", "show", "study")
        self.assertEqual(report["state"], "stopping_error")
        self.assertEqual(report["counts"]["skipped"], 4)
