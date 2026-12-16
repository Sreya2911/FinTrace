"""Local FinTrace HTTP API and SQLite history for synthetic payouts."""
import argparse
import csv
import hashlib
import json
import os
import re
import secrets
import sqlite3
import socket
from threading import BoundedSemaphore, Lock
from time import monotonic
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from engine import PROVIDERS, SCENARIOS, SCENARIO_DETAILS, simulate
from ops_api import Download, dispatch, seed_demo
from ops_store import Problem, migrate, transaction
from payout_polling import receive_webhook, start_worker
import public_demo
from payreconcile import reconcile_csv
from payroute import candidates
from spendcontrol import authorize

ROOT = Path(__file__).resolve().parent
DB = ROOT / "fintrace.db"
REQUEST_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
MAX_REQUEST_BYTES = 4_600_000
SIMULATION_INPUTS = ("scenario", "amount", "max_debit", "deadline")
OPTIONAL_SIMULATION_INPUTS = ("recipient", "request_recipient", "request_amount")
FILES = {
    "/": ("templates/index.html", "text/html; charset=utf-8"),
    "/style.css": ("static/style.css", "text/css; charset=utf-8"),
    "/app.js": ("static/app.js", "text/javascript; charset=utf-8"),
    "/ops.js": ("static/ops.js", "text/javascript; charset=utf-8"),
    "/phase3.js": ("static/phase3.js", "text/javascript; charset=utf-8"),
    "/favicon.svg": ("static/favicon.svg", "image/svg+xml"),
    "/samples/gateway.csv": ("samples/gateway.csv", "text/csv; charset=utf-8"),
    "/samples/settlement.csv": ("samples/settlement.csv", "text/csv; charset=utf-8"),
    "/samples/approved-intent.csv": ("samples/approved-intent.csv", "text/csv; charset=utf-8"),
    "/samples/v2-evidence.csv": ("samples/v2-evidence.csv", "text/csv; charset=utf-8"),
    "/samples/v2-provider.csv": ("samples/v2-provider.csv", "text/csv; charset=utf-8"),
    "/samples/v2-beneficiary.csv": ("samples/v2-beneficiary.csv", "text/csv; charset=utf-8"),
    "/samples/v2-invoice.csv": ("samples/v2-invoice.csv", "text/csv; charset=utf-8"),
    "/samples/v2-approval.csv": ("samples/v2-approval.csv", "text/csv; charset=utf-8"),
}


@contextmanager
def connect():
    connection = sqlite3.connect(DB, timeout=10)
    try:
        with connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, created TEXT NOT NULL, "
                "request_key TEXT UNIQUE NOT NULL, request_hash TEXT NOT NULL, result TEXT NOT NULL)"
            )
            yield connection
    finally:
        connection.close()


def save_simulation(data):
    key = data["request_key"] if "request_key" in data else str(uuid.uuid4())
    if not isinstance(key, str) or not REQUEST_KEY.fullmatch(key):
        raise ValueError("Invalid request key. Use 1–128 ASCII letters, digits, periods, underscores, colons or hyphens, starting with a letter or digit.")

    unknown = data.keys() - {*SIMULATION_INPUTS, *OPTIONAL_SIMULATION_INPUTS, "request_key"}
    if unknown:
        raise ValueError("Unknown simulation fields: " + ", ".join(sorted(unknown)))
    args = {field: data[field] for field in SIMULATION_INPUTS}
    for field in OPTIONAL_SIMULATION_INPUTS:
        if field in data:
            if data[field] is None:
                raise ValueError(f"{field} must have a value when supplied")
            args[field] = data[field]
    digest = hashlib.sha256(json.dumps(args, sort_keys=True).encode()).hexdigest()
    with connect() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT id, request_hash, result FROM runs WHERE request_key=?", (key,),
        ).fetchone()
        if row:
            if row[1] != digest:
                raise ValueError("Request key already used with different input")
            return {**json.loads(row[2]), "run_id": row[0], "reused": True}
        result = simulate(**args)
        result.update({"created": datetime.now(timezone.utc).isoformat(), "request_key": key})
        cursor = connection.execute(
            "INSERT INTO runs(created, request_key, request_hash, result) VALUES (?, ?, ?, ?)",
            (result["created"], key, digest, json.dumps(result)),
        )
        return {**result, "run_id": cursor.lastrowid, "reused": False}


def reject_json_constant(value):
    raise ValueError(f"Invalid JSON number: {value}")


