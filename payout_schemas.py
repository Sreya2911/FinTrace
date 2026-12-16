"""Structured synthetic payout requests and shared Phase 2 validation."""
from datetime import datetime, timezone
import re

from ops_store import Problem
from payment_values import MAX_DEBIT_PAISE, minor_units
from spendcontrol import recipient_name

IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
METHODS = ("bank_transfer", "instant")
AMOUNT_LIMIT = MAX_DEBIT_PAISE


def identifier(value, field):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise Problem(f"{field} must be a valid identifier")
    return value


def text(value, field, size=200):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= size:
        raise Problem(f"{field} must be nonblank text up to {size} characters")
    return value.strip()


def integer(value, field, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise Problem(f"{field} must be an integer from {lower} to {upper}")
    return value


def money(value, field, positive=False, maximum=AMOUNT_LIMIT):
    return minor_units(value, field, positive=positive, maximum=maximum)


def flag(value, field):
    if type(value) is not bool:
        raise Problem(f"{field} must be true or false")
    return value


def zoned(value, field):
    if not isinstance(value, str) or len(value) > 40:
        raise Problem(f"{field} must be an ISO timestamp with timezone")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Problem(f"{field} must be an ISO timestamp with timezone") from None
    if parsed.utcoffset() is None:
        raise Problem(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def choices(values, field, allowed=None):
    if not isinstance(values, list) or not values or len(values) > 20:
        raise Problem(f"{field} must contain 1–20 values")
    checked = [identifier(value, field) for value in values]
    if len(set(checked)) != len(values) or (allowed and any(value not in allowed for value in checked)):
        raise Problem(f"Invalid or repeated {field}")
    return checked


def record_id(value, field="record id"):
    return integer(value, field, 1, 2**53 - 1)


def beneficiary(data):
    return recipient_name(data.get("name")), identifier(data.get("account_alias"), "Synthetic account alias")


def payment_request(data):
    amount = money(data.get("amount"), "Required credit", True)
    cap = money(data.get("max_debit"), "Maximum debit", True)
    fees = money(data.get("max_fees"), "Maximum cumulative charges")
    if cap < amount or fees > cap - amount:
        raise Problem("Debit cap must cover credit and the allowed cumulative charges")
    currency = data.get("currency", "INR")
    if currency != "INR":
        raise Problem("This payout workspace supports INR")
    return {
        "invoice_id": record_id(data.get("invoice_id"), "Invoice"),
        "amount": amount, "max_debit": cap, "max_fees": fees, "currency": currency,
        "deadline": zoned(data.get("deadline"), "Settlement deadline").isoformat(),
        "providers": choices(data.get("providers"), "Providers"),
        "methods": choices(data.get("methods"), "Payment methods", METHODS),
        "partial": flag(data.get("partial", False), "Allow installments"),
        "request_key": identifier(data.get("request_key"), "Request key"),
    }
