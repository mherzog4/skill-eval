"""Safe Harbor diagnostics at CLI, HTTP, and external process boundaries."""

import http.client
import json
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from skill_eval.core import Store
from skill_eval.review import create_server
from tests import test_harbor as fixtures


class DiagnosticTests(unittest.TestCase):
    store: Store
    suite: Path
    skill: Path
    process: MagicMock

    setUp = fixtures.HarborTests.setUp
    prepare = fixtures.HarborTests.prepare
    fill = fixtures.HarborTests.fill
    trial = fixtures.HarborTests.trial
    experiment = fixtures.HarborTests.experiment
    snapshot = fixtures.HarborTests.snapshot
    write_json = fixtures.HarborTests.write_json
    invoke = fixtures.HarborTests.invoke

    def report_and_review(self, plan):
        status, output, error = self.invoke("import", plan["experiment_id"])
        self.assertEqual(status, 1, error + output)
        report = json.loads(output)["runs"][1]["diagnostics"][0]
        run = self.store.load(plan["conditions"][1]["run_id"])
        self.assertEqual(run["records"][0]["evaluation"]["status"], "error")
        with create_server(self.store, run) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request("GET", "/api/run")
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                payload = json.loads(response.read())
                self.assertEqual(payload["display"][0]["diagnostic"], report["diagnostic"])
                self.assertEqual(payload["labels"], {})
            finally:
                connection.close()
                server.shutdown()
                thread.join(timeout=2)
        self.process.assert_not_called()
        return report["diagnostic"]

    def test_native_setup_timeout_and_verifier_failures_are_distinct_and_safe(self):
        for kind, phase, category in (("EnvironmentStartTimeoutError", "environment_setup", "setup_failed"),
                                      ("AgentTimeoutError", "agent_execution", "agent_timeout"),
                                      ("bad-reward", "grading", "invalid_verifier_reward"),
                                      ("UnrecognizedError", "unknown", "insufficient_evidence")):
            with self.subTest(kind=kind):
                plan = self.prepare()
                self.fill(plan)
                trial, native = self.trial(plan, plan["conditions"][1])
                if kind == "bad-reward":
                    native["verifier_result"]["rewards"]["reward"] = "secret-provider-error"
                else:
                    native["exception_info"] = {"exception_type": kind,
                                                "exception_message": "secret-provider-error",
                                                "exception_traceback": "private-source-hidden-reasoning"}
                self.write_json(trial / "result.json", native)
                diagnostic = self.report_and_review(plan)
                self.assertEqual((diagnostic["phase"], diagnostic["category"]), (phase, category))
                saved = (self.store.runs / plan["conditions"][1]["run_id"] / "run.json").read_text()
                self.assertNotIn("secret-provider-error", saved)
                self.assertNotIn("private-source-hidden-reasoning", saved)

    def test_command_errors_are_safe_and_later_conditions_are_not_started(self):
        self.process.side_effect = None
        self.process.return_value = {"error": "synthetic-provider-secret", "stdout": b"private-source",
                                     "stderr": b"Authorization: synthetic-secret", "duration_ms": 1}
        status, output, error = self.invoke("run", self.suite, "--name", "safe-command",
                                           "--variant", f"candidate={self.skill}", "--agent", "oracle", "--trust-harbor")
        self.assertEqual(status, 1, error + output)
        report = json.loads(output)
        self.assertEqual(report["runs"][0]["diagnostics"][0]["diagnostic"]["phase"], "unknown")
        self.assertEqual(report["runs"][1]["diagnostics"][0]["diagnostic"]["category"], "not_started")
        for path in self.store.root.rglob("*.json"):
            raw = path.read_text()
            for secret in ("synthetic-provider-secret", "private-source", "Authorization: synthetic-secret"):
                self.assertNotIn(secret, raw)

    def test_expired_access_is_an_incomplete_condition_not_a_skill_failure(self):
        plan = self.prepare(agent="pi", model="openai-codex/synthetic", pi_oauth=True)
        self.fill(plan)
        from skill_eval.pi_oauth import AGENT_IMPORT
        for condition in plan["conditions"]:
            trial, native = self.trial(plan, condition)
            native["config"]["agent"]["name"] = AGENT_IMPORT
            native["agent_result"] = {"metadata": {"pi": {"failure_code": "access_expired"}}}
            self.write_json(trial / "result.json", native)
        diagnostic = self.report_and_review(plan)
        self.assertEqual((diagnostic["phase"], diagnostic["category"]), ("authentication", "access_expired"))
        self.assertIn("did not complete", diagnostic["detail"])
        self.assertIn("Earlier conditions may have made model calls", diagnostic["detail"])
        self.assertIn("fresh approved attempt", diagnostic["next_step"])

    def test_readiness_is_passive_until_explicit_consent_and_never_runs_tasks(self):
        plan = self.prepare()
        status, output, error = self.invoke("readiness", plan["experiment_id"])
        self.assertEqual(status, 0, error)
        self.assertEqual(json.loads(output)["checks"][0]["status"], "unknown")
        self.process.assert_not_called()
        self.process.side_effect = None
        self.process.return_value = {"error": None, "stdout": b"secret-docker-output", "stderr": b"", "duration_ms": 1}
        status, output, error = self.invoke("readiness", plan["experiment_id"], "--approve-readiness")
        self.assertEqual(status, 0, error)
        self.assertEqual(json.loads(output)["checks"][0]["status"], "pass")
        self.process.assert_called_once_with(["docker", "info", "--format", "{{.ServerVersion}}"], b"", 15)
        self.assertNotIn("secret-docker-output", output)
        for condition in plan["conditions"]:
            self.assertFalse((self.store.runs / condition["run_id"] / "run.json").exists())

    def test_missing_legacy_evidence_stays_unknown_without_resolving_credentials(self):
        plan = self.prepare()
        diagnostic = self.report_and_review(plan)
        self.assertEqual((diagnostic["phase"], diagnostic["category"]), ("unknown", "insufficient_evidence"))
        run = self.store.load(plan["conditions"][1]["run_id"])
        self.assertEqual(run["records"][0]["result"]["metadata"], {})

    def test_missing_declared_output_has_actionable_collection_diagnostic(self):
        plan = self.prepare()
        self.fill(plan)
        trial, _ = self.trial(plan, plan["conditions"][1])
        (trial / "artifacts" / "answer.txt").unlink()
        diagnostic = self.report_and_review(plan)
        self.assertEqual((diagnostic["phase"], diagnostic["category"]),
                         ("output_collection", "missing_declared_output"))
        self.assertIn("declared", diagnostic["next_step"])
