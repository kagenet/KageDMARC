# KageDMARC

An all-in-one, self-hosted DMARC RUA receiver and intelligence dashboard — **out of the box in a single Docker container**.

Includes:
- **Receive-only Postfix** (port `25/tcp`, opportunistic STARTTLS `>=TLSv1.2`, zero-outbound guaranteed, strict recipient whitelist).
- **[`dmarcguardhq/parse-dmarc`](https://github.com/dmarcguardhq/parse-dmarc) (`v1.7.3`)** — ingests `.xml`, `.xml.gz`, `.zip`, and forwarded `message/rfc822` DMARC aggregate reports into SQLite and optionally exposes Prometheus `/metrics`.
- **KageDMARC Web Dashboard** — read-only SQLite viewer (`mode=ro`, `PRAGMA query_only=ON`) with domain/period filtering, source IP drill-down, CSV export, **one-page PDF executive report export** (`reportlab`), HTTP Basic Auth, and in-app password management.
- **Automated Maildir cleanup loop** — prunes old processed emails from `cur/` and `DEADLETTER/` while keeping all parsed report data permanently in SQLite.

> **Important Dependency:** KageDMARC's web dashboard is **fully dependent on [`dmarcguardhq/parse-dmarc`](https://github.com/dmarcguardhq/parse-dmarc)** as it reads directly from the Parse DMARC SQLite database schema (`reports` and `records` tables). The all-in-one Docker image bundles `parse-dmarc` automatically; if running `app.py` standalone without Docker, you must already have `parse-dmarc` populating the database.

---

## Quick Start (All-in-One Docker)

> **Private Repository / GHCR Note:** Because the GitHub repository is **private**, pulling `ghcr.io/syakirx/kagedmarc:latest` requires authenticating first with a GitHub Personal Access Token (`read:packages` scope):
> ```bash
> echo "$GITHUB_PAT" | docker login ghcr.io -u syakirx --password-stdin
> ```
> Alternatively, build locally straight from the repo with `docker compose up -d --build`.

1. Edit `docker-compose.yml` and set `MAIL_HOSTNAME` and `DMARC_TENANTS` for your domain(s).
2. Start the stack:
   ```bash
   docker compose up -d
   ```
3. Open **`http://localhost:9080`** and sign in with the default credentials:
   - **Username:** `admin`
   - **Password:** `kagenet`

> **Change the default password** before exposing the dashboard on any shared network — either via `DASHBOARD_USER` / `DASHBOARD_PASSWORD` environment variables or by clicking **Change password** in the web UI (12–128 characters). UI changes are saved as a PBKDF2-SHA256 hash inside `/data/auth/<tenant>.json` (persisted on your host at `./data/auth/<tenant>.json`) and take precedence over `DASHBOARD_PASSWORD`. Deleting the `.json` file resets login back to `DASHBOARD_PASSWORD`.

---

## Multiple Incoming Domains / Tenants (`docker-compose.yml` only)

You **only need to edit `docker-compose.yml`** to add multiple isolated DMARC inboxes/dashboards sharing port `25/tcp`:

```yaml
ports:
  - "25:25"
  - "127.0.0.1:9080:9080"   # kagenet dashboard
  - "127.0.0.1:9081:9081"   # avanser dashboard
  # Optional Parse DMARC UI / Prometheus /metrics:
  # - "127.0.0.1:8080:8080"
  # - "127.0.0.1:8081:8081"

environment:
  MAIL_HOSTNAME: "in.ops.kagenet.io"
  DMARC_TENANTS: "kagenet:dmarc-kagenet@ops.kagenet.io:9080:8080,avanser:dmarc-avanser@ops.kagenet.io:9081:8081"
  DASHBOARD_USER: "admin"
  DASHBOARD_PASSWORD: "kagenet"
  # Optional per-tenant login overrides (uppercase name, '-' -> '_'):
  DASHBOARD_USER_AVANSER: "avanser-admin"
  DASHBOARD_PASSWORD_AVANSER: "change-me-strong-password"
```

Format for each comma-separated entry in `DMARC_TENANTS`:

```text
<name>:<email>:<dashboard_port>[:<parse_dmarc_metrics_port>]
```

- Postfix automatically creates isolated Maildirs (`/data/mail/<name>/Maildir/`), configures `virtual_mailbox_domains` for every unique email domain, and whitelists **only** the exact addresses listed.
- Each tenant gets its own SQLite database (`/data/db/<name>.sqlite`) and auth hash (`/data/auth/<name>.json`).
- Omit `<parse_dmarc_metrics_port>` (e.g., `kagenet:dmarc-kagenet@ops.kagenet.io:9080`) to run `parse-dmarc` in headless `--fetch-once` mode with no extra HTTP port.
- After editing `docker-compose.yml`, apply with `docker compose up -d`.

> **Multiple physical incoming servers?** Run one container per server (each with its own `MAIL_HOSTNAME` and `A` record), then add secondary `MX` records (e.g., `MX 10 in1.ops.example.com.`, `MX 20 in2.ops.example.com.`). Note that each container stores its own SQLite DB locally; KageDMARC does not replicate SQLite across separate hosts.

---

## Required DNS Records

Assuming your receiver domain is `ops.kagenet.io` and your mail hostname is `in.ops.kagenet.io`:

| Type | Name | Value | Notes |
| :--- | :--- | :--- | :--- |
| `A` | `in.ops.kagenet.io` | `<your-public-IP>` | **Must be DNS-only (Grey Cloud)** if using Cloudflare. Orange Cloud does **not** proxy SMTP (`25/tcp`). |
| `MX` | `ops.kagenet.io` | `10 in.ops.kagenet.io.` | Routes inbound DMARC reports to this server. |
| `TXT` | `ops.kagenet.io` | `"v=spf1 -all"` | Hygiene: declares `ops.kagenet.io` sends zero outbound mail. |
| `TXT` | `_dmarc.<domain>` | `"v=DMARC1; p=none; rua=mailto:dmarc-kagenet@ops.kagenet.io"` | Replace `p=none` with your existing policy if already enforced. |

### External Domain Authorization (RFC 7489 §7.1)

For **any domain other than the same organizational domain** as your receiver (`ops.kagenet.io` is under `kagenet.io`, so `kodnine.com` and `avanser.*` require this), add a TXT record in the **receiver's DNS zone (`kagenet.io`)**:

| Type | Name *(relative to `kagenet.io`)* | Value |
| :--- | :--- | :--- |
| `TXT` | `kodnine.com._report._dmarc.ops` | `"v=DMARC1;"` |
| `TXT` | `avanser.com._report._dmarc.ops` | `"v=DMARC1;"` |
| `TXT` | `<otherdomain.tld>._report._dmarc.ops` | `"v=DMARC1;"` |

Verify with `dig`:

```bash
dig @1.1.1.1 +short A in.ops.kagenet.io
dig @1.1.1.1 +short MX ops.kagenet.io
dig @1.1.1.1 +short TXT ops.kagenet.io
dig @1.1.1.1 +short TXT kodnine.com._report._dmarc.ops.kagenet.io
```

---

## Firewall & Ports to Open

| Port / Protocol | Direction | Source / Destination | Action | Why |
| :--- | :--- | :--- | :--- | :--- |
| **`25/tcp` (SMTP)** | **Inbound** | `0.0.0.0/0` (Public) | **ALLOW** | Required for Google, Microsoft, Yahoo, etc. to deliver RUA reports. |
| **`9080/tcp` (and extra dashboard ports)** | **Inbound** | **VPN / LAN / Reverse Proxy only** | **ALLOW (private)** | KageDMARC dashboard (serves HTTP; put behind HTTPS reverse proxy if exposed remotely). |
| **`8080/tcp` (and extra metrics ports)** | **Inbound** | **Internal only** | **BLOCK publicly** | Parse DMARC UI & `/metrics` have **no built-in authentication**. |
| **`587/tcp`, `465/tcp`** | **Inbound** | `0.0.0.0/0` | **BLOCK / CLOSED** | Outbound submission is disabled. |
| **`53/udp+tcp`, `443/tcp`** | **Outbound** | Any | **ALLOW** | DNS resolution and package/security updates (outbound `25/tcp` can be blocked). |

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `MAIL_HOSTNAME` | `in.ops.example.com` | SMTP banner hostname (`myhostname`) and self-signed STARTTLS cert CN/SAN. |
| `DMARC_TENANTS` | `default:dmarc@ops.example.com:9080:8080` | Comma-separated `<name>:<email>:<dash_port>[:<metrics_port>]` entries. |
| `DASHBOARD_USER` | `admin` | Default HTTP Basic Auth username. |
| `DASHBOARD_PASSWORD` | `kagenet` | Default HTTP Basic Auth password (overridden once changed in UI). |
| `DASHBOARD_USER_<NAME>` | *(unset)* | Optional per-tenant username override (uppercase `<name>`, `-` → `_`). |
| `DASHBOARD_PASSWORD_<NAME>` | *(unset)* | Optional per-tenant password override. |
| `FETCH_INTERVAL` | `60` | Seconds between `parse-dmarc` Maildir fetch cycles. |
| `MAILDIR_RETENTION_DAYS` | `7` | Delete processed emails in `Maildir/cur` older than N days (SQLite history stays intact). |
| `DEADLETTER_RETENTION_DAYS` | `14` | Delete unparseable emails in `Maildir/DEADLETTER` older than N days. |
| `CLEANUP_INTERVAL_SECONDS` | `21600` | Seconds between automatic Maildir cleanup runs (default: 6 hours). |
| `MESSAGE_SIZE_LIMIT` | `26214400` | Postfix max inbound message size in bytes (default: 25 MiB). |

### Persistent Data Layout (`/data`)

| Path | Contents |
| :--- | :--- |
| `/data/mail/<tenant>/Maildir/` | Inbound Maildir (`new/`, `cur/`, `tmp/`, `DEADLETTER/`). |
| `/data/db/<tenant>.sqlite` | Parse DMARC SQLite database (read-only for KageDMARC). |
| `/data/auth/<tenant>.json` | PBKDF2-SHA256 password hash written by the UI. |
| `/data/tls/smtpd.{crt,key}` | Auto-generated 10-year self-signed STARTTLS cert (replace with your own cert to customize). |

---

## Running `app.py` Standalone (Without Docker)

If you already run Postfix + `parse-dmarc` natively on a host:

```bash
pip install reportlab pillow   # or: apt install python3-reportlab python3-pil

DMARC_DATABASE=/var/lib/parse-dmarc/kagenet.sqlite \
DASHBOARD_PORT=9080 \
DASHBOARD_USER=admin \
DASHBOARD_PASSWORD=kagenet \
DASHBOARD_AUTH_FILE=/var/lib/dmarc-kagenet-dashboard/auth.json \
python3 app.py
```

Health check endpoint: `GET /health` (requires Basic Auth; returns `{"ok": true, "reports": <count>}`).
