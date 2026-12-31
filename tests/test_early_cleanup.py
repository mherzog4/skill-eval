"""Early sandbox ownership with pinned Harbor API stubs; no live services."""

import asyncio
import importlib.util
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from skill_eval import harbor, pi_oauth, runner
from skill_eval.core import Invalid, Store
from skill_eval.harbor import execute as execute_experiment
from skill_eval.runner import run_process as run_fake_process


class EarlyCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.journal = self.root / "containers.jsonl"
        self.containers = {"f" * 64: {"com.docker.compose.project": "unrelated",
                                     "com.docker.compose.project.working_dir": str(self.root)}}
        self.removed = []
        self.inspected = []
        self.install_started = False
        self.start_timeout = False
        self.require_early = True
        owner = self

        # Signatures and Compose identity follow Harbor 0.18.0's extracted source.
        def sanitize(name):
            name = name.lower()
            if not re.match(r"^[a-z0-9]", name):
                name = "0" + name
            return re.sub(r"[^a-z0-9_-]", "-", name)

        class DockerEnvironment:
            def __init__(self, *, environment_dir, session_id, **kwargs):
                self.environment_dir = environment_dir
                self.session_id = session_id

            async def start(self, force_build):
                record = {"project": sanitize(self.session_id),
                          "directory": str(self.environment_dir.resolve().absolute())}
                if owner.require_early:
                    owner.assertIn(record, owner.records())
                    owner.assertEqual(owner.journal.stat().st_mode & 0o777, 0o600)
                container = ("a" if self.session_id.endswith("agent") else "b") * 64
                owner.containers[container] = {
                    "com.docker.compose.project": record["project"],
                    "com.docker.compose.project.working_dir": record["directory"],
                }
                if owner.start_timeout:
                    await asyncio.Future()

            async def exec(self, *, command):
                return types.SimpleNamespace(return_code=1, stdout="")

        class Pi:
            async def exec_as_root(self, environment, **kwargs):
                pass

            async def exec_as_agent(self, environment, **kwargs):
                owner.install_started = True
                await asyncio.Future()

        stubs = {
            "harbor.agents.installed.pi": types.SimpleNamespace(Pi=Pi),
            "harbor.agents.installed.node_install": types.SimpleNamespace(nvm_node_install_snippet=lambda version: "fake-node-install"),
            "harbor.environments.docker.docker": types.SimpleNamespace(
                DockerEnvironment=DockerEnvironment, _sanitize_docker_compose_project_name=sanitize),
        }
        self.enterContext(patch.dict(sys.modules, stubs))
        self.enterContext(patch.dict(os.environ, {"SKILL_EVAL_PI_AUTH_FILE": str(self.root / "request.json")}))
        spec = importlib.util.spec_from_file_location("_skill_eval_pi", pi_oauth.RUNTIME / "adapter.py")
        assert spec is not None and spec.loader is not None
        self.adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.adapter)
        self.enterContext(patch.dict(sys.modules, {"_skill_eval_pi": self.adapter}))
        self.base_environment = DockerEnvironment
        self.enterContext(patch.object(pi_oauth, "run_process", side_effect=self.docker))
        self.enterContext(patch("skill_eval.runner.run_process", side_effect=AssertionError("Unexpected process")))

    def records(self):
        return [json.loads(line) for line in self.journal.read_text().splitlines()] if self.journal.exists() else []

    def environment(self, role="agent"):
        # EnvironmentFactory.create_environment_from_config prefers import_path.
        cls = getattr(self.adapter, "ScopedDockerEnvironment", self.base_environment)
        return cls(environment_dir=self.root / role / ".." / role, session_id="Trial!__" + role)

    def handoff(self):
        handoff = object.__new__(pi_oauth.Handoff)
        handoff.root = self.root
        handoff._stopped = False
        handoff._cleaned_projects = 0
        return handoff

    def docker(self, argv, payload, timeout):
        self.assertEqual((argv[0], payload), ("docker", b""))
        if argv[1] == "ps":
            project = next(arg.split("=", 2)[2] for arg in argv if arg.startswith("label="))
            output = "\n".join(cid for cid, labels in self.containers.items()
                               if labels["com.docker.compose.project"] == project).encode()
        elif argv[1] == "inspect":
            self.inspected.append(argv[-1])
            output = json.dumps(self.containers[argv[-1]]).encode()
        else:
            self.assertEqual(argv[:5], ["docker", "rm", "--force", "--volumes", argv[4]])
            for cid in argv[4:]:
                self.assertIn(cid, self.inspected)
                self.removed.append(cid)
                del self.containers[cid]
            output = b""
        return {"error": None, "stdout": output, "stderr": b"", "duration_ms": 1}

    async def interrupted_setup(self, environment):
        await environment.start(force_build=False)
        await self.adapter.ScopedPi().install(environment)

    def test_timeout_before_install_finishes_removes_owned_containers(self):
        # Old behavior reaches installation with no journal, then reports no resources.
        self.require_early = False
        with self.assertRaises(TimeoutError):
            asyncio.run(asyncio.wait_for(self.interrupted_setup(self.environment()), timeout=0.01))
        self.assertTrue(self.install_started)
        self.assertTrue(self.journal.is_file(), "Timeout left a started container unrecorded")
        self.assertEqual(self.journal.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("auth", self.journal.read_text())
        handoff = self.handoff()
        handoff.stop_containers()
        self.assertEqual(self.removed, ["a" * 64])
        self.assertEqual(set(self.containers), {"f" * 64})
        self.assertEqual(handoff._cleaned_projects, 1)
        handoff.stop_containers()
        self.assertEqual(self.removed, ["a" * 64])

    def test_immediate_process_kill_during_install_still_allows_host_cleanup(self):
        owner = self

        class Process:
            pid = 12345
            returncode = None

            def __init__(self, *args, **kwargs):
                # Fake Harbor has started Docker, but Pi installation never finishes.
                with owner.assertRaises(TimeoutError):
                    asyncio.run(asyncio.wait_for(owner.interrupted_setup(owner.environment()), timeout=0.01))
                for name, writing in (("stdin", True), ("stdout", False), ("stderr", False)):
                    read_fd, write_fd = os.pipe()
                    active, unused = (write_fd, read_fd) if writing else (read_fd, write_fd)
                    owner.addCleanup(os.close, unused)
                    setattr(self, name, os.fdopen(active, "wb" if writing else "rb"))

            def poll(self):
                return None

            def wait(self):
                self.returncode = -signal.SIGKILL

        ticks = iter((0, 1, 1))
        with patch.object(runner.subprocess, "Popen", Process), patch.object(runner.os, "killpg") as kill, patch.object(
                runner, "time", types.SimpleNamespace(monotonic=lambda: next(ticks))):
            completed = run_fake_process(["fake-harbor"], b"", 1, graceful=False)
        self.assertEqual(completed["error"], "Command exceeded its timeout.")
        self.assertEqual(completed["duration_ms"], 1000)
        kill.assert_called_once_with(Process.pid, signal.SIGKILL)
        self.assertTrue(self.install_started)
        self.assertTrue(self.journal.is_file())
        self.handoff().stop_containers()
        self.assertEqual(self.removed, ["a" * 64])
        self.assertEqual(set(self.containers), {"f" * 64})

    def test_start_timeout_records_agent_and_separate_verifier(self):
        self.start_timeout = True
        for role in ("agent", "verifier"):
            with self.subTest(role=role), self.assertRaises(TimeoutError):
                asyncio.run(asyncio.wait_for(self.environment(role).start(force_build=True), timeout=0.01))
        self.assertFalse(self.install_started)
        self.assertEqual(len(self.records()), 2)
        self.handoff().stop_containers()
        self.assertEqual(set(self.removed), {"a" * 64, "b" * 64})
        self.assertEqual(set(self.containers), {"f" * 64})

    def test_repeated_start_keeps_one_private_record_and_both_label_checks(self):
        environment = self.environment()
        for _ in range(105):
            asyncio.run(environment.start(force_build=False))
            self.journal.chmod(0o644)
        asyncio.run(environment.start(force_build=False))
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(self.journal.stat().st_mode & 0o777, 0o600)
        for label in ("com.docker.compose.project", "com.docker.compose.project.working_dir"):
            original = self.containers["a" * 64][label]
            self.containers["a" * 64][label] = "unrelated"
            # Return a candidate even for a mismatched project, to test inspect.
            with patch.object(pi_oauth, "run_process", side_effect=lambda argv, *args:
                              {"error": None, "stdout": (b"a" * 64 if argv[1] == "ps" else
                               json.dumps(self.containers["a" * 64]).encode())}), self.assertRaisesRegex(Invalid, "ownership mismatch"):
                self.handoff().stop_containers()
            self.assertEqual(self.removed, [])
            self.containers["a" * 64][label] = original
        self.handoff().stop_containers()
        self.assertEqual(self.removed, ["a" * 64])

    def test_journal_failure_prevents_container_start(self):
        self.journal.mkdir()
        with self.assertRaises(OSError):
            asyncio.run(self.environment().start(force_build=False))
        self.assertEqual(set(self.containers), {"f" * 64})

    def test_scoped_command_uses_environment_import_and_preserves_deadline(self):
        suite = self.root / "suite"
        shutil.copytree(harbor.FIXTURE, suite)
        store = Store(self.root / "store")
        plan = harbor.prepare(store, suite, "early-cleanup", [f"candidate={suite / 'skills' / 'demo-helper'}"],
                              "pi", "openai-codex/fake", pi_oauth=True)
        handoff = self.handoff()
        handoff.env = dict(os.environ)
        handoff.jobs = self.root / "jobs"
        calls = []

        def process(argv, payload, timeout, *, env, graceful):
            self.assertIn("--env=_skill_eval_pi:ScopedDockerEnvironment", argv)
            self.assertNotIn("--env=docker", argv)
            self.assertFalse(graceful)
            self.assertEqual(timeout, 2)
            calls.append(argv)
            with self.assertRaises(TimeoutError):
                asyncio.run(asyncio.wait_for(self.interrupted_setup(self.environment()), timeout=0.01))
            return {"error": "Command exceeded its timeout.", "stdout": b"", "stderr": b"", "duration_ms": 2000}

        from contextlib import contextmanager

        @contextmanager
        def scoped(model, *, timeout):
            self.assertEqual(timeout, 2)
            try:
                yield handoff
            finally:
                handoff.stop_containers()

        with patch.object(pi_oauth, "scoped_pi", scoped), patch.object(harbor, "run_process", side_effect=process):
            runs = execute_experiment(store, plan, deadline=12, clock=lambda: 10)
        self.assertEqual(len(calls), 1)
        self.assertTrue(all(run["records"][0]["result"]["status"] == "error" for run in runs))
        self.assertEqual(self.removed, ["a" * 64])
        self.assertEqual(set(self.containers), {"f" * 64})


if __name__ == "__main__":
    unittest.main()
