"""Native publication checks with synthetic files; no auth, model, or Docker."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skill_eval import harbor, pi_oauth
from skill_eval.core import Invalid, Store, read_json
from tests.test_pi_oauth import SUMMARY


class NativePrivacyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for target in ("skill_eval.pi_oauth.run_process", "skill_eval.harbor.run_process",
                       "skill_eval.runner.run_process"):
            self.enterContext(patch(target, side_effect=AssertionError("Unexpected execution")))
        self.store = Store(self.root / "store")
        self.plan = {"experiment_id": "privacy", "agent": "pi", "model": "openai-codex/synthetic",
                     "pi_oauth": True, "artifacts": {"case": "answer.txt"}}
        self.condition = {"name": "baseline", "skill": None}
        self.case = {"id": "case", "checks": [{"id": "verifier", "kind": "harbor_reward", "reward": "reward"}]}
        self.handoff = object.__new__(pi_oauth.Handoff)
        self.handoff.jobs = self.root / "private-jobs"
        self.handoff._secrets = []
        self.source = self.handoff.jobs / "baseline" / "case__synthetic"
        artifact = self.source / "artifacts" / "answer.txt"
        artifact.parent.mkdir(parents=True)
        artifact.write_text("Synthetic answer.\n", encoding="utf-8")
        self.native = {
            "task_name": "case", "trial_name": self.source.name,
            "started_at": "2025-01-01T00:00:00+00:00", "finished_at": "2025-01-01T00:00:01+00:00",
            "reward_valid": True, "exception_info": None,
            "config": {
                "task": {"path": str(self.store.root / "experiments" / "privacy" / "tasks" / "case")},
                "agent": {"name": pi_oauth.AGENT_IMPORT, "import_path": None,
                          "model_name": self.plan["model"], "skills": []},
            },
            "agent_info": {"name": "pi", "version": "1.7.0",
                           "model_info": {"name": "synthetic", "provider": "openai-codex"}},
            "agent_result": {"metadata": {"pi": copy.deepcopy(SUMMARY)}},
            "verifier_result": {"rewards": {"reward": 1}},
        }
        self.sequence = 0

    def publish(self, native):
        (self.source / "result.json").write_text(json.dumps(native), encoding="utf-8")
        self.sequence += 1
        destination = self.root / f"published-{self.sequence}"
        self.assertIsNone(self.handoff.publish("baseline", destination))
        trial = destination / self.source.name
        return trial, read_json(trial / "result.json")

    def test_nested_values_are_removed_before_publication_and_cannot_pass(self):
        paths = [
            ("task_name",), ("trial_name",), ("started_at",), ("finished_at",), ("reward_valid",),
            ("config",), ("config", "task"), ("config", "task", "path"),
            ("config", "agent"), ("config", "agent", "name"),
            ("config", "agent", "import_path"), ("config", "agent", "model_name"),
            ("config", "agent", "skills"),
            ("agent_info", "name"), ("agent_info", "version"),
            ("agent_info", "model_info", "name"), ("agent_info", "model_info", "provider"),
            ("verifier_result", "rewards", "reward"),
        ]
        hidden = {"hidden_reasoning": "synthetic-hidden-reasoning",
                  "provider_error": "synthetic-provider-error"}
        for path in paths:
            for payload in (hidden, [hidden]):
                with self.subTest(path=path, payload=type(payload).__name__):
                    native = copy.deepcopy(self.native)
                    parent = native
                    for key in path[:-1]:
                        parent = parent[key]
                    parent[path[-1]] = payload
                    trial, retained = self.publish(native)
                    raw = (trial / "result.json").read_text(encoding="utf-8")
                    self.assertNotIn("synthetic-hidden-reasoning", raw)
                    self.assertNotIn("synthetic-provider-error", raw)
                    self.assertIn(path[0], retained)
                    if path in (("agent_info", "name"), ("agent_info", "version"),
                                ("agent_info", "model_info", "name"), ("agent_info", "model_info", "provider"),
                                ("config", "agent", "skills")):
                        marker = retained
                        for key in path:
                            marker = marker[key]
                        self.assertIs(marker, False)
                    with self.assertRaises(Invalid):
                        harbor.trial_result(self.store, self.plan, self.condition, trial, self.case)

    def test_invalid_optional_values_do_not_become_success(self):
        for path, value in (
            (("agent_info", "name"), None), (("agent_info", "version"), 7),
            (("agent_info", "model_info", "provider"), False),
            (("config", "agent", "import_path"), []),
            (("config", "agent", "skills"), [False]), (("reward_valid",), 1),
        ):
            with self.subTest(path=path, value=value):
                native = copy.deepcopy(self.native)
                parent = native
                for key in path[:-1]:
                    parent = parent[key]
                parent[path[-1]] = value
                trial, _ = self.publish(native)
                with self.assertRaises(Invalid):
                    harbor.trial_result(self.store, self.plan, self.condition, trial, self.case)

    def test_valid_metadata_and_nullable_fields_are_preserved(self):
        for nullable in (False, True):
            with self.subTest(nullable=nullable):
                native = copy.deepcopy(self.native)
                if nullable:
                    native["started_at"] = None
                    native["agent_info"]["model_info"] = {"name": None, "provider": None}
                trial, retained = self.publish(native)
                self.assertEqual(retained, native)
                row = harbor.trial_result(self.store, self.plan, self.condition, trial, self.case)
                self.assertEqual(row["status"], "ok")
                self.assertEqual(row["metadata"]["harbor"]["agent_info"]["version"], "1.7.0")

    def test_valid_skill_paths_and_null_model_information_are_preserved(self):
        native = copy.deepcopy(self.native)
        self.condition.update(name="candidate", skill={"name": "synthetic"}, skill_dir="demo")
        skills = [str(self.store.root / "experiments" / "privacy" / "skills" / "candidate" / "demo")]
        native["config"]["agent"]["skills"] = skills
        native["agent_info"]["model_info"] = None
        trial, retained = self.publish(native)
        self.assertEqual(retained, native)
        self.assertEqual(harbor.trial_result(self.store, self.plan, self.condition, trial, self.case)["status"], "ok")

    def test_valid_unmodeled_config_and_absent_optional_fields_are_preserved(self):
        native = copy.deepcopy(self.native)
        self.plan.update(agent="oracle", model=None, pi_oauth=False)
        native["config"]["agent"].update(name="oracle", model_name=None)
        del native["agent_result"]
        del native["agent_info"]
        del native["reward_valid"]
        trial, retained = self.publish(native)
        self.assertEqual(retained, native)
        self.assertEqual(harbor.trial_result(self.store, self.plan, self.condition, trial, self.case)["status"], "ok")
