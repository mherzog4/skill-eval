"""Qualification acceptance at the public CLI and local HTTP seams; synthetic data only."""

import json
import unittest
from pathlib import Path

from tests import test_capture


class QualificationCliTests(unittest.TestCase):
    directory: Path
    export: Path
    store: Path
    setUp = test_capture.CaptureCliTests.setUp
    cli = test_capture.CaptureCliTests.cli

    def draft(self):
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"failure": "Synthetic wrong answer."}))
        preview = self.cli("capture", self.export, "--edits", edits)
        return self.cli("capture", self.export, "--edits", edits, "--approve", "--expect-preview", preview["preview_sha256"], "--draft-id", "case-1")

    def proposal(self, **changes):
        value = {"task_id": "item-0", "broken_item_id": "item-1", "outcome": "Return the approved synthetic answer for the selected task.",
                 "check": {"id": "answer", "kind": "contains", "text": "correct answer"},
                 "correct_result": {"case_id": "case-1", "status": "ok", "output": "correct answer"}}
        return {**value, **changes}

    def propose(self, value, state, expected=0):
        file = self.directory / "proposal.json"
        file.write_text(json.dumps(value))
        return self.cli("qualify", "propose", "case-1", file, "--revision", state["revision"], "--expect-state", state["state_sha256"], expected=expected)

    def approve(self, state, expected=0):
        return self.cli("qualify", "approve", "case-1", "--revision", state["revision"], "--expect-state", state["state_sha256"],
                        "--approve", "--note", "I checked the selected task and correct result; this is the intended outcome.", expected=expected)

    def test_proposal_evidence_explicit_approval_and_reload_are_separate(self):
        draft = self.draft()
        initial = self.cli("qualify", "show", "case-1")
        self.assertFalse(initial["gate_eligible"])
        proposed = self.propose(self.proposal(), initial)
        self.assertEqual(proposed["status"], "awaiting_approval")
        self.assertEqual(proposed["evidence"]["broken"]["status"], "fail")
        self.assertEqual(proposed["evidence"]["correct"]["status"], "pass")
        self.assertIsNone(proposed["approval"])
        self.assertFalse(proposed["gate_eligible"])
        approved = self.approve(proposed)
        self.assertEqual(approved["status"], "qualified")
        self.assertTrue(approved["gate_eligible"])
        self.assertEqual(self.cli("qualify", "show", "case-1"), approved)
        self.assertEqual(self.cli("draft", "show", "case-1"), draft)
        self.cli("check", "case-1", expected=2)
        self.assertEqual(len(approved["proposal"]["check_sha256"]), 64)
        self.assertEqual(len(approved["proposal"]["broken_sha256"]), 64)
        self.assertEqual(len(approved["proposal"]["correct_sha256"]), 64)

    def test_changes_invalidate_approval_and_stale_edits_cannot_restore_it(self):
        self.draft()
        initial = self.cli("qualify", "show", "case-1")
        approved = self.approve(self.propose(self.proposal(), initial))
        changed = self.propose(self.proposal(check={"id": "answer", "kind": "not_contains", "text": "SECRET"}), approved)
        self.assertIsNone(changed["approval"])
        self.assertFalse(changed["gate_eligible"])
        self.approve(approved, expected=2)
        self.propose(self.proposal(), approved, expected=2)
        self.assertEqual(self.cli("qualify", "show", "case-1"), changed)
        again = self.approve(changed)
        changed = self.propose(self.proposal(correct_result={"case_id": "case-1", "status": "ok", "output": "another correct answer"}), again)
        self.assertIsNone(changed["approval"])
        self.assertFalse(changed["gate_eligible"])
        # Selecting another captured fixture must clear approval, even with the same check.
        again = self.approve(changed)
        changed = self.propose(self.proposal(broken_item_id="item-4"), again)
        self.assertIsNone(changed["approval"])
        self.assertNotEqual(changed["proposal"]["broken_sha256"], again["proposal"]["broken_sha256"])
        self.assertEqual(changed["revision"], 7)

    def test_missing_invalid_unchecked_and_error_cases_cannot_qualify(self):
        self.draft()
        state = self.cli("qualify", "show", "case-1")
        invalid = [self.proposal(outcome=""), self.proposal(task_id="item-1"), self.proposal(broken_item_id="missing"),
                   self.proposal(check={"id": "code", "kind": "execute", "code": "raise Exception()"}),
                   self.proposal(check=[]), self.proposal(correct_result=None),
                   self.proposal(check={"id": "loaded", "kind": "tool_called", "tool": "read"})]
        missing = self.proposal()
        del missing["correct_result"]
        invalid.append(missing)
        for spec in invalid:
            with self.subTest(spec=spec):
                self.propose(spec, state, expected=2)
                self.assertEqual(self.cli("qualify", "show", "case-1"), state)
        rejected = [self.proposal(check={"id": "both", "kind": "contains", "text": "answer"}),
                    self.proposal(correct_result={"case_id": "case-1", "status": "ok", "output": "still wrong"}),
                    self.proposal(correct_result={"case_id": "case-1", "status": "error", "error": "Synthetic runner failure"}),
                    self.proposal(check={"id": "reward", "kind": "harbor_reward", "reward": "success"})]
        for spec in rejected:
            with self.subTest(spec=spec):
                state = self.propose(spec, state)
                self.assertEqual(state["status"], "rejected")
                self.assertFalse(state["gate_eligible"])
                self.approve(state, expected=2)
        state = self.propose(self.proposal(), state)
        self.cli("qualify", "approve", "case-1", "--revision", state["revision"], "--expect-state", state["state_sha256"], "--note", "Not explicitly approved", expected=2)
        self.cli("qualify", "approve", "case-1", "--revision", state["revision"], "--expect-state", state["state_sha256"], "--approve", "--note", "", expected=2)
        self.cli("qualify", "approve", "case-1", "--revision", state["revision"], "--expect-state", "stale", "--approve", "--note", "Checked", expected=2)
        self.assertEqual(self.cli("qualify", "show", "case-1"), state)

    def test_private_storage_rejects_symlinks_shared_files_and_tampered_evidence(self):
        self.draft()
        initial = self.cli("qualify", "show", "case-1")
        folder = self.store / "qualified-cases"
        elsewhere = self.directory / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        folder.symlink_to(elsewhere, target_is_directory=True)
        self.propose(self.proposal(), initial, expected=2)
        self.cli("qualify", "show", "case-1", expected=2)
        self.assertEqual(list(elsewhere.iterdir()), [])
        folder.unlink()
        proposed = self.propose(self.proposal(), initial)
        file = folder / "case-1" / "1.json"
        original = file.read_bytes()
        for path in (folder, folder / "case-1", file):
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        file.chmod(0o644)
        self.cli("qualify", "show", "case-1", expected=2)
        file.chmod(0o600)
        file.unlink()
        file.symlink_to(self.export)
        self.cli("qualify", "show", "case-1", expected=2)
        file.unlink()
        saved = json.loads(original)
        for key, changed in (("evidence", {"broken": {"status": "fail"}, "correct": {"status": "pass"}}),
                             ("approval", {"approved": True}), ("proposal", {}),
                             ("proposal", {**saved["proposal"], "evaluator_sha256": "0" * 64})):
            file.write_text(json.dumps({**saved, key: changed}))
            file.chmod(0o600)
            self.cli("qualify", "show", "case-1", expected=2)
        file.write_bytes(original)
        self.assertEqual(self.cli("qualify", "show", "case-1"), proposed)
        self.cli("qualify", "show", "../escape", expected=2)
        supplied = self.directory / "proposal-link.json"
        supplied.symlink_to(self.export)
        self.cli("qualify", "propose", "case-1", supplied, "--revision", proposed["revision"], "--expect-state", proposed["state_sha256"], expected=2)
        self.assertEqual(self.cli("qualify", "show", "case-1"), proposed)


