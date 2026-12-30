"""Capture acceptance tests. All supplied material is synthetic."""

import http.client
import io
import json
import select
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from skill_eval.review import create_server
from tests import test_http

ROOT = Path(__file__).resolve().parents[1]


def events():
    return [
        {"type": "session", "version": 3, "cwd": "/do-not-retain", "auth": "AUTH_SENTINEL"},
        {"type": "message_end", "message": {"role": "user", "content": "Fix synthetic SECRET task"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "delta": "PRIVATE_SENTINEL"}},
        {"type": "message_end", "message": {"role": "assistant", "model": "synthetic-model", "provider": "synthetic", "api": "synthetic-api",
            "content": [{"type": "thinking", "thinking": "PRIVATE_SENTINEL", "thinkingSignature": "SIGNATURE_SENTINEL"},
                        {"type": "text", "text": "<script>bad()</script> SECRET answer", "textSignature": "SIGNATURE_SENTINEL"}],
            "auth": "AUTH_SENTINEL", "unrelated": "UNRELATED_SENTINEL"}},
        {"type": "tool_execution_start", "toolCallId": "call-1", "toolName": "bash", "args": {"command": "echo SECRET", "auth": "AUTH_SENTINEL", "nested": [{"accessToken": "AUTH_SENTINEL", "refresh_token": "AUTH_SENTINEL", "reasoning": "PRIVATE_SENTINEL"}]}},
        {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "bash", "result": {"content": [{"type": "text", "text": "SECRET tool output"}], "details": {"private": "UNRELATED_SENTINEL"}}, "isError": True},
    ]


class CaptureCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name).resolve()
        self.store = self.directory / "private"
        self.export = self.directory / "export.json"
        self.export.write_text(json.dumps(events()))

    def cli(self, *args, expected=0) -> Any:
        result = subprocess.run([sys.executable, "-m", "skill_eval", "--store", str(self.store), *map(str, args)],
                                cwd=ROOT, capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout) if result.stdout else result.stderr

    def test_visible_preview_is_allowlisted_and_not_saved(self):
        preview = self.cli("capture", self.export)
        raw = json.dumps(preview)
        self.assertIn("SECRET answer", raw)
        self.assertIn("echo SECRET", raw)
        self.assertIn("synthetic-model", raw)
        for forbidden in ("PRIVATE_SENTINEL", "AUTH_SENTINEL", "SIGNATURE_SENTINEL", "UNRELATED_SENTINEL", "/do-not-retain"):
            self.assertNotIn(forbidden, raw)
        self.assertIn("not a complete guarantee", preview["warning"])
        self.assertFalse((self.store / "drafts").exists())

    def test_cli_serves_preview_and_saved_draft_on_loopback(self):
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"failure": "Synthetic failure."}))
        clean = self.cli("capture", self.export, "--edits", edits)
        saved = self.cli("capture", self.export, "--edits", edits, "--approve", "--expect-preview", clean["preview_sha256"], "--draft-id", "served")
        for argv in (("capture", str(self.export), "--port", "0"), ("draft", "review", "served", "--port", "0")):
            with subprocess.Popen([sys.executable, "-m", "skill_eval", "--store", str(self.store), *argv],
                                  cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
                try:
                    assert process.stdout is not None
                    self.assertTrue(select.select([process.stdout], [], [], 5)[0], "CLI server did not start")
                    address = process.stdout.readline().strip().rsplit(" ", 1)[-1]
                    self.assertTrue(address.startswith("http://127.0.0.1:"))
                    connection = http.client.HTTPConnection("127.0.0.1", int(address.rsplit(":", 1)[-1]), timeout=5)
                    try:
                        connection.request("GET", "/api/capture")
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        value = json.load(response)
                    finally:
                        connection.close()
                    if argv[0] == "draft":
                        self.assertEqual(value["draft"], saved)
                    else:
                        self.assertEqual(value["preview"]["kind"], "capture_preview")
                finally:
                    process.terminate()
                    process.wait(timeout=5)

    def test_visible_assistant_error_is_available_for_failure_review(self):
        self.export.write_text(json.dumps([events()[1], {"type": "message_end", "message": {"role": "assistant", "content": [], "errorMessage": "Synthetic model error", "stopReason": "error"}}]))
        value = self.cli("capture", self.export)
        self.assertIn({"id": "item-1", "kind": "assistant", "text": "Synthetic model error"}, value["items"])

    def test_single_jsonl_message_is_a_valid_selected_export(self):
        self.export.write_text(json.dumps({"type": "message_end", "message": {"role": "user", "content": "Synthetic task"}}) + "\n")
        value = self.cli("capture", self.export, "--pi-version", "1.7.0")
        self.assertEqual(value["source"]["pi_version"], "1.7.0")
        self.assertEqual(value["items"], [{"id": "item-0", "kind": "task", "text": "Synthetic task"}])
        self.cli("capture", self.export, "--approve", "--expect-preview", value["preview_sha256"], expected=2)
        self.assertFalse(self.store.exists())

    def test_capture_never_scans_executes_or_connects(self):
        from skill_eval.cli import main
        output = io.StringIO()
        with patch("os.scandir", side_effect=AssertionError("No scans")), \
             patch("subprocess.Popen", side_effect=AssertionError("No external processes")), \
             patch.object(socket.socket, "connect", side_effect=AssertionError("No network")), redirect_stdout(output):
            self.assertEqual(main(["--store", str(self.store), "capture", str(self.export)]), 0)
        self.assertIn("echo SECRET", output.getvalue())
        self.assertFalse(self.store.exists())

    def test_private_storage_rejects_symlinks_and_shared_permissions(self):
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"failure": "Synthetic failure."}))
        clean = self.cli("capture", self.export, "--edits", edits)
        approved = ("capture", self.export, "--edits", edits, "--approve", "--expect-preview", clean["preview_sha256"], "--draft-id", "private-failure")
        self.store.symlink_to(self.directory, target_is_directory=True)
        self.cli(*approved, expected=2)
        self.assertFalse((self.directory / "drafts").exists())
        self.store.unlink()
        self.store.mkdir(mode=0o755)
        self.store.chmod(0o755)
        self.cli(*approved, expected=2)
        self.assertFalse((self.store / "drafts").exists())
        self.store.chmod(0o700)
        saved = self.cli(*approved)
        artifact = self.store / "drafts" / saved["draft_id"] / "draft.json"
        original = artifact.read_bytes()
        artifact.unlink()
        artifact.symlink_to(self.export)
        self.cli("draft", "show", saved["draft_id"], expected=2)
        artifact.unlink()
        artifact.write_bytes(original)
        artifact.chmod(0o600)
        self.assertEqual(self.cli("draft", "show", saved["draft_id"]), saved)
        self.cli("draft", "show", "../escape", expected=2)

    def test_malformed_assistant_and_unsupported_session_version_are_rejected(self):
        for extra in ({"type": "message_end", "message": {"role": "assistant", "content": "not documented"}},
                      {"type": "session", "version": 99}):
            self.export.write_text(json.dumps([events()[1], extra]))
            self.cli("capture", self.export, expected=2)
        self.assertFalse(self.store.exists())

    def test_unsafe_or_unsupported_inputs_fail_without_persistence(self):
        artifact = self.directory / "binary.txt"
        artifact.write_bytes(b"binary\x00payload")
        self.cli("capture", self.export, "--artifact", artifact, expected=2)
        for raw in (b"not JSON", b'{"type":"session"}', b'[{"type":"unknown"}]',
                    b'[{"type":"message_end","message":null}]', b'[{"type":"message_end","message":{"role":"assistant","content":42}}]',
                    b'[{"type":"message_end","type":"message_start"}]', b'[{"type":"message_end","value":NaN}]',
                    b'[{"type":"tool_execution_end","toolName":"bash","toolCallId":"a","result":null,"isError":false}]',
                    b'[{"type":"message_end","message":{"role":"user","content":"\\ud800"}}]'):
            bad = self.directory / "bad.json"
            bad.write_bytes(raw)
            with self.subTest(raw=raw):
                self.cli("capture", bad, expected=2)
                self.assertEqual(bad.read_bytes(), raw)
        huge = self.directory / "huge.json"
        with huge.open("wb") as stream:
            stream.truncate(16 * 1024 * 1024 + 1)
        self.cli("capture", huge, expected=2)
        huge_artifact = self.directory / "huge.txt"
        with huge_artifact.open("wb") as stream:
            stream.truncate(128 * 1024 + 1)
        self.cli("capture", self.export, "--artifact", huge_artifact, expected=2)
        link = self.directory / "link.json"
        link.symlink_to(self.export)
        self.cli("capture", link, expected=2)
        folder_link = self.directory / "link-dir"
        folder_link.symlink_to(self.directory, target_is_directory=True)
        self.cli("capture", folder_link / self.export.name, expected=2)
        self.cli("capture", self.export, "--artifact", link, expected=2)
        self.cli("capture", self.export, "--edits", link, expected=2)
        self.cli("capture", self.directory / ".." / self.directory.name / self.export.name, expected=2)
        self.cli("capture", self.directory, expected=2)
        self.assertFalse(self.store.exists())

    def test_large_valid_export_can_be_saved_and_reloaded(self):
        # Each completed assistant contributes output, an error, and version evidence.
        self.export.write_text(json.dumps([events()[1]] + [{"type": "message_end", "message": {
            "role": "assistant", "content": [{"type": "text", "text": "Synthetic"}], "errorMessage": "Failed", "model": "synthetic"}}] * 3400))
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"failure": "Repeated synthetic failures."}))
        clean = self.cli("capture", self.export, "--edits", edits)
        saved = self.cli("capture", self.export, "--edits", edits, "--approve", "--expect-preview", clean["preview_sha256"])
        self.assertEqual(len(self.cli("draft", "show", saved["draft_id"])["items"]), 10201)

    def test_oversized_redacted_failure_is_rejected_before_save(self):
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"failure": "xx", "redact": [{"find": "x", "replace": "y" * 8000}]}))
        self.cli("capture", self.export, "--edits", edits, expected=2)
        self.assertFalse(self.store.exists())

    def test_only_selected_text_artifacts_are_previewed_redacted_and_saved(self):
        artifact = self.directory / "chosen.txt"
        artifact.write_text("Synthetic SECRET artifact")
        (self.directory / "unselected.txt").write_text("UNSELECTED_SENTINEL")
        edits = self.directory / "edits.json"
        edits.write_text(json.dumps({"redact": [{"find": "SECRET", "replace": "[removed]"}], "failure": "Artifact differs."}))
        clean = self.cli("capture", self.export, "--artifact", artifact, "--edits", edits)
        selected = [item for item in clean["items"] if item["kind"] == "artifact"]
        self.assertEqual(len(selected), 1)
        self.assertIn("chosen.txt", selected[0]["text"])
        self.assertIn("Synthetic [removed] artifact", selected[0]["text"])
        self.assertNotIn("UNSELECTED_SENTINEL", json.dumps(clean))
        saved = self.cli("capture", self.export, "--artifact", artifact, "--edits", edits, "--approve", "--expect-preview", clean["preview_sha256"])
        self.assertEqual(self.cli("draft", "show", saved["draft_id"])["items"], clean["items"])
        self.assertEqual(artifact.read_text(), "Synthetic SECRET artifact")

    def test_sanitized_approved_draft_survives_restart_but_cannot_pass(self):
        original = self.export.read_bytes()
        first = self.cli("capture", self.export)
        spec = self.directory / "edits.json"
        spec.write_text(json.dumps({"remove": [first["items"][2]["id"]],
            "redact": [{"find": "SECRET", "replace": "[REDACTED]"}], "failure": "The answer is incorrect."}))
        clean = self.cli("capture", self.export, "--edits", spec)
        self.assertNotIn("SECRET", json.dumps(clean))
        self.assertNotIn("synthetic-model", json.dumps(clean))
        self.assertFalse(self.store.exists())
        self.cli("capture", self.export, "--edits", spec, "--approve", "--expect-preview", "wrong", expected=2)
        saved = self.cli("capture", self.export, "--edits", spec, "--approve", "--expect-preview", clean["preview_sha256"], "--draft-id", "failure-1")
        self.assertEqual(saved["status"], "draft")
        self.assertEqual(saved["kind"], "failure_draft")
        self.assertEqual(self.cli("draft", "show", "failure-1"), saved)
        self.assertEqual(saved["failure"], "The answer is incorrect.")
        self.assertNotIn("SECRET", json.dumps(saved))
        self.assertEqual(self.export.read_bytes(), original)
        for path in (self.store, self.store / "drafts", self.store / "drafts" / "failure-1", self.store / "drafts" / "failure-1" / "draft.json"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.cli("check", "failure-1", expected=2)
        self.cli("label", "failure-1", "item-0", "--verdict", "pass", expected=2)
        self.cli("capture", self.export, "--edits", spec, "--approve", "--expect-preview", clean["preview_sha256"], "--draft-id", "failure-1", expected=2)
        self.assertEqual(self.cli("draft", "show", "failure-1"), saved)


class CaptureHttpTests(unittest.TestCase):
    request = test_http.HttpTests.request

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name).resolve()
        self.export = self.directory / "export.jsonl"
        self.export.write_text("\n".join(json.dumps(event) for event in events()))
        self.store = self.directory / "private"

    def start(self, capture):
        self.server = create_server(None, None, capture=capture)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.token = self.request("GET", "/api/capture")[2]["token"]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def post(self, path, body, headers=None):
        return self.request("POST", path, json.dumps(body), headers if headers is not None else {
            "Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": self.token})

    def test_browser_assets_are_plain_text_and_mutations_are_protected(self):
        from skill_eval.capture import Capture
        self.start(Capture(self.store, export=self.export))
        try:
            for path in ("/", "/app.js", "/style.css"):
                status, headers, content = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertEqual(headers["Cache-Control"], "no-store")
                self.assertNotIn("<script>bad()", content)
            script = self.request("GET", "/app.js")[2]
            self.assertIn("textContent", script)
            self.assertNotIn("innerHTML", script)
            self.assertIn("/api/capture/preview", script)
            self.assertIn("/api/capture/save", script)
            good = {"Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": self.token}
            for headers in ({}, {**good, "Origin": "https://attacker.invalid"}, {**good, "X-Review-Token": "wrong"},
                            {**good, "Host": "attacker.invalid"}, {**good, "Sec-Fetch-Site": "cross-site"}):
                self.assertEqual(self.post("/api/capture/preview", {"failure": "bad"}, headers)[0], 403)
            for path in ("/api/run", "/../export.json", "/api/capture?file=secret"):
                self.assertEqual(self.request("GET", path)[0], 404)
            self.assertEqual(self.post("/api/label", {})[0], 404)
            self.assertEqual(self.post("/api/capture/preview", {"unrelated": "no"})[0], 400)
            self.assertEqual(self.post("/api/capture/save", {"approve": False, "preview_sha256": "no"})[0], 400)
            self.assertFalse(self.store.exists())
        finally:
            self.stop()

    def test_preview_redact_approve_restart_and_read_same_draft(self):
        from skill_eval.capture import Capture
        self.start(Capture(self.store, export=self.export, draft_id="browser-failure"))
        try:
            initial = self.request("GET", "/api/capture")[2]
            self.assertIn("SECRET", json.dumps(initial))
            self.assertFalse(self.store.exists())
            response = self.post("/api/capture/preview", {"remove": ["item-2"], "redact": [{"find": "SECRET", "replace": "[removed]"}], "failure": "Wrong result."})
            self.assertEqual(response[0], 200)
            clean = response[2]["preview"]
            self.assertNotIn("SECRET", json.dumps(clean))
            self.assertFalse(self.store.exists())
            self.assertEqual(self.post("/api/capture/save", {"approve": True, "preview_sha256": initial["preview"]["preview_sha256"]})[0], 400)
            saved_response = self.post("/api/capture/save", {"approve": True, "preview_sha256": clean["preview_sha256"]})
            self.assertEqual(saved_response[0], 200)
            saved = saved_response[2]["draft"]
        finally:
            self.stop()
        self.start(Capture(self.store, draft_id="browser-failure"))
        try:
            self.assertEqual(self.request("GET", "/api/capture")[2]["draft"], saved)
            self.assertEqual(self.post("/api/capture/preview", {"failure": "Overwrite"})[0], 400)
            result = subprocess.run([sys.executable, "-m", "skill_eval", "--store", str(self.store), "draft", "show", "browser-failure"], cwd=ROOT, capture_output=True, text=True, timeout=10, check=False)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout), saved)
        finally:
            self.stop()


if __name__ == "__main__":
    unittest.main()
