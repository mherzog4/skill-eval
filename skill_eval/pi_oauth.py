"""Explicit single-provider access handoff. No credentials enter run configuration."""

import math
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .core import MAX_FILE, Invalid, artifact_json, parse_json, read_json, require
from .diagnostics import DiagnosticError, safe_native
from .runner import run_process

RUNTIME = Path(__file__).parent / "pi_runtime"
PI_PACKAGE = "@earendil-works/pi-coding-agent"
PI_VERSION = "1.7.0"
AGENT_IMPORT = "_skill_eval_pi:ScopedPi"
ENVIRONMENT_IMPORT = "_skill_eval_pi:ScopedDockerEnvironment"


def sdk_path():
    executable = shutil.which("pi")
    if executable is None:
        raise Invalid("Install Pi 1.7.0 before using --pi-oauth.")
    for package in list(Path(executable).resolve().parents)[:5]:
        manifest = package / "package.json"
        if not manifest.is_file():
            continue
        info = read_json(manifest)
        if info.get("name") != PI_PACKAGE:
            continue
        require(info.get("version") == PI_VERSION, "Scoped OAuth requires the installed Pi SDK version 1.7.0.")
        sdk = package / "dist" / "index.js"
        require(sdk.is_file(), "The installed Pi SDK entry point is missing.")
        return sdk
    raise Invalid("Scoped OAuth requires the installed Pi SDK version 1.7.0.")


class Handoff:
    def __init__(self, root, model, timeout=45):
        self.root = root
        self.auth_file = root / "request.json"
        self.jobs = root / "jobs"
        self._stopped = False
        self._cleaned_projects = 0
        completed = run_process(["node", str(RUNTIME / "export-auth.mjs"), str(sdk_path()), model, str(self.auth_file)], b"", timeout)
        require(completed["error"] is None and self.auth_file.is_file(),
                "Pi could not prepare this condition. No task started for it. Check the Pi login and model, then retry.")
        require(self.auth_file.stat().st_mode & 0o777 == 0o600, "The temporary credential file must have mode 0600.")
        request = read_json(self.auth_file)
        require(request.get("model") == model and isinstance(request.get("auth"), dict), "Invalid scoped Pi authentication result.")
        expires = request.get("expires")
        if type(expires) not in (int, float) or not math.isfinite(expires) or expires < time.time() * 1000 + 5 * 60 * 1000:
            raise DiagnosticError("access_expired")
        auth = request["auth"]
        require(isinstance(auth.get("apiKey"), str) and len(auth["apiKey"]) >= 16, "Pi did not return a usable access token.")
        headers = auth.get("headers", {})
        require(isinstance(headers, dict) and all(isinstance(v, str) for v in headers.values()), "Invalid scoped Pi authentication headers.")
        self._secrets = [auth["apiKey"].encode(), *(value.encode() for value in headers.values() if len(value) >= 16)]
        shutil.copyfile(RUNTIME / "adapter.py", root / "_skill_eval_pi.py")
        shutil.copyfile(RUNTIME / "session.mjs", root / "session.mjs")
        self.env = {**os.environ, "PYTHONPATH": str(root), "SKILL_EVAL_PI_AUTH_FILE": str(self.auth_file)}

    def stop_containers(self):
        if self._stopped:
            return
        journal = self.root / "containers.jsonl"
        if not journal.exists():
            self._stopped = True
            return
        require(journal.is_file() and not journal.is_symlink(), "Invalid sandbox ownership journal.")
        with journal.open("rb") as stream:
            raw = stream.read(65537)
        require(len(raw) <= 65536, "Sandbox ownership journal exceeds its limit.")
        records = [parse_json(line) for line in raw.splitlines() if line]
        require(len(records) <= 100, "Too many owned sandboxes.")
        for record in records:
            require(isinstance(record, dict) and set(record) == {"project", "directory"}
                    and isinstance(record["project"], str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,199}", record["project"])
                    and isinstance(record["directory"], str) and Path(record["directory"]).is_absolute(), "Invalid sandbox ownership record.")
            project = record["project"]
            query = ["docker", "ps", "--all", "--no-trunc", "--filter", "label=com.docker.compose.project=" + project, "--format", "{{.ID}}"]
            listed = run_process(query, b"", 15)
            require(listed["error"] is None, "Cannot confirm sandbox cleanup for owned project " + project + ". Inspect it before retrying.")
            ids = listed["stdout"].decode("ascii").split()
            require(len(ids) <= 32 and all(re.fullmatch(r"[0-9a-f]{64}", value) for value in ids), "Invalid owned sandbox IDs.")
            for container in ids:
                inspected = run_process(["docker", "inspect", "--format", "{{json .Config.Labels}}", container], b"", 15)
                require(inspected["error"] is None, "Cannot inspect owned sandbox " + container + ".")
                labels = parse_json(inspected["stdout"])
                require(isinstance(labels, dict) and labels.get("com.docker.compose.project") == project
                        and labels.get("com.docker.compose.project.working_dir") == record["directory"], "Sandbox ownership mismatch. No container was removed.")
            if ids:
                removed = run_process(["docker", "rm", "--force", "--volumes", *ids], b"", 30)
                require(removed["error"] is None, "Cannot remove owned sandbox project " + project + ".")
                checked = run_process(query, b"", 15)
                require(checked["error"] is None and not checked["stdout"].strip(), "Owned sandbox cleanup was not confirmed for " + project + ".")
        self._stopped = True
        self._cleaned_projects = len(records)

    def publish(self, condition, destination):
        """Retain only bounded native result files and declared artifacts, never raw agent/setup logs."""
        source = self.jobs / condition
        if not source.exists():
            return None
        require(source.is_dir() and not source.is_symlink(), "Invalid private Harbor job directory.")
        require(not destination.exists() and not destination.is_symlink(), "Harbor job output already exists.")
        destination.mkdir(parents=True, mode=0o700)
        problem = None
        entries = 0
        for file in source.rglob("*"):
            entries += 1
            require(entries <= 2000, "Private Harbor output exceeds the entry limit.")
            if file.is_symlink():
                problem = "A private output symlink was rejected. No further conditions ran."
                continue
            if not file.is_file():
                continue
            name = file.relative_to(source)
            parts = name.parts
            if any(secret in str(name).encode("utf-8", errors="surrogateescape") for secret in self._secrets):
                problem = "A credential-bearing output path was rejected. No further conditions ran."
                continue
            trial = len(parts) == 2 and parts[1] == "result.json"
            artifact = len(parts) >= 3 and parts[1] == "artifacts"
            safe_log = len(parts) == 3 and parts[1:] == ("agent", "exit-code.txt")
            if not (trial or artifact or safe_log):
                continue
            with file.open("rb") as stream:
                raw = stream.read(MAX_FILE + 1)
            if len(raw) > MAX_FILE:
                problem = "Oversized private output was not retained. No further conditions ran."
                continue
            if safe_log and not re.fullmatch(rb"-?[0-9]{1,4}\s*", raw):
                problem = "An invalid exit code was not retained. No further conditions ran."
                continue
            if trial:
                try:
                    raw = artifact_json(safe_native(parse_json(raw)))
                except Invalid:
                    problem = "An invalid native result was not retained. No further conditions ran."
                    continue
            for secret in self._secrets:
                if secret in raw:
                    raw = raw.replace(secret, b"[REDACTED]")
                    problem = "A credential appeared in generated output and was removed. No further conditions ran."
            target = destination / name
            parent = destination
            for part in name.parent.parts:
                parent /= part
                parent.mkdir(exist_ok=True, mode=0o700)
            with target.open("xb") as stream:
                stream.write(raw)
            target.chmod(0o600)
        return problem


