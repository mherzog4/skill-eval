import http.client
import json
import tempfile
import threading
import unittest
from typing import Any

from skill_eval.core import Store
from skill_eval.review import create_server
from tests.support import label_payload, make_run


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(self.tmp.name)
        self.saved_run = make_run(self.store, outputs={"case-a": '<script>window.injected=true</script><img src="https://invalid.test/track"> Hello', "case-b": "x"})
        self.server = create_server(self.store, self.saved_run)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.token = self.request("GET", "/api/run")[2]["token"]

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, body=None, headers=None) -> tuple[int, dict, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            raw = response.read()
            content = json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw.decode()
            return response.status, dict(response.getheaders()), content
        finally:
            connection.close()

    def post(self, payload=None, headers=None, path="/api/label"):
        return self.request("POST", path, json.dumps(payload if payload is not None else {"case_id": "case-a", "label": label_payload()}),
                            headers if headers is not None else {"Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": self.token})

    def test_loopback_and_fixed_routes(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ("/", "/app.js", "/style.css", "/api/run"):
            status, headers, _ = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        for path in ("/../run.json", "/%2e%2e/run.json", "/api/run?file=secret", "/api/execute", "/api/run/other", "/reviews.sqlite3"):
            self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.post(path="/api/execute")[0], 404)

    def test_dns_rebinding_and_cross_origin_reads_are_rejected(self):
        for headers in ({"Host": "attacker.invalid"}, {"Host": f"localhost:{self.server.server_port}"},
                        {"Origin": "https://attacker.invalid"}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.request("GET", "/api/run", headers=headers)[0], 403)

    def test_cross_origin_mutations_need_origin_and_token(self):
        good = {"Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": self.token}
        for headers in ({}, {**good, "Origin": "https://attacker.invalid"}, {**good, "Origin": "null"},
                        {k: v for k, v in good.items() if k != "Origin"},
                        {**good, "X-Review-Token": "wrong"}, {**good, "X-Review-Token": "é"}, {k: v for k, v in good.items() if k != "X-Review-Token"},
                        {**good, "Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.post(headers=headers)[0], 403)
        self.assertEqual(self.store.labels(self.saved_run), {})

    def test_duplicate_host_is_rejected(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.putrequest("GET", "/api/run", skip_host=True)
            connection.putheader("Host", f"127.0.0.1:{self.server.server_port}")
            connection.putheader("Host", "attacker.invalid")
            connection.endheaders()
            response = connection.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
        finally:
            connection.close()

    def test_label_persistence_conflict_and_defer(self):
        status, _, saved = self.post()
        self.assertEqual(status, 200)
        self.assertEqual(saved["revision"], 1)
        self.assertEqual(self.post()[0], 409)
        loaded = self.request("GET", "/api/run")[2]
        self.assertEqual(loaded["labels"]["case-a"]["verdict"], "fail")
        status, _, saved = self.post({"case_id": "case-a", "label": label_payload(None, revision=1, note="Review later.")})
        self.assertEqual(status, 200)
        self.assertIsNone(saved["verdict"])
        self.assertEqual(Store(self.tmp.name).labels(self.saved_run)["case-a"]["note"], "Review later.")
        self.assertNotIn("case-b", loaded["labels"])

    def test_invalid_payloads_do_not_change_labels(self):
        self.assertEqual(self.post()[0], 200)
        before = self.store.labels(self.saved_run)
        for payload in ([], {}, {"case_id": "../escape", "label": label_payload(revision=1)},
                        {"case_id": "unknown", "label": label_payload(revision=1)},
                        {"case_id": "case-a", "label": {**label_payload(revision=1), "code": "not accepted"}},
                        {"case_id": "case-a", "label": label_payload(revision=1, note="x" * 9000)},
                        {"case_id": ["case-a"], "label": label_payload(revision=1)}):
            self.assertEqual(self.post(payload)[0], 400)
        self.assertEqual(self.store.labels(self.saved_run), before)

    def test_request_body_boundaries(self):
        good = {"Content-Type": "application/json", "Origin": self.origin, "X-Review-Token": self.token}
        for body, headers in (("{}", {**good, "Content-Type": "text/plain"}),
                              ("{}", {**good, "Content-Length": "65537"}),
                              ("{}", {**good, "Transfer-Encoding": "chunked"}),
                              ('{"x":1,"x":2}', good), ("not JSON", good)):
            self.assertEqual(self.request("POST", "/api/label", body, headers)[0], 400)
        self.assertEqual(self.store.labels(self.saved_run), {})

    def test_untrusted_content_is_data_not_page_markup(self):
        status, _, html = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertNotIn("window.injected", html)
        _, _, script = self.request("GET", "/app.js")
        self.assertIn("textContent", script)
        self.assertNotIn("innerHTML", script)
        self.assertIn("window.injected", self.request("GET", "/api/run")[2]["run"]["records"][0]["result"]["output"])


if __name__ == "__main__":
    unittest.main()
