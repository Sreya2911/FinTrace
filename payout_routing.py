"""PayRoute provider adapters, explainable rankings, and durable execution."""
from datetime import timedelta
import json
from statistics import mean
import time
import uuid

from cashfree_sandbox import CODE as SANDBOX_CODE, beneficiary_mapping, configured
from payout_polling import enqueue, schedule_lookup, settle_job

from ops_store import Problem, audit, canonical, decode, owned, require, timestamp, transaction, utcnow
from payout_governance import transition, verified_contract, visible_payment
from payout_schemas import METHODS, choices, flag, identifier, integer, money, zoned
from routing_score import STRATEGIES, percentile, score_options
DEFAULT_PROVIDERS = [
    {"code": "A", "fee": 1000, "delivery_hours": 12, "dependency": "network-1"},
    {"code": "B", "fee": 1500, "delivery_hours": 6, "dependency": "network-1"},
    {"code": "C", "fee": 2500, "delivery_hours": 2, "dependency": "network-2"},
]
FIXTURES = ("normal", "ambiguous", "pre_submission_failure", "temporary_failure", "late", "short")


def provider_config(conn, actor, data):
    require(actor, "finance")
    org = actor["org"]
    code = identifier(data.get("code"), "Provider code")
    fixture = data.get("fixture", "normal")
    if fixture not in FIXTURES:
        raise Problem("Unsupported synthetic adapter fixture")
    body = {
        "fee": money(data.get("fee"), "Provider fee"),
        "tax": money(data.get("tax", 0), "Provider tax"),
        "failure_fee": money(data.get("failure_fee", 0), "Failed-attempt fee"),
        "methods": choices(data.get("methods", list(METHODS)), "Methods", METHODS),
        "currencies": choices(data.get("currencies", ["INR"]), "Currencies", ("INR", "USD", "EUR")),
        "capacity": integer(data.get("capacity", 10), "Capacity", 1, 10000),
        "response_ms": integer(data.get("response_ms", 150), "Response latency", 0, 60000),
        "delivery_hours": integer(data.get("delivery_hours"), "Delivery estimate", 1, 720),
        "prior_success": integer(data.get("prior_success", 80), "Cold-start input percent", 0, 100),
        "healthy": flag(data.get("healthy", True), "Provider health"),
        "dependency": identifier(data.get("dependency", "independent"), "Shared dependency"),
        "dependency_healthy": flag(data.get("dependency_healthy", True), "Dependency health"),
        "beneficiaries": data.get("beneficiaries", []), "fixture": fixture,
    }
    if body["failure_fee"] > body["fee"] + body["tax"]:
        raise Problem("Failed-attempt fee exceeds quoted charges")
    if not isinstance(body["beneficiaries"], list) or len(body["beneficiaries"]) > 100:
        raise Problem("Provider beneficiary restrictions must be a list")
    for target in body["beneficiaries"]:
        owned(conn, "beneficiaries", org, integer(target, "Beneficiary", 1, 2**53-1))
    funding = money(data.get("funding"), "Provider funding")
    prior = conn.execute("SELECT id FROM provider_configs WHERE org=? AND code=?", (org, code)).fetchone()
    if prior and funding < _exposure(conn, org, prior["id"])[1]:
        raise Problem("Funding cannot be reduced below outstanding exposure", 409)
    conn.execute(
        """INSERT INTO provider_configs(org,code,body,funding) VALUES (?,?,?,?)
           ON CONFLICT(org,code) DO UPDATE SET body=excluded.body,funding=excluded.funding""",
        (org, code, canonical(body), funding),
    )
    row = conn.execute("SELECT * FROM provider_configs WHERE org=? AND code=?", (org, code)).fetchone()
    audit(conn, actor, "provider_configured", {"provider": code})
    return decode(row, "body")


def _exposure(conn, org, provider):
    rows = conn.execute("""SELECT quote FROM attempts WHERE org=? AND provider=?
                           AND state IN ('submitted','processing','unknown')""", (org, provider)).fetchall()
    return len(rows), sum(json.loads(row["quote"])["debit"] for row in rows)


