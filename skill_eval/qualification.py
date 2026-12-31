"""Private qualified cases. No execution, run results, or human labels are written here."""

import hashlib
import os
from pathlib import Path

from . import core
from .capture import Drafts, read_selected
from .core import (
    Conflict,
    evaluate,
    fingerprint,
    identifier,
    now,
    parse_json,
    require,
    result,
    save_new_json,
    shape,
    text,
    validate_check,
    versioned,
)

MAX_REVISIONS = 1000
EVALUATOR_VERSION = "core.evaluate-v1"


def proposal(draft, spec):
    shape(spec, ("task_id", "broken_item_id", "outcome", "check", "correct_result"))
    items = {item["id"]: item for item in draft["items"]}
    task = items.get(identifier(spec["task_id"]))
    broken = items.get(identifier(spec["broken_item_id"]))
    require(task is not None and task["kind"] == "task" and task["text"].strip(), "Select a captured user task.")
    if broken is None or broken["kind"] not in ("assistant", "artifact", "tool_result"):
        raise core.Invalid("Select a captured broken result.")
    require(bool(text(spec["outcome"], "intended outcome", 8000).strip()), "Describe the intended task outcome.")
    check = validate_check(spec["check"])
    # Tool presence (including skill read/load) is not evidence of the intended outcome.
    require(check["kind"] != "tool_called", "Choose an outcome check, not tool presence or skill loading.")
    output = broken["text"]
    steps = []
    if broken["kind"] == "artifact":
        output = text(parse_json(output).get("content"), "artifact content")
    elif broken["kind"] == "tool_result":
        tool = parse_json(output)
        shape(tool, ("tool", "call_id", "is_error", "output"))
        output = text(tool["output"], "tool output")
        step = {"kind": "tool", "tool": tool["tool"], "arguments": {}, "result": output}
        if tool["is_error"]:
            step["error"] = "Captured tool reported an error."
        steps.append(step)
    broken_fixture = {"schema_version": 1, "result": result({"case_id": draft["draft_id"], "status": "ok", "output": output, "steps": steps})}
    correct_fixture = {"schema_version": 1, "result": result(spec["correct_result"])}
    require(correct_fixture["result"]["case_id"] == draft["draft_id"], "Correct result case_id must match the draft ID.")
    check_fixture = {"schema_version": 1, "check": check}
    return {"spec": spec, "task": task, "broken": broken_fixture, "correct": correct_fixture,
            "check": check_fixture, "broken_sha256": fingerprint(broken_fixture),
            "correct_sha256": fingerprint(correct_fixture), "check_sha256": fingerprint(check_fixture),
            "evaluator_version": EVALUATOR_VERSION,
            "evaluator_sha256": hashlib.sha256(read_selected(Path(core.__file__))).hexdigest()}


def evidence(value):
    case = {"checks": [value["check"]["check"]]}
    return {"broken": evaluate(case, value["broken"]["result"]),
            "correct": evaluate(case, value["correct"]["result"])}


def qualifies(trial):
    return trial is not None and trial["broken"]["status"] == "fail" and trial["correct"]["status"] == "pass"


def validate(value, draft):
    """Validate exact fixtures, evaluator identity, evidence, and approval; fail closed on drift."""
    versioned(value, ("kind", "draft_id", "draft_sha256", "revision", "proposal", "evidence", "approval"))
    require(value["kind"] == "qualified_case" and value["draft_id"] == draft["draft_id"] and
            value["draft_sha256"] == fingerprint(draft), "Qualification draft changed.")
    require(type(value["revision"]) is int and 0 <= value["revision"] <= MAX_REVISIONS, "Invalid qualification revision.")
    if value["proposal"] is None:
        require(value["evidence"] is None and value["approval"] is None and value["revision"] == 0, "Invalid empty qualification.")
    else:
        require(value["revision"] > 0, "Missing qualification revision.")
        shape(value["proposal"], ("spec", "task", "broken", "correct", "check", "broken_sha256", "correct_sha256", "check_sha256", "evaluator_version", "evaluator_sha256"))
        require(value["proposal"] == proposal(draft, value["proposal"]["spec"]), "Qualification fixtures, check, or evaluator changed. Propose again.")
        require(value["evidence"] == evidence(value["proposal"]), "Qualification evidence changed.")
        approval = value["approval"]
        if approval is not None:
            shape(approval, ("approved", "note", "approved_at", "proposal_sha256", "evidence_sha256"))
            require(approval["approved"] is True and qualifies(value["evidence"]), "Approval requires broken rejected and correct accepted.")
            require(bool(text(approval["note"], "human approval note", 8000).strip()), "Explain the human approval.")
            text(approval["approved_at"], "approval time", 100)
            require(approval["proposal_sha256"] == fingerprint(value["proposal"]) and
                    approval["evidence_sha256"] == fingerprint(value["evidence"]), "Approval is stale.")
    return value


