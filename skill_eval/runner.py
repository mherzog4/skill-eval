"""Explicit, bounded POSIX command adapter. Never called by import or HTTP."""

import os
import selectors
import signal
import subprocess
import time
from contextlib import suppress
from pathlib import Path

from .core import Invalid, canonical, metadata, parse_json, require, result

MAX_OUTPUT = 256 * 1024


def run_process(argv, payload, timeout, *, env=None, graceful=False):
    require(os.name == "posix", "The command runner requires macOS or Linux. Import works on other platforms.")
    require(isinstance(argv, list) and argv and all(isinstance(arg, str) and arg and "\0" not in arg for arg in argv), "Supply an explicit nonempty command argv.")
    require(0 < timeout <= 3600, "Process timeout must be more than 0 and at most 3600 seconds.")
    require(isinstance(payload, bytes) and len(payload) <= 4 * 1024 * 1024, "Process stdin exceeds 4 MiB.")
    started_at = time.monotonic()
    chunks = {"stdout": bytearray(), "stderr": bytearray()}
    failure = None
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   shell=False, start_new_session=True, env=env)
    except (OSError, ValueError):
        return {"stdout": b"", "stderr": b"", "duration_ms": 0, "error": "Cannot start the command."}
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    try:
        with selectors.DefaultSelector() as selector:
            for stream, name in ((process.stdout, "stdout"), (process.stderr, "stderr"), (process.stdin, "stdin")):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, selectors.EVENT_WRITE if name == "stdin" else selectors.EVENT_READ, name)
            offset = 0
            while selector.get_map() or process.poll() is None:
                remaining = timeout - (time.monotonic() - started_at)
                if remaining <= 0:
                    failure = "Command exceeded its timeout."
                    break
                for key, _ in selector.select(min(remaining, 0.05)):
                    if key.data == "stdin":
                        try:
                            offset += os.write(key.fd, payload[offset:offset + 8192])
                        except BrokenPipeError:
                            offset = len(payload)
                        if offset == len(payload):
                            selector.unregister(key.fileobj)
                            process.stdin.close()
                    else:
                        try:
                            chunk = os.read(key.fd, 8192)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        available = MAX_OUTPUT - sum(len(v) for v in chunks.values())
                        chunks[key.data].extend(chunk[:available])
                        if len(chunk) > available:
                            failure = "Command output exceeded 256 KiB across stdout and stderr."
                            break
                if failure:
                    break
    finally:
        if graceful and process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGINT)
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=10)
        # Kill remaining children, including any that retain a pipe after the adapter exits.
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
    elapsed_ms = round((time.monotonic() - started_at) * 1000)
    if not failure and process.returncode != 0:
        failure = f"Command exited with status {process.returncode}."
    return {"stdout": bytes(chunks["stdout"]), "stderr": bytes(chunks["stderr"]),
            "duration_ms": elapsed_ms, "error": failure}


def run_command(argv, envelope, timeout):
    require(0 < timeout <= 300, "Timeout must be more than 0 and at most 300 seconds.")
    case_id = envelope["case"]["id"]
    completed = run_process(argv, (canonical(envelope) + "\n").encode(), timeout)
    failure = completed["error"]
    row = None
    if not failure:
        try:
            row = result(parse_json(completed["stdout"]))
            require(row["case_id"] == case_id, "Adapter returned the wrong case ID.")
        except Invalid:
            failure = "Command returned an invalid result."
    if failure:
        row = result({"case_id": case_id, "status": "error", "error": failure})
    assert row is not None
    diagnostics = {"adapter_duration_ms": completed["duration_ms"],
                   "adapter_stderr": completed["stderr"][:4096].decode("utf-8", errors="replace"),
                   "adapter_stderr_truncated": len(completed["stderr"]) > 4096}
    try:
        row["metadata"] = metadata({**row["metadata"], **diagnostics})
    except Invalid:
        row = result({"case_id": case_id, "status": "error", "error": "Adapter metadata exceeds the limit after diagnostics.", "metadata": diagnostics})
    return row


def command_metadata(argv, timeout):
    from .core import fingerprint
    return {"kind": "command", "executable": Path(argv[0]).name,
            "argv_sha256": fingerprint(argv), "timeout_seconds": timeout, "output_limit_bytes": MAX_OUTPUT}
