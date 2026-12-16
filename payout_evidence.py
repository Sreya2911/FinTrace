"""PayReconcile independent imports, matching, and exception investigations."""
import csv
from datetime import timedelta
import io
import json

from ops_store import Problem, audit, canonical, decode, digest, owned, require, timestamp
from payment_values import MAX_DEBIT_PAISE, rupees_to_paise
from payout_governance import verified_contract, visible_payment
from payout_schemas import flag, identifier, integer, text, zoned

SOURCES = ("invoice", "approval", "provider", "bank", "beneficiary")
VALUES = ("transaction", "provider_reference", "invoice", "beneficiary", "amount", "currency",
          "timestamp", "fee", "tax", "entry", "max_debit", "max_fees", "deadline")
REQUIRED = {
    "invoice": {"invoice", "beneficiary"},
    "approval": {"invoice", "beneficiary"},
    "provider": {"provider_reference", "fee", "tax"},
    "bank": set(),
    "beneficiary": {"beneficiary"},
}


def parse_import(kind, raw, mapping):
    if kind not in SOURCES:
        raise Problem("Unknown evidence source")
    if not isinstance(raw, str) or len(raw.encode()) > 250000:
        raise Problem("CSV must be UTF-8 text up to 250,000 bytes")
    if not isinstance(mapping, dict) or set(mapping) - set(VALUES):
        raise Problem("Invalid column mapping")
    required = REQUIRED[kind] | {"amount", "currency", "timestamp"}
    reader = csv.DictReader(io.StringIO(raw.lstrip("\ufeff"), newline=""), strict=True)
    rows = []
    try:
        headers = reader.fieldnames or []
        if len(headers) != len(set(headers)) or not headers:
            raise Problem("CSV headers must be present and unique")
        columns = {name: mapping.get(name, name) for name in VALUES}
        if any(not isinstance(value, str) for value in columns.values()) or not set(mapping.values()) <= set(headers):
            raise Problem("Mapped columns must exist in the file")
        if len({value for value in columns.values() if value in headers}) != sum(value in headers for value in columns.values()):
            raise Problem("Each source column can map to one canonical field")
        if any(columns[name] not in headers for name in required):
            raise Problem("Missing required fields: " + ", ".join(sorted(name for name in required if columns[name] not in headers)))
        for count, raw_row in enumerate(reader, 1):
            if count > 2000:
                raise Problem("Import exceeds 2,000 rows")
            if None in raw_row or any(value is None for value in raw_row.values()):
                raise Problem(f"Line {reader.line_num} has an invalid column count")
            row = {key: raw_row.get(column, "").strip() for key, column in columns.items()}
            if any(not row[key] for key in required):
                raise Problem(f"Line {reader.line_num} has a missing required value")
            if row["currency"] != "INR":
                raise Problem(f"Line {reader.line_num} currency must be INR")
            for key in ("transaction", "provider_reference", "invoice", "beneficiary"):
                if row[key]:
                    identifier(row[key], key)
            for key in ("amount", "fee", "tax", "max_debit", "max_fees"):
                row[key] = rupees_to_paise(
                    row[key], key, positive=key == "amount", maximum=MAX_DEBIT_PAISE,
                ) if row[key] else None
            row["timestamp"] = zoned(row["timestamp"], "Evidence timestamp").isoformat()
            row["deadline"] = zoned(row["deadline"], "External approval deadline").isoformat() if row["deadline"] else None
            if kind == "approval" and row["max_debit"] is not None and (
                row["max_debit"] < row["amount"] or (row["max_fees"] or 0) > row["max_debit"] - row["amount"]
            ):
                raise Problem(f"Line {reader.line_num} has contradictory external approval limits")
            row["entry"] = row["entry"] or ("credit" if kind == "beneficiary" else "payment")
            allowed_entries = {"credit", "reversal"} if kind == "beneficiary" else {"payment", "reversal"}
            if row["entry"] not in allowed_entries:
                raise Problem(f"Line {reader.line_num} has an invalid entry type for {kind}")
            if not any(row[key] for key in ("transaction", "provider_reference", "invoice", "beneficiary")):
                raise Problem(f"Line {reader.line_num} needs a linking identifier")
            rows.append({"line": reader.line_num, "data": row, "raw": raw_row})
    except csv.Error as error:
        raise Problem(f"Malformed CSV: {error}") from None
    if not rows:
        raise Problem("Evidence file contains no records")
    return {"kind": kind, "headers": headers, "mapping": columns, "rows": rows}


