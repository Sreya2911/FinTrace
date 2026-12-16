"""SQLite migration, authenticated identities, and application audit storage."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS ops_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS organizations(id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  username TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('requester','approver','finance')),
  password_hash TEXT NOT NULL, UNIQUE(org,username));
CREATE TABLE IF NOT EXISTS agents(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  owner INTEGER NOT NULL REFERENCES users(id), name TEXT NOT NULL, permissions TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1, UNIQUE(org,name));
CREATE TABLE IF NOT EXISTS sessions(digest TEXT PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  user INTEGER NOT NULL REFERENCES users(id), agent INTEGER REFERENCES agents(id), expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS beneficiaries(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  name TEXT NOT NULL, account_alias TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  verified_at TEXT, verified_by INTEGER REFERENCES users(id), UNIQUE(org,account_alias));
CREATE TABLE IF NOT EXISTS invoices(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  beneficiary INTEGER NOT NULL REFERENCES beneficiaries(id), reference TEXT NOT NULL, total INTEGER NOT NULL,
  currency TEXT NOT NULL, installments INTEGER NOT NULL, UNIQUE(org,reference));
CREATE TABLE IF NOT EXISTS spending_policies(org INTEGER NOT NULL REFERENCES organizations(id),
  version INTEGER NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL, created_by INTEGER NOT NULL REFERENCES users(id),
  PRIMARY KEY(org,version));
CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  requester INTEGER NOT NULL REFERENCES users(id), agent INTEGER REFERENCES agents(id),
  invoice INTEGER NOT NULL REFERENCES invoices(id), beneficiary INTEGER NOT NULL REFERENCES beneficiaries(id),
  beneficiary_version INTEGER NOT NULL, amount INTEGER NOT NULL, state TEXT NOT NULL,
  reconciliation_state TEXT NOT NULL DEFAULT 'pending_evidence', request_key TEXT NOT NULL, body TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(org,requester,request_key));
CREATE TABLE IF NOT EXISTS mandates(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  payment INTEGER UNIQUE NOT NULL REFERENCES payments(id), version INTEGER NOT NULL, body TEXT NOT NULL,
  signature TEXT NOT NULL, revoked_at TEXT);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  payment INTEGER NOT NULL REFERENCES payments(id), actor INTEGER REFERENCES users(id),
  decision TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS budget_entries(payment INTEGER PRIMARY KEY REFERENCES payments(id),
  org INTEGER NOT NULL REFERENCES organizations(id), reserved INTEGER NOT NULL, spent INTEGER NOT NULL DEFAULT 0,
  refund INTEGER NOT NULL DEFAULT 0, allocated_at TEXT NOT NULL, settled_at TEXT, refunded_at TEXT);
CREATE TABLE IF NOT EXISTS provider_configs(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  code TEXT NOT NULL, body TEXT NOT NULL, funding INTEGER NOT NULL, failures INTEGER NOT NULL DEFAULT 0,
  open_until TEXT, UNIQUE(org,code));
CREATE TABLE IF NOT EXISTS provider_metrics(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  provider INTEGER NOT NULL REFERENCES provider_configs(id), recorded_at TEXT NOT NULL,
  success INTEGER NOT NULL, response_ms INTEGER, delivery_hours INTEGER);
CREATE TABLE IF NOT EXISTS executions(org INTEGER NOT NULL REFERENCES organizations(id), key TEXT NOT NULL,
  payment INTEGER NOT NULL REFERENCES payments(id), body TEXT NOT NULL, PRIMARY KEY(org,key));
CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  payment INTEGER NOT NULL REFERENCES payments(id), provider INTEGER NOT NULL REFERENCES provider_configs(id),
  submission TEXT UNIQUE NOT NULL, state TEXT NOT NULL, quote TEXT NOT NULL, fee_spent INTEGER NOT NULL DEFAULT 0,
  observed TEXT, sequence INTEGER NOT NULL DEFAULT 0, started_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS provider_events(org INTEGER NOT NULL REFERENCES organizations(id), event_key TEXT NOT NULL,
  attempt INTEGER NOT NULL REFERENCES attempts(id), body TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY(org,event_key));
CREATE TABLE IF NOT EXISTS imports(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  actor INTEGER NOT NULL REFERENCES users(id), kind TEXT NOT NULL, source TEXT NOT NULL, digest TEXT NOT NULL,
  mapping TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(org,kind,digest));
CREATE TABLE IF NOT EXISTS evidence(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  imported INTEGER NOT NULL REFERENCES imports(id), line INTEGER NOT NULL, body TEXT NOT NULL, raw TEXT NOT NULL,
  fingerprint TEXT NOT NULL, duplicate_of INTEGER REFERENCES evidence(id));
CREATE TABLE IF NOT EXISTS evidence_links(org INTEGER NOT NULL REFERENCES organizations(id),
  evidence INTEGER NOT NULL REFERENCES evidence(id), payment INTEGER NOT NULL REFERENCES payments(id),
  allocated INTEGER NOT NULL, linked_at TEXT NOT NULL, actor INTEGER NOT NULL REFERENCES users(id),
  PRIMARY KEY(evidence,payment));
CREATE TABLE IF NOT EXISTS exceptions(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  payment INTEGER NOT NULL REFERENCES payments(id), classification TEXT NOT NULL, severity TEXT NOT NULL,
  state TEXT NOT NULL, assigned INTEGER REFERENCES users(id), snapshot TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS current_exception ON exceptions(payment,classification) WHERE state <> 'resolved';
CREATE TABLE IF NOT EXISTS exception_notes(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  exception INTEGER NOT NULL REFERENCES exceptions(id), actor INTEGER NOT NULL REFERENCES users(id),
  state TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reconciliation_reports(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  payment INTEGER NOT NULL REFERENCES payments(id), actor INTEGER NOT NULL REFERENCES users(id),
  body TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS simulation_experiments(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  actor INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL, report TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS payout_audit(id INTEGER PRIMARY KEY, org INTEGER NOT NULL REFERENCES organizations(id),
  actor INTEGER REFERENCES users(id), agent INTEGER REFERENCES agents(id), payment INTEGER REFERENCES payments(id),
  event TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS payout_audit_no_update BEFORE UPDATE ON payout_audit
  BEGIN SELECT RAISE(ABORT,'Audit events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS payout_audit_no_delete BEFORE DELETE ON payout_audit
  BEGIN SELECT RAISE(ABORT,'Audit events are append-only'); END;
CREATE INDEX IF NOT EXISTS payment_org_idx ON payments(org,id);
CREATE INDEX IF NOT EXISTS attempt_org_idx ON attempts(org,payment,id);
CREATE INDEX IF NOT EXISTS evidence_org_idx ON evidence(org,fingerprint);
CREATE INDEX IF NOT EXISTS audit_payment_idx ON payout_audit(org,payment,id);
CREATE TABLE IF NOT EXISTS payout_poll_jobs(attempt INTEGER PRIMARY KEY REFERENCES attempts(id),
  org INTEGER NOT NULL REFERENCES organizations(id), due_at TEXT NOT NULL, state TEXT NOT NULL,
  tries INTEGER NOT NULL DEFAULT 0, lease_id TEXT, lease_until TEXT, provider_reference TEXT,
  last_result TEXT, check_reversal INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS status_due_idx ON payout_poll_jobs(org,state,due_at);
CREATE TABLE IF NOT EXISTS cashfree_webhook_receipts(org INTEGER NOT NULL, attempt INTEGER NOT NULL REFERENCES attempts(id),
  digest TEXT NOT NULL, event TEXT NOT NULL, received_at TEXT NOT NULL, PRIMARY KEY(org,digest));
CREATE TABLE IF NOT EXISTS anomaly_reviews(org INTEGER NOT NULL, payment INTEGER NOT NULL REFERENCES payments(id),
  report INTEGER NOT NULL REFERENCES reconciliation_reports(id), actor INTEGER REFERENCES users(id),
  disposition TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(org,payment,report));
CREATE TABLE IF NOT EXISTS integration_usage(org INTEGER NOT NULL, day TEXT NOT NULL, service TEXT NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(org,day,service));
"""


