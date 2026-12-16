"""HTTP-oriented boundary for organization-scoped payout operations."""
import re
import json
from datetime import timedelta

from anomaly_model import availability as ml_status, fit as fit_model, score_record
from cashfree_sandbox import configured as sandbox_configured
from fintrace_assistant import ai_status, ask, extract
from payout_schemas import text, zoned

from ops_store import (Problem, audit, authenticate, canonical, decode, digest, login, migrate, owned,
                       provision, require, timestamp, transaction)
from payout_evidence import evidence_rows, import_evidence, link_evidence, reconcile_payment, safe_csv, update_exception
from payout_governance import (DEFAULT_POLICY, amend_payment, budget_usage, create_agent, create_invoice, create_payment,
                              decide, disable_agent, publish_policy, revoke, save_beneficiary, submit_request,
                              verified_contract, verify_beneficiary, visible_payment)
from payout_routing import DEFAULT_PROVIDERS, execute_payment, provider_config, provider_event, quotes, recover
from paysim import SCENARIOS, compare

RESOURCE = re.compile(r"/api/v2/([a-z-]+)(?:/([1-9][0-9]{0,14})(?:/([a-z-]+))?|/([a-z-]+))?")


class Download:
    def __init__(self, data):
        self.data = data.encode("utf-8")


def seed_demo(path, password):
    migrate(path)
    with transaction(path, write=True) as conn:
        if conn.execute("SELECT 1 FROM organizations WHERE slug='synthetic-demo'").fetchone():
            return False
        for role in ("requester", "approver", "finance"):
            org = provision(conn, "synthetic-demo", role, role, password)
        user = conn.execute("SELECT id FROM users WHERE org=? AND role='finance'", (org,)).fetchone()
        actor = {"org": org, "id": user[0], "role": "finance"}
        publish_policy(conn, actor, DEFAULT_POLICY)
        target = save_beneficiary(conn, actor, {"name": "Sample Components", "account_alias": "demo-supplier"})
        verify_beneficiary(conn, actor, target["id"])
        create_invoice(conn, actor, {"beneficiary": target["id"], "reference": "INV-DEMO-001",
                                      "total": 100000, "installments": True})
        for provider in DEFAULT_PROVIDERS:
            provider_config(conn, actor, {**provider, "funding": 20_000_000})
    return True


def _list_payments(conn, actor):
    sql = "SELECT * FROM payments WHERE org=?"
    params = [actor["org"]]
    if actor["role"] in ("requester", "agent"):
        sql += " AND requester=?"
        params.append(actor["id"])
    if actor["role"] == "agent":
        sql += " AND agent=?"
        params.append(actor["agent"])
    return [decode(row, "body") for row in conn.execute(sql + " ORDER BY id DESC LIMIT 200", params)]


def _details(conn, actor, item, secret):
    row = visible_payment(conn, actor, item)
    p = decode(row, "body")
    p["attempts"] = [decode(attempt, "quote", "observed") for attempt in conn.execute(
        "SELECT * FROM attempts WHERE org=? AND payment=? ORDER BY id", (actor["org"], item))]
    p["audit"] = [decode(event, "detail") for event in conn.execute(
        "SELECT * FROM payout_audit WHERE org=? AND payment=? ORDER BY id", (actor["org"], item))]
    for attempt in p["attempts"]:
        status_job = conn.execute("""SELECT state,tries,due_at,provider_reference,last_result
                                     FROM payout_poll_jobs WHERE org=? AND attempt=?""",
                                  (actor["org"], attempt["id"])).fetchone()
        if status_job:
            attempt["environment"] = "cashfree_sandbox"
            attempt["status_polling"] = dict(status_job)
    p["approvals"] = [dict(event) for event in conn.execute(
        "SELECT * FROM approvals WHERE org=? AND payment=? ORDER BY id", (actor["org"], item))]
    p["budget"] = None
    entry = conn.execute("SELECT * FROM budget_entries WHERE org=? AND payment=?", (actor["org"], item)).fetchone()
    if entry:
        p["budget"] = dict(entry)
        p["mandate"] = verified_contract(conn, actor, row, secret, active=False)
    return p


