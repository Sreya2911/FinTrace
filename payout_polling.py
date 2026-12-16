"""Durable, lookup-only reconciliation for Cashfree payout submissions."""
from datetime import timedelta
import json
import sqlite3
from threading import Event, Thread
import uuid

from cashfree_sandbox import CODE, authenticate_webhook, configured
from ops_store import Problem, audit, canonical, owned, timestamp, transaction, utcnow
from payout_governance import transition, verified_contract

BACKOFF = (5, 10, 20, 40, 80, 160, 300, 300, 600, 900, 1800, 3600)
ACTIVE = ("submitted", "processing", "unknown")


def enqueue(conn, org, attempt, *, due=None):
    conn.execute("INSERT INTO payout_poll_jobs(org,attempt,due_at,state) VALUES (?,?,?,'queued')",
                 (org, attempt, due or (utcnow() + timedelta(seconds=45)).isoformat()))


def settle_job(conn, org, attempt, result):
    if result["state"] in ("succeeded", "failed"):
        conn.execute("UPDATE payout_poll_jobs SET state='complete',lease_id=NULL,lease_until=NULL WHERE org=? AND attempt=?",
                     (org, attempt))


def schedule_lookup(conn, org, attempt):
    conn.execute("""UPDATE payout_poll_jobs SET due_at=?,state='queued',
                    tries=CASE WHEN state='exhausted' THEN 0 ELSE tries END
                    WHERE org=? AND attempt=? AND state IN ('queued','exhausted')""",
                 (timestamp(), org, attempt))


def receive_webhook(path, raw, headers, secret, org_slug, *, now=None):
    submission, event, identity = authenticate_webhook(raw, headers, secret, now=now)
    with transaction(path, write=True) as conn:
        row = conn.execute(
            """SELECT a.id,a.org,a.state,a.payment FROM attempts a
               JOIN payout_poll_jobs j ON j.attempt=a.id AND j.org=a.org
               JOIN organizations o ON o.id=a.org
               WHERE a.submission=? AND o.slug=?""", (submission, org_slug)).fetchone()
        if row is None:
            return {"received": True, "matched": False}
        cursor = conn.execute("INSERT OR IGNORE INTO cashfree_webhook_receipts VALUES (?,?,?,?,?)",
                              (row["org"], row["id"], identity, event, timestamp()))
        if not cursor.rowcount:
            return {"received": True, "matched": True, "duplicate": True}
        if row["state"] in ACTIVE:
            # Webhooks can expedite a pending lookup but cannot reset its retry budget.
            conn.execute("UPDATE payout_poll_jobs SET due_at=? WHERE org=? AND attempt=? AND state='queued'",
                         (timestamp(), row["org"], row["id"]))
        elif row["state"] == "succeeded" and event == "TRANSFER_REVERSED":
            conn.execute("""UPDATE payout_poll_jobs SET due_at=?,state='queued',tries=0,check_reversal=1
                            WHERE org=? AND attempt=? AND state='complete' AND check_reversal=0""",
                         (timestamp(), row["org"], row["id"]))
        audit(conn, {"id": None, "org": row["org"]}, "signed_webhook_received",
              {"attempt": row["id"], "event": event, "signature_verified": True}, row["payment"])
    return {"received": True, "matched": True}


def _claim(conn, org_slug):
    now = timestamp()
    job = conn.execute(
        """SELECT j.*,o.slug FROM payout_poll_jobs j JOIN organizations o ON j.org=o.id
           WHERE o.slug=? AND ((j.state='queued' AND j.due_at<=?)
           OR (j.state='leased' AND j.lease_until<=?)) ORDER BY j.due_at,j.attempt LIMIT 1""",
        (org_slug, now, now)).fetchone()
    if job is None:
        return None
    lease = uuid.uuid4().hex
    conn.execute("UPDATE payout_poll_jobs SET state='leased',lease_id=?,lease_until=? WHERE attempt=?",
                 (lease, (utcnow() + timedelta(seconds=45)).isoformat(), job["attempt"]))
    return {**dict(job), "lease_id": lease}


def _finish(conn, job, state, result):
    tries = job["tries"] + 1
    delayed = state not in ("complete", "exhausted")
    if delayed:
        state = "queued" if tries < len(BACKOFF) else "exhausted"
    due = (utcnow() + timedelta(seconds=BACKOFF[min(tries - 1, len(BACKOFF) - 1)])).isoformat()
    conn.execute(
        """UPDATE payout_poll_jobs SET tries=?,state=?,due_at=?,lease_id=NULL,lease_until=NULL,
           provider_reference=COALESCE(?,provider_reference),last_result=? WHERE attempt=? AND lease_id=?""",
        (tries, state, due, result.get("provider_reference"), result["state"], job["attempt"], job["lease_id"]),
    )


