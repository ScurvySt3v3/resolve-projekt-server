import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for

from backup import BACKUP_ROOT, backup_all_databases, backup_lock, list_backups, list_databases, restore_backup

app = Flask(__name__)
SESSION_SECRET_PATH = Path("/config/session_secret")


def get_session_secret():
    configured = os.environ.get("SESSION_SECRET")
    if configured:
        return configured
    try:
        return SESSION_SECRET_PATH.read_text()
    except FileNotFoundError:
        SESSION_SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
        secret = secrets.token_urlsafe(48)
        descriptor = os.open(SESSION_SECRET_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w") as secret_file:
            secret_file.write(secret)
        return secret


app.secret_key = get_session_secret()
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
)

CONFIG_PATH = Path("/config/settings.json")


def load_settings():
    if not CONFIG_PATH.exists():
        return {
            "backup_time": os.environ.get("BACKUP_TIME", "02:00"),
            "daily_retention": int(os.environ.get("DAILY_RETENTION", "30")),
            "monthly_retention": int(os.environ.get("MONTHLY_RETENTION", "12")),
        }
    data = json.loads(CONFIG_PATH.read_text())
    return {
        "backup_time": data["backup_time"],
        "daily_retention": int(data["daily_retention"]),
        "monthly_retention": int(data["monthly_retention"]),
    }


def save_settings(settings):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=2))
    os.replace(temporary, CONFIG_PATH)


def require_login():
    return session.get("authenticated") is True


def verify_postgres_login(username, password):
    if username != os.environ.get("POSTGRES_USER", "postgres"):
        return False
    try:
        with psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            dbname=os.environ.get("POSTGRES_DB", "postgres"),
            user=username,
            password=password,
            connect_timeout=5,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        return True
    except psycopg.Error:
        return False


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/health")
def health():
    try:
        with psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "postgres"),
            port=int(os.environ.get("POSTGRES_PORT", "5432")),
            dbname=os.environ.get("POSTGRES_DB", "postgres"),
            user=os.environ.get("POSTGRES_USER", "postgres"),
            password=os.environ.get("POSTGRES_PASSWORD", "DaVinci"),
            connect_timeout=5,
        ) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        return jsonify({"status": "ok"})
    except psycopg.Error as exc:
        app.logger.error("Health check failed: %s", exc)
        return jsonify({"status": "degraded"}), 503


@app.route("/login", methods=["GET", "POST"])
def login():
    if require_login():
        return redirect(url_for("dashboard"))
    error = None
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        if verify_postgres_login(username, password):
            session.clear()
            session["authenticated"] = True
            return redirect(url_for("dashboard"))
        error = "Benutzername oder Passwort ist falsch."
    return render_template("login.html", error=error)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.get("/")
def dashboard():
    if not require_login():
        return redirect(url_for("login"))
    return render_template("dashboard.html")


@app.get("/api/status")
def api_status():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    try:
        databases = list_databases()
        backups = list_backups()
        settings = load_settings()
        now = datetime.now(timezone.utc)
        hour, minute = (int(part) for part in settings["backup_time"].split(":"))
        next_daily = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if next_daily <= now:
            next_daily += timedelta(days=1)
        next_monthly = now.replace(day=1, hour=hour, minute=minute, second=0, microsecond=0)
        if next_monthly <= now:
            month = 1 if now.month == 12 else now.month + 1
            year = now.year + 1 if now.month == 12 else now.year
            next_monthly = now.replace(year=year, month=month, day=1, hour=hour, minute=minute, second=0, microsecond=0)
    except (OSError, ValueError, KeyError, psycopg.Error) as exc:
        app.logger.exception("Could not load dashboard status")
        return jsonify({"error": str(exc)}), 503

    counts = {
        kind: sum(1 for item in backups if item["type"] == kind)
        for kind in ("daily", "monthly", "manual")
    }
    return jsonify({
        "databases": {
            "count": len(databases),
            "size": sum(database["size"] for database in databases),
            "items": databases,
        },
        "backups": {
            "size": sum(item["size"] for item in backups),
            "count": len(backups),
            "counts": counts,
            "items": backups,
        },
        "settings": settings,
        "schedule": {
            "next_daily": next_daily,
            "next_monthly": next_monthly.isoformat(),
        },
    })


@app.post("/api/settings")
def api_settings():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    try:
        hour, minute = (int(part) for part in str(data["backup_time"]).split(":"))
        daily_retention = int(data["daily_retention"])
        monthly_retention = int(data["monthly_retention"])
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        if not (1 <= daily_retention <= 365 and 1 <= monthly_retention <= 120):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "Ungültige Einstellungen"}), 400

    settings = {
        "backup_time": f"{hour:02d}:{minute:02d}",
        "daily_retention": daily_retention,
        "monthly_retention": monthly_retention,
    }
    try:
        save_settings(settings)
    except (OSError, ValueError) as exc:
        app.logger.exception("Could not save backup settings")
        return jsonify({"error": str(exc)}), 500
    return jsonify(settings)


@app.post("/api/backups")
def api_create_backup():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    try:
        with backup_lock():
            created = backup_all_databases("manual")
        return jsonify({"ok": True, "count": len(created), "names": [path.name for path in created]})
    except BlockingIOError:
        return jsonify({"error": "Ein Backup läuft bereits."}), 409
    except Exception as exc:
        app.logger.exception("Manual database backup failed")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/backups/<path:filename>")
def api_download_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    if "/" in filename or "\\" in filename:
        return jsonify({"error": "Ungültiger Dateiname"}), 400
    for kind in ("daily", "monthly", "manual"):
        path = BACKUP_ROOT / kind / filename
        if path.is_file() and path.suffix in (".resolve", ".sql"):
            return send_file(path, as_attachment=True, download_name=path.name)
    return jsonify({"error": "Backup nicht gefunden"}), 404


@app.post("/api/backups/<path:filename>/restore")
def api_restore_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    database_name = data.get("database_name")
    if not isinstance(database_name, str):
        return jsonify({"error": "Der Name der neuen Bibliothek ist erforderlich."}), 400
    try:
        with backup_lock():
            database = restore_backup(filename, database_name)
        return jsonify({"ok": True, "database": database})
    except BlockingIOError:
        return jsonify({"error": "Ein Backup läuft bereits."}), 409
    except psycopg.errors.DuplicateDatabase:
        return jsonify({"error": f"Die Bibliothek „{database_name}“ existiert bereits."}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Database restore failed")
        return jsonify({"error": str(exc)}), 500
