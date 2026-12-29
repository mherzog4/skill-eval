"""Optional browser test: uv run --locked --group browser python -m tests.browser_review."""

import os
import tempfile
import threading
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from skill_eval.cli import DEMO
from skill_eval.core import Store, build_run, dataset, result, skill_snapshot
from skill_eval.review import create_server
from tests.support import sample_data


class BrowserReviewTests(unittest.TestCase):
    def test_review_workflow_and_safe_rendering(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            data = sample_data()
            data["cases"][0]["id"] = "constructor"
            data["cases"][1]["input"]["large"] = 9007199254740993
            data = dataset(data)
            rows = {
                "constructor": result({"case_id": "constructor", "status": "ok",
                    "output": '<script>window.injected=true</script><img src="https://invalid.test/track"> Hello',
                    "steps": [{"kind": "assistant", "content": "Visible assistant message."},
                              {"kind": "tool", "tool": "inventory", "arguments": {"item": "lantern"}, "result": {"stock": 4, "record": 9007199254740993}}]}),
                "case-b": result({"case_id": "case-b", "status": "ok", "output": '{"large":9007199254740993,"n":1,"n":2}'})}
            run = build_run("browser-fixture", skill_snapshot(DEMO / "SKILL.md"), data, rows, {"kind": "import"}, {})
            store.reserve(run["run_id"])
            store.save(run)
            with create_server(store, run) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    self.workflow(server, store, run)
                finally:
                    server.shutdown()
                    thread.join(timeout=2)

    def workflow(self, server, store, run):
        origin = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL"))
            page = browser.new_page(viewport={"width": 1440, "height": 1100})
            errors, external = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: external.append(request.url) if not request.url.startswith(origin) else None)
            page.goto(origin)
            expect(page.get_by_role("heading", name="constructor", exact=True)).to_be_visible()
            expect(page.locator("#progress")).to_have_text("0 / 2 reviewed")
            self.assertIsNone(page.evaluate("window.injected"))
            self.assertEqual(page.locator("img").count(), 0)
            page.get_by_text("2. Tool: inventory", exact=True).click()
            expect(page.locator("#steps")).to_contain_text('"stock": 4')
            expect(page.locator("#steps")).to_contain_text("9007199254740993")
            stale = browser.new_page()
            stale.goto(origin)
            expect(stale.locator("#heading")).to_have_text("constructor")
            page.get_by_role("button", name="Fail [2]", exact=True).click()
            expect(page.locator("#human-status")).to_contain_text("Reviewed: fail")
            page.get_by_label("Observation: first observed failure").fill("The count differs from the tool result.")
            page.get_by_label("Your failure categories (one per line)").fill("Incorrect count")
            page.get_by_role("button", name="Save notes", exact=True).click()
            expect(page.locator("#notice")).to_have_text("Saved locally.")
            self.assertEqual(store.labels(run)["constructor"]["categories"], ["Incorrect count"])
            stale.get_by_label("Observation: first observed failure").fill("Do not lose this stale note.")
            stale.get_by_role("button", name="Save notes", exact=True).click()
            expect(stale.locator("#notice")).to_contain_text("Another review changed this label")
            expect(stale.locator("#note")).to_have_value("Do not lose this stale note.")
            stale.close(run_before_unload=False)
            page.reload()
            expect(page.locator("#note")).to_have_value("The count differs from the tool result.")
            expect(page.locator("#categories")).to_have_value("Incorrect count")
            expect(page.locator("#progress")).to_have_text("1 / 2 reviewed")
            page.get_by_label("Observation: first observed failure").fill("Auto-saved observation.")
            page.get_by_role("heading", name="constructor", exact=True).click()
            expect(page.locator("#notice")).to_have_text("Saved locally.")
            page.reload()
            expect(page.locator("#note")).to_have_value("Auto-saved observation.")
            page.get_by_role("button", name="Defer [D]", exact=True).click()
            expect(page.locator("#human-status")).to_have_text("Unreviewed / deferred")
            page.get_by_role("heading", name="constructor", exact=True).click()
            page.keyboard.press("u")
            expect(page.locator("#human-status")).to_contain_text("Reviewed: fail")
            expect(page.locator("#notice")).to_contain_text("Last save undone")
            page.keyboard.press("1")
            expect(page.locator("#human-status")).to_contain_text("Reviewed: pass")
            page.keyboard.press("ArrowRight")
            expect(page.locator("#heading")).to_have_text("case-b")
            expect(page.locator("#output")).to_have_text('{"large":9007199254740993,"n":1,"n":2}')
            expect(page.locator("#input")).to_contain_text("9007199254740993")
            page.get_by_label("Observation: first observed failure").fill("Keep this note while unreviewed.")
            page.keyboard.press("2")
            expect(page.locator("#heading")).to_have_text("case-b")
            page.keyboard.press("Control+s")
            expect(page.locator("#notice")).to_have_text("Saved locally.")
            page.get_by_role("button", name="← Previous", exact=True).click()
            expect(page.locator("#heading")).to_have_text("constructor")
            page.keyboard.press("ArrowRight")
            expect(page.locator("#heading")).to_have_text("case-b")
            page.get_by_role("heading", name="case-b", exact=True).click()
            page.keyboard.press("2")
            expect(page.locator("#human-status")).to_contain_text("Reviewed: fail")
            page.keyboard.press("d")
            expect(page.locator("#human-status")).to_have_text("Unreviewed / deferred")
            page.get_by_label("Case", exact=True).select_option("0")
            expect(page.locator("#heading")).to_have_text("constructor")
            page.get_by_label("Observation: first observed failure").fill("Save this edit before navigation.")
            page.keyboard.press("Control+Enter")
            expect(page.locator("#heading")).to_have_text("case-b")
            self.assertEqual(store.labels(run)["constructor"]["note"], "Save this edit before navigation.")
            artifacts = Path(".browser-artifacts")
            artifacts.mkdir(exist_ok=True)
            page.screenshot(path=str(artifacts / "desktop.png"), full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            page.screenshot(path=str(artifacts / "mobile.png"))
            page.locator("aside").scroll_into_view_if_needed()
            page.screenshot(path=str(artifacts / "mobile-review.png"))
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
            self.assertEqual(external, [])
            self.assertEqual(errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