def _provider_metrics(conn, org, record, config, hours_left):
    recent = conn.execute("""SELECT * FROM provider_metrics WHERE org=? AND provider=? AND recorded_at>=?
                             ORDER BY recorded_at DESC LIMIT 100""",
                          (org, record["id"], (utcnow() - timedelta(days=7)).isoformat())).fetchall()
    all_count = conn.execute("SELECT COUNT(*) FROM provider_metrics WHERE org=? AND provider=?",
                             (org, record["id"])).fetchone()[0]
    deliveries = [row["delivery_hours"] for row in recent if row["success"] and row["delivery_hours"] is not None]
    reliability = (min(config["prior_success"], 90) / 100 * 5 + sum(row["success"] for row in recent)) / (5 + len(recent))
    delivery = percentile(deliveries, 90) if len(deliveries) >= 5 else max([config["delivery_hours"], *deliveries])
    risk = (sum(value > hours_left for value in deliveries) + 1) / (len(deliveries) + 2)
    response = [row["response_ms"] for row in recent if row["response_ms"] is not None]
    return {
        "success_probability": round(reliability, 4), "delivery_p90_hours": delivery,
        "response_mean_ms": round(mean(response)) if response else config["response_ms"],
        "deadline_risk": round(risk, 4), "samples": len(recent),
        "metric_state": "fresh" if len(recent) >= 5 else "stale" if all_count and not recent else "conservative_prior",
    }


def quotes(conn, org, mandate, strategy, *, fees_spent=0, excluded=(), sandbox=False):
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise Problem("Unknown routing strategy")
    entries = [decode(row, "body") for row in conn.execute("SELECT * FROM provider_configs WHERE org=?", (org,))]
    unavailable = {row["body"]["dependency"] for row in entries if not row["body"]["dependency_healthy"]}
    hours_left = (zoned(mandate["deadline"], "Deadline") - utcnow()).total_seconds() / 3600
    options = []
    for record in entries:
        config = record["body"]
        code = record["code"]
        active, held = _exposure(conn, org, record["id"])
        perf = _provider_metrics(conn, org, record, config, hours_left)
        breaker = "closed"
        if record["open_until"]:
            breaker = "open" if zoned(record["open_until"], "Circuit expiry") > utcnow() else "half_open"
        charges = config["fee"] + config["tax"]
        debit = mandate["amount"] + charges
        methods = sorted(set(config["methods"]) & set(mandate["methods"]))
        mapping = None
        if sandbox and code == SANDBOX_CODE:
            signed_beneficiary = mandate.get("cashfree_sandbox_beneficiary")
            if signed_beneficiary and signed_beneficiary == beneficiary_mapping(mandate):
                mapping = signed_beneficiary
        if sandbox:
            methods = [method for method in methods if method == "bank_transfer"]
        checks = {
            "execution_environment": (code == SANDBOX_CODE and bool(mapping)
                                      and 100 <= mandate["amount"] <= 100000) if sandbox else code != SANDBOX_CODE,
            "approved_provider": code in mandate["providers"],
            "currency": mandate["currency"] in config["currencies"],
            "payment_method": bool(methods),
            "beneficiary": not config["beneficiaries"] or mandate["verified_beneficiary_id"] in config["beneficiaries"],
            "debit_cap": debit + fees_spent <= mandate["max_debit"],
            "fee_cap": charges + fees_spent <= mandate["max_fees"],
            "healthy": config["healthy"] and config["dependency"] not in unavailable,
            "funding": debit <= record["funding"] - held,
            "capacity": active < config["capacity"],
            "deadline": max(config["delivery_hours"], perf["delivery_p90_hours"]) <= hours_left,
            "circuit": breaker != "open" and (breaker != "half_open" or not active),
            "retry_budget": code not in excluded,
        }
        options.append({
            "id": record["id"], "code": code, "eligible": all(checks.values()), "checks": checks,
            "reasons": [key for key, passed in checks.items() if not passed],
            "fee": config["fee"], "tax": config["tax"], "debit": debit,
            "method": methods[0] if methods else None, "funding_available": record["funding"] - held,
            "active_attempts": active, "capacity": config["capacity"], "dependency": config["dependency"],
            "circuit": breaker, "performance": perf, "fixture": config["fixture"],
            "failure_fee": config["failure_fee"], "configured_hours": config["delivery_hours"],
            "configured_response_ms": config["response_ms"],
            **({"sandbox_beneficiary": mapping} if mapping else {}),
            "metrics": {"cost": charges, "speed": perf["delivery_p90_hours"],
                        "reliability": 1 - perf["success_probability"],
                        "risk": perf["deadline_risk"], "load": active / config["capacity"]},
        })
    ranked = score_options(options, STRATEGIES[strategy])
    return {"strategy": strategy, "selected": ranked[0]["code"] if ranked else None,
            "routes": ranked + sorted((row for row in options if not row["eligible"]), key=lambda row: row["code"])}


