import fcntl
import json
import os
import secrets
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for

from backup import BACKUP_ROOT, create_backup, list_backups, prune_backups, restore_backup

app = Flask(__name__)
app.secret_key = os.environ.get("SESSION_SECRET", "change-this-session-secret")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "false").lower() == "true",
)

CONFIG_PATH = Path("/config/settings.json")
SCHEDULER_LOCK = "/tmp/resolve-backup-scheduler.lock"


def pg_connect():
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "postgres"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        dbname=os.environ.get("POSTGRES_DB", "postgres"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "DaVinci"),
        connect_timeout=5,
    )


def default_settings():
    return {
        "backup_time": os.environ.get("BACKUP_TIME", "02:00"),
        "daily_retention": int(os.environ.get("DAILY_RETENTION", "30")),
        "monthly_retention": int(os.environ.get("MONTHLY_RETENTION", "12")),
    }


def load_settings():
    try:
        if CONFIG_PATH.exists():
            settings = json.loads(CONFIG_PATH.read_text())
            return {
                "backup_time": settings.get("backup_time", "02:00"),
                "daily_retention": int(settings.get("daily_retention", 30)),
                "monthly_retention": int(settings.get("monthly_retention", 12)),
            }
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        pass
    return default_settings()


def save_settings(settings):
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(settings, indent=2))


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
                cursor.fetchone()
        return True
    except psycopg.Error:
        return False


def scheduled_backup_job(kind):
    try:
        with open(SCHEDULER_LOCK, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            path = create_backup(kind)
            settings = load_settings()
            prune_backups(settings["daily_retention"], settings["monthly_retention"])
            app.logger.info("Created %s backup %s", kind, path.name)
    except BlockingIOError:
        app.logger.debug("Scheduler lock held by another worker")
    except Exception as exc:
        app.logger.exception("Scheduled %s backup failed: %s", kind, exc)


def configure_scheduler():
    scheduler = BackgroundScheduler(timezone="UTC")
    settings = load_settings()
    try:
        hour, minute = (int(part) for part in settings["backup_time"].split(":"))
    except (TypeError, ValueError):
        hour, minute = 2, 0
    scheduler.add_job(
        scheduled_backup_job,
        CronTrigger(hour=hour, minute=minute),
        args=["daily"],
        id="daily-backup",
        replace_existing=True,
    )
    scheduler.add_job(
        scheduled_backup_job,
        CronTrigger(hour=hour, minute=minute, day=1),
        args=["monthly"],
        id="monthly-backup",
        replace_existing=True,
    )
    scheduler.start()
    return scheduler


scheduler = configure_scheduler()


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/health")
def health():
    try:
        with pg_connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
        return jsonify({"status": "ok"})
    except psycopg.Error as exc:
        return jsonify({"status": "degraded", "error": str(exc)}), 503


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
            session["username"] = username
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
    db_size = 0
    server_version = ""
    db_ok = False
    try:
        with pg_connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SHOW server_version")
                server_version = cursor.fetchone()[0]
                cursor.execute("SELECT pg_database_size(current_database())")
                db_size = cursor.fetchone()[0]
        db_ok = True
    except psycopg.Error:
        pass

    backups = list_backups()
    backup_size = sum(item["size_with_sql"] for item in backups)
    settings = load_settings()
    counts = {kind: sum(1 for item in backups if item["type"] == kind) for kind in ("daily", "monthly", "manual")}

    now = datetime.now()
    try:
        hour, minute = (int(part) for part in settings["backup_time"].split(":"))
    except (TypeError, ValueError):
        hour, minute = 2, 0
    next_daily = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if next_daily <= now:
        next_daily += timedelta(days=1)
    next_monthly = now.replace(day=1, hour=hour, minute=minute, second=0, microsecond=0)
    if next_monthly <= now:
        if now.month == 12:
            next_monthly = now.replace(year=now.year + 1, month=1, day=1)
        else:
            next_monthly = now.replace(month=now.month + 1, day=1)

    next_auto = sorted([
        item for item in backups
        if item["type"] in ("daily", "monthly")
        and (datetime.fromisoformat(item["created"]) if isinstance(item["created"], str) else item["created"])
    ], key=lambda item: item["created"])
    next_delete = None
    daily = [item for item in backups if item["type"] == "daily"]
    monthly = [item for item in backups if item["type"] == "monthly"]
    candidates = []
    if len(daily) > settings["daily_retention"]:
        candidates += sorted(daily, key=lambda item: item["created"])[:len(daily) - settings["daily_retention"]]
    if len(monthly) > settings["monthly_retention"]:
        candidates += sorted(monthly, key=lambda item: item["created"])[:len(monthly) - settings["monthly_retention"]]
    if candidates:
        next_delete = min(item["created"] for item in candidates)

    return jsonify({
        "database": {
            "ok": db_ok,
            "size": db_size,
            "version": server_version,
        },
        "backups": {
            "size": backup_size,
            "count": len(backups),
            "counts": counts,
            "items": backups,
        },
        "settings": settings,
        "schedule": {
            "next_daily": next_daily.isoformat(timespec="seconds"),
            "next_monthly": next_monthly.isoformat(timespec="seconds"),
            "next_delete": next_delete,
        },
    })


@app.post("/api/settings")
def api_settings():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    backup_time = str(data.get("backup_time", "02:00"))
    try:
        hour, minute = (int(part) for part in backup_time.split(":"))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
        daily_retention = max(1, min(365, int(data.get("daily_retention", 30))))
        monthly_retention = max(1, min(120, int(data.get("monthly_retention", 12))))
    except (TypeError, ValueError):
        return jsonify({"error": "Ungültige Einstellungen"}), 400

    settings = {
        "backup_time": f"{hour:02d}:{minute:02d}",
        "daily_retention": daily_retention,
        "monthly_retention": monthly_retention,
    }
    save_settings(settings)
    for job in scheduler.get_jobs():
        scheduler.remove_job(job.id)
    scheduler.add_job(scheduled_backup_job, CronTrigger(hour=hour, minute=minute), args=["daily"], id="daily-backup", replace_existing=True)
    scheduler.add_job(scheduled_backup_job, CronTrigger(hour=hour, minute=minute, day=1), args=["monthly"], id="monthly-backup", replace_existing=True)
    return jsonify(settings)


@app.post("/api/backups")
def api_create_backup():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    try:
        path = create_backup("manual")
        return jsonify({"ok": True, "name": path.name})
    except Exception as exc:
        app.logger.exception("Manual backup failed")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/backups/<path:filename>")
def api_download_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    for path in BACKUP_ROOT.glob("*/*"):
        if path.name in (filename, filename.replace(".resolve", ".sql")):
            if path.suffix in (".resolve", ".sql"):
                return send_file(path, as_attachment=True, download_name=path.name)
    return jsonify({"error": "Backup nicht gefunden"}), 404


@app.post("/api/backups/<path:filename>/restore")
def api_restore_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    try:
        restore_backup(filename)
        return jsonify({"ok": True})
    except Exception as exc:
        app.logger.exception("Restore failed")
        return jsonify({"error": str(exc)}), 500


@app.delete("/api/backups/<path:filename>")
def api_delete_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    if "/" in filename or "\\" in filename:
        return jsonify({"error": "Ungültiger Dateiname"}), 400
    deleted = []
    for path in BACKUP_ROOT.glob("*/*"):
        if path.name in (filename, filename.replace(".resolve", ".sql")):
            path.unlink(missing_ok=True)
            deleted.append(path.name)
    if not deleted:
        return jsonify({"error": "Backup nicht gefunden"}), 404
    return jsonify({"ok": True, "deleted": deleted})
