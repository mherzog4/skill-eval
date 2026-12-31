"""Real Chrome review of synthetic installed-discovery reports; loopback and fakes only."""

import json
import os
import threading

from playwright.sync_api import expect, sync_playwright

from skill_eval.core import Store
from skill_eval.repeat import RepeatReview
from skill_eval.review import create_server
from tests.test_discovery import DiscoveryTests


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL", "chrome"))
        try:
            for mode in ("natural", "forced"):
                fixture = DiscoveryTests()
                fixture.setUp()
                try:
                    fixture.controls(mode)
                    value = fixture.schedule("positive", "negative")
                    review = RepeatReview(Store(fixture.store), "study")
                    with create_server(None, None, repeat=review) as server:
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        try:
                            origin = f"http://127.0.0.1:{server.server_port}"
                            page = browser.new_page(viewport={"width": 1200, "height": 900})
                            errors, external = [], []
                            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                            page.on("request", lambda request, external=external, origin=origin: external.append(request.url) if not request.url.startswith(origin) else None)
                            page.goto(origin)
                            expect(page.locator("#schedule")).to_contain_text(value["discovery"]["label"])
                            expect(page.locator("#schedule")).to_contain_text("irrelevant")
                            expect(page.locator("#budget")).to_contain_text('"skipped": 8')
                            expect(page.locator("#attempts article")).to_have_count(8)
                            status, out, error = fixture.run_schedule(value)
                            assert status == 0, error + out[:1000]
                            result = json.loads(out)
                            page.locator("#reload").click()
                            expect(page.locator("#budget")).to_contain_text('"completed_trials": 8')
                            expect(page.locator("#variation")).to_contain_text('"matched_attempts": 4')
                            expect(page.locator(".attempt-evidence").nth(1)).to_contain_text('"body_read": "unknown"')
                            expect(page.locator(".attempt-evidence").nth(5)).to_contain_text('"body_read": "observed"')
                            expect(page.locator(".attempt-evidence").nth(5)).to_contain_text("Bash and other access are not observed")
                            expect(page.locator(".attempt-evidence").nth(5)).to_contain_text('"status": "pass"')
                            expect(page.locator(".attempt-output").nth(5)).to_have_text("correct answer")
                            expect(page.locator(".attempt-evidence").nth(1)).to_contain_text(
                                '"forced_context": "observed"' if mode == "forced" else '"forced_context": "unknown"')
                            page.reload()
                            expect(page.locator("#schedule")).to_contain_text(value["schedule_sha256"])
                            expect(page.locator("#budget")).to_contain_text('"completed_trials": 8')
                            assert page.request.post(origin + "/api/repeat/run", data={}).status == 404
                            assert review.view() == result
                            page.set_viewport_size({"width": 390, "height": 844})
                            assert page.evaluate("document.documentElement.scrollWidth") <= 390
                            assert not errors, errors
                            assert not external, external
                            page.close()
                        finally:
                            server.shutdown()
                            thread.join(timeout=2)
                finally:
                    fixture.doCleanups()
        finally:
            browser.close()
    print("Chrome discovery passed: natural and separately labeled forced DIAGNOSTIC; planned → bounded fake execution → report reload; relevant/irrelevant controls; UNKNOWN reads, body reads and approved outcomes separate; no HTTP execution; mobile; loopback only.")


if __name__ == "__main__":
    main()
