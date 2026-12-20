# KageDMARC

A **100% self-contained**, all-in-one DMARC RUA receiver and executive intelligence dashboard — **out of the box in a single Docker container**.

No external Dovecot, IMAP mailbox, or Elasticsearch required. All you need is to deploy this docker and update your DNS. That's it!

## What's Inside

- **Receive-only Postfix** (`25/tcp`, opportunistic STARTTLS `>=TLSv1.2`, auto-generated 10-year self-signed cert, zero-outbound `error:` transports, strict recipient whitelist).
- **Native KageDMARC Ingestion Engine (`kagedmarc_ingest.py`)** — pure Python standard library Maildir → SQLite processor with:
  - `.xml`, `.xml.gz`, `.zip`, and recursive `message/rfc822` (forwarded report) extraction.
  - 16 MiB decompression cap (gzip/zip bomb protection) and DTD/ENTITY rejection (XXE protection).
  - SQLite WAL mode + `date_end` index for fast concurrent dashboard reads.
  - Graceful `report_id` deduplication (duplicates move cleanly to `cur/` instead of `DEADLETTER/`).
  - **Built-in Maildir retention cleanup** (`cur/` > 7 days, `DEADLETTER/` > 14 days; SQLite history stays intact forever).
  - **100% SQLite schema compatibility** with existing `parse-dmarc` databases (drop an existing `.sqlite` file into `/data/db/<tenant>.sqlite` to migrate seamlessly).
- **KageDMARC Web Dashboard** — read-only SQLite queries (`mode=ro`, `PRAGMA query_only=ON`), domain & period filtering, source IP drill-down, CSV export, **one-page PDF executive report export** (`reportlab`), HTTP Basic Auth, in-app password management, and **optional native HTTPS** (`TLSv1.2+` + HSTS).

---

## Configuration & File Guide

For a standard Docker deployment, **`docker-compose.yml` is the only file you need to edit.** Everything else works out of the box and only needs changes if you want to customize branding or behavior.

| File | Edit Needed? | Function / What to Customize |
| :--- | :--- | :--- |
| **`docker-compose.yml`** | **Required** | Mail hostname (`KAGEDMARC_HOSTNAME`), organizations/tenants & inbound emails (`KAGEDMARC_TENANTS`), exposed ports, default credentials, optional HTTPS, retention policy, and volume mounts. |
| **`logo.png`, `wallpaper.png`** | Optional | Brand emblem (header & PDF executive report) and dashboard background wallpaper. |
| **`index.html`** | Optional | Dashboard UI title/header text, layout, and labels. |
| **`app.py`** | Optional | Standalone environment defaults, HTTP Basic Auth logic, API endpoints, and HTTPS server settings. |
| **`kagedmarc_ingest.py`** | Optional | Native DMARC RUA XML parser, security limits (16 MiB cap, XXE filter), SQLite schema, and Maildir pruning logic. |
| **`docker-entrypoint.sh`** | Optional | Postfix receive-only configuration template (`main.cf`), auto-generated TLS certificate settings, and process supervision. |
| **`report_pdf.py`** | Optional | Layout, colors, and styling for the one-page PDF executive summary report. |

---

## Quick Start (All-in-One Docker)

### One-Liner (`docker run`, no clone required)

```bash
docker run -d --name kagedmarc --restart unless-stopped --security-opt no-new-privileges:true \
  -p 25:25 -p 9080:9080 \
  -e KAGEDMARC_HOSTNAME=in.dmarc.example.com \
  -e KAGEDMARC_TENANTS=org1:dmarc-org1@dmarc.example.com:9080 \
  -e KAGEDMARC_USER=admin -e KAGEDMARC_PASSWORD=kagenet \
  -v "$(pwd)/data:/data" \
  ghcr.io/syakirx/kagedmarc:latest
```

*(Add `-e KAGEDMARC_TLS_ENABLED=true` to enable native HTTPS right away.)*

### Docker Compose (Recommended for Multi-Tenant Setups)

1. Download `docker-compose.yml` and edit `KAGEDMARC_HOSTNAME` and `KAGEDMARC_TENANTS`:
   ```bash
   curl -fsSLO https://raw.githubusercontent.com/syakirx/KageDMARC/main/docker-compose.yml
   ```
2. Start the stack (or add `--build` to build locally from a cloned repo):
   ```bash
   docker compose up -d
   ```

Open **`http://localhost:9080`** (or **`https://localhost:9080`** if `KAGEDMARC_TLS_ENABLED=true`) and sign in with the default credentials:
   - **Username:** `admin`
   - **Password:** `kagenet`

> **Change the default password** before exposing the dashboard on any shared network — either via `KAGEDMARC_USER` / `KAGEDMARC_PASSWORD` or by clicking **Change password** in the web UI (12–128 characters). UI changes are saved as a PBKDF2-SHA256 hash inside `/data/auth/<tenant>.json` (persisted at `./data/auth/<tenant>.json`) and override `KAGEDMARC_PASSWORD`. Deleting the `.json` file resets login back to `KAGEDMARC_PASSWORD`.

