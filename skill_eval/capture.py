"""Visible Pi exports to private failure drafts. No execution or run qualification."""

import os
import stat
import threading
import uuid
from pathlib import Path

from .core import (
    MAX_FILE,
    Conflict,
    Invalid,
    canonical,
    fingerprint,
    identifier,
    now,
    parse_json,
    require,
    save_new_json,
    shape,
    text,
    versioned,
)

WARNING = ("Automated secret detection is not a complete guarantee. Text secrets are not automatically detected. Inspect all selected text, "
           "remove or redact sensitive content before approval. A draft is not replayable or a passing check.")
IGNORED = {"session", "agent_start", "agent_end", "agent_settled", "turn_start", "turn_end",
           "message_start", "message_update", "tool_execution_update", "queue_update", "entry_appended",
           "session_info_changed", "thinking_level_changed", "compaction_start", "compaction_end",
           "auto_retry_start", "auto_retry_end", "summarization_retry_scheduled",
           "summarization_retry_attempt_start", "summarization_retry_finished"}
PRIVATE_KEYS = {"auth", "authentication", "authorization", "credentials", "apikey", "token", "accesstoken", "refreshtoken",
                "password", "secret", "clientsecret", "thinking", "reasoning", "analysis", "reasoningcontent",
                "thinkingsignature", "thoughtsignature", "textsignature"}


def safe_path(value):
    path = Path(value)
    require(".." not in path.parts, "Path traversal is not supported.")
    path = path.absolute()
    require(not any(part.is_symlink() for part in (path, *path.parents)), "Symlink inputs are not supported. Supply the real path.")
    return path


def read_selected(value, limit=MAX_FILE):
    """Read only a selected regular file, with no symlink following, including parents."""
    require(os.name == "posix", "Capture requires POSIX no-follow file access.")
    path = safe_path(value)
    # Directory descriptors prevent parent replacement from redirecting a selected read.
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(file_fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode), "Supply a regular file.")
            require(info.st_size <= limit, "Selected file is oversized.")
            raw = stream.read(limit + 1)
            require(len(raw) <= limit, "Selected file is oversized.")
            return raw
    finally:
        os.close(fd)


def visible_text(content):
    if isinstance(content, str):
        return text(content, "visible text")
    require(isinstance(content, list) and len(content) <= 500, "Invalid message content.")
    pieces = []
    for block in content:
        require(isinstance(block, dict) and isinstance(block.get("type"), str), "Invalid content block.")
        if block["type"] == "text":
            pieces.append(text(block.get("text"), "visible text"))
        else:
            require(block["type"] in ("thinking", "toolCall", "image"), "Unsupported content block.")
    return text("\n".join(pieces), "visible text")


def visible_arguments(value):
    if isinstance(value, dict):
        return {key: visible_arguments(item) for key, item in value.items() if key.lower().replace("_", "").replace("-", "") not in PRIVATE_KEYS}
    if isinstance(value, list):
        return [visible_arguments(item) for item in value]
    return value


