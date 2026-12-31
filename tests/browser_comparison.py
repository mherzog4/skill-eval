"""Opt-in real Chrome check. Synthetic artifacts, fake Harbor, loopback HTTP only."""

import os
import threading

from playwright.sync_api import expect, sync_playwright

from skill_eval.comparison import ComparisonReview
from skill_eval.core import Store
from skill_eval.review import create_server
from tests.test_comparison import ComparisonTests


def main():
    fixture = ComparisonTests()
    fixture.setUp()
    try:
        pair, old, new = fixture.pair()
        for plan, output in ((old, "wrong answer <script>bad()</script>"), (new, "correct answer")):
            sha = plan["plan_sha256"]
            status, out, error = fixture.execute(plan, output, "ok", "--trust-plan", sha, "--approve-cost", sha)
            assert status == (1 if plan == old else 0), out + error
        store = Store(fixture.store)
        review = ComparisonReview(store, "change")
        with create_server(None, None, comparison=review) as server:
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
                        expect(page.locator("#old-output")).to_have_text("wrong answer <script>bad()</script>")
                        expect(page.locator("#new-output")).to_have_text("correct answer")
                        expect(page.locator("#old-checks")).to_contain_text('"id": "answer"')
                        expect(page.locator("#transitions")).to_contain_text('"before": "fail"')
                        expect(page.locator("#transitions")).to_contain_text('"after": "pass"')
                        expect(page.locator("#new-activation")).to_contain_text("unknown")
                        expect(page.locator("#warning")).to_contain_text("Single-trial")
                        expect(page.locator("#provenance")).to_contain_text(pair["pair_sha256"])
                        # Another local reviewer changes a human label; stale decision cannot save.
                        fixture.cli("label", "new-replay", "case-1", "--verdict", "fail", "--note", "Synthetic separate human outcome.")
                        page.locator("#choice").select_option("adopt")
                        page.locator("#note").fill("Synthetic change choice, not a human pass label.")
                        page.locator("#save").click()
                        expect(page.locator("#status")).to_contain_text("Evidence changed")
                        expect(page.locator("#note")).to_have_value("Synthetic change choice, not a human pass label.")
                        page.locator("#reload").click()
                        expect(page.locator("#new-labels")).to_contain_text('"verdict": "fail"')
                        page.locator("#save").click()
                        expect(page.locator("#decision")).to_contain_text('"choice": "adopt"')
                        page.reload()
                        expect(page.locator("#decision")).to_contain_text('"choice": "adopt"')
                        expect(page.locator("#old-checks")).to_contain_text('"status": "fail"')
                        expect(page.locator("#new-labels")).to_contain_text('"verdict": "fail"')
                        expect(page.locator("#save")).to_be_disabled()
                        page.set_viewport_size({"width": 390, "height": 844})
                        assert page.evaluate("document.documentElement.scrollWidth") <= 390
                        assert not errors, errors
                        assert not external, external
                        value = review.view()
                        fixture.cli("comparison", "retain", "change", "--suite", "browser-case", "--expect-state", value["state_sha256"])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=2)
        print("Chrome comparison passed: synthetic fail-to-pass artifacts/checks, unknown activation, provenance, stale-save rejection, separate decision/human label, reload, mobile, CLI retention. Fake Harbor only; loopback only.")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
