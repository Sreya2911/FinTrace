"""Cashfree Payouts V2 sandbox. External execution is explicitly organization-scoped."""
import base64
from decimal import Decimal
import hashlib
import hmac
import json
import os
import re
import time
from uuid import UUID

from integration_http import UpstreamError, request_json
from ops_store import Problem, timestamp
from payment_values import MAX_DEBIT_PAISE
from payout_schemas import zoned

CODE = "CASHFREE_SANDBOX"
HOST = "sandbox.cashfree.com"
ENDPOINT = "/payout/transfers"
VERSION = "2024-01-01"
BENEFICIARY = re.compile(r"[A-Za-z0-9_-]{1,50}")
WEBHOOK_EVENTS = {
    "TRANSFER_ACKNOWLEDGED", "TRANSFER_SUCCESS", "TRANSFER_FAILED",
    "TRANSFER_REVERSED", "TRANSFER_REJECTED",
}


def external_id(submission):
    return UUID(submission).hex


def configured(actor):
    if (os.environ.get("FINTRACE_PUBLIC_DEMO") == "1"
            or os.environ.get("FINTRACE_SANDBOX_ENABLED") != "1"
            or not actor.get("slug")
            or actor["slug"] != os.environ.get("FINTRACE_CASHFREE_ORG")
            or not os.environ.get("CASHFREE_PAYOUT_CLIENT_ID")
            or not os.environ.get("CASHFREE_PAYOUT_CLIENT_SECRET")):
        return None
    return CashfreeSandbox(os.environ["CASHFREE_PAYOUT_CLIENT_ID"],
                           os.environ["CASHFREE_PAYOUT_CLIENT_SECRET"],
                           os.environ.get("CASHFREE_PAYOUT_SIGNATURE"))


def beneficiary_mapping(mandate):
    raw = os.environ.get("FINTRACE_CASHFREE_BENEFICIARIES", "{}")
    try:
        mappings = json.loads(raw) if len(raw) <= 16000 else {}
    except ValueError:
        return None
    alias = mandate["beneficiary_alias"]
    if not isinstance(mappings, dict) or not alias.startswith("sbx-"):
        return None
    result = mappings.get(f"{alias}:v{mandate['beneficiary_version']}")
    return result if isinstance(result, str) and BENEFICIARY.fullmatch(result) else None


def _paise(value):
    if not isinstance(value, (int, Decimal, str)) or isinstance(value, bool) or len(str(value)) > 32:
        raise ValueError("Missing or invalid payout amount")
    amount = Decimal(value)
    if not amount.is_finite() or not 0 <= amount <= Decimal(MAX_DEBIT_PAISE) / 100:
        raise ValueError("Invalid payout amount")
    nominal = amount.as_tuple()
    if nominal.exponent < -2 and any(nominal.digits[nominal.exponent + 2:]):
        raise ValueError("Fractional paise in payout response")
    return int(amount * 100)