def import_evidence(conn, actor, data, *, preview=False):
    require(actor, "finance")
    kind = data.get("kind")
    source = text(data.get("source"), "Source name", 100)
    parsed = parse_import(kind, data.get("csv"), data.get("mapping", {}))
    if preview:
        return {**parsed, "count": len(parsed["rows"]), "rows": parsed["rows"][:12]}
    content_hash = digest(canonical([parsed["mapping"], data["csv"]]))
    org = actor["org"]
    prior = conn.execute("SELECT id FROM imports WHERE org=? AND kind=? AND digest=?", (org, kind, content_hash)).fetchone()
    if prior:
        return {"id": prior["id"], "duplicate_upload": True}
    cursor = conn.execute("INSERT INTO imports(org,actor,kind,source,digest,mapping,created_at) VALUES (?,?,?,?,?,?,?)",
                          (org, actor["id"], kind, source, content_hash, canonical(parsed["mapping"]), timestamp()))
    imported = cursor.lastrowid
    duplicates = 0
    for record in parsed["rows"]:
        body = canonical(record["data"])
        fingerprint = digest(kind + body)
        duplicate = conn.execute("SELECT id FROM evidence WHERE org=? AND fingerprint=? ORDER BY id LIMIT 1",
                                 (org, fingerprint)).fetchone()
        duplicates += int(duplicate is not None)
        conn.execute("INSERT INTO evidence(org,imported,line,body,raw,fingerprint,duplicate_of) VALUES (?,?,?,?,?,?,?)",
                     (org, imported, record["line"], body, canonical(record["raw"]), fingerprint,
                      duplicate["id"] if duplicate else None))
    audit(conn, actor, "evidence_imported", {"import": imported, "kind": kind, "rows": len(parsed["rows"])})
    return {"id": imported, "count": len(parsed["rows"]), "duplicates": duplicates, "duplicate_upload": False}


def evidence_rows(conn, org, import_id=None):
    query = """SELECT e.*,i.kind,i.source FROM evidence e JOIN imports i ON e.imported=i.id AND e.org=i.org
               WHERE e.org=?"""
    params = [org]
    if import_id is not None:
        query += " AND i.id=?"
        params.append(import_id)
    return [decode(row, "body", "raw") for row in conn.execute(query + " ORDER BY e.id DESC LIMIT 10000", params)]


def anomalies_from_report(report):
    """Structured, observed-only features for a future detector."""
    expected, observed = report["expected"], report["observed"]
    return {"currency": expected["currency"], "expected_credit": expected["credit"],
            "observed_credit": observed["credit"], "observed_debit": observed["debit"],
            "quoted_debit": expected["debit"], "delivered_hours": observed["delivery_hours"],
            "matched_reference_count": len(report["evidence_ids"]),
            "candidate_count": len(report["candidates"]), "has_beneficiary_confirmation": observed["credit"] is not None}


def _candidate(record, payment, mandate, submissions):
    body, kind = record["body"], record["kind"]
    requested = str(payment["id"])
    if body["transaction"]:
        return ("exact", 1.0) if body["transaction"] == requested else (None, 0)
    if body["provider_reference"]:
        return ("provider_reference", 0.99) if body["provider_reference"] in submissions else (None, 0)
    if body["invoice"] and body["invoice"].upper() != mandate["invoice_reference"].upper():
        return (None, 0)
    if body["invoice"] and kind in ("invoice", "approval"):
        return ("invoice_reference", 0.98)
    if body["beneficiary"] != mandate["beneficiary_alias"]:
        return (None, 0)
    elapsed = abs((zoned(body["timestamp"], "Evidence time") - zoned(payment["created_at"], "Request time")).total_seconds())
    exact_amount = body["amount"] == mandate["amount"]
    if elapsed <= 3 * 86400 and exact_amount:
        return ("attributes", 0.85)
    gap = abs(body["amount"] - mandate["amount"])
    if elapsed <= 7 * 86400 and gap <= mandate["amount"] * 0.1:
        return ("approximate", round(0.75 - gap / mandate["amount"], 3))
    if elapsed <= 3 * 86400 and body["amount"] != mandate["amount"]:
        return ("aggregate_component", 0.45)
    return (None, 0)