---

## Optional Native HTTPS

Set `KAGEDMARC_TLS_ENABLED: "true"` in `docker-compose.yml`:
- **Out of the box:** If `/data/tls/dashboard.crt` and `/data/tls/dashboard.key` do not exist, the container automatically generates a 10-year self-signed RSA-2048 cert (`CN=${KAGEDMARC_HOSTNAME}`, SANs `DNS:${KAGEDMARC_HOSTNAME},DNS:localhost,IP:127.0.0.1`).
- **Custom / Let's Encrypt cert:** Mount your cert and key read-only:
  ```yaml
  volumes:
    - ./data:/data
    - /path/to/fullchain.pem:/data/tls/dashboard.crt:ro
    - /path/to/privkey.pem:/data/tls/dashboard.key:ro
  ```
- Serves `TLSv1.2+` and adds `Strict-Transport-Security: max-age=31536000; includeSubDomains`.

---

## Multiple Incoming Domains / Tenants (`docker-compose.yml` only)

You **only need to edit `docker-compose.yml`** to add multiple isolated DMARC inboxes/dashboards sharing port `25/tcp`:

```yaml
ports:
  - "25:25"
  - "9080:9080"   # org1 dashboard
  - "9081:9081"   # org2 dashboard

environment:
  KAGEDMARC_HOSTNAME: "in.dmarc.example.com"
  KAGEDMARC_TENANTS: "org1:dmarc-org1@dmarc.example.com:9080,org2:dmarc-org2@dmarc.example.com:9081"
  KAGEDMARC_USER: "admin"
  KAGEDMARC_PASSWORD: "kagenet"
  # Optional per-tenant overrides (uppercase name, '-' -> '_'):
  KAGEDMARC_USER_ORG2: "org2-admin"
  KAGEDMARC_PASSWORD_ORG2: "change-me-strong-password"
  KAGEDMARC_BRAND_ORG2: "Org2 DMARC"
```

Format for each comma-separated entry in `KAGEDMARC_TENANTS`:

```text
<name>:<email>:<dashboard_port>
```

- Postfix automatically creates isolated Maildirs (`/data/mail/<name>/Maildir/`), configures `virtual_mailbox_domains` for every unique email domain, and whitelists **only** the exact addresses listed.
- Each tenant runs a single unified `app.py` process with its own native ingestor, retention cleanup loop, SQLite DB (`/data/db/<name>.sqlite`), and auth hash (`/data/auth/<name>.json`).
- Apply changes with `docker compose up -d`.

> **Multiple physical incoming servers?** Run one container per host (each with its own `KAGEDMARC_HOSTNAME` + `A` record) and add secondary `MX` records (e.g., `MX 10 in1.dmarc.example.com.`, `MX 20 in2.dmarc.example.com.`). Each container stores its own SQLite DB locally.

---

## Required DNS Records

Assuming your receiver domain is `dmarc.example.com` and your mail hostname is `in.dmarc.example.com`:

| Type | Name | Value | Notes |
| :--- | :--- | :--- | :--- |
| `A` | `in.dmarc.example.com` | `<your-public-IP>` | **Must be DNS-only (Grey Cloud)** if using Cloudflare. Orange Cloud does **not** proxy SMTP (`25/tcp`). |
| `MX` | `dmarc.example.com` | `10 in.dmarc.example.com.` | Routes inbound DMARC reports to this server. |
| `TXT` | `dmarc.example.com` | `"v=spf1 -all"` | Hygiene: declares `dmarc.example.com` sends zero outbound mail. |
| `TXT` | `_dmarc.<domain>` | `"v=DMARC1; p=none; rua=mailto:dmarc-org1@dmarc.example.com"` | Preserve your existing policy if already enforced. |

### External Domain Authorization (RFC 7489 §7.1)

When a domain's `_dmarc` record sends reports to a **different organizational domain** than itself (e.g., pointing to `dmarc.example.com`), DMARC receivers verify that the receiver domain explicitly authorizes it before sending reports. Add one TXT record per external domain in your receiver's DNS zone (`example.com`):

| Type | Name *(relative to `example.com`)* | Value |
| :--- | :--- | :--- |
| `TXT` | `<otherdomain.tld>._report._dmarc.dmarc` | `"v=DMARC1;"` |
| `TXT` | `3rdpartydomain.net._report._dmarc.dmarc` | `"v=DMARC1;"` |

Verify with `dig`:

```bash
dig @1.1.1.1 +short A in.dmarc.example.com
dig @1.1.1.1 +short MX dmarc.example.com
dig @1.1.1.1 +short TXT dmarc.example.com
dig @1.1.1.1 +short TXT 3rdpartydomain.net._report._dmarc.dmarc.example.com
```

---

## Firewall & Ports to Open