def present(value):
    eligible = qualifies(value["evidence"]) and value["approval"] is not None
    status = "qualified" if eligible else "awaiting_approval" if qualifies(value["evidence"]) else "rejected" if value["proposal"] else "unqualified"
    return {**value, "state_sha256": fingerprint(value), "status": status, "gate_eligible": eligible}


class QualifiedCases:
    """Stable load/validate boundary for later replay. Immutable, bounded CAS revisions."""

    def __init__(self, root):
        self.drafts = Drafts(root)
        self.path = self.drafts.root / "qualified-cases"

    def _load(self, draft):
        folder = self.path / draft["draft_id"]
        if not self.path.exists() and not self.path.is_symlink():
            return self._empty(draft)
        self.drafts._private(self.path)
        if not folder.exists() and not folder.is_symlink():
            return self._empty(draft)
        self.drafts._private(folder)
        snapshot = folder / "imported.json"
        baseline = None
        if snapshot.exists() or snapshot.is_symlink():
            require(snapshot.stat().st_uid == os.getuid() and snapshot.stat().st_mode & 0o077 == 0,
                    "Qualification snapshot must be owner-only (mode 600).")
            baseline = validate(parse_json(read_selected(snapshot)), draft)
            require(present(baseline)["gate_eligible"], "Imported snapshot must be approved.")
        with os.scandir(folder) as entries:
            revisions = []
            for count, entry in enumerate(entries):
                require(count < MAX_REVISIONS + 32, "Too many qualification storage entries.")
                # Atomic writes can leave a temporary name visible to concurrent readers.
                if entry.name.startswith(".write-") or entry.name == "imported.json":
                    continue
                require(len(revisions) < MAX_REVISIONS, "Qualification revision limit reached.")
                require(entry.name.endswith(".json") and entry.name[:-5].isdigit(), "Invalid qualification storage entry.")
                revision = int(entry.name[:-5])
                require(entry.name == f"{revision}.json" and 1 <= revision <= MAX_REVISIONS, "Invalid qualification revision name.")
                revisions.append(revision)
        if not revisions:
            return baseline if baseline is not None else self._empty(draft)
        start = baseline["revision"] + 1 if baseline is not None else 1
        require(sorted(revisions) == list(range(start, max(revisions) + 1)), "Missing qualification revision.")
        file = folder / f"{max(revisions)}.json"
        require(file.stat().st_uid == os.getuid() and file.stat().st_mode & 0o077 == 0, "Qualification file must be owner-only (mode 600).")
        value = validate(parse_json(read_selected(file)), draft)
        require(value["revision"] == max(revisions), "Qualification revision mismatch.")
        return value

    def import_snapshot(self, draft, qualified):
        """Explicit import only: preserve the approved revision, not its missing history."""
        raw = {key: value for key, value in qualified.items() if key not in ("state_sha256", "status", "gate_eligible")}
        require(present(validate(raw, draft)) == qualified and qualified["gate_eligible"], "Invalid imported qualification.")
        draft_id = identifier(draft["draft_id"])
        draft_folder = self.drafts.path / draft_id
        folder = self.path / draft_id
        for parent in (self.drafts.root, self.drafts.path, self.path):
            if parent.exists() or parent.is_symlink():
                self.drafts._private(parent)
        require(not (draft_folder.exists() or draft_folder.is_symlink() or folder.exists() or folder.is_symlink()),
                "Draft or qualification ID already exists. Import never replaces local records.")
        for parent in (self.drafts.root, self.drafts.path, self.path):
            self.drafts._private(parent, create=True)
        draft_folder.mkdir(mode=0o700)
        folder.mkdir(mode=0o700)
        save_new_json(draft_folder / "draft.json", draft)
        save_new_json(folder / "imported.json", raw)

    def _empty(self, draft):
        return {"schema_version": 1, "kind": "qualified_case", "draft_id": draft["draft_id"],
                "draft_sha256": fingerprint(draft), "revision": 0, "proposal": None, "evidence": None, "approval": None}

    def load(self, draft_id):
        draft = self.drafts.load(draft_id)
        return present(self._load(draft))

    def update(self, draft_id, action, body):
        shape(body, ("revision", "state_sha256", "proposal") if action == "propose" else ("revision", "state_sha256", "approve", "note"))
        draft = self.drafts.load(draft_id)
        old = self._load(draft)
        if type(body["revision"]) is not int or body["revision"] != old["revision"] or body["state_sha256"] != fingerprint(old):
            raise Conflict("Qualification changed. Reload before saving.")
        require(old["revision"] < MAX_REVISIONS, "Qualification revision limit reached.")
        value = {**old, "revision": old["revision"] + 1}
        if action == "propose":
            proposed = proposal(draft, body["proposal"])
            value.update(proposal=proposed, evidence=evidence(proposed), approval=None)
        else:
            require(action == "approve" and body["approve"] is True, "Explicit human approval is required.")
            require(qualifies(old["evidence"]), "Approval requires broken rejected and correct accepted.")
            value["approval"] = {"approved": True, "note": body["note"], "approved_at": now(),
                                 "proposal_sha256": fingerprint(old["proposal"]), "evidence_sha256": fingerprint(old["evidence"])}
        validate(value, draft)
        self.drafts._private(self.path, create=True)
        folder = self.path / draft_id
        self.drafts._private(folder, create=True)
        try:
            save_new_json(folder / f'{value["revision"]}.json', value)
        except FileExistsError as exc:
            raise Conflict("Qualification changed. Reload before saving.") from exc
        return present(value)


