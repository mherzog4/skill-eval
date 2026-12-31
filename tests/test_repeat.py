"""Repeated generated trials at CLI/HTTP and real bounded fake-Harbor seams."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skill_eval import cli
from skill_eval.core import Store, fingerprint
from skill_eval.repeat import RepeatReview
from skill_eval.review import create_server
from tests.test_capture import CaptureHttpTests
from tests.test_comparison import ComparisonTests


class RepeatTests(unittest.TestCase):
    setUp = ComparisonTests.setUp
    cli = ComparisonTests.cli
    draft = ComparisonTests.draft
    proposal = ComparisonTests.proposal
    propose = ComparisonTests.propose
    approve = ComparisonTests.approve
    plan = ComparisonTests.plan
    base_selection = ComparisonTests.base_selection
    selected_inputs = ComparisonTests.selection
    pair = ComparisonTests.pair
    execute = ComparisonTests.execute
    directory: Path
    store: Path
    export: Path

    def selection(self):
        path, spec = self.selected_inputs()
        if getattr(self, "provider", False):
            spec.update(agent="pi", model="openai-codex/synthetic", pi_oauth=True)
            path.write_text(json.dumps(spec))
        return path, spec

    def repeated(self, *options):
        pair, old, _new = self.pair()
        value = self.cli("repeat", "plan", "--pair", "change", "--name", "study",
                         "--attempts", 2, "--order", "new,old", "--max-trials", 4,
                         "--total-seconds", 30, *options)
        return value, pair, old

    def test_exact_schedule_clones_approved_snapshots_without_changing_cases(self):
        value, pair, _old = self.repeated()
        self.assertEqual(value["trials"], 4)
        self.assertEqual(value["max_concurrency"], 1)
        self.assertEqual([row["condition"] for row in value["schedule"]], ["new", "old", "new", "old"])
        self.assertEqual([row["attempt_id"] for row in value["schedule"]], ["p1-a1", "p1-a1", "p1-a2", "p1-a2"])
        self.assertEqual({row["selection"]["case_sha256"] for row in value["schedule"]}, {pair["old"]["case_sha256"]})
        self.assertEqual(len({row["selection"]["run_id"] for row in value["schedule"]}), 4)
        (self.directory / "input.txt").write_text("Changed original input")
        (self.directory / "new-skill" / "SKILL.md").write_text("Changed original skill")
        self.assertEqual(self.cli("repeat", "show", "study"), value)
        self.assertEqual(value["counts"]["skipped"], 4)
        self.assertIn("not bill caps", value["warning"])

    def run_repeat(self, value, old, mode="ok", *, clock=None, trust=None, cost=None):
        self.execute(old)  # Install the existing fake executable without execution consent.
        fake = self.directory / "fake_harbor.py"
        script = fake.read_text().replace("root = Path(args[args.index('--path') + 1])", """root = Path(args[args.index('--path') + 1])
output = 'correct answer' if ('a1-new' in str(root) or 'a2-old' in str(root)) else 'wrong answer <script>bad()</script>'""")
        script = script.replace("if mode == 'native-error':", """native['agent_result'] = {'metadata': {'pi': {
    'ok': True, 'input_tokens': 11, 'output_tokens': 7, 'cache_tokens': 3, 'cost_usd': 0.01,
    'skill_files_read': [], 'tool_calls': {}, 'stop_reason': 'stop', 'thinking': 'low'}}}