def _review_candidates(options, credit, debit):
    from itertools import combinations
    candidates = []
    for group in ("beneficiary", "bank"):
        pool = [option for option in options if option["kind"] == group][:12]
        amount = debit if group == "bank" and debit is not None else credit
        for size in (2, 3):
            for subset in combinations(pool, size):
                if sum(item["amount"] for item in subset) == amount:
                    candidates.append({"kind": group, "evidence": [item["id"] for item in subset],
                                       "confidence": 0.7, "manual_review": True})
                    if len(candidates) >= 12:
                        return candidates
    return candidates


def _consolidation_candidates(conn, payment, options, debit):
    if debit is None:
        return []
    from itertools import combinations
    others = conn.execute(
        """SELECT p.id,a.quote FROM payments p JOIN attempts a ON a.payment=p.id AND a.org=p.org
           WHERE p.org=? AND p.id<>? AND p.beneficiary=? AND a.state='succeeded'
           AND a.started_at>=? ORDER BY a.id DESC LIMIT 12""",
        (payment["org"], payment["id"], payment["beneficiary"],
         (zoned(payment["created_at"], "Request time") - timedelta(days=3)).isoformat()),
    ).fetchall()
    possible = [(row["id"], json.loads(row["quote"])["debit"]) for row in others]
    results = []
    for record in [candidate for candidate in options if candidate["kind"] == "bank"][:12]:
        for size in (1, 2):
            for group in combinations(possible, size):
                if record["amount"] == debit + sum(value for _, value in group):
                    results.append({"evidence": [record["id"]], "payments": [payment["id"], *(item for item, _ in group)],
                                    "allocations": [debit, *(value for _, value in group)],
                                    "kind": "bank_consolidation", "confidence": 0.7, "manual_review": True})
                    if len(results) >= 12:
                        return results
    return results


def _expected_debit(attempts, mandate):
    completed = [attempt for attempt in attempts if attempt["state"] in ("succeeded", "reversed")]
    if not completed:
        return None
    active = completed[-1]
    return active["quote"]["debit"] + sum(attempt["fee_spent"] for attempt in attempts if attempt["id"] != active["id"])