class SyntheticPayoutAdapter:
    """Adapter contract for future sandboxes. Lookup must never submit a payment."""
    def submit(self, instruction):
        fixture = instruction["quote"]["fixture"]
        latency = instruction["quote"]["configured_response_ms"]
        if fixture == "ambiguous":
            return {"state": "unknown", "reason": "Fixture timed out after submission"}
        if fixture == "temporary_failure" and instruction["retry"] == 0:
            return {"state": "failed", "no_transfer": True, "retryable": True, "reason": "Pre-submission backpressure",
                    "fees": instruction["quote"]["failure_fee"], "response_ms": latency}
        if fixture == "pre_submission_failure":
            return {"state": "failed", "no_transfer": True, "reason": "Confirmed pre-submission rejection",
                    "fees": instruction["quote"]["failure_fee"], "response_ms": latency}
        return self.confirmed(instruction)

    def lookup(self, submission_id):
        return {"state": "unknown", "reason": f"No conclusive response for {submission_id}"}

    @staticmethod
    def confirmed(instruction):
        quote, mandate = instruction["quote"], instruction["mandate"]
        credit = mandate["amount"]
        if quote["fixture"] == "short":
            credit = max(0, credit - 5000)
        hours = quote["configured_hours"] + (24 if quote["fixture"] == "late" else 0)
        return {"state": "succeeded", "response_ms": quote["configured_response_ms"], "observed": {
            "source": "synthetic_adapter", "submission": instruction["submission"],
            "credit": credit, "principal": mandate["amount"], "debit": quote["debit"],
            "fee": quote["fee"], "tax": quote["tax"], "hours": hours,
            "beneficiary_id": mandate["verified_beneficiary_id"], "currency": mandate["currency"],
            "occurred_at": timestamp(),
        }}


def _fees(conn, org, payment):
    return conn.execute("SELECT COALESCE(SUM(fee_spent),0) FROM attempts WHERE org=? AND payment=?",
                        (org, payment)).fetchone()[0]


def _attempt(conn, actor, payment, mandate, quote, retry):
    submission = str(uuid.uuid4())
    now = timestamp()
    cursor = conn.execute("""INSERT INTO attempts(org,payment,provider,submission,state,quote,started_at,updated_at)
                             VALUES (?,?,?,?,?,?,?,?)""",
                          (actor["org"], payment["id"], quote["id"], submission, "submitted",
                           canonical(quote), now, now))
    if quote["code"] == SANDBOX_CODE:
        enqueue(conn, actor["org"], cursor.lastrowid)
    audit(conn, actor, "attempt_before_provider_call",
          {"attempt": cursor.lastrowid, "provider": quote["code"], "submission": submission, "retry": retry},
          payment["id"])
    return {"id": cursor.lastrowid, "submission": submission, "quote": quote, "mandate": mandate, "retry": retry, "started_at": now}