def _context(conn, actor):
    org = actor["org"]
    users = []
    agents = []
    policy = None
    budget = None
    if actor["role"] != "agent":
        active = conn.execute("SELECT * FROM spending_policies WHERE org=? ORDER BY version DESC LIMIT 1", (org,)).fetchone()
        policy = decode(active, "body") if active else None
        budget = budget_usage(conn, org)
        users = [dict(row) for row in conn.execute("SELECT id,username,role FROM users WHERE org=? AND role='finance'", (org,))]
        query = "SELECT * FROM agents WHERE org=?"
        if actor["role"] == "requester":
            query += " AND owner=?"
        params = (org, actor["id"]) if actor["role"] == "requester" else (org,)
        if actor["role"] in ("finance", "requester"):
            agents = [decode(row, "permissions") for row in conn.execute(query, params)]
    beneficiaries = [dict(row) for row in conn.execute("SELECT * FROM beneficiaries WHERE org=? ORDER BY id", (org,))]
    invoices = [dict(row) for row in conn.execute("SELECT * FROM invoices WHERE org=? ORDER BY id", (org,))]
    if actor["role"] == "agent":
        permitted = actor["permissions"]["beneficiaries"]
        beneficiaries = [row for row in beneficiaries if row["id"] in permitted and row["verified_at"]]
        invoices = [row for row in invoices if row["beneficiary"] in permitted]
    return {
        "actor": {key: actor[key] for key in ("id", "username", "role", "slug", "agent")},
        "payments": _list_payments(conn, actor), "policy": policy, "budget": budget,
        "beneficiaries": beneficiaries, "invoices": invoices, "finance_users": users, "agents": agents,
        "providers": [decode(row, "body") for row in conn.execute("SELECT * FROM provider_configs WHERE org=?", (org,))],
        "simulation_scenarios": SCENARIOS,
        "integrations": integration_status(actor, conn),
    }


def integration_status(actor, conn):
    enabled = actor["role"] == "finance" and sandbox_configured(actor) is not None
    confirmed = enabled and bool(conn.execute(
        """SELECT 1 FROM payout_poll_jobs j JOIN attempts a ON a.id=j.attempt AND a.org=j.org
           WHERE j.org=? AND a.state IN ('succeeded','reversed') AND a.observed IS NOT NULL
           AND j.provider_reference IS NOT NULL LIMIT 1""", (actor["org"],),
    ).fetchone())
    return {"ai": ai_status(actor), "isolation_forest": ml_status(),
            "cashfree": {"available": enabled, "environment": "sandbox", "live_verified": confirmed}}


def _anomaly(conn, actor, item, data, *, review=False):
    require(actor, "finance")
    payment = visible_payment(conn, actor, item)
    row = conn.execute("SELECT * FROM reconciliation_reports WHERE org=? AND payment=? ORDER BY id DESC LIMIT 1",
                       (actor["org"], item)).fetchone()
    if row is None:
        raise Problem("Save a reconciliation report before scoring", 409)
    cutoff = (zoned(payment["created_at"], "Creation time") - timedelta(hours=24)).isoformat()
    frequency = conn.execute(
        """SELECT COUNT(*) FROM payments WHERE org=? AND beneficiary=? AND created_at>=? AND created_at<?""",
        (actor["org"], payment["beneficiary"], cutoff, payment["created_at"]),
    ).fetchone()[0]
    result = score_record(json.loads(row["body"]), frequency, data.get("threshold"))
    result.update({"report_id": row["id"], "payment_id": item})
    if review:
        if result["status"] != "flagged":
            raise Problem("Only a statistically flagged report can be marked reviewed", 409)
        disposition = data.get("disposition")
        if disposition not in ("monitor", "explained", "investigate"):
            raise Problem("Unsupported anomaly review disposition")
        note = text(data.get("note"), "Review note", 1000)
        conn.execute("""INSERT INTO anomaly_reviews VALUES (?,?,?,?,?,?,?)
                        ON CONFLICT(org,payment,report) DO UPDATE SET actor=excluded.actor,
                        disposition=excluded.disposition,note=excluded.note,created_at=excluded.created_at""",
                     (actor["org"], item, row["id"], actor["id"], disposition, note, timestamp()))
        audit(conn, actor, "anomaly_reviewed", {"report": row["id"], "disposition": disposition,
                                               "threshold": result.get("threshold")}, item)
    old = conn.execute("SELECT disposition,note,created_at FROM anomaly_reviews WHERE org=? AND payment=? AND report=?",
                       (actor["org"], item, row["id"])).fetchone()
    result["review"] = dict(old) if old else None
    return result