def reconcile_payment(conn, actor, item, secret):
    require(actor, "finance")
    payment = visible_payment(conn, actor, item)
    mandate = verified_contract(conn, actor, payment, secret, active=False)
    attempts = [decode(attempt, "quote", "observed") for attempt in conn.execute(
        "SELECT * FROM attempts WHERE org=? AND payment=? ORDER BY id", (actor["org"], item))]
    submissions = {attempt["submission"] for attempt in attempts}
    linked_provider_refs = conn.execute(
        """SELECT e.body FROM evidence_links l JOIN evidence e ON e.id=l.evidence AND e.org=l.org
           JOIN imports i ON i.id=e.imported AND i.org=e.org WHERE l.org=? AND l.payment=? AND i.kind='provider'""",
        (actor["org"], item),
    )
    submissions.update(json.loads(record["body"])["provider_reference"] for record in linked_provider_refs)
    submissions.discard("")
    explicit = {row["evidence"]: row["allocated"] for row in conn.execute(
        "SELECT evidence,allocated FROM evidence_links WHERE org=? AND payment=?", (actor["org"], item))}
    linked_ids = {row["evidence"] for row in conn.execute("SELECT evidence FROM evidence_links WHERE org=?", (actor["org"],))}
    matches = {kind: [] for kind in SOURCES}
    proposed = []
    duplicates = set()
    for record in evidence_rows(conn, actor["org"]):
        method, confidence = _candidate(record, payment, mandate, submissions)
        if record["duplicate_of"] is not None:
            if method:
                duplicates.add(record["id"])
            continue
        if record["id"] in explicit:
            matches[record["kind"]].append({**record, "allocated": explicit[record["id"]], "match": "reviewed"})
        elif record["id"] not in linked_ids and method in ("exact", "provider_reference", "invoice_reference"):
            matches[record["kind"]].append({**record, "allocated": record["body"]["amount"], "match": method})
        elif record["id"] not in linked_ids and method:
            option = {"id": record["id"], "kind": record["kind"], "method": method,
                      "confidence": confidence, "amount": record["body"]["amount"], "manual_review": True}
            proposed.append(option)
    proposed.sort(key=lambda row: (-row["confidence"], row["id"]))
    issues = {}
    severe = set()
    if duplicates:
        issues["duplicate_evidence"] = f"Duplicate rows excluded: {', '.join(map(str, sorted(duplicates)))}"
    for kind in SOURCES:
        claimed = matches[kind]
        if len(claimed) > 1 and any(record["match"] != "reviewed" for record in claimed):
            same_provider_ref = [record["body"]["provider_reference"] for record in claimed]
            if kind != "provider" or len(set(same_provider_ref)) != len(same_provider_ref) or "" in same_provider_ref:
                issues["conflicting_" + kind] = f"Multiple {kind} records need review, including possible consolidations"
                matches[kind] = []
    if proposed and not all(matches[key] for key in ("bank", "beneficiary")):
        issues["ambiguous_match"] = "Candidate evidence needs a reviewed link"
    if payment["state"] == "reversed" or any(record["body"]["entry"] == "reversal"
                                             for group in matches.values() for record in group):
        issues["reversal"] = "A reversal requires accounting and obligation review"
        severe.add("reversal")

    def observed_amount(kind):
        items = [row for row in matches[kind] if row["body"]["entry"] != "reversal"]
        return sum(row["allocated"] for row in items) if items else None

    debit, credit = observed_amount("bank"), observed_amount("beneficiary")
    expected_debit = _expected_debit(attempts, mandate)
    provider_entries = [record for record in matches["provider"] if record["body"]["entry"] != "reversal"]
    provider_charge = sum(record["body"]["fee"] + record["body"]["tax"] for record in provider_entries)
    provider_principal = sum(record["allocated"] for record in provider_entries)
    verified_receipts = [row for row in matches["beneficiary"] if row["body"]["entry"] != "reversal"]
    delivery_times = [zoned(row["body"]["timestamp"], "Credit time") for row in verified_receipts]
    approval_time = zoned(mandate["approved_at"], "Approval time")
    delivery_hours = round((max(delivery_times) - approval_time).total_seconds() / 3600, 4) if delivery_times else None
    intent_issues = []
    if any(row["body"]["beneficiary"] != mandate["beneficiary_alias"] for row in verified_receipts):
        intent_issues.append("Confirmed beneficiary differs from the mandate")
    invoice = owned(conn, "invoices", actor["org"], payment["invoice"])
    if any(row["body"]["beneficiary"] != mandate["beneficiary_alias"] or row["allocated"] != invoice["total"]
           for row in matches["invoice"]):
        issues["invoice_conflict"] = "Imported invoice conflicts with the recorded obligation"
    if any(row["body"]["beneficiary"] != mandate["beneficiary_alias"] or row["allocated"] != mandate["amount"]
           or any(row["body"].get(field) is not None and row["body"][field] != mandate[field]
                  for field in ("max_debit", "max_fees", "deadline")) for row in matches["approval"]):
        issues["external_approval_conflict"] = "Imported approval conflicts with the authenticated mandate"
    if credit is not None and credit != mandate["amount"]:
        intent_issues.append("Beneficiary credit differs from the mandate")
    if debit is not None and debit > mandate["max_debit"]:
        intent_issues.append("Sender debit exceeds the approved cap")
    if provider_entries and provider_charge > mandate["max_fees"]:
        intent_issues.append("Cumulative fees and taxes exceed the approved cap")
    if any(value > zoned(mandate["deadline"], "Deadline") for value in delivery_times):
        intent_issues.append("Beneficiary credit arrived after the deadline")
    if delivery_hours is not None and delivery_hours < 0:
        issues["chronology"] = "Beneficiary credit predates approval"
    if intent_issues:
        issues["intent_violation"] = ". ".join(intent_issues)
        severe.add("intent_violation")
    if debit is not None and credit is not None and debit < credit:
        issues["financial_mismatch"] = "Sender debit is lower than beneficiary credit"
    if debit is not None and expected_debit is not None and debit != expected_debit:
        issues["financial_mismatch"] = "Observed sender debit differs from confirmed route quotes and attempt charges"
    if provider_entries and (provider_principal != mandate["amount"]
                             or (debit is not None and debit != provider_principal + provider_charge)):
        issues["financial_mismatch"] = "Provider principal, fees and tax do not explain the sender debit and approved credit"
    if credit is not None and credit != mandate["amount"]:
        issues["financial_mismatch"] = "Beneficiary credit does not cover the approved principal"
    enough = debit is not None and credit is not None and bool(provider_entries)
    if not enough:
        issues["missing_evidence"] = "Collect provider, sender bank and independent beneficiary evidence"
    confirmed = enough and not any(key.startswith("conflicting") or key in ("chronology", "reversal") for key in issues)
    financial = ("mismatch" if "financial_mismatch" in issues else "reversed" if "reversal" in issues
                 else "matched" if confirmed else "pending_evidence" if debit is None and credit is None else "insufficient_evidence")
    intent = "violated" if intent_issues else "satisfied" if confirmed and financial == "matched" else "unverified"
    evidence_ids = [row["id"] for group in matches.values() for row in group]
    invoice_settlements = conn.execute(
        """SELECT a.observed FROM payments p JOIN attempts a ON p.id=a.payment AND p.org=a.org
           WHERE p.org=? AND p.invoice=? AND p.state='succeeded' AND a.state='succeeded'""",
        (actor["org"], payment["invoice"]),
    )
    synthetic_credit = sum(
        observed.get("credit") or observed.get("provider_reported_credit") or 0
        for observed in (json.loads(row["observed"]) for row in invoice_settlements)
    )
    remaining = max(0, invoice["total"] - synthetic_credit)
    report = {
        "payment_id": item, "mandate_id": mandate["id"], "financial": financial, "intent": intent,
        "expected": {"credit": mandate["amount"], "debit": expected_debit, "currency": mandate["currency"],
                     "deadline": mandate["deadline"], "beneficiary": mandate["beneficiary_alias"],
                     "max_debit": mandate["max_debit"], "max_fees": mandate["max_fees"]},
        "observed": {"debit": debit, "credit": credit, "delivery_hours": delivery_hours,
                     "provider_principal": provider_principal if provider_entries else None,
                     "provider_charges": provider_charge if provider_entries else None},
        "remaining_invoice_principal_from_confirmed_attempts": remaining,
        "sources": {kind: [{"id": row["id"], "source": row["source"], "import": row["imported"],
                            "line": row["line"], "match": row["match"], "allocated": row["allocated"],
                            "authentication": "imported_unauthenticated"} for row in group] for kind, group in matches.items()},
        "evidence_ids": evidence_ids, "candidates": proposed[:40],
        "group_candidates": (_review_candidates(proposed, mandate["amount"], expected_debit)
                             + _consolidation_candidates(conn, payment, proposed, expected_debit)),
        "issues": issues,
    }
    report["features"] = anomalies_from_report(report)
    conn.execute("INSERT INTO reconciliation_reports(org,payment,actor,body,created_at) VALUES (?,?,?,?,?)",
                 (actor["org"], item, actor["id"], canonical(report), timestamp()))
    status = "verified" if not issues and financial == "matched" else "pending_evidence" if set(issues) == {"missing_evidence"} else "exception"
    conn.execute("UPDATE payments SET reconciliation_state=? WHERE org=? AND id=?", (status, actor["org"], item))
    for classification, message in issues.items():
        recommendations = {
            "missing_evidence": "Request source records or wait for independent confirmation.",
            "ambiguous_match": "Verify references with the source and allocate the evidence manually.",
            "intent_violation": "Compare the confirmed values with the signed mandate and investigate the attempt.",
            "financial_mismatch": "Obtain a complete provider breakdown and compare it with the bank and beneficiary records.",
            "reversal": "Confirm the refund and review whether the original invoice remains due.",
        }
        snap = {**report, "next_action": recommendations.get(classification, "Verify the discrepancy with the named source."),
                "discrepancy": message}
        if not conn.execute("SELECT 1 FROM exceptions WHERE org=? AND payment=? AND classification=? AND state<>'resolved'",
                            (actor["org"], item, classification)).fetchone():
            latest = conn.execute("""SELECT n.state,e.snapshot FROM exceptions e LEFT JOIN exception_notes n
                                     ON n.exception=e.id AND n.org=e.org
                                     WHERE e.org=? AND e.payment=? AND e.classification=? AND e.state='resolved'
                                     ORDER BY e.id DESC,n.id DESC LIMIT 1""", (actor["org"], item, classification)).fetchone()
            if latest and latest["snapshot"] == canonical(snap):
                continue
            conn.execute("""INSERT INTO exceptions(org,payment,classification,severity,state,snapshot,created_at,updated_at)
                            VALUES (?,?,?,?,?,?,?,?)""",
                         (actor["org"], item, classification, "high" if classification in severe else "medium",
                          "open", canonical(snap), timestamp(), timestamp()))
    audit(conn, actor, "reconciliation_reviewed", {"financial": financial, "intent": intent, "evidence": evidence_ids}, item)
    return report