def _account(conn, actor, row, attempt, state, observed, fees, response_ms):
    org = actor["org"]
    if state == "succeeded":
        conn.execute("UPDATE provider_configs SET funding=funding-?,failures=0,open_until=NULL WHERE org=? AND id=?",
                     (observed["debit"], org, attempt["provider"]))
    elif state == "failed":
        conn.execute("""UPDATE provider_configs SET funding=funding-?,failures=failures+1,
                        open_until=CASE WHEN failures+1>=2 OR open_until IS NOT NULL THEN ? ELSE NULL END
                        WHERE org=? AND id=?""",
                     (fees, (utcnow() + timedelta(minutes=5)).isoformat(), org, attempt["provider"]))
    if state in ("failed", "succeeded"):
        conn.execute("""INSERT INTO provider_metrics(org,provider,recorded_at,success,response_ms,delivery_hours)
                        VALUES (?,?,?,?,?,?)""",
                     (org, attempt["provider"], timestamp(), int(state == "succeeded"),
                      response_ms, observed["hours"] if observed else None))
    if state == "succeeded":
        conn.execute("UPDATE budget_entries SET reserved=0,spent=?,settled_at=? WHERE org=? AND payment=?",
                     (_fees(conn, org, row["id"]) + observed["debit"], timestamp(), org, row["id"]))


def _record_outcome(conn, actor, row, attempt, result, *, terminal_failure=False):
    state = result["state"]
    # A failure without explicit non-transfer evidence has the same risk as a timeout.
    if state == "failed" and result.get("no_transfer") is not True:
        result = {"state": "unknown", "reason": "No conclusive non-transfer evidence"}
        state = result["state"]
    observed = result.get("observed")
    fees = result.get("fees", 0)
    conn.execute("UPDATE attempts SET state=?,observed=?,fee_spent=?,updated_at=? WHERE org=? AND id=?",
                 (state, canonical(observed) if observed else None, fees, timestamp(), actor["org"], attempt["id"]))
    _account(conn, actor, row, attempt, state, observed, fees, result.get("response_ms"))
    audit(conn, actor, "attempt_result", {"attempt": attempt["id"], "state": state,
          "reason": result.get("reason"), "fee_spent": fees}, row["id"])
    if state in ("unknown", "processing", "succeeded") and state != row["state"]:
        transition(conn, actor, row, state, {"attempt": attempt["id"]})
    if state == "failed" and terminal_failure:
        _stop_failed(conn, actor, row, result.get("reason", "Confirmed failure"))


def _stop_failed(conn, actor, row, reason):
    conn.execute("UPDATE budget_entries SET reserved=0,spent=?,settled_at=? WHERE org=? AND payment=?",
                 (_fees(conn, actor["org"], row["id"]), timestamp(), actor["org"], row["id"]))
    transition(conn, actor, row, "failed", {"reason": reason})