class CashfreeSandbox:
    def __init__(self, client_id, secret, ip_signature=None, transport=request_json):
        self.headers = {"x-api-version": VERSION, "x-client-id": client_id, "x-client-secret": secret,
                        "Content-Type": "application/json", "Accept": "application/json"}
        if ip_signature:
            self.headers["x-cf-signature"] = ip_signature
        self.transport = transport

    def submit(self, instruction):
        quote, mandate = instruction["quote"], instruction["mandate"]
        transfer_id = external_id(instruction["submission"])
        if quote["code"] != CODE or not quote.get("sandbox_beneficiary"):
            raise Problem("Only a mapped sandbox quote can use this adapter", 409)
        if mandate["currency"] != "INR" or not 100 <= mandate["amount"] <= 100000 or quote["method"] != "bank_transfer":
            raise Problem("Sandbox requires INR bank transfers from ₹1 to ₹1,000", 409)
        payload = {"transfer_id": transfer_id, "transfer_currency": "INR", "transfer_mode": "banktransfer",
                   "beneficiary_details": {"beneficiary_id": quote["sandbox_beneficiary"]}}
        rupees, paise = divmod(mandate["amount"], 100)
        # Emit a JSON number from integer minor units without passing through float.
        raw = (json.dumps(payload)[:-1] + f',"transfer_amount":{rupees}.{paise:02d}' + "}").encode()
        return self._call("POST", ENDPOINT, instruction, raw)

    def lookup(self, instruction):
        transfer_id = external_id(instruction["submission"])
        return self._call("GET", ENDPOINT + "?transfer_id=" + transfer_id, instruction)

    def _call(self, method, path, instruction, body=None):
        try:
            response = self.transport(HOST, method, path,
                                      {**self.headers, "x-request-id": external_id(instruction["submission"])}, body)
        except UpstreamError as error:
            code = error.status
            category = ("rate limited" if code == 429 else "authentication or allowlist error" if code in (401, 403)
                        else "reference not yet found" if code == 404 else "request conflict" if code == 409
                        else "provider response unavailable")
            return {"state": "unknown", "reason": f"Cashfree sandbox {category}; retain original submission"}
        return self.interpret(response, instruction, lookup=method == "GET")

    @staticmethod
    def interpret(response, instruction, *, lookup):
        if response.get("transfer_id") != external_id(instruction["submission"]):
            return {"state": "unknown", "reason": "Sandbox response transfer reference did not match"}
        reference = str(response.get("cf_transfer_id", ""))
        reference = reference if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", reference) else None
        result = {"provider_reference": reference}
        status, code = response.get("status"), response.get("status_code")
        if lookup and status in ("FAILED", "REJECTED") and code in (
            "INVALID_BENE_DETAILS", "INVALID_BENE_ID", "INVALID_MODE_FOR_PYID",
            "INVALID_ACCOUNT", "INVALID_IFSC", "ACCOUNT_CLOSED", "REJECTED", "FAILED",
            "TRANSFER_FAILED", "TRANSFER_REJECTED", "INVALID_BENE_ACCOUNT_OR_IFSC", "INVALID_ACCOUNT_FAIL",
            "BENE", "INVALID_IFSC_FAIL", "INSUFFICIENT_BALANCE",
        ):
            return {**result, "state": "failed", "no_transfer": True, "reason": "Sandbox status confirmed non-transfer"}
        if not lookup or status in ("RECEIVED", "PENDING", "PROCESSING") or code == "SENT_TO_BENEFICIARY":
            return {**result, "state": "processing", "reason": "Awaiting definitive Cashfree sandbox status"}
        reversal_codes = {"REVERSED", "ACCOUNT_BLOCKED", "FAILED", "NRE_ACCOUNT_FAIL",
                          "RETURNED_FROM_BENEFICIARY", "BENE_BANK_DECLINED", "IMPS_MODE_FAIL",
                          "DEST_LIMIT_REACHED", "INVALID_ACCOUNT_FAIL", "BENE_NAME_DIFFERS"}
        if (status, code) != ("SUCCESS", "COMPLETED") and not (status == "REVERSED" and code in reversal_codes):
            return {**result, "state": "unknown", "reason": "Sandbox status is not definitive"}
        try:
            mandate = instruction["mandate"]
            beneficiary = response.get("beneficiary_details") or {}
            principal = _paise(response.get("transfer_amount"))
            fee, tax = _paise(response.get("transfer_service_charge")), _paise(response.get("transfer_service_tax"))
            if (principal != mandate["amount"] or beneficiary.get("beneficiary_id") != instruction["quote"]["sandbox_beneficiary"]
                    or response.get("transfer_currency", "INR") != "INR"):
                raise ValueError("Provider receipt conflicts with transfer identity")
            arrived_at = zoned(response["updated_on"], "Provider status time")
            started_at = zoned(instruction["started_at"], "Attempt start")
            duration = max(0, (arrived_at - started_at).total_seconds())
        except (ValueError, ArithmeticError, KeyError, AttributeError):
            return {**result, "state": "unknown", "reason": "Sandbox receipt is incomplete or conflicts with the instruction"}
        receipt = {"source": "cashfree_sandbox_provider_report", "submission": instruction["submission"],
                   "provider_reference": reference, "principal": principal, "debit": principal + fee + tax,
                   "credit": None, "provider_reported_credit": principal if status == "SUCCESS" else None,
                   "fee": fee, "tax": tax, "currency": "INR", "hours": int((duration + 3599) // 3600),
                   "beneficiary_id": mandate["verified_beneficiary_id"], "occurred_at": arrived_at.isoformat(),
                   "verified_at": timestamp()}
        return {**result, "state": "succeeded" if status == "SUCCESS" else "reversed", "observed": receipt}


def authenticate_webhook(raw, headers, secret, *, now=None):
    signature = headers.get("x-webhook-signature", "")
    stamp = headers.get("x-webhook-timestamp", "")
    if not secret or not isinstance(stamp, str) or not re.fullmatch(r"\d{10}|\d{13}", stamp):
        raise Problem("Invalid webhook timestamp or configuration", 401)
    epoch = int(stamp) / (1000 if len(stamp) == 13 else 1)
    if abs((time.time() if now is None else now) - epoch) > 300:
        raise Problem("Webhook timestamp is outside the accepted window", 401)
    expected = base64.b64encode(hmac.new(secret.encode(), stamp.encode() + raw, hashlib.sha256).digest()).decode()
    if not isinstance(signature, str) or not hmac.compare_digest(signature.encode(), expected.encode()):
        raise Problem("Invalid webhook signature", 401)
    try:
        payload = json.loads(raw)
        event = payload["type"]
        data = payload["data"]
        submission = str(UUID(data["transfer_id"]))
    except (TypeError, KeyError, ValueError, AttributeError):
        raise Problem("Invalid signed webhook payload", 400) from None
    if event not in WEBHOOK_EVENTS:
        raise Problem("Unsupported payout webhook event", 400)
    identity = hashlib.sha256(raw).hexdigest()
    return submission, event, identity