def link_evidence(conn, actor, item, data, secret):
    require(actor, "finance")
    payment = visible_payment(conn, actor, item)
    mandate = verified_contract(conn, actor, payment, secret, active=False)
    record = owned(conn, "evidence", actor["org"], integer(data.get("evidence"), "Evidence", 1, 2**53-1))
    if record["duplicate_of"] is not None:
        raise Problem("Duplicate records cannot be allocated", 409)
    body = json.loads(record["body"])
    source = owned(conn, "imports", actor["org"], record["imported"])
    if body["currency"] != mandate["currency"] or (body["transaction"] and body["transaction"] != str(item)):
        raise Problem("Evidence identifies a different transaction or currency", 409)
    if source["kind"] == "beneficiary" and body["beneficiary"] != mandate["beneficiary_alias"]:
        raise Problem("A manual link cannot override beneficiary identity", 409)
    reference = body["provider_reference"]
    if reference:
        known = conn.execute("SELECT payment FROM attempts WHERE org=? AND submission=?",
                             (actor["org"], reference)).fetchone()
        if known and known["payment"] != item and source["kind"] != "bank":
            raise Problem("Provider reference conflicts with the payment", 409)
        if source["kind"] == "provider":
            mappings = conn.execute(
                """SELECT l.payment,e.body FROM evidence_links l JOIN evidence e ON e.id=l.evidence AND e.org=l.org
                   JOIN imports i ON i.id=e.imported AND i.org=e.org
                   WHERE l.org=? AND l.payment<>? AND i.kind='provider'""", (actor["org"], item))
            if any(json.loads(mapping["body"])["provider_reference"] == reference for mapping in mappings):
                raise Problem("External provider reference was already mapped to another payment", 409)
    allocated = integer(data.get("allocated"), "Allocation in paise", 1, body["amount"])
    if source["kind"] in ("invoice", "approval", "provider") and allocated != body["amount"]:
        raise Problem("Only bank or beneficiary records can be allocated across payments", 409)
    used = conn.execute("SELECT COALESCE(SUM(allocated),0),COUNT(*) FROM evidence_links WHERE org=? AND evidence=? AND payment<>?",
                        (actor["org"], record["id"], item)).fetchone()
    if allocated + used[0] > body["amount"] or used[1] >= 8:
        raise Problem("Allocation exceeds the record or group limit", 409)
    num = conn.execute("SELECT COUNT(*) FROM evidence_links WHERE org=? AND payment=? AND evidence<>?",
                       (actor["org"], item, record["id"])).fetchone()[0]
    if num >= 20:
        raise Problem("Payment evidence review limit reached")
    note = text(data.get("note"), "Review rationale", 1000)
    conn.execute("""INSERT INTO evidence_links VALUES (?,?,?,?,?,?)
                    ON CONFLICT(evidence,payment) DO UPDATE SET allocated=excluded.allocated,
                    linked_at=excluded.linked_at,actor=excluded.actor""",
                 (actor["org"], record["id"], item, allocated, timestamp(), actor["id"]))
    audit(conn, actor, "evidence_manually_allocated", {"evidence": record["id"], "amount": allocated, "note": note}, item)
    return {"id": record["id"], "allocated": allocated}


