import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from app import Handler
from tests.test_phase1 import INTENT, MANDATE, PAYLOAD, QUOTE, RECEIPT


class QuietHandler(Handler):
    def log_message(self, *args):
        pass


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = app.DB
        app.DB = Path(cls.tmp.name) / "http.db"
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        app.DB = cls.old
        cls.tmp.cleanup()

    def call(self, path, data=None):
        request = Request(
            self.base + path, data=json.dumps(data).encode() if data is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request, timeout=3) as response:
            return json.load(response)

    def assert_bad_request(self, path, data, message=None):
        with self.assertRaises(HTTPError) as error:
            self.call(path, data)
        with error.exception as response:
            self.assertEqual(response.code, 400)
            if message:
                self.assertIn(message, json.load(response)["error"])

    def test_static(self):
        for path, marker in [
            ("/", "FinTrace"), ("/app.js", "render"), ("/style.css", "--accent"),
            ("/samples/gateway.csv", "expected_credit"), ("/samples/approved-intent.csv", "max_debit"),
            ("/favicon.svg", "<svg"),
        ]:
            with urlopen(self.base + path, timeout=3) as response:
                self.assertIn(marker, response.read().decode())

    def test_all_scenarios_and_history(self):
        config = self.call("/api/config")
        original = {"late", "short", "unknown", "blocked", "normal", "fee", "outage", "recipient"}
        self.assertEqual(set(config["scenarios"]), original | {"presubmit"})
        self.assertEqual(len(original & config["scenarios"].keys()), 8)
        for key in config["scenarios"]:
            result = self.call("/api/simulate", {**PAYLOAD, "scenario": key, "request_key": "http-" + key})
            self.assertEqual(result["scenario"], key)
            self.assertTrue(result["audit"])
            self.assertIn("recommendation", result)
        self.assertGreaterEqual(len(self.call("/api/history")), 9)

    def test_standalone_endpoints(self):
        self.assertEqual(self.call("/api/authorize", {
            "intent": INTENT, "request": {"recipient": "Other", "amount": 100000},
        })["status"], "blocked")
        self.assertEqual(self.call("/api/route", {
            "intent": INTENT, "providers": self.call("/api/config")["providers"],
        })["selected"], "A")
        root = Path(__file__).resolve().parents[1]
        result = self.call("/api/reconcile", {
            "gateway_csv": (root / "samples/gateway.csv").read_text(),
            "bank_csv": (root / "samples/settlement.csv").read_text(),
            "intent_csv": (root / "samples/approved-intent.csv").read_text(),
        })
        self.assertEqual(result["summary"]["exceptions"], 5)

    def test_bad_payload(self):
        self.assert_bad_request("/api/simulate", {"scenario": "unknown"})

    def test_http_validates_money_and_keys(self):
        for value in (None, "", " ", False, 0, [], "bad/key"):
            self.assert_bad_request("/api/simulate", {**PAYLOAD, "request_key": value}, "Invalid request key")
        for value in (float("nan"), float("inf"), -1, 1.5):
            self.assert_bad_request("/api/simulate", {**PAYLOAD, "amount": value})
        self.assert_bad_request("/api/simulate", {**PAYLOAD, "request_amount": None})
        self.assert_bad_request("/api/authorize", {
            "intent": INTENT, "request": {"recipient": "Other", "amount": 1.5},
        })
        self.assert_bad_request("/api/reconcile", {
            "gateway_csv": QUOTE, "bank_csv": RECEIPT.replace("1012", "1012.000000000000000000000001"),
        }, "two decimals")

    def test_http_preserves_expected_observed_and_approval_separately(self):
        payload = {"gateway_csv": QUOTE, "bank_csv": RECEIPT.replace(",12,", ",48,")}
        result = self.call("/api/reconcile", payload)["rows"][0]
        self.assertEqual((result["financial"], result["intent_status"]), ("matched", "unverified"))
        payload["intent_csv"] = MANDATE
        result = self.call("/api/reconcile", payload)["rows"][0]
        self.assertEqual((result["financial"], result["intent_status"]), ("matched", "violated"))
        self.assertEqual(result["expected"]["debit"], 101200)
        self.assertEqual(result["observed"]["hours"], 48)
        self.assertEqual(result["approved_intent"]["deadline"], 24)

    def test_http_retries_return_one_record_and_conflicts_fail(self):
        payload = {**PAYLOAD, "request_key": "http-confirmation-lost"}
        first, second = (self.call("/api/simulate", payload) for _ in range(2))
        self.assertEqual(first["run_id"], second["run_id"])
        self.assertTrue(second["reused"])
        self.assert_bad_request("/api/simulate", {**payload, "deadline": 25}, "different input")
        self.assert_bad_request("/api/simulate", {**payload, "new_field": 1}, "Unknown simulation fields")
        history = self.call("/api/history")
        self.assertEqual(sum(row["request_key"] == payload["request_key"] for row in history), 1)

    def test_concurrent_http_retries_create_one_history_row(self):
        payload = {**PAYLOAD, "request_key": "http-concurrent-duplicate"}
        start = threading.Barrier(6)

        def submit():
            start.wait(timeout=5)
            return self.call("/api/simulate", payload)

        with ThreadPoolExecutor(max_workers=6) as pool:
            requests = [pool.submit(submit) for _ in range(6)]
            results = [request.result(timeout=8) for request in requests]
        self.assertEqual(len({result["run_id"] for result in results}), 1)
        self.assertEqual(sum(not result["reused"] for result in results), 1)
        self.assertEqual(sum(row["request_key"] == payload["request_key"] for row in self.call("/api/history")), 1)