def dispatch(path, secret, method, url, authorization, data=None):
    if not secret:
        raise Problem("Organization workspace is disabled. Start FinTrace with a signing key.", 503)
    match = RESOURCE.fullmatch(url)
    if not match:
        raise Problem("Endpoint not found", 404)
    resource, number, action, collection_action = match.groups()
    item = int(number) if number else None
    if method == "POST" and resource == "login" and not (item or collection_action):
        with transaction(path, write=True) as conn:
            return login(conn, data)
    with transaction(path) as conn:
        actor = authenticate(conn, authorization)
    org = actor["org"]
    if resource == "integrations" and method == "GET" and not (item or collection_action):
        with transaction(path) as conn:
            return integration_status(actor, conn)
    if resource == "assistant" and method == "POST" and item is None:
        if collection_action == "extract":
            return extract(path, actor, data)
        if collection_action == "ask":
            return ask(path, secret, authorization, data)
    if resource == "anomalies" and method == "GET" and not (item or collection_action):
        require(actor, "finance")
        return fit_model()[2]
    if method == "POST" and (resource, action) == ("payments", "execute"):
        return execute_payment(path, actor, item, data, secret)
    if method == "POST" and resource == "experiments" and item is None and collection_action is None:
        require(actor, "requester", "approver", "finance")
        report = compare(data)
        with transaction(path, write=True) as conn:
            cursor = conn.execute("INSERT INTO simulation_experiments(org,actor,created_at,report) VALUES (?,?,?,?)",
                                  (org, actor["id"], timestamp(), canonical(report)))
            audit(conn, actor, "simulation_experiment", {"experiment": cursor.lastrowid})
            return {"id": cursor.lastrowid, "report": report}
    with transaction(path, write=method == "POST") as conn:
        if method == "GET":
            return _get(conn, actor, resource, item, action, collection_action, secret)
        if method == "POST":
            return _post(conn, actor, resource, item, action, collection_action, data, secret, authorization)
        raise Problem("Method not allowed", 405)


