"""Synthetic discovery evidence remains portable without historical plans or runs."""

import json
import unittest
from unittest.mock import patch

from skill_eval.core import fingerprint
from tests import test_discovery, test_portable_cases


class DiscoveryProvenanceTests(unittest.TestCase):
    def setUp(self):
        guard = patch("skill_eval.pi_oauth.sdk_path", side_effect=AssertionError("No installed provider or auth access."))
        guard.start()
        self.addCleanup(guard.stop)

    def fixture(self):
        fixture = test_discovery.DiscoveryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def retained(self, fixture, slots, name):
        view = fixture.cli("comparison", "plan", *(slot["selection"]["plan_id"] for slot in slots), "--name", name)
        view = fixture.cli("comparison", "decide", name, "--expect-state", view["state_sha256"],
                           "--choice", "defer", "--note", "Retain synthetic historical discovery evidence.")
        kept = fixture.cli("comparison", "retain", name, "--suite", name, "--expect-state", view["state_sha256"])
        bundle = fixture.directory / (name + "-export")
        fixture.cli("suite", "export", name, bundle, "--expect-suite", kept["suite_sha256"])
        return view, kept, bundle

    def test_discovery_contract_and_observations_round_trip_in_fresh_store(self):
        for mode in ("natural", "forced"):
            for observations in (True, False):
                with self.subTest(mode=mode, observations=observations):
                    fixture = self.fixture()
                    fixture.controls(mode)
                    schedule = fixture.schedule("positive", "negative")
                    status, out, error = fixture.run_schedule(schedule, observations=observations)
                    self.assertEqual(status, 0, out + error)
                    source_store = fixture.store
                    for offset, control in ((0, "relevant"), (4, "irrelevant")):
                        fixture.store = source_store
                        view, kept, bundle = self.retained(fixture, schedule["schedule"][offset:offset + 2], control)
                        provenance = kept["provenance"]
                        for side in ("old", "new"):
                            self.assertEqual(provenance["plans"][side]["discovery"], view[side]["discovery"])
                            self.assertEqual(provenance["activation"][side], view["artifacts"][side]["activation"])
                            self.assertEqual(provenance["plans"][side]["discovery"]["control"], control)
                            if not observations:
                                for field in ("status", "discovery", "listing", "body_read", "forced_context"):
                                    self.assertEqual(provenance["activation"][side][field], "unknown")
                        self.assertEqual(provenance["plans"]["new"]["discovery"]["mode"], mode)
                        self.assertIsNone(provenance["skills"]["old"])
                        fixture.store = fixture.directory / (control + "-fresh")
                        imported = fixture.cli("suite", "import", bundle, "--name", control,
                                               "--expect-suite", kept["suite_sha256"])
                        self.assertEqual(imported, kept)
                        self.assertEqual(fixture.cli("suite", "show", control), kept)
                        self.assertFalse((fixture.store / "experiments").exists())
                        self.assertEqual(list((fixture.store / "runs").iterdir()), [])

    def test_import_rejects_malformed_discovery_metadata_even_with_new_seal(self):
        fixture = self.fixture()
        fixture.controls()
        schedule = fixture.schedule("positive", "negative")
        status, out, error = fixture.run_schedule(schedule)
        self.assertEqual(status, 0, out + error)
        _view, kept, bundle = self.retained(fixture, schedule["schedule"][4:6], "malformed")
        original = json.loads((bundle / "suite.json").read_text())
        mutations = [
            ("plans.new.discovery", None),
            ("plans.new.discovery.mode", "injected"),
            ("plans.new.discovery", {**original["provenance"]["plans"]["new"]["discovery"],
                                      "mode": "forced", "label": "DIAGNOSTIC forced full-body context"}),
            ("plans.new.discovery.control", "unrelated"),
            ("plans.new.discovery.control", "relevant"),
            ("plans.new.discovery.name", "../unsafe"),
            ("plans.new.discovery.installation", "/host/SKILL.md"),
            ("plans.new.discovery.pi_version", "unknown"),
            ("plans.new.discovery.node_major", True),
            ("plans.new.discovery.timeout_seconds", 91),
            ("plans.new.discovery.settings.projectTrusted", True),
            ("plans.new.discovery.settings.retry.maxRetries", False),
            ("plans.new.discovery.observation_limit", "All access observed"),
            ("plans.new.discovery.message_body", "PRIVATE_DO_NOT_RETAIN"),
            ("activation", None),
            ("activation.new", {}),
            ("activation.new.status", "activated"),
            ("activation.new.status", "unknown"),
            ("activation.new.body_read", "unknown"),
            ("activation.new.listing", "unknown"),
            ("activation.new.forced_context", "observed"),
            ("activation.new.observation_limit", "Unlimited"),
            ("activation.new.skill_files_read", "SKILL.md"),
            ("activation.new.skill_files_read", ["/host/SKILL.md"]),
            ("activation.new.skill_files_read", ["/skill-eval-installed/skills/synthetic-skill/missing.txt"]),
            ("activation.new.skill_files_read", ["/skill-eval-installed/skills/synthetic-skill/../SKILL.md"]),
            ("activation.new.skill_files_read", ["/skill-eval-installed/skills/synthetic-skill/SKILL.md"] * 65),
            ("activation.new.message_body", "PRIVATE_DO_NOT_RETAIN"),
            ("activation.old.discovery", "observed"),
            ("skills.old", original["provenance"]["skills"]["new"]),
            ("skills.new", None),
        ]
        for index, (field, invalid) in enumerate(mutations):
            with self.subTest(field=field, invalid=invalid):
                value = json.loads(json.dumps(original))
                target = value["provenance"]
                keys = field.split(".")
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = invalid
                self.reject_import(fixture, bundle, value, index)
        for index, fields in enumerate((("plans.old.discovery",), ("activation",),
                                        ("plans.old.discovery", "plans.new.discovery")), start=len(mutations)):
            with self.subTest(missing=fields):
                value = json.loads(json.dumps(original))
                for field in fields:
                    target = value["provenance"]
                    keys = field.split(".")
                    for key in keys[:-1]:
                        target = target[key]
                    del target[keys[-1]]
                self.reject_import(fixture, bundle, value, index)
        # A valid metadata change must still invalidate the original suite seal.
        value = json.loads(json.dumps(original))
        for side in ("old", "new"):
            value["provenance"]["plans"][side]["discovery"]["control"] = "relevant"
        (bundle / "suite.json").write_text(json.dumps(value))
        (bundle / "seal.json").write_text(json.dumps({"suite_sha256": kept["suite_sha256"]}))
        fixture.store = fixture.directory / "stale-seal"
        fixture.cli("suite", "import", bundle, "--name", "rejected", "--expect-suite", fingerprint(value), expected=2)
        self.assertFalse((fixture.store / "suites").exists())

    def reject_import(self, fixture, bundle, value, index):
        digest = fingerprint(value)
        (bundle / "suite.json").write_text(json.dumps(value))
        (bundle / "seal.json").write_text(json.dumps({"suite_sha256": digest}))
        fixture.store = fixture.directory / f"invalid-{index}"
        fixture.cli("suite", "import", bundle, "--name", "rejected", "--expect-suite", digest, expected=2)
        for namespace in ("drafts", "qualified-cases", "suites"):
            self.assertFalse((fixture.store / namespace).exists())

    def test_non_discovery_bundles_remain_optional_and_portable(self):
        fixture = test_portable_cases.PortableCaseTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        _path, _spec, kept, bundle = fixture.exported()
        self.assertNotIn("activation", kept["provenance"])
        for plan in kept["provenance"]["plans"].values():
            self.assertNotIn("discovery", plan)
        fixture.store = fixture.directory / "fresh"
        self.assertEqual(fixture.import_case(bundle, kept), kept)


if __name__ == "__main__":
    unittest.main()