def preview(export, artifacts=(), pi_version=None):
    require(pi_version in (None, "1.7.0"), "Only the Pi 1.7.0 export format is supported.")
    require(len(artifacts) <= 32, "Select at most 32 text artifacts.")
    raw = read_selected(export)
    try:
        value = parse_json(raw)
    except Invalid:
        value = [parse_json(line) for line in raw.split(b"\n") if line.strip()]
    if isinstance(value, dict):
        value = [value]
    require(isinstance(value, list) and 0 < len(value) <= 5000, "Supply 1–5000 Pi 1.7 JSON events (array or JSONL).")
    items = []

    def add(kind, content):
        if content:
            items.append({"id": f"item-{len(items)}", "kind": kind, "text": text(content, "capture text")})

    for event in value:
        require(isinstance(event, dict) and isinstance(event.get("type"), str), "Invalid Pi event.")
        kind = event["type"]
        if kind in IGNORED:
            if kind == "session":
                require(type(event.get("version")) is int and event["version"] == 3, "Only Pi session header version 3 is supported.")
            continue
        if kind == "message_end":
            message = event.get("message")
            if not isinstance(message, dict):
                raise Invalid("Invalid completed message.")
            role = message.get("role")
            if role in ("user", "assistant"):
                require(role != "assistant" or isinstance(message.get("content"), list), "Assistant content must be a block list.")
                add("task" if role == "user" else "assistant", visible_text(message.get("content")))
                if role == "assistant":
                    if "errorMessage" in message:
                        add("assistant", text(message["errorMessage"], "assistant error"))
                    versions = {key: text(message[key], key, 200) for key in ("api", "provider", "model", "responseModel") if key in message}
                    if versions:
                        add("version", canonical(versions))
            else:
                require(role in ("toolResult", "system", "custom"), "Unsupported message role.")
        elif kind in ("tool_execution_start", "tool_execution_end"):
            tool = text(event.get("toolName"), "tool name", 200)
            call_id = text(event.get("toolCallId"), "tool call ID", 200)
            if kind == "tool_execution_start":
                require(isinstance(event.get("args"), dict), "Invalid tool arguments.")
                add("tool_call", canonical({"tool": tool, "call_id": call_id, "arguments": visible_arguments(event["args"])}))
            else:
                result = event.get("result")
                if not isinstance(result, dict) or type(event.get("isError")) is not bool:
                    raise Invalid("Invalid tool result.")
                add("tool_result", canonical({"tool": tool, "call_id": call_id, "is_error": event["isError"], "output": visible_text(result.get("content"))}))
        else:
            raise Invalid("Unsupported Pi event type. Supply a selected visible-event export.")
    require(any(item["kind"] == "task" for item in items), "The export must contain a visible user task.")
    for artifact in artifacts:
        try:
            content = read_selected(artifact, 128 * 1024).decode("utf-8")
        except UnicodeError as exc:
            raise Invalid("Selected artifacts must be UTF-8 text.") from exc
        require("\x00" not in content, "Binary artifacts are not supported.")
        add("artifact", canonical({"name": Path(artifact).name, "content": content}))
    require(len(canonical(items).encode()) <= MAX_FILE, "Capture exceeds 16 MiB.")
    return {"schema_version": 1, "kind": "capture_preview", "source": {"format": "pi-json-events", "pi_version": pi_version},
            "items": items, "failure": "", "warning": WARNING}


def edit_preview(value, spec):
    """Apply removals and literal replacements in memory, including the failure note."""
    shape(spec, (), ("remove", "redact", "failure"))
    removed = spec.get("remove", [])
    redactions = spec.get("redact", [])
    require(isinstance(removed, list) and all(isinstance(key, str) for key in removed), "Invalid removal list.")
    require(set(removed) <= {item["id"] for item in value["items"]}, "Unknown removal ID.")
    require(isinstance(redactions, list) and len(redactions) <= 100, "Use at most 100 redactions.")
    for rule in redactions:
        shape(rule, ("find", "replace"))
        require(bool(text(rule["find"], "redaction match", 8000)), "Redaction match cannot be empty.")
        text(rule["replace"], "redaction replacement", 8000)

    def redact(content):
        for rule in redactions:
            size = len(content.encode()) + content.count(rule["find"]) * (len(rule["replace"].encode()) - len(rule["find"].encode()))
            require(size <= 256 * 1024, "Redacted text exceeds 256 KiB.")
            content = content.replace(rule["find"], rule["replace"])
        return content

    def redact_item(item):
        string_bytes = 0

        def redact_values(content):
            nonlocal string_bytes
            if isinstance(content, str):
                redacted = redact(content)
                # Bound aggregate expansion before constructing the full JSON object.
                string_bytes += len(canonical(redacted).encode())
                require(string_bytes <= 256 * 1024, "Redacted text exceeds 256 KiB.")
                return redacted
            if isinstance(content, dict):
                return {key: redact_values(item) for key, item in content.items()}
            if isinstance(content, list):
                return [redact_values(item) for item in content]
            return content

        content = item["text"]
        if item["kind"] in ("artifact", "tool_result", "tool_call", "version"):
            # Edit visible values, never JSON syntax, metadata keys, or typed values.
            try:
                structured = redact_values(parse_json(content))
            except RecursionError as exc:
                raise Invalid("Captured JSON is too deeply nested to redact.") from exc
            if not isinstance(structured, dict):
                raise Invalid("Captured structured text must be a JSON object.")
            if item["kind"] == "version":
                for key, field in structured.items():
                    text(field, key, 200)
            elif item["kind"] in ("tool_call", "tool_result"):
                text(structured["tool"], "tool name", 200)
                text(structured["call_id"], "tool call ID", 200)
            content = canonical(structured)
        else:
            content = redact(content)
        return {**item, "text": text(content, "capture text")}

    edited = {**value, "items": [redact_item(item) for item in value["items"] if item["id"] not in removed],
              "failure": redact(text(spec.get("failure", value["failure"]), "failure description", 8000))}
    text(edited["failure"], "failure description", 8000)
    require(len(canonical(edited).encode()) <= MAX_FILE, "Capture exceeds 16 MiB.")
    return edited


