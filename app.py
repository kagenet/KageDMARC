#!/usr/bin/env python3
"""KageDMARC self-contained DMARC RUA ingestion engine and dashboard."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import signal
import sqlite3
import ssl
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from kagedmarc_ingest import IngestWorker, ensure_schema
from report_pdf import build_report

ROOT = Path(__file__).resolve().parent
DB = os.environ.get("KAGEDMARC_DB") or os.environ.get("DMARC_DATABASE", "/data/db/kagedmarc.sqlite")
MAILDIR = os.environ.get("KAGEDMARC_MAILDIR") or os.environ.get("MAILDIR_PATH", "")
HOST = os.environ.get("KAGEDMARC_HOST") or os.environ.get("DASHBOARD_HOST", "0.0.0.0")
PORT = int(os.environ.get("KAGEDMARC_PORT") or os.environ.get("DASHBOARD_PORT", "9080"))
USER = os.environ.get("KAGEDMARC_USER") or os.environ.get("DASHBOARD_USER", "admin")
PASSWORD = os.environ.get("KAGEDMARC_PASSWORD") or os.environ.get("DASHBOARD_PASSWORD", "kagenet")
AUTH_FILE = Path(os.environ.get("KAGEDMARC_AUTH_FILE") or os.environ.get("DASHBOARD_AUTH_FILE", "/data/auth/kagedmarc.json"))
BRAND = os.environ.get("KAGEDMARC_BRAND", "KageDMARC")
FETCH_INTERVAL = int(os.environ.get("KAGEDMARC_FETCH_INTERVAL") or os.environ.get("FETCH_INTERVAL", "60"))
RETENTION_DAYS = int(os.environ.get("KAGEDMARC_RETENTION_DAYS") or os.environ.get("MAILDIR_RETENTION_DAYS", "7"))
DEADLETTER_DAYS = int(os.environ.get("KAGEDMARC_DEADLETTER_DAYS") or os.environ.get("DEADLETTER_RETENTION_DAYS", "14"))
CLEANUP_INTERVAL = int(os.environ.get("KAGEDMARC_CLEANUP_INTERVAL") or os.environ.get("CLEANUP_INTERVAL_SECONDS", "21600"))
TLS_ENABLED = os.environ.get("KAGEDMARC_TLS_ENABLED", "false").lower() in ("1", "true", "yes", "on")
TLS_CERT = os.environ.get("KAGEDMARC_TLS_CERT", "/data/tls/dashboard.crt")
TLS_KEY = os.environ.get("KAGEDMARC_TLS_KEY", "/data/tls/dashboard.key")
HASH_ITERATIONS = 260_000
PERIODS = {"0", "7", "14", "30", "this_month", "last_month"}
INGEST_WORKER = None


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


def decode_record_auth(record):
    for column, target in (("dkim_domains", "dkim_auth"), ("spf_domains", "spf_auth")):
        value = record.pop(column)
        try:
            parsed = json.loads(value) if value else None
        except (TypeError, ValueError):
            parsed = None
        record[target] = parsed if isinstance(parsed, list) else []
    return record


def report_details(report_id):
    with connect() as db:
        report = db.execute("SELECT id, report_id, org_name, email, domain, date_begin, date_end, policy_p, policy_sp, policy_pct, total_messages, compliant_messages, raw_report FROM reports WHERE id = ?", (report_id,)).fetchone()
        if report is None:
            return None
        report = dict(report)
        raw = report.pop("raw_report")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {"unparsed_report": raw}
        if not isinstance(raw, dict):
            raw = {"unparsed_report": raw}
        policy = raw.get("PolicyPublished") or {}
        report["adkim"] = policy.get("ADKIM") or "r"
        report["aspf"] = policy.get("ASPF") or "r"
        total = report["total_messages"] or 0
        compliant = report["compliant_messages"] or 0
        report["status"] = "none" if total == 0 else "pass" if compliant >= total else "fail" if compliant == 0 else "warn"
        records = rows(db, "SELECT id, source_ip, count, disposition, dkim_result, spf_result, header_from, envelope_from, dkim_domains, spf_domains FROM records WHERE report_id = ? ORDER BY count DESC, id", (report_id,))
        for record in records:
            decode_record_auth(record)
        return {"report": report, "records": records, "raw": raw}


def source_details(ip, domain="all", result="fail", query="", date_from="", date_to="", offset=0):
    """Search every retained aggregate record for a sending IP, with pagination."""
    if not ip or len(ip) > 64 or result not in ("all", "pass", "fail") or len(query) > 100 or not 0 <= offset <= 1_000_000:
        raise ValueError("Invalid source search")

    def day_boundary(value):
        if not value:
            return None
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("Invalid date")
        return parsed

    start_day, end_day = day_boundary(date_from), day_boundary(date_to)
    if start_day and end_day and start_day > end_day:
        raise ValueError("Start date is after end date")
    if end_day == date.max:
        raise ValueError("Invalid end date")
    with connect() as db:
        if db.execute("SELECT 1 FROM records WHERE source_ip = ? LIMIT 1", (ip,)).fetchone() is None:
            return None
        domains = [row[0] for row in db.execute("SELECT DISTINCT r.domain FROM records x JOIN reports r ON r.id = x.report_id WHERE x.source_ip = ? ORDER BY r.domain", (ip,))]
        if domain != "all" and domain not in domains:
            raise ValueError("Unknown domain for this source")
        where, args = ["x.source_ip = ?"], [ip]
        if domain != "all":
            where.append("r.domain = ?")
            args.append(domain)
        if start_day:
            where.append("r.date_begin >= ?")
            args.append(int(datetime(start_day.year, start_day.month, start_day.day, tzinfo=timezone.utc).timestamp()))
        if end_day:
            next_day = end_day + timedelta(days=1)
            where.append("r.date_begin < ?")
            args.append(int(datetime(next_day.year, next_day.month, next_day.day, tzinfo=timezone.utc).timestamp()))
        base = " FROM records x JOIN reports r ON r.id = x.report_id WHERE " + " AND ".join(where)
        scoped_args = tuple(args)
        failed = "COALESCE(x.dkim_result,'') != 'pass' AND COALESCE(x.spf_result,'') != 'pass'"
        summary = db.execute("SELECT COUNT(*) record_rows, COUNT(DISTINCT r.id) reports, COUNT(DISTINCT r.domain) domains, COALESCE(SUM(x.count),0) messages, COALESCE(SUM(CASE WHEN " + failed + " THEN x.count ELSE 0 END),0) failed, MIN(r.date_begin) first_seen, MAX(r.date_end) last_seen" + base, scoped_args).fetchone()
        from_domains = rows(db, "SELECT COALESCE(NULLIF(x.header_from,''),'Not reported') name, SUM(x.count) messages, SUM(CASE WHEN " + failed + " THEN x.count ELSE 0 END) failed" + base + " GROUP BY name ORDER BY failed DESC, messages DESC LIMIT 8", scoped_args)
        filtered_where = list(where)
        filtered_args = list(args)
        if result == "fail":
            filtered_where.append(failed)
        elif result == "pass":
            filtered_where.append("(x.dkim_result = 'pass' OR x.spf_result = 'pass')")
        if query:
            terms = ("x.header_from", "x.envelope_from", "CAST(x.dkim_domains AS TEXT)", "CAST(x.spf_domains AS TEXT)", "r.org_name", "r.report_id")
            filtered_where.append("(" + " OR ".join(f"instr(lower(COALESCE({term},'')), ?) > 0" for term in terms) + ")")
            filtered_args.extend([query.lower()] * len(terms))
        filtered_base = " FROM records x JOIN reports r ON r.id = x.report_id WHERE " + " AND ".join(filtered_where)
        total_records = db.execute("SELECT COUNT(*)" + filtered_base, filtered_args).fetchone()[0]
        records = rows(db, "SELECT x.id, x.source_ip, x.count, x.disposition, x.dkim_result, x.spf_result, x.header_from, x.envelope_from, x.dkim_domains, x.spf_domains, r.id report_id, r.report_id report_key, r.org_name report_org, r.domain report_domain, r.date_begin report_date_begin, r.date_end report_date_end" + filtered_base + " ORDER BY r.date_end DESC, r.id DESC, x.id DESC LIMIT 50 OFFSET ?", tuple(filtered_args) + (offset,))
        for record in records:
            decode_record_auth(record)
        return {"ip": ip, "domain": domain, "result": result, "query": query, "date_from": date_from, "date_to": date_to, "offset": offset, "limit": 50, "total_records": total_records, "domains": domains, "summary": dict(summary), "from_domains": from_domains, "records": records}


def data(domain, period):
    period = str(period)
    if period not in PERIODS:
        period = "30"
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
        if period in ("7", "14", "30"):
            where.append("r.date_end >= ?")
            args.append(latest - int(period) * 86400)
            period_label = f"Last {period} days"
        elif period in ("this_month", "last_month"):
            now = datetime.now(timezone.utc)
            current_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
            if period == "last_month":
                if now.month == 1:
                    start = datetime(now.year - 1, 12, 1, tzinfo=timezone.utc)
                else:
                    start = datetime(now.year, now.month - 1, 1, tzinfo=timezone.utc)
                end = current_start
                period_label = "Previous month - " + start.strftime("%B %Y")
            else:
                start = current_start
                if now.month == 12:
                    end = datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
                else:
                    end = datetime(now.year, now.month + 1, 1, tzinfo=timezone.utc)
                period_label = start.strftime("%B %Y") + " (month to date)"
            where.extend(("r.date_begin >= ?", "r.date_begin < ?"))
            args.extend((int(start.timestamp()), int(end.timestamp())))
        else:
            period_label = "All available data"
        clause = " WHERE " + " AND ".join(where) if where else ""
        args = tuple(args)
        summary = db.execute("SELECT COUNT(*) reports, COUNT(DISTINCT r.org_name) reporting_orgs, COALESCE(SUM(r.total_messages),0) messages, COALESCE(SUM(r.compliant_messages),0) compliant, MIN(r.date_begin) first_seen, MAX(r.date_end) last_seen, MIN(r.date_begin) observed_first, MAX(r.date_begin) observed_last FROM reports r" + clause, args).fetchone()
        base = " FROM records x JOIN reports r ON r.id=x.report_id" + clause
        sources = rows(db, "SELECT x.source_ip ip, SUM(x.count) messages, SUM(CASE WHEN x.dkim_result='pass' OR x.spf_result='pass' THEN x.count ELSE 0 END) compliant, COUNT(DISTINCT r.id) reports, COUNT(DISTINCT r.domain) domains" + base + " GROUP BY x.source_ip ORDER BY messages DESC", args)
        auth = rows(db, "SELECT COALESCE(x.dkim_result,'unknown') dkim, COALESCE(x.spf_result,'unknown') spf, SUM(x.count) messages" + base + " GROUP BY dkim,spf ORDER BY messages DESC", args)
        disposition = rows(db, "SELECT COALESCE(x.disposition,'unknown') name, SUM(x.count) messages" + base + " GROUP BY name ORDER BY messages DESC", args)
        providers = rows(db, "SELECT r.org_name name, SUM(r.total_messages) messages, SUM(r.compliant_messages) compliant, COUNT(*) reports FROM reports r" + clause + " GROUP BY r.org_name ORDER BY messages DESC LIMIT 12", args)
        domain_mix = rows(db, "SELECT r.domain name, SUM(r.total_messages) messages, SUM(r.compliant_messages) compliant FROM reports r" + clause + " GROUP BY r.domain ORDER BY messages DESC", args)
        trend = rows(db, "SELECT date(r.date_begin,'unixepoch') day, SUM(r.total_messages) messages, SUM(r.compliant_messages) compliant FROM reports r" + clause + " GROUP BY day ORDER BY day", args)
        reports = rows(db, "SELECT r.id, r.org_name provider, r.domain, r.date_begin, r.date_end, r.total_messages messages, r.compliant_messages compliant, CASE WHEN r.total_messages=0 THEN 'none' WHEN r.compliant_messages>=r.total_messages THEN 'pass' WHEN r.compliant_messages=0 THEN 'fail' ELSE 'warn' END status FROM reports r" + clause + " ORDER BY r.date_end DESC, r.id DESC LIMIT 80", args)
        return {"latest": latest, "domain": domain, "days": period, "period_label": period_label, "domains": domains, "summary": dict(summary), "sources": sources, "auth": auth, "disposition": disposition, "providers": providers, "domain_mix": domain_mix, "trend": trend, "reports": reports}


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
        self.send_header("WWW-Authenticate", f'Basic realm="{BRAND}"')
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
                ingestor = INGEST_WORKER.status() if INGEST_WORKER else {"enabled": False}
                self._send(json.dumps({"ok": True, "reports": count, "ingestor": ingestor}).encode(), "application/json")
            except Exception as exc:
                self.send_error(503, str(exc))
        elif url.path in ("/api/dashboard", "/api/executive-report"):
            query = parse_qs(url.query)
            domain = query.get("domain", ["all"])[0][:100]
            period = query.get("days", ["30"])[0]
            if period not in PERIODS:
                self.send_error(400, "Invalid period")
                return
            try:
                result = data(domain, period)
                if url.path == "/api/dashboard":
                    self._send(json.dumps(result, separators=(",", ":")).encode(), "application/json")
                else:
                    if domain != "all" and result["domain"] != domain:
                        self.send_error(400, "Unknown domain")
                        return
                    pdf = build_report(result, BRAND, ROOT / "logo.png", dark=True)
                    scope = "all-domains" if result["domain"] == "all" else "".join(c if c in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-" else "-" for c in result["domain"])
                    filename = f"kagedmarc-executive-{scope}-{period}.pdf"
                    self._send(pdf, "application/pdf", filename=filename)
            except Exception as exc:
                self.send_error(503, str(exc))
        elif url.path == "/api/report":
            try:
                report_id = int(parse_qs(url.query).get("id", [""])[0])
                if not 0 < report_id < 2**63:
                    raise ValueError("Invalid report ID")
            except ValueError:
                self.send_error(400, "Invalid report ID")
                return
            try:
                result = report_details(report_id)
                if result is None:
                    self.send_error(404, "Report not found")
                else:
                    self._send(json.dumps(result, separators=(",", ":")).encode(), "application/json")
            except Exception as exc:
                self.send_error(503, str(exc))
        elif url.path == "/api/source":
            query = parse_qs(url.query)
            ip = query.get("ip", [""])[0]
            domain = query.get("domain", ["all"])[0]
            result_filter = query.get("result", ["fail"])[0]
            search = query.get("q", [""])[0]
            date_from = query.get("from", [""])[0]
            date_to = query.get("to", [""])[0]
            try:
                offset = int(query.get("offset", ["0"])[0])
                result = source_details(ip, domain, result_filter, search, date_from, date_to, offset)
                if result is None:
                    self.send_error(404, "Source IP not found")
                else:
                    self._send(json.dumps(result, separators=(",", ":")).encode(), "application/json")
            except ValueError as exc:
                self.send_error(400, str(exc))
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
        elif url.path == "/report-view.css":
            self._send((ROOT / "report-view.css").read_bytes(), "text/css; charset=utf-8")
        elif url.path == "/report-view.js":
            self._send((ROOT / "report-view.js").read_bytes(), "application/javascript; charset=utf-8")
        else:
            self.send_error(404)

    def _json(self, value, status=200):
        self._send(json.dumps(value).encode(), "application/json", status)

    def _send(self, payload, content_type, status=200, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if TLS_ENABLED:
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    ensure_schema(DB)
    AUTH_FILE.parent.mkdir(parents=True, exist_ok=True)
    if MAILDIR:
        INGEST_WORKER = IngestWorker(
            maildir_path=MAILDIR,
            db_path=DB,
            fetch_interval=FETCH_INTERVAL,
            cur_days=RETENTION_DAYS,
            deadletter_days=DEADLETTER_DAYS,
            cleanup_interval=CLEANUP_INTERVAL,
        )
        INGEST_WORKER.start()
        print(f"KageDMARC ingestor active on {MAILDIR} -> {DB} (interval={FETCH_INTERVAL}s)", flush=True)
    else:
        print(f"KageDMARC ingestor disabled (read-only mode on {DB})", flush=True)

    server = ThreadingHTTPServer((HOST, PORT), Handler)
    scheme = "http"
    if TLS_ENABLED:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=TLS_CERT, keyfile=TLS_KEY)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        scheme = "https"

    def _shutdown(signum, _frame):
        print(f"KageDMARC shutting down (signal {signum})", flush=True)
        if INGEST_WORKER:
            INGEST_WORKER.stop()
        server.shutdown()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    print(f"KageDMARC dashboard listening on {scheme}://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    finally:
        if INGEST_WORKER:
            INGEST_WORKER.stop()
        server.server_close()
