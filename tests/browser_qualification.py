"""Opt-in real-browser qualification acceptance. Synthetic data; loopback only."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from skill_eval.qualification import QualificationReview
from skill_eval.review import create_server

ROOT = Path(__file__).resolve().parents[1]


def main():
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary).resolve()
        source = directory / "source.json"
        source.write_text(json.dumps([
            {"type": "message_end", "message": {"role": "user", "content": "Return the synthetic correct answer."}},
            {"type": "message_end", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "<script>window.injected=true</script> wrong answer"}]}},
        ]))
        edits = directory / "edits.json"
        edits.write_text(json.dumps({"failure": "Wrong synthetic answer."}))
        store = directory / "private"

        def cli(*argv):
            completed = subprocess.run([sys.executable, "-m", "skill_eval", "--store", str(store), *map(str, argv)],
                                       cwd=ROOT, capture_output=True, text=True, timeout=10, check=False)
            assert completed.returncode == 0, completed.stderr
            return json.loads(completed.stdout)

        preview = cli("capture", source, "--edits", edits)
        draft = cli("capture", source, "--edits", edits, "--approve", "--expect-preview", preview["preview_sha256"], "--draft-id", "browser-case")
        with create_server(None, None, qualification=QualificationReview(store, "browser-case")) as server:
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
                        expect(page.locator("#notice")).to_contain_text("unqualified")
                        assert page.evaluate("window.injected") is None
                        page.get_by_label("Intended task outcome", exact=True).fill("Return the synthetic correct answer requested by the selected task.")
                        numbers = {"large": 9007199254740993, "negative": -9007199254740993,
                                   "fraction": 1.2345678901234567, "negative_zero": -0.0,
                                   "small": 5e-324, "large_float": 1e300, "integer_float": 1.0}
                        check = {"id": "answer", "kind": "json_equals", "path": [], "value": numbers}
                        correct = {"case_id": "browser-case", "status": "ok", "output": json.dumps(numbers), "metadata": numbers}
                        page.get_by_label("Deterministic check (JSON)", exact=True).fill(json.dumps(check))
                        page.get_by_label("Correct result (JSON)", exact=True).fill(json.dumps(correct))
                        page.get_by_role("button", name="Evaluate proposal", exact=True).click()
                        expect(page.locator("#notice")).to_contain_text("awaiting_approval")
                        expect(page.locator("#evidence")).to_contain_text('"fail"')
                        expect(page.locator("#evidence")).to_contain_text('"pass"')
                        expect(page.locator("#approve")).to_be_disabled()
                        page.locator("#confirm").check()
                        page.get_by_label("Human approval note", exact=True).fill("I checked the task, outcome, correct result, and check.")
                        page.locator("#approve").click()
                        expect(page.locator("#notice")).to_contain_text("gate eligible: true")
                        page.reload()
                        expect(page.locator("#notice")).to_contain_text("gate eligible: true")
                        expect(page.locator("#approval")).to_contain_text("I checked the task")
                        approved = cli("qualify", "show", "browser-case")
                        assert approved["proposal"]["spec"]["check"] == check
                        assert approved["proposal"]["spec"]["correct_result"] == correct
                        for key, fixture in (("check", {"schema_version": 1, "check": check}),
                                             ("correct", {"schema_version": 1, "result": {**correct, "steps": []}}),
                                             ("proposal", approved["proposal"]), ("evidence", approved["evidence"])):
                            digest = hashlib.sha256(json.dumps(fixture, sort_keys=True, ensure_ascii=True,
                                                                separators=(",", ":"), allow_nan=False).encode()).hexdigest()
                            bound = approved["proposal"] if key in ("check", "correct") else approved["approval"]
                            assert bound[f"{key}_sha256"] == digest
                        assert page.locator("#check").input_value() == json.dumps(check, indent=2, ensure_ascii=True)
                        assert page.locator("#correct").input_value() == json.dumps(correct, indent=2, ensure_ascii=True)
                        assert page.locator("#evidence").inner_text() == json.dumps(approved["evidence"], indent=2, ensure_ascii=True)
                        assert page.locator("#approval").inner_text() == json.dumps(approved["approval"], indent=2, ensure_ascii=True)
                        for field in ("check", "correct"):
                            page.locator(f"#{field}").fill('{"malformed":')
                            page.locator("#propose").click()
                            expect(page.locator("#notice")).to_contain_text("Invalid")
                            expect(page.locator("#approve")).to_be_disabled()
                            assert cli("qualify", "show", "browser-case") == approved
                            page.reload()
                            expect(page.locator("#notice")).to_contain_text("gate eligible: true")
                            assert page.locator("#check").input_value() == json.dumps(check, indent=2, ensure_ascii=True)
                            assert page.locator("#correct").input_value() == json.dumps(correct, indent=2, ensure_ascii=True)
                        # A second tab holds the old revision while the first changes the fixture.
                        stale = browser.new_page()
                        stale.goto(origin)
                        expect(stale.locator("#notice")).to_contain_text("gate eligible: true")
                        page.get_by_label("Correct result (JSON)", exact=True).fill(json.dumps({"case_id": "browser-case", "status": "ok", "output": "wrong"}))
                        expect(page.locator("#approve")).to_be_disabled()
                        page.locator("#propose").click()
                        expect(page.locator("#notice")).to_contain_text("rejected")
                        expect(page.locator("#approval")).to_have_text("null")
                        expect(page.locator("#approve")).to_be_disabled()
                        stale.locator("#propose").click()
                        expect(stale.locator("#notice")).to_contain_text("Reload")
                        stale.locator("#reload").click()
                        expect(stale.locator("#notice")).to_contain_text("rejected")
                        stale.close()
                        page.get_by_label("Deterministic check (JSON)", exact=True).fill('{"id":"bad","kind":"execute"}')
                        page.locator("#propose").click()
                        expect(page.locator("#notice")).to_contain_text("Invalid review data")
                        page.reload()
                        expect(page.locator("#notice")).to_contain_text("rejected")
                        page.set_viewport_size({"width": 390, "height": 844})
                        assert page.evaluate("document.documentElement.scrollWidth") <= 390
                        assert not errors, errors
                        assert not external, external
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=2)
        assert cli("draft", "show", "browser-case") == draft
        state = cli("qualify", "show", "browser-case")
        assert state["status"] == "rejected" and not state["gate_eligible"]
        print("Browser qualification passed: exact numeric check/fixture transport and display, evidence, approval/reload, malformed JSON without mutation, fixture invalidation, stale edit, rejection, inert text, mobile, loopback only.")


if __name__ == "__main__":
    main()
