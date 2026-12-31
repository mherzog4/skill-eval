"""Model-free redaction tests at the capture-to-qualification boundary."""

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from skill_eval.capture import Capture, Drafts
from skill_eval.core import Invalid, canonical, parse_json
from skill_eval.qualification import evidence, proposal, qualifies
from tests import test_capture


class CaptureRedactionTests(unittest.TestCase):
    directory: Path
    export: Path
    store: Path
    setUp = test_capture.CaptureCliTests.setUp
    cli = test_capture.CaptureCliTests.cli

    def capture(self, draft_id="redacted"):
        source = test_capture.events()
        source[3]["message"].update(model="SECRET-model", provider="SECRET-provider", api="SECRET-api")
        source[4].update(toolName="SECRET-tool", toolCallId="SECRET-call")
        source[4]["args"].update(nested=[{"value": 'SECRET "quoted" \\path\nnext',
                                                  "types": [True, False, None, 7, 1.5]}])
        source[5].update(toolName="SECRET-tool", toolCallId="SECRET-call")
        self.export.write_text(json.dumps(source))
        artifact = self.directory / "SECRET-artifact.txt"
        artifact.write_text('SECRET "quoted" \\path\nnext')
        return Capture(self.store, export=self.export, artifacts=[artifact], draft_id=draft_id)

    def save_and_restart(self, capture, preview):
        saved = capture.update("/api/capture/save", {"approve": True, "preview_sha256": preview["preview_sha256"]})["draft"]
        self.assertEqual(Capture(self.store, draft_id=capture.draft_id).view()["draft"], saved)
        self.assertEqual(Drafts(self.store).load(capture.draft_id), saved)
        return saved

    def assert_qualifies(self, draft, item):
        spec = {"task_id": "item-0", "broken_item_id": item["id"], "outcome": "Return the correct answer.",
                "check": {"id": "answer", "kind": "contains", "text": "correct answer"},
                "correct_result": {"case_id": draft["draft_id"], "status": "ok", "output": "correct answer"}}
        proposed = proposal(draft, spec)
        self.assertTrue(qualifies(evidence(proposed)))
        output = parse_json(item["text"])
        self.assertEqual(proposed["broken"]["result"]["output"], output["content" if item["kind"] == "artifact" else "output"])
        if item["kind"] == "tool_result":
            step = proposed["broken"]["result"]["steps"][0]
            self.assertEqual(step["tool"], output["tool"])
            self.assertIn("error", step)

    def test_literal_replacements_survive_save_restart_and_proposal(self):
        for index, replacement in enumerate(['"removed"', "line\nbreak", r"\path\1", "[removed]", "", '"\\\n', "é"]):
            with self.subTest(replacement=replacement):
                capture = self.capture(f"redacted-{index}")
                initial = capture.view()["preview"]
                removed = next(item["id"] for item in initial["items"] if item["kind"] == "assistant")
                clean = capture.update("/api/capture/preview", {
                    "remove": [removed], "redact": [{"find": "SECRET", "replace": replacement}],
                    "failure": "SECRET wrong result"})["preview"]
                self.assertEqual(clean["failure"], replacement + " wrong result")
                self.assertNotIn(removed, [item["id"] for item in clean["items"]])
                self.assertNotEqual(initial["preview_sha256"], clean["preview_sha256"])
                self.assertIn(replacement, clean["items"][0]["text"])
                with self.assertRaises(Invalid):
                    capture.update("/api/capture/save", {"approve": True, "preview_sha256": initial["preview_sha256"]})
                draft = self.save_and_restart(capture, clean)
                persisted = (self.store / "drafts" / capture.draft_id / "draft.json").read_text()
                self.assertNotIn("SECRET", persisted)
                for item in draft["items"]:
                    self.assertEqual(set(item), {"id", "kind", "text"})
                    if item["kind"] == "tool_call":
                        call = parse_json(item["text"])
                        self.assertEqual(set(call), {"tool", "call_id", "arguments"})
                        self.assertEqual(call["arguments"]["nested"][0]["value"], replacement + ' "quoted" \\path\nnext')
                        self.assertEqual(call["arguments"]["nested"][0]["types"], [True, False, None, 7, 1.5])
                    elif item["kind"] == "version":
                        self.assertEqual(parse_json(item["text"]), {"api": replacement + "-api", "model": replacement + "-model", "provider": replacement + "-provider"})
                    elif item["kind"] in ("artifact", "tool_result"):
                        self.assert_qualifies(draft, item)
                with self.assertRaises(Invalid):
                    Capture(self.store, draft_id=capture.draft_id).update("/api/capture/preview", {"failure": "change"})

    def test_redactions_do_not_change_keys_or_typed_values(self):
        capture = self.capture()
        rules = [{"find": word, "replace": '"removed"'} for word in
                 ("output", "content", "tool", "call_id", "arguments", "model", "true", "false", "null", "7")]
        clean = capture.update("/api/capture/preview", {"redact": rules, "failure": "Wrong result."})["preview"]
        draft = self.save_and_restart(capture, clean)
        for item in draft["items"]:
            if item["kind"] == "tool_call":
                call = parse_json(item["text"])
                self.assertEqual(set(call), {"tool", "call_id", "arguments"})
                values = call["arguments"]["nested"][0]["types"]
                self.assertEqual([type(value) for value in values], [bool, bool, type(None), int, float])
                self.assertEqual(values, [True, False, None, 7, 1.5])
            if item["kind"] in ("artifact", "tool_result"):
                self.assert_qualifies(draft, item)

    def test_match_uses_decoded_leaf_text_and_edits_remain_literal(self):
        capture = self.capture()
        first = capture.update("/api/capture/preview", {
            "failure": "SECRET wrong result", "redact": [{"find": 'SECRET "quoted" \\path\nnext', "replace": '"replacement"\n\\'}]})["preview"]
        artifact = next(item for item in first["items"] if item["kind"] == "artifact")
        self.assertEqual(parse_json(artifact["text"])["content"], '"replacement"\n\\')
        clean = capture.update("/api/capture/preview", {"redact": [{"find": "SECRET", "replace": "safe"}]})["preview"]
        self.assertEqual(clean["failure"], "safe wrong result")
        draft = self.save_and_restart(capture, clean)
        self.assertNotIn("SECRET", canonical(draft))
        self.assert_qualifies(draft, artifact)

    def test_cli_redaction_can_be_proposed_after_restart(self):
        self.capture()
        artifact = self.directory / "SECRET-artifact.txt"
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"failure": "SECRET wrong result", "redact": [{"find": "SECRET", "replace": '"removed"\n\\'}]}))
        clean = self.cli("capture", self.export, "--artifact", artifact, "--edits", edits)
        self.cli("capture", self.export, "--artifact", artifact, "--edits", edits, "--approve", "--expect-preview", clean["preview_sha256"], "--draft-id", "cli-redacted")
        draft = self.cli("draft", "show", "cli-redacted")
        for item in draft["items"]:
            if item["kind"] in ("artifact", "tool_result"):
                self.assert_qualifies(draft, item)

    def test_oversized_edits_leave_preview_unchanged_and_unsaved(self):
        capture = self.capture()
        original = capture.view()
        for match, replacement in [("SECRET", "x" * 8000), ("SECRET", "\\" * 8000), ("SECRET", "é" * 4000)]:
            # Metadata fields must stay within the limits used by qualification.
            with self.subTest(replacement=replacement[:8]), self.assertRaises(Invalid):
                capture.update("/api/capture/preview", {"failure": "Wrong result.", "redact": [{"find": match, "replace": replacement}]})
            self.assertEqual(capture.view(), original)
        with self.assertRaises(Invalid):
            capture.update("/api/capture/preview", {"failure": "xx", "redact": [{"find": "x", "replace": "y" * 8000}]})
        with patch("skill_eval.capture.MAX_FILE", 100), self.assertRaises(Invalid):
            capture.update("/api/capture/preview", {"failure": "Wrong result."})
        self.assertEqual(capture.view(), original)
        self.assertFalse(self.store.exists())

    def test_serialized_item_size_limit_includes_json_escaping(self):
        self.export.write_text(json.dumps([{"type": "message_end", "message": {"role": "user", "content": "Task"}}]))
        artifact = self.directory / "large.txt"
        for count, replacement in ((100, "y" * 8000), (100, "\\" * 2000), (33, "y" * 7943)):
            artifact.write_text("x" * count)
            capture = Capture(self.store, export=self.export, artifacts=[artifact])
            original = capture.view()
            with self.subTest(count=count, replacement=replacement[:8]), self.assertRaises(Invalid):
                capture.update("/api/capture/preview", {"failure": "Wrong result.", "redact": [{"find": "x", "replace": replacement}]})
            self.assertEqual(capture.view(), original)
        self.assertFalse(self.store.exists())

    def test_nested_string_expansion_is_bounded_across_leaves(self):
        source = test_capture.events()
        source[4]["args"] = {"values": ["x"] * 100}
        self.export.write_text(json.dumps(source))
        capture = Capture(self.store, export=self.export)
        original = capture.view()
        with self.assertRaises(Invalid):
            capture.update("/api/capture/preview", {"failure": "Wrong result.", "redact": [{"find": "x", "replace": "y" * 8000}]})
        self.assertEqual(capture.view(), original)
        self.assertFalse(self.store.exists())

    def test_no_redactions_preserve_existing_visible_format(self):
        capture = self.capture()
        original = capture.view()["preview"]
        clean = capture.update("/api/capture/preview", {})["preview"]
        self.assertEqual(clean, original)

    def test_unsupported_and_oversized_sources_remain_rejected(self):
        for source in ([{"type": "unsupported"}], [{"type": "message_end", "message": {"role": "user", "content": [{"type": "unsupported"}]}}]):
            with self.subTest(source=source), self.assertRaises(Invalid):
                self.export.write_text(json.dumps(source))
                Capture(self.store, export=self.export)
        self.export.write_text(json.dumps(test_capture.events()))
        artifact = self.directory / "bad.txt"
        for content in (b"binary\x00data", b"\xff", b"x" * (128 * 1024 + 1)):
            with self.subTest(size=len(content)), self.assertRaises(Invalid):
                artifact.write_bytes(content)
                Capture(self.store, export=self.export, artifacts=[artifact])
        self.assertFalse(self.store.exists())


if __name__ == "__main__":
    unittest.main()
