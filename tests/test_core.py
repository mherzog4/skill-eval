import hashlib
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from skill_eval.core import (
    Conflict,
    Invalid,
    Store,
    calibrate,
    compare,
    dataset,
    evaluate,
    fingerprint,
    imported,
    parse_json,
    result,
    skill_snapshot,
    summarize,
)
from tests.support import label_payload, make_run, sample_data


class SchemaTests(unittest.TestCase):
    def test_case_boundary(self):
        for edit in (
            lambda d: d["cases"].append(deepcopy(d["cases"][0])),
            lambda d: d["cases"][0].update(id="../escape"),
            lambda d: d["cases"][0].update(id="a/b"),
            lambda d: d["cases"][0].update(source="unknown"),
            lambda d: d["cases"][0].update(source="real"),
            lambda d: d["cases"][0].update(metadata=[]),
            lambda d: d["cases"][0].update(checks=[{"id": "x", "kind": "eval", "code": "bad"}]),
            lambda d: d["cases"][0]["checks"][0].update(text=""),
            lambda d: d.update(sampling="randomly-invented"),
            lambda d: d.update(schema_version=True),
            lambda d: d.update(cases=[]),
            lambda d: d.update(extra="not accepted"),
        ):
            value = sample_data()
            edit(value)
            with self.subTest(value=value), self.assertRaises(Invalid):
                dataset(value)

    def test_strict_json(self):
        for raw in ('{"a":1,"a":2}', '{"x":NaN}', '{"x":Infinity}', '{"x":1e999}', '[', b'\xff', '[' * 2000):
            with self.subTest(raw=str(raw)[:50]), self.assertRaises(Invalid):
                parse_json(raw)

    def test_result_boundary(self):
        for row in (
            {"case_id": "a", "status": "ok"},
            {"case_id": "a", "status": "error"},
            {"case_id": "a", "status": "pass", "output": "x"},
            {"case_id": "../a", "status": "ok", "output": "x"},
            {"case_id": "a", "status": "ok", "output": 42},
            {"case_id": "a", "status": "ok", "output": "\ud800"},
            {"case_id": "a", "status": "ok", "output": "x", "reasoning": "not accepted"},
            {"case_id": "a", "status": "ok", "output": "x", "steps": [{"kind": "hidden", "content": "not accepted"}]},
            {"case_id": "a", "status": "ok", "output": "x", "error": "conflict"},
        ):
            with self.subTest(row=row), self.assertRaises(Invalid):
                result(row)

    def test_import_missing_duplicate_unknown(self):
        cases = sample_data()["cases"]
        rows, meta = imported({"schema_version": 1, "metadata": {"model": "fixture"}, "results": []}, cases)
        self.assertEqual(rows, {})
        self.assertEqual(meta["model"], "fixture")
        row = {"case_id": "case-a", "status": "ok", "output": "Hello"}
        for values in ([row, row], [{**row, "case_id": "unknown"}]):
            with self.assertRaises(Invalid):
                imported({"schema_version": 1, "results": values}, cases)

    def test_snapshot_file_folder_assets_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            main = folder / "SKILL.md"
            main.write_text("Synthetic instruction", encoding="utf-8")
            asset = folder / "asset.txt"
            asset.write_text("one", encoding="utf-8")
            first = skill_snapshot(folder, "v1")
            asset.write_text("two", encoding="utf-8")
            second = skill_snapshot(folder)
            self.assertEqual(first["sha256"], second["sha256"])
            self.assertNotEqual(first["snapshot_sha256"], second["snapshot_sha256"])
            self.assertEqual(len(skill_snapshot(main)["files_sha256"]), 1)
            (folder / "link").symlink_to(main)
            with self.assertRaises(Invalid):
                skill_snapshot(folder)


