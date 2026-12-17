"""Isolated anonymous fixture sessions with same-origin writes and bounded storage."""
from datetime import timedelta
from http.cookies import CookieError, SimpleCookie
import json
from hmac import compare_digest
import secrets

from ops_store import Problem, canonical, digest, timestamp, transaction, utcnow

COOKIE = "fintrace_demo"
MAX_SESSIONS = 400
MAX_RUNS = 24
SAFE_RECIPIENTS = {"Supplier One", "Unknown merchant", "Supplier Two"}


def cookie_token(header):
    jar = SimpleCookie()
    try:
        jar.load(header or "")
    except CookieError:
        return None
    token = jar[COOKIE].value if COOKIE in jar else None
    return token if token and len(token) == 43 else None


def cookie_value(token):
    return f"{COOKIE}={token}; Path=/; Max-Age=7200; HttpOnly; SameSite=Strict; Secure"


def session_binding(token):
    # This identifier can detect a changed cookie but cannot authenticate a request.
    return digest("fintrace-public-binding:" + token)


def bound_token(cookie, binding):
    token = cookie_token(cookie)
    if not token or not binding or not binding.isascii() or not compare_digest(session_binding(token), binding):
        raise Problem("Public demo session changed. Start a fresh demo session.", 401)
    return token


def install(conn):
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS public_sessions(token_hash TEXT PRIMARY KEY,expires TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS public_runs(session TEXT NOT NULL REFERENCES public_sessions(token_hash) ON DELETE CASCADE,
      key TEXT NOT NULL, payload_hash TEXT NOT NULL, run INTEGER NOT NULL, result TEXT NOT NULL,
      PRIMARY KEY(session,key), UNIQUE(session,run));
    """)


def _session(conn, token):
    existing = conn.execute("SELECT token_hash FROM public_sessions WHERE token_hash=? AND expires>?",
                            (digest(token or ""), timestamp())).fetchone()
    if not existing:
        raise Problem("Public demo session expired. Start a fresh demo session.", 401)
    return existing["token_hash"]


def begin(path, token=None, *, reset=False):
    with transaction(path, write=True) as conn:
        conn.execute("DELETE FROM public_sessions WHERE expires<=?", (timestamp(),))
        if token and not reset:
            try:
                _session(conn, token)
                return token
            except Problem:
                pass
        if token and reset:
            conn.execute("DELETE FROM public_sessions WHERE token_hash=?", (digest(token),))
        if conn.execute("SELECT COUNT(*) FROM public_sessions").fetchone()[0] >= MAX_SESSIONS:
            raise Problem("Public demo is at capacity. Retry later.", 429)
        new = secrets.token_urlsafe(32)
        conn.execute("INSERT INTO public_sessions VALUES (?,?)", (digest(new), (utcnow() + timedelta(hours=2)).isoformat()))
        return new


def assert_same_origin(origin, host):
    if not isinstance(host, str) or not isinstance(origin, str) or origin not in {"https://" + host, "http://" + host}:
        raise Problem("Cross-origin demo requests are disabled", 403)


def simulate_run(path, token, data, builder, request_key_pattern):
    args = dict(data)
    key = args.pop("request_key", secrets.token_hex(16))
    if not isinstance(key, str) or not request_key_pattern.fullmatch(key):
        raise Problem("Invalid demo request identifier")
    allowed = {"scenario", "amount", "max_debit", "deadline", "recipient", "request_amount", "request_recipient"}
    if args.keys() - allowed or any(field not in args for field in ("scenario", "amount", "max_debit", "deadline")):
        raise Problem("Invalid public fixture request")
    if any(not isinstance(args[field], str) or args[field] not in SAFE_RECIPIENTS
           for field in ("recipient", "request_recipient") if field in args):
        raise Problem("Use a named synthetic demo supplier")
    fingerprint = digest(canonical(args))
    with transaction(path, write=True) as conn:
        scope = _session(conn, token)
        prior = conn.execute("SELECT * FROM public_runs WHERE session=? AND key=?", (scope, key)).fetchone()
        if prior:
            if prior["payload_hash"] != fingerprint:
                raise Problem("Request identifier conflicts with a previous submission", 409)
            return {**json.loads(prior["result"]), "reused": True}
        count = conn.execute("SELECT COUNT(*) FROM public_runs WHERE session=?", (scope,)).fetchone()[0]
        if count >= MAX_RUNS:
            raise Problem("Demo run allowance reached. Reset your session to continue.", 429)
        result = {**builder(**args), "created": timestamp(), "run_id": count + 1, "mode": "private synthetic demo session"}
        conn.execute("INSERT INTO public_runs VALUES (?,?,?,?,?)", (scope, key, fingerprint, count + 1, canonical(result)))
        return {**result, "reused": False}


def history(path, token):
    with transaction(path) as conn:
        scope = _session(conn, token)
        return [json.loads(row[0]) for row in conn.execute(
            "SELECT result FROM public_runs WHERE session=? ORDER BY run DESC", (scope,))]