def terminate(signum, _frame):
    raise SystemExit(128 + signum)


@contextmanager
def scoped_pi(model, *, timeout=45):
    require(isinstance(model, str) and model.startswith("openai-codex/"), "Scoped Pi OAuth supports only openai-codex models.")
    previous = None
    if threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, terminate)
    try:
        with tempfile.TemporaryDirectory(prefix="skill-eval-pi-") as temporary:
            root = Path(temporary)
            root.chmod(0o700)
            try:
                handoff = Handoff(root, model, timeout)
            except DiagnosticError:
                raise
            except (Invalid, OSError):
                raise DiagnosticError("auth_unavailable") from None
            cancelled = False
            try:
                yield handoff
            except (KeyboardInterrupt, SystemExit):
                cancelled = True
                raise
            finally:
                try:
                    handoff.stop_containers()
                except (Invalid, OSError):
                    if cancelled:
                        print("Cleanup of recorded owned resources was not confirmed. Inspect this job before retrying.", file=sys.stderr)
                    raise DiagnosticError("cleanup_unconfirmed") from None
                finally:
                    handoff._secrets.clear()
                    if cancelled:
                        if handoff._stopped and handoff._cleaned_projects:
                            print(f"Cleanup confirmed for {handoff._cleaned_projects} recorded owned project(s) only.", file=sys.stderr)
                        elif handoff._stopped:
                            print("No recorded owned resources. No cleanup is confirmed for other resources.", file=sys.stderr)
                        print("SIGKILL and power loss can prevent cleanup. File deletion does not revoke access.", file=sys.stderr)
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
