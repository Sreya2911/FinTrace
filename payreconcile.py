"""Compare independent quote, settlement and original approval evidence."""
import csv
import io
import re

from payment_values import MAX_DEBIT_PAISE, MAX_PAISE, hours, rupees_to_paise
from payroute import expected_values

GATEWAY_FIELDS = ("reference", "recipient", "expected_credit", "expected_debit")
SETTLEMENT_FIELDS = ("reference", "recipient", "credit", "debit", "settlement_hours")
APPROVAL_FIELDS = ("reference", "recipient", "amount", "max_debit", "deadline_hours")
BREAKDOWN = ("principal", "fee", "tax")
MONEY_FIELDS = BREAKDOWN + ("credit", "debit")
CSV_LIMIT = 250_000


def _check_breakdown(values, source):
    issues = []
    principal, fee, tax = (values.get(field) for field in BREAKDOWN)
    debit, credit = values.get("debit"), values.get("credit")
    if debit is not None and credit is not None and debit < credit:
        issues.append(f"{source} sender debit is below beneficiary credit.")
    if None not in (principal, debit, fee, tax) and debit != principal + fee + tax:
        issues.append(f"{source} sender debit differs from principal plus fee and tax.")
    if None not in (principal, credit) and credit != principal:
        issues.append(f"{source} beneficiary credit differs from principal.")
    return issues


def _assess(expected, observed, intent):
    financial_issues = _check_breakdown(expected, "Gateway quote")
    settlement_issues = _check_breakdown(observed, "Settlement")
    financial_issues.extend(settlement_issues)
    labels = {
        "principal": "Principal", "credit": "Beneficiary credit", "debit": "Sender debit",
        "fee": "Fee", "tax": "Tax", "recipient": "Recipient",
    }
    missing = []
    for field, label in labels.items():
        quoted, actual = expected.get(field), observed.get(field)
        if quoted is None or actual is None:
            missing.append(field)
        elif quoted != actual:
            financial_issues.append(f"{label} differs between gateway quote and settlement.")
    observed_issues = []
    intent_issues = []
    if observed.get("credit") is None or observed.get("recipient") is None:
        observed_issues.append("Beneficiary credit or recipient confirmation is missing.")
    if intent:
        for field, approved_field, label in (
            ("recipient", "recipient", "Recipient differs from authorized intent."),
            ("credit", "amount", "Recipient did not receive the exact approved amount."),
        ):
            actual = observed.get(field)
            if actual is not None and actual != intent[approved_field]:
                intent_issues.append(label)
        if observed.get("debit") is not None and observed["debit"] > intent["max_debit"]:
            intent_issues.append("Actual total debit exceeds approved cap.")
        if observed.get("hours") is not None and observed["hours"] > intent["deadline"]:
            intent_issues.append("Settlement missed the approved deadline.")
    complete = not settlement_issues and all(
        observed.get(field) is not None for field in (*MONEY_FIELDS, "recipient", "hours")
    )
    if not intent:
        observed_issues.append("Independent original authorization is missing or ambiguous.")
    if missing:
        observed_issues.append("Financial evidence incomplete for " + ", ".join(missing) + ".")
    if observed.get("hours") is None:
        observed_issues.append("Actual settlement time is missing.")
    return {
        "financial": "mismatch" if financial_issues else "insufficient_evidence" if missing else "matched",
        "intent_status": "violated" if intent_issues else "satisfied" if intent and complete else "unverified",
        "issues": financial_issues + intent_issues + observed_issues,
        "expected": expected, "observed": observed, "approved_intent": intent,
    }


def reconcile(intent, provider, execution):
    """Reconcile a synthetic execution against its separate quote and frozen intent."""
    expected = expected_values(intent, provider)
    observed = execution.get("observed", {})
    if execution["status"] in ("unknown", "failed"):
        observed = dict.fromkeys((*expected, "hours"))
        unknown = execution["status"] == "unknown"
        return {
            "financial": "unknown" if unknown else "insufficient_evidence",
            "intent_status": "unverified",
            "issues": ["Payment status unknown; hold for status verification. Do not retry."] if unknown
            else ["No settlement evidence from an attempt that failed before submission."],
            "expected": expected, "observed": observed, "approved_intent": intent,
        }
    if "observed" not in execution:
        observed = {field: execution.get(field) for field in (*MONEY_FIELDS, "recipient", "hours")}
    return _assess(expected, observed, intent)


def paise(value):
    return rupees_to_paise(value)


