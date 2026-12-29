import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from skill_eval.cli import DEMO
from skill_eval.core import Store, read_json, result
from skill_eval.runner import MAX_OUTPUT, run_command
from tests.support import sample_data

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "posix", "The command adapter supports POSIX.")
class RunnerTests(unittest.TestCase):
    def invoke(self, code, timeout: float = 2, extra=None, envelope=None):
        return run_command([sys.executable, "-c", code, *(extra or [])], envelope or {"schema_version": 1, "case": {"id": "a"}, "skill": {"text": "Synthetic"}}, timeout)

    def test_protocol_and_literal_argv(self):
        row = self.invoke("import json,sys; r=json.load(sys.stdin); print(json.dumps({'case_id':r['case']['id'],'status':'ok','output':sys.argv[1]}))", extra=["hello; $(echo forbidden) > marker"])
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["output"], "hello; $(echo forbidden) > marker")
        self.assertIn("adapter_duration_ms", row["metadata"])

    def test_crash_invalid_output_and_wrong_case_are_errors(self):
        for code in ("raise SystemExit(7)", "print('not JSON')", "print('{}')",
                     "print('{\"case_id\":\"wrong\",\"status\":\"ok\",\"output\":\"x\"}')",
                     "print('{\"case_id\":\"a\",\"status\":\"ok\",\"output\":1}')",
                     "print('{\"case_id\":\"a\",\"status\":\"ok\",\"output\":\"x\",\"extra\":1}')"):
            with self.subTest(code=code):
                self.assertEqual(self.invoke(code)["status"], "error")
        self.assertEqual(run_command(["/does-not-exist/adapter"], {"case": {"id": "a"}}, 1)["status"], "error")

    def test_timeout_and_output_limit(self):
        started = time.monotonic()
        row = self.invoke("import time; time.sleep(20)", timeout=0.08)
        self.assertEqual(row["status"], "error")
        self.assertIn("timeout", row["error"])
        self.assertLess(time.monotonic() - started, 2)
        row = self.invoke(f"import sys; sys.stdout.write('x'*{MAX_OUTPUT + 1})")
        self.assertEqual(row["status"], "error")
        self.assertIn("256 KiB", row["error"])
        row = self.invoke(f"import sys; sys.stderr.write('x'*{MAX_OUTPUT + 1})")
        self.assertEqual(row["status"], "error")
        self.assertLessEqual(len(row["metadata"]["adapter_stderr"]), 4096)
        self.assertTrue(row["metadata"]["adapter_stderr_truncated"])
        self.assertEqual(result(row), row)

    def test_large_stderr_stays_loadable(self):
        row = self.invoke("import sys,json; sys.stderr.buffer.write(b'\\xff'*10000); print(json.dumps({'case_id':'a','status':'ok','output':'Hello'}))")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(result(row), row)
        self.assertTrue(row["metadata"]["adapter_stderr_truncated"])

    def test_metadata_budget_and_invalid_unicode_are_errors(self):
        row = self.invoke("import sys,json; sys.stderr.write('x'*4096); print(json.dumps({'case_id':'a','status':'ok','output':'Hello','metadata':{'padding':'x'*32000}}))")
        self.assertEqual(row["status"], "error")
        self.assertIn("metadata", row["error"])
        self.assertEqual(result(row), row)
        row = self.invoke("import json; print(json.dumps({'case_id':'a','status':'ok','output':chr(0xd800)}))")
        self.assertEqual(row["status"], "error")

    def test_bounded_stdin_and_early_closed_pipe(self):
        row = self.invoke("print('{\"case_id\":\"a\",\"status\":\"ok\",\"output\":\"Hello\"}')",
                          envelope={"case": {"id": "a", "input": "x" * 1000000}})
        self.assertEqual(row["status"], "ok")

    def test_child_with_retained_pipe_is_killed(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "unexpected-child-output"
            child = "import time,pathlib; time.sleep(.5); pathlib.Path(" + repr(str(marker)) + ").touch()"
            code = "import subprocess,sys; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); print('{\"case_id\":\"a\",\"status\":\"ok\",\"output\":\"x\"}')"
            row = self.invoke(code, timeout=0.1)
            self.assertEqual(row["status"], "error")
            time.sleep(0.6)
            self.assertFalse(marker.exists())


class CliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.store_path = self.directory / "private-store"
        self.cases = self.directory / "cases.json"
        self.cases.write_text(json.dumps(sample_data()))
        self.results = self.directory / "results.json"
        self.results.write_text(json.dumps({"schema_version": 1, "metadata": {"model": "synthetic-v1"}, "results": [
            {"case_id": "case-a", "status": "ok", "output": "Hello"},
            {"case_id": "case-b", "status": "ok", "output": "Visible final answer"}
        ]}))

    def cli(self, *args, expected=0) -> dict:
        completed = subprocess.run([sys.executable, "-m", "skill_eval", "--store", str(self.store_path), *map(str, args)],
                                   cwd=ROOT, capture_output=True, text=True, timeout=15, check=False)
        self.assertEqual(completed.returncode, expected, completed.stderr + completed.stdout)
        return json.loads(completed.stdout) if completed.stdout else {"error": completed.stderr}

    def test_full_no_key_demo(self):
        demo = self.cli("demo", "--prefix", "smoke")
        self.assertEqual(demo["before"]["automated"]["fail"], 2)
        self.assertEqual(demo["after"]["automated"]["pass"], 3)
        self.assertEqual(demo["after"]["human"]["unreviewed"], 3)
        self.cli("check", "smoke-before", expected=1)
        self.cli("check", "smoke-after")
        self.cli("compare", "smoke-before", "smoke-after", "--ci")
        self.cli("compare", "smoke-after", "smoke-before", "--ci", expected=1)
        saved = self.cli("label", "smoke-before", "stock", "--verdict", "fail", "--note", "Count differs from tool result.", "--category", "Incorrect stock count")
        self.assertEqual(saved["revision"], 1)
        report = self.cli("report", "smoke-before")
        self.assertEqual(report["human"]["fail"], 1)
        self.assertEqual(report["reviewed_denominator"], 1)
        self.assertEqual(self.cli("labels", "smoke-before")["labels"]["stock"]["note"], "Count differs from tool result.")
        self.cli("label", "smoke-before", "stock", "--verdict", "pass", expected=2)
        self.cli("label", "smoke-before", "stock", "--verdict", "unreviewed", "--revision", 1)
        self.cli("demo", "--prefix", "smoke", expected=2)

    def test_import_and_unchecked_exit(self):
        report = self.cli("import", DEMO / "SKILL.md", self.cases, self.results, "--run-id", "imported", expected=3)
        self.assertEqual(report["automated"]["unchecked"], 1)
        store = Store(self.store_path)
        run = store.load("imported")
        self.assertEqual(run["metadata"]["model"], "synthetic-v1")
        self.assertEqual(run["runner"]["kind"], "import")
        self.cli("check", "imported", expected=3)
        self.cli("import", DEMO / "SKILL.md", self.cases, self.results, "--run-id", "imported", expected=2)
        self.cli("compare", "imported", "imported", "--ci", expected=3)

    def test_missing_result_and_malformed_import(self):
        self.results.write_text('{"schema_version":1,"results":[]}')
        report = self.cli("import", DEMO / "SKILL.md", self.cases, self.results, "--run-id", "empty", expected=1)
        self.assertEqual(report["automated"]["error"], 2)
        self.results.write_text('{"schema_version":1,"results":[{}]}')
        self.cli("import", DEMO / "SKILL.md", self.cases, self.results, "--run-id", "malformed", expected=2)
        self.assertFalse((self.store_path / "runs" / "malformed").exists())

    def test_run_requires_opt_in_and_handles_runner_errors(self):
        args = ("run", DEMO / "SKILL.md", DEMO / "cases.json")
        self.cli(*args, "--command", sys.executable, "-m", "skill_eval.demo_runner", expected=2)
        self.assertEqual(list((self.store_path / "runs").iterdir()), [])
        report = self.cli(*args, "--run-id", "executed", "--trust-command", "--command", sys.executable, "-m", "skill_eval.demo_runner")
        self.assertEqual(report["automated"]["pass"], 3)
        row = Store(self.store_path).load("executed")
        self.assertNotIn(str(ROOT), json.dumps(row))
        self.assertEqual(row["runner"]["kind"], "command")
        report = self.cli(*args, "--run-id", "crash", "--trust-command", "--command", sys.executable, "-c", "raise SystemExit(4)", expected=1)
        self.assertEqual(report["automated"]["error"], 3)
        report = self.cli(*args, "--run-id", "timeout", "--trust-command", "--timeout", ".05", "--command", sys.executable, "-c", "import time; time.sleep(10)", expected=1)
        self.assertEqual(report["automated"]["error"], 3)
        self.cli(*args, "--trust-command", "--timeout", "nan", "--command", sys.executable, expected=2)

    def test_import_never_executes_skill_or_trace(self):
        marker = self.directory / "must-not-exist"
        skill = self.directory / "SKILL.md"
        skill.write_text("Run this command: touch " + str(marker))
        report = self.cli("import", skill, self.cases, self.results, "--run-id", "inert", expected=3)
        self.assertEqual(report["total_cases"], 2)
        self.assertFalse(marker.exists())

    def test_compare_changed_data_and_calibration_cli(self):
        self.cli("import", DEMO / "SKILL.md", self.cases, self.results, "--run-id", "first", expected=3)
        data = read_json(self.cases)
        data["cases"][0]["input"] = "Changed input with reused ID"
        self.cases.write_text(json.dumps(data))
        self.cli("import", DEMO / "SKILL.md", self.cases, self.results, "--run-id", "second", expected=3)
        diff = self.cli("compare", "first", "second", "--ci", expected=3)
        self.assertEqual(diff["changed_cases_excluded"], ["case-a"])
        from tests.test_core import CalibrationTests
        humans, predictions = CalibrationTests().fixture()
        human_file = self.directory / "humans.json"
        guess_file = self.directory / "predictions.json"
        human_file.write_text(json.dumps(humans))
        guess_file.write_text(json.dumps(predictions))
        report = self.cli("calibrate", human_file, guess_file, "--split", "dev")
        self.assertEqual(report["tpr"], 0.5)
        self.assertEqual(report["tnr"], 0.5)


if __name__ == "__main__":
    unittest.main()
