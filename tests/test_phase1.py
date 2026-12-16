"""Regression coverage for the Phase 1 payment and audit contracts."""
import hashlib
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import app
from engine import simulate
from payreconcile import paise, reconcile_csv
from payroute import candidates
from spendcontrol import authorize

GATEWAY = "reference,recipient,expected_credit,expected_debit,principal,fee,tax\n"
SETTLEMENT = "reference,recipient,credit,debit,settlement_hours,principal,fee,tax\n"
APPROVAL = "reference,recipient,amount,max_debit,deadline_hours\n"
QUOTE = GATEWAY + "R,Supplier One,1000,1012,1000,10,2\n"
RECEIPT = SETTLEMENT + "R,Supplier One,1000,1012,12,1000,10,2\n"
MANDATE = APPROVAL + "R,Supplier One,1000,1020,24\n"
INTENT = {"recipient": "Supplier One", "amount": 100000, "max_debit": 102000, "deadline": 24}
PAYLOAD = {"scenario": "late", "amount": 100000, "max_debit": 102000, "deadline": 24}


class EvidenceTests(unittest.TestCase):
    def row(self, quote=QUOTE, receipt=RECEIPT, approval=MANDATE):
        result = reconcile_csv(quote, receipt, approval)
        self.assertEqual(result["summary"]["total"], 1)
        return result["rows"][0]

    def test_debit_below_credit_is_contradictory_with_matching_files(self):
        quote = GATEWAY + "R,Supplier One,1000,900,1000,0,0\n"
        receipt = SETTLEMENT + "R,Supplier One,1000,900,12,1000,0,0\n"
        row = self.row(quote, receipt)
        self.assertEqual(row["financial"], "mismatch")
        self.assertEqual(row["intent_status"], "unverified")
        self.assertTrue(any("debit is below beneficiary credit" in issue for issue in row["issues"]))
        legacy_quote = "reference,recipient,expected_credit,expected_debit,max_debit,deadline_hours\nR,Supplier One,1000,900,1020,24\n"
        legacy_receipt = "reference,recipient,credit,debit,settlement_hours\nR,Supplier One,1000,900,12\n"
        legacy = self.row(legacy_quote, legacy_receipt, None)
        self.assertEqual((legacy["financial"], legacy["intent_status"]), ("mismatch", "unverified"))

    def test_unexplained_debit_and_tax_mismatch_are_not_matched(self):
        for receipt, issue in (
            (RECEIPT.replace("1012", "1013"), "principal plus fee and tax"),
            (RECEIPT.replace("1012", "1013").replace(",10,2", ",10,3"), "Tax differs"),
        ):
            with self.subTest(receipt=receipt):
                row = self.row(receipt=receipt)
                self.assertEqual(row["financial"], "mismatch")
                self.assertTrue(any(issue in message for message in row["issues"]))

    def test_complete_tax_and_fee_breakdown_matches_exactly(self):
        row = self.row()
        self.assertEqual((row["financial"], row["intent_status"]), ("matched", "satisfied"))
        self.assertEqual(row["observed"]["tax"], 200)
        self.assertEqual(row["observed"]["fee"], 1000)
        self.assertEqual(row["observed"]["principal"], 100000)
        self.assertEqual(row["observed"]["debit"], 101200)

    def test_legacy_fees_are_not_inferred_from_the_debit_gap(self):
        quote = "reference,recipient,expected_credit,expected_debit,max_debit,deadline_hours\nR,Supplier One,1000,1012,1020,24\n"
        receipt = "reference,recipient,credit,debit,settlement_hours\nR,Supplier One,1000,1012,12\n"
        row = self.row(quote, receipt, None)
        self.assertEqual(row["financial"], "insufficient_evidence")
        self.assertEqual(row["intent_status"], "unverified")
        self.assertIsNone(row["observed"]["fee"])
        self.assertEqual(row["records"]["gateway"][0]["max_debit"], 102000)

    def test_matching_money_can_violate_an_independent_original_deadline(self):
        row = self.row(receipt=RECEIPT.replace(",12,", ",48,"))
        self.assertEqual((row["financial"], row["intent_status"]), ("matched", "violated"))
        self.assertEqual(row["approved_intent"]["deadline"], 24)

    def test_gateway_agreement_cannot_substitute_for_original_approval(self):
        quote = QUOTE.replace("fee,tax", "fee,tax,max_debit,deadline_hours").rstrip() + ",1020,24\n"
        for approval in (None, APPROVAL):
            with self.subTest(approval=approval):
                row = self.row(quote=quote, approval=approval)
                self.assertEqual((row["financial"], row["intent_status"]), ("matched", "unverified"))
                self.assertIsNone(row["approved_intent"])

    def test_original_recipient_is_independent_of_matching_gateway_and_settlement(self):
        row = self.row(approval=MANDATE.replace("Supplier One", "Original supplier"))
        self.assertEqual((row["financial"], row["intent_status"]), ("matched", "violated"))

    def test_conflicting_originals_keep_provenance_and_require_review(self):
        row = self.row(approval=MANDATE + "R,Other supplier,1000,1030,24\n")
        self.assertEqual((row["financial"], row["intent_status"]), ("matched", "unverified"))
        self.assertIn("Duplicate or conflicting original authorization records.", row["issues"])
        authorizations = row["records"]["approved_intent"]
        self.assertEqual([item["provenance"] for item in authorizations], [
            {"source": "approved_intent", "line": 2}, {"source": "approved_intent", "line": 3},
        ])
        self.assertEqual(row["records"]["gateway"][0]["provenance"], {"source": "gateway", "line": 2})
        self.assertEqual(row["records"]["settlement"][0]["provenance"], {"source": "settlement", "line": 2})

    def test_sender_debit_does_not_prove_beneficiary_confirmation(self):
        row = self.row(receipt=SETTLEMENT + "R,,,1012,,1000,10,2\n")
        self.assertEqual((row["financial"], row["intent_status"]), ("insufficient_evidence", "unverified"))
        self.assertEqual(row["observed"]["debit"], 101200)
        self.assertIsNone(row["observed"]["credit"])
        self.assertIsNone(row["observed"]["recipient"])
        self.assertEqual(row["expected"]["credit"], 100000)


