"""Synthetic installed-discovery checks at CLI, HTTP and external-process boundaries."""

import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skill_eval import cli
from skill_eval.core import Store
from skill_eval.repeat import RepeatReview
from skill_eval.review import create_server
from tests.test_repeat import RepeatTests


class DiscoveryTests(unittest.TestCase):
    setUp = RepeatTests.setUp
    cli = RepeatTests.cli
    draft = RepeatTests.draft
    proposal = RepeatTests.proposal
    propose = RepeatTests.propose
    approve = RepeatTests.approve
    base_selection = RepeatTests.base_selection
    execute = RepeatTests.execute
    request = RepeatTests.request
    post = RepeatTests.post
    stop = RepeatTests.stop
    directory: Path
    store: Path
    export: Path

    def selection(self):
        path, spec = self.base_selection()
        skill = Path(spec["skill"])
        (skill / "SKILL.md").write_text(
            "---\nname: synthetic-skill\ndescription: Use for the synthetic relevant request.\n---\n"
            "Synthetic skill body. Read references/note.txt.\n")
        (skill / "references").mkdir()
        (skill / "references" / "note.txt").write_text("Synthetic reference")
        spec.update(agent="pi", model="openai-codex/synthetic", pi_oauth=True,
                    discovery={"mode": "natural", "control": "relevant", "name": "synthetic-skill"})
        path.write_text(json.dumps(spec))
        return path, spec

    def test_readiness_and_plans_keep_baseline_empty_and_install_contract_explicit(self):
        path, spec = self.selection()
        ready = self.cli("replay", "readiness", "case-1", path)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["discovery"]["installation"], "isolated-agentDir/skills/synthetic-skill/SKILL.md")
        self.cli("replay", "plan", "case-1", path, "--name", "installed",
                 "--expect-readiness", ready["readiness_sha256"])
        spec["discovery"]["mode"] = "baseline"
        spec["skill"] = None
        path.write_text(json.dumps(spec))
        ready = self.cli("replay", "readiness", "case-1", path)
        self.assertEqual(ready["skill_files_sha256"], {})
        self.assertEqual(ready["conditions"], ["baseline"])
        baseline = self.cli("replay", "plan", "case-1", path, "--name", "baseline",
                            "--expect-readiness", ready["readiness_sha256"])
        self.assertIsNone(baseline["plan"]["conditions"][0]["skill"])
        self.assertNotIn("--skill", baseline["commands"][0])
        pair = self.cli("comparison", "plan", "baseline", "installed", "--name", "positive")
        self.assertEqual(pair["old"]["case_sha256"], pair["new"]["case_sha256"])
        self.assertEqual(pair["new"]["discovery"]["mode"], "natural")
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_missing_invalid_and_non_invokable_skills_fail_passive_readiness(self):
        path, spec = self.selection()
        skill = Path(spec["skill"]) / "SKILL.md"
        original = skill.read_text()
        for content in (None, "No frontmatter", original.replace("synthetic-skill", "Wrong_Name"),
                        original.replace("description: Use for the synthetic relevant request.", "description: "),
                        original.replace("description: Use for the synthetic relevant request.", "description: false"),
                        original.replace("description: Use for the synthetic relevant request.", "description: 123"),
                        original.replace("description: Use for the synthetic relevant request.", "description: bad: YAML"),
                        original.replace("---\nSynthetic", "disable-model-invocation: true\n---\nSynthetic"),
                        original.replace("name: synthetic-skill", "name: synthetic-skill\nname: duplicate")):
            with self.subTest(content=content):
                if content is None:
                    skill.unlink()
                else:
                    skill.write_text(content)
                ready = self.cli("replay", "readiness", "case-1", path, expected=1)
                self.assertFalse(ready["ready"])
                self.cli("replay", "plan", "case-1", path, "--name", "blocked",
                         "--expect-readiness", ready["readiness_sha256"], expected=2)
                self.assertFalse((self.store / "experiments").exists())
        self.assertFalse((self.directory / "calls.jsonl").exists())

    def test_missing_skill_selection_is_not_an_empty_treatment(self):
        path, spec = self.selection()
        spec["skill"] = None
        path.write_text(json.dumps(spec))
        report = self.cli("replay", "readiness", "case-1", path, expected=1)
        self.assertFalse(report["ready"])
        self.assertIn("selected skill", str(report["issues"]))

    def pair(self, path, spec, case, label, mode="natural", control="relevant"):
        skill = spec["skill"]
        for side in ("old", "new"):
            spec["discovery"].update(mode="baseline" if side == "old" else mode, control=control)
            spec["skill"] = None if side == "old" else skill
            path.write_text(json.dumps(spec))
            ready = self.cli("replay", "readiness", case, path)
            self.cli("replay", "plan", case, path, "--name", label + "-" + side,
                     "--expect-readiness", ready["readiness_sha256"])
        return self.cli("comparison", "plan", label + "-old", label + "-new", "--name", label)

    def controls(self, mode="natural"):
        path, spec = self.selection()
        positive = self.pair(path, spec, "case-1", "positive", mode)
        # A second explicit synthetic request and human-approved outcome, not a criterion inferred from the skill.
        events = json.loads(self.export.read_text())
        events[1]["message"]["content"] = "Return the approved synthetic answer for an unrelated request."
        self.export.write_text(json.dumps(events))
        edits = self.directory / "edits.json"
        preview = self.cli("capture", self.export, "--edits", edits)
        self.cli("capture", self.export, "--edits", edits, "--approve", "--expect-preview",
                 preview["preview_sha256"], "--draft-id", "case-2")
        proposal = self.directory / "second-proposal.json"
        proposal.write_text(json.dumps(self.proposal(correct_result={"case_id": "case-2", "status": "ok", "output": "correct answer"})))
        state = self.cli("qualify", "show", "case-2")
        state = self.cli("qualify", "propose", "case-2", proposal, "--revision", state["revision"], "--expect-state", state["state_sha256"])
        self.cli("qualify", "approve", "case-2", "--revision", state["revision"], "--expect-state", state["state_sha256"],
                 "--approve", "--note", "Approved unrelated synthetic request and artifact outcome.")
        negative = self.pair(path, spec, "case-2", "negative", mode, "irrelevant")
        return positive, negative

    def schedule(self, *pairs, name="study", expected=0, order="old,new"):
        flags = [flag for pair in pairs for flag in ("--pair", pair)]
        return self.cli("repeat", "plan", *flags, "--name", name, "--attempts", 2, "--order", order,
                        "--max-trials", len(pairs) * 4, "--total-seconds", 30, expected=expected)

    def test_natural_schedule_requires_positive_and_irrelevant_controls_and_keeps_exact_budget(self):
        positive, negative = self.controls()
        self.schedule("positive", name="incomplete", expected=2)
        self.assertFalse((self.store / "repeats" / "incomplete").exists())
        value = self.schedule("positive", "negative")
        self.assertEqual(value["trials"], 8)
        self.assertEqual(value["counts"]["skipped"], 8)
        self.assertEqual(value["discovery"]["label"], "natural installed discovery")
        self.assertEqual(value["discovery"]["controls"], ["relevant", "irrelevant"])
        self.assertEqual({row["selection"]["case_sha256"] for row in value["schedule"]},
                         {positive["old"]["case_sha256"], negative["old"]["case_sha256"]})
        self.assertEqual({row["selection"]["discovery"]["mode"] for row in value["schedule"]}, {"baseline", "natural"})
        self.assertEqual(self.cli("repeat", "show", "study"), value)

    @contextmanager
    def fake_provider(self, model, *, timeout=45):
        self.assertEqual(model, "openai-codex/synthetic")
        self.assertGreater(timeout, 0)
        self.assertLessEqual(timeout, 30)
        with tempfile.TemporaryDirectory(dir=self.directory) as temporary:
            root = Path(temporary)
            self.provider_roots.append(root)
            try:
                yield SimpleNamespace(jobs=root / "jobs", env=dict(os.environ), stop_containers=lambda: None,
                                      publish=lambda condition, destination: shutil.copytree(root / "jobs" / condition, destination) and None)
            finally:
                self.provider_cleanups.append(root)

    def run_schedule(self, value, *, observations=True, mode="ok"):
        old = self.cli("replay", "show", "positive-old")
        self.execute(old)  # Write an executable fake Harbor; no execution approval.
        fake = self.directory / "fake_harbor.py"
        script = fake.read_text().replace("assert name == 'replay'", "assert name in ('replay', 'baseline')")
        script = script.replace("'skills': [args[args.index('--skill') + 1]]", "'skills': [args[args.index('--skill') + 1]] if '--skill' in args else []")
        script = script.replace("if mode == 'native-error':", '''import os
contract = json.loads(os.environ['SKILL_EVAL_DISCOVERY'])
assert contract['mode'] == ('baseline' if '--skill' not in args else contract['mode'])
assert (contract['mode'] == 'baseline') == ('--skill' not in args)
installed = '/skill-eval-installed/skills/synthetic-skill/SKILL.md'
paths = [] if contract['mode'] == 'baseline' else [installed]
summary = {'ok': True, 'input_tokens': 2, 'output_tokens': 3, 'cache_tokens': 0, 'cost_usd': 0,
           'skill_files_read': paths if native['task_name'] == 'case-2' else [], 'tool_calls': {'bash': 1},
           'stop_reason': 'stop', 'thinking': 'low'}
if OBSERVATIONS:
    summary['discovery'] = {'mode': contract['mode'], 'discovered_paths': paths, 'listed_paths': paths,
                            'forced_context': contract['mode'] == 'forced'}
else:
    summary['skill_files_read'] = []
native['agent_result'] = {'metadata': {'pi': summary}}
if mode == 'discovery-unavailable':
    native['agent_result']['metadata']['pi'] = {'failure_code': 'discovery_unavailable'}
if mode == 'invalid-summary':
    summary['discovery']['message_body'] = 'PRIVATE_DO_NOT_RETAIN'
if mode == 'native-error':'''.replace('OBSERVATIONS', repr(observations)))
        fake.write_text(script)
        self.provider_roots, self.provider_cleanups = [], []
        out, err = io.StringIO(), io.StringIO()
        with patch("skill_eval.harbor.HARBOR_ARGV", [sys.executable, str(fake), "correct answer", mode, str(self.directory / "calls.jsonl")]), \
             patch("skill_eval.pi_oauth.scoped_pi", self.fake_provider), redirect_stdout(out), redirect_stderr(err):
            status = cli.main(["--store", str(self.store), "repeat", "run", value["repeat_id"],
                               "--trust-plan", value["schedule_sha256"], "--approve-cost", value["schedule_sha256"]])
        return status, out.getvalue(), err.getvalue()

    def test_bounded_execution_and_http_keep_reads_separate_from_approved_outcomes(self):
        self.controls()
        value = self.schedule("positive", "negative")
        status, out, error = self.run_schedule(value)
        self.assertEqual(status, 0, out + error)
        result = json.loads(out)
        self.assertEqual(result["counts"]["pass"], 8)
        self.assertEqual(result["budget_consumption"]["started_trials"], 8)
        self.assertEqual(result["matched_attempts"], 4)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 8)
        self.assertEqual(result["results"][1]["artifact"]["activation"]["status"], "unknown")
        negative = result["results"][5]["artifact"]
        self.assertEqual(negative["activation"]["status"], "observed")
        self.assertEqual(negative["evaluation"]["status"], "pass")  # Observation cannot change the approved outcome.
        self.assertEqual(negative["activation"]["body_read"], "observed")
        self.assertEqual(self.provider_roots, self.provider_cleanups)
        self.assertTrue(all(not root.exists() for root in self.provider_roots))
        with create_server(None, None, repeat=RepeatReview(Store(self.store), "study")) as server:
            self.server = server
            self.thread = threading.Thread(target=server.serve_forever, daemon=True)
            self.thread.start()
            self.origin = f"http://127.0.0.1:{server.server_port}"
            try:
                status, _, loaded = self.request("GET", "/api/repeat")
                self.assertEqual(status, 200)
                self.token = loaded.pop("token")
                self.assertEqual(loaded, result)
                self.assertEqual(self.post("/api/repeat/run", {})[0], 404)
            finally:
                self.stop()

    def test_missing_observations_are_unknown_not_unused_or_activated(self):
        self.controls()
        value = self.schedule("positive", "negative")
        status, out, error = self.run_schedule(value, observations=False)
        self.assertEqual(status, 0, error + out[:1000])
        for row in json.loads(out)["results"]:
            activation = row["artifact"]["activation"]
            for key in ("status", "discovery", "listing", "body_read", "forced_context"):
                self.assertEqual(activation[key], "unknown")

    def test_forced_context_is_separately_budgeted_diagnostic_and_cannot_mix_with_natural(self):
        path, spec = self.selection()
        self.pair(path, spec, "case-1", "positive", "forced")
        value = self.schedule("positive", name="diagnostic")
        self.assertEqual(value["trials"], 4)
        self.assertEqual(value["discovery"]["label"], "DIAGNOSTIC forced full-body context")
        status, out, error = self.run_schedule(value)
        self.assertEqual(status, 0, error + out[:1000])
        result = json.loads(out)
        self.assertEqual(result["results"][1]["artifact"]["activation"]["forced_context"], "observed")
        self.assertEqual(result["results"][1]["artifact"]["activation"]["status"], "unknown")
        # A new natural plan is not an extra arm in the approved diagnostic schedule.
        spec["discovery"]["mode"] = "natural"
        spec["discovery"]["control"] = "irrelevant"
        path.write_text(json.dumps(spec))
        ready = self.cli("replay", "readiness", "case-1", path)
        self.cli("replay", "plan", "case-1", path, "--name", "natural", "--expect-readiness", ready["readiness_sha256"])
        self.cli("comparison", "plan", "positive-old", "natural", "--name", "mixed", expected=2)
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 4)
        self.assertEqual(self.cli("repeat", "show", "diagnostic"), result)

    def test_invalid_observation_metadata_cannot_create_passes_or_expose_bodies(self):
        self.controls()
        value = self.schedule("positive", "negative")
        status, out, error = self.run_schedule(value, mode="invalid-summary")
        self.assertEqual(status, 1, error + out[:1000])
        result = json.loads(out)
        self.assertEqual(result["counts"]["error"], 1)
        self.assertEqual(result["counts"]["pass"], 0)
        self.assertEqual(result["counts"]["skipped"], 7)
        self.assertNotIn("PRIVATE_DO_NOT_RETAIN", out)
        self.assertEqual(result["results"][0]["artifact"]["activation"]["status"], "unknown")

    def test_control_cases_cannot_change_the_selected_skill_version(self):
        self.controls()
        path = self.directory / "selection.json"
        spec = json.loads(path.read_text())
        skill = Path(spec["skill"]) / "SKILL.md"
        skill.write_text(skill.read_text() + "Changed treatment version.\n")
        ready = self.cli("replay", "readiness", "case-2", path)
        self.cli("replay", "plan", "case-2", path, "--name", "different-new", "--expect-readiness", ready["readiness_sha256"])
        self.cli("comparison", "plan", "negative-old", "different-new", "--name", "different")
        self.schedule("positive", "different", name="blocked", expected=2)
        self.assertFalse((self.store / "repeats" / "blocked").exists())

    def test_reversed_forced_schedule_keeps_roles_and_does_not_need_unrequested_extra_controls(self):
        path, spec = self.selection()
        self.pair(path, spec, "case-1", "positive", "forced")
        value = self.schedule("positive", order="new,old")
        self.assertEqual(value["discovery"]["label"], "DIAGNOSTIC forced full-body context")
        self.assertEqual([row["condition"] for row in value["schedule"]], ["new", "old", "new", "old"])
        status, out, error = self.run_schedule(value)
        self.assertEqual(status, 0, error + out[:1000])
        self.assertEqual(json.loads(out)["budget_consumption"]["started_trials"], 4)

    def test_discovery_setup_failure_is_diagnostic_and_stops_with_incomplete_pairs(self):
        self.controls()
        value = self.schedule("positive", "negative")
        status, out, error = self.run_schedule(value, mode="discovery-unavailable")
        self.assertEqual(status, 1, error + out[:1000])
        result = json.loads(out)
        self.assertEqual(result["state"], "stopping_error")
        self.assertEqual(result["counts"]["skipped"], 7)
        self.assertEqual(result["matched_attempts"], 0)
        self.assertEqual(result["results"][0]["artifact"]["runtime"]["phase"], "readiness")
        self.assertEqual(result["results"][0]["artifact"]["runtime"]["category"], "installed_skill_unavailable")
        self.assertEqual(result["results"][0]["artifact"]["activation"]["status"], "unknown")
        self.assertEqual(len((self.directory / "calls.jsonl").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