class Problem(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def utcnow():
    return datetime.now(timezone.utc)


def timestamp():
    return utcnow().isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def transaction(path, *, write=False):
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
    finally:
        conn.close()


def migrate(path):
    with transaction(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT OR IGNORE INTO ops_migrations VALUES (1,?)", (timestamp(),))
    with transaction(path, write=True) as conn:
        if not conn.execute("SELECT 1 FROM ops_migrations WHERE version=2").fetchone():
            conn.execute("ALTER TABLE payments ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
            conn.execute("ALTER TABLE payments ADD COLUMN replaces INTEGER REFERENCES payments(id)")
            conn.execute("INSERT INTO ops_migrations VALUES (2,?)", (timestamp(),))
        if not conn.execute("SELECT 1 FROM ops_migrations WHERE version=3").fetchone():
            conn.execute("ALTER TABLE payments ADD COLUMN reviewed_credit INTEGER")
            conn.execute("INSERT INTO ops_migrations VALUES (3,?)", (timestamp(),))


def owned(conn, table, org, item):
    row = conn.execute(f"SELECT * FROM {table} WHERE org=? AND id=?", (org, item)).fetchone()
    if row is None:
        raise Problem("Record not found in this organization", 404)
    return row


def require(actor, *roles):
    if actor["role"] not in roles:
        raise Problem("This role cannot perform this action", 403)


def audit(conn, actor, event, detail, payment=None):
    conn.execute(
        "INSERT INTO payout_audit(org,actor,agent,payment,event,detail,created_at) VALUES (?,?,?,?,?,?,?)",
        (actor["org"], actor["id"], actor.get("agent"), payment, event, canonical(detail), timestamp()),
    )


def hash_password(password, salt=None):
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise Problem("Password must contain 12–256 characters")
    salt = salt or secrets.token_hex(16)
    hashed = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 310_000)
    return f"{salt}:{hashed.hex()}"


def provision(conn, slug, username, role, password):
    if role not in ("requester", "approver", "finance"):
        raise Problem("Invalid role")
    conn.execute("INSERT OR IGNORE INTO organizations(slug,name) VALUES (?,?)", (slug, slug))
    org = conn.execute("SELECT id FROM organizations WHERE slug=?", (slug,)).fetchone()["id"]
    conn.execute("INSERT INTO users(org,username,role,password_hash) VALUES (?,?,?,?)",
                 (org, username, role, hash_password(password)))
    return org


def token_for(conn, org, user, agent=None):
    token = secrets.token_urlsafe(32)
    ttl = timedelta(days=30) if agent else timedelta(hours=8)
    conn.execute("INSERT INTO sessions VALUES (?,?,?,?,?)",
                 (digest(token), org, user, agent, (utcnow() + ttl).isoformat()))
    return token


def login(conn, data):
    slug, username = data.get("organization"), data.get("username")
    if not all(isinstance(value, str) and 1 <= len(value) <= 128 for value in (slug, username)):
        raise Problem("Invalid credentials", 401)
    row = conn.execute(
        "SELECT u.* FROM users u JOIN organizations o ON u.org=o.id WHERE o.slug=? AND u.username=?",
        (slug, username),
    ).fetchone()
    password = data.get("password")
    stored = row["password_hash"] if row else "0" * 32 + ":" + "0" * 64
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise Problem("Invalid credentials", 401)
    valid = hmac.compare_digest(stored, hash_password(password, stored.split(":")[0]))
    if not row or not valid:
        raise Problem("Invalid credentials", 401)
    return {"token": token_for(conn, row["org"], row["id"]), "role": row["role"], "username": row["username"]}


def authenticate(conn, header):
    if not isinstance(header, str) or not header.startswith("Bearer ") or not 30 <= len(header) <= 100:
        raise Problem("Sign in to the organization workspace", 401)
    row = conn.execute(
        """SELECT u.id,u.org,u.username,u.role,s.agent,o.slug,a.permissions,a.enabled
           FROM sessions s JOIN users u ON s.user=u.id AND s.org=u.org
           JOIN organizations o ON u.org=o.id LEFT JOIN agents a ON s.agent=a.id AND a.org=u.org
           WHERE s.digest=? AND s.expires>?""",
        (digest(header[7:]), timestamp()),
    ).fetchone()
    if not row or (row["agent"] is not None and row["enabled"] != 1):
        raise Problem("Session is invalid or expired", 401)
    actor = dict(row)
    if actor["agent"] is not None:
        actor["role"] = "agent"
        actor["permissions"] = json.loads(actor["permissions"])
    return actor


def decode(row, *fields):
    result = dict(row)
    for field in fields:
        result[field] = json.loads(result[field]) if result[field] is not None else None
    return result
