"""Portable approved cases through the CLI and synthetic external Harbor process."""

import json
import unittest
from pathlib import Path

from skill_eval.core import fingerprint
from tests import test_gate


class PortableCaseTests(unittest.TestCase):
    directory: Path
    store: Path
    setUp = test_gate.GateTests.setUp
    cli = test_gate.GateTests.cli
    draft = test_gate.GateTests.draft
    proposal = test_gate.GateTests.proposal
    propose = test_gate.GateTests.propose
    approve = test_gate.GateTests.approve
    plan = test_gate.GateTests.plan
    base_selection = test_gate.GateTests.base_selection
    selection = test_gate.GateTests.selection
    pair = test_gate.GateTests.pair
    execute = test_gate.GateTests.execute
    run_pair = test_gate.GateTests.run_pair
    completed = test_gate.GateTests.completed
    retained = test_gate.GateTests.retained
    run_gate = test_gate.GateTests.run_gate

    def exported(self):
        path, spec, _old = self.retained()
        kept = self.cli("suite", "show", "selected")
        bundle = self.directory / "portable"
        self.cli("suite", "export", "selected", bundle, "--expect-suite", kept["suite_sha256"])
        return path, spec, kept, bundle

    def import_case(self, bundle, kept, name="selected", expected=0):
        return self.cli("suite", "import", bundle, "--name", name,
                        "--expect-suite", kept["suite_sha256"], expected=expected)

    def test_fresh_import_gates_without_reapproval_or_fabricated_history(self):
        path, _spec, kept, bundle = self.exported()
        self.store = self.directory / "fresh"
        self.assertEqual(self.import_case(bundle, kept), kept)
        self.assertEqual(self.cli("qualify", "show", "case-1"), kept["case"]["qualification"])
        self.assertEqual(self.cli("draft", "show", "case-1"), kept["case"]["draft"])
        records = self.store / "qualified-cases" / "case-1"
        self.assertFalse((records / "1.json").exists())
        self.assertFalse((records / "2.json").exists())
        for file in self.store.rglob("*"):
            self.assertEqual(file.stat().st_mode & 0o077, 0, str(file))
        plan = self.cli("gate", "plan", path, "--name", "portable")
        sha = plan["plan_sha256"]
        self.assertEqual(self.run_gate(plan)[0], 2)
        status, out, err = self.run_gate(plan, "correct answer", "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 0, out + err)
        self.assertEqual(json.loads(out)["status"], "pass")
        self.assertEqual(self.cli("suite", "show", "selected"), kept)
        before = {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}
        self.import_case(bundle, kept, expected=2)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        state = self.cli("qualify", "show", "case-1")
        changed = self.propose(self.proposal(check={"id": "changed", "kind": "contains", "text": "correct answer"}), state)
        self.assertEqual(changed["revision"], state["revision"] + 1)
        self.assertIsNone(changed["approval"])
        self.cli("gate", "plan", path, "--name", "invalidated", expected=2)
        self.import_case(bundle, kept, name="cannot-reset", expected=2)
        self.assertEqual(self.cli("qualify", "show", "case-1"), changed)

    def test_import_conflicts_never_replace_drafts_qualifications_or_suites(self):
        _path, _spec, kept, bundle = self.exported()
        original_store = self.store
        for conflict in ("draft", "qualification", "suite"):
            with self.subTest(conflict=conflict):
                self.store = self.directory / ("conflict-" + conflict)
                if conflict == "draft":
                    self.draft()
                else:
                    folder = self.store / ("qualified-cases/case-1" if conflict == "qualification" else "suites/selected")
                    folder.mkdir(parents=True, mode=0o700)
                    for parent in (self.store, folder.parent):
                        parent.chmod(0o700)
                    (folder / "existing.json").write_text("Synthetic conflicting record")
                before = {p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}
                self.import_case(bundle, kept, expected=2)
                self.assertEqual({p: p.read_bytes() for p in self.store.rglob("*") if p.is_file()}, before)
                if conflict != "draft":
                    self.assertFalse((self.store / "drafts" / "case-1").exists())
        self.store = original_store

    def test_import_rejects_drift_and_invalid_drafts_before_persistence(self):
        _path, _spec, kept, bundle = self.exported()
        original = json.loads((bundle / "suite.json").read_text())
        for index, mutation in enumerate(("context", "check", "path", "source", "items", "revision")):
            with self.subTest(mutation=mutation):
                self.store = self.directory / f"invalid-{index}"
                value = json.loads(json.dumps(original))
                case = value["case"]
                if mutation == "context":
                    case["context"]["files_sha256"]["input.txt"] = "0" * 64
                elif mutation == "check":
                    case["qualification"]["proposal"]["spec"]["check"]["text"] = "changed"
                elif mutation == "path":
                    case["draft"]["draft_id"] = "../escape"
                elif mutation == "source":
                    case["draft"]["source"]["format"] = "unknown"
                elif mutation == "items":
                    case["draft"]["items"] *= 4000
                else:
                    case["qualification"]["revision"] = 1001
                case["version_sha256"] = fingerprint({k: v for k, v in case.items() if k != "version_sha256"})
                (bundle / "suite.json").write_text(json.dumps(value))
                sha = fingerprint(value)
                (bundle / "seal.json").write_text(json.dumps({"suite_sha256": sha}))
                self.import_case(bundle, {"suite_sha256": sha}, expected=2)
                for namespace in ("drafts", "qualified-cases", "suites"):
                    self.assertFalse((self.store / namespace).exists())
        (bundle / "suite.json").write_text(json.dumps(original))
        (bundle / "seal.json").write_text(json.dumps({"suite_sha256": kept["suite_sha256"]}))

    def test_import_rejects_unsafe_local_paths_and_snapshot_permissions(self):
        _path, _spec, kept, bundle = self.exported()
        for kind in ("permissions", "symlink"):
            with self.subTest(kind=kind):
                self.store = self.directory / kind
                self.store.mkdir(mode=0o700)
                path = self.store / "qualified-cases"
                if kind == "permissions":
                    path.mkdir(mode=0o755)
                    path.chmod(0o755)
                else:
                    path.symlink_to(bundle, target_is_directory=True)
                self.import_case(bundle, kept, expected=2)
                self.assertFalse((self.store / "drafts").exists())
        self.store = self.directory / "private-import"
        self.import_case(bundle, kept)
        snapshot = self.store / "qualified-cases" / "case-1" / "imported.json"
        snapshot.chmod(0o644)
        self.cli("qualify", "show", "case-1", expected=2)
        snapshot.chmod(0o600)
        state = self.cli("qualify", "show", "case-1")
        first = self.propose(self.proposal(), state)
        self.propose(self.proposal(), first)
        (snapshot.parent / f'{first["revision"]}.json').unlink()
        self.cli("qualify", "show", "case-1", expected=2)

    def test_discovery_retention_preserves_null_baseline_skill(self):
        path, spec = self.base_selection()
        skill = Path(spec["skill"])
        (skill / "SKILL.md").write_text("---\nname: synthetic-skill\ndescription: Synthetic task.\n---\nSynthetic body.")
        spec.update(agent="pi", model="openai-codex/synthetic", pi_oauth=True,
                    discovery={"mode": "baseline", "control": "relevant", "name": "synthetic-skill"}, skill=None)
        for side in ("old", "new"):
            if side == "new":
                spec["skill"] = str(skill)
                spec["discovery"]["mode"] = "natural"
            path.write_text(json.dumps(spec))
            ready = self.cli("replay", "readiness", "case-1", path)
            self.cli("replay", "plan", "case-1", path, "--name", side, "--expect-readiness", ready["readiness_sha256"])
        pair = self.cli("comparison", "plan", "old", "new", "--name", "change")
        old = self.cli("replay", "show", "old")
        sha = pair["pair_sha256"]
        status, out, err = self.run_pair(pair, old, "ok", "--trust-plan", sha, "--approve-cost", sha)
        self.assertEqual(status, 1, out + err)
        view = self.cli("comparison", "show", "change")
        view = self.cli("comparison", "decide", "change", "--expect-state", view["state_sha256"],
                        "--choice", "defer", "--note", "Retain synthetic discovery failure.")
        kept = self.cli("comparison", "retain", "change", "--suite", "discovery", "--expect-state", view["state_sha256"])
        self.assertIsNone(kept["provenance"]["skills"]["old"])
        self.assertEqual(kept["provenance"]["skills"]["new"]["snapshot_sha256"], view["new"]["skill"]["snapshot_sha256"])
