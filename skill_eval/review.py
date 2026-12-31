"""A loopback-only review server with a fixed set of routes."""

import json
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import Conflict, Invalid, parse_json, require
from .diagnostics import for_record

ASSETS = Path(__file__).parent / "web"
SECURITY = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
}


def display_text(value):
    return value if isinstance(value, str) else json.dumps(value, indent=2, ensure_ascii=True)


def review_response(mode, value):
    """Add transient display strings without changing evidence or its state hash."""
    display: dict[str, str | list[str]]
    if mode == "replay":
        display = {"evidence": display_text(value)}
    elif mode == "comparison":
        display = {}
        for side, artifact in value["artifacts"].items():
            checks = {"automatic": artifact["evaluation"]} if "evaluation" in artifact else {}
            if artifact.get("runtime") or "first_failure" in artifact:
                checks["first_failure"] = artifact.get("runtime") or artifact.get("first_failure")
            display.update({
                side + "-output": display_text(artifact["output"] if artifact["output"] is not None else
                                              "No recorded artifact. Execution state is unknown."),
                side + "-checks": display_text(checks),
                side + "-activation": display_text(artifact["activation"]),
                side + "-labels": display_text(artifact.get("human_labels") or {})})
        provenance = {key: value[key] for key in ("old", "new", "pair_sha256", "trials", "conditions",
                      "evidence", "execution_approval", "approved_case", "task_input") if key in value}
        provenance["artifacts"] = {side: artifact["provenance"] for side, artifact in value["artifacts"].items()
                                   if "provenance" in artifact}
        display.update({"provenance": display_text(provenance), "warning": value["warning"],
                        "transitions": display_text(value["comparison"] if value["comparison"] is not None else
                                                    "Both selected results are required."),
                        "decision": display_text(value["decision"] if value["decision"] is not None else
                                                 "No change decision recorded.")})
    else:
        groups = {"schedule": ("schedule_sha256", "state", "max_concurrency", "trials", "order", "discovery",
                               "budget", "schedule", "execution_approval"),
                  "budget": ("budget_consumption", "usage", "execution", "counts"),
                  "variation": ("cases", "matched_attempts", "unmatched_attempts", "comparisons")}
        display = {name: display_text({key: value[key] for key in keys if key in value})
                   for name, keys in groups.items()}
        display["results"] = [display_text(row) for row in value["results"]]
        display["outputs"] = [display_text(row["artifact"]["output"] if row["artifact"]["output"] is not None else
                                         "No completed output. Unfinished work; no implicit resume.")
                              for row in value["results"]]
    return {**value, "display": display}


