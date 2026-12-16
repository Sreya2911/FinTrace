import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from ops_api import dispatch
from ops_store import Problem, canonical, migrate, provision, timestamp, token_for, transaction, utcnow
from payout_governance import DEFAULT_POLICY, budget_usage
from payout_routing import execute_payment
from paysim import COMPARE, SCENARIOS, compare

SECRET = "synthetic-test-signing-secret-which-is-stable"
PASSWORD = "synthetic-test-password"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "isolated.db"
        self.tokens = {}
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE runs(id INTEGER PRIMARY KEY,result TEXT)")
            conn.execute("INSERT INTO runs VALUES(1,'historical')")
        migrate(self.path)
        migrate(self.path)
        with transaction(self.path, write=True) as conn:
            for slug, roles in [("north", ("requester", "approver", "finance")), ("south", ("finance",))]:
                for role in roles:
                    org = provision(conn, slug, role, role, PASSWORD)
                    uid = conn.execute("SELECT id FROM users WHERE org=? AND username=?", (org, role)).fetchone()[0]
                    self.tokens[role if slug == "north" else "other"] = "Bearer " + token_for(conn, org, uid)
            self.finance_id = conn.execute("SELECT id FROM users WHERE role='finance' ORDER BY id").fetchone()[0]
        self.api("finance", "policies", DEFAULT_POLICY)
        self.target = self.api("finance", "beneficiaries", {"name": "Vendor", "account_alias": "vendor-a"})["id"]
        self.api("finance", f"beneficiaries/{self.target}/verify", {})
        self.invoice = self.new_invoice("invoice-main")
        self.provider("A", fee=1000)
        self.provider("B", fee=1500, delivery_hours=6)

    def api(self, role, path, data=None):
        method = "GET" if data is None else "POST"
        return dispatch(self.path, SECRET, method, "/api/v2/" + path, self.tokens.get(role), data)

    def provider(self, code, **fields):
        return self.api("finance", "providers", {"code": code, "fee": 1200, "funding": 5_000_000,
                                                  "delivery_hours": 12, **fields})

    def new_invoice(self, ref, total=100000, installments=False):
        return self.api("finance", "invoices", {"reference": ref, "beneficiary": self.target,
                                                "total": total, "installments": installments})["id"]

    def draft(self, key="request-1", role="requester", **fields):
        return self.api(role, "payments", {
            "invoice_id": self.invoice, "amount": 100000, "max_debit": 104000, "max_fees": 4000,
            "deadline": (utcnow() + timedelta(hours=48)).replace(microsecond=0).isoformat(),
            "providers": ["A", "B"], "methods": ["bank_transfer"], "request_key": key, **fields
        })

    def approval(self, role="requester", **fields):
        item = self.draft(role=role, **fields)["id"]
        queued = self.api(role, f"payments/{item}/submit", {})
        if queued["state"] != "authorized":
            self.api("approver", f"payments/{item}/decision", {"decision": "approve"})
        return item

    def execute(self, item, key="exec-1", strategy="cost"):
        return self.api("finance", f"payments/{item}/execute", {"key": key, "strategy": strategy})

    def get(self, item):
        return self.api("finance", f"payments/{item}")

    def import_rows(self, kind, amounts, reference="", transaction_id="", beneficiary="vendor-a"):
        header = "transaction,provider_reference,invoice,beneficiary,amount,currency,timestamp,fee,tax"
        rows = [f"{transaction_id},{reference},,{beneficiary},{value},INR,{timestamp()},10,0" for value in amounts]
        return self.api("finance", "evidence", {"kind": kind, "source": kind, "csv": "\n".join([header, *rows])})

    def test_migration_auth_and_org_scope(self):
        self.assertEqual(self.api("other", "context")["beneficiaries"], [])
        with self.assertRaises(Problem) as denied:
            self.api("anonymous", "context")
        self.assertEqual(denied.exception.status, 401)
        payment = self.draft()["id"]
        with self.assertRaises(Problem) as foreign:
            self.api("other", f"payments/{payment}")
        self.assertEqual(foreign.exception.status, 404)
        with self.assertRaises(Problem):
            self.api("other", f"beneficiaries/{self.target}/verify", {})
        with self.assertRaises(Problem):
            self.api("requester", "policies", {**DEFAULT_POLICY, "role": "finance", "org": 2})
        session = dispatch(self.path, SECRET, "POST", "/api/v2/login", None,
                           {"organization": "north", "username": "finance", "password": PASSWORD})
        self.assertEqual(session["role"], "finance")
        with transaction(self.path) as conn:
            self.assertEqual(conn.execute("SELECT result FROM runs").fetchone()[0], "historical")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM ops_migrations").fetchone()[0], 3)
            self.assertFalse(any(row[0] == session["token"] for row in conn.execute("SELECT digest FROM sessions")))

    def test_request_idempotency_invoice_uniqueness_and_self_approval(self):
        expiry = (utcnow() + timedelta(hours=48)).replace(microsecond=0).isoformat()
        draft = self.draft(deadline=expiry)
        self.assertEqual(self.draft(deadline=expiry)["id"], draft["id"])
        with self.assertRaisesRegex(Problem, "conflicts"):
            self.draft(deadline=expiry, max_fees=3000)
        with self.assertRaises(sqlite3.IntegrityError):
            self.new_invoice("invoice-main")
        item = draft["id"]
        self.api("requester", f"payments/{item}/submit", {})
        with self.assertRaises(Problem):
            self.api("requester", f"payments/{item}/decision", {"decision": "approve", "role": "approver"})
        with transaction(self.path, write=True) as conn:
            conn.execute("UPDATE users SET role='approver' WHERE username='requester'")
        with self.assertRaisesRegex(Problem, "own requests"):
            self.api("requester", f"payments/{item}/decision", {"decision": "approve"})

    def test_agent_permissions_delegation_and_expiry(self):
        agent = self.api("requester", "agents", {"name": "Desk agent", "beneficiaries": [self.target], "max_amount": 105000})
        self.tokens["agent"] = "Bearer " + agent["token"]
        item = self.approval(role="agent")
        self.assertEqual(self.get(item)["mandate"]["agent_id"], agent["id"])
        with self.assertRaises(Problem):
            self.api("agent", "agents", {"name": "Escalated"})
        self.api("requester", f"agents/{agent['id']}/disable", {})
        with self.assertRaisesRegex(Problem, "expired"):
            self.api("agent", "context")
        with self.assertRaisesRegex(Problem, "revoked"):
            self.execute(item)

    def test_automatic_approval_threshold_uses_whole_invoice(self):
        self.api("finance", "policies", {**DEFAULT_POLICY, "human_threshold": 60000})
        invoice = self.new_invoice("larger-installments", 110000, True)
        item = self.draft(invoice_id=invoice, amount=50000, max_debit=52000, max_fees=2000, partial=True)["id"]
        self.assertEqual(self.api("requester", f"payments/{item}/submit", {})["state"], "awaiting_approval")
        small = self.new_invoice("small-whole", 40000)
        second = self.draft("small-key", invoice_id=small, amount=40000, max_debit=42000, max_fees=2000)["id"]
        result = self.api("requester", f"payments/{second}/submit", {})
        self.assertEqual(result["mandate"]["approval_source"], "internal_policy")

    def test_installment_obligation_and_concurrent_daily_reservation(self):
        self.api("finance", "policies", {**DEFAULT_POLICY, "daily": 110000})
        invoice = self.new_invoice("installment", 100000, True)
        with self.assertRaisesRegex(Problem, "paid in full"):
            self.draft("no-partial", invoice_id=invoice, amount=50000, max_debit=54000)
        one = self.approval(key="part1", invoice_id=invoice, amount=50000, max_debit=54000, partial=True)
        two = self.approval(key="part2", invoice_id=invoice, amount=50000, max_debit=54000, partial=True)
        with self.assertRaisesRegex(Problem, "more than the invoice"):
            self.draft("part3", invoice_id=invoice, amount=100, max_debit=4100, partial=True)
        self.assertNotEqual(one, two)
        self.api("finance", f"payments/{one}/revoke", {"reason": "Release unsubmitted"})
        self.api("finance", f"payments/{two}/revoke", {"reason": "Release unsubmitted"})
        items = []
        for index in range(2):
            small = self.new_invoice("concurrent-" + str(index), 60000)
            item = self.draft("atomic-" + str(index), invoice_id=small, amount=60000, max_debit=64000)["id"]
            self.api("requester", f"payments/{item}/submit", {})
            items.append(item)
        gate = threading.Barrier(2)

        def approve(item):
            gate.wait()
            try:
                self.api("approver", f"payments/{item}/decision", {"decision": "approve"})
                return True
            except Problem as error:
                self.assertIn("daily budget", str(error))
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(approve, items)), [False, True])
        self.assertEqual(self.api("finance", "context")["budget"]["daily"]["reserved"], 64000)

    def test_mandate_tamper_expiry_and_state_bypass(self):
        draft = self.draft()["id"]
        with self.assertRaisesRegex(Problem, "authorized"):
            self.execute(draft)
        self.api("requester", f"payments/{draft}/submit", {})
        self.api("approver", f"payments/{draft}/decision", {"decision": "approve"})
        with transaction(self.path, write=True) as conn:
            row = conn.execute("SELECT body FROM mandates WHERE payment=?", (draft,)).fetchone()
            body = json.loads(row["body"])
            body["max_debit"] += 1
            conn.execute("UPDATE mandates SET body=? WHERE payment=?", (canonical(body), draft))
        with self.assertRaisesRegex(Problem, "integrity"):
            self.execute(draft)

    def test_beneficiary_change_requires_new_authorization(self):
        item = self.approval()
        self.api("finance", f"beneficiaries/{self.target}", {"name": "Changed", "account_alias": "vendor-changed"})
        self.api("finance", f"beneficiaries/{self.target}/verify", {})
        with self.assertRaisesRegex(Problem, "Beneficiary changed"):
            self.execute(item)

    def test_revision_releases_only_unsubmitted_reservation_and_signs_new_version(self):
        item = self.approval()
        original = self.get(item)
        request = {**original["body"], "request_key": "replacement", "max_debit": 103000, "max_fees": 3000}
        revised = self.api("requester", f"payments/{item}/amend", request)
        self.assertEqual(self.api("requester", f"payments/{item}/amend", request)["id"], revised["id"])
        self.assertEqual(self.get(item)["budget"]["reserved"], 0)
        self.assertIsNotNone(self.get(item)["mandate"]["revoked_at"])
        self.assertEqual(self.get(revised["id"])["state"], "draft")
        self.api("requester", f"payments/{revised['id']}/submit", {})
        signed = self.api("approver", f"payments/{revised['id']}/decision", {"decision": "approve"})
        self.assertEqual(signed["mandate"]["version"], 2)
        self.assertEqual(signed["mandate"]["replaces_payment_id"], item)

    def test_expiry_prevents_new_submission(self):
        item = self.approval()
        with patch("payout_governance.utcnow", return_value=utcnow() + timedelta(days=3)):
            with self.assertRaisesRegex(Problem, "expired"):
                self.execute(item)
        self.assertEqual(self.get(item)["attempts"], [])

    def test_history_changes_reliability_rank_and_stale_metrics_use_priors(self):
        item = self.approval()
        with transaction(self.path, write=True) as conn:
            for row in conn.execute("SELECT * FROM provider_configs"):
                for _ in range(6):
                    conn.execute("""INSERT INTO provider_metrics(org,provider,recorded_at,success,response_ms,delivery_hours)
                                    VALUES (?,?,?,?,?,?)""",
                                 (row["org"], row["id"], timestamp(), int(row["code"] == "B"), 120, 6))
        result = self.api("finance", f"payments/{item}/route", {"strategy": "reliability"})
        self.assertEqual(result["selected"], "B")
        self.assertEqual(result["routes"][0]["performance"]["samples"], 6)
        with transaction(self.path, write=True) as conn:
            conn.execute("UPDATE provider_metrics SET recorded_at='2000-01-01T00:00:00+00:00'")
        result = self.api("finance", f"payments/{item}/route", {"strategy": "cost"})
        self.assertEqual(result["selected"], "A")
        self.assertEqual(result["routes"][0]["performance"]["metric_state"], "stale")

    def test_policy_change_blocks_new_submission_but_not_recovery(self):
        item = self.approval()
        self.api("finance", "policies", DEFAULT_POLICY)
        with self.assertRaisesRegex(Problem, "Policy changed"):
            self.execute(item)
        self.api("finance", f"payments/{item}/revoke", {"reason": "Policy updated"})
        self.provider("A", fee=1000, fixture="ambiguous")
        active = self.approval(key="new-policy")
        self.assertEqual(self.execute(active)["state"], "unknown")
        self.api("finance", "policies", DEFAULT_POLICY)
        self.api("finance", f"payments/{active}/revoke", {"reason": "Do not send further attempts"})
        self.assertEqual(self.get(active)["budget"]["reserved"], 104000)
        self.assertEqual(self.api("finance", f"payments/{active}/recover", {})["state"], "unknown")

    def test_uncertain_recovery_events_idempotency_and_reversal(self):
        self.provider("A", fee=1000, fixture="ambiguous")
        item = self.approval()
        self.assertEqual(self.execute(item)["state"], "unknown")
        self.assertTrue(self.execute(item)["reused"])
        with self.assertRaisesRegex(Problem, "conflicts"):
            self.execute(item, strategy="speed")
        with self.assertRaisesRegex(Problem, "authorized"):
            self.execute(item, key="second-reference")
        detail = self.get(item)
        self.assertEqual(len(detail["attempts"]), 1)
        self.assertIsNone(detail["attempts"][0]["observed"])
        self.assertEqual(detail["budget"]["reserved"], 104000)
        with transaction(self.path, write=True) as conn:
            conn.execute("UPDATE budget_entries SET allocated_at='2020-01-01T00:00:00+00:00'")
        self.assertEqual(self.api("finance", "context")["budget"]["daily"]["reserved"], 104000)
        submission = detail["attempts"][0]["submission"]
        event = {"submission": submission, "event_key": "confirmed", "sequence": 2, "state": "succeeded"}
        self.assertEqual(self.api("finance", f"payments/{item}/event", event)["state"], "succeeded")
        self.assertTrue(self.api("finance", f"payments/{item}/event", event)["duplicate"])
        late = {**event, "event_key": "older", "sequence": 1, "state": "processing"}
        self.assertTrue(self.api("finance", f"payments/{item}/event", late)["out_of_order"])
        self.assertEqual(self.get(item)["budget"]["spent"], 101000)
        reversal = {**event, "event_key": "reversed", "sequence": 3, "state": "reversed"}
        self.assertEqual(self.api("finance", f"payments/{item}/event", reversal)["state"], "reversed")
        self.assertEqual(self.get(item)["budget"]["refund"], 101000)
        self.assertEqual(self.api("finance", f"payments/{item}/reconcile", {})["financial"], "reversed")

    def test_eligibility_shared_outage_and_no_route(self):
        item = self.approval()
        self.provider("A", fee=1000, dependency="shared", dependency_healthy=False)
        self.provider("B", fee=1500, dependency="shared", funding=10, currencies=["EUR"], methods=["instant"])
        result = self.execute(item)
        self.assertTrue(result["no_route"])
        self.assertEqual(self.get(item)["state"], "authorized")
        by_code = {row["code"]: row for row in result["ranking"]["routes"]}
        self.assertFalse(by_code["B"]["checks"]["currency"])
        self.assertFalse(by_code["B"]["checks"]["payment_method"])
        self.assertFalse(by_code["B"]["checks"]["funding"])
        self.assertFalse(by_code["B"]["checks"]["healthy"])
        with self.assertRaisesRegex(Problem, "conflicts"):
            self.execute(item, strategy="reliability")

    def test_unknown_attempt_occupies_capacity_and_reserves_provider_funding(self):
        self.provider("A", fee=1000, fixture="ambiguous", capacity=1, funding=175000)
        one = self.approval()
        self.execute(one)
        two = self.approval(key="capacity-2", invoice_id=self.new_invoice("next-capacity"))
        result = self.api("finance", f"payments/{two}/route", {"strategy": "cost"})
        primary = next(row for row in result["routes"] if row["code"] == "A")
        self.assertEqual(primary["active_attempts"], 1)
        self.assertEqual(primary["funding_available"], 74000)
        self.assertFalse(primary["checks"]["capacity"])
        self.assertFalse(primary["checks"]["funding"])
        self.assertEqual(result["selected"], "B")

    def test_safe_failover_charges_retry_limits_and_breaker(self):
        self.provider("A", fee=1000, fixture="pre_submission_failure", failure_fee=350)
        item = self.approval()
        self.assertEqual(self.execute(item)["state"], "succeeded")
        row = self.get(item)
        self.assertEqual([attempt["state"] for attempt in row["attempts"]], ["failed", "succeeded"])
        self.assertEqual(row["budget"]["spent"], 101850)
        second = self.approval(key="breaker-2", invoice_id=self.new_invoice("breaker-2"))
        self.execute(second, key="breaker-exec")
        third = self.approval(key="breaker-3", invoice_id=self.new_invoice("breaker-3"))
        route = self.api("finance", f"payments/{third}/route", {"strategy": "cost"})
        self.assertEqual(next(row for row in route["routes"] if row["code"] == "A")["circuit"], "open")
        with transaction(self.path, write=True) as conn:
            conn.execute("UPDATE provider_configs SET open_until='2000-01-01T00:00:00+00:00' WHERE code='A'")
        route = self.api("finance", f"payments/{third}/route", {"strategy": "cost"})
        self.assertEqual(next(row for row in route["routes"] if row["code"] == "A")["circuit"], "half_open")

    def test_concurrent_execute_persists_attempt_before_call(self):
        item = self.approval()
        role = self.tokens["finance"]
        from ops_store import authenticate
        with transaction(self.path) as conn:
            actor = authenticate(conn, role)
        entered = threading.Event()
        release = threading.Event()

        class Adapter:
            def submit(inner, instruction):
                entered.set()
                if not release.wait(5):
                    raise RuntimeError("test latch timed out")
                return {"state": "unknown"}

        with ThreadPoolExecutor(max_workers=2) as pool:
            job = pool.submit(execute_payment, self.path, actor, item, {"key": "first"}, SECRET, Adapter())
            self.assertTrue(entered.wait(5))
            try:
                self.assertEqual(len(self.get(item)["attempts"]), 1)
                with self.assertRaises(Problem):
                    self.execute(item, key="different")
            finally:
                release.set()
            self.assertEqual(job.result()["state"], "unknown")

    def test_evidence_provenance_pending_and_resolved_without_fabrication(self):
        item = self.approval()
        self.execute(item)
        submission = self.get(item)["attempts"][0]["submission"]
        self.import_rows("provider", [1000], submission)
        self.import_rows("bank", [1010], transaction_id=item)
        report = self.api("finance", f"payments/{item}/reconcile", {})
        self.assertEqual(report["intent"], "unverified")
        self.assertEqual(report["observed"]["debit"], 101000)
        self.assertIsNone(report["observed"]["credit"])
        issue = self.api("finance", "exceptions")[0]
        self.api("finance", f"exceptions/{issue['id']}", {"state": "resolved", "note": "Acknowledged missing evidence"})
        self.assertEqual(self.api("finance", f"payments/{item}/reconcile", {})["intent"], "unverified")
        self.import_rows("beneficiary", [1000], submission)
        report = self.api("finance", f"payments/{item}/reconcile", {})
        self.assertEqual((report["financial"], report["intent"]), ("matched", "satisfied"))
        self.assertEqual(report["sources"]["beneficiary"][0]["authentication"], "imported_unauthenticated")
        self.assertFalse(self.api("other", "evidence"))

    def test_evidence_preview_duplicates_formulas_and_ambiguous_matching(self):
        item = self.approval()
        row = {"kind": "bank", "source": "=potentialFormula", "mapping": {"amount": "Value"},
               "csv": f"beneficiary,Value,currency,timestamp\nvendor-a,1000,INR,{timestamp()}"}
        self.assertEqual(self.api("finance", "evidence/preview", row)["count"], 1)
        self.assertFalse(self.api("finance", "evidence"))
        first = self.api("finance", "evidence", row)
        self.assertTrue(self.api("finance", "evidence", row)["duplicate_upload"])
        self.assertEqual(self.api("finance", "evidence", {**row, "csv": row["csv"] + "\n"})["duplicates"], 1)
        self.assertIn("'=potentialFormula", self.api("finance", "evidence/export").data.decode())
        report = self.api("finance", f"payments/{item}/reconcile", {})
        self.assertEqual(report["candidates"][0]["method"], "attributes")
        self.assertIsNone(report["observed"]["debit"])
        raw = self.api("finance", f"evidence/{first['id']}")["rows"][0]
        self.api("finance", f"payments/{item}/link", {"evidence": raw["id"], "allocated": 100000, "note": "Validated bank reference"})
        self.assertEqual(self.api("finance", f"payments/{item}/reconcile", {})["observed"]["debit"], 100000)
        with self.assertRaises(Problem):
            self.api("finance", "evidence/preview", {**row, "csv": row["csv"].replace("INR", "EUR")})
        with self.assertRaises(Problem):
            self.api("finance", "evidence/preview", {**row, "csv": row["csv"] + "a" * 250001})

    def test_external_reference_mapping_and_partial_settlement_stay_explicit(self):
        self.provider("A", fee=1000, fixture="short")
        invoice = self.new_invoice("short-installment", installments=True)
        item = self.approval(invoice_id=invoice)
        self.execute(item)
        batch = self.import_rows("provider", [1000], "unrelated-provider-number")
        evidence_id = self.api("finance", f"evidence/{batch['id']}")["rows"][0]["id"]
        self.api("finance", f"payments/{item}/link", {"evidence": evidence_id, "allocated": 100000,
                                                     "note": "Provider confirmed the reference mapping"})
        self.import_rows("bank", [1010], "unrelated-provider-number")
        self.import_rows("beneficiary", [950], "unrelated-provider-number")
        report = self.api("finance", f"payments/{item}/reconcile", {})
        self.assertEqual(report["observed"]["credit"], 95000)
        self.assertEqual(report["remaining_invoice_principal_from_confirmed_attempts"], 5000)
        self.assertEqual(report["financial"], "mismatch")
        self.assertEqual(report["intent"], "violated")
        self.assertEqual(self.api("finance", f"payments/{item}/reconciliation")["body"], report)
        exception = next(row for row in self.api("finance", "exceptions") if row["classification"] == "financial_mismatch")
        self.api("finance", f"exceptions/{exception['id']}", {
            "state": "resolved", "note": "Confirmed credit from provider, sender and beneficiary", "accept_partial": True
        })
        self.assertEqual(self.get(item)["reviewed_credit"], 95000)
        renewed = self.draft("reviewed-remainder", invoice_id=invoice, amount=5000, max_debit=7000, max_fees=2000, partial=True)
        self.assertEqual(renewed["state"], "draft")

    def test_grouped_evidence_needs_review_and_cannot_be_overallocated(self):
        one = self.approval()
        two = self.approval(key="second", invoice_id=self.new_invoice("second"))
        self.execute(one)
        self.execute(two, key="second-execution")
        self.import_rows("beneficiary", [400, 600])
        bank = self.import_rows("bank", [2020])
        report = self.api("finance", f"payments/{one}/reconcile", {})
        self.assertIsNone(report["observed"]["debit"])
        self.assertIsNone(report["observed"]["credit"])
        self.assertTrue(any(item["kind"] == "beneficiary" for item in report["group_candidates"]))
        self.assertTrue(any(item["kind"] == "bank_consolidation" for item in report["group_candidates"]))
        evidence_id = self.api("finance", f"evidence/{bank['id']}")["rows"][0]["id"]
        for item in (one, two):
            self.api("finance", f"payments/{item}/link", {"evidence": evidence_id, "allocated": 101000,
                                                         "note": "Consolidated sender statement allocation"})
            self.assertEqual(self.api("finance", f"payments/{item}/reconcile", {})["observed"]["debit"], 101000)
        with self.assertRaisesRegex(Problem, "exceeds"):
            self.api("finance", f"payments/{one}/link", {"evidence": evidence_id, "allocated": 101001,
                                                        "note": "Overlapping allocation must fail"})

    def test_experiments_do_not_touch_operation_tables(self):
        item = self.approval()
        before = self.get(item)
        experiment = self.api("finance", "experiments", {"volume": 25, "repeats": 2, "seed": 42})
        self.assertEqual(self.get(item), before)
        self.assertEqual(self.api("finance", f"experiments/{experiment['id']}")["report"], experiment["report"])
        with self.assertRaises(Problem):
            self.api("other", f"experiments/{experiment['id']}")