def present(value):
    return {**value, "preview_sha256": fingerprint(value)}


class Drafts:
    """Private, immutable drafts, kept outside the run and human-label namespaces."""

    def __init__(self, root):
        self.root = safe_path(root)
        self.path = self.root / "drafts"

    def _private(self, path, create=False):
        safe_path(path)
        if create:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = path.stat()
        require(stat.S_ISDIR(info.st_mode), "Draft storage must be a directory.")
        if os.name == "posix":
            require(info.st_uid == os.getuid() and info.st_mode & 0o077 == 0, "Draft storage must be owner-only (mode 700).")

    def save(self, value, draft_id, expected):
        require(expected == fingerprint(value), "Preview changed. Inspect the sanitized preview before approval.")
        require(bool(value["failure"].strip()), "Describe the failure before saving a draft.")
        draft_id = identifier(draft_id)
        draft = {"schema_version": 1, "kind": "failure_draft", "status": "draft", "draft_id": draft_id,
                 "created_at": now(), "source": value["source"], "items": value["items"], "failure": value["failure"]}
        self._private(self.root, create=True)
        self._private(self.path, create=True)
        folder = self.path / draft_id
        try:
            folder.mkdir(mode=0o700)
        except FileExistsError as exc:
            raise Conflict("Draft ID already exists. Choose a new ID.") from exc
        save_new_json(folder / "draft.json", draft)
        return draft

    def load(self, draft_id):
        draft_id = identifier(draft_id)
        self._private(self.root)
        self._private(self.path)
        self._private(self.path / draft_id)
        file = self.path / draft_id / "draft.json"
        require(file.stat().st_mode & 0o077 == 0, "Draft file must be owner-only (mode 600).")
        value = parse_json(read_selected(file))
        versioned(value, ("kind", "status", "draft_id", "created_at", "source", "items", "failure"))
        require(value["kind"] == "failure_draft" and value["status"] == "draft" and value["draft_id"] == draft_id, "Invalid failure draft.")
        shape(value["source"], ("format", "pi_version"))
        require(value["source"]["format"] == "pi-json-events" and value["source"]["pi_version"] in (None, "1.7.0"), "Unsupported draft source.")
        text(value["created_at"], "draft time", 100)
        require(bool(text(value["failure"], "failure description", 8000).strip()), "Missing failure description.")
        require(isinstance(value["items"], list) and len(value["items"]) <= 15032, "Invalid draft items.")
        seen = set()
        for item in value["items"]:
            shape(item, ("id", "kind", "text"))
            identifier(item["id"])
            require(item["id"] not in seen, "Duplicate draft item.")
            seen.add(item["id"])
            require(item["kind"] in ("task", "assistant", "version", "tool_call", "tool_result", "artifact"), "Invalid draft item kind.")
            text(item["text"], "draft text")
        return value


