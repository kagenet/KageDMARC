#!/usr/bin/env python3
"""Native KageDMARC DMARC RUA ingestion engine (Maildir -> SQLite).

Pure Python standard library implementation with:
- Full schema compatibility with existing Parse DMARC SQLite databases
- WAL journal mode and date_end index for fast concurrent dashboard reads
- Decompression bomb cap (16 MiB) for gzip/zip payloads
- XXE / DTD rejection prior to XML parsing
- Recursive message/rfc822 unwrapping for forwarded reports
- Graceful duplicate report_id handling
- Periodic Maildir cur/ and DEADLETTER/ retention pruning
"""

import email
import email.policy
import gzip
import io
import json
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

MAX_DECOMPRESSED_BYTES = 16 * 1024 * 1024  # 16 MiB cap per report payload
MAX_MIME_DEPTH = 5
_DTD_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_CHUNK_SIZE = 64 * 1024

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id TEXT UNIQUE NOT NULL,
    org_name TEXT NOT NULL,
    email TEXT,
    domain TEXT NOT NULL,
    date_begin INTEGER NOT NULL,
    date_end INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    policy_p TEXT,
    policy_sp TEXT,
    policy_pct INTEGER,
    total_messages INTEGER,
    compliant_messages INTEGER,
    raw_report TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    source_ip TEXT NOT NULL,
    count INTEGER NOT NULL,
    disposition TEXT,
    dkim_result TEXT,
    spf_result TEXT,
    header_from TEXT,
    envelope_from TEXT,
    dkim_domains TEXT,
    spf_domains TEXT,
    FOREIGN KEY (report_id) REFERENCES reports(id)
);

CREATE INDEX IF NOT EXISTS idx_records_report_id ON records(report_id);
CREATE INDEX IF NOT EXISTS idx_records_source_ip ON records(source_ip);
CREATE INDEX IF NOT EXISTS idx_reports_date_begin ON reports(date_begin);
CREATE INDEX IF NOT EXISTS idx_reports_date_end ON reports(date_end);
CREATE INDEX IF NOT EXISTS idx_reports_domain ON reports(domain);
"""


class IngestSecurityError(ValueError):
    """Raised when an attachment violates safety caps or XML rules."""


def ensure_schema(db_path):
    """Create database parent dirs, tables, indexes, and enable WAL mode."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(path), timeout=10) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        db.executescript(SCHEMA_SQL)
        db.commit()


def _strip_ns(tag):
    if tag.startswith("{"):
        return tag.split("}", 1)[1]
    return tag


def _child_text(element, tag, default=""):
    if element is None:
        return default
    for child in element:
        if _strip_ns(child.tag) == tag:
            return (child.text or "").strip()
    return default


def _child_elem(element, tag):
    if element is None:
        return None
    for child in element:
        if _strip_ns(child.tag) == tag:
            return child
    return None


def _children(element, tag):
    if element is None:
        return []
    return [child for child in element if _strip_ns(child.tag) == tag]


