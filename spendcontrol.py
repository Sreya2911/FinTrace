"""Authorize an outbound supplier payment against its original intent."""
from payment_values import hours, minor_units


def recipient_name(value, field="Recipient"):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100:
        raise ValueError(f"{field} must be 1–100 characters")
    return value.strip()


def validate_intent(intent):
    if not isinstance(intent, dict):
        raise ValueError("Intent must be an object")
    return {
        "recipient": recipient_name(intent.get("recipient")),
        "amount": minor_units(intent.get("amount"), "amount", positive=True),
        "max_debit": minor_units(intent.get("max_debit"), "max_debit", positive=True),
        "deadline": hours(intent.get("deadline"), "deadline", deadline=True),
    }


def validate_request(request):
    if not isinstance(request, dict):
        raise ValueError("Request must be an object")
    return {
        "recipient": recipient_name(request.get("recipient"), "Requested recipient"),
        "amount": minor_units(request.get("amount"), "request amount", positive=True),
    }


def authorize(intent, request):
    intent = validate_intent(intent)
    request = validate_request(request)
    reasons = []
    if request["recipient"] != intent["recipient"]:
        reasons.append("Recipient differs from the approved intent.")
    if request["amount"] != intent["amount"]:
        reasons.append("Requested amount differs from the approved amount.")
    if request["amount"] > intent["max_debit"]:
        reasons.append("Principal alone exceeds the total debit limit.")
    return {"status": "blocked" if reasons else "approved", "reasons": reasons}
