FROM postgres:18

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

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

CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "4", "--timeout", "120", "app:app"]
