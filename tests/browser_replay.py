"""Opt-in Chrome review of synthetic replay evidence; fake Harbor only, loopback only."""

import os
import threading

from playwright.sync_api import expect, sync_playwright

from skill_eval.core import Store
from skill_eval.replay import ReplayReview
from skill_eval.review import create_server
from tests.test_replay import ReplayTests


def main():
    fixture = ReplayTests()
    fixture.setUp()
    try:
        plan, spec = fixture.plan()
        store = Store(fixture.store)
        views = [ReplayReview(store, draft_id="case-1", selection=spec), ReplayReview(store, plan_id="one")]
        sha = plan["plan_sha256"]
        status, out, error = fixture.execute(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        assert status == 0, out + error
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL", "chrome"))
            try:
                for review in [*views, None]:
                    run = store.load("one-replay") if review is None else None
                    with create_server(store, run, replay=review) as server:
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        origin = f"http://127.0.0.1:{server.server_port}"
                        page = browser.new_page(viewport={"width": 1200, "height": 900})
                        errors, external = [], []
                        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                        page.on("request", lambda request, external=external, origin=origin: external.append(request.url) if not request.url.startswith(origin) else None)
                        try:
                            page.goto(origin)
                            if review is not None:
                                expect(page.locator("#evidence")).to_contain_text('"trials": 1')
                                expect(page.locator("#evidence")).to_contain_text("unavailable or unverified")
                                expect(page.locator("#evidence")).to_contain_text("reconstructed")
                                page.locator("#reload").click()
                                expect(page.locator("#evidence")).to_contain_text('"trials": 1')
                                assert page.locator("button").count() == 1
                            else:
                                expect(page.locator("#output")).to_have_text("correct answer")
                                expect(page.locator("#criteria")).to_contain_text("contains")
                                expect(page.locator("#checks")).to_contain_text('"pass"')
                                expect(page.locator("#provenance")).to_contain_text(sha)
                                page.locator("#pass").click()
                                expect(page.locator("#human-status")).to_contain_text("Reviewed: pass")
                                page.reload()
                                expect(page.locator("#human-status")).to_contain_text("Reviewed: pass")
                            page.set_viewport_size({"width": 390, "height": 844})
                            assert page.evaluate("document.documentElement.scrollWidth") <= 390
                            assert not errors, errors
                            assert not external, external
                        finally:
                            page.close()
                            server.shutdown()
                            thread.join(timeout=2)
            finally:
                browser.close()
        print("Chrome replay passed: passive readiness, immutable one-trial plan, original check/artifact/provenance review, saved human label, reload, mobile, loopback only. Fake Harbor only.")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
