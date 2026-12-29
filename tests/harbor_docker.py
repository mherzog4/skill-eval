"""Opt-in Docker check: SKILL_EVAL_TRUST_DOCKER=1 uv run --locked python -m tests.harbor_docker."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from skill_eval.cli import main
from skill_eval.core import Store
from skill_eval.harbor import FIXTURE


@unittest.skipUnless(os.environ.get("SKILL_EVAL_TRUST_DOCKER") == "1", "Set SKILL_EVAL_TRUST_DOCKER=1 to execute trusted synthetic Docker tasks.")
class HarborDockerTests(unittest.TestCase):
    def test_real_oracle_skill_injection_and_import(self):
        with tempfile.TemporaryDirectory() as temporary:
            store_path = Path(temporary) / "store"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = main(["--store", str(store_path), "harbor", "run", str(FIXTURE), "--name", "docker-check",
                             "--variant", "candidate=" + str(FIXTURE / "skills" / "demo-helper"), "--agent", "oracle",
                             "--job-timeout", "300", "--trust-harbor"])
            self.assertEqual(code, 0, output.getvalue())
            report = json.loads(output.getvalue())
            self.assertEqual(report["runs"][0]["automated"]["fail"], 1)
            self.assertEqual(report["runs"][1]["automated"]["pass"], 1)
            self.assertEqual(report["comparisons"][0]["improvements"], ["format-item"])
            self.assertEqual(report["comparisons"][0]["matched_denominator"], 1)
            store = Store(store_path)
            baseline = store.load("docker-check-baseline")
            candidate = store.load("docker-check-candidate")
            self.assertIsNone(baseline["skill"])
            self.assertIsNotNone(candidate["skill"])
            self.assertEqual(baseline["records"][0]["result"]["output"], "widget\n")
            self.assertEqual(candidate["records"][0]["result"]["output"], "DEMO: widget\n")
            self.assertEqual(baseline["records"][0]["case_sha256"], candidate["records"][0]["case_sha256"])


if __name__ == "__main__":
    unittest.main()