def _safe_int(value, default=0):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _read_stream_capped(stream, limit=MAX_DECOMPRESSED_BYTES, label="payload"):
    chunks = []
    total = 0
    while True:
        chunk = stream.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise IngestSecurityError(f"Decompressed {label} exceeds {limit} byte limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _decompress_gzip(payload):
    with gzip.GzipFile(fileobj=io.BytesIO(payload), mode="rb") as gz:
        return _read_stream_capped(gz, label="gzip report")


def _extract_zip_xmls(payload):
    xmls = []
    with zipfile.ZipFile(io.BytesIO(payload), mode="r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if info.file_size > MAX_DECOMPRESSED_BYTES:
                raise IngestSecurityError(f"Zip entry {info.filename} exceeds {MAX_DECOMPRESSED_BYTES} byte limit")
            name_lower = info.filename.lower()
            if name_lower.endswith(".xml") or len(zf.infolist()) == 1:
                with zf.open(info, mode="r") as fh:
                    xmls.append(_read_stream_capped(fh, label=f"zip entry {info.filename}"))
    return xmls


def _looks_like_xml(payload):
    stripped = payload.lstrip()[:256].lower()
    return stripped.startswith(b"<?xml") or stripped.startswith(b"<feedback") or b"<feedback" in stripped


def _extract_xml_from_blob(payload, content_type="", filename=""):
    if not payload:
        return []
    ct = (content_type or "").lower()
    fn = (filename or "").lower()

    if payload.startswith(b"\x1f\x8b") or fn.endswith((".gz", ".gzip")) or "gzip" in ct:
        return [_decompress_gzip(payload)]
    if payload.startswith(b"PK\x03\x04") or fn.endswith(".zip") or "zip" in ct:
        return _extract_zip_xmls(payload)
    if fn.endswith(".xml") or ct in ("text/xml", "application/xml") or _looks_like_xml(payload):
        if len(payload) > MAX_DECOMPRESSED_BYTES:
            raise IngestSecurityError(f"XML payload exceeds {MAX_DECOMPRESSED_BYTES} byte limit")
        return [payload]
    return []


def extract_xml_payloads(msg, _depth=0):
    """Recursively extract DMARC XML payloads from an email.message.Message."""
    if _depth > MAX_MIME_DEPTH:
        return []
    payloads = []
    if msg.is_multipart():
        for part in msg.iter_parts():
            if part.get_content_type().lower() == "message/rfc822":
                nested_payload = part.get_payload()
                if isinstance(nested_payload, list):
                    for nested_msg in nested_payload:
                        payloads.extend(extract_xml_payloads(nested_msg, _depth + 1))
                else:
                    raw = part.get_payload(decode=True)
                    if raw:
                        nested_msg = email.message_from_bytes(raw, policy=email.policy.default)
                        payloads.extend(extract_xml_payloads(nested_msg, _depth + 1))
                continue
            raw = part.get_payload(decode=True)
            if raw:
                payloads.extend(
                    _extract_xml_from_blob(raw, part.get_content_type(), part.get_filename() or "")
                )
    else:
        raw = msg.get_payload(decode=True)
        if raw:
            payloads.extend(
                _extract_xml_from_blob(raw, msg.get_content_type(), msg.get_filename() or "")
            )
    return payloads


def parse_dmarc_xml(xml_bytes):
    """Parse RFC 7489 DMARC aggregate XML into a normalized dict."""
    if _DTD_RE.search(xml_bytes):
        raise IngestSecurityError("XML contains forbidden DOCTYPE or ENTITY declaration")
    if len(xml_bytes) > MAX_DECOMPRESSED_BYTES:
        raise IngestSecurityError("XML exceeds maximum allowed size")

    root = ET.fromstring(xml_bytes)
    if _strip_ns(root.tag).lower() != "feedback":
        raise ValueError(f"Unexpected root element <{_strip_ns(root.tag)}>; expected <feedback>")

    meta = _child_elem(root, "report_metadata")
    date_range = _child_elem(meta, "date_range")
    org_name = _child_text(meta, "org_name")
    report_email = _child_text(meta, "email")
    report_id = _child_text(meta, "report_id")
    date_begin = _safe_int(_child_text(date_range, "begin"))
    date_end = _safe_int(_child_text(date_range, "end"))
    extra_contact = _child_text(meta, "extra_contact_info")
    errors = [_e.text.strip() for _e in _children(meta, "error") if _e.text and _e.text.strip()]

    policy = _child_elem(root, "policy_published")
    domain = _child_text(policy, "domain").lower()
    adkim = (_child_text(policy, "adkim") or "r").lower()
    aspf = (_child_text(policy, "aspf") or "r").lower()
    policy_p = (_child_text(policy, "p") or "none").lower()
    policy_sp = (_child_text(policy, "sp") or policy_p).lower()
    policy_pct = _safe_int(_child_text(policy, "pct"), 100)
    policy_fo = _child_text(policy, "fo")

    if not report_id or not org_name or not domain:
        raise ValueError("Missing required DMARC metadata (report_id, org_name, or policy domain)")

    parsed_records = []
    raw_records = []
    total_messages = 0
    compliant_messages = 0

    for rec in _children(root, "record"):
        row = _child_elem(rec, "row")
        pe = _child_elem(row, "policy_evaluated")
        source_ip = _child_text(row, "source_ip")
        count = _safe_int(_child_text(row, "count"))
        disposition = (_child_text(pe, "disposition") or "none").lower()
        dkim_result = (_child_text(pe, "dkim") or "fail").lower()
        spf_result = (_child_text(pe, "spf") or "fail").lower()

        reasons = []
        for reason_el in _children(pe, "reason"):
            reasons.append({
                "Type": _child_text(reason_el, "type"),
                "Comment": _child_text(reason_el, "comment"),
            })

        ident = _child_elem(rec, "identifiers")
        header_from = _child_text(ident, "header_from").lower()
        envelope_from = _child_text(ident, "envelope_from").lower()
        envelope_to = _child_text(ident, "envelope_to").lower()

        auth = _child_elem(rec, "auth_results")
        dkim_auth = []
        for d_el in _children(auth, "dkim"):
            dkim_auth.append({
                "Domain": _child_text(d_el, "domain").lower(),
                "Selector": _child_text(d_el, "selector"),
                "Result": (_child_text(d_el, "result") or "none").lower(),
                "HumanResult": _child_text(d_el, "human_result"),
            })

        spf_auth = []
        for s_el in _children(auth, "spf"):
            spf_auth.append({
                "Domain": _child_text(s_el, "domain").lower(),
                "Scope": _child_text(s_el, "scope").lower(),
                "Result": (_child_text(s_el, "result") or "none").lower(),
            })

        total_messages += count
        if dkim_result == "pass" or spf_result == "pass":
            compliant_messages += count

        parsed_records.append({
            "source_ip": source_ip,
            "count": count,
            "disposition": disposition,
            "dkim_result": dkim_result,
            "spf_result": spf_result,
            "header_from": header_from,
            "envelope_from": envelope_from,
            "dkim_domains": json.dumps(dkim_auth, separators=(",", ":")),
            "spf_domains": json.dumps(spf_auth, separators=(",", ":")),
        })

        raw_records.append({
            "Row": {
                "SourceIP": source_ip,
                "Count": count,
                "PolicyEvaluated": {
                    "Disposition": disposition,
                    "DKIM": dkim_result,
                    "SPF": spf_result,
                    "Reason": reasons or None,
                },
            },
            "Identifiers": {
                "HeaderFrom": header_from,
                "EnvelopeFrom": envelope_from,
                "EnvelopeTo": envelope_to,
            },
            "AuthResults": {
                "DKIM": dkim_auth or None,
                "SPF": spf_auth or None,
            },
        })

    raw_report = {
        "Version": _child_text(root, "version"),
        "ReportMetadata": {
            "OrgName": org_name,
            "Email": report_email,
            "ExtraContactInfo": extra_contact,
            "ReportID": report_id,
            "DateRange": {"Begin": date_begin, "End": date_end},
            "Errors": errors or None,
        },
        "PolicyPublished": {
            "Domain": domain,
            "ADKIM": adkim,
            "ASPF": aspf,
            "P": policy_p,
            "SP": policy_sp,
            "PCT": policy_pct,
            "FO": policy_fo,
        },
        "Records": raw_records,
    }

    return {
        "report_id": report_id,
        "org_name": org_name,
        "email": report_email,
        "domain": domain,
        "date_begin": date_begin,
        "date_end": date_end,
        "policy_p": policy_p,
        "policy_sp": policy_sp,
        "policy_pct": policy_pct,
        "total_messages": total_messages,
        "compliant_messages": compliant_messages,
        "raw_report": json.dumps(raw_report, separators=(",", ":")),
        "records": parsed_records,
    }


def store_report(conn, report):
    """Insert a parsed report into SQLite. Returns True if inserted, False if duplicate."""
    now_ts = int(time.time())
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO reports (
            report_id, org_name, email, domain, date_begin, date_end, created_at,
            policy_p, policy_sp, policy_pct, total_messages, compliant_messages, raw_report
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            report["report_id"],
            report["org_name"],
            report["email"],
            report["domain"],
            report["date_begin"],
            report["date_end"],
            now_ts,
            report["policy_p"],
            report["policy_sp"],
            report["policy_pct"],
            report["total_messages"],
            report["compliant_messages"],
            report["raw_report"],
        ),
    )
    if cur.rowcount == 0:
        return False

    report_row_id = cur.lastrowid
    conn.executemany(
        """
        INSERT INTO records (
            report_id, source_ip, count, disposition, dkim_result, spf_result,
            header_from, envelope_from, dkim_domains, spf_domains
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                report_row_id,
                r["source_ip"],
                r["count"],
                r["disposition"],
                r["dkim_result"],
                r["spf_result"],
                r["header_from"],
                r["envelope_from"],
                r["dkim_domains"],
                r["spf_domains"],
            )
            for r in report["records"]
        ],
    )
    return True


def _move_maildir_file(src, target_dir):
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / src.name
    if dest.exists():
        dest = target_dir / f"{src.name}.{int(time.time() * 1000)}"
    os.replace(src, dest)


def process_maildir(maildir_path, db_path):
    """Ingest all new messages in <maildir_path>/new into SQLite."""
    maildir = Path(maildir_path)
    new_dir = maildir / "new"
    cur_dir = maildir / "cur"
    dl_dir = maildir / "DEADLETTER"
    new_dir.mkdir(parents=True, exist_ok=True)
    cur_dir.mkdir(parents=True, exist_ok=True)

    stats = {"processed": 0, "duplicates": 0, "deadlettered": 0, "errors": 0}
    files = sorted(
        (p for p in new_dir.iterdir() if p.is_file() and not p.name.startswith(".")),
        key=lambda p: p.stat().st_mtime,
    )
    if not files:
        return stats

    ensure_schema(db_path)

    for path in files:
        try:
            raw_bytes = path.read_bytes()
            msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)
            xml_payloads = extract_xml_payloads(msg)
            if not xml_payloads:
                raise ValueError("No DMARC XML report attachment found")

            parsed_reports = [parse_dmarc_xml(blob) for blob in xml_payloads]
            with sqlite3.connect(str(db_path), timeout=10) as conn:
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA busy_timeout=5000")
                for report in parsed_reports:
                    if store_report(conn, report):
                        stats["processed"] += 1
                    else:
                        stats["duplicates"] += 1
                conn.commit()

            _move_maildir_file(path, cur_dir)
        except Exception as exc:
            print(f"[kagedmarc-ingest] deadletter {path.name}: {exc}", flush=True)
            stats["deadlettered"] += 1
            stats["errors"] += 1
            try:
                _move_maildir_file(path, dl_dir)
            except OSError as move_exc:
                print(f"[kagedmarc-ingest] failed to move {path.name} to DEADLETTER: {move_exc}", flush=True)

    return stats


def prune_maildir(maildir_path, cur_days=7, deadletter_days=14):
    """Delete old processed files from cur/ and DEADLETTER/ without touching new/ or SQLite."""
    maildir = Path(maildir_path)
    now = time.time()
    removed = {"cur": 0, "deadletter": 0}

    for key, subdir, days in (("cur", "cur", cur_days), ("deadletter", "DEADLETTER", deadletter_days)):
        target = maildir / subdir
        if not target.is_dir() or days < 0:
            continue
        cutoff = now - days * 86400
        for entry in target.iterdir():
            if not entry.is_file():
                continue
            try:
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed[key] += 1
            except OSError:
                continue

    return removed


class IngestWorker:
    """Background daemon thread for periodic Maildir ingestion and retention cleanup."""

    def __init__(self, maildir_path, db_path, fetch_interval=60, cur_days=7, deadletter_days=14, cleanup_interval=21600):
        self.maildir_path = str(maildir_path)
        self.db_path = str(db_path)
        self.fetch_interval = max(5, int(fetch_interval))
        self.cur_days = max(0, int(cur_days))
        self.deadletter_days = max(0, int(deadletter_days))
        self.cleanup_interval = max(60, int(cleanup_interval))
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self._stats = {
            "enabled": True,
            "maildir": self.maildir_path,
            "fetch_interval_seconds": self.fetch_interval,
            "last_run": None,
            "last_cleanup": None,
            "processed": 0,
            "duplicates": 0,
            "deadlettered": 0,
            "errors": 0,
            "pruned_cur": 0,
            "pruned_deadletter": 0,
        }

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="kagedmarc-ingest", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def status(self):
        with self._lock:
            return dict(self._stats)

    def _run(self):
        last_cleanup = 0.0
        while not self._stop_event.is_set():
            try:
                res = process_maildir(self.maildir_path, self.db_path)
                with self._lock:
                    self._stats["last_run"] = int(time.time())
                    self._stats["processed"] += res["processed"]
                    self._stats["duplicates"] += res["duplicates"]
                    self._stats["deadlettered"] += res["deadlettered"]
                    self._stats["errors"] += res["errors"]
                if any(res.values()):
                    print(
                        f"[kagedmarc-ingest] processed={res['processed']} "
                        f"duplicates={res['duplicates']} deadlettered={res['deadlettered']}",
                        flush=True,
                    )
            except Exception as exc:
                with self._lock:
                    self._stats["errors"] += 1
                print(f"[kagedmarc-ingest] cycle error: {exc}", flush=True)

            now = time.time()
            if now - last_cleanup >= self.cleanup_interval:
                try:
                    pruned = prune_maildir(self.maildir_path, self.cur_days, self.deadletter_days)
                    last_cleanup = now
                    with self._lock:
                        self._stats["last_cleanup"] = int(now)
                        self._stats["pruned_cur"] += pruned["cur"]
                        self._stats["pruned_deadletter"] += pruned["deadletter"]
                    if pruned["cur"] or pruned["deadletter"]:
                        print(
                            f"[kagedmarc-cleanup] pruned cur={pruned['cur']} deadletter={pruned['deadletter']}",
                            flush=True,
                        )
                except Exception as exc:
                    print(f"[kagedmarc-cleanup] error: {exc}", flush=True)

            self._stop_event.wait(self.fetch_interval)
