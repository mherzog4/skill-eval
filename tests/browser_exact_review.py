"""Real Chromium, approved exact numeric checks, synthetic Harbor, loopback only."""

import json
import os

from playwright.sync_api import expect, sync_playwright

from tests.test_exact_review import CHECK, NUMBERS, exact_fixture, formatted, running


def assert_literals(text):
    for literal in ('9007199254740993', '-9007199254740993', '-0.0', '1.0', '5e-324'):
        assert literal in text, (literal, text)
    assert '9007199254740992' not in text


def main():
    with exact_fixture() as (_fixture, reviews), sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL", "chromium"))
        try:
            for mode, review in reviews.items():
                with running(**{mode: review}) as origin:
                    page = browser.new_page()
                    errors, external = [], []
                    page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                    page.on("request", lambda request, external=external, origin=origin: external.append(request.url) if not request.url.startswith(origin) else None)
                    try:
                        original = review.view()
                        page.goto(origin)
                        if mode == "replay":
                            expect(page.locator("#evidence")).to_have_text(formatted(original))
                            # Parse DOM text in Python, not JavaScript, to compare approved literals.
                            displayed = json.loads(page.locator("#evidence").inner_text())
                            assert formatted(displayed["plan"]["dataset"]["cases"][0]["checks"]) == formatted([CHECK])
                            assert_literals(page.locator("#evidence").inner_text())
                            page.locator("#reload").click()
                            expect(page.locator("#evidence")).to_have_text(formatted(original))
                        elif mode == "comparison":
                            expect(page.locator("#provenance")).to_contain_text('"large": 9007199254740993')
                            text = page.locator("#provenance").text_content() or ""
                            displayed = json.loads(text)
                            assert formatted(displayed["task_input"]["checks"]) == formatted([CHECK])
                            assert formatted(displayed["approved_case"]) == formatted(original["approved_case"])
                            assert_literals(text)
                            # The API still supplies numeric JSON, not stringified evidence fields.
                            assert page.evaluate("async () => (await (await fetch('/api/comparison')).json()).task_input.checks[0].value.large") == 9007199254740992
                            page.locator("#choice").select_option("defer")
                            page.locator("#note").fill("Keep the exact approved check and fixtures.")
                            page.locator("#save").click()
                            expect(page.locator("#decision")).to_contain_text('"choice": "defer"')
                            expect(page.locator("#save")).to_be_disabled()
                            expect(page.locator("#provenance")).to_have_text(text)
                            page.reload()
                            expect(page.locator("#provenance")).to_have_text(text)
                        else:
                            expect(page.locator(".attempt-evidence").nth(0)).to_have_text(formatted(original["results"][0]))
                            expect(page.locator(".attempt-output").nth(1)).to_have_text("wrong answer <script>bad()</script>")
                        assert not errors, errors
                        assert not external, external
                    finally:
                        page.close()

            # Repeat usage and metadata can contain arbitrary JSON numbers.
            class NumericRepeat:
                def view(self):
                    value = reviews["repeat"].view()
                    value["budget"]["fixture"] = NUMBERS
                    value["usage"]["fixture"] = NUMBERS
                    value["cases"][0]["fixture"] = NUMBERS
                    value["results"][0]["artifact"]["provenance"]["fixture"] = NUMBERS
                    return value

            review = NumericRepeat()
            with running(repeat=review) as origin:
                page = browser.new_page()
                try:
                    page.goto(origin)
                    expect(page.locator("#status")).to_contain_text("Evidence loaded")
                    for selector in ("#schedule", "#budget", "#variation", ".attempt-evidence"):
                        text = page.locator(selector).first.text_content() or ""
                        assert_literals(text)
                    expect(page.locator(".attempt-evidence").nth(0)).to_have_text(formatted(review.view()["results"][0]))
                    page.locator("#reload").click()
                    expect(page.locator(".attempt-evidence").nth(0)).to_have_text(formatted(review.view()["results"][0]))
                finally:
                    page.close()
        finally:
            browser.close()
    print("Exact review browser checks passed: approved check literals, nested fixtures, numeric API, decision save/reload, and repeat metadata.")


if __name__ == "__main__":
    main()
