"""Scoped Pi OAuth checks with synthetic data; no real auth, SDK, or Harbor runs."""

import copy
import io
import json
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from skill_eval import cli, harbor, pi_oauth
from skill_eval.core import Invalid, Store, fingerprint, read_json

MODEL = "openai-codex/synthetic-model"
TOKEN = "synthetic-access-token-0123456789"  # noqa: S105 - Public synthetic test value, not a credential.
HEADER = "synthetic-header-secret-0123456789"
SUMMARY = {
    "ok": True, "input_tokens": 1, "output_tokens": 1, "cache_tokens": 0,
    "cost_usd": 0, "skill_files_read": [], "tool_calls": {},
    "stop_reason": "stop", "thinking": "low",
}


class PiOAuthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.exported = []
        self.real_sdk_path = pi_oauth.sdk_path
        self.sdk = self.enterContext(patch.object(
            pi_oauth, "sdk_path", return_value=self.root / "fake-sdk.mjs"
        ))
        self.export = self.enterContext(patch.object(
            pi_oauth, "run_process", side_effect=AssertionError("Unexpected auth export")
        ))
        self.process = self.enterContext(patch.object(
            harbor, "run_process", side_effect=AssertionError("Unexpected Harbor execution")
        ))
        self.runner = self.enterContext(patch(
            "skill_eval.runner.run_process", side_effect=AssertionError("Unexpected execution")
        ))

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")

    def fake_export(self, argv, payload, timeout):
        self.assertEqual(argv[:4], ["node", str(pi_oauth.RUNTIME / "export-auth.mjs"),
                                    str(self.root / "fake-sdk.mjs"), MODEL])
        self.assertEqual((payload, timeout), (b"", 45))
        request = Path(argv[-1])
        self.exported.append(request.parent)
        self.write_json(request, {
            "model": MODEL, "expires": int(time.time() * 1000) + 900_000,
            "auth": {"apiKey": TOKEN, "headers": {"X-Synthetic": HEADER}},
        })
        request.chmod(0o600)
        return {"error": None, "duration_ms": 1, "stdout": b"", "stderr": b""}

    def enable_export(self):
        self.export.side_effect = self.fake_export

    def prepare(self, name="synthetic-study", **options):
        suite = self.root / "suite"
        if not suite.exists():
            shutil.copytree(harbor.FIXTURE, suite)
        self.store = Store(self.root / "store")
        defaults = {"variants": [f"candidate={suite / 'skills' / 'demo-helper'}"],
                    "agent": "pi", "model": MODEL, "pi_oauth": True}
        defaults.update(options)
        return harbor.prepare(self.store, suite, name, **defaults)

    def experiment(self, plan):
        return self.store.root / "experiments" / plan["experiment_id"]

    def trial(self, plan, condition, jobs):
        case = plan["dataset"]["cases"][0]
        trial = jobs / condition["name"] / (case["id"] + "__synthetic")
        skill = self.experiment(plan) / "skills" / condition["name"] / str(condition["skill_dir"])
        native = {
            "task_name": case["id"], "trial_name": trial.name,
            "started_at": "2025-01-01T00:00:00+00:00",
            "finished_at": "2025-01-01T00:00:01+00:00", "exception_info": None,
            "config": {
                "task": {"path": str(self.experiment(plan) / "tasks" / case["id"])},
                "agent": {"name": pi_oauth.AGENT_IMPORT, "model_name": plan["model"],
                          "skills": [] if condition["skill"] is None else [str(skill)]},
            },
            "agent_result": {"metadata": {"pi": copy.deepcopy(SUMMARY)}},
            "verifier_result": {"rewards": {"reward": 1}},
        }
        self.write_json(trial / "result.json", native)
        artifact = trial / "artifacts" / plan["artifacts"][case["id"]]
        artifact.parent.mkdir(parents=True)
        artifact.write_text("Synthetic answer.\n", encoding="utf-8")
        return trial, native

    def test_sdk_path_finds_flat_and_bundle_cli_layouts(self):
        for layout in ("cli.js", "dist/bundle/cli.mjs"):
            with self.subTest(layout=layout):
                package = self.root / layout.replace("/", "-") / "package"
                self.write_json(package / "package.json", {
                    "name": pi_oauth.PI_PACKAGE, "version": "1.7.0",
                })
                sdk = package / "dist" / "index.js"
                sdk.parent.mkdir(exist_ok=True)
                sdk.write_text("// Synthetic SDK, never imported.\n", encoding="utf-8")
                executable = package / layout
                executable.parent.mkdir(parents=True, exist_ok=True)
                executable.touch()
                with patch.object(pi_oauth.shutil, "which", return_value=str(executable)):
                    self.assertEqual(self.real_sdk_path(), sdk.resolve())
                    self.write_json(package / "package.json", {
                        "name": pi_oauth.PI_PACKAGE, "version": "0.0.0",
                    })
                    with self.assertRaises(Invalid):
                        self.real_sdk_path()
        with patch.object(pi_oauth.shutil, "which", return_value=None), self.assertRaises(Invalid):
            self.real_sdk_path()
        self.export.assert_not_called()

    def test_scoped_cleanup_and_private_modes_on_success_and_failure(self):
        self.enable_export()
        for fails in (False, True):
            with self.subTest(fails=fails):
                root = None
                secrets = None
                try:
                    with pi_oauth.scoped_pi(MODEL) as handoff:
                        root = handoff.root
                        secrets = handoff._secrets
                        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
                        self.assertEqual(handoff.auth_file.stat().st_mode & 0o777, 0o600)
                        self.assertEqual(read_json(handoff.auth_file)["auth"]["apiKey"], TOKEN)
                        self.assertEqual(handoff.env["SKILL_EVAL_PI_AUTH_FILE"], str(handoff.auth_file))
                        self.assertEqual(handoff.env["PYTHONPATH"], str(root))
                        self.assertTrue((root / "_skill_eval_pi.py").is_file())
                        self.assertTrue((root / "session.mjs").is_file())
                        if fails:
                            raise RuntimeError("Synthetic body failure")
                except RuntimeError as exc:
                    self.assertTrue(fails)
                    self.assertEqual(str(exc), "Synthetic body failure")
                assert root is not None
                self.assertFalse(root.exists())
                self.assertEqual(secrets, [])
        self.assertEqual(self.export.call_count, 2)

    def test_failed_export_and_invalid_permissions_clean_temporary_files(self):
        for failure in ("exception", "mode", "process-error"):
            with self.subTest(failure=failure):
                def export(argv, payload, timeout, failure=failure):
                    completed = self.fake_export(argv, payload, timeout)
                    if failure == "exception":
                        raise RuntimeError("Synthetic export failure")
                    if failure == "mode":
                        Path(argv[-1]).chmod(0o644)
                    if failure == "process-error":
                        completed["error"] = "Synthetic failure"
                    return completed

                self.export.side_effect = export
                with self.assertRaises(RuntimeError if failure == "exception" else Invalid), pi_oauth.scoped_pi(MODEL):
                    self.fail("Invalid export must not yield a handoff")
                self.assertFalse(self.exported[-1].exists())

    def test_publish_allowlist_drops_raw_logs_and_redacts_credentials(self):
        self.enable_export()
        allowed = ["trial/artifacts/answer.txt", "trial/artifacts/nested/output.txt"]
        dropped = ["result.json", "config.json", "lock.json", "trial/result.json",
                   "trial/agent/pi-summary.json", "trial/agent/exit-code.txt",
                   "trial/verifier/reward.json", "trial/verifier/checks.json",
                   "raw.log", "trial/agent/stdout.txt", "trial/agent/stderr.txt",
                   "trial/agent/trajectory.json", "trial/setup/stdout.txt",
                   "trial/verifier/stdout.txt", "trial/unlisted.json"]
        with pi_oauth.scoped_pi(MODEL) as handoff:
            source = handoff.jobs / "candidate"
            for name in allowed + dropped:
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(f"Synthetic {TOKEN} {HEADER}", encoding="utf-8")
            destination = self.root / "published"
            problem = handoff.publish("candidate", destination)
            assert problem is not None
            self.assertIn("No further conditions ran", problem)
            self.assertNotIn(TOKEN, problem)
            self.assertNotIn(HEADER, problem)
            self.assertEqual({p.relative_to(destination).as_posix()
                              for p in destination.rglob("*") if p.is_file()}, set(allowed))
            for name in allowed:
                self.assertEqual((destination / name).read_text(), "Synthetic [REDACTED] [REDACTED]")
                self.assertEqual((destination / name).stat().st_mode & 0o777, 0o600)
            for directory in [destination, *(p for p in destination.rglob("*") if p.is_dir())]:
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            before = (destination / allowed[0]).read_bytes()
            with self.assertRaises(Invalid):
                handoff.publish("candidate", destination)
            self.assertEqual((destination / allowed[0]).read_bytes(), before)

    def test_publish_does_not_retain_native_provider_errors_or_private_fields(self):
        self.enable_export()
        plan = self.prepare("safe-native")
        with pi_oauth.scoped_pi(MODEL) as handoff:
            trial, native = self.trial(plan, plan["conditions"][0], handoff.jobs)
            native["exception_info"] = {"exception_type": "AgentTimeoutError",
                                        "exception_message": "synthetic-provider-error",
                                        "exception_traceback": "synthetic-private-source"}
            native["hidden_reasoning"] = "synthetic-hidden-reasoning"
            native["config"]["agent"]["env"] = {"Authorization": "synthetic-auth-header"}
            self.write_json(trial / "result.json", native)
            destination = self.root / "safe-native-output"
            self.assertIsNone(handoff.publish("baseline", destination))
            retained = read_json(destination / trial.name / "result.json")
            self.assertEqual(retained["exception_info"], {"exception_type": "AgentTimeoutError"})
            raw = json.dumps(retained)
            for secret in ("synthetic-provider-error", "synthetic-private-source", "synthetic-hidden-reasoning", "synthetic-auth-header"):
                self.assertNotIn(secret, raw)

    def test_publish_rejects_symlinks_and_credential_paths(self):
        self.enable_export()
        outside = self.root / "outside.txt"
        outside.write_text("Synthetic outside data", encoding="utf-8")
        with pi_oauth.scoped_pi(MODEL) as handoff:
            for index, kind in enumerate(("file-link", "dir-link", "credential-path")):
                with self.subTest(kind=kind):
                    source = handoff.jobs / kind / "trial" / "artifacts"
                    source.mkdir(parents=True)
                    if kind == "file-link":
                        (source / "linked.txt").symlink_to(outside)
                    elif kind == "dir-link":
                        (source / "linked").symlink_to(self.root, target_is_directory=True)
                    else:
                        (source / (TOKEN + ".txt")).write_text("Synthetic", encoding="utf-8")
                    destination = self.root / f"rejected-{index}"
                    problem = handoff.publish(kind, destination)
                    assert problem is not None
                    self.assertIn("rejected", problem)
                    self.assertNotIn(TOKEN, problem)
                    self.assertEqual(list(destination.rglob("*")), [])
            (handoff.jobs / "linked-job").symlink_to(self.root, target_is_directory=True)
            with self.assertRaises(Invalid):
                handoff.publish("linked-job", self.root / "linked-output")
            dangling = self.root / "dangling-destination"
            dangling.symlink_to(self.root / "absent")
            with self.assertRaises(Invalid):
                handoff.publish("file-link", dangling)
            self.assertIsNone(handoff.publish("absent", self.root / "unused"))
            self.assertFalse((self.root / "unused").exists())
        self.assertEqual(outside.read_text(), "Synthetic outside data")

    def test_cleanup_removes_only_confirmed_owned_containers(self):
        self.enable_export()
        container = "a" * 64
        directory = str(self.root / "environment")
        removed = []
        calls = []

        def docker(argv, _payload, _timeout):
            calls.append(argv)
            self.assertEqual(argv[0], "docker")
            if argv[1] == "ps":
                self.assertIn("label=com.docker.compose.project=synthetic-owned", argv)
                output = b"" if removed else (container + "\n").encode()
            elif argv[1] == "inspect":
                output = json.dumps({"com.docker.compose.project": "synthetic-owned",
                                     "com.docker.compose.project.working_dir": directory}).encode()
            else:
                self.assertEqual(argv, ["docker", "rm", "--force", "--volumes", container])
                removed.append(container)
                output = b""
            return {"stdout": output, "stderr": b"", "error": None, "duration_ms": 1}

        with pi_oauth.scoped_pi(MODEL) as handoff:
            (handoff.root / "containers.jsonl").write_text(json.dumps({"project": "synthetic-owned", "directory": directory}) + "\n")
            self.export.side_effect = docker
            handoff.stop_containers()
            self.assertEqual(removed, [container])
            count = len(calls)
            handoff.stop_containers()
            self.assertEqual(len(calls), count)
        self.assertFalse(handoff.root.exists())

    def test_cancellation_reports_only_recorded_owned_cleanup_and_termination_limits(self):
        for recorded in (False, True):
            with self.subTest(recorded=recorded):
                self.enable_export()
                stderr = io.StringIO()
                with redirect_stderr(stderr), self.assertRaises(KeyboardInterrupt), pi_oauth.scoped_pi(MODEL) as handoff:
                    if recorded:
                        (handoff.root / "containers.jsonl").write_text(json.dumps({
                            "project": "synthetic-owned", "directory": str(self.root)}) + "\n")
                        self.export.side_effect = lambda *_args: {"error": None, "stdout": b"", "stderr": b"", "duration_ms": 1}
                    raise KeyboardInterrupt
                message = stderr.getvalue()
                self.assertIn("recorded owned", message)
                self.assertIn("SIGKILL", message)
                self.assertIn("power loss", message)
                if recorded:
                    self.assertIn("confirmed for 1", message)
                else:
                    self.assertIn("No cleanup is confirmed", message)
                self.assertFalse(handoff.root.exists())

    def test_cleanup_refuses_mismatched_ownership_and_still_removes_host_auth(self):
        self.enable_export()
        container = "b" * 64
        calls = []

        def docker(argv, _payload, _timeout):
            calls.append(argv)
            output = ((container + "\n").encode() if argv[1] == "ps" else
                      json.dumps({"com.docker.compose.project": "another-project"}).encode())
            return {"stdout": output, "stderr": b"", "error": None, "duration_ms": 1}

        with self.assertRaises(Invalid), pi_oauth.scoped_pi(MODEL) as handoff:
            (handoff.root / "containers.jsonl").write_text(json.dumps({"project": "synthetic-owned", "directory": str(self.root)}) + "\n")
            self.export.side_effect = docker
        self.assertFalse(self.exported[-1].exists())
        self.assertTrue(calls)
        self.assertFalse(any(argv[1] == "rm" for argv in calls))

    def test_sigterm_runs_cleanup_and_restores_previous_handler(self):
        self.enable_export()
        previous = signal.getsignal(signal.SIGTERM)
        with self.assertRaises(SystemExit) as caught, pi_oauth.scoped_pi(MODEL):
            self.assertIs(signal.getsignal(signal.SIGTERM), pi_oauth.terminate)
            pi_oauth.terminate(signal.SIGTERM, None)
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertFalse(self.exported[-1].exists())
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_harbor_plan_never_resolves_auth_or_executes(self):
        self.prepare("fixture")
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(pi_oauth, "scoped_pi", side_effect=AssertionError("Unexpected auth")) as scoped:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = cli.main([
                    "--store", str(self.store.root), "harbor", "plan", str(self.root / "suite"),
                    "--name", "plan-only", "--variant",
                    f"candidate={self.root / 'suite' / 'skills' / 'demo-helper'}",
                    "--agent", "pi", "--model", MODEL, "--pi-oauth",
                ])
            self.assertEqual(status, 0, stderr.getvalue())
            plan = harbor.load_plan(self.store, "plan-only")
            self.assertTrue(plan["pi_oauth"])
            report = json.loads(stdout.getvalue())
            self.assertEqual(report["trials"], 2)
            self.assertEqual(report["commands"], [harbor.command(self.store, plan, c) for c in plan["conditions"]])
            for argv in report["commands"]:
                self.assertIn("--agent=" + pi_oauth.AGENT_IMPORT, argv)
                self.assertIn("--model=" + MODEL, argv)
            scoped.assert_not_called()
        for index, options in enumerate((
            {"agent": "oracle"}, {"model": "other/synthetic"}, {"model": None},
            {"model": "openai-codex/"}, {"concurrency": 2},
        )):
            with self.subTest(options=options), self.assertRaises(Invalid):
                self.prepare(f"invalid-{index}", **options)
        for field, value in (("agent", "oracle"), ("model", "other/synthetic"), ("concurrency", 2)):
            changed = copy.deepcopy(plan)
            changed[field] = value
            self.write_json(self.experiment(plan) / "experiment.json", changed)
            with self.subTest(field=field), self.assertRaises(Invalid):
                harbor.load_plan(self.store, "plan-only")
        self.export.assert_not_called()
        self.sdk.assert_not_called()
        self.process.assert_not_called()
        self.runner.assert_not_called()

    def test_readiness_requires_consent_for_docker_and_auth_and_runs_no_task(self):
        plan = self.prepare("pi-readiness")

        def invoke(*extra):
            stdout, stderr = io.StringIO(), io.StringIO()
            with redirect_stdout(stdout), redirect_stderr(stderr):
                status = cli.main(["--store", str(self.store.root), "harbor", "readiness", plan["experiment_id"], *extra])
            return status, json.loads(stdout.getvalue())

        status, report = invoke()
        self.assertEqual(status, 0)
        self.assertEqual([check["status"] for check in report["checks"]], ["unknown", "unknown"])
        self.export.assert_not_called()
        self.sdk.assert_not_called()
        self.process.assert_not_called()
        self.enable_export()
        self.process.side_effect = None
        self.process.return_value = {"error": "synthetic-docker-secret", "stdout": TOKEN.encode(), "stderr": HEADER.encode(), "duration_ms": 1}
        status, report = invoke("--approve-readiness")
        self.assertEqual(status, 1)
        self.assertEqual([check["status"] for check in report["checks"]], ["error", "pass"])
        self.assertEqual(report["checks"][0]["diagnostic"]["phase"], "environment_setup")
        self.process.assert_called_once_with(["docker", "info", "--format", "{{.ServerVersion}}"], b"", 15)
        self.export.assert_called_once()
        self.assertNotIn("synthetic-docker-secret", json.dumps(report))
        self.assertFalse(any(self.store.runs.rglob("run.json")))
        self.assertTrue(all(not root.exists() for root in self.exported))

    def test_expired_handoff_never_starts_a_condition_or_extends_access(self):
        plan = self.prepare("expired-handoff")

        def export(argv, payload, timeout):
            completed = self.fake_export(argv, payload, timeout)
            request = read_json(Path(argv[-1]))
            request["expires"] = 1
            self.write_json(Path(argv[-1]), request)
            return completed

        self.export.side_effect = export
        runs = harbor.execute(self.store, plan)
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            cli.main(["--store", str(self.store.root), "report", runs[0]["run_id"]])
        diagnostic = json.loads(stdout.getvalue())["diagnostics"][0]["diagnostic"]
        self.assertEqual(diagnostic["category"], "access_expired")
        self.assertIn("fresh approved attempt", diagnostic["next_step"])
        self.export.assert_called_once()
        self.process.assert_not_called()
        self.assertTrue(all(not root.exists() for root in self.exported))

    def test_cli_records_failed_access_after_a_completed_condition_without_raw_errors(self):
        self.enable_export()
        plan = self.prepare("access-failure")
        original_export = self.fake_export
        exports = []

        def export(argv, payload, timeout):
            exports.append(argv)
            if len(exports) == 2:
                return {"error": "synthetic-provider-secret", "stdout": TOKEN.encode(), "stderr": HEADER.encode(), "duration_ms": 1}
            return original_export(argv, payload, timeout)

        def process(argv, payload, timeout, *, env, graceful):
            condition = plan["conditions"][0]
            self.trial(plan, condition, Path(argv[argv.index("--jobs-dir") + 1]))
            return {"error": None, "stdout": b"", "stderr": b"", "duration_ms": 1}

        self.export.side_effect = export
        self.process.side_effect = process
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            runs = harbor.execute(self.store, plan)
            status = cli.main(["--store", str(self.store.root), "report", runs[1]["run_id"]])
        self.assertEqual(status, 0, stderr.getvalue())
        report = json.loads(stdout.getvalue())
        self.assertEqual(report["diagnostics"][0]["diagnostic"]["category"], "access_unavailable")
        self.assertEqual([run["records"][0]["evaluation"]["status"] for run in runs], ["pass", "error"])
        self.process.assert_called_once()
        self.assertTrue(all(not root.exists() for root in self.exported))
        for path in self.store.root.rglob("*.json"):
            self.assertNotIn("synthetic-provider-secret", path.read_text())
            self.assertNotIn(TOKEN, path.read_text())
            self.assertNotIn(HEADER, path.read_text())

    def test_synthetic_execute_and_import_metadata_round_trip(self):
        self.enable_export()
        for method in ("execute", "import"):
            with self.subTest(method=method):
                plan = self.prepare("round-trip-" + method)
                root = self.experiment(plan)

                def process(argv, payload, timeout, *, env, graceful, plan=plan):
                    self.assertIs(graceful, True)
                    self.assertEqual((payload, timeout), (b"", plan["job_timeout"]))
                    condition = next(c for c in plan["conditions"] if "--job-name=" + c["name"] in argv)
                    jobs = Path(argv[argv.index("--jobs-dir") + 1])
                    self.assertEqual(argv, harbor.command(self.store, plan, condition, jobs_dir=jobs))
                    auth = Path(env["SKILL_EVAL_PI_AUTH_FILE"])
                    self.assertEqual(jobs.parent, auth.parent)
                    self.assertEqual(read_json(auth)["model"], MODEL)
                    trial, _ = self.trial(plan, condition, jobs)
                    (trial / "agent").mkdir()
                    (trial / "agent" / "stdout.txt").write_text(TOKEN, encoding="utf-8")
                    return {"error": None, "duration_ms": 1,
                            "stdout": TOKEN.encode(), "stderr": HEADER.encode()}

                self.process.reset_mock()
                if method == "execute":
                    self.process.side_effect = process
                    runs = harbor.execute(self.store, plan)
                    self.assertEqual(self.process.call_count, 2)
                    self.assertEqual(self.export.call_count, 2)
                    self.assertTrue(all(not path.exists() for path in self.exported))
                else:
                    for condition in plan["conditions"]:
                        self.trial(plan, condition, root / "jobs")
                    with patch.object(pi_oauth, "scoped_pi", side_effect=AssertionError("Import auth")):
                        runs = harbor.import_experiment(self.store, plan["experiment_id"])
                    self.process.assert_not_called()
                    self.assertEqual(self.export.call_count, 2)
                for condition, run in zip(plan["conditions"], runs, strict=True):
                    self.assertEqual(self.store.load(run["run_id"]), run)
                    self.assertEqual(run["skill"], condition["skill"])
                    self.assertEqual(run["runner"]["pi_sdk"], {
                        "version": "1.7.0", "thinking": "low", "auth": "scoped-oauth", "timeout_seconds": 90,
                    })
                    record = run["records"][0]
                    self.assertEqual(record["evaluation"]["status"], "pass")
                    self.assertEqual(record["result"]["output"], "Synthetic answer.\n")
                    metadata = record["result"]["metadata"]["harbor"]
                    self.assertEqual(metadata["pi_sdk"], SUMMARY)
                    native = read_json(root / "jobs" / condition["name"] / metadata["trial_name"] / "result.json")
                    self.assertEqual(native["agent_result"]["metadata"]["pi"], SUMMARY)
                    self.assertEqual(metadata["trial_result_sha256"], fingerprint(native))
                for path in root.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(TOKEN.encode(), path.read_bytes())
                        self.assertNotIn(HEADER.encode(), path.read_bytes())
                self.assertFalse(any(p.name == "stdout.txt" for p in root.rglob("*")))
        self.runner.assert_not_called()

    def test_sanitizing_invalid_native_metadata_cannot_create_a_pass(self):
        self.enable_export()
        plan = self.prepare("invalid-native")

        def process(argv, payload, timeout, *, env, graceful):
            condition = next(c for c in plan["conditions"] if "--job-name=" + c["name"] in argv)
            trial, native = self.trial(plan, condition, Path(argv[argv.index("--jobs-dir") + 1]))
            native["agent_info"] = []
            self.write_json(trial / "result.json", native)
            return {"error": None, "stdout": b"", "stderr": b"", "duration_ms": 1}

        self.process.side_effect = process
        runs = harbor.execute(self.store, plan)
        self.assertEqual([run["records"][0]["evaluation"]["status"] for run in runs], ["error", "error"])

    def test_import_rejects_unfinished_private_or_invalid_sdk_metadata(self):
        self.assertEqual(harbor.pi_summary({"agent_result": {"metadata": {"pi": copy.deepcopy(SUMMARY)}}}), SUMMARY)
        for key, value in (("ok", False), ("stop_reason", "error"), ("thinking", "high"),
                           ("input_tokens", True), ("output_tokens", -1), ("cost_usd", float("nan")),
                           ("tool_calls", {"unknown": 1}), ("skill_files_read", ["/harbor/skills/../private"]),
                           ("message_body", "Synthetic body that must not be imported")):
            changed = {**copy.deepcopy(SUMMARY), key: value}
            with self.subTest(key=key), self.assertRaises(Invalid):
                harbor.pi_summary({"agent_result": {"metadata": {"pi": changed}}})

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_expired_session_records_safe_code_without_sdk_or_provider_calls(self):
        sdk = self.root / "fake-sdk.mjs"
        sdk.write_text('throw new Error("synthetic-provider-secret");\n', encoding="utf-8")
        request = self.root / "request.json"
        self.write_json(request, {"model": MODEL, "expires": 1, "auth": {"apiKey": TOKEN}})
        summary = self.root / "summary.json"
        completed = subprocess.run(
            [str(shutil.which("node")), str(pi_oauth.RUNTIME / "session.mjs"),
             str(request), str(self.root / "unused.txt"), "-", str(summary)],
            cwd=self.root, env={"SKILL_EVAL_PI_SDK": str(sdk)}, capture_output=True, timeout=10, check=False)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(read_json(summary)["failure_code"], "access_expired")
        self.assertFalse(request.exists())
        self.assertEqual((completed.stdout, completed.stderr), (b"", b""))
        self.assertNotIn(TOKEN, summary.read_text())
        self.assertNotIn("synthetic-provider-secret", summary.read_text())
        self.export.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_session_uses_only_fake_sdk_and_writes_bounded_summary(self):
        node = shutil.which("node")
        assert node is not None
        sdk = self.root / "fake-sdk.mjs"
        sdk.write_text(r'''
import assert from "node:assert/strict";
import { existsSync } from "node:fs";
assert.equal(existsSync(process.argv[2]), false, "Auth must be removed before SDK import");
const token = "synthetic-access-token-0123456789";
const text = "synthetic-model-message-DO-NOT-RETAIN";
export const ModelRuntime = {
  async create(options) {
    assert.equal(options.modelsPath, null);
    assert.equal(options.allowModelNetwork, false);
    const store = options.credentials;
    const expected = { type: "oauth", access: token, refresh: "", expires: Number(process.env.FAKE_EXPIRES) };
    assert.deepEqual(await store.list(), [{ providerId: "openai-codex", type: "oauth" }]);
    assert.deepEqual(await store.read("openai-codex"), expected);
    assert.equal(await store.read("other"), undefined);
    assert.equal(await store.modify("other", () => assert.fail("Wrong provider")), undefined);
    let called = false;
    assert.deepEqual(await store.modify("openai-codex", async value => {
      called = true;
      assert.deepEqual(value, expected);
    }), expected);
    assert.equal(called, true);
    await assert.rejects(store.delete("openai-codex"), /Read-only/);
    return {
      getModel(provider, name) {
        assert.equal(provider, "openai-codex");
        assert.equal(name, "synthetic-model");
        return { id: name };
      }
    };
  }
};
export const SettingsManager = { inMemory: value => value };
export const SessionManager = { inMemory: cwd => ({ cwd }) };
export const createExtensionRuntime = () => ({});
export const loadSkillsFromDir = () => ({skills: [], diagnostics: [{type: "warning", message: "Synthetic missing skill"}]});
export async function createAgentSession(options) {
  assert.equal(options.thinkingLevel, "low");
  assert.deepEqual(options.resourceLoader.getSkills(), { skills: [], diagnostics: [] });
  let listener;
  return { session: {
    messages: [{ role: "assistant", stopReason: "stop", content: text, token }],
    subscribe(fn) { listener = fn; },
    async prompt(instruction) {
      assert.equal(instruction, "Synthetic instruction");
      listener({ type: "message_end", message: {
        role: "assistant", content: text, apiKey: token,
        usage: { input: 1, output: 1, cacheRead: 0, cacheWrite: 0, cost: { total: 0 } }
      } });
      if (process.env.FAKE_FAIL === "yes") throw new Error(text + token);
    },
    dispose() {}
  } };
}
''', encoding="utf-8")
        instruction = self.root / "instruction.txt"
        instruction.write_text("Synthetic instruction", encoding="utf-8")
        for fails, skills in ((False, "-"), (True, "-"), (False, "/harbor/skills")):
            with self.subTest(fails=fails, skills=skills):
                request = self.root / "request.json"
                expires = int(time.time() * 1000) + 900_000
                self.write_json(request, {"model": MODEL, "expires": expires, "auth": {"apiKey": TOKEN}})
                request.chmod(0o600)
                summary = self.root / "summary.json"
                completed = subprocess.run(
                    [node, str(pi_oauth.RUNTIME / "session.mjs"),
                     str(request), str(instruction), skills, str(summary)],
                    cwd=self.root, env={"SKILL_EVAL_PI_SDK": str(sdk), "FAKE_EXPIRES": str(expires),
                                        "FAKE_FAIL": "yes" if fails else "no"},
                    capture_output=True, timeout=10, check=False,
                )
                failed = fails or skills != "-"
                self.assertEqual(completed.returncode, 1 if failed else 0, completed.stderr)
                self.assertFalse(request.exists())
                expected = {**SUMMARY, "ok": not failed, "stop_reason": "error" if failed else "stop"}
                if skills != "-":
                    expected.update(input_tokens=0, output_tokens=0)
                self.assertEqual(read_json(summary), expected)
                self.assertEqual((completed.stdout, completed.stderr), (b"", b""))
                for secret in (TOKEN, "synthetic-model-message-DO-NOT-RETAIN"):
                    self.assertNotIn(secret, summary.read_text())
        self.export.assert_not_called()
        self.sdk.assert_not_called()
        self.process.assert_not_called()
        self.runner.assert_not_called()


if __name__ == "__main__":
    unittest.main()
