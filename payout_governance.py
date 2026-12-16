"""SpendControl persistence, approvals, invoice obligations and signed mandates."""
from datetime import timedelta
import hashlib
import hmac
import json

from ops_store import Problem, audit, canonical, decode, owned, require, timestamp, token_for, utcnow
from payout_schemas import beneficiary, flag, identifier, integer, money, payment_request, text, zoned

STATES = {
    "draft": {"awaiting_approval", "rejected"},
    "awaiting_approval": {"authorized", "rejected"},
    "authorized": {"submitted", "rejected"},
    "submitted": {"processing", "unknown", "succeeded", "failed"},
    "processing": {"unknown", "succeeded", "failed"},
    "unknown": {"processing", "succeeded", "failed"},
    "succeeded": {"reversed"},
    "rejected": set(), "failed": set(), "reversed": set(),
}
ACTIVE_OBLIGATIONS = ("awaiting_approval", "authorized", "submitted", "processing", "unknown", "succeeded")
DEFAULT_POLICY = {
    "per_transaction": 200_000, "per_invoice": 500_000, "daily": 1_000_000, "monthly": 5_000_000,
    "human_threshold": 0, "allow_agents": True, "allow_installments": True, "expiry_hours": 48,
}


def transition(conn, actor, payment, state, detail=None):
    old = payment["state"]
    if state not in STATES[old]:
        raise Problem(f"Invalid transition from {old} to {state}", 409)
    result = conn.execute("UPDATE payments SET state=?,updated_at=? WHERE org=? AND id=? AND state=?",
                          (state, timestamp(), actor["org"], payment["id"], old))
    if result.rowcount != 1:
        raise Problem("Payment changed concurrently", 409)
    audit(conn, actor, "payment_state", {"from": old, "to": state, **(detail or {})}, payment["id"])


def current_policy(conn, org):
    row = conn.execute("SELECT * FROM spending_policies WHERE org=? ORDER BY version DESC LIMIT 1", (org,)).fetchone()
    if row is None:
        raise Problem("A finance operator must publish a spending policy first", 409)
    return decode(row, "body")


def publish_policy(conn, actor, data):
    require(actor, "finance")
    policy = {key: money(data.get(key), key, positive=key != "human_threshold")
              for key in ("per_transaction", "per_invoice", "daily", "monthly", "human_threshold")}
    if not policy["per_transaction"] <= policy["per_invoice"] <= policy["monthly"] or policy["daily"] > policy["monthly"]:
        raise Problem("Policy caps are contradictory")
    policy.update({
        "allow_agents": flag(data.get("allow_agents"), "Agent permission"),
        "allow_installments": flag(data.get("allow_installments"), "Installment permission"),
        "expiry_hours": integer(data.get("expiry_hours"), "Approval expiry hours", 1, 720),
    })
    org = actor["org"]
    version = conn.execute("SELECT COALESCE(MAX(version),0)+1 FROM spending_policies WHERE org=?", (org,)).fetchone()[0]
    conn.execute("INSERT INTO spending_policies VALUES (?,?,?,?,?)",
                 (org, version, canonical(policy), timestamp(), actor["id"]))
    audit(conn, actor, "policy_published", {"version": version})
    return current_policy(conn, org)


def create_agent(conn, actor, data):
    require(actor, "requester")
    name = text(data.get("name"), "Agent display name", 80)
    permissions = {
        "max_amount": money(data.get("max_amount"), "Agent payment cap", True),
        "beneficiaries": data.get("beneficiaries"),
    }
    beneficiaries = permissions["beneficiaries"]
    if not isinstance(beneficiaries, list) or not 1 <= len(beneficiaries) <= 20:
        raise Problem("An agent needs 1–20 permitted beneficiaries")
    for item in beneficiaries:
        integer(item, "Beneficiary", 1, 2**53 - 1)
        if not owned(conn, "beneficiaries", actor["org"], item)["verified_at"]:
            raise Problem("Agent permissions require verified beneficiaries")
    row = conn.execute("INSERT INTO agents(org,owner,name,permissions) VALUES (?,?,?,?)",
                       (actor["org"], actor["id"], name, canonical(permissions)))
    token = token_for(conn, actor["org"], actor["id"], row.lastrowid)
    audit(conn, actor, "agent_created", {"agent_id": row.lastrowid})
    return {"id": row.lastrowid, "token": token, "permissions": permissions}