def _get(conn, actor, resource, item, action, sub, secret):
    org = actor["org"]
    if resource == "context" and not (item or sub):
        return _context(conn, actor)
    if resource == "payments":
        if item and action == "reconciliation":
            require(actor, "finance")
            visible_payment(conn, actor, item)
            saved = conn.execute("""SELECT * FROM reconciliation_reports WHERE org=? AND payment=?
                                    ORDER BY id DESC LIMIT 1""", (org, item)).fetchone()
            if saved is None:
                raise Problem("No reconciliation report is saved for this payment", 404)
            return decode(saved, "body")
        return _details(conn, actor, item, secret) if item and not action else _list_payments(conn, actor) if item is None else _missing()
    if resource == "experiments":
        require(actor, "requester", "approver", "finance")
        if item and not action:
            return decode(owned(conn, "simulation_experiments", org, item), "report")
        if not item and not sub:
            return [dict(row) for row in conn.execute(
                "SELECT id,actor,created_at FROM simulation_experiments WHERE org=? ORDER BY id DESC LIMIT 100", (org,))]
    if resource == "evidence":
        require(actor, "finance")
        if sub == "export":
            return Download(safe_csv(evidence_rows(conn, org)))
        if item:
            batch = decode(owned(conn, "imports", org, item), "mapping")
            return {"batch": batch, "rows": evidence_rows(conn, org, item)}
        return [dict(row) for row in conn.execute(
            "SELECT id,kind,source,created_at FROM imports WHERE org=? ORDER BY id DESC LIMIT 100", (org,))]
    if resource == "exceptions":
        require(actor, "finance")
        if item:
            issue = decode(owned(conn, "exceptions", org, item), "snapshot")
            issue["notes"] = [dict(row) for row in conn.execute(
                "SELECT * FROM exception_notes WHERE org=? AND exception=? ORDER BY id", (org, item))]
            return issue
        return [dict(row) for row in conn.execute(
            """SELECT id,payment,classification,severity,state,assigned,updated_at FROM exceptions
               WHERE org=? ORDER BY id DESC LIMIT 200""", (org,))]
    return _missing()


def _missing():
    raise Problem("Endpoint not found", 404)


def _post(conn, actor, resource, item, action, sub, data, secret, authorization):
    if resource == "logout" and not (item or sub):
        conn.execute("DELETE FROM sessions WHERE digest=? AND org=?", (digest(authorization[7:]), actor["org"]))
        return {"signed_out": True}
    if resource == "policies" and item is None:
        return publish_policy(conn, actor, data)
    if resource == "beneficiaries":
        if action == "verify":
            return verify_beneficiary(conn, actor, item)
        if not action and not sub:
            return save_beneficiary(conn, actor, data, item)
    if resource == "invoices" and item is None and sub is None:
        return create_invoice(conn, actor, data)
    if resource == "agents":
        if item and action == "disable":
            return disable_agent(conn, actor, item)
        if item is None and sub is None:
            return create_agent(conn, actor, data)
    if resource == "providers" and item is None and sub is None:
        return provider_config(conn, actor, data)
    if resource == "evidence" and item is None and sub in (None, "preview"):
        return import_evidence(conn, actor, data, preview=sub == "preview")
    if resource == "exceptions" and item and action is None:
        return update_exception(conn, actor, item, data)
    if resource != "payments":
        return _missing()
    if item is None and sub is None:
        return create_payment(conn, actor, data)
    if action == "submit":
        return submit_request(conn, actor, item, secret)
    if action == "amend":
        return amend_payment(conn, actor, item, data)
    if action == "decision":
        return decide(conn, actor, item, data, secret)
    if action == "revoke":
        return revoke(conn, actor, item, data)
    if action == "route":
        require(actor, "finance")
        payment = visible_payment(conn, actor, item)
        mandate = verified_contract(conn, actor, payment, secret)
        mode = data.get("mode", "synthetic")
        if mode not in ("synthetic", "cashfree_sandbox"):
            raise Problem("Unknown routing environment")
        if mode == "cashfree_sandbox" and sandbox_configured(actor) is None:
            raise Problem("Cashfree sandbox is unavailable for this organization", 503)
        result = quotes(conn, actor["org"], mandate, data.get("strategy", "balanced"), sandbox=mode == "cashfree_sandbox")
        audit(conn, actor, "providers_ranked", {"selected": result["selected"], "strategy": result["strategy"]}, item)
        return result
    if action == "recover":
        return recover(conn, actor, item, secret)
    if action == "event":
        return provider_event(conn, actor, item, data, secret)
    if action == "reconcile":
        return reconcile_payment(conn, actor, item, secret)
    if action == "link":
        return link_evidence(conn, actor, item, data, secret)
    if action in ("anomaly", "anomaly-review"):
        return _anomaly(conn, actor, item, data, review=action == "anomaly-review")
    return _missing()