if mode == 'native-error':""")
        fake.write_text(script)
        out, err = io.StringIO(), io.StringIO()
        with patch("skill_eval.harbor.HARBOR_ARGV", [sys.executable, str(fake), "ignored", mode, str(self.directory / "calls.jsonl")]), redirect_stdout(out), redirect_stderr(err):
            options = {} if clock is None else {"clock": clock}
            status = cli.main(["--store", str(self.store), "repeat", "run", "study",
                               "--trust-plan", trust or value["schedule_sha256"],
                               "--approve-cost", cost or value["schedule_sha256"]], **options)
        return status, out.getvalue(), err.getvalue()

    def test_independent_trials_preserve_variation_evidence_and_cannot_restart(self):
        value, _pair, old = self.repeated()
        status, out, error = self.run_repeat(value, old, trust="stale")
        self.assertEqual(status, 2, out + error)
        self.assertFalse((self.directory / "calls.jsonl").exists())
        status, out, error = self.run_repeat(value, old)
        self.assertEqual(status, 1, out + error)
        result = json.loads(out)
        self.assertEqual(result["counts"], {"pass": 2, "fail": 2, "error": 0, "unchecked": 0, "skipped": 0})
        self.assertEqual(result["matched_attempts"], 2)
        self.assertEqual(result["unmatched_attempts"], 0)
        self.assertEqual(result["budget_consumption"]["started_trials"], 4)
        self.assertEqual(result["usage"]["unknown_trials"], 4)
        self.assertIsNone(result["usage"]["estimates"])
        self.assertEqual(result["cases"][0]["matched_attempts"], 2)
        self.assertEqual(result["cases"][0]["conditions"]["old"]["distinct_outputs"], 2)
        self.assertEqual(result["comparisons"][0]["comparison"]["regressions"], [])
        self.assertEqual(result["comparisons"][1]["comparison"]["regressions"], ["case-1"])
        self.assertEqual(self.cli("repeat", "show", "study"), result)
        status, _out, _err = self.run_repeat(value, old)
        self.assertEqual(status, 2)
        calls = [json.loads(line) for line in (self.directory / "calls.jsonl").read_text().splitlines()]
        self.assertEqual(len(calls), 4)
        for argv in calls:
            self.assertIn("--n-attempts=1", argv)
            self.assertIn("--max-retries=0", argv)
            self.assertIn("--n-concurrent=1", argv)

    def test_explicit_multiple_cases_keep_separate_denominators_and_order(self):
        _pair, old, _new = self.pair()
        edits = self.directory / "edits.json"
        preview = self.cli("capture", self.export, "--edits", edits)
        self.cli("capture", self.export, "--edits", edits, "--approve", "--expect-preview", preview["preview_sha256"], "--draft-id", "case-2")
        spec = self.proposal(correct_result={"case_id": "case-2", "status": "ok", "output": "correct answer"})
        path = self.directory / "second-proposal.json"
        path.write_text(json.dumps(spec))
        state = self.cli("qualify", "show", "case-2")
        state = self.cli("qualify", "propose", "case-2", path, "--revision", state["revision"], "--expect-state", state["state_sha256"])
        self.cli("qualify", "approve", "case-2", "--revision", state["revision"], "--expect-state", state["state_sha256"], "--approve", "--note", "Approved synthetic second case.")
        selection = self.directory / "selection.json"
        spec = json.loads(selection.read_text())
        for side, skill in (("old", "synthetic-skill"), ("new", "new-skill")):
            spec["skill"] = str(self.directory / skill)
            selection.write_text(json.dumps(spec))
            ready = self.cli("replay", "readiness", "case-2", selection)
            self.cli("replay", "plan", "case-2", selection, "--name", "second-" + side, "--expect-readiness", ready["readiness_sha256"])
        self.cli("comparison", "plan", "second-old", "second-new", "--name", "second-change")
        value = self.cli("repeat", "plan", "--pair", "change", "--pair", "second-change", "--name", "study",
                         "--attempts", 2, "--order", "old,new", "--max-trials", 8, "--total-seconds", 30)
        self.assertEqual([row["case_id"] for row in value["schedule"]], ["case-1"] * 4 + ["case-2"] * 4)
        status, out, error = self.run_repeat(value, old)
        self.assertEqual(status, 1, out + error)
        result = json.loads(out)
        self.assertEqual(result["matched_attempts"], 4)
        self.assertEqual([case["matched_attempts"] for case in result["cases"]], [2, 2])
        self.assertEqual(result["budget_consumption"]["started_trials"], 8)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 8)

    def test_stopping_error_never_runs_the_other_arm(self):
        value, _pair, old = self.repeated()
        status, out, error = self.run_repeat(value, old, "native-error")
        self.assertEqual(status, 1, out + error)
        result = json.loads(out)
        self.assertEqual(result["state"], "stopping_error")
        self.assertEqual(result["counts"]["error"], 1)
        self.assertEqual(result["counts"]["skipped"], 3)
        self.assertEqual(result["unmatched_attempts"], 2)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 1)
        child = value["schedule"][1]["selection"]
        self.cli("replay", "run", child["plan_id"], "--trust-plan", child["plan_sha256"],
                 "--approve-cost", child["plan_sha256"], expected=2)
        self.cli("harbor", "import", child["plan_id"], expected=2)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 1)

    def test_fake_clock_total_budget_preserves_partial_evidence(self):
        value, _pair, old = self.repeated()
        def clock():
            log = self.directory / "calls.jsonl"
            return len(log.read_text().splitlines()) * 30 if log.exists() else 0
        status, out, error = self.run_repeat(value, old, clock=clock)
        self.assertEqual(status, 1, out + error)
        result = json.loads(out)
        self.assertEqual(result["state"], "budget_exhausted")
        self.assertEqual(result["counts"]["pass"], 1)
        self.assertEqual(result["counts"]["skipped"], 3)
        self.assertEqual(result["budget_consumption"]["elapsed_seconds"], 30)
        self.assertEqual(result["budget_consumption"]["total_seconds_remaining"], 0)
        self.assertEqual(result["results"][0]["artifact"]["output"], "correct answer")
        self.assertEqual(self.cli("repeat", "show", "study"), result)

    def test_total_deadline_bounds_a_real_process_not_just_each_job(self):
        value, _pair, old = self.repeated("--total-seconds", 0.2)
        start = time.monotonic()
        status, out, error = self.run_repeat(value, old, "timeout")
        self.assertEqual(status, 1, out + error)
        self.assertLess(time.monotonic() - start, 3)
        result = json.loads(out)
        self.assertEqual(result["state"], "budget_exhausted")
        self.assertEqual(result["counts"]["error"], 1)
        self.assertEqual(result["counts"]["skipped"], 3)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 1)

    def test_concurrent_start_and_sigterm_cannot_add_or_resume_trials(self):
        value, _pair, old = self.repeated()
        self.execute(old)
        fake = self.directory / "fake_harbor.py"
        fake.write_text(fake.read_text().replace("if mode == 'timeout':", "if mode == 'timeout' and len(Path(log).read_text().splitlines()) >= 2:"))
        argv = [sys.executable, str(fake), "correct answer", "timeout", str(self.directory / "calls.jsonl")]
        command = ["--store", str(self.store), "repeat", "run", "study", "--trust-plan", value["schedule_sha256"], "--approve-cost", value["schedule_sha256"]]
        code = "from skill_eval import harbor, cli; harbor.HARBOR_ARGV = " + repr(argv) + "; raise SystemExit(cli.main(" + repr(command) + "))"
        process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            limit = time.monotonic() + 5
            log = self.directory / "calls.jsonl"
            while not log.exists() or len(log.read_text().splitlines()) < 2:
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), limit)
                time.sleep(0.02)
            self.cli("repeat", "run", "study", "--trust-plan", value["schedule_sha256"], "--approve-cost", value["schedule_sha256"], expected=2)
            process.terminate()
            self.assertEqual(process.wait(timeout=3), 143)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        result = self.cli("repeat", "show", "study")
        self.assertEqual(result["state"], "interrupted")
        self.assertEqual(result["counts"]["pass"], 1)
        self.assertEqual(result["counts"]["skipped"], 3)
        self.assertEqual(result["budget_consumption"]["started_trials"], 2)
        self.assertTrue(result["results"][1]["unfinished"])
        self.cli("repeat", "run", "study", "--trust-plan", value["schedule_sha256"], "--approve-cost", value["schedule_sha256"], expected=2)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 2)

    request = CaptureHttpTests.request
    post = CaptureHttpTests.post
    stop = CaptureHttpTests.stop

    def test_http_report_reloads_and_has_no_execution_routes(self):
        value, _pair, old = self.repeated()
        _status, out, _error = self.run_repeat(value, old)
        result = json.loads(out)
        with create_server(None, None, repeat=RepeatReview(Store(self.store), "study")) as server:
            self.server = server
            self.thread = threading.Thread(target=server.serve_forever, daemon=True)
            self.thread.start()
            self.origin = f"http://127.0.0.1:{server.server_port}"
            try:
                status, _headers, loaded = self.request("GET", "/api/repeat")
                self.assertEqual(status, 200)
                self.token = loaded.pop("token")
                self.assertEqual(loaded, result)
                for route in ("/api/repeat/run", "/api/repeat/plan", "/api/comparison/decision", "/api/label"):
                    self.assertEqual(self.post(route, {"trust": value["schedule_sha256"]})[0], 404)
                self.assertIn("Repeated OLD/NEW", self.request("GET", "/")[2])
                self.assertIn("textContent", self.request("GET", "/app.js")[2])
                self.assertNotIn("innerHTML", self.request("GET", "/app.js")[2])
                self.assertEqual(self.request("GET", "/api/repeat", headers={"Host": "evil.invalid"})[0], 403)
            finally:
                self.stop()
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 4)

    @contextmanager
    def fake_provider(self, model, *, timeout=45):
        self.assertEqual(model, "openai-codex/synthetic")
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 30)
        with tempfile.TemporaryDirectory(dir=self.directory) as temporary:
            root = Path(temporary)
            (root / "auth").write_text("SYNTHETIC_CREDENTIAL_SENTINEL")
            self.provider_roots.append(root)
            def publish(condition, destination):
                shutil.copytree(root / "jobs" / condition, destination)
            handoff = SimpleNamespace(jobs=root / "jobs", env={**os.environ, "FAKE_AUTH": "SYNTHETIC_CREDENTIAL_SENTINEL"},
                                      stop_containers=lambda: None, publish=publish)
            try:
                yield handoff
            finally:
                self.provider_cleanups.append(root)

    def test_fake_provider_usage_is_estimated_and_scopes_are_cleaned(self):
        self.provider = True
        self.provider_roots, self.provider_cleanups = [], []
        value, _pair, old = self.repeated()
        with patch("skill_eval.pi_oauth.scoped_pi", self.fake_provider):
            status, out, error = self.run_repeat(value, old)
        self.assertEqual(status, 1, out + error)
        result = json.loads(out)
        self.assertEqual(result["usage"]["known_trials"], 4)
        for row in result["results"]:
            self.assertEqual(row["artifact"]["activation"]["status"], "unknown")
        self.assertEqual(result["usage"]["unknown_trials"], 0)
        self.assertEqual(result["usage"]["estimates"], {"input_tokens": 44, "output_tokens": 28, "cache_tokens": 12, "cost_usd": 0.04})
        self.assertEqual(self.provider_roots, self.provider_cleanups)
        self.assertEqual(len(self.provider_roots), 4)
        self.assertTrue(all(not root.exists() for root in self.provider_roots))
        self.assertNotIn("SYNTHETIC_CREDENTIAL_SENTINEL", out)
        self.assertNotIn("SYNTHETIC_CREDENTIAL_SENTINEL", (self.directory / "calls.jsonl").read_text())
        self.assertEqual(self.cli("repeat", "show", "study"), result)

    def test_budget_spent_in_fake_provider_setup_cleans_up_without_generation(self):
        self.provider = True
        self.provider_roots, self.provider_cleanups = [], []
        value, _pair, old = self.repeated()
        ticks = [0]
        @contextmanager
        def provider(model, *, timeout=45):
            with self.fake_provider(model, timeout=timeout) as handoff:
                ticks[0] = 30
                yield handoff
        with patch("skill_eval.pi_oauth.scoped_pi", provider):
            status, out, error = self.run_repeat(value, old, clock=lambda: ticks[0])
        self.assertEqual(status, 1, out + error)
        result = json.loads(out)
        self.assertEqual(result["state"], "budget_exhausted")
        self.assertEqual(result["counts"]["skipped"], 3)
        self.assertFalse((self.directory / "calls.jsonl").exists())
        self.assertEqual(self.provider_roots, self.provider_cleanups)
        self.assertTrue(all(not root.exists() for root in self.provider_roots))

    def test_changed_schedule_or_snapshots_refuse_before_execution(self):
        value, _pair, old = self.repeated()
        file = self.store / "experiments" / value["schedule"][-1]["selection"]["plan_id"] / "tasks" / "case-1" / "environment" / "inputs" / "input.txt"
        original = file.read_bytes()
        file.write_text("Changed approved snapshot")
        self.assertEqual(self.run_repeat(value, old)[0], 2)
        file.write_bytes(original)
        path = self.store / "repeats" / "study" / "schedule.json"
        plan = json.loads(path.read_text())
        plan["schedule"].reverse()
        path.write_text(json.dumps(plan))
        self.assertEqual(self.run_repeat(value, old)[0], 2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_malformed_or_inconsistent_schedule_is_refused_cleanly(self):
        _value, _pair, _old = self.repeated()
        path = self.store / "repeats" / "study"
        original = json.loads((path / "schedule.json").read_text())
        for change in ("missing-selection", "order", "attempt", "deadline", "duplicate-run"):
            plan = json.loads(json.dumps(original))
            if change == "missing-selection":
                del plan["schedule"][0]["selection"]
            elif change == "order":
                plan["schedule"][0]["condition"] = "old"
            elif change == "attempt":
                plan["schedule"][0]["attempt_id"] = "other-attempt"
            elif change == "deadline":
                plan["budget"]["total_seconds"] = -1
            else:
                plan["schedule"][2]["selection"] = plan["schedule"][0]["selection"]
            (path / "schedule.json").write_text(json.dumps(plan))
            (path / "seal.json").write_text(json.dumps({"schedule_sha256": fingerprint(plan)}))
            self.cli("repeat", "show", "study", expected=2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_schedule_bounds_and_unsupported_caps_refuse_before_trials(self):
        self.pair()
        base = ("repeat", "plan", "--pair", "change", "--name", "blocked", "--attempts", 2,
                "--order", "old,new", "--max-trials", 4, "--total-seconds", 10)
        for extra in (("--attempts", 1), ("--max-trials", 3), ("--max-trials", 101),
                      ("--total-seconds", "nan"), ("--max-concurrency", 2),
                      ("--max-tokens", 100), ("--max-output-tokens", 100), ("--max-cost-usd", 1)):
            message = self.cli(*base, *extra, expected=2)
            if extra[0] in ("--max-tokens", "--max-output-tokens"):
                self.assertIn("Provider token limits are unsupported", message)
            if extra[0] == "--max-cost-usd":
                self.assertIn("not a bill cap", message)
            self.assertFalse((self.store / "repeats" / "blocked").exists())
        self.assertFalse((self.directory / "calls.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
