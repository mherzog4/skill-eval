"""Small synthetic fixtures for tests."""

from copy import deepcopy

from skill_eval.cli import DEMO
from skill_eval.core import build_run, dataset, result, skill_snapshot


def sample_data():
    return dataset({"schema_version": 1, "sampling": "synthetic", "cases": [
        {"id": "case-a", "input": "A synthetic request", "source": "synthetic",
         "metadata": {"locale": "en", "tags": ["short", "text"]},
         "checks": [{"id": "greeting", "kind": "contains", "text": "Hello"}]},
        {"id": "case-b", "input": {"item": "paper lantern"}, "source": "synthetic",
         "metadata": {"locale": "fr", "segment": {"name": "trial"}}, "checks": []}
    ]})


def make_run(store, run_id="sample", data=None, outputs=None):
    data = deepcopy(data or sample_data())
    outputs = outputs or {"case-a": "Hello", "case-b": "No checks for this case."}
    rows = {case_id: result({"case_id": case_id, "status": "ok", "output": output}) for case_id, output in outputs.items()}
    run = build_run(run_id, skill_snapshot(DEMO / "SKILL.md"), data, rows, {"kind": "import"}, {"model": "synthetic"})
    store.reserve(run_id)
    store.save(run)
    return run


def label_payload(verdict: str | None = "fail", revision=0, note="First visible failure.", categories=None):
    return {"verdict": verdict, "revision": revision, "note": note,
            "categories": categories if categories is not None else (["Observed mismatch"] if verdict == "fail" else [])}
