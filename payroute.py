"""Rank available providers and model synthetic execution attempts."""
from payment_values import MAX_DEBIT_PAISE, hours, minor_units
from spendcontrol import recipient_name, validate_intent


def candidates(intent, providers):
    intent = validate_intent(intent)
    if not isinstance(providers, list) or not 1 <= len(providers) <= 20:
        raise ValueError("Supply 1–20 providers")
    result = []
    ids = set()
    for provider in providers:
        if (
            not isinstance(provider, dict)
            or not isinstance(provider.get("id"), str)
            or not provider["id"].strip()
            or provider["id"] in ids
            or not isinstance(provider.get("name"), str)
            or not provider["name"].strip()
            or type(provider.get("available")) is not bool
        ):
            raise ValueError("Invalid provider or duplicate provider ID")
        ids.add(provider["id"])
        fee = minor_units(provider.get("fee"), "provider fee")
        tax = minor_units(provider.get("tax", 0), "provider tax")
        estimate = hours(provider.get("estimate"), "provider estimate", deadline=True)
        charges = fee + tax
        expected_debit = intent["amount"] + charges
        reasons = []
        if not provider["available"]:
            reasons.append("Provider unavailable")
        if expected_debit > intent["max_debit"]:
            reasons.append("Total debit including fee and tax exceeds approved cap")
        if estimate > intent["deadline"]:
            reasons.append("Estimated settlement misses deadline")
        result.append({
            **provider, "fee": fee, "tax": tax, "charges": charges,
            "expected_debit": expected_debit, "eligible": not reasons, "reasons": reasons,
        })
    return sorted(result, key=lambda p: (not p["eligible"], p["charges"], p["estimate"], p["id"]))


def expected_values(intent, provider):
    principal = intent["amount"]
    fee, tax = provider["fee"], provider.get("tax", 0)
    return {
        "principal": principal, "credit": principal, "debit": principal + fee + tax,
        "fee": fee, "tax": tax, "recipient": intent["recipient"],
    }


def execute(intent, provider, outcome):
    expected = expected_values(intent, provider)
    kind = outcome["kind"]
    observed = dict.fromkeys((*expected, "hours"))
    if kind == "failed_before_submission":
        status, states, transferred = "failed", ["failed"], False
    elif kind == "unknown":
        status, states, transferred = "unknown", ["submitted", "processing", "unknown"], None
    elif kind == "succeeded":
        receipt = outcome["settlement"]
        observed = {
            "principal": minor_units(receipt.get("principal"), "settled principal", positive=True),
            "fee": minor_units(receipt.get("fee"), "settled fee"),
            "tax": minor_units(receipt.get("tax"), "settled tax"),
            "credit": minor_units(receipt.get("credit"), "beneficiary credit"),
            "debit": minor_units(receipt.get("debit"), "sender debit", maximum=MAX_DEBIT_PAISE),
            "hours": hours(receipt.get("hours"), "settlement time"),
            "recipient": recipient_name(receipt.get("recipient"), "Settled recipient"),
        }
        status, states, transferred = "succeeded", ["submitted", "processing", "succeeded"], True
    else:
        raise ValueError("Unsupported synthetic execution outcome")
    return {
        "provider": provider["id"], "status": status, "states": states,
        "funds_transferred": transferred,
        "reason": outcome.get("reason"), "expected": expected, "observed": observed,
        **observed, "expected_credit": expected["credit"],
    }


def safe_to_fail_over(attempt):
    return attempt["states"] == ["failed"] and attempt["funds_transferred"] is False