class FinancialInputTests(unittest.TestCase):
    def test_csv_rejects_fractional_paise_and_non_numeric_amounts(self):
        for invalid in ("1.000000000000000000000000000000000001", "1.001", "1.000", "-1", "NaN", "Infinity", "1e2", "text"):
            with self.subTest(value=invalid):
                with self.assertRaises(ValueError):
                    paise(invalid)
                with self.assertRaises(ValueError):
                    reconcile_csv(QUOTE, RECEIPT.replace(",10,2", f",10,{invalid}"), MANDATE)
        self.assertEqual([paise(value) for value in ("0.01", "1.10", "1000000")], [1, 110, 100000000])

    def test_api_rules_reject_invalid_minor_units_across_modules(self):
        for amount in (-1, 1.25, float("nan"), float("inf"), "100000", True, None, 100000001):
            with self.subTest(amount=amount):
                with self.assertRaises(ValueError):
                    authorize(INTENT, {"recipient": "Supplier One", "amount": amount})
                with self.assertRaises(ValueError):
                    simulate(amount=amount)
                with self.assertRaises(ValueError):
                    candidates(INTENT, [{"id": "T", "name": "Tax", "fee": 0, "tax": amount, "estimate": 6, "available": True}])

    def test_total_charge_drives_rank_and_debit_cap(self):
        providers = [
            {"id": "A", "name": "A", "fee": 1000, "tax": 600, "estimate": 6, "available": True},
            {"id": "B", "name": "B", "fee": 1300, "tax": 0, "estimate": 6, "available": True},
        ]
        result = candidates({**INTENT, "max_debit": 101599}, providers)
        self.assertEqual([(row["id"], row["eligible"]) for row in result], [("B", True), ("A", False)])
        self.assertEqual(result[1]["expected_debit"], 101600)
        self.assertEqual(candidates(INTENT, providers)[0]["id"], "B")