class LimitedServer(ThreadingHTTPServer):
    request_queue_size = 32
    slots = BoundedSemaphore(24)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    ops_secret = None
    legacy_history = True
    public_mode = False
    timeout = 15
    rate_lock = Lock()
    rate_counts = {}

    def log_request(self, code="-", size="-"):
        # Avoid logging query strings, provider references, credentials or request bodies.
        category = "ops" if self.path.startswith("/api/v2/") else "demo" if self.path.startswith("/api/") else "page"
        self.log_message("%s %s %s", self.command, category, code)

    def limit(self, bucket, max_count):
        with self.rate_lock:
            window = int(monotonic() // 60)
            if len(self.rate_counts) >= 2048:
                stale = [key for key, value in self.rate_counts.items() if value[0] != window]
                for key in stale:
                    self.rate_counts.pop(key, None)
                if len(self.rate_counts) >= 2048:
                    raise Problem("Request rate limit reached", 429)
            key = (self.client_address[0], bucket)
            previous, count = self.rate_counts.get(key, (window, 0))
            count = (count if previous == window else 0) + 1
            if count > max_count:
                raise Problem("Request rate limit reached", 429)
            self.rate_counts[key] = (window, count)

    def send(self, data, status=200, kind="application/json", *, cookie=None):
        raw = json.dumps(data, ensure_ascii=False).encode() if kind == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def serve_operations(self, method, path, data=None):
        try:
            if self.public_mode:
                raise Problem("Organization, AI and external payout services are disabled in the public demo", 403)
            if path == "/api/v2/login":
                self.limit("login", 15)
            elif path.startswith("/api/v2/assistant/"):
                self.limit("assistant", 10)
            result = dispatch(DB, self.ops_secret, method, path, self.headers.get("Authorization"), data)
            if isinstance(result, Download):
                return self.send(result.data, kind="text/csv; charset=utf-8")
            return self.send(result)
        except Problem as error:
            return self.send({"error": str(error)}, error.status)
        except sqlite3.IntegrityError:
            return self.send({"error": "Record conflicts with an existing organization record"}, 409)
        except (ValueError, KeyError, TypeError) as error:
            return self.send({"error": str(error)}, 400)
        except sqlite3.Error:
            return self.send({"error": "Database unavailable"}, 500)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/healthz":
            try:
                uri = Path(DB).resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
                    if self.public_mode:
                        conn.execute("SELECT token_hash, expires FROM public_sessions LIMIT 0")
                        conn.execute("SELECT session, key, payload_hash, run, result FROM public_runs LIMIT 0")
                    else:
                        conn.execute("SELECT 1")
            except sqlite3.Error:
                return self.send({"status": "unavailable"}, 503)
            return self.send({"status": "ok"})
        if path.startswith("/api/v2/"):
            return self.serve_operations("GET", path)
        if path in FILES:
            name, kind = FILES[path]
            return self.send((ROOT / name).read_bytes(), kind=kind)
        if path == "/api/config":
            return self.send({
                "scenarios": SCENARIOS, "scenario_details": SCENARIO_DETAILS, "providers": PROVIDERS,
                "public_demo": self.public_mode,
            })
        if path == "/api/history":
            if self.public_mode:
                try:
                    token = public_demo.bound_token(self.headers.get("Cookie"), self.headers.get("X-FinTrace-Demo-Binding"))
                    return self.send(public_demo.history(DB, token))
                except Problem as error:
                    return self.send({"error": str(error)}, error.status)
            if not self.legacy_history:
                return self.send({"error": "Unscoped legacy run history is local-only"}, 403)
            try:
                with connect() as connection:
                    rows = connection.execute("SELECT id, result FROM runs ORDER BY id DESC LIMIT 100").fetchall()
            except sqlite3.Error:
                return self.send({"error": "Database unavailable"}, 500)
            return self.send([{**json.loads(result), "run_id": run_id} for run_id, result in rows])
        return self.send({"error": "Not found"}, 404)

    def do_POST(self):
        try:
            path = urlsplit(self.path).path
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                raise Problem("A single Content-Length header is required", 400)
            length = int(self.headers["Content-Length"])
            maximum = MAX_REQUEST_BYTES if path in ("/api/reconcile", "/api/v2/evidence", "/api/v2/evidence/preview") else 262144
            if not 0 < length <= maximum:
                raise Problem("Invalid request size", 413)
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise Problem("Incomplete request body", 400)
            if path == "/api/webhooks/cashfree":
                if self.public_mode or os.environ.get("FINTRACE_SANDBOX_ENABLED") != "1":
                    raise Problem("Sandbox webhooks are disabled", 403)
                self.limit("webhook", 120)
                return self.send(receive_webhook(DB, raw, self.headers, os.environ.get("CASHFREE_PAYOUT_WEBHOOK_SECRET")
                                                or os.environ.get("CASHFREE_PAYOUT_CLIENT_SECRET"),
                                                os.environ.get("FINTRACE_CASHFREE_ORG")))
            data = json.loads(raw, parse_constant=reject_json_constant)
            if not isinstance(data, dict):
                raise ValueError("Expected JSON object")
            if self.public_mode:
                self.limit("public-write", 60)
                public_demo.assert_same_origin(self.headers.get("Origin"), self.headers.get("Host"))
                if path in ("/api/public-demo/session", "/api/public-demo/reset"):
                    self.limit("public-session", 12)
                    prior_token = public_demo.cookie_token(self.headers.get("Cookie"))
                    token = public_demo.begin(DB, prior_token,
                                              reset=path.endswith("/reset"))
                    return self.send({"status": "ready", "resumed": token == prior_token,
                                      "binding": public_demo.session_binding(token)}, cookie=public_demo.cookie_value(token))
            if path.startswith("/api/v2/"):
                return self.serve_operations("POST", path, data)
            if path == "/api/simulate":
                if self.public_mode:
                    token = public_demo.bound_token(self.headers.get("Cookie"), self.headers.get("X-FinTrace-Demo-Binding"))
                    return self.send(public_demo.simulate_run(DB, token, data, simulate, REQUEST_KEY))
                if not self.legacy_history:
                    return self.send({"error": "Unscoped legacy simulation is local-only"}, 403)
                result = save_simulation(data)
            elif path == "/api/authorize":
                result = authorize(data["intent"], data["request"])
            elif path == "/api/route":
                routes = candidates(data["intent"], data["providers"])
                result = {"routes": routes, "selected": next((p["id"] for p in routes if p["eligible"]), None)}
            elif path == "/api/reconcile":
                if self.public_mode:
                    for field, sample in (("gateway_csv", "gateway"), ("bank_csv", "settlement"), ("intent_csv", "approved-intent")):
                        if field == "intent_csv" and data.get(field) is None:
                            continue
                        incoming = data.get(field)
                        known = (ROOT / "samples" / (sample + ".csv")).read_text(encoding="utf-8")
                        if not isinstance(incoming, str) or incoming.replace("\r\n", "\n").strip() != known.strip():
                            raise Problem("The public demo reconciles the provided sample CSVs only", 403)
                result = reconcile_csv(data["gateway_csv"], data["bank_csv"], data.get("intent_csv"))
            else:
                return self.send({"error": "Not found"}, 404)
            self.send(result)
        except Problem as error:
            self.send({"error": str(error)}, error.status)
        except socket.timeout:
            self.send({"error": "Request timed out"}, 408)
        except (ValueError, KeyError, TypeError, UnicodeError, csv.Error) as error:
            self.send({"error": str(error)}, 400)
        except sqlite3.Error:
            self.send({"error": "Database unavailable"}, 500)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default=os.environ.get("FINTRACE_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", os.environ.get("FINTRACE_PORT", "8000"))))
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--demo", action="store_true", help="Provision an isolated synthetic organization")
    parser.add_argument("--public-demo", action="store_true", default=os.environ.get("FINTRACE_PUBLIC_DEMO") == "1")
    arguments = parser.parse_args()
    Handler.public_mode = arguments.public_demo
    DB = arguments.db or Path(os.environ.get("FINTRACE_DB", ROOT / "fintrace-public.db" if arguments.public_demo else DB))
    Handler.ops_secret = os.environ.get("FINTRACE_SIGNING_KEY")
    Handler.legacy_history = arguments.host in ("127.0.0.1", "localhost")
    if Handler.ops_secret and len(Handler.ops_secret) < 32:
        parser.error("FINTRACE_SIGNING_KEY must contain at least 32 characters")
    if arguments.demo and (not Handler.ops_secret or not Handler.legacy_history or arguments.public_demo):
        parser.error("--demo requires a signing key and a localhost binding")
    if arguments.public_demo:
        if DB.resolve() == (ROOT / "fintrace.db").resolve():
            parser.error("Use a separate database for the public demo")
        with transaction(DB) as conn:
            existing = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('organizations','runs')").fetchone()
            if existing:
                parser.error("Public demo database must contain public fixture records only")
            public_demo.install(conn)
    else:
        with connect():
            pass
        if Handler.ops_secret:
            migrate(DB)
    if arguments.demo:
        supplied_password = os.environ.get("FINTRACE_DEMO_PASSWORD")
        password = supplied_password or secrets.token_urlsafe(18)
        if seed_demo(DB, password):
            print("Created synthetic-demo users: requester, approver, finance.", flush=True)
            if not supplied_password:
                print(f"Generated demo password: {password}", flush=True)
    print(f"FinTrace: http://{arguments.host}:{arguments.port}", flush=True)
    with LimitedServer((arguments.host, arguments.port), Handler) as server:
        worker = (start_worker(DB, Handler.ops_secret, os.environ.get("FINTRACE_CASHFREE_ORG"))
                  if Handler.ops_secret and not arguments.public_demo else None)
        try:
            server.serve_forever()
        finally:
            if worker:
                worker.set()
