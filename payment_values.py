"""Exact money and time validation shared by the payment engines."""
import re

MAX_PAISE = 100_000_000
MAX_DEBIT_PAISE = 3 * MAX_PAISE
MAX_DEADLINE_HOURS = 720
MAX_SETTLEMENT_HOURS = 10_000
RUPEES = re.compile(r"([0-9]+)(?:\.([0-9]{1,2}))?")


def minor_units(value, field, *, positive=False, maximum=MAX_PAISE):
    minimum = 1 if positive else 0
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be integer paise between {minimum} and {maximum}")
    return value


def rupees_to_paise(value, field="Amount", *, positive=False, maximum=MAX_PAISE):
    match = RUPEES.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"{field} must be nonnegative rupees with at most two decimals")
    whole = match[1].lstrip("0") or "0"
    if len(whole) > 7:
        raise ValueError(f"{field} exceeds the supported amount")
    fraction = (match[2] or "").ljust(2, "0")
    return minor_units(int(whole) * 100 + int(fraction), field, positive=positive, maximum=maximum)


def hours(value, field, *, deadline=False):
    minimum, maximum = (1, MAX_DEADLINE_HOURS) if deadline else (0, MAX_SETTLEMENT_HOURS)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be an integer between {minimum} and {maximum} hours")
    return value
