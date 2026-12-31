"""Local browser diagnostics with synthetic native jobs only."""

import os
import threading
import unittest

from playwright.sync_api import expect, sync_playwright

from skill_eval import harbor
from skill_eval.pi_oauth import AGENT_IMPORT
from skill_eval.review import create_server
from tests.test_diagnostics import DiagnosticTests


class BrowserDiagnosticsTests(DiagnosticTests):
    def test_browser_displays_safe_phases_without_changing_human_labels(self):
        scenarios = (("setup", "environment_setup / setup_failed"),
                     ("expiry", "authentication / access_expired"),
                     ("timeout", "agent_execution / agent_timeout"),
                     ("output", "output_collection / missing_declared_output"),
                     ("reward", "grading / invalid_verifier_reward"),
                     ("legacy", "unknown / insufficient_evidence"))
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.environ.get("SKILL_EVAL_BROWSER_CHANNEL"))
            try:
                for scenario, expected in scenarios:
                    with self.subTest(scenario=scenario):
                        options = {"agent": "pi", "model": "openai-codex/synthetic", "pi_oauth": True} if scenario == "expiry" else {}
                        plan = self.prepare(**options)
                        if scenario != "legacy":
                            self.fill(plan)
                            trial, native = self.trial(plan, plan["conditions"][1])
                            if scenario in ("setup", "timeout"):
                                native["exception_info"] = {
                                    "exception_type": "EnvironmentStartTimeoutError" if scenario == "setup" else "AgentTimeoutError",
                                    "exception_message": "synthetic-secret-provider-error"}
                            elif scenario == "expiry":
                                native["config"]["agent"]["name"] = AGENT_IMPORT
                                native["agent_result"] = {"metadata": {"pi": {"failure_code": "access_expired"}}}
                            elif scenario == "reward":
                                native["verifier_result"]["rewards"]["reward"] = "synthetic-secret-provider-error"
                            else:
                                (trial / "artifacts" / "answer.txt").unlink()
                            self.write_json(trial / "result.json", native)
                        run = harbor.import_experiment(self.store, plan["experiment_id"])[1]
                        self.review(browser, run, expected)
            finally:
                browser.close()
        self.process.assert_not_called()

    def review(self, browser, run, expected):
        with create_server(self.store, run) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            page = browser.new_page()
            errors, external = [], []
            origin = f"http://127.0.0.1:{server.server_port}"
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("request", lambda request: external.append(request.url) if not request.url.startswith(origin) else None)
            try:
                page.goto(origin)
                expect(page.locator("#diagnostic")).to_contain_text(expected)
                expect(page.locator("#diagnostic")).to_contain_text("Next step:")
                expect(page.locator("#human-status")).to_have_text("Unreviewed / deferred")
                self.assertNotIn("synthetic-secret-provider-error", page.locator("body").inner_text())
                self.assertEqual(errors, [])
                self.assertEqual(external, [])
            finally:
                page.close()
                server.shutdown()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