def disable_agent(conn, actor, item):
    require(actor, "requester", "finance")
    agent = owned(conn, "agents", actor["org"], item)
    if actor["role"] == "requester" and agent["owner"] != actor["id"]:
        raise Problem("This agent belongs to another requester", 403)
    conn.execute("UPDATE agents SET enabled=0 WHERE org=? AND id=?", (actor["org"], item))
    conn.execute("DELETE FROM sessions WHERE org=? AND agent=?", (actor["org"], item))
    audit(conn, actor, "agent_disabled", {"agent_id": item})
    return {"id": item, "enabled": False}


def save_beneficiary(conn, actor, data, item=None):
    require(actor, "finance")
    name, alias = beneficiary(data)
    if item is None:
        cursor = conn.execute("INSERT INTO beneficiaries(org,name,account_alias) VALUES (?,?,?)",
                              (actor["org"], name, alias))
        item = cursor.lastrowid
    else:
        previous = owned(conn, "beneficiaries", actor["org"], item)
        if (previous["name"], previous["account_alias"]) == (name, alias):
            return dict(previous)
        conn.execute("""UPDATE beneficiaries SET name=?,account_alias=?,version=version+1,
                        verified_at=NULL,verified_by=NULL WHERE org=? AND id=?""",
                     (name, alias, actor["org"], item))
    audit(conn, actor, "beneficiary_saved_unverified", {"beneficiary_id": item})
    return dict(owned(conn, "beneficiaries", actor["org"], item))


def verify_beneficiary(conn, actor, item):
    require(actor, "finance")
    row = owned(conn, "beneficiaries", actor["org"], item)
    conn.execute("UPDATE beneficiaries SET verified_at=?,verified_by=? WHERE org=? AND id=?",
                 (timestamp(), actor["id"], actor["org"], item))
    audit(conn, actor, "beneficiary_verified", {"beneficiary_id": item, "version": row["version"]})
    return dict(owned(conn, "beneficiaries", actor["org"], item))


def create_invoice(conn, actor, data):
    require(actor, "finance")
    target = owned(conn, "beneficiaries", actor["org"], integer(data.get("beneficiary"), "Beneficiary", 1, 2**53-1))
    if not target["verified_at"]:
        raise Problem("Verify the beneficiary before recording an invoice", 409)
    installments = flag(data.get("installments", False), "Invoice installments")
    ref = identifier(data.get("reference"), "Invoice reference").upper()
    cursor = conn.execute(
        "INSERT INTO invoices(org,beneficiary,reference,total,currency,installments) VALUES (?,?,?,?,?,?)",
        (actor["org"], target["id"], ref, money(data.get("total"), "Invoice total", True), "INR", installments),
    )
    audit(conn, actor, "invoice_recorded", {"invoice_id": cursor.lastrowid, "reference": ref})
    return dict(owned(conn, "invoices", actor["org"], cursor.lastrowid))


def visible_payment(conn, actor, item):
    row = owned(conn, "payments", actor["org"], item)
    if actor["role"] in ("requester", "agent") and (
        row["requester"] != actor["id"] or (actor.get("agent") is not None and row["agent"] != actor["agent"])
    ):
        raise Problem("Payment not found", 404)
    return row