class QualificationHttpTests(unittest.TestCase):
    setUp = test_capture.CaptureCliTests.setUp
    cli = test_capture.CaptureCliTests.cli
    draft = QualificationCliTests.draft
    proposal = QualificationCliTests.proposal
    request = test_capture.CaptureHttpTests.request
    post = test_capture.CaptureHttpTests.post
    stop = test_capture.CaptureHttpTests.stop
    directory: Path
    export: Path
    store: Path

    def test_local_review_proposal_approval_reload_and_security(self):
        import threading

        from skill_eval.qualification import QualificationReview
        from skill_eval.review import create_server

        self.draft()
        self.server = create_server(None, None, qualification=QualificationReview(self.store, "case-1"))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        status, _, initial = self.request("GET", "/api/qualification")
        self.assertEqual(status, 200)
        self.token = initial["token"]
        state = initial["qualification"]
        body = {"revision": state["revision"], "state_sha256": state["state_sha256"], "proposal": self.proposal()}
        for route in ("/api/qualification/propose", "/api/qualification/propose-text"):
            for headers in ({}, {"Content-Type": "application/json", "Origin": "https://attacker.invalid", "X-Review-Token": self.token},
                            {"Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": "wrong"}):
                self.assertEqual(self.post(route, body, headers)[0], 403)
        response = self.post("/api/qualification/propose", body)
        self.assertEqual(response[0], 200)
        state = response[2]["qualification"]
        self.assertEqual(state["status"], "awaiting_approval")
        approval = {"revision": state["revision"], "state_sha256": state["state_sha256"], "approve": False, "note": "Human checked task and fixtures."}
        self.assertEqual(self.post("/api/qualification/approve", approval)[0], 400)
        response = self.post("/api/qualification/approve", {**approval, "approve": True})
        self.assertEqual(response[0], 200)
        self.assertEqual(response[2]["qualification"]["status"], "qualified")
        self.assertEqual(self.post("/api/qualification/propose", body)[0], 409)
        self.assertEqual(self.request("GET", "/api/qualification")[2]["qualification"], response[2]["qualification"])
        self.assertEqual(self.request("GET", "/api/run")[0], 404)
        script = self.request("GET", "/app.js")[2]
        self.assertIn("textContent", script)
        self.assertNotIn("innerHTML", script)
        self.assertIn("/api/qualification/propose", script)
        self.assertIn("/api/qualification/approve", script)
        self.assertEqual(self.cli("qualify", "show", "case-1"), response[2]["qualification"])

        # Browser editors transport JSON as strings; the dictionary API above stays unchanged.
        state = response[2]["qualification"]
        numbers = {"large": 9007199254740993, "negative": -9007199254740993,
                   "fraction": 1.2345678901234567, "negative_zero": -0.0,
                   "small": 5e-324, "large_float": 1e300, "integer_float": 1.0}
        check = {"id": "exact", "kind": "json_equals", "path": [], "value": numbers}
        correct = {"case_id": "case-1", "status": "ok", "output": json.dumps(numbers), "metadata": numbers}
        spec = self.proposal(check=json.dumps(check), correct_result=json.dumps(correct))
        body = {"revision": state["revision"], "state_sha256": state["state_sha256"], "proposal": spec}
        status, _, data = self.post("/api/qualification/propose-text", body)
        self.assertEqual(status, 200)
        state = data["qualification"]
        self.assertEqual(state["status"], "awaiting_approval")
        self.assertEqual(state["proposal"]["spec"], self.proposal(check=check, correct_result=correct))
        for key, value in (("check", check), ("correct_result", correct), ("evidence", state["evidence"])):
            self.assertEqual(data["display"][key], json.dumps(value, indent=2, ensure_ascii=True))
        self.assertEqual(self.post("/api/qualification/propose-text", body)[0], 409)
        status, _, data = self.post("/api/qualification/approve", {
            "revision": state["revision"], "state_sha256": state["state_sha256"], "approve": True, "note": "Checked exact numeric criteria and fixture."})
        self.assertEqual(status, 200)
        self.assertEqual(data["qualification"]["status"], "qualified")
        self.assertEqual(data["display"]["approval"], json.dumps(data["qualification"]["approval"], indent=2, ensure_ascii=True))
        self.assertEqual(self.request("GET", "/api/qualification")[2]["display"], data["display"])
        self.assertEqual(self.cli("qualify", "show", "case-1"), data["qualification"])
        state = data["qualification"]
        for field in ("check", "correct_result"):
            for invalid in ('{"malformed":', '{"duplicate":1,"duplicate":2}', 'NaN', '1e999', {}, " " * 65537):
                with self.subTest(field=field, invalid=repr(invalid)[:80]):
                    body = {"revision": state["revision"], "state_sha256": state["state_sha256"],
                            "proposal": {**spec, field: invalid}}
                    self.assertEqual(self.post("/api/qualification/propose-text", body)[0], 400)
                    self.assertEqual(self.request("GET", "/api/qualification")[2]["qualification"], state)


if __name__ == "__main__":
    unittest.main()