class EvaluationTests(unittest.TestCase):
    def check(self, check, output="Hello", steps=None, status="ok"):
        case = {"checks": [check]}
        row = {"status": status, "output": output, "steps": steps or []}
        return evaluate(case, row)["status"]

    def test_text_criteria(self):
        self.assertEqual(self.check({"id": "x", "kind": "contains", "text": "Hello"}), "pass")
        self.assertEqual(self.check({"id": "x", "kind": "contains", "text": "hello"}), "fail")
        self.assertEqual(self.check({"id": "x", "kind": "not_contains", "text": "absent"}), "pass")
        self.assertEqual(self.check({"id": "x", "kind": "not_contains", "text": "Hello"}), "fail")

    def test_json_criterion_including_type(self):
        check = {"id": "x", "kind": "json_equals", "path": ["items", 0, "n"], "value": 1}
        self.assertEqual(self.check(check, '{"items":[{"n":1}]}'), "pass")
        for output in ('not JSON', '{}', '{"items":[]}', '{"items":[{"n":true}]}', '{"items":[{"n":"1"}]}'):
            self.assertEqual(self.check(check, output), "fail")
        self.assertEqual(self.check({**check, "path": [], "value": {"a": 1, "b": 2}}, '{"b":2,"a":1}'), "pass")

    def test_visible_tool_criterion(self):
        check = {"id": "x", "kind": "tool_called", "tool": "inventory", "arguments": {"item": "lantern"}}
        step = {"kind": "tool", "tool": "inventory", "arguments": {"item": "lantern"}, "result": {"stock": 4}}
        self.assertEqual(self.check(check, steps=[step]), "pass")
        self.assertEqual(self.check(check, steps=[{**step, "arguments": {"item": "other"}}]), "fail")
        self.assertEqual(self.check(check, steps=[{**step, "error": "Unavailable"}]), "fail")
        self.assertEqual(self.check(check), "fail")

    def test_errors_and_unchecked_are_not_passes(self):
        check = {"id": "x", "kind": "contains", "text": "Hello"}
        self.assertEqual(self.check(check, status="error"), "error")
        self.assertEqual(self.check({"id": "x", "kind": "unknown"}), "error")
        self.assertEqual(evaluate({"checks": []}, {"status": "ok"})["status"], "unchecked")
        self.assertEqual(evaluate({"checks": []}, {"status": "error"})["status"], "error")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.saved_run = make_run(self.store)

    def test_oversized_run_never_publishes_artifact(self):
        run = deepcopy(self.saved_run)
        run["run_id"] = "oversized"
        run["records"][0]["result"]["output"] = "Hello " + "x" * 2000
        self.store.reserve("oversized")
        with patch("skill_eval.core.MAX_FILE", 512), self.assertRaises(Invalid):
            self.store.save(run)
        self.assertFalse((self.store.runs / "oversized" / "run.json").exists())

    def test_round_trip_and_no_clobber(self):
        self.assertEqual(self.store.load("sample"), self.saved_run)
        with self.assertRaises(Invalid):
            self.store.reserve("sample")
        with self.assertRaises(Invalid):
            self.store.save(self.saved_run)
        for value in ("../escape", "a/b", "", "/escape"):
            with self.assertRaises(Invalid):
                self.store.load(value)

    def test_missing_results_are_errors(self):
        run = make_run(self.store, "partial", outputs={"case-a": "Hello"})
        self.assertEqual(run["records"][1]["evaluation"]["status"], "error")

    def test_artifact_integrity(self):
        file = self.store.runs / "sample" / "run.json"
        changed = deepcopy(self.saved_run)
        changed["dataset"]["cases"][0]["input"] = "Changed data"
        file.write_text(json.dumps(changed))
        with self.assertRaises(Invalid):
            self.store.load("sample")
        changed = deepcopy(self.saved_run)
        changed["records"][0]["evaluation"]["status"] = "fail"
        file.write_text(json.dumps(changed))
        with self.assertRaises(Invalid):
            self.store.load("sample")

    def test_invalid_provenance_never_loads(self):
        file = self.store.runs / "sample" / "run.json"
        for edit in (
            lambda r: r.update(skill=None),
            lambda r: r.update(runner=[]),
            lambda r: r.update(metadata=[]),
            lambda r: r.update(created_at="not a time"),
            lambda r: r.update(created_at="2025-01-01T12:00:00"),
            lambda r: r["skill"].update(text="Altered skill"),
            lambda r: r["skill"].update(snapshot_sha256="0" * 64),
            lambda r: r["runner"].update(kind="unknown"),
        ):
            changed = deepcopy(self.saved_run)
            edit(changed)
            file.write_text(json.dumps(changed))
            with self.assertRaises(Invalid):
                self.store.load("sample")

    def test_symlinks_cannot_read_other_artifacts(self):
        (self.store.runs / "linked").symlink_to(self.store.runs / "sample", target_is_directory=True)
        with self.assertRaises(Invalid):
            self.store.load("linked")
        (self.store.root / "reviews.sqlite3").symlink_to(self.store.runs / "sample" / "run.json")
        with self.assertRaises(Invalid):
            self.store.labels(self.saved_run)

    def test_persistence_conflict_and_defer(self):
        saved = self.store.label(self.saved_run, "case-a", label_payload())
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(Store(self.tmp.name).labels(self.saved_run)["case-a"], saved)
        with self.assertRaises(Conflict):
            self.store.label(self.saved_run, "case-a", label_payload(verdict="pass"))
        self.assertEqual(self.store.labels(self.saved_run)["case-a"]["verdict"], "fail")
        self.store.label(self.saved_run, "case-a", label_payload(verdict=None, revision=1, note="Return later."))
        report = summarize(self.saved_run, self.store.labels(self.saved_run))
        self.assertEqual(report["human"]["unreviewed"], 2)
        self.assertEqual(report["reviewed_denominator"], 0)
        self.assertEqual(self.store.labels(self.saved_run)["case-a"]["note"], "Return later.")

    def test_label_validation_preserves_old_value(self):
        old = self.store.label(self.saved_run, "case-a", label_payload())
        invalids = [label_payload(verdict="pass", revision=1, categories=["Only failures"]),
                    label_payload(revision=1, categories=["Same", "Same"]),
                    label_payload(revision=1, note="x" * 8001), label_payload(revision=True)]
        for payload in invalids:
            with self.assertRaises(Invalid):
                self.store.label(self.saved_run, "case-a", payload)
            self.assertEqual(self.store.labels(self.saved_run)["case-a"], old)
        changed = deepcopy(self.saved_run)
        changed["created_at"] = "Changed artifact"
        with self.assertRaises(Invalid):
            self.store.labels(changed)

    def test_concurrent_edits_have_one_winner(self):
        def attempt(_):
            try:
                self.store.label(self.saved_run, "case-a", label_payload())
                return "saved"
            except Conflict:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(attempt, range(2)))
        self.assertCountEqual(outcomes, ["saved", "conflict"])

    def test_report_denominators_categories_and_arbitrary_slices(self):
        self.store.label(self.saved_run, "case-a", label_payload(categories=["Mismatch", "Missing detail"]))
        report = summarize(self.saved_run, self.store.labels(self.saved_run))
        self.assertEqual(report["automated"], {"pass": 1, "fail": 0, "error": 0, "unchecked": 1})
        self.assertEqual(report["human"], {"pass": 0, "fail": 1, "unreviewed": 1})
        self.assertEqual(report["failure_categories"]["Mismatch"], {"count": 1, "human_fail_denominator": 1})
        self.assertEqual(report["criteria"]["greeting"]["denominator"], 1)
        self.assertTrue(any(s["field"] == "metadata.tags" and s["value"] == ["short", "text"] for s in report["slices"]))

    def test_compare_only_identical_case_content(self):
        bad = make_run(self.store, "bad", outputs={"case-a": "Wrong", "case-b": "No checks"})
        diff = compare(self.saved_run, bad)
        self.assertEqual(diff["regressions"], ["case-a"])
        self.assertEqual(compare(bad, self.saved_run)["improvements"], ["case-a"])
        for field, value in (("input", "New request"), ("checks", []), ("metadata", {"locale": "de"})):
            data = sample_data()
            data["cases"][0][field] = value
            changed = make_run(self.store, "changed-" + field, data=data)
            diff = compare(self.saved_run, changed)
            self.assertEqual(diff["changed_cases_excluded"], ["case-a"])
            self.assertEqual(diff["matched_denominator"], 1)
            self.assertTrue(diff["dataset_changed"])
        data = sample_data()
        data["cases"].pop()
        reduced = make_run(self.store, "reduced", data=data)
        self.assertEqual(compare(self.saved_run, reduced)["only_before"], ["case-b"])