def amend_payment(conn, actor, item, data):
    require(actor, "requester", "agent")
    row = visible_payment(conn, actor, item)
    body = payment_request(data)
    existing = conn.execute(
        "SELECT * FROM payments WHERE org=? AND requester=? AND request_key=?",
        (actor["org"], actor["id"], body["request_key"]),
    ).fetchone()
    if existing:
        if existing["replaces"] == item and existing["body"] == canonical(body) and existing["agent"] == actor.get("agent"):
            return decode(existing, "body")
        raise Problem("Amendment key conflicts with an existing payment", 409)
    if row["state"] not in ("draft", "awaiting_approval", "authorized"):
        raise Problem("A submitted payment cannot be amended", 409)
    if body["invoice_id"] != row["invoice"]:
        raise Problem("Use a new request to change the invoice")
    transition(conn, actor, row, "rejected", {"reason": "Superseded by a new payment revision"})
    conn.execute("UPDATE mandates SET revoked_at=? WHERE org=? AND payment=? AND revoked_at IS NULL",
                 (timestamp(), actor["org"], item))
    conn.execute("UPDATE budget_entries SET reserved=0 WHERE org=? AND payment=?", (actor["org"], item))
    revised = create_payment(conn, actor, body)
    conn.execute("UPDATE payments SET revision=?,replaces=? WHERE org=? AND id=?",
                 (row["revision"] + 1, item, actor["org"], revised["id"]))
    record_decision(conn, actor, row, "superseded", f"Replaced by payment {revised['id']}")
    audit(conn, actor, "payment_revised", {"replaces": item, "revision": row["revision"] + 1}, revised["id"])
    return decode(visible_payment(conn, actor, revised["id"]), "body")


def _check_invoice(conn, row, body, policy, invoice):
    if invoice["total"] > policy["per_invoice"] or body["max_debit"] > policy["per_transaction"]:
        raise Problem("Invoice or requested debit exceeds policy")
    if body["partial"] and not (policy["allow_installments"] and invoice["installments"]):
        raise Problem("This invoice does not permit installments")
    if not body["partial"] and body["amount"] != invoice["total"]:
        raise Problem("An invoice must be paid in full unless installments are explicitly authorized")
    marks = ",".join("?" for _ in ACTIVE_OBLIGATIONS)
    committed = conn.execute(
        f"""SELECT COALESCE(SUM(CASE WHEN state='succeeded' THEN COALESCE(reviewed_credit,amount) ELSE amount END),0)
            FROM payments WHERE org=? AND invoice=? AND id<>? AND state IN ({marks})""",
        (row["org"], invoice["id"], row["id"], *ACTIVE_OBLIGATIONS),
    ).fetchone()[0]
    if committed + body["amount"] > invoice["total"]:
        raise Problem("This request would pay more than the invoice obligation", 409)


