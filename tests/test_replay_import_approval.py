"""External replay results must retain current sealed qualification approval."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from skill_eval import cli, harbor
from skill_eval.core import Invalid, Store
from tests import test_replay


class ReplayImportApprovalTests(unittest.TestCase):
    directory: Path
    store: Path
    export: Path
    setUp = test_replay.ReplayTests.setUp
    cli = test_replay.ReplayTests.cli
    draft = test_replay.ReplayTests.draft
    proposal = test_replay.ReplayTests.proposal
    propose = test_replay.ReplayTests.propose
    approve = test_replay.ReplayTests.approve
    plan = test_replay.ReplayTests.plan
    selection = test_replay.ReplayTests.selection

    def external_result(self, output="correct answer"):
        view, _spec = self.plan()
        plan = view["plan"]
        condition = plan["conditions"][0]
        root = self.store / "experiments" / view["plan_id"]
        task = root / "tasks" / "case-1"
        trial = root / "jobs" / condition["name"] / "case-1__external"
        (trial / "artifacts").mkdir(parents=True)
        native = {
            "task_name": "case-1", "trial_name": trial.name,
            "finished_at": "2025-01-01T00:00:01+00:00", "exception_info": None,
            "config": {"task": {"path": str(task)}, "agent": {
                "name": plan["agent"], "model_name": plan["model"],
                "skills": [str(root / "skills" / condition["name"] / condition["skill_dir"])]}},
            "verifier_result": {"rewards": {"reward": 1}},
        }
        (trial / "result.json").write_text(json.dumps(native))
        (trial / "artifacts" / "answer.txt").write_text(output)
        return root

    def import_cli(self, expected):
        out, err = io.StringIO(), io.StringIO()
        with patch("skill_eval.harbor.run_process", side_effect=AssertionError("Import cannot execute commands.")), \
                patch("skill_eval.pi_oauth.scoped_pi", side_effect=AssertionError("Import cannot resolve credentials.")), \
                redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--store", str(self.store), "harbor", "import", "one"])
        self.assertEqual(status, expected, out.getvalue() + err.getvalue())
        return out.getvalue()

    def assert_import_rejected(self):
        self.assertEqual(self.import_cli(2), "")
        self.assertFalse((self.store / "runs" / "one-replay" / "run.json").exists())

    def test_revoked_qualification_cannot_import_a_passing_result(self):
        self.external_result()
        current = self.cli("qualify", "show", "case-1")
        changed = self.propose(self.proposal(), current)
        self.assertIsNone(changed["approval"])
        with self.assertRaises(Invalid):
            harbor.import_experiment(Store(self.store), "one")
        self.assert_import_rejected()

    def test_missing_qualification_fixture_cannot_import_a_passing_result(self):
        self.external_result()
        fixture = next((self.store / "qualified-cases" / "case-1").glob("*.json"))
        fixture.unlink()
        self.assert_import_rejected()

    def test_modified_replay_seal_cannot_import_a_passing_result(self):
        root = self.external_result()
        seal = root / "replay-seal.json"
        seal.chmod(0o600)
        seal.write_text(json.dumps({"schema_version": 1, "plan_sha256": "0" * 64}))
        self.assert_import_rejected()

    def test_current_sealed_external_result_remains_importable_without_execution(self):
        root = self.external_result()
        self.import_cli(0)
        run = Store(self.store).load("one-replay")
        self.assertEqual(run["records"][0]["evaluation"]["status"], "pass")
        self.assertFalse((root / "execution.json").exists())

    def test_valid_external_criterion_failure_returns_nonzero(self):
        self.external_result("wrong answer")
        self.import_cli(1)
        run = Store(self.store).load("one-replay")
        self.assertEqual(run["records"][0]["evaluation"]["status"], "fail")

    def test_new_approved_revision_cannot_reuse_the_old_plan(self):
        self.external_result()
        current = self.cli("qualify", "show", "case-1")
        self.approve(self.propose(self.proposal(), current))
        self.assert_import_rejected()
