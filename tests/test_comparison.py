"""Synthetic comparison through CLI, HTTP and bounded external Harbor processes."""

import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from skill_eval import cli
from skill_eval.comparison import ComparisonReview
from skill_eval.core import Store
from skill_eval.review import create_server
from tests.test_capture import CaptureHttpTests
from tests.test_replay import ReplayTests


class ComparisonTests(unittest.TestCase):
    setUp = ReplayTests.setUp
    cli = ReplayTests.cli
    draft = ReplayTests.draft
    proposal = ReplayTests.proposal
    propose = ReplayTests.propose
    approve = ReplayTests.approve
    plan = ReplayTests.plan
    base_selection = ReplayTests.selection
    execute = ReplayTests.execute
    directory: Path
    store: Path

    def selection(self):
        path, spec = self.base_selection()
        if getattr(self, "executable_input", False):
            (self.directory / "input.txt").chmod(0o755)
        return path, spec

    def pair(self):
        old, spec = self.plan("old")
        skill = self.directory / "new-skill"
        skill.mkdir()
        (skill / "SKILL.md").write_text("Synthetic revised skill.")
        spec["skill"] = str(skill)
        selection = self.directory / "selection.json"
        selection.write_text(json.dumps(spec))
        ready = self.cli("replay", "readiness", "case-1", selection)
        new = self.cli("replay", "plan", "case-1", selection, "--name", "new", "--expect-readiness", ready["readiness_sha256"])
        pair = self.cli("comparison", "plan", "old", "new", "--name", "change")
        return pair, old, new

    def test_selected_pair_keeps_case_fingerprints_and_output_first_evidence(self):
        pair, old, new = self.pair()
        self.assertEqual(pair["trials"], 2)
        self.assertEqual(pair["conditions"], ["old", "new"])
        self.assertEqual(pair["old"]["case_sha256"], pair["new"]["case_sha256"])
        self.assertNotEqual(pair["old"]["skill"], pair["new"]["skill"])
        for plan, output in ((old, "wrong answer"), (new, "correct answer")):
            sha = plan["plan_sha256"]
            status, out, error = self.execute(plan, output, "ok", "--trust-plan", sha, "--approve-cost", sha)
            self.assertEqual(status, 1 if plan == old else 0, out + error)
        view = self.cli("comparison", "show", "change")
        self.assertEqual(view["artifacts"]["old"]["output"], "wrong answer")
        self.assertEqual(view["artifacts"]["old"]["first_failure"]["id"], "answer")
        self.assertEqual(view["artifacts"]["new"]["evaluation"]["status"], "pass")
        self.assertEqual(view["artifacts"]["new"]["activation"]["status"], "unknown")
        self.assertEqual(view["comparison"]["improvements"], ["case-1"])
        self.assertIsNone(view["decision"])
        self.assertIn("Single-trial", view["warning"])
        self.assertEqual(self.cli("comparison", "show", "change"), view)

    def run_pair(self, pair, old, mode="ok", *consents):
        self.execute(old)  # Write the existing executable fake; no consent means no execution.
        fake = self.directory / "fake_harbor.py"
        if mode == "new-native-error":
            fake.write_text(fake.read_text().replace("if mode == 'native-error':",
                                                    "if mode == 'new-native-error' and root.parent.name == 'new':"))
        out, err = io.StringIO(), io.StringIO()
        with patch("skill_eval.harbor.HARBOR_ARGV", [sys.executable, str(fake), "wrong answer", mode, str(self.directory / "calls.jsonl")]), redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--store", str(self.store), "comparison", "run", pair["comparison_id"], *consents])
        return status, out.getvalue(), err.getvalue()

    def completed(self, mode="ok"):
        pair, old, new = self.pair()
        sha = pair["pair_sha256"]
        status, out, error = self.run_pair(pair, old, mode, "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 1, out + error)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 2)
        return json.loads(out), old, new

    def test_pair_consent_is_exact_and_adopting_does_not_change_failure_or_error(self):
        pair, old, _new = self.pair()
        for trust, cost in ((old["plan_sha256"], pair["pair_sha256"]), (pair["pair_sha256"], "stale")):
            status, _out, _error = self.run_pair(pair, old, "ok", "--trust-plan", trust, "--approve-cost", cost)
            self.assertEqual(status, 2)
            self.assertFalse((self.directory / "calls.jsonl").exists())
        sha = pair["pair_sha256"]
        status, out, error = self.run_pair(pair, old, "new-native-error", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 1, out + error)
        view = json.loads(out)
        self.assertEqual(view["artifacts"]["new"]["runtime"]["phase"], "agent_execution")
        for choice, note in (("pass", "Invalid outcome"), ("adopt", "")):
            self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"], "--choice", choice, "--note", note, expected=2)
        self.cli("comparison", "decide", "change", "--expect-state", "stale", "--choice", "adopt", "--note", "Reviewed", expected=2)
        decided = self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"], "--choice", "adopt", "--note", "Record choice, not a pass.")
        self.assertEqual(decided["decision"]["choice"], "adopt")
        self.assertEqual(decided["artifacts"]["new"]["evaluation"]["status"], "error")
        self.assertEqual(decided["artifacts"]["new"]["human_labels"], {})
        self.assertEqual(self.cli("comparison", "show", "change"), decided)
        self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"], "--choice", "reject", "--note", "Stale", expected=2)
        status, _out, _err = self.run_pair(pair, old, "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 2)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 2)

    def test_incompatible_context_and_qualification_block_comparison(self):
        _pair, _old, _new = self.pair()
        selection = self.directory / "selection.json"
        (self.directory / "input.txt").write_text("Changed task input")
        ready = self.cli("replay", "readiness", "case-1", selection)
        self.cli("replay", "plan", "case-1", selection, "--name", "changed", "--expect-readiness", ready["readiness_sha256"])
        self.cli("comparison", "plan", "old", "changed", "--name", "blocked", expected=2)
        self.cli("comparison", "plan", "old", "old", "--name", "same", expected=2)
        # Mutable source paths cannot alter the sealed pair, but changed qualification invalidates it.
        self.assertEqual(self.cli("comparison", "show", "change")["trials"], 2)
        state = self.cli("qualify", "show", "case-1")
        self.propose(self.proposal(), state)
        self.cli("comparison", "show", "change", expected=2)
        self.assertFalse((self.store / "comparisons" / "blocked").exists())

    def test_stale_snapshots_and_completed_pairs_cannot_trigger_extra_trials(self):
        pair, old, _new = self.pair()
        path = self.store / "experiments" / "new" / "skills" / "replay" / "selected-skill" / "SKILL.md"
        path.write_text("Changed after pair review")
        sha = pair["pair_sha256"]
        status, _out, _err = self.run_pair(pair, old, "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_pair_execution_is_single_use_even_after_interruption(self):
        pair, old, _new = self.pair()
        # Simulate a process stop after the durable approval claim but before results.
        path = self.store / "comparisons" / "change" / "execution.json"
        path.write_text(json.dumps({"pair_sha256": pair["pair_sha256"], "trust_plan_sha256": pair["pair_sha256"],
                                    "approve_cost_sha256": pair["pair_sha256"], "approved_at": "2025-01-01T00:00:00+00:00"}))
        path.chmod(0o600)
        view = self.cli("comparison", "show", "change")
        self.assertEqual(view["execution_approval"]["pair_sha256"], pair["pair_sha256"])
        self.assertEqual(view["artifacts"]["old"]["status"], "unrecorded")
        sha = pair["pair_sha256"]
        status, _out, _err = self.run_pair(pair, old, "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 2)
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_retention_requires_decision_and_changed_context_modes_invalidate_suite(self):
        view, _old, _new = self.completed()
        self.cli("comparison", "retain", "change", "--suite", "blocked", "--expect-state", view["state_sha256"], expected=2)
        view = self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"], "--choice", "defer", "--note", "Synthetic failure retained, not adopted.")
        kept = self.cli("comparison", "retain", "change", "--suite", "case", "--expect-state", view["state_sha256"])
        path = self.store / "suites" / "case"
        context = path / "context" / "input.txt"
        context.chmod(0o700)
        self.cli("suite", "show", "case", expected=2)
        context.chmod(0o600)
        (path / "context").chmod(0o755)
        self.cli("suite", "show", "case", expected=2)
        (path / "context").chmod(0o700)
        self.assertEqual(self.cli("suite", "show", "case"), kept)
        (path / "suite.json").chmod(0o644)
        self.cli("suite", "show", "case", expected=2)
        (path / "suite.json").chmod(0o600)
        saved = json.loads((path / "suite.json").read_text())
        saved["case"]["expectation"]["check"]["text"] = "changed expectation"
        (path / "suite.json").write_text(json.dumps(saved))
        self.cli("suite", "show", "case", expected=2)
        self.cli("suite", "export", "case", self.directory / "no-export", "--expect-suite", kept["suite_sha256"], expected=2)
        self.assertFalse((self.directory / "no-export").exists())

    def test_retained_suite_round_trip_preserves_approval_and_rebinds_only_equal_bytes(self):
        self.executable_input = True
        view, _old, _new = self.completed()
        view = self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"], "--choice", "reject", "--note", "Keep this failure as a regression case.")
        kept = self.cli("comparison", "retain", "change", "--suite", "regression", "--expect-state", view["state_sha256"])
        self.assertEqual(kept["case"]["qualification"]["status"], "qualified")
        self.assertEqual(kept["case"]["expectation"]["check"], self.proposal()["check"])
        self.assertEqual(kept["case"]["context"]["executable_files"], ["input.txt"])
        self.assertEqual(kept["provenance"]["plans"]["old"]["agent"], "nop")
        self.assertEqual(kept["provenance"]["plans"]["old"]["case_sha256"], view["old"]["case_sha256"])
        self.assertEqual(self.cli("suite", "show", "regression"), kept)
        self.cli("comparison", "retain", "change", "--suite", "stale", "--expect-state", "stale", expected=2)
        destination = self.directory / "portable"
        sha = kept["suite_sha256"]
        self.cli("suite", "export", "regression", destination, "--expect-suite", sha)
        manifest = (destination / "suite.json").read_text()
        self.assertNotIn(str(self.directory), manifest)
        self.assertNotIn('"selection"', manifest)
        other = self.directory / "other-store"
        imported = self.cli("--store", other, "suite", "import", destination, "--name", "imported", "--expect-suite", sha)
        self.assertEqual(imported, kept)
        original = (destination / "suite.json").read_text()
        for corrupt in ({"schema_version": 1, "kind": "retained_case_suite", "case": {}, "provenance": {}},
                        {**json.loads(original), "provenance": {"pair_sha256": "x", "runs": [], "skills": {}, "decision": {}, "comparison": {}}}):
            (destination / "suite.json").write_text(json.dumps(corrupt))
            self.cli("--store", other, "suite", "import", destination, "--name", "malformed", "--expect-suite", sha, expected=2)
        (destination / "suite.json").write_text(original)
        self.assertEqual(self.cli("--store", other, "suite", "show", "imported"), kept)
        rebound = self.directory / "rebound"
        rebound.mkdir()
        (rebound / "input.txt").write_text("Synthetic input")
        (rebound / "input.txt").chmod(0o700)
        bound = self.cli("--store", other, "suite", "rebind", "imported", rebound, "--expect-suite", sha)
        self.assertTrue(bound["requires_new_plan_approval"])
        self.assertEqual(bound["historical_replay"], "unavailable")
        self.assertEqual(bound["files"][0]["target"], "input.txt")
        (rebound / "input.txt").write_text("Changed input")
        self.cli("--store", other, "suite", "rebind", "imported", rebound, "--expect-suite", sha, expected=2)
        (destination / "context" / "input.txt").write_text("Changed portable input")
        self.cli("--store", other, "suite", "import", destination, "--name", "changed", "--expect-suite", sha, expected=2)
        self.assertEqual(self.cli("--store", other, "suite", "show", "imported"), kept)
        for path in (other / "suites" / "imported").rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    request = CaptureHttpTests.request
    post = CaptureHttpTests.post
    stop = CaptureHttpTests.stop

    def test_http_decision_reload_conflict_and_no_execution_routes(self):
        view, _old, _new = self.completed()
        review = ComparisonReview(Store(self.store), "change")
        with create_server(None, None, comparison=review) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.server, self.thread = server, thread
            self.origin = f"http://127.0.0.1:{server.server_port}"
            self.addCleanup(self.stop)
            status, _headers, value = self.request("GET", "/api/comparison")
            self.assertEqual(status, 200)
            self.token = value.pop("token")
            self.assertEqual(value, view)
            self.assertIn("Old artifact", self.request("GET", "/")[2])
            self.assertIn("New artifact", self.request("GET", "/")[2])
            script = self.request("GET", "/app.js")[2]
            self.assertIn("textContent", script)
            self.assertNotIn("innerHTML", script)
            self.assertIn("/api/comparison/decision", script)
            body = {"state_sha256": view["state_sha256"], "choice": "adopt", "note": "Explicit synthetic choice."}
            status, _headers, saved = self.post("/api/comparison/decision", body)
            self.assertEqual(status, 200)
            self.assertEqual(saved["artifacts"]["new"]["evaluation"]["status"], "fail")
            status, _headers, _data = self.post("/api/comparison/decision", body)
            self.assertEqual(status, 409)
            for route in ("/api/comparison/run", "/api/comparison/retain", "/api/replay/run"):
                self.assertEqual(self.post(route, body)[0], 404)
            status, _headers, loaded = self.request("GET", "/api/comparison")
            self.assertEqual(loaded["decision"], saved["decision"])
            self.assertEqual(status, 200)


if __name__ == "__main__":

    unittest.main()
