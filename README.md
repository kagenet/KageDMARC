# KageDMARC

A lightweight, read-only DMARC intelligence dashboard with HTTP Basic Auth and in-app password management.

> **Important Dependency:** KageDMARC is **fully dependent on [`dmarcguardhq/parse-dmarc`](https://github.com/dmarcguardhq/parse-dmarc)**. It does **not** receive, fetch, or parse DMARC reports itself — it reads directly (in read-only mode) from an existing **Parse DMARC** SQLite database (`reports` and `records` tables).

## Features

- Read-only SQLite access (`mode=ro`, `PRAGMA query_only=ON`) — never modifies your Parse DMARC database.
- Domain and date-range filtering (`7`, `14`, `30` days, or all time).
- Breakdown of sending source IPs, SPF/DKIM alignment results, dispositions, reporting providers, daily trends, and recent reports.
- Built-in CSV export for sending sources.
- HTTP Basic Authentication with PBKDF2-SHA256 hashed password updates stored in `auth.json`.
- Zero external Python dependencies (Python standard library only).

## Default Credentials

| Field | Default |
| :--- | :--- |
| **Username** | `admin` |
| **Password** | `kagenet` |

> **Change the default password** before exposing the dashboard on any shared network — either by setting `DASHBOARD_USER` / `DASHBOARD_PASSWORD` environment variables or by clicking **Change password** in the web UI (requires 12–128 characters). Once updated via the UI, the hashed password is saved to `DASHBOARD_AUTH_FILE` (`auth.json`) and takes precedence over `DASHBOARD_PASSWORD`.

## Docker Deployment

Multi-arch images (`linux/amd64`, `linux/arm64`) are published to GitHub Container Registry:

```text
ghcr.io/syakirx/kagedmarc:latest
```

### Docker Compose

1. Ensure [`parse-dmarc`](https://github.com/dmarcguardhq/parse-dmarc) is already running and writing to a SQLite database (e.g., `/var/lib/parse-dmarc/kagenet.sqlite`).
2. Create a persistent `./auth` directory writable by the container user if you plan to change the password from the UI.
3. Run:

```bash
docker compose up -d
```

Open `http://localhost:9080` and sign in with `admin` / `kagenet`.

### Docker Run

```bash
docker run -d --name kagedmarc \
  --restart unless-stopped \
  --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -p 9080:9080 \
  -e DMARC_DATABASE=/data/db.sqlite \
  -e DASHBOARD_USER=admin \
  -e DASHBOARD_PASSWORD=kagenet \
  -e DASHBOARD_AUTH_FILE=/auth/auth.json \
  -v /var/lib/parse-dmarc/kagenet.sqlite:/data/db.sqlite:ro \
  -v $(pwd)/auth:/auth \
  ghcr.io/syakirx/kagedmarc:latest
```

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DMARC_DATABASE` | `/var/lib/parse-dmarc/kagenet.sqlite` (`/data/db.sqlite` in Docker) | Path to the existing **Parse DMARC** SQLite database (opened read-only). |
| `DASHBOARD_HOST` | `0.0.0.0` | Listen address. |
| `DASHBOARD_PORT` | `9080` | Listen port. |
| `DASHBOARD_USER` | `admin` | HTTP Basic Auth username. |
| `DASHBOARD_PASSWORD` | `kagenet` | HTTP Basic Auth password (used when `DASHBOARD_AUTH_FILE` does not exist). |
| `DASHBOARD_AUTH_FILE` | `/var/lib/dmarc-kagenet-dashboard/auth.json` (`/auth/auth.json` in Docker) | Path to the PBKDF2-SHA256 password hash file written by the UI. |

## Running Directly with Python

Requires Python 3.10+ (standard library only):

```bash
DMARC_DATABASE=/var/lib/parse-dmarc/kagenet.sqlite \
DASHBOARD_PORT=9080 \
DASHBOARD_USER=admin \
DASHBOARD_PASSWORD=kagenet \
DASHBOARD_AUTH_FILE=./auth.json \
python3 app.py
```

## Notes

- KageDMARC serves HTTP only — place it behind a reverse proxy (HTTPS) or access it over a VPN / SSH tunnel for secure login and password changes.
- Health endpoint: `GET /health` (requires Basic Auth; returns `{"ok": true, "reports": <count>}`).