def parse_csv(text, fields, source, *, optional=(), allow_blank=()):
    if not isinstance(text, str) or len(text.encode("utf-8")) > CSV_LIMIT:
        raise ValueError(f"{source} must be CSV text up to 250,000 UTF-8 bytes")
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""), strict=True)
    rows = {}
    try:
        headers = reader.fieldnames
        if not headers or len(headers) != len(set(headers)) or not set(fields) <= set(headers):
            raise ValueError("Required " + source + " CSV columns: " + ", ".join(fields))
        for count, row in enumerate(reader, 1):
            line = reader.line_num
            if count > 2000:
                raise ValueError(f"{source} supports at most 2,000 rows")
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"{source} CSV line {line} has missing or extra columns")
            record = {}
            try:
                for field in (*fields, *optional):
                    value = row.get(field, "").strip()
                    if not value:
                        if field not in allow_blank and field not in optional:
                            raise ValueError(f"{field} is required")
                        record[field] = None
                    elif field in ("reference", "recipient"):
                        if len(value) > 100:
                            raise ValueError(f"{field} exceeds 100 characters")
                        record[field] = value
                    elif field.endswith("_hours"):
                        if not re.fullmatch(r"[0-9]{1,5}", value):
                            raise ValueError(f"{field} must be integer hours")
                        record[field] = hours(int(value), field, deadline=field == "deadline_hours")
                    else:
                        maximum = MAX_DEBIT_PAISE if field in ("debit", "expected_debit") else MAX_PAISE
                        record[field] = rupees_to_paise(
                            value, field, positive=field in ("amount", "max_debit", "principal", "expected_credit", "expected_debit"),
                            maximum=maximum,
                        )
            except ValueError as error:
                raise ValueError(f"{source} CSV line {line}: {error}") from None
            record["provenance"] = {"source": source, "line": line}
            rows.setdefault(record["reference"], []).append(record)
    except csv.Error as error:
        raise ValueError(f"Malformed {source} CSV: {error}") from None
    return rows


def _quote(record):
    result = {field: record.get(field) for field in (*BREAKDOWN, "recipient")}
    result["credit"] = record.get("expected_credit")
    result["debit"] = record.get("expected_debit")
    return result


def _settlement(record):
    result = {field: record.get(field) for field in (*MONEY_FIELDS, "recipient")}
    result["hours"] = record.get("settlement_hours")
    return result


def _approval(record):
    return {
        "recipient": record["recipient"], "amount": record["amount"],
        "max_debit": record["max_debit"], "deadline": record["deadline_hours"],
    }


def reconcile_csv(gateway_csv, bank_csv, intent_csv=None):
    gateway = parse_csv(
        gateway_csv, GATEWAY_FIELDS, "gateway", optional=(*BREAKDOWN, "max_debit", "deadline_hours"),
    )
    bank = parse_csv(
        bank_csv, SETTLEMENT_FIELDS, "settlement", optional=BREAKDOWN,
        allow_blank=("recipient", "credit", "debit", "settlement_hours"),
    )
    approvals = {} if intent_csv is None else parse_csv(intent_csv, APPROVAL_FIELDS, "approved_intent")
    rows = []
    for reference in sorted(gateway.keys() | bank.keys() | approvals.keys()):
        quoted = gateway.get(reference, [])
        settled = bank.get(reference, [])
        authorized = approvals.get(reference, [])
        issues = []
        if len(quoted) > 1:
            issues.append("Duplicate gateway reference.")
        if len(settled) > 1:
            issues.append("Duplicate settlement reference.")
        if len(authorized) > 1:
            issues.append("Duplicate or conflicting original authorization records.")
        if not quoted:
            issues.append("Gateway record is missing.")
        if not settled:
            issues.append("Settlement record is missing.")
        result = _assess(
            _quote(quoted[0] if len(quoted) == 1 else {}),
            _settlement(settled[0] if len(settled) == 1 else {}),
            _approval(authorized[0]) if len(authorized) == 1 else None,
        )
        if len(quoted) > 1 or len(settled) > 1:
            result["financial"] = "duplicate"
        elif not settled:
            result["financial"] = "missing"
        elif not quoted:
            result["financial"] = "orphan"
        result["issues"] = issues + result["issues"]
        rows.append({
            "reference": reference, **result,
            "records": {"gateway": quoted, "settlement": settled, "approved_intent": authorized},
        })
    return {
        "rows": rows,
        "summary": {
            "total": len(rows),
            "matched": sum(row["financial"] == "matched" for row in rows),
            "exceptions": sum(row["financial"] != "matched" or row["intent_status"] != "satisfied" for row in rows),
            "intent_violations": sum(row["intent_status"] == "violated" for row in rows),
        },
    }
