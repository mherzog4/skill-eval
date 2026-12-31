"""Replay acceptance through CLI, loopback HTTP, and a synthetic Harbor process."""

import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from skill_eval import cli
from skill_eval.core import Store
from skill_eval.review import create_server
from tests.test_capture import CaptureHttpTests
from tests.test_qualification import QualificationCliTests


class ReplayTests(unittest.TestCase):
    setUp = QualificationCliTests.setUp
    cli = QualificationCliTests.cli
    draft = QualificationCliTests.draft
    proposal = QualificationCliTests.proposal
    propose = QualificationCliTests.propose
    approve = QualificationCliTests.approve
    directory: Path
    store: Path
    export: Path

    def selection(self):
        self.draft()
        self.approve(self.propose(self.proposal(), self.cli("qualify", "show", "case-1")))
        skill = self.directory / "synthetic-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text("Synthetic skill. Write the requested answer to /app/answer.txt.")
        file = self.directory / "input.txt"
        file.write_text("Synthetic input")
        spec = {"environment": "python-3.11-bookworm", "context": "reconstructed", "source": "synthetic",
                "requirements": [], "files": [{"source": str(file), "target": "input.txt"}],
                "required_files": ["input.txt"], "skill": str(skill), "agent": "nop", "model": None,
                "job_timeout": 10}
        path = self.directory / "selection.json"
        path.write_text(json.dumps(spec))
        return path, spec

    def test_passive_readiness_identifies_missing_files_and_replacement_limits(self):
        path, spec = self.selection()
        ready = self.cli("replay", "readiness", "case-1", path)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["historical_replay"], "unavailable")
        self.assertIn("unverified", ready["original_versions"])
        self.assertEqual(ready["trials"], 1)
        self.assertEqual(ready["conditions"], ["replay"])
        spec["required_files"].append("missing.txt")
        path.write_text(json.dumps(spec))
        blocked = self.cli("replay", "readiness", "case-1", path, expected=1)
        self.assertFalse(blocked["ready"])
        self.assertIn("missing.txt", str(blocked["issues"]))
        self.assertFalse((self.store / "experiments").exists())

    def plan(self, name="one"):
        path, spec = self.selection()
        ready = self.cli("replay", "readiness", "case-1", path)
        plan = self.cli("replay", "plan", "case-1", path, "--name", name,
                        "--expect-readiness", ready["readiness_sha256"])
        return plan, spec

    def test_plan_is_single_condition_immutable_and_binds_qualified_check(self):
        plan, _spec = self.plan()
        self.assertEqual(self.cli("replay", "show", "one"), plan)
        self.assertEqual([c["name"] for c in plan["plan"]["conditions"]], ["replay"])
        self.assertEqual(plan["trials"], 1)
        case = plan["plan"]["dataset"]["cases"][0]
        self.assertEqual(case["checks"], [self.proposal()["check"]])
        root = self.store / "experiments" / "one"
        agent_files = b"\n".join(p.read_bytes() for p in (root / "tasks" / "case-1" / "environment").rglob("*") if p.is_file())
        for hidden in (b"correct answer", b"broken_sha256", b"check_sha256", b"SECRET answer"):
            self.assertNotIn(hidden, agent_files)
        self.assertNotIn(b"correct answer", (root / "tasks" / "case-1" / "tests" / "test.sh").read_bytes())
        self.cli("replay", "plan", "case-1", self.directory / "selection.json", "--name", "one",
                 "--expect-readiness", plan["plan"]["replay"]["readiness"]["readiness_sha256"], expected=2)
        self.assertEqual(self.cli("replay", "show", "one"), plan)
        snapshot = root / "tasks" / "case-1" / "environment" / "inputs" / "input.txt"
        snapshot.write_text("Changed")
        self.cli("replay", "show", "one", expected=2)

    def execute(self, plan, output="correct answer", mode="ok", *consents):
        fake = self.directory / "fake_harbor.py"
        fake.write_text('''import json, sys
from pathlib import Path
output, mode, log = sys.argv[1:4]
args = sys.argv[4:]
with open(log, 'a') as stream:
    stream.write(json.dumps(args) + '\\n')
if mode == 'process-error':
    sys.exit(7)
if mode == 'timeout':
    import time
    time.sleep(20)
if mode == 'oversized':
    print('x' * 300000)
    sys.exit(0)
root = Path(args[args.index('--path') + 1])
tasks = list(root.iterdir())
assert len(tasks) == 1
assert not any('correct answer' in p.read_text() for p in (tasks[0] / 'environment').rglob('*') if p.is_file())
name = next(a.split('=', 1)[1] for a in args if a.startswith('--job-name='))
assert name == 'replay'
job = Path(args[args.index('--jobs-dir') + 1]) / name
trial = job / (tasks[0].name + '__fake')
trial.mkdir(parents=True)
agent = next(a.split('=', 1)[1] for a in args if a.startswith('--agent='))
model = next((a.split('=', 1)[1] for a in args if a.startswith('--model=')), None)
native = {'task_name': tasks[0].name, 'trial_name': trial.name,
          'finished_at': '2025-01-01T00:00:01+00:00', 'exception_info': None,
          'config': {'task': {'path': str(tasks[0])}, 'agent': {'name': agent, 'model_name': model,
                     'skills': [args[args.index('--skill') + 1]]}},
          'verifier_result': {'rewards': {'reward': 1}}}
if mode == 'native-error':
    native['exception_info'] = {'exception_type': 'AgentTimeoutError'}
(trial / 'result.json').write_text(json.dumps(native))
(trial / 'artifacts').mkdir()
if mode != 'missing':
    (trial / 'artifacts' / 'answer.txt').write_text(output)
''')
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("skill_eval.harbor.HARBOR_ARGV", [sys.executable, str(fake), output, mode, str(self.directory / "calls.jsonl")]), redirect_stdout(stdout), redirect_stderr(stderr):
            status = cli.main(["--store", str(self.store), "replay", "run", plan["plan_id"], *consents])
        return status, stdout.getvalue(), stderr.getvalue()

    def test_execution_requires_two_plan_bound_consents_and_reviews_original_check(self):
        plan, _spec = self.plan()
        sha = plan["plan_sha256"]
        for consents in ((), ("--trust-plan", sha), ("--approve-cost", sha),
                         ("--trust-plan", "stale", "--approve-cost", sha)):
            status, _out, _error = self.execute(plan, "wrong answer", "ok", *consents)
            self.assertEqual(status, 2)
            self.assertFalse((self.directory / "calls.jsonl").exists())
        status, out, error = self.execute(plan, "wrong answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 1, out + error)
        run = Store(self.store).load("one-replay")
        self.assertEqual(run["records"][0]["evaluation"]["status"], "fail")
        self.assertEqual(run["records"][0]["result"]["metadata"]["harbor"]["rewards"], {"reward": 1})
        self.assertEqual(run["dataset"]["cases"][0]["checks"], [self.proposal()["check"]])
        self.assertEqual(run["metadata"]["replay_plan_sha256"], sha)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 1)
        status, _out, _error = self.execute(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 2)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 1)

    def test_success_is_reviewable_in_existing_run_browser(self):
        plan, _spec = self.plan()
        sha = plan["plan_sha256"]
        status, out, error = self.execute(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 0, out + error)
        store = Store(self.store)
        run = store.load("one-replay")
        self.assertEqual(run["records"][0]["evaluation"]["checks"], [{"id": "answer", "status": "pass", "detail": "Criterion met."}])
        with create_server(store, run) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            import http.client
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request("GET", "/api/run")
                response = connection.getresponse()
                payload = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual(payload["run"]["records"][0]["result"]["output"], "correct answer")
                self.assertIn("contains", payload["display"][0]["criteria"])
                self.assertIn(sha, payload["display"][0]["provenance"])
            finally:
                connection.close()
                server.shutdown()
                thread.join(timeout=2)

    def test_runtime_failures_are_errors_not_semantic_outcomes(self):
        _plan, spec = self.plan()
        spec["job_timeout"] = 0.2
        selection = self.directory / "selection.json"
        selection.write_text(json.dumps(spec))
        for mode in ("process-error", "native-error", "missing", "timeout", "oversized"):
            with self.subTest(mode=mode):
                ready = self.cli("replay", "readiness", "case-1", selection)
                plan = self.cli("replay", "plan", "case-1", selection, "--name", mode,
                                "--expect-readiness", ready["readiness_sha256"])
                sha = plan["plan_sha256"]
                status, out, error = self.execute(plan, "correct answer", mode, "--trust-plan", sha, "--approve-cost", sha)
                self.assertEqual(status, 1, out + error)
                record = Store(self.store).load(mode + "-replay")["records"][0]
                self.assertEqual(record["evaluation"]["status"], "error")
                self.assertEqual(record["result"]["status"], "error")
                self.assertIn("diagnostic", record["result"]["metadata"])

    def test_pi_readiness_and_planning_cannot_resolve_auth_or_start_processes(self):
        path, spec = self.selection()
        spec.update(agent="pi", model="openai-codex/synthetic", pi_oauth=True)
        path.write_text(json.dumps(spec))

        def invoke(*args):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = cli.main(["--store", str(self.store), "replay", *map(str, args)])
            self.assertEqual(status, 0, stdout.getvalue() + stderr.getvalue())
            return json.loads(stdout.getvalue())

        with patch("subprocess.Popen", side_effect=AssertionError("Passive process")), patch("skill_eval.pi_oauth.scoped_pi", side_effect=AssertionError("Passive authentication")):
            ready = invoke("readiness", "case-1", path)
            plan = invoke("plan", "case-1", path, "--name", "passive-pi", "--expect-readiness", ready["readiness_sha256"])
            self.assertTrue(plan["plan"]["pi_oauth"])
            self.assertEqual(plan["plan"]["conditions"][0]["name"], "replay")
            self.assertEqual(invoke("show", "passive-pi")["plan_sha256"], plan["plan_sha256"])

    def test_source_is_user_declared_not_inferred_from_capture(self):
        path, spec = self.selection()
        ready = self.cli("replay", "readiness", "case-1", path)
        self.assertEqual(ready["source_basis"], "user declaration, not independently verified")
        plan = self.cli("replay", "plan", "case-1", path, "--name", "synthetic-source",
                        "--expect-readiness", ready["readiness_sha256"])
        self.assertEqual(plan["plan"]["dataset"]["cases"][0]["source"], "synthetic")
        for source in (None, "unknown"):
            changed = {**spec, "source": source}
            path.write_text(json.dumps(changed))
            blocked = self.cli("replay", "readiness", "case-1", path, expected=1)
            self.assertFalse(blocked["ready"])
        spec.pop("source")
        path.write_text(json.dumps(spec))
        self.cli("replay", "readiness", "case-1", path, expected=1)

    def test_reviewed_network_policy_permits_guest_pi_and_keeps_verifier_offline(self):
        import hashlib

        path, spec = self.selection()
        offline = self.cli("replay", "readiness", "case-1", path)
        self.assertEqual(offline["network_policy"], {"agent": "no-network", "verifier": "no-network"})
        spec.update(agent="pi", model="openai-codex/synthetic", pi_oauth=True)
        path.write_text(json.dumps(spec))
        ready = self.cli("replay", "readiness", "case-1", path)
        self.assertEqual(ready["network_policy"], {"agent": "public", "verifier": "no-network"})
        self.assertIn("task tools", ready["warning"])
        plan = self.cli("replay", "plan", "case-1", path, "--name", "pi-network",
                        "--expect-readiness", ready["readiness_sha256"])
        expected = ('version = "1.0"\nartifacts = [{ source = "/app/answer.txt", destination = "answer.txt" }]\n'
                    '[environment]\nnetwork_mode = "public"\ncpus = 1\nmemory_mb = 512\nbuild_timeout_sec = 120\n'
                    '[agent]\ntimeout_sec = 90\n[verifier]\nnetwork_mode = "no-network"\ntimeout_sec = 30\n')
        case = plan["plan"]["dataset"]["cases"][0]
        self.assertEqual(case["input"]["task_files_sha256"]["task.toml"], hashlib.sha256(expected.encode()).hexdigest())

    def test_input_errors_and_stale_readiness_cannot_create_plans(self):
        path, spec = self.selection()
        ready = self.cli("replay", "readiness", "case-1", path)
        for changes in ({"agent": "codex", "model": "synthetic-model"}, {"agent": "oracle"}, {"environment": "original"}, {"context": "exact"}, {"requirements": ["postgres"]},
                        {"files": []}, {"agent": "codex", "model": None}, {"agent": "pi", "model": "openai-codex/test"},
                        {"job_timeout": 0}, {"files": [{"source": str(self.export), "target": "../escape"}]},
                        {"files": [{"source": str(self.export), "target": "answer.txt"}], "required_files": ["answer.txt"]}):
            with self.subTest(changes=changes):
                path.write_text(json.dumps({**spec, **changes}))
                report = self.cli("replay", "readiness", "case-1", path, expected=1)
                self.assertTrue(report["issues"])
                self.cli("replay", "plan", "case-1", path, "--name", "blocked", "--expect-readiness", ready["readiness_sha256"], expected=2)
        path.write_text(json.dumps(spec))
        (self.directory / "input.txt").write_text("changed after review")
        self.cli("replay", "plan", "case-1", path, "--name", "stale", "--expect-readiness", ready["readiness_sha256"], expected=2)
        self.assertFalse((self.store / "experiments").exists())
        link = self.directory / "linked-input"
        link.symlink_to(self.directory / "input.txt")
        path.write_text(json.dumps({**spec, "files": [{"source": str(link), "target": "input.txt"}]}))
        self.cli("replay", "readiness", "case-1", path, expected=1)
        path.write_text(json.dumps(spec))
        state = self.cli("qualify", "show", "case-1")
        self.propose(self.proposal(), state)  # A new proposal clears human approval.
        blocked = self.cli("replay", "readiness", "case-1", path, expected=1)
        self.assertIn("human-approved", str(blocked["issues"]))

    def test_changed_task_skill_modes_settings_and_qualification_refuse_execution(self):
        _plan, _spec = self.plan()
        selection = self.directory / "selection.json"
        for change in ("task-mode", "skill-mode", "skill-content", "extra-task", "settings", "qualification"):
            with self.subTest(change=change):
                ready = self.cli("replay", "readiness", "case-1", selection)
                plan = self.cli("replay", "plan", "case-1", selection, "--name", change,
                                "--expect-readiness", ready["readiness_sha256"])
                root = self.store / "experiments" / change
                if change == "task-mode":
                    (root / "tasks" / "case-1" / "environment" / "inputs" / "input.txt").chmod(0o755)
                elif change == "skill-mode":
                    (root / "skills" / "replay" / "selected-skill" / "SKILL.md").chmod(0o755)
                elif change == "skill-content":
                    (root / "skills" / "replay" / "selected-skill" / "SKILL.md").write_text("Changed skill")
                elif change == "extra-task":
                    (root / "tasks" / "extra").mkdir()
                elif change == "settings":
                    file = root / "experiment.json"
                    file.chmod(0o600)
                    stored = json.loads(file.read_text())
                    stored["job_timeout"] = 20
                    file.write_text(json.dumps(stored))
                else:
                    state = self.cli("qualify", "show", "case-1")
                    self.propose(self.proposal(), state)
                sha = plan["plan_sha256"]
                status, _out, _error = self.execute(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
                self.assertEqual(status, 2)
                self.assertFalse((self.directory / "calls.jsonl").exists())
                self.assertFalse((self.store / "runs" / (change + "-replay") / "run.json").exists())

    request = CaptureHttpTests.request
    post = CaptureHttpTests.post
    stop = CaptureHttpTests.stop

    def test_readiness_and_plan_http_are_read_only_and_never_execute(self):
        from skill_eval.replay import ReplayReview

        plan, spec = self.plan()
        for review in (ReplayReview(Store(self.store), draft_id="case-1", selection=spec),
                       ReplayReview(Store(self.store), plan_id="one")):
            self.server = create_server(None, None, replay=review)
            self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
            self.thread.start()
            self.origin = f"http://127.0.0.1:{self.server.server_port}"
            try:
                with patch("skill_eval.runner.run_process", side_effect=AssertionError("HTTP execution")), patch("skill_eval.harbor.run_process", side_effect=AssertionError("HTTP execution")):
                    status, _, payload = self.request("GET", "/api/replay")
                    self.assertEqual(status, 200)
                    self.token = payload["token"]
                    for route in ("/api/replay/run", "/api/replay/plan", "/api/label"):
                        self.assertEqual(self.post(route, {"trust": plan["plan_sha256"]})[0], 404)
                    self.assertEqual(self.request("GET", "/api/run")[0], 404)
                    self.assertEqual(self.request("GET", "/api/replay", headers={"Host": "attacker.invalid"})[0], 403)
                    self.assertIn("textContent", self.request("GET", "/app.js")[2])
                    self.assertNotIn("innerHTML", self.request("GET", "/app.js")[2])
            finally:
                self.stop()


if __name__ == "__main__":
    unittest.main()
