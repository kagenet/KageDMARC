#!/usr/bin/env python3
"""Read-only DMARC dashboard for an existing Parse DMARC SQLite database."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
DB = os.environ.get("DMARC_DATABASE", "/var/lib/parse-dmarc/kagenet.sqlite")
HOST = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
PORT = int(os.environ.get("DASHBOARD_PORT", "9080"))
USER = os.environ.get("DASHBOARD_USER", "admin")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "kagenet")
AUTH_FILE = Path(os.environ.get("DASHBOARD_AUTH_FILE", "/var/lib/dmarc-kagenet-dashboard/auth.json"))
HASH_ITERATIONS = 260_000


def make_auth(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, HASH_ITERATIONS)
    return {"version": 1, "iterations": HASH_ITERATIONS, "salt": salt.hex(), "hash": digest.hex()}


def password_valid(password):
    if AUTH_FILE.exists():
        auth = json.loads(AUTH_FILE.read_text())
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(auth["salt"]), auth["iterations"])
        return hmac.compare_digest(digest, bytes.fromhex(auth["hash"]))
    return bool(PASSWORD) and hmac.compare_digest(password, PASSWORD)


def save_auth(password):
    temporary = AUTH_FILE.with_name(AUTH_FILE.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(make_auth(password), out, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, AUTH_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def connect():
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args)]


def data(domain, days):
    with connect() as db:
        latest = db.execute("SELECT MAX(date_end) FROM reports").fetchone()[0] or 0
        domains = rows(db, "SELECT domain, SUM(total_messages) AS messages FROM reports GROUP BY domain ORDER BY messages DESC")
        valid_domains = {d["domain"] for d in domains}
        if domain not in valid_domains:
            domain = "all"
        where, args = [], []
        if domain != "all":
            where.append("r.domain = ?")
            args.append(domain)
        if days in (7, 14, 30):
            where.append("r.date_end >= ?")
            args.append(latest - days * 86400)
        clause = " WHERE " + " AND ".join(where) if where else ""
        args = tuple(args)
        summary = db.execute("SELECT COUNT(*) reports, COALESCE(SUM(r.total_messages),0) messages, COALESCE(SUM(r.compliant_messages),0) compliant, MIN(r.date_begin) first_seen, MAX(r.date_end) last_seen FROM reports r" + clause, args).fetchone()
        base = " FROM records x JOIN reports r ON r.id=x.report_id" + clause
        sources = rows(db, "SELECT x.source_ip ip, SUM(x.count) messages, SUM(CASE WHEN x.dkim_result='pass' OR x.spf_result='pass' THEN x.count ELSE 0 END) compliant, COUNT(DISTINCT r.id) reports, COUNT(DISTINCT r.domain) domains" + base + " GROUP BY x.source_ip ORDER BY messages DESC", args)
        auth = rows(db, "SELECT COALESCE(x.dkim_result,'unknown') dkim, COALESCE(x.spf_result,'unknown') spf, SUM(x.count) messages" + base + " GROUP BY dkim,spf ORDER BY messages DESC", args)
        disposition = rows(db, "SELECT COALESCE(x.disposition,'unknown') name, SUM(x.count) messages" + base + " GROUP BY name ORDER BY messages DESC", args)
        providers = rows(db, "SELECT r.org_name name, SUM(r.total_messages) messages, SUM(r.compliant_messages) compliant, COUNT(*) reports FROM reports r" + clause + " GROUP BY r.org_name ORDER BY messages DESC LIMIT 12", args)
        domain_mix = rows(db, "SELECT r.domain name, SUM(r.total_messages) messages, SUM(r.compliant_messages) compliant FROM reports r" + clause + " GROUP BY r.domain ORDER BY messages DESC", args)
        trend = rows(db, "SELECT date(r.date_begin,'unixepoch') day, SUM(r.total_messages) messages, SUM(r.compliant_messages) compliant FROM reports r" + clause + " GROUP BY day ORDER BY day", args)
        reports = rows(db, "SELECT r.id, r.org_name provider, r.domain, r.date_begin, r.date_end, r.total_messages messages, r.compliant_messages compliant FROM reports r" + clause + " ORDER BY r.date_end DESC, r.id DESC LIMIT 80", args)
        return {"latest": latest, "domain": domain, "days": days, "domains": domains, "summary": dict(summary), "sources": sources, "auth": auth, "disposition": disposition, "providers": providers, "domain_mix": domain_mix, "trend": trend, "reports": reports}


class Handler(BaseHTTPRequestHandler):
    def _auth(self):
        if not AUTH_FILE.exists() and not PASSWORD:
            self.send_error(503, "Dashboard password is not configured")
            return False
        header = self.headers.get("Authorization", "")
        try:
            scheme, token = header.split(" ", 1)
            decoded = base64.b64decode(token, validate=True).decode("utf-8")
            username, password = decoded.split(":", 1)
            valid = scheme.lower() == "basic" and hmac.compare_digest(username, USER) and password_valid(password)
        except (ValueError, UnicodeDecodeError):
            valid = False
        if valid:
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="DMARC KageNet"')
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return False

    def do_POST(self):
        if urlparse(self.path).path != "/api/change-password":
            self.send_error(404)
            return
        if not self._auth():
            return
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and origin not in ("http://" + host, "https://" + host):
            self._json({"error": "Invalid request origin"}, 403)
            return
        if self.headers.get("Content-Type", "").split(";", 1)[0].lower() != "application/json":
            self._json({"error": "Expected JSON"}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2048:
                raise ValueError("Invalid request size")
            body = json.loads(self.rfile.read(length))
            current = body["current_password"]
            new = body["new_password"]
            if not isinstance(current, str) or not isinstance(new, str):
                raise ValueError("Passwords must be text")
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            self._json({"error": str(exc)}, 400)
            return
        if not password_valid(current):
            self._json({"error": "Current password is incorrect"}, 400)
            return
        if not 12 <= len(new) <= 128:
            self._json({"error": "Use 12 to 128 characters for the new password"}, 400)
            return
        if hmac.compare_digest(current, new):
            self._json({"error": "Choose a different password"}, 400)
            return
        try:
            save_auth(new)
        except OSError:
            self._json({"error": "Could not save the new password"}, 503)
            return
        self._json({"ok": True})

    def do_GET(self):
        if not self._auth():
            return
        url = urlparse(self.path)
        if url.path == "/health":
            try:
                with connect() as db:
                    count = db.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
                self._send(json.dumps({"ok": True, "reports": count}).encode(), "application/json")
            except Exception as exc:
                self.send_error(503, str(exc))
        elif url.path == "/api/dashboard":
            query = parse_qs(url.query)
            domain = query.get("domain", ["all"])[0][:100]
            try:
                days = int(query.get("days", ["30"])[0])
            except ValueError:
                days = 30
            if days not in (0, 7, 14, 30):
                days = 30
            try:
                payload = json.dumps(data(domain, days), separators=(",", ":")).encode()
                self._send(payload, "application/json")
            except Exception as exc:
                self.send_error(503, str(exc))
        elif url.path in ("/", "/index.html"):
            self._send((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/logo.png":
            self._send((ROOT / "logo.png").read_bytes(), "image/png")
        elif url.path == "/wallpaper.png":
            self._send((ROOT / "wallpaper.png").read_bytes(), "image/png")
        elif url.path == "/manrope.woff2":
            self._send((ROOT / "Manrope-Variable.woff2").read_bytes(), "font/woff2")
        else:
            self.send_error(404)

    def _json(self, value, status=200):
        self._send(json.dumps(value).encode(), "application/json", status)

    def _send(self, payload, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    print(f"DMARC dashboard listening on {HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
