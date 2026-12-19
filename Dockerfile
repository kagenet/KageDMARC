FROM python:3.12-alpine

LABEL org.opencontainers.image.source="https://github.com/syakirx/KageDMARC"
LABEL org.opencontainers.image.description="Read-only DMARC Intelligence Dashboard powered by Parse DMARC SQLite database"

RUN adduser -D -H -s /sbin/nologin appuser

WORKDIR /app
COPY --chown=appuser:appuser app.py index.html Manrope-Variable.woff2 logo.png wallpaper.png ./

RUN mkdir -p /data /auth && chown -R appuser:appuser /data /auth

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DMARC_DATABASE=/data/db.sqlite \
    DASHBOARD_HOST=0.0.0.0 \
    DASHBOARD_PORT=9080 \
    DASHBOARD_USER=admin \
    DASHBOARD_PASSWORD=kagenet \
    DASHBOARD_AUTH_FILE=/auth/auth.json

USER appuser
EXPOSE 9080
STOPSIGNAL SIGTERM

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python3 -c "import os, socket; s = socket.create_connection(('127.0.0.1', int(os.environ.get('DASHBOARD_PORT', '9080'))), 2); s.close()"

CMD ["python3", "app.py"]
