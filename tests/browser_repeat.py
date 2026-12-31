"""Opt-in real Chrome check: synthetic generated attempts, fake Harbor, loopback only."""

import json
import os
import threading

from playwright.sync_api import expect, sync_playwright

from skill_eval.core import Store
from skill_eval.repeat import RepeatReview
from skill_eval.review import create_server
from tests.test_repeat import RepeatTests


def main():
    fixture = RepeatTests()
    fixture.setUp()
    try:
        value, _pair, old = fixture.repeated()
        review = RepeatReview(Store(fixture.store), "study")
        with create_server(None, None, repeat=review) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL", "chrome"))
                    try:
                        page = browser.new_page(viewport={"width": 1200, "height": 900})
                        errors, external = [], []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.on("request", lambda request: external.append(request.url) if not request.url.startswith(origin) else None)
                        page.goto(origin)
                        expect(page.locator("#schedule")).to_contain_text(value["schedule_sha256"])
                        expect(page.locator("#budget")).to_contain_text('"skipped": 4')
                        expect(page.locator("#attempts article")).to_have_count(4)
                        status, out, error = fixture.run_repeat(value, old)
                        assert status == 1, out + error
                        result = json.loads(out)
                        page.locator("#reload").click()
                        expect(page.locator("#budget")).to_contain_text('"started_trials": 4')
                        expect(page.locator("#variation")).to_contain_text('"matched_attempts": 2')
                        expect(page.locator("#variation")).to_contain_text('"distinct_outputs": 2')
                        outputs = page.locator(".attempt-output")
                        expect(outputs.nth(0)).to_have_text("correct answer")
                        expect(outputs.nth(1)).to_have_text("wrong answer <script>bad()</script>")
                        expect(page.locator(".attempt-evidence").nth(1)).to_contain_text('"status": "fail"')
                        expect(page.locator("#warning")).to_contain_text("not bill caps")
                        expect(page.locator("#warning")).to_contain_text("human pilot remain unvalidated")
                        page.reload()
                        expect(page.locator("#budget")).to_contain_text('"completed_trials": 4')
                        response = page.request.post(origin + "/api/repeat/run", data={"trust": value["schedule_sha256"]})
                        assert response.status == 404
                        assert review.view() == result
                        page.set_viewport_size({"width": 390, "height": 844})
                        assert page.evaluate("document.documentElement.scrollWidth") <= 390
                        assert not errors, errors
                        assert not external, external
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=2)
        print("Chrome repeat passed: planned → executed → reloaded; four distinct runs, per-case variation, checks, budget, usage warnings, literal output, no HTTP execution, mobile. Synthetic fake Harbor only; loopback only.")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