class QualificationReview:
    def __init__(self, root, draft_id):
        self.cases = QualifiedCases(root)
        self.draft_id = identifier(draft_id)
        self.cases.load(draft_id)

    def view(self):
        from .review import display_text

        value = self.cases.load(self.draft_id)
        spec = (value["proposal"] or {}).get("spec", {})
        display = {"check": display_text(spec.get("check", {"id": "outcome", "kind": "contains", "text": ""})),
                   "correct_result": display_text(spec.get("correct_result", {"case_id": self.draft_id, "status": "ok", "output": ""})),
                   "evidence": display_text(value["evidence"]), "approval": display_text(value["approval"])}
        return {"draft": self.cases.drafts.load(self.draft_id), "qualification": value, "display": display}

    def update(self, route, body):
        action = route.rsplit("/", 1)[-1]
        if action == "propose-text":
            shape(body, ("revision", "state_sha256", "proposal"))
            spec = body["proposal"]
            shape(spec, ("task_id", "broken_item_id", "outcome", "check", "correct_result"))
            # Parse editor text only in Python, before browser numbers can round.
            body = {**body, "proposal": {**spec,
                    "check": parse_json(text(spec["check"], "check JSON", 65536)),
                    "correct_result": parse_json(text(spec["correct_result"], "correct result JSON", 65536))}}
            action = "propose"
        self.cases.update(self.draft_id, action, body)
        return self.view()


def configure(commands):
    command = commands.add_parser("qualify", help="Review a private captured case. No execution or skill rewrite.")
    actions = command.add_subparsers(dest="qualification_action", required=True)
    for action in ("show", "propose", "approve", "review"):
        command = actions.add_parser(action)
        command.add_argument("draft_id")
        if action == "review":
            command.add_argument("--port", type=int, default=8765)
        if action == "propose":
            command.add_argument("proposal", help="Selected JSON proposal file.")
        if action in ("propose", "approve"):
            command.add_argument("--revision", type=int, required=True)
            command.add_argument("--expect-state", required=True)
        if action == "approve":
            command.add_argument("--approve", action="store_true")
            command.add_argument("--note", required=True, help="Human confirmation of the task, intended outcome, correct fixture, and check.")


def dispatch(args):
    from .cli import emit
    cases = QualifiedCases(args.store)
    action = args.qualification_action
    if action == "review":
        from .review import create_server
        review = QualificationReview(args.store, args.draft_id)
        with create_server(None, None, args.port, qualification=review) as server:
            print(f"Qualification {args.draft_id}: http://127.0.0.1:{server.server_port}", flush=True)
            print("Use Ctrl+C to stop. No execution is available.", flush=True)
            server.serve_forever()
    elif action == "show":
        emit(cases.load(args.draft_id))
    else:
        body = {"revision": args.revision, "state_sha256": args.expect_state}
        if action == "propose":
            body["proposal"] = parse_json(read_selected(args.proposal, 65536))
        else:
            body.update(approve=args.approve, note=args.note)
        emit(cases.update(args.draft_id, action, body))
    return 0