def update_exception(conn, actor, item, data):
    require(actor, "finance")
    record = owned(conn, "exceptions", actor["org"], item)
    state = data.get("state")
    allowed = {
        "open": {"investigating", "awaiting_evidence", "resolved"},
        "investigating": {"investigating", "awaiting_evidence", "resolved"},
        "awaiting_evidence": {"investigating", "awaiting_evidence", "resolved"},
        "resolved": set(),
    }
    if state not in allowed[record["state"]]:
        raise Problem("Invalid exception state transition", 409)
    assigned = data.get("assigned", actor["id"])
    if owned(conn, "users", actor["org"], integer(assigned, "Finance operator", 1, 2**53-1))["role"] != "finance":
        raise Problem("Only a finance operator can be assigned")
    note = text(data.get("note"), "Investigation or resolution note", 1000)
    if flag(data.get("accept_partial", False), "Accept confirmed partial credit"):
        _accept_confirmed_partial(conn, actor, record, state, note)
    conn.execute("UPDATE exceptions SET state=?,assigned=?,updated_at=? WHERE org=? AND id=?",
                 (state, assigned, timestamp(), actor["org"], item))
    conn.execute("INSERT INTO exception_notes(org,exception,actor,state,note,created_at) VALUES (?,?,?,?,?,?)",
                 (actor["org"], item, actor["id"], state, note, timestamp()))
    audit(conn, actor, "exception_updated", {"exception": item, "state": state, "note": note}, record["payment"])
    return decode(owned(conn, "exceptions", actor["org"], item), "snapshot")