| Port / Protocol | Direction | Source / Destination | Action | Why |
| :--- | :--- | :--- | :--- | :--- |
| **`25/tcp` (SMTP)** | **Inbound** | `0.0.0.0/0` (Public) | **ALLOW** | Required for Google, Microsoft, Yahoo, etc. to deliver RUA reports. |
| **`9080/tcp` (and extra tenant ports)** | **Inbound** | **VPN / LAN / Reverse Proxy only** | **ALLOW (private)** | KageDMARC dashboard (enable `KAGEDMARC_TLS_ENABLED=true` or use an HTTPS reverse proxy). |
| **`587/tcp`, `465/tcp`** | **Inbound** | `0.0.0.0/0` | **BLOCK / CLOSED** | Outbound submission is disabled. |
| **`53/udp+tcp`, `443/tcp`** | **Outbound** | Any | **ALLOW** | DNS resolution and security updates (outbound `25/tcp` can be blocked). |

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `KAGEDMARC_HOSTNAME` | `in.dmarc.example.com` | SMTP banner hostname (`myhostname`) and auto-generated TLS cert CN/SAN. |
| `KAGEDMARC_TENANTS` | `org1:dmarc-org1@dmarc.example.com:9080` | Comma-separated `<name>:<email>:<dash_port>` entries. |
| `KAGEDMARC_USER` | `admin` | Default HTTP Basic Auth username. |
| `KAGEDMARC_PASSWORD` | `kagenet` | Default HTTP Basic Auth password (overridden once changed in UI). |
| `KAGEDMARC_BRAND` | `KageDMARC` | Auth realm and PDF executive report title. |
| `KAGEDMARC_USER_<NAME>` | *(unset)* | Optional per-tenant username override (uppercase `<name>`, `-` → `_`). |
| `KAGEDMARC_PASSWORD_<NAME>` | *(unset)* | Optional per-tenant password override. |
| `KAGEDMARC_BRAND_<NAME>` | *(unset)* | Optional per-tenant brand override. |
| `KAGEDMARC_TLS_ENABLED` | `false` | Enable native HTTPS (`TLSv1.2+` + HSTS) on the dashboard port. |
| `KAGEDMARC_TLS_CERT` | `/data/tls/dashboard.crt` | Path to TLS certificate PEM (auto-generated if missing). |
| `KAGEDMARC_TLS_KEY` | `/data/tls/dashboard.key` | Path to TLS private key PEM (auto-generated if missing). |
| `KAGEDMARC_FETCH_INTERVAL` | `60` | Seconds between Maildir ingestion scans. |
| `KAGEDMARC_RETENTION_DAYS` | `7` | Delete processed emails in `Maildir/cur` older than N days (SQLite stays intact). |
| `KAGEDMARC_DEADLETTER_DAYS` | `14` | Delete unparseable emails in `Maildir/DEADLETTER` older than N days. |
| `KAGEDMARC_CLEANUP_INTERVAL` | `21600` | Seconds between automatic Maildir cleanup runs (default: 6 hours). |
| `KAGEDMARC_MESSAGE_SIZE_LIMIT` | `26214400` | Postfix max inbound message size in bytes (default: 25 MiB). |

*(Legacy `DMARC_DATABASE`, `DASHBOARD_*`, `MAIL_HOSTNAME`, `DMARC_TENANTS`, `FETCH_INTERVAL`, and `MAILDIR_RETENTION_DAYS` env vars are still accepted as fallbacks.)*

### Persistent Data Layout (`/data`)

| Path | Contents |
| :--- | :--- |
| `/data/mail/<tenant>/Maildir/` | Inbound Maildir (`new/`, `cur/`, `tmp/`, `DEADLETTER/`). |
| `/data/db/<tenant>.sqlite` | KageDMARC SQLite database (WAL mode; compatible with `parse-dmarc` DBs). |
| `/data/auth/<tenant>.json` | PBKDF2-SHA256 password hash written by the UI. |
| `/data/tls/smtpd.{crt,key}` | Auto-generated 10-year self-signed SMTP STARTTLS cert. |
| `/data/tls/dashboard.{crt,key}` | Dashboard HTTPS cert/key (auto-generated when `KAGEDMARC_TLS_ENABLED=true`). |

---

## Running Standalone (Without Docker)

```bash
pip install reportlab pillow   # or: apt install python3-reportlab python3-pil

KAGEDMARC_MAILDIR=/var/mail/dmarc-org1/Maildir \
KAGEDMARC_DB=/data/db/kagedmarc.sqlite \
KAGEDMARC_PORT=9080 \
KAGEDMARC_USER=admin \
KAGEDMARC_PASSWORD=kagenet \
KAGEDMARC_AUTH_FILE=/data/auth/kagedmarc.json \
python3 app.py
```

Omit `KAGEDMARC_MAILDIR` to run in read-only dashboard mode against an existing SQLite database. Health check endpoint: `GET /health` (requires Basic Auth; returns `{"ok": true, "reports": <count>, "ingestor": {...}}`).
