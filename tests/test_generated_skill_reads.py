"""Installed read observations use the pre-prompt snapshot, not generated files."""

import shutil
import unittest

from skill_eval.core import Invalid, evaluate, skill_snapshot
from skill_eval.discovery import validate_observation
from skill_eval.harbor import pi_summary
from tests import test_discovery_sdk


@unittest.skipUnless(shutil.which("node"), "Node is unavailable")
class GeneratedSkillReadTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_discovery_sdk.DiscoverySdkTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.skill = self.fixture.skill
        (self.skill / "failed.txt").write_text("Unreadable in the synthetic tool event")
        self.snapshot = skill_snapshot(self.skill)
        self.fixture.sdk.write_text(test_discovery_sdk.FAKE_SDK.replace(
            'import { existsSync } from "node:fs";',
            'import { existsSync, readFileSync, writeFileSync } from "node:fs";'
        ).replace(
            'if (process.env.FAKE_EVENTS === "read") {',
            '''if (process.env.FAKE_EVENTS === "read") {
        const generated = join(dirname(expected), "generated.txt");
        writeFileSync(generated, "Successful artifact");
        for (const [id, path] of [["generated", generated], ["directory", dirname(expected)],
            ["symlink-file", join(dirname(expected), "linked.txt")],
            ["symlink-directory", join(dirname(expected), "linked-dir/note.txt")]]) {
          readFileSync(path === dirname(expected) ? expected : path);
          listener({type: "tool_execution_start", toolName: "read", toolCallId: id, args: {path}});
          listener({type: "tool_execution_end", toolCallId: id, isError: false});
        }
        readFileSync(expected);
        readFileSync(join(dirname(expected), "references/note.txt"));'''
        ))
        (self.skill / "linked.txt").symlink_to("SKILL.md")
        (self.skill / "linked-dir").symlink_to("references", target_is_directory=True)

    def test_generated_reads_do_not_reject_successful_artifacts(self):
        for mode in ("natural", "forced", "baseline"):
            with self.subTest(mode=mode):
                (self.skill / "generated.txt").unlink(missing_ok=True)
                status, summary = self.fixture.run_session(mode=mode, events="read")
                self.assertEqual(status, 0)
                self.assertTrue((self.skill / "generated.txt").is_file())
                # Exercise the unchanged host allowlist before checking the artifact.
                pi_summary({"agent_result": {"metadata": {"pi": summary}}})
                selected = {"mode": mode, "name": "synthetic-skill"}
                validate_observation(summary["discovery"], summary["skill_files_read"], selected, self.snapshot)
                prefix = "/skill-eval-installed/skills/synthetic-skill/"
                self.assertEqual(summary["skill_files_read"], [] if mode == "baseline" else
                                 [prefix + "SKILL.md", prefix + "references/note.txt"])
                self.assertEqual(summary["discovery"]["forced_context"], mode == "forced")
                result = evaluate({"checks": [{"id": "artifact", "kind": "contains", "text": "Successful artifact"}]},
                                  {"status": "ok", "output": (self.skill / "generated.txt").read_text()})
                self.assertEqual(result["status"], "pass")
                if mode != "baseline":
                    with self.assertRaises(Invalid):
                        validate_observation(summary["discovery"], [prefix + "generated.txt"], selected, self.snapshot)

    def test_enumeration_is_bounded_before_prompting(self):
        for index in range(257):
            (self.skill / f"extra-{index}.txt").write_text("Original")
        status, summary = self.fixture.run_session(events="read")
        self.assertEqual(status, 1)
        self.assertEqual(summary["failure_code"], "discovery_unavailable")
        self.assertEqual(summary["tool_calls"], {})
        self.assertFalse((self.skill / "generated.txt").exists())


if __name__ == "__main__":
    unittest.main()