def _accept_confirmed_partial(conn, actor, exception, state, note):
    if state != "resolved" or exception["classification"] not in ("financial_mismatch", "intent_violation"):
        raise Problem("Confirmed partial credit requires resolving a settlement exception")
    payment = owned(conn, "payments", actor["org"], exception["payment"])
    invoice = owned(conn, "invoices", actor["org"], payment["invoice"])
    if payment["state"] != "succeeded" or not invoice["installments"]:
        raise Problem("Only confirmed settlements on installment-enabled invoices can release unpaid principal", 409)
    last = conn.execute("""SELECT * FROM reconciliation_reports WHERE org=? AND payment=?
                           ORDER BY id DESC LIMIT 1""", (actor["org"], payment["id"])).fetchone()
    completed = conn.execute("""SELECT observed FROM attempts WHERE org=? AND payment=? AND state='succeeded'
                                ORDER BY id DESC LIMIT 1""", (actor["org"], payment["id"])).fetchone()
    if not last or not completed:
        raise Problem("Independent and provider confirmation are required", 409)
    report = json.loads(last["body"])
    observed = json.loads(completed["observed"])
    credit = report["observed"]["credit"]
    if (credit is None or not 0 < credit < payment["amount"] or credit != observed["credit"]
            or report["observed"]["debit"] != report["expected"]["debit"]
            or report["observed"]["provider_principal"] != payment["amount"]
            or report["observed"]["debit"] != payment["amount"] + (report["observed"]["provider_charges"] or 0)
            or not all(report["sources"][kind] for kind in ("provider", "bank", "beneficiary"))
            or any(key.startswith("conflicting") or key in ("reversal", "chronology") for key in report["issues"])
            or "Confirmed beneficiary differs from the mandate" in report["issues"].get("intent_violation", "")):
        raise Problem("The latest independent evidence does not establish a consistent partial settlement", 409)
    conn.execute("UPDATE payments SET reviewed_credit=?,updated_at=? WHERE org=? AND id=?",
                 (credit, timestamp(), actor["org"], payment["id"]))
    audit(conn, actor, "partial_credit_reviewed", {"exception": exception["id"], "report": last["id"],
          "confirmed_credit": credit, "unpaid_principal": payment["amount"] - credit, "note": note}, payment["id"])


def safe_csv(records):
    def cell(value):
        text_value = str(value if value is not None else "")
        return "'" + text_value if text_value[:1] in ("\t", "\r", "\n") or text_value.lstrip()[:1] in ("=", "+", "-", "@") else text_value

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("id", "import", "source", "line", *VALUES))
    for record in records:
        writer.writerow([cell(record["id"]), cell(record["imported"]), cell(record["source"]), cell(record["line"]),
                         *(cell(record["body"].get(key)) for key in VALUES)])
    return output.getvalue()
