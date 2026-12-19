FROM postgres:18-trixie

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
        python3-apscheduler \
        python3-flask \
        python3-gunicorn \
        python3-psycopg \
        util-linux \
    && rm -f /usr/local/bin/gosu /usr/bin/gosu /bin/gosu \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY app.py backup.py ./
COPY backup_service.py ./
COPY templates ./templates
COPY static ./static
COPY tests ./tests
COPY docker-entrypoint-web.sh ./docker-entrypoint-web.sh

RUN chmod +x ./docker-entrypoint-web.sh \
    && mkdir -p /backups /config \
    && chown -R postgres:postgres /app /backups /config

ENTRYPOINT ["/app/docker-entrypoint-web.sh"]

EXPOSE 8080

CMD ["python3", "-m", "gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--timeout", "120", "app:app"]
