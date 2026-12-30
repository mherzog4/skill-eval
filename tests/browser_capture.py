"""Opt-in real-browser capture check. All inputs are synthetic."""

import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from skill_eval.capture import Capture
from skill_eval.review import create_server

ROOT = Path(__file__).resolve().parents[1]
EVENTS = [
    {"type": "message_end", "message": {"role": "user", "content": "Fix the SYNTH_SECRET result."}},
    {"type": "message_end", "message": {"role": "assistant", "model": "synthetic-model", "content": [
        {"type": "thinking", "thinking": "PRIVATE_SENTINEL"},
        {"type": "text", "text": "<script>window.injected=true</script> SYNTH_SECRET wrong answer"}], "auth": "AUTH_SENTINEL"}},
    {"type": "tool_execution_start", "toolCallId": "call-1", "toolName": "write", "args": {"path": "answer.txt", "content": "SYNTH_SECRET wrong answer"}},
    {"type": "tool_execution_end", "toolCallId": "call-1", "toolName": "write", "isError": False, "result": {"content": [{"type": "text", "text": "Synthetic write completed."}]}},
]


def main():
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary).resolve()
        source = directory / "source.json"
        source.write_text(json.dumps(EVENTS))
        original = source.read_bytes()
        store = directory / "private"
        capture = Capture(store, export=source, draft_id="browser-acceptance")
        with create_server(None, None, capture=capture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL"))
                    try:
                        page = browser.new_page(viewport={"width": 1440, "height": 1100})
                        errors, external = [], []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("request", lambda request: external.append(request.url) if not request.url.startswith(origin) else None)
                        page.goto(origin)
                        expect(page.get_by_role("heading", name="Failure preview · not saved", exact=True)).to_be_visible()
                        assert page.evaluate("window.injected") is None
                        assert "PRIVATE_SENTINEL" not in page.locator("body").inner_text()
                        assert "AUTH_SENTINEL" not in page.locator("body").inner_text()
                        assert not store.exists()
                        page.get_by_label("Text to redact", exact=True).fill("SYNTH_SECRET")
                        page.get_by_label("Replacement text", exact=True).fill("[removed]")
                        page.get_by_label("What failed?", exact=True).fill("The synthetic answer is incorrect.")
                        page.get_by_label("Remove item-2", exact=True).check()
                        expect(page.get_by_role("button", name="Approve and save draft", exact=True)).to_be_disabled()
                        page.get_by_role("button", name="Apply changes and preview", exact=True).click()
                        expect(page.locator("#notice")).to_contain_text("Nothing is saved")
                        expect(page.get_by_role("button", name="Approve and save draft", exact=True)).to_be_enabled()
                        assert "SYNTH_SECRET" not in page.locator("#items").inner_text()
                        assert "synthetic-model" not in page.locator("#items").inner_text()
                        assert not store.exists()
                        page.get_by_role("button", name="Approve and save draft", exact=True).click()
                        expect(page.get_by_role("heading", name="Saved draft: browser-acceptance", exact=True)).to_be_visible()
                        expect(page.locator("#saved-failure")).to_have_text("The synthetic answer is incorrect.")
                        page.reload()
                        expect(page.get_by_role("heading", name="Saved draft: browser-acceptance", exact=True)).to_be_visible()
                        assert source.read_bytes() == original
                        page.set_viewport_size({"width": 390, "height": 844})
                        assert page.evaluate("document.documentElement.scrollWidth") <= 390
                        assert not errors, errors
                        assert not external, external
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=2)
        command = subprocess.run([sys.executable, "-m", "skill_eval", "--store", str(store), "draft", "show", "browser-acceptance"], cwd=ROOT, capture_output=True, text=True, timeout=10, check=False)
        assert command.returncode == 0, command.stderr
        draft = json.loads(command.stdout)
        assert draft["status"] == "draft"
        assert draft["failure"] == "The synthetic answer is incorrect."
        assert all(secret not in command.stdout for secret in ("SYNTH_SECRET", "PRIVATE_SENTINEL", "AUTH_SENTINEL", "synthetic-model"))
        print("Browser capture passed: preview, redact, remove, approve, reload, CLI read, inert text, mobile layout, no external requests.")


if __name__ == "__main__":
    main()