class CalibrationTests(unittest.TestCase):
    def fixture(self):
        labels = [{"case_id": name, "case_sha256": fingerprint({"input": name}), "split": split, "verdict": verdict}
                  for name, split, verdict in (("a", "dev", "pass"), ("b", "dev", "pass"), ("c", "dev", "fail"),
                                               ("d", "dev", "fail"), ("missing", "dev", "fail"), ("error", "dev", "pass"),
                                               ("unchecked", "dev", "fail"), ("train", "train", "pass"), ("test", "test", "pass"))]
        guesses = {"a": "pass", "b": "fail", "c": "fail", "d": "pass", "error": "error", "unchecked": "unchecked", "test": "pass"}
        humans = {"schema_version": 1, "criterion": "specific-criterion", "labels": labels}
        predictions = {"schema_version": 1, "criterion": "specific-criterion", "judge": "synthetic-v1",
                       "prompt_sha256": hashlib.sha256(b"Synthetic rubric").hexdigest(),
                       "predictions": [{"case_id": label["case_id"], "case_sha256": label["case_sha256"], "verdict": guesses[label["case_id"]]}
                                       for label in labels if label["case_id"] in guesses]}
        return humans, predictions

    def test_confusion_rates_and_disagreements(self):
        humans, predictions = self.fixture()
        report = calibrate(humans, predictions, "dev")
        self.assertEqual(report["confusion"], {"true_pass": 1, "false_fail": 1, "true_fail": 1, "false_pass": 1})
        self.assertEqual((report["tpr"], report["tnr"]), (0.5, 0.5))
        self.assertEqual(report["paired_denominator"], 4)
        self.assertEqual(report["selected_humans"], 7)
        self.assertEqual(len(report["disagreements"]), 2)
        self.assertEqual(report["missing_predictions"], ["missing"])
        self.assertEqual(report["errors"], ["error"])
        self.assertEqual(report["unchecked"], ["unchecked"])
        self.assertEqual(report["status"], "unvalidated_diagnostic")

    def test_missing_class_is_undefined_and_splits_stay_separate(self):
        humans, predictions = self.fixture()
        report = calibrate(humans, predictions, "test")
        self.assertEqual(report["tpr"], 1)
        self.assertIsNone(report["tnr"])
        self.assertEqual(report["human_fail_denominator"], 0)
        self.assertEqual(report["paired_denominator"], 1)
        self.assertEqual(calibrate(humans, predictions, "train")["paired_denominator"], 0)

    def test_reject_leakage_mismatches_and_invalid_judgments(self):
        for edit in (
            lambda h, p: h["labels"].append({**h["labels"][0], "split": "test"}),
            lambda h, p: h["labels"][1].update(case_sha256=h["labels"][0]["case_sha256"]),
            lambda h, p: p["predictions"][0].update(case_sha256="0" * 64),
            lambda h, p: p["predictions"][0].update(verdict=100),
            lambda h, p: p.update(criterion="different"),
            lambda h, p: p.update(prompt_sha256="unknown"),
            lambda h, p: p["predictions"].append(p["predictions"][0]),
        ):
            humans, predictions = self.fixture()
            edit(humans, predictions)
            with self.assertRaises(Invalid):
                calibrate(humans, predictions, "dev")


if __name__ == "__main__":
    unittest.main()