class MonteCarloTests(unittest.TestCase):
    def test_seeded_workloads_are_shared_and_separated_from_tuning(self):
        data = {"seed": 42, "volume": 30, "repeats": 3, "scenarios": list(SCENARIOS)}
        first = compare(data)
        self.assertEqual(first, compare(data))
        self.assertNotEqual(first, compare({**data, "seed": 43}))
        for scenario, results in first["results"].items():
            self.assertEqual(set(results["strategies"]), set(COMPARE))
            self.assertNotIn(results["tuning_fingerprint"], results["evaluation_fingerprints"])
            expected = 60 if scenario == "traffic_spike" else 30
            for strategy in results["strategies"].values():
                for run in strategy["runs"]:
                    self.assertEqual(run["successful"] + run["unsuccessful"] + run["unauthorized_blocked"], expected)
                    self.assertEqual(run["authorization_violations"], 0)
                    self.assertEqual(run["duplicate_incidents"], 0)
        duplicates = first["results"]["duplicate_requests"]["strategies"]["adaptive"]["runs"][0]
        self.assertGreater(duplicates["duplicate_requests_blocked"], 0)

    def test_historical_dataset_and_golden_metrics(self):
        providers = [{"code": code, "success": 100, "outage": 0, "fee": 10, "tax": 2,
                      "delivery_hours": 1, "delivery_tail": 1, "capacity": 1000} for code in ("A", "B")]
        report = compare({"seed": 7, "volume": 5, "repeats": 3, "providers": providers,
                          "network_outage": 0, "fee_cap": 50, "distribution": "historical",
                          "historical_csv": "amount\n12\n12\n12\n12\n"})
        self.assertEqual(report["assumptions"]["historical_amounts"], [1200] * 4)
        metrics = report["results"]["normal"]["strategies"]["adaptive"]
        self.assertEqual(metrics["means"]["successful"], 5)
        self.assertEqual(metrics["means"]["fees"], 60)
        self.assertEqual(metrics["runs"][0]["delivery_hours"]["p95"], 1)