def poll_once(path, secret, org_slug, *, adapter_factory=configured):
    """Claim at most one job, release SQLite while making the lookup, then apply once."""
    from payout_routing import _record_outcome, record_reversal

    adapter = adapter_factory({"slug": org_slug})
    if adapter is None:
        return False
    with transaction(path, write=True) as conn:
        job = _claim(conn, org_slug)
        if job is None:
            return False
        actor = {"org": job["org"], "id": None, "slug": org_slug}
        attempt = owned(conn, "attempts", actor["org"], job["attempt"])
        row = owned(conn, "payments", actor["org"], attempt["payment"])
        quote = json.loads(attempt["quote"])
        if quote["code"] != CODE or (attempt["state"] not in ACTIVE
                                    and not (attempt["state"] == "succeeded" and job["check_reversal"])):
            _finish(conn, job, "complete", {"state": "obsolete"})
            return True
        try:
            mandate = verified_contract(conn, actor, row, secret, active=False)
        except Problem:
            _finish(conn, job, "exhausted", {"state": "mandate_integrity_error"})
            audit(conn, actor, "poll_integrity_blocked", {"attempt": attempt["id"]}, row["id"])
            return True
        instruction = {"submission": attempt["submission"], "started_at": attempt["started_at"],
                       "mandate": mandate, "quote": quote}

    try:
        result = adapter.lookup(instruction)
    except Exception:
        result = {"state": "unknown", "reason": "Sandbox lookup interrupted"}
    with transaction(path, write=True) as conn:
        current = conn.execute("SELECT * FROM payout_poll_jobs WHERE attempt=? AND lease_id=?",
                               (job["attempt"], job["lease_id"])).fetchone()
        if current is None:
            return True
        attempt = owned(conn, "attempts", actor["org"], job["attempt"])
        row = owned(conn, "payments", actor["org"], attempt["payment"])
        state = result["state"]
        prior = current["provider_reference"]
        claimed = result.get("provider_reference")
        if prior and claimed and prior != claimed:
            result = {"state": "unknown", "reason": "Cashfree reference changed; manual review required"}
            state = "unknown"
        if attempt["state"] == "succeeded" and job["check_reversal"]:
            if state == "reversed":
                record_reversal(conn, actor, row, attempt, "verified_sandbox_lookup")
                _finish(conn, job, "complete", result)
            else:
                _finish(conn, job, "retry", result)
            return True
        if attempt["state"] not in ACTIVE or row["state"] not in ACTIVE:
            _finish(conn, job, "complete", {"state": "obsolete"})
            return True
        try:
            mandate = verified_contract(conn, actor, row, secret, active=False)
        except Problem:
            _finish(conn, job, "exhausted", {"state": "mandate_integrity_error"})
            return True
        if state == "reversed":
            # A reversal before local settlement needs review when the debit was never recorded here.
            result = {"state": "unknown", "reason": "Sandbox reports a reversal before a recorded settlement"}
            state = "unknown"
        _record_outcome(conn, actor, row, attempt, result, terminal_failure=True)
        receipt = result.get("observed")
        if state == "succeeded" and receipt and (
            receipt["debit"] > mandate["max_debit"] or receipt["fee"] + receipt["tax"] > mandate["max_fees"]
        ):
            conn.execute("UPDATE payments SET reconciliation_state='exception' WHERE org=? AND id=?",
                         (actor["org"], row["id"]))
            audit(conn, actor, "sandbox_mandate_deviation",
                  {"attempt": attempt["id"], "recorded_debit": receipt["debit"], "signed_cap": mandate["max_debit"]},
                  row["id"])
        _finish(conn, job, "complete" if state == "succeeded" or result.get("no_transfer") else "retry", result)
        if job["tries"] + 1 >= len(BACKOFF) and state in ACTIVE:
            audit(conn, actor, "poll_backoff_exhausted", {"attempt": attempt["id"], "reservation_retained": True}, row["id"])
    return True


def expire_unused(path, secret):
    from payout_governance import revoke
    from payout_schemas import zoned

    released = 0
    with transaction(path, write=True) as conn:
        suspects = conn.execute(
            """SELECT p.*,m.body contract FROM payments p JOIN mandates m ON m.payment=p.id AND m.org=p.org
               WHERE p.state='authorized' AND m.revoked_at IS NULL
               AND NOT EXISTS (SELECT 1 FROM attempts a WHERE a.org=p.org AND a.payment=p.id)""").fetchall()
        for row in suspects:
            actor = {"org": row["org"], "id": None, "role": "finance"}
            try:
                contract = verified_contract(conn, actor, row, secret, active=False)
                if zoned(contract["expires_at"], "Expiry") > utcnow():
                    continue
                revoke(conn, actor, row["id"], {"reason": "Unused signed mandate expired"})
                released += 1
            except (Problem, ValueError):
                continue
    return released


def start_worker(path, secret, org_slug):
    stopped = Event()

    def work():
        sweep = 0
        while not stopped.is_set():
            try:
                if sweep % 30 == 0:
                    expire_unused(path, secret)
                if org_slug:
                    poll_once(path, secret, org_slug)
            except (sqlite3.Error, ValueError, KeyError):
                # Recover transient database errors on the next iteration. Lease expiry handles a restarted process.
                pass
            sweep += 1
            stopped.wait(2)

    Thread(target=work, name="fintrace-status-worker", daemon=True).start()
    return stopped