def execute_payment(path, actor, item, data, secret, adapter=None):
    require(actor, "finance")
    key = identifier(data.get("key"), "Execution idempotency key")
    strategy = data.get("strategy", "balanced")
    mode = data.get("mode", "synthetic")
    if mode not in ("synthetic", "cashfree_sandbox"):
        raise Problem("Unsupported execution environment")
    sandbox = mode == "cashfree_sandbox"
    adapter = adapter or (configured(actor) if sandbox else SyntheticPayoutAdapter())
    if adapter is None:
        raise Problem("Cashfree sandbox is unavailable for this organization", 503)
    signature = canonical({"payment": item, "strategy": strategy, **({"mode": mode} if sandbox else {})})
    with transaction(path, write=True) as conn:
        row = visible_payment(conn, actor, item)
        existing = conn.execute("SELECT * FROM executions WHERE org=? AND key=?", (actor["org"], key)).fetchone()
        if existing:
            if existing["body"] != signature:
                raise Problem("Execution idempotency key conflicts with another operation", 409)
            return {"payment": item, "state": row["state"], "reused": True, "no_route": row["state"] == "authorized"}
        if row["state"] != "authorized":
            raise Problem("Only an authorized, unsubmitted payment can execute", 409)
        mandate = verified_contract(conn, actor, row, secret)
        comparison = quotes(conn, actor["org"], mandate, strategy, sandbox=sandbox)
        conn.execute("INSERT INTO executions VALUES (?,?,?,?)", (actor["org"], key, item, signature))
        if not comparison["selected"]:
            audit(conn, actor, "execution_no_route", {"strategy": strategy}, item)
            return {"payment": item, "state": row["state"], "no_route": True, "ranking": comparison}
        transition(conn, actor, row, "submitted", {"mandate_id": mandate["id"], "strategy": strategy})
        instruction = _attempt(conn, actor, row, mandate, comparison["routes"][0], 0)

    if sandbox:
        try:
            result = adapter.submit(instruction)
        except Exception:
            result = {"state": "unknown", "reason": "Cashfree sandbox submission response interrupted"}
        with transaction(path, write=True) as conn:
            row = visible_payment(conn, actor, item)
            attempt = owned(conn, "attempts", actor["org"], instruction["id"])
            if attempt["state"] in ("submitted", "processing", "unknown"):
                _record_outcome(conn, actor, row, attempt, result, terminal_failure=True)
                settle_job(conn, actor["org"], attempt["id"], result)
                if result.get("provider_reference"):
                    conn.execute("UPDATE payout_poll_jobs SET provider_reference=? WHERE org=? AND attempt=?",
                                 (result["provider_reference"], actor["org"], attempt["id"]))
            return {"payment": item, "state": visible_payment(conn, actor, item)["state"],
                    "mode": mode, "reused": False}
    excluded = set()
    for number in range(3):
        try:
            result = adapter.submit(instruction)
        except Exception:
            result = {"state": "unknown", "reason": "Adapter response was interrupted"}
        with transaction(path, write=True) as conn:
            row = visible_payment(conn, actor, item)
            attempt = owned(conn, "attempts", actor["org"], instruction["id"])
            if attempt["state"] not in ("submitted", "unknown"):
                return {"payment": item, "state": row["state"], "reused": True}
            _record_outcome(conn, actor, row, attempt, result)
            if result["state"] != "failed" or result.get("no_transfer") is not True:
                return {"payment": item, "state": visible_payment(conn, actor, item)["state"], "reused": False}
            code = instruction["quote"]["code"]
            retry = result.get("retryable") and instruction["retry"] < 1
            if not retry:
                excluded.add(code)
            transition_allowed = row["state"] in ("submitted", "unknown")
            if transition_allowed:
                transition(conn, actor, row, "processing", {"reason": "Confirmed non-transfer; evaluating fallback"})
            audit(conn, actor, "retry_backoff", {"attempt": attempt["id"], "delay_ms": (number + 1) * 50}, item)
        time.sleep((number + 1) * 0.05)
        with transaction(path, write=True) as conn:
            row = visible_payment(conn, actor, item)
            if row["state"] != "processing":
                return {"payment": item, "state": row["state"], "reused": True}
            try:
                mandate = verified_contract(conn, actor, row, secret)
                comparison = quotes(conn, actor["org"], mandate, strategy,
                                    fees_spent=_fees(conn, actor["org"], item), excluded=excluded)
            except Problem as error:
                _stop_failed(conn, actor, row, str(error))
                break
            if not comparison["selected"] or number == 2:
                _stop_failed(conn, actor, row, "No eligible fallback or retry budget exhausted")
                break
            candidate = comparison["routes"][0]
            next_retry = instruction["retry"] + 1 if candidate["code"] == code else 0
            instruction = _attempt(conn, actor, row, mandate, candidate, next_retry)

    return {"payment": item, "state": "failed", "reused": False}


def recover(conn, actor, item, secret, adapter=None):
    require(actor, "finance")
    row = visible_payment(conn, actor, item)
    if row["state"] not in ("submitted", "processing", "unknown"):
        raise Problem("There is no uncertain submission to investigate", 409)
    verified_contract(conn, actor, row, secret, active=False)
    attempt = conn.execute("SELECT * FROM attempts WHERE org=? AND payment=? ORDER BY id DESC LIMIT 1",
                           (actor["org"], item)).fetchone()
    if attempt is None:
        raise Problem("No provider submission reference exists", 409)
    if json.loads(attempt["quote"])["code"] == SANDBOX_CODE:
        if configured(actor) is None:
            raise Problem("Cashfree sandbox is unavailable for this organization", 503)
        schedule_lookup(conn, actor["org"], attempt["id"])
        audit(conn, actor, "sandbox_lookup_requested", {"attempt": attempt["id"]}, item)
        return {**decode(row, "body"), "lookup_scheduled": True}
    if attempt["state"] == "failed":
        # A worker may have stopped after writing a confirmed failure, before starting another attempt.
        _stop_failed(conn, actor, row, "Recovered a confirmed non-transfer")
    else:
        result = (adapter or SyntheticPayoutAdapter()).lookup(attempt["submission"])
        _record_outcome(conn, actor, row, attempt, result, terminal_failure=True)
    return decode(visible_payment(conn, actor, item), "body")


