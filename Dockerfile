FROM debian:12-slim

ARG TARGETARCH
ARG PARSE_DMARC_VERSION=v1.7.3

LABEL org.opencontainers.image.source="https://github.com/syakirx/KageDMARC"
LABEL org.opencontainers.image.description="All-in-one DMARC RUA receiver, Parse DMARC engine, and KageDMARC dashboard"

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      postfix \
      python3 \
      python3-reportlab \
      python3-pil \
      openssl \
      ca-certificates \
      curl && \
    rm -rf /var/lib/apt/lists/*

# Install checksum-verified parse-dmarc binary for the target architecture
RUN set -eux; \
    case "${TARGETARCH:-amd64}" in \
      amd64|arm64) ARCH="${TARGETARCH:-amd64}" ;; \
      *) echo "Unsupported architecture: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    TMPDIR="$(mktemp -d)"; \
    cd "$TMPDIR"; \
    curl -fsSLO "https://github.com/dmarcguardhq/parse-dmarc/releases/download/${PARSE_DMARC_VERSION}/parse-dmarc_linux_${ARCH}.tar.gz"; \
    curl -fsSLO "https://github.com/dmarcguardhq/parse-dmarc/releases/download/${PARSE_DMARC_VERSION}/checksums.txt"; \
    grep "parse-dmarc_linux_${ARCH}.tar.gz" checksums.txt | sha256sum -c -; \
    tar -xzf "parse-dmarc_linux_${ARCH}.tar.gz"; \
    install -m 0755 -o root -g root parse-dmarc /usr/local/bin/parse-dmarc; \
    rm -rf "$TMPDIR"

RUN useradd --system --no-create-home --shell /usr/sbin/nologin --home-dir /data dmarcbot && \
    mkdir -p /app /data/mail /data/db /data/auth /data/tls && \
    chown -R dmarcbot:dmarcbot /data/mail /data/db /data/auth

WORKDIR /app
COPY app.py report_pdf.py index.html report-view.css report-view.js logo.png wallpaper.png Manrope-Variable.woff2 ./
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MAIL_HOSTNAME=in.ops.example.com \
    DMARC_TENANTS=default:dmarc@ops.example.com:9080:8080 \
    DASHBOARD_USER=admin \
    DASHBOARD_PASSWORD=kagenet \
    FETCH_INTERVAL=60 \
    MAILDIR_RETENTION_DAYS=7 \
    DEADLETTER_RETENTION_DAYS=14 \
    CLEANUP_INTERVAL_SECONDS=21600 \
    MESSAGE_SIZE_LIMIT=26214400

EXPOSE 25 9080 8080
VOLUME ["/data"]
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python3 -c "import os, socket; t = os.environ.get('DMARC_TENANTS', 'default:dmarc@ops.example.com:9080:8080').split(',')[0].strip().split(':'); p = int(t[2]); socket.create_connection(('127.0.0.1', 25), 2).close(); socket.create_connection(('127.0.0.1', p), 2).close()"

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
