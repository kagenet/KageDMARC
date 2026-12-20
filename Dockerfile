FROM debian:12-slim

LABEL org.opencontainers.image.source="https://github.com/syakirx/KageDMARC"
LABEL org.opencontainers.image.description="KageDMARC self-contained DMARC RUA receiver, native ingestion engine, and executive dashboard"

RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      postfix \
      python3 \
      python3-reportlab \
      python3-pil \
      openssl \
      ca-certificates && \
    rm -rf /var/lib/apt/lists/*

RUN useradd --system --no-create-home --shell /usr/sbin/nologin --home-dir /data kagedmarc && \
    mkdir -p /app /data/mail /data/db /data/auth /data/tls && \
    chown -R kagedmarc:kagedmarc /data/mail /data/db /data/auth

WORKDIR /app
COPY app.py kagedmarc_ingest.py report_pdf.py index.html report-view.css report-view.js logo.png wallpaper.png Manrope-Variable.woff2 ./
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod 0755 /usr/local/bin/docker-entrypoint.sh

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    KAGEDMARC_HOSTNAME=in.dmarc.example.com \
    KAGEDMARC_TENANTS=org1:dmarc-org1@dmarc.example.com:9080 \
    KAGEDMARC_USER=admin \
    KAGEDMARC_PASSWORD=kagenet \
    KAGEDMARC_BRAND=KageDMARC \
    KAGEDMARC_TLS_ENABLED=false \
    KAGEDMARC_TLS_CERT=/data/tls/dashboard.crt \
    KAGEDMARC_TLS_KEY=/data/tls/dashboard.key \
    KAGEDMARC_FETCH_INTERVAL=60 \
    KAGEDMARC_RETENTION_DAYS=7 \
    KAGEDMARC_DEADLETTER_DAYS=14 \
    KAGEDMARC_CLEANUP_INTERVAL=21600 \
    KAGEDMARC_MESSAGE_SIZE_LIMIT=26214400

EXPOSE 25 9080
VOLUME ["/data"]
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python3 -c "import os, socket; raw = os.environ.get('KAGEDMARC_TENANTS') or os.environ.get('DMARC_TENANTS', 'org1:dmarc-org1@dmarc.example.com:9080'); p = int(raw.split(',')[0].strip().split(':')[2]); socket.create_connection(('127.0.0.1', 25), 2).close(); socket.create_connection(('127.0.0.1', p), 2).close()"

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
