"""Real Node process with an executable fake public SDK; no installed SDK execution."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from skill_eval.pi_oauth import RUNTIME

FAKE_SDK = r'''
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { join, dirname } from "node:path";
assert.equal(existsSync(process.argv[2]), false);
assert.equal(process.env.HOME, join(dirname(process.argv[2]), "home"));
const contract = JSON.parse(process.argv[6]);
const expected = join(process.env.HOME, "agent", "skills", contract.name, "SKILL.md");
let reloaded = false;
export const SettingsManager = { inMemory(settings, options) {
  assert.deepEqual(options, {projectTrusted: false});
  assert.deepEqual(settings, {compaction: {enabled: false}, retry: {enabled: false, maxRetries: 0, provider: {maxRetries: 0}}, cacheWarming: "off"});
  return {synthetic: true};
} };
export const SessionManager = {inMemory: cwd => ({cwd})};
export class DefaultResourceLoader {
  constructor(options) {
    assert.deepEqual(Object.keys(options).sort(), ["cwd", "agentDir", "settingsManager", "noExtensions", "noPromptTemplates", "noThemes", "noContextFiles", "noSkills"].sort());
    assert.equal(options.agentDir, join(process.env.HOME, "agent"));
    assert.equal(options.cwd, process.cwd());
    assert.equal(options.noSkills, false);
    for (const flag of ["noExtensions", "noPromptTemplates", "noThemes", "noContextFiles"]) assert.equal(options[flag], true);
  }
  async reload() { reloaded = true; }
  getSkills() {
    assert.equal(reloaded, true);
    let skills = contract.mode === "baseline" || process.env.FAKE_LOADER === "missing" ? [] : [{name: contract.name,
      filePath: expected, disableModelInvocation: process.env.FAKE_LOADER === "disabled"}];
    if (process.env.FAKE_LOADER === "identity") skills[0].name = "other";
    if (process.env.FAKE_LOADER === "path") skills[0].filePath = "/private/DO-NOT-RETAIN/SKILL.md";
    if (process.env.FAKE_LOADER === "extra") skills.push({name: "inherited", filePath: "/private/DO-NOT-RETAIN/SKILL.md"});
    return {skills, diagnostics: process.env.FAKE_LOADER === "warning" ? [{type: "warning", message: "DO-NOT-RETAIN"}] : []};
  }
}
export const ModelRuntime = {async create(options) {
  assert.equal(options.modelsPath, null);
  assert.equal(options.allowModelNetwork, false);
  assert.equal((await options.credentials.list()).length, 1);
  return {getModel: () => ({id: "synthetic"})};
}};
export async function createAgentSession(options) {
  assert.equal(reloaded, true);
  assert.equal(options.thinkingLevel, "low");
  assert.deepEqual(options.tools, ["read", "bash", "edit", "write"]);
  let listener;
  return {session: {
    systemPrompt: contract.mode === "baseline" || process.env.FAKE_LOADER === "listing" ? "No skills" : `<name>${contract.name}</name><location>${expected}</location>`,
    messages: [{role: "assistant", stopReason: "stop"}],
    subscribe(fn) {listener = fn;},
    async prompt(text, options) {
      assert.deepEqual(options, {expandPromptTemplates: false});
      assert.equal(text.includes("SYNTHETIC_FULL_BODY"), contract.mode === "forced");
      assert.ok(text.includes("Synthetic task"));
      assert.equal(text.includes("/skill:"), false);
      if (process.env.FAKE_EVENTS === "read") {
        for (const [id, path, isError] of [["body", expected, false], ["ref", join(dirname(expected), "references/note.txt"), false],
            ["failed", join(dirname(expected), "failed.txt"), true], ["long", join(dirname(expected), "x".repeat(1100)), false], ["outside", "/private/DO-NOT-RETAIN", false]]) {
          listener({type: "tool_execution_start", toolName: "read", toolCallId: id, args: {path}});
          listener({type: "tool_execution_end", toolCallId: id, isError, result: {content: "DO-NOT-RETAIN"}});
        }
      }
      // Bash access is deliberately not a read observation. Neither arguments nor output may survive.
      listener({type: "tool_execution_start", toolName: "bash", args: {command: "DO-NOT-RETAIN"}});
      if (process.env.FAKE_EVENTS === "overflow") {
        for (let n = 0; n < 1100; n++) {
          listener({type: "tool_execution_start", toolName: "read", toolCallId: `${n}`, args: {path: join(dirname(expected), `${n}.txt`)}});
          listener({type: "tool_execution_end", toolCallId: `${n}`, isError: false});
        }
      }
      listener({type: "message_end", message: {role: "assistant", content: "DO-NOT-RETAIN", usage: {input: 2, output: 3}}});
    },
    dispose() {}
  }};
}
'''


@unittest.skipUnless(shutil.which("node"), "Node is unavailable")
class DiscoverySdkTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.sdk = self.root / "fake-sdk.mjs"
        self.sdk.write_text(FAKE_SDK)
        self.home = self.root / "home"
        self.home.mkdir()
        self.instruction = self.root / "instruction.txt"
        self.instruction.write_text("Synthetic task")
        self.skill = self.home / "agent" / "skills" / "synthetic-skill"
        self.skill.mkdir(parents=True)
        (self.skill / "references").mkdir()
        (self.skill / "references" / "note.txt").write_text("Synthetic reference")
        (self.skill / "SKILL.md").write_text("---\nname: synthetic-skill\ndescription: Synthetic\n---\nSYNTHETIC_FULL_BODY")

    def run_session(self, mode="natural", loader="ok", events="none"):
        request = self.root / "request.json"
        request.write_text(json.dumps({"model": "openai-codex/synthetic", "expires": time.time() * 1000 + 900000,
                                       "auth": {"apiKey": "SYNTHETIC_ACCESS_DO_NOT_RETAIN"}}))
        summary = self.root / "summary.json"
        contract = {"mode": mode, "control": "relevant", "name": "synthetic-skill"}
        node = shutil.which("node")
        assert node is not None
        completed = subprocess.run([node, str(RUNTIME / "session.mjs"), str(request),
                                    str(self.instruction), "-" if mode == "baseline" else str(self.skill), str(summary), json.dumps(contract)],
                                   cwd=self.root, env={"HOME": str(self.home), "SKILL_EVAL_PI_SDK": str(self.sdk),
                                                      "FAKE_LOADER": loader, "FAKE_EVENTS": events},
                                   capture_output=True, timeout=10, check=False)
        self.assertFalse(request.exists())
        self.assertEqual((completed.stdout, completed.stderr), (b"", b""))
        raw = summary.read_text()
        for secret in ("DO-NOT-RETAIN", "SYNTHETIC_ACCESS", str(self.root)):
            self.assertNotIn(secret, raw)
        return completed.returncode, json.loads(raw)

    def test_adapter_installs_in_fresh_home_before_node_and_baseline_installs_nothing(self):
        auth = self.root / "auth.json"
        auth.write_text("Synthetic access only")
        for mode in ("baseline", "natural", "forced"):
            with self.subTest(mode=mode):
                contract = {"mode": mode, "control": "relevant", "name": "synthetic-skill"}
                completed = subprocess.run([sys.executable, str(Path(__file__).with_name("fake_pi_environment.py")),
                                            str(RUNTIME / "adapter.py"), str(self.root)],
                                           env={**os.environ, "SKILL_EVAL_PI_AUTH_FILE": str(auth), "SKILL_EVAL_DISCOVERY": json.dumps(contract)},
                                           capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                events = [json.loads(line) for line in completed.stdout.splitlines()]
                commands = [event["command"] for event in events if "command" in event]
                run = next(command for command in commands if "90s node" in command)
                self.assertIn("export HOME=", run)
                arguments = shlex.split(run.split("90s node ", 1)[1])
                self.assertEqual(json.loads(arguments[-1]), contract)
                home = str(Path(arguments[1]).parent / "home")
                self.assertIn(home, run)
                if mode == "baseline":
                    self.assertEqual(arguments[3], "-")
                    self.assertFalse(any("cp -a" in command for command in commands))
                else:
                    self.assertEqual(arguments[3], home + "/agent/skills/synthetic-skill")
                    install = next(command for command in commands if "cp -a" in command)
                    self.assertIn("/harbor/skills/selected-skill/.", install)
                    self.assertIn(arguments[3], install)
                self.assertTrue(commands[-1].startswith("rm -rf -- /tmp/skill-eval-pi-"))

    def test_natural_discovery_reloads_default_loader_without_body_injection(self):
        status, summary = self.run_session(events="read")
        self.assertEqual(status, 0)
        self.assertEqual(summary["discovery"], {"mode": "natural", "discovered_paths": ["/skill-eval-installed/skills/synthetic-skill/SKILL.md"],
                                               "listed_paths": ["/skill-eval-installed/skills/synthetic-skill/SKILL.md"], "forced_context": False})
        self.assertEqual(summary["skill_files_read"], ["/skill-eval-installed/skills/synthetic-skill/SKILL.md",
                                                       "/skill-eval-installed/skills/synthetic-skill/references/note.txt"])

    def test_missing_warning_disabled_wrong_identity_and_inherited_skills_never_prompt(self):
        for loader in ("missing", "warning", "disabled", "identity", "path", "extra", "listing"):
            with self.subTest(loader=loader):
                status, summary = self.run_session(loader=loader)
                self.assertEqual(status, 1)
                self.assertEqual(summary["failure_code"], "discovery_unavailable")
                self.assertEqual(summary["input_tokens"], 0)
                self.assertEqual(summary["tool_calls"], {})

    def test_baseline_and_forced_context_are_distinct_and_bash_only_is_not_a_read(self):
        for mode in ("baseline", "natural", "forced"):
            with self.subTest(mode=mode):
                status, summary = self.run_session(mode=mode)
                self.assertEqual(status, 0)
                self.assertEqual(summary["discovery"]["forced_context"], mode == "forced")
                self.assertEqual(summary["skill_files_read"], [])
                self.assertEqual(summary["tool_calls"], {"bash": 1})
                self.assertEqual(len(summary["discovery"]["discovered_paths"]), 0 if mode == "baseline" else 1)

    def test_observer_bounds_paths_and_tool_counts_without_retaining_events(self):
        for index in range(64):
            (self.skill / f"{index}.txt").write_text("Synthetic reference")
        status, summary = self.run_session(events="overflow")
        self.assertEqual(status, 0)
        self.assertEqual(len(summary["skill_files_read"]), 64)
        self.assertEqual(summary["tool_calls"], {"bash": 1, "read": 1000})
        self.assertTrue(all(len(path) <= 1000 for path in summary["skill_files_read"]))


if __name__ == "__main__":
    unittest.main()
