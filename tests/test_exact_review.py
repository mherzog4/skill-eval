"""Exact numeric evidence through the real loopback HTTP transport; no models."""

import http.client
import json
import threading
import unittest
from contextlib import contextmanager

from skill_eval.comparison import ComparisonReview
from skill_eval.core import Store
from skill_eval.repeat import RepeatReview
from skill_eval.replay import ReplayReview
from skill_eval.review import create_server
from tests import test_repeat

NUMBERS = {"large": 9007199254740993, "negative": -9007199254740993,
           "negative_zero": -0.0, "integer_float": 1.0, "small": 5e-324,
           "fraction": 1.2345678901234567, "nested": [{"value": 9007199254740993}]}
CHECK = {"id": "exact", "kind": "json_equals", "path": [], "value": NUMBERS}


def formatted(value):
    return json.dumps(value, indent=2, ensure_ascii=True)


@contextmanager
def running(**kwargs):
    with create_server(None, None, **kwargs) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=2)


def request(origin, path, body=None, token=None, *, exact=True):
    headers = {} if token is None else {"Origin": origin, "X-Review-Token": token}
    if exact:
        headers["X-Review-Display"] = "exact"
    raw = None if body is None else json.dumps(body).encode()
    if raw is not None:
        headers["Content-Type"] = "application/json"
    connection = http.client.HTTPConnection(origin.removeprefix("http://"), timeout=5)
    try:
        connection.request("GET" if raw is None else "POST", path, raw, headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


@contextmanager
def exact_fixture():
    class Fixture(test_repeat.RepeatTests):
        def proposal(self, **changes):
            return super().proposal(check=CHECK, correct_result={
                "case_id": "case-1", "status": "ok", "output": json.dumps(NUMBERS),
                "metadata": {"nested": [NUMBERS]}}, **changes)

    fixture = Fixture()
    fixture.setUp()
    try:
        schedule, _pair, old = fixture.repeated()
        new = fixture.cli("replay", "show", "new")
        for plan in (old, new):
            sha = plan["plan_sha256"]
            status, out, error = fixture.execute(plan, json.dumps(NUMBERS), "ok",
                                                "--trust-plan", sha, "--approve-cost", sha)
            assert status == 0, out + error
        status, out, error = fixture.run_repeat(schedule, old)
        assert status == 1, out + error
        store = Store(fixture.store)
        yield fixture, {"replay": ReplayReview(store, plan_id="old"),
                        "comparison": ComparisonReview(store, "change"),
                        "repeat": RepeatReview(store, "study")}
    finally:
        fixture.doCleanups()


class ExactReviewTests(unittest.TestCase):
    def test_approved_evidence_and_decision_remain_exact_over_http(self):
        with exact_fixture() as (fixture, reviews):
            files = {path: path.read_bytes() for path in fixture.store.rglob("*") if path.is_file()}
            for mode, review in reviews.items():
                with self.subTest(mode=mode), running(**{mode: review}) as origin:
                    original = review.view()
                    status, data = request(origin, "/api/" + mode)
                    self.assertEqual(status, 200)
                    self.assertEqual({k: v for k, v in data.items() if k not in ("display", "token")}, original)
                    self.assertNotIn("display", review.view())
                    self.assertEqual(request(origin, "/api/" + mode, exact=False)[1], {**original, "token": data["token"]})
                    display = data["display"]
                    if mode == "replay":
                        self.assertEqual(display["evidence"], formatted(original))
                    elif mode == "comparison":
                        provenance = json.loads(display["provenance"])
                        self.assertEqual(provenance["task_input"]["checks"], [CHECK])
                        self.assertIn('"large": 9007199254740993', display["provenance"])
                        self.assertEqual(display["old-output"], json.dumps(NUMBERS))
                        self.assertEqual(display["old-checks"], formatted({
                            "automatic": original["artifacts"]["old"]["evaluation"], "first_failure": None}))
                    else:
                        self.assertEqual(display["results"], [formatted(row) for row in original["results"]])
                        self.assertEqual(display["outputs"][0], "correct answer")
                    joined = "\n".join(value for value in display.values() if isinstance(value, str))
                    if mode != "repeat":
                        for literal in ('9007199254740993', '-9007199254740993', '-0.0', '1.0', '5e-324'):
                            self.assertIn(literal, joined)
                    self.assertEqual(request(origin, "/api/" + mode)[1], data)
            self.assertEqual({path: path.read_bytes() for path in files}, files)
            review = reviews["comparison"]
            with running(comparison=review) as origin:
                _, data = request(origin, "/api/comparison")
                body = {"state_sha256": data["state_sha256"], "choice": "defer", "note": "Keep exact approved evidence."}
                self.assertEqual(request(origin, "/api/comparison/decision", body)[0], 403)
                self.assertEqual(request(origin, "/api/comparison/decision", {**body, "state_sha256": "stale"}, data["token"])[0], 409)
                status, saved = request(origin, "/api/comparison/decision", body, data["token"])
                self.assertEqual(status, 200)
                self.assertEqual(saved["display"]["decision"], formatted(saved["decision"]))
                self.assertEqual(saved["display"]["provenance"], data["display"]["provenance"])
                self.assertEqual({k: v for k, v in saved.items() if k != "display"}, review.view())
                self.assertEqual(request(origin, "/api/comparison/decision", body, data["token"])[0], 409)
                self.assertEqual(request(origin, "/api/comparison")[1]["display"], saved["display"])

    def test_nested_numbers_in_all_comparison_and_repeat_panels(self):
        class Review:
            def __init__(self, value):
                self.value = value

            def view(self):
                return self.value

        artifact = {"output": NUMBERS, "evaluation": NUMBERS, "runtime": None,
                    "first_failure": NUMBERS, "activation": NUMBERS,
                    "human_labels": NUMBERS, "provenance": NUMBERS}
        comparison = {**dict.fromkeys(("old", "new", "pair_sha256", "trials", "conditions",
                      "evidence", "execution_approval", "approved_case", "task_input", "comparison", "decision"), NUMBERS),
                      "artifacts": {"old": artifact, "new": artifact}, "warning": "Literal <script> text", "state_sha256": "unchanged"}
        repeat = {**dict.fromkeys(("schedule_sha256", "state", "max_concurrency", "trials", "order",
                  "discovery", "budget", "schedule", "execution_approval", "budget_consumption", "usage",
                  "execution", "counts", "cases", "matched_attempts", "unmatched_attempts", "comparisons"), NUMBERS),
                  "warning": "Read only", "results": [{"artifact": artifact, "metadata": [NUMBERS]}]}
        for mode, original in (("comparison", comparison), ("repeat", repeat)):
            with self.subTest(mode=mode), running(**{mode: Review(original)}) as origin:
                status, data = request(origin, "/api/" + mode)
                self.assertEqual(status, 200)
                self.assertEqual({k: v for k, v in data.items() if k not in ("display", "token")}, original)
                for key, value in data["display"].items():
                    for text in value if isinstance(value, list) else [value]:
                        if key != "warning":
                            self.assertIn('"large": 9007199254740993', text)
                            self.assertIn('"negative": -9007199254740993', text)
                            self.assertIn('"negative_zero": -0.0', text)
                            self.assertIn('"integer_float": 1.0', text)
                            self.assertIn('"small": 5e-324', text)
                self.assertNotIn("display", original)


if __name__ == "__main__":
    unittest.main()