def record_reversal(conn, actor, row, attempt, source):
    if row["state"] != "succeeded" or attempt["state"] != "succeeded":
        raise Problem("Only a confirmed settlement can reverse", 409)
    org, item = actor["org"], row["id"]
    observed = json.loads(attempt["observed"])
    conn.execute("UPDATE budget_entries SET refund=?,refunded_at=? WHERE org=? AND payment=?",
                 (observed["debit"], timestamp(), org, item))
    conn.execute("UPDATE provider_configs SET funding=funding+? WHERE org=? AND id=?",
                 (observed["debit"], org, attempt["provider"]))
    conn.execute("UPDATE attempts SET state='reversed',updated_at=? WHERE org=? AND id=?",
                 (timestamp(), org, attempt["id"]))
    conn.execute("UPDATE payments SET reconciliation_state='exception' WHERE org=? AND id=?", (org, item))
    transition(conn, actor, row, "reversed", {"event": source, "evidence": attempt["id"]})


def provider_event(conn, actor, item, data, secret):
    require(actor, "finance")
    row = visible_payment(conn, actor, item)
    submission = identifier(data.get("submission"), "Submission")
    key = identifier(data.get("event_key"), "Event identifier")
    sequence = integer(data.get("sequence"), "Provider sequence", 1, 1000000)
    event = data.get("state")
    if event not in ("processing", "succeeded", "failed", "reversed"):
        raise Problem("Unsupported provider event state")
    attempt = conn.execute("SELECT * FROM attempts WHERE org=? AND payment=? AND submission=?",
                           (actor["org"], item, submission)).fetchone()
    if attempt is None:
        raise Problem("Submission not found", 404)
    if json.loads(attempt["quote"])["code"] == SANDBOX_CODE:
        raise Problem("Cashfree attempts require authenticated status evidence", 409)
    body = canonical({"submission": submission, "sequence": sequence, "state": event})
    existing = conn.execute("SELECT * FROM provider_events WHERE org=? AND event_key=?", (actor["org"], key)).fetchone()
    if existing:
        if existing["body"] != body:
            raise Problem("Provider event identifier conflicts", 409)
        return {"state": row["state"], "duplicate": True}
    conn.execute("INSERT INTO provider_events VALUES (?,?,?,?,?)",
                 (actor["org"], key, attempt["id"], body, timestamp()))
    if sequence <= attempt["sequence"]:
        audit(conn, actor, "provider_event_ignored", {"attempt": attempt["id"], "sequence": sequence}, item)
        return {"state": row["state"], "out_of_order": True}
    if event == "reversed":
        record_reversal(conn, actor, row, attempt, key)
    else:
        if attempt["state"] not in ("submitted", "processing", "unknown") or row["state"] not in ("submitted", "processing", "unknown"):
            raise Problem("Event cannot change a definitive attempt", 409)
        mandate = verified_contract(conn, actor, row, secret, active=False)
        instruction = {"submission": submission, "quote": json.loads(attempt["quote"]), "mandate": mandate}
        result = (SyntheticPayoutAdapter.confirmed(instruction) if event == "succeeded"
                  else {"state": event, "no_transfer": event == "failed", "reason": "Synthetic provider event"})
        _record_outcome(conn, actor, row, attempt, result, terminal_failure=True)
    conn.execute("UPDATE attempts SET sequence=? WHERE org=? AND id=?", (sequence, actor["org"], attempt["id"]))
    return {"state": visible_payment(conn, actor, item)["state"], "event": key}
