"""Orchestrate an outbound supplier payment using synthetic provider fixtures."""
from spendcontrol import authorize, validate_intent, validate_request
from payroute import candidates, execute, safe_to_fail_over
from payreconcile import reconcile
from payreplay import replay

PROVIDERS = [
    {"id": "A", "name": "Gateway A", "fee": 1000, "tax": 0, "estimate": 12, "available": True},
    {"id": "B", "name": "Gateway B", "fee": 1500, "tax": 0, "estimate": 6, "available": True},
    {"id": "C", "name": "Gateway C", "fee": 2500, "tax": 0, "estimate": 2, "available": True},
]
SCENARIOS = {
    "late": "Gateway A settles late",
    "short": "Gateway A credits too little",
    "unknown": "Gateway A times out after submission",
    "blocked": "Request recipient differs from approval",
    "normal": "Normal payment",
    "fee": "Gateway A charges an unexpected fee",
    "outage": "Gateway A unavailable before routing",
    "recipient": "Gateway A settlement recipient mismatch",
    "presubmit": "Gateway A fails before submission",
}
SCENARIO_DETAILS = {
    "late": "Gateway A settles after 48 hours. The other gateways follow their normal fixtures.",
    "short": "Gateway A credits up to ₹50 less than the approved amount.",
    "unknown": "Gateway A times out after submission. Its transfer and settlement values remain unknown.",
    "blocked": "The default request changes the payee. SpendControl evaluates your request before routing.",
    "normal": "Each gateway succeeds with its quoted fees and estimated settlement time.",
    "fee": "Gateway A charges ₹20 more than its quoted fee.",
    "outage": "Gateway A is unavailable at route selection. Other eligible gateways can be chosen.",
    "recipient": "Gateway A confirms a different recipient in its settlement fixture.",
    "presubmit": "Gateway A rejects the payment before submission. A fallback requires another eligible route.",
}


def _event(result, stage, status, detail):
    result["audit"].append({"stage": stage, "status": status, "detail": detail})


def _skip(result, stages, reason):
    for stage in stages:
        _event(result, stage, "skipped", reason)


def _fixtures(scenario, request):
    outcomes = {}
    for provider in PROVIDERS:
        principal = request["amount"]
        fee, tax = provider["fee"], provider["tax"]
        outcomes[provider["id"]] = {
            "kind": "succeeded",
            "settlement": {
                "principal": principal, "fee": fee, "tax": tax, "credit": principal,
                "debit": principal + fee + tax, "hours": provider["estimate"],
                "recipient": request["recipient"],
            },
        }
    if scenario == "unknown":
        outcomes["A"] = {"kind": "unknown", "reason": "Gateway A timed out after submission."}
    elif scenario == "presubmit":
        outcomes["A"] = {
            "kind": "failed_before_submission",
            "reason": "Gateway A rejected the payment before submission; no funds transferred.",
        }
    else:
        settlement = outcomes["A"]["settlement"]
        if scenario == "late":
            settlement["hours"] = 48
        elif scenario == "short":
            settlement["credit"] = max(0, settlement["principal"] - 5000)
        elif scenario == "fee":
            settlement["fee"] += 2000
            settlement["debit"] += 2000
        elif scenario == "recipient":
            settlement["recipient"] = "Different recipient"
    return outcomes


def simulate(
    scenario="late", amount=100000, max_debit=102000, deadline=24,
    recipient="Supplier One", request_recipient=None, request_amount=None,
):
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    intent = validate_intent({
        "recipient": recipient, "amount": amount, "max_debit": max_debit, "deadline": deadline,
    })
    request = validate_request({
        "recipient": request_recipient if request_recipient is not None else (
            "Unknown merchant" if scenario == "blocked" else intent["recipient"]
        ),
        "amount": amount if request_amount is None else request_amount,
    })
    authorization = authorize(intent, request)
    result = {
        "schema_version": 2, "scenario": scenario, "scenario_detail": SCENARIO_DETAILS[scenario],
        "intent": intent, "request": request, "authorization": authorization,
        "state": "blocked", "states": ["blocked"], "routes": [], "selected": None, "execution_provider": None,
        "attempts": [], "execution": None, "reconciliation": None, "replay": [], "repair": None,
        "recommendation": None, "audit": [], "mode": "synthetic simulation",
    }
    _event(result, "Intent", "executed", "Original mandate recorded.")
    if authorization["status"] == "blocked":
        reason = "SpendControl denied the request."
        _event(result, "SpendControl", "blocked", " ".join(authorization["reasons"]))
        _skip(result, ("PayRoute", "Execution", "PayReconcile", "PayReplay"), reason)
        result["recommendation"] = "Request denied. Routing, execution, reconciliation and replay were skipped."
        return result
    result["state"] = "authorized"
    result["states"] = ["authorized"]
    _event(result, "SpendControl", "executed", "Request authorized.")
    providers = [
        {**provider, "available": False} if scenario == "outage" and provider["id"] == "A" else provider
        for provider in PROVIDERS
    ]
    result["routes"] = candidates(intent, providers)
    eligible = [provider for provider in result["routes"] if provider["eligible"]]
    if not eligible:
        reason = "No provider meets the original constraints."
        _event(result, "PayRoute", "blocked", reason)
        _skip(result, ("Execution", "PayReconcile", "PayReplay"), reason)
        result["state"] = "skipped"
        result["states"].append("skipped")
        result["recommendation"] = "No eligible provider. Obtain new human authorization if constraints need to change."
        return result

    outcomes = _fixtures(scenario, request)
    chosen = eligible[0]
    result["selected"] = chosen["id"]
    _event(result, "PayRoute", "executed", f"Selected {chosen['name']}.")
    for provider in eligible:
        attempt = execute(intent, provider, outcomes[provider["id"]])
        result["attempts"].append(attempt)
        result["execution"] = attempt
        result["execution_provider"] = provider["id"]
        result["state"] = attempt["status"]
        result["states"].extend(attempt["states"])
        audit_status = "failed" if attempt["status"] == "failed" else "executed"
        _event(result, "Execution", audit_status, f"{provider['name']}: {attempt['reason'] or attempt['status']}")
        chosen = provider
        if not safe_to_fail_over(attempt):
            break
    if result["state"] == "failed":
        reason = "The attempt failed before submission and no eligible fallback remained."
        _skip(result, ("PayReconcile", "PayReplay"), reason)
        result["recommendation"] = reason
        return result

    execution = result["execution"]
    recon = reconcile(intent, chosen, execution)
    result["reconciliation"] = recon
    _event(result, "PayReconcile", "executed", f"{recon['financial']} / {recon['intent_status']}")
    result["replay"], result["recommendation"], result["repair"] = replay(
        intent, result["routes"], chosen, outcomes, execution, recon,
    )
    if len(result["attempts"]) > 1:
        summary = f"Safe failover to {chosen['name']} after a confirmed pre-submission failure."
        result["recommendation"] = f"{summary} {result['recommendation']}"
    _event(result, "PayReplay", "executed", result["recommendation"])
    return result