class Capture:
    """One local preview/approval workflow, or a read-only saved draft."""

    def __init__(self, root, *, export=None, artifacts=(), pi_version=None, draft_id=None):
        self.drafts = Drafts(root)
        self.draft_id = draft_id or "draft-" + uuid.uuid4().hex
        identifier(self.draft_id)
        self.preview = preview(export, artifacts, pi_version) if export is not None else None
        self.draft = None if export is not None else self.drafts.load(self.draft_id)
        self.lock = threading.Lock()

    def view(self):
        with self.lock:
            return self._view()

    def _view(self):
        return {"draft": self.draft, "preview": present(self.preview) if self.preview is not None else None, "warning": WARNING}

    def update(self, route, body):
        with self.lock:
            require(self.draft is None and self.preview is not None, "Saved drafts are read-only.")
            if route == "/api/capture/preview":
                self.preview = edit_preview(self.preview, body)
            else:
                shape(body, ("approve", "preview_sha256"))
                require(body["approve"] is True, "Explicit approval is required.")
                self.draft = self.drafts.save(self.preview, self.draft_id, body["preview_sha256"])
                self.preview = None
            return self._view()


def configure(commands):
    command = commands.add_parser("capture", help="Preview an explicitly supplied Pi 1.7 visible-event export. No execution.")
    command.add_argument("export")
    command.add_argument("--artifact", action="append", default=[], help="One selected UTF-8 text artifact; no directory scans.")
    command.add_argument("--pi-version", choices=("1.7.0",), help="Optional user-supplied Pi version. Otherwise unknown.")
    command.add_argument("--edits", help="JSON file with remove IDs, literal redactions, and failure text. Never put secrets in argv.")
    command.add_argument("--approve", action="store_true", help="Save only the reviewed preview identified by --expect-preview.")
    command.add_argument("--expect-preview", help="preview_sha256 from the sanitized preview.")
    command.add_argument("--draft-id", default=None)
    command.add_argument("--port", type=int, help="Serve the in-memory preview on loopback instead of printing it.")
    draft = commands.add_parser("draft", help="Read a saved failure draft. Drafts never count as checks.")
    actions = draft.add_subparsers(dest="draft_action", required=True)
    command = actions.add_parser("show")
    command.add_argument("draft_id")
    command = actions.add_parser("review")
    command.add_argument("draft_id")
    command.add_argument("--port", type=int, default=8765)


def serve_capture(capture, port):
    from .review import create_server
    with create_server(None, None, port, capture=capture) as server:
        print(f"Capture {capture.draft_id}: http://127.0.0.1:{server.server_port}", flush=True)
        print("Use Ctrl+C to stop. Unsaved previews remain in memory only.", flush=True)
        server.serve_forever()


def dispatch(args):
    from .cli import emit
    if args.action == "draft":
        if args.draft_action == "review":
            serve_capture(Capture(args.store, draft_id=args.draft_id), args.port)
        else:
            emit(Drafts(args.store).load(args.draft_id))
        return 0
    if args.port is not None:
        require(not args.approve and args.expect_preview is None, "Approve browser captures in the local preview.")
        capture = Capture(args.store, export=args.export, artifacts=args.artifact, pi_version=args.pi_version, draft_id=args.draft_id)
        if args.edits:
            capture.update("/api/capture/preview", parse_json(read_selected(args.edits, 65536)))
        serve_capture(capture, args.port)
        return 0
    value = preview(args.export, args.artifact, args.pi_version)
    if args.edits:
        value = edit_preview(value, parse_json(read_selected(args.edits, 65536)))
    if args.approve:
        emit(Drafts(args.store).save(value, args.draft_id or "draft-" + uuid.uuid4().hex, args.expect_preview))
    else:
        emit(present(value))
    return 0