class LifecycleTests(unittest.TestCase):
    def test_unknown_attempt_never_fails_over_or_reports_actual_values(self):
        result = simulate("unknown")
        self.assertEqual(result["state"], "unknown")
        self.assertEqual([attempt["provider"] for attempt in result["attempts"]], ["A"])
        execution = result["execution"]
        self.assertEqual(execution["states"], ["submitted", "processing", "unknown"])
        self.assertIsNone(execution["funds_transferred"])
        self.assertTrue(all(value is None for value in execution["observed"].values()))
        self.assertIsNone(execution["recipient"])
        self.assertEqual(execution["expected"]["recipient"], "Supplier One")
        self.assertIsNone(result["repair"])
        self.assertIn("HOLD", result["recommendation"])

    def test_confirmed_pre_submission_failure_can_fail_over(self):
        result = simulate("presubmit")
        self.assertEqual((result["selected"], result["execution_provider"], result["state"]), ("A", "B", "succeeded"))
        self.assertEqual([attempt["provider"] for attempt in result["attempts"]], ["A", "B"])
        first, second = result["attempts"]
        self.assertEqual(first["states"], ["failed"])
        self.assertIs(first["funds_transferred"], False)
        self.assertEqual(second["states"], ["submitted", "processing", "succeeded"])
        self.assertEqual(result["states"], ["authorized", "failed", "submitted", "processing", "succeeded"])
        self.assertEqual(result["reconciliation"]["intent_status"], "satisfied")
        self.assertIn("Safe failover", result["recommendation"])
        self.assertEqual([event["status"] for event in result["audit"] if event["stage"] == "Execution"], ["failed", "executed"])

    def test_failover_never_relaxes_original_debit_cap(self):
        result = simulate("presubmit", max_debit=101000)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(len(result["attempts"]), 1)
        self.assertIsNone(result["reconciliation"])
        self.assertEqual(result["replay"], [])
        self.assertEqual(result["audit"][-1]["status"], "skipped")
        self.assertIn("no eligible fallback", result["audit"][-1]["detail"])

    def test_blocked_and_no_route_audits_record_precise_skips(self):
        for result, expected in (
            (simulate("blocked"), ["executed", "blocked", "skipped", "skipped", "skipped", "skipped"]),
            (simulate(max_debit=100001), ["executed", "executed", "blocked", "skipped", "skipped", "skipped"]),
        ):
            with self.subTest(scenario=result["scenario"]):
                self.assertIsNone(result["execution"])
                self.assertIsNone(result["reconciliation"])
                self.assertEqual(result["replay"], [])
                self.assertEqual([event["status"] for event in result["audit"]], expected)
                self.assertTrue(all(event["detail"] for event in result["audit"]))

    def test_gateway_a_scenario_leaves_gateway_b_unchanged(self):
        result = simulate("late", deadline=8)
        self.assertEqual(result["selected"], "B")
        self.assertEqual(result["execution"]["hours"], 6)
        self.assertEqual(result["reconciliation"]["intent_status"], "satisfied")
        self.assertIn("Gateway A", result["scenario_detail"])


class RequestProtectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db = app.DB
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, app, "DB", self.old_db)
        app.DB = Path(self.tmp.name) / "test.db"

    def test_supplied_malformed_keys_are_rejected_without_writes(self):
        for value in ("", " ", None, 0, 2, False, True, [], {}, "-invalid", "abc/def", "A\n", "x" * 129):
            with self.subTest(key=value):
                with self.assertRaisesRegex(ValueError, "Invalid request key"):
                    app.save_simulation({**PAYLOAD, "request_key": value})
        with app.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)

    def test_omitted_keys_create_independent_operations(self):
        first = app.save_simulation(PAYLOAD)
        second = app.save_simulation(PAYLOAD)
        self.assertNotEqual(first["request_key"], second["request_key"])
        self.assertNotEqual(first["run_id"], second["run_id"])

    def test_retry_returns_frozen_result_and_conflict_preserves_one_record(self):
        data = {**PAYLOAD, "request_key": "retry:stable-1"}
        first = app.save_simulation(data)
        second = app.save_simulation(data)
        self.assertFalse(first.pop("reused"))
        self.assertTrue(second.pop("reused"))
        self.assertEqual(first, second)
        with self.assertRaisesRegex(ValueError, "different input"):
            app.save_simulation({**data, "scenario": "normal"})
        with app.connect() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)

    def test_concurrent_duplicate_requests_deduplicate_from_an_empty_database(self):
        data = {**PAYLOAD, "request_key": "concurrent:stable"}
        start = threading.Barrier(8)

        def send():
            start.wait(timeout=5)
            return app.save_simulation(data)

        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(send) for _ in range(8)]
            runs = [future.result(timeout=15) for future in futures]
        self.assertEqual(len({run["run_id"] for run in runs}), 1)
        self.assertEqual(sum(not run["reused"] for run in runs), 1)

    def test_retry_preserves_existing_historical_record_verbatim(self):
        old_result = '{"audit": [{"stage": "PayReplay", "detail": "Legacy record"}]}'
        digest = hashlib.sha256(json.dumps(PAYLOAD, sort_keys=True).encode()).hexdigest()
        with app.connect() as connection:
            connection.execute(
                "INSERT INTO runs(created, request_key, request_hash, result) VALUES (?, ?, ?, ?)",
                ("2025-01-01", "legacy", digest, old_result),
            )
        result = app.save_simulation({**PAYLOAD, "request_key": "legacy"})
        self.assertTrue(result["reused"])
        self.assertEqual(result["audit"], json.loads(old_result)["audit"])
        with app.connect() as connection:
            self.assertEqual(connection.execute("SELECT result FROM runs").fetchone()[0], old_result)
