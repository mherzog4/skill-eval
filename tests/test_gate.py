"""Synthetic gate acceptance at CLI and bounded external-process seams."""

import http.client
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
from skill_eval.replay import ReplayReview
from skill_eval.review import create_server
from tests import test_comparison


class GateTests(unittest.TestCase):
    directory: Path
    store: Path
    setUp = test_comparison.ComparisonTests.setUp
    cli = test_comparison.ComparisonTests.cli
    draft = test_comparison.ComparisonTests.draft
    proposal = test_comparison.ComparisonTests.proposal
    propose = test_comparison.ComparisonTests.propose
    approve = test_comparison.ComparisonTests.approve
    plan = test_comparison.ComparisonTests.plan
    base_selection = test_comparison.ComparisonTests.base_selection
    selection = test_comparison.ComparisonTests.selection
    pair = test_comparison.ComparisonTests.pair
    execute = test_comparison.ComparisonTests.execute
    run_pair = test_comparison.ComparisonTests.run_pair
    completed = test_comparison.ComparisonTests.completed

    def retained(self):
        view, old, _new = self.completed()
        view = self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"],
                        "--choice", "reject", "--note", "Synthetic retained failure.")
        kept = self.cli("comparison", "retain", "change", "--suite", "selected", "--expect-state", view["state_sha256"])
        spec = {"suites": [{"name": "selected", "suite_sha256": kept["suite_sha256"]}],
                "control": str(self.directory / "synthetic-skill"), "candidate": str(self.directory / "new-skill"),
                "agent": "nop", "model": None, "job_timeout": 1}
        path = self.directory / "gate-selection.json"
        path.write_text(json.dumps(spec))
        # A gate must not read the historical source context path.
        (self.directory / "input.txt").unlink()
        (self.directory / "calls.jsonl").unlink()
        return path, spec, old

    def gate(self):
        path, spec, old = self.retained()
        plan = self.cli("gate", "plan", path, "--name", "release")
        return plan, path, spec, old

    def run_gate(self, plan, output="correct answer", mode="ok", *consents):
        fake = self.directory / "fake_harbor.py"
        source = fake.read_text()
        if "# gate synthetic modes" not in source:
            source = source.replace("tasks = list(root.iterdir())", """# gate synthetic modes
if mode == 'regression' and 'candidate' in str(root):
    output = 'wrong answer'
if mode == 'control-fail' and 'control' in str(root):
    output = 'wrong answer'
tasks = list(root.iterdir())""")
            fake.write_text(source)
        out, err = io.StringIO(), io.StringIO()
        with patch("skill_eval.harbor.HARBOR_ARGV", [sys.executable, str(fake), output, mode, str(self.directory / "calls.jsonl")]), redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--store", str(self.store), "gate", "run", plan["gate_id"], *consents])
        return status, out.getvalue(), err.getvalue()

    def test_selected_qualified_suite_has_bounded_plan_consent_and_private_pass_report(self):
        plan, _path, _spec, _old = self.gate()
        self.assertEqual(plan["trials"], 2)
        self.assertEqual(plan["max_process_seconds"], 2)
        self.assertEqual(plan["conditions"], ["control", "candidate"])
        control = plan["entries"][0]["execution"]["control"]
        self.assertEqual(control["agent"], "nop")
        self.assertEqual(control["job_timeout"], 1)
        self.assertEqual(control["network_policy"], {"agent": "no-network", "verifier": "no-network"})
        self.assertEqual(len(control["skill"]["snapshot_sha256"]), 64)
        self.assertEqual(plan["entries"][0]["criterion_ids"], ["answer"])
        self.assertEqual(self.cli("gate", "show", "release"), plan)
        sha = plan["plan_sha256"]
        for consents in ((), ("--trust-plan", sha), ("--trust-plan", "stale", "--approve-cost", sha)):
            status, _out, _err = self.run_gate(plan, "correct answer", "ok", *consents)
            self.assertEqual(status, 2)
            self.assertFalse((self.directory / "calls.jsonl").exists())
        label = self.cli("label", "old-replay", "case-1", "--verdict", "fail", "--note", "Private synthetic label.")
        before = {p: p.read_bytes() for base in ("qualified-cases", "drafts", "suites") for p in (self.store / base).rglob("*") if p.is_file()}
        status, out, err = self.run_gate(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 0, out + err)
        report = json.loads(out)
        self.assertEqual(report["status"], "pass")
        self.assertEqual(report["cases"][0]["status"], "pass")
        self.assertIn("Gate pass", err)
        self.assertNotIn("correct answer", out + err)
        self.assertNotIn("Synthetic retained failure", out + err)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        self.assertEqual(self.cli("labels", "old-replay")["labels"]["case-1"], label)
        self.assertNotIn("Private synthetic label", out + err)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 2)
        self.assertEqual(self.cli("gate", "report", "release"), report)
        self.assertEqual(self.run_gate(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)[0], 2)

    def test_fresh_control_pass_and_candidate_failure_is_a_criterion_regression(self):
        plan, _path, _spec, _old = self.gate()
        sha = plan["plan_sha256"]
        status, out, err = self.run_gate(plan, "correct answer", "regression", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 1, out + err)
        report = json.loads(out)
        self.assertEqual(report["status"], "regression")
        case = report["cases"][0]
        self.assertEqual(case["case_id"], "case-1")
        self.assertEqual(case["criteria"], [{"criterion_id": "answer", "control": "pass", "candidate": "fail"}])
        self.assertTrue(all(len(e["run_sha256"]) == 64 for e in case["evidence"].values()))
        self.cli("gate", "report", "release", expected=1)
        self.assertNotIn("wrong answer", out + err)

    def test_confirmed_regression_is_not_hidden_by_another_failed_control(self):
        from tests import test_execution_guards
        fixture = test_execution_guards.ExecutionGuardsTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        selection = fixture.multicase()
        fake = fixture.directory / "fake_harbor.py"
        fake.write_text(fake.read_text().replace("tasks = list(root.iterdir())", """if mode == 'mixed' and ('-0-candidate' in str(root) or '-1-control' in str(root)):
    output = 'wrong answer'
tasks = list(root.iterdir())"""))
        plan = fixture.cli("gate", "plan", selection, "--name", "mixed")
        result = fixture.invoke("mixed", "gate", "run", "mixed", *fixture.approvals(plan["plan_sha256"]))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "regression")
        self.assertEqual(report["counts"]["regression"], 1)
        self.assertEqual(report["counts"]["insufficient_coverage"], 1)
        self.assertEqual([case["status"] for case in report["cases"]], ["regression", "insufficient_coverage"])
        self.assertEqual(report["cases"][0]["criteria"], [{"criterion_id": "answer", "control": "pass", "candidate": "fail"}])
        self.assertEqual(fixture.cli("gate", "report", "mixed", expected=1), report)

    def test_runtime_errors_and_missing_artifacts_are_not_regressions(self):
        plan, path, spec, _old = self.gate()
        for index, mode in enumerate(("native-error", "process-error", "missing", "timeout")):
            with self.subTest(mode=mode):
                spec["job_timeout"] = 0.2
                path.write_text(json.dumps(spec))
                name = f"error-{index}"
                plan = self.cli("gate", "plan", path, "--name", name)
                sha = plan["plan_sha256"]
                status, out, err = self.run_gate(plan, "correct answer", mode, "--trust-plan", sha, "--approve-cost", sha)
                self.assertEqual(status, 1, out + err)
                report = json.loads(out)
                self.assertEqual(report["status"], "runtime_error")
                self.assertEqual(report["counts"]["regression"], 0)

    def test_unstarted_candidate_only_and_failed_control_are_insufficient_coverage(self):
        plan, _path, _spec, _old = self.gate()
        missing = self.cli("gate", "report", "release", expected=3)
        self.assertEqual(missing["status"], "insufficient_coverage")
        sha = plan["plan_sha256"]
        status, out, err = self.run_gate(plan, "correct answer", "control-fail", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 3, out + err)
        self.assertEqual(json.loads(out)["status"], "insufficient_coverage")
        control = self.store / "runs" / "release-0-control-replay" / "run.json"
        control.unlink()
        report = self.cli("gate", "report", "release", expected=3)
        self.assertIsNone(report["cases"][0]["evidence"]["control"]["run_sha256"])
        self.assertIsNotNone(report["cases"][0]["evidence"]["candidate"]["run_sha256"])

    def test_selection_bounds_and_missing_control_refuse_planning(self):
        path, spec, _old = self.retained()
        for changes in ({"suites": []}, {"suites": spec["suites"] * 9}, {"suites": spec["suites"] * 2},
                        {"job_timeout": 0}, {"job_timeout": 301}, {"agent": "oracle"},
                        {"suites": [{"name": "missing", "suite_sha256": "bad"}]},
                        {"suites": [{"name": "selected", "suite_sha256": "stale"}]}):
            with self.subTest(changes=changes):
                path.write_text(json.dumps({**spec, **changes}))
                self.cli("gate", "plan", path, "--name", "blocked", expected=2)
                self.assertFalse((self.store / "gates" / "blocked").exists())
        del spec["control"]
        path.write_text(json.dumps(spec))
        self.cli("gate", "plan", path, "--name", "candidate-only", expected=2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_tampered_or_incompatible_context_checks_and_unchecked_runs_never_pass(self):
        plan, _path, _spec, _old = self.gate()
        sha = plan["plan_sha256"]
        paths = [self.store / "suites" / "selected" / "context" / "input.txt",
                 self.store / "experiments" / "release-0-control" / "tasks" / "case-1" / "environment" / "inputs" / "input.txt",
                 self.store / "gates" / "release" / "plan.json"]
        for path in paths:
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(b"changed inputs or plan")
                self.assertEqual(self.run_gate(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)[0], 2)
                self.cli("gate", "report", "release", expected=2)
                path.write_bytes(original)
        self.assertFalse((self.directory / "calls.jsonl").exists())
        status, _out, err = self.run_gate(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 0, err)
        path = self.store / "runs" / "release-0-candidate-replay" / "run.json"
        value = json.loads(path.read_text())
        value["records"][0]["evaluation"] = {"status": "unchecked", "checks": []}
        path.write_text(json.dumps(value))
        self.cli("gate", "report", "release", expected=2)

    def test_interrupted_gate_cannot_restart_or_pass_and_approval_tampering_is_rejected(self):
        plan, _path, _spec, _old = self.gate()
        path = self.store / "gates" / "release" / "execution.json"
        sha = plan["plan_sha256"]
        approval = {"plan_sha256": sha, "trust_plan_sha256": sha, "approve_cost_sha256": sha, "approved_at": "synthetic"}
        path.write_text(json.dumps(approval))
        report = self.cli("gate", "report", "release", expected=3)
        self.assertTrue(report["execution_approved"])
        self.assertEqual(self.run_gate(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)[0], 2)
        approval["approve_cost_sha256"] = "stale"
        path.write_text(json.dumps(approval))
        self.cli("gate", "report", "release", expected=2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_http_has_no_gate_planning_execution_or_publication_routes(self):
        plan, _path, _spec, _old = self.gate()
        review = ReplayReview(Store(self.store), plan_id="release-0-control")
        with create_server(None, None, replay=review) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                for route in ("/api/gate/run", "/api/gate/plan", "/api/gate/publish"):
                    connection.request("POST", route, json.dumps({"trust_plan": plan["plan_sha256"]}), {"Content-Type": "application/json"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 404)
                    response.read()
            finally:
                connection.close()
                server.shutdown()
                thread.join(timeout=2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_workflow_example_is_manual_synthetic_without_credentials_or_publication(self):
        root = Path(__file__).resolve().parents[1]
        example = (root / ".github/workflows/gate-example.yml").read_text()
        normal = (root / ".github/workflows/tests.yml").read_text()
        self.assertIn("workflow_dispatch:", example)
        self.assertIn("contents: read", example)
        self.assertIn("persist-credentials: false", example)
        self.assertIn("timeout-minutes: 5", example)
        self.assertIn("tests.test_gate.GateTests", example)
        for unsafe in ("pull_request", "push:", "secrets.", "id-token:", "upload-artifact", "inputs.", "ref:", "self-hosted", "skill-eval gate run"):
            self.assertNotIn(unsafe, example)
        guard = normal.split("if: >-", 1)[1].split("runs-on:", 1)[0]
        self.assertEqual(" ".join(guard.split()),
                         "github.event_name == 'push' && github.repository == 'mherzog4/skill-eval' && "
                         "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)")
        self.assertIn("!/.github/workflows/gate-example.yml", (root / ".gitignore").read_text())

    def test_changed_or_unapproved_qualification_blocks_gate_without_changing_labels(self):
        path, spec, _old = self.retained()
        state = self.cli("qualify", "show", "case-1")
        self.propose(self.proposal(check={"id": "other", "kind": "contains", "text": "correct answer"}), state)
        self.cli("gate", "plan", path, "--name", "changed-check", expected=2)
        self.assertFalse((self.directory / "calls.jsonl").exists())
        self.assertFalse((self.store / "gates" / "changed-check").exists())


if __name__ == "__main__":
    unittest.main()