def create_server(store, run, port=0, *, capture=None, qualification=None, replay=None, comparison=None, repeat=None):
    require(type(port) is int and 0 <= port <= 65535, "Use a port from 0 to 65535.")
    token = secrets.token_urlsafe(32)
    run = run or {}
    skill = run.get("skill") or {}
    # Format evidence before browser JSON parsing can round large integers.
    display = [{"input": display_text(case["input"]), "metadata": display_text(case["metadata"]),
                "diagnostic": for_record(record),
                "criteria": display_text(case["checks"]),
                "steps": [display_text(step["content"] if step["kind"] == "assistant" else
                          {k: v for k, v in step.items() if k not in ("kind", "tool")}) for step in record["result"]["steps"]],
                "provenance": display_text({"run_id": run["run_id"], "created_at": run["created_at"],
                    "skill_sha256": skill.get("sha256"), "skill_snapshot_sha256": skill.get("snapshot_sha256"),
                    "skill_version": skill.get("version"), "case_sha256": record["case_sha256"],
                    "dataset_sha256": run["dataset_sha256"], "runner": run["runner"],
                    "run_metadata": run["metadata"], "result_metadata": record["result"]["metadata"]})}
               for case, record in zip(run.get("dataset", {}).get("cases", []), run.get("records", []), strict=True)]

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def log_message(self, format, *args):
            pass

        def send(self, status, body, content_type="application/json; charset=utf-8"):
            raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=True).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            for key, value in SECURITY.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(raw)

        def review_body(self, mode, value):
            # Keep existing API response shapes for clients that do not request display strings.
            return review_response(mode, value) if self.headers.get("X-Review-Display") == "exact" else value

        def allowed(self):
            expected = f"127.0.0.1:{server.server_port}"
            hosts = self.headers.get_all("Host", [])
            origins = self.headers.get_all("Origin", [])
            if hosts != [expected] or (origins and origins != ["http://" + expected]):
                self.send(403, {"error": "Request origin or host is not allowed."})
                return False
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                self.send(403, {"error": "Cross-site requests are not allowed."})
                return False
            return True

        def do_GET(self):
            if not self.allowed():
                return
            try:
                if repeat is not None and self.path == "/api/repeat":
                    self.send(200, {**self.review_body("repeat", repeat.view()), "token": token})
                    return
                if comparison is not None and self.path == "/api/comparison":
                    self.send(200, {**self.review_body("comparison", comparison.view()), "token": token})
                    return
                if replay is not None and self.path == "/api/replay":
                    self.send(200, {**self.review_body("replay", replay.view()), "token": token})
                    return
                if qualification is not None and self.path == "/api/qualification":
                    self.send(200, {**qualification.view(), "token": token})
                    return
                if capture is not None and self.path == "/api/capture":
                    self.send(200, {**capture.view(), "token": token})
                    return
                if capture is None and qualification is None and replay is None and comparison is None and repeat is None and self.path == "/api/run":
                    self.send(200, {"run": run, "labels": store.labels(run), "token": token, "display": display})
                    return
                assets = {"/": ("index.html", "text/html; charset=utf-8"),
                          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                          "/style.css": ("style.css", "text/css; charset=utf-8")}
                if self.path not in assets:
                    self.send(404, {"error": "Route not found."})
                    return
                name, content_type = assets[self.path]
                if name in ("index.html", "app.js"):
                    if repeat is not None:
                        name = "repeat-" + name
                    elif comparison is not None:
                        name = "comparison-" + name
                    elif replay is not None:
                        name = "replay-" + name
                    elif qualification is not None:
                        name = "qualification-" + name
                    elif capture is not None:
                        name = "capture-" + name
                self.send(200, (ASSETS / name).read_bytes(), content_type)
            except (Invalid, OSError, sqlite3.Error):
                self.send(500, {"error": "Cannot read local review data."})

        def do_POST(self):
            if not self.allowed():
                return
            routes = (() if repeat is not None else ("/api/comparison/decision",) if comparison is not None else () if replay is not None else
                      ("/api/qualification/propose", "/api/qualification/propose-text", "/api/qualification/approve") if qualification is not None else
                      ("/api/capture/preview", "/api/capture/save") if capture is not None else ("/api/label",))
            if self.path not in routes:
                self.send(404, {"error": "Route not found."})
                return
            if (self.headers.get_all("Origin", []) != [f"http://127.0.0.1:{server.server_port}"] or
                    not secrets.compare_digest(self.headers.get("X-Review-Token", "").encode("utf-8"), token.encode("ascii"))):
                self.send(403, {"error": "Review token and same-origin header are required."})
                return
            try:
                require(self.headers.get_all("Content-Type", []) == ["application/json"], "Use application/json.")
                require(not self.headers.get("Transfer-Encoding"), "Chunked requests are not supported.")
                lengths = self.headers.get_all("Content-Length", [])
                require(len(lengths) == 1 and lengths[0].isdigit(), "Supply one Content-Length.")
                length = int(lengths[0])
                require(0 < length <= 65536, "Request body must be at most 64 KiB.")
                raw = self.rfile.read(length)
                require(len(raw) == length, "Incomplete request body.")
                body = parse_json(raw)
                if comparison is not None:
                    self.send(200, self.review_body("comparison", comparison.update(self.path, body)))
                elif qualification is not None:
                    self.send(200, qualification.update(self.path, body))
                elif capture is not None:
                    self.send(200, capture.update(self.path, body))
                else:
                    require(isinstance(body, dict) and set(body) == {"case_id", "label"}, "Supply case_id and label.")
                    saved = store.label(run, body["case_id"], body["label"])
                    self.send(200, saved)
            except Conflict as exc:
                self.send(409, {"error": str(exc)})
            except (Invalid, ValueError, TypeError, RecursionError):
                self.send(400, {"error": "Invalid review data. No changes were saved."})
            except (OSError, sqlite3.Error):
                self.send(500, {"error": "Cannot save local review data. Keep your notes and retry."})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server


def serve(store, run, port):
    with create_server(store, run, port) as server:
        print(f"Review {run['run_id']}: http://127.0.0.1:{server.server_port}", flush=True)
        print("Use Ctrl+C to stop. No command execution is available through HTTP.", flush=True)
        server.serve_forever()