def create_payment(conn, actor, data):
    require(actor, "requester", "agent")
    body = payment_request(data)
    prior = conn.execute("SELECT * FROM payments WHERE org=? AND requester=? AND request_key=?",
                         (actor["org"], actor["id"], body["request_key"])).fetchone()
    if prior:
        if prior["body"] != canonical(body) or prior["agent"] != actor.get("agent"):
            raise Problem("Request key conflicts with an existing payment", 409)
        return decode(prior, "body")
    invoice = owned(conn, "invoices", actor["org"], body["invoice_id"])
    target = owned(conn, "beneficiaries", actor["org"], invoice["beneficiary"])
    policy = current_policy(conn, actor["org"])["body"]
    if not target["verified_at"] or zoned(body["deadline"], "Deadline") <= utcnow():
        raise Problem("Payment requires a verified beneficiary and a future deadline")
    if actor["role"] == "agent":
        permissions = actor["permissions"]
        if not policy["allow_agents"] or target["id"] not in permissions["beneficiaries"] or body["amount"] > permissions["max_amount"]:
            raise Problem("Agent is outside its spending permissions", 403)
    _check_invoice(conn, {"id": -1, "org": actor["org"]}, body, policy, invoice)
    now = timestamp()
    cursor = conn.execute("""INSERT INTO payments(org,requester,agent,invoice,beneficiary,beneficiary_version,amount,
                             state,request_key,body,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (actor["org"], actor["id"], actor.get("agent"), invoice["id"], target["id"], target["version"],
                           body["amount"], "draft", body["request_key"], canonical(body), now, now))
    audit(conn, actor, "payment_created", {"state": "draft", "invoice": invoice["id"]}, cursor.lastrowid)
    return decode(visible_payment(conn, actor, cursor.lastrowid), "body")


def budget_usage(conn, org):
    day, month = timestamp()[:10], timestamp()[:7]
    result = {}
    for label, prefix in (("daily", day), ("monthly", month)):
        row = conn.execute(
            """SELECT COALESCE(SUM(reserved),0) reserved,
                      MAX(0,COALESCE(SUM(CASE WHEN settled_at LIKE ? THEN spent ELSE 0 END),0)
                        - COALESCE(SUM(CASE WHEN refunded_at LIKE ? THEN refund ELSE 0 END),0)) spent
               FROM budget_entries WHERE org=?""", (prefix + "%", prefix + "%", org),
        ).fetchone()
        result[label] = dict(row)
    return result


def _approval_inputs(conn, row):
    body = json.loads(row["body"])
    policy = current_policy(conn, row["org"])
    invoice = owned(conn, "invoices", row["org"], row["invoice"])
    target = owned(conn, "beneficiaries", row["org"], row["beneficiary"])
    if not target["verified_at"] or target["version"] != row["beneficiary_version"]:
        raise Problem("Beneficiary changed. Create and approve a new request", 409)
    if zoned(body["deadline"], "Deadline") <= utcnow():
        raise Problem("Request deadline has passed", 409)
    if row["agent"] is not None:
        agent = owned(conn, "agents", row["org"], row["agent"])
        permissions = json.loads(agent["permissions"])
        if not (agent["enabled"] and policy["body"]["allow_agents"]
                and target["id"] in permissions["beneficiaries"] and row["amount"] <= permissions["max_amount"]):
            raise Problem("Agent permission is no longer valid", 403)
    _check_invoice(conn, row, body, policy["body"], invoice)
    return body, policy, invoice, target


def submit_request(conn, actor, item, secret):
    require(actor, "requester", "agent")
    row = visible_payment(conn, actor, item)
    body, policy, invoice, target = _approval_inputs(conn, row)
    transition(conn, actor, row, "awaiting_approval")
    queued = visible_payment(conn, actor, item)
    if invoice["total"] <= policy["body"]["human_threshold"] and body["max_debit"] <= policy["body"]["human_threshold"]:
        return _approve(conn, actor, queued, secret, automatic=True)
    return decode(queued, "body")


def _sign(secret, body):
    return hmac.new(secret.encode(), canonical(body).encode(), hashlib.sha256).hexdigest()


def _approve(conn, actor, row, secret, *, automatic=False):
    if row["state"] != "awaiting_approval":
        raise Problem("Payment is not awaiting approval", 409)
    body, policy, invoice, target = _approval_inputs(conn, row)
    usage = budget_usage(conn, actor["org"])
    for period in usage:
        if sum(usage[period].values()) + body["max_debit"] > policy["body"][period]:
            raise Problem(f"Insufficient {period} budget", 409)
    now = utcnow()
    cursor = conn.execute("INSERT INTO mandates(org,payment,version,body,signature) VALUES (?,?,?,'{}','')",
                          (actor["org"], row["id"], row["revision"]))
    mandate = {
        **{key: value for key, value in body.items() if key != "request_key"},
        "id": cursor.lastrowid, "version": row["revision"], "replaces_payment_id": row["replaces"],
        "organization_id": actor["org"], "payment_id": row["id"],
        "requester_id": row["requester"], "agent_id": row["agent"], "invoice_reference": invoice["reference"],
        "verified_beneficiary_id": target["id"], "beneficiary_version": target["version"],
        "beneficiary_name": target["name"], "beneficiary_alias": target["account_alias"],
        "approved_by": None if automatic else actor["id"], "approved_at": now.isoformat(),
        "approval_source": "internal_policy" if automatic else "authenticated_approver",
        "policy_version": policy["version"], "revocation_status": "active",
        "expires_at": min(zoned(body["deadline"], "Deadline"),
                          now + timedelta(hours=policy["body"]["expiry_hours"])).isoformat(),
    }
    from cashfree_sandbox import CODE as SANDBOX_CODE, beneficiary_mapping

    if SANDBOX_CODE in body["providers"]:
        mandate["cashfree_sandbox_beneficiary"] = beneficiary_mapping(mandate)
    conn.execute("UPDATE mandates SET body=?,signature=? WHERE org=? AND id=?",
                 (canonical(mandate), _sign(secret, mandate), actor["org"], cursor.lastrowid))
    conn.execute("INSERT INTO budget_entries(payment,org,reserved,allocated_at) VALUES (?,?,?,?)",
                 (row["id"], actor["org"], body["max_debit"], now.isoformat()))
    record_decision(conn, actor, row, "approved", mandate["approval_source"], automatic=automatic)
    transition(conn, actor, row, "authorized", {"mandate_id": cursor.lastrowid, "reserved": body["max_debit"]})
    return {**decode(visible_payment(conn, actor, row["id"]), "body"), "mandate": mandate}


def record_decision(conn, actor, row, decision, reason, *, automatic=False):
    conn.execute("INSERT INTO approvals(org,payment,actor,decision,reason,created_at) VALUES (?,?,?,?,?,?)",
                 (actor["org"], row["id"], None if automatic else actor["id"], decision, reason, timestamp()))
    audit(conn, actor, "approval_" + decision, {"reason": reason}, row["id"])


def decide(conn, actor, item, data, secret):
    require(actor, "approver")
    row = visible_payment(conn, actor, item)
    if row["requester"] == actor["id"]:
        raise Problem("Approvers cannot approve their own requests", 403)
    if row["state"] != "awaiting_approval":
        raise Problem("Payment is not awaiting approval", 409)
    if data.get("decision") == "approve":
        return _approve(conn, actor, row, secret)
    if data.get("decision") != "reject":
        raise Problem("Decision must be approve or reject")
    reason = text(data.get("reason"), "Rejection reason")
    record_decision(conn, actor, row, "rejected", reason)
    transition(conn, actor, row, "rejected", {"reason": reason})
    return decode(visible_payment(conn, actor, item), "body")


def verified_contract(conn, actor, row, secret, *, active=True):
    record = conn.execute("SELECT * FROM mandates WHERE org=? AND payment=?", (actor["org"], row["id"])).fetchone()
    if record is None:
        raise Problem("An approved mandate is required", 409)
    body = json.loads(record["body"])
    if (not hmac.compare_digest(record["signature"], _sign(secret, body))
            or (body["id"], body["payment_id"], body["organization_id"], body["version"])
            != (record["id"], row["id"], row["org"], record["version"])):
        raise Problem("Mandate integrity verification failed", 409)
    expected = json.loads(row["body"])
    if any(body[key] != value for key, value in expected.items() if key != "request_key"):
        raise Problem("Payment details differ from the approved mandate", 409)
    if active:
        if record["revoked_at"] or zoned(body["expires_at"], "Approval expiry") <= utcnow():
            raise Problem("Mandate is expired or revoked", 409)
        if body["policy_version"] != current_policy(conn, actor["org"])["version"]:
            raise Problem("Policy changed. Create and approve a new request", 409)
        target = owned(conn, "beneficiaries", actor["org"], body["verified_beneficiary_id"])
        if not target["verified_at"] or target["version"] != body["beneficiary_version"]:
            raise Problem("Beneficiary changed. Create and approve a new request", 409)
        if row["agent"] is not None and not owned(conn, "agents", actor["org"], row["agent"])["enabled"]:
            raise Problem("Agent access was revoked", 409)
    return {**body, "revoked_at": record["revoked_at"]}


def revoke(conn, actor, item, data):
    require(actor, "approver", "finance")
    row = visible_payment(conn, actor, item)
    reason = text(data.get("reason"), "Revocation or cancellation reason")
    if row["state"] not in ("draft", "awaiting_approval", "authorized", "submitted", "processing", "unknown"):
        raise Problem("This payment cannot be revoked", 409)
    conn.execute("UPDATE mandates SET revoked_at=COALESCE(revoked_at,?) WHERE org=? AND payment=?",
                 (timestamp(), actor["org"], item))
    if row["state"] in ("draft", "awaiting_approval", "authorized"):
        conn.execute("UPDATE budget_entries SET reserved=0 WHERE org=? AND payment=?", (actor["org"], item))
        transition(conn, actor, row, "rejected", {"reason": reason})
    record_decision(conn, actor, row, "revoked", reason)
    return decode(visible_payment(conn, actor, item), "body")
