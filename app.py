import json
import os
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from apscheduler.triggers.cron import CronTrigger
from pathlib import Path

import psycopg
from flask import Flask, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from backup import (
    BACKUP_ROOT,
    backup_all_databases,
    backup_lock,
    delete_database,
    delete_manual_backup,
    find_backup_file,
    list_backups,
    list_databases,
    restore_backup,
    restore_uploaded_backup,
)

app = Flask(__name__)
SESSION_SECRET_PATH = Path("/config/session_secret")
RESTORE_STATUS_PATH = Path("/config/restore_status.json")
MAX_UPLOAD_BYTES = 10 * 1024 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES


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
BACKUP_RETRIES_PATH = Path("/config/backup_retries.json")


def load_settings():
    if not CONFIG_PATH.exists():
        return {
            "sql_dump": False,
            "backup_time": os.environ.get("BACKUP_TIME", "02:00"),
            "daily_retention": int(os.environ.get("DAILY_RETENTION", "30")),
            "monthly_retention": int(os.environ.get("MONTHLY_RETENTION", "12")),
        }
    data = json.loads(CONFIG_PATH.read_text())
    return {
        "sql_dump": data.get("sql_dump") is True,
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


def set_restore_status(state, message, database=None):
    status = {
        "state": state,
        "message": message,
        "database": database,
        "updated": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
    }
    RESTORE_STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = RESTORE_STATUS_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(status), encoding="utf-8")
    os.replace(temporary, RESTORE_STATUS_PATH)
    return status


def get_restore_status():
    if not RESTORE_STATUS_PATH.exists():
        return {"state": "idle", "message": "", "database": None, "updated": None}
    status = json.loads(RESTORE_STATUS_PATH.read_text(encoding="utf-8"))
    if not isinstance(status, dict) or status.get("state") not in {
        "idle", "uploading", "restoring", "complete", "error"
    }:
        raise ValueError("Der gespeicherte Wiederherstellungsstatus ist ungültig.")
    return status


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
        restore_status = get_restore_status()
        retry_data = json.loads(BACKUP_RETRIES_PATH.read_text(encoding="utf-8")) if BACKUP_RETRIES_PATH.exists() else {}
        retries = [
            {
                "database": item["database"],
                "type": item["type"],
                "next_attempt": item["next_attempt"],
            }
            for item in retry_data.values()
        ]
        retries.sort(key=lambda item: item["next_attempt"])
        now = datetime.now(timezone.utc)
        hour, minute = (int(part) for part in settings["backup_time"].split(":"))
        daily_trigger = CronTrigger(hour=hour, minute=minute, timezone="Europe/Berlin")
        monthly_trigger = CronTrigger(day=1, hour=hour, minute=minute, timezone="Europe/Berlin")
        next_daily = daily_trigger.get_next_fire_time(None, now)
        next_monthly = monthly_trigger.get_next_fire_time(None, now)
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
        "restore_status": restore_status,
        "schedule": {
            "next_daily": next_daily.isoformat(),
            "next_monthly": next_monthly.isoformat(),
            "retries": retries,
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
        "sql_dump": data.get("sql_dump") is True,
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
            created = backup_all_databases("manual", sql_dump=load_settings()["sql_dump"])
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
    try:
        path = find_backup_file(filename)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 404
    download_name = f"{path.name}.backup" if path.suffix == ".resolve" else path.name
    return send_file(path, as_attachment=True, download_name=download_name)


@app.post("/api/backups/<path:filename>/delete")
def api_delete_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    if data.get("confirm") is not True:
        return jsonify({"error": "Löschen wurde nicht bestätigt."}), 400
    try:
        with backup_lock():
            deleted = delete_manual_backup(filename)
        return jsonify({"ok": True, "name": deleted})
    except BlockingIOError:
        return jsonify({"error": "Ein Backup oder Restore läuft gerade."}), 409
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        app.logger.exception("Manual backup deletion failed")
        return jsonify({"error": str(exc)}), 500


@app.post("/api/databases/<path:database_name>/delete")
def api_delete_database(database_name):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    if data.get("confirmation") != database_name:
        return jsonify({"error": "Die Bestätigung stimmt nicht exakt mit dem Bibliotheksnamen überein."}), 400
    try:
        with backup_lock():
            deleted = delete_database(database_name)
        return jsonify({"ok": True, "database": deleted})
    except BlockingIOError:
        return jsonify({"error": "Ein Backup oder Restore läuft gerade."}), 409
    except FileNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except (RuntimeError, psycopg.errors.ObjectInUse) as exc:
        return jsonify({"error": str(exc)}), 409
    except Exception as exc:
        app.logger.exception("Database deletion failed")
        return jsonify({"error": str(exc)}), 500


@app.post("/api/restore-status")
def api_begin_restore_upload():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    try:
        return jsonify(set_restore_status("uploading", "Upload läuft"))
    except OSError as exc:
        app.logger.exception("Could not save restore status")
        return jsonify({"error": str(exc)}), 500


@app.get("/api/restore-status")
def api_restore_status():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    try:
        return jsonify(get_restore_status())
    except (OSError, ValueError) as exc:
        app.logger.exception("Could not load restore status")
        return jsonify({"error": str(exc)}), 503


@app.errorhandler(413)
def request_too_large(_error):
    if require_login():
        try:
            set_restore_status(
                "error",
                f"Fehler: Die Upload-Datei überschreitet das Limit von {MAX_UPLOAD_BYTES // 1024**3} GiB.",
            )
        except OSError:
            app.logger.exception("Could not save upload error status")
    return jsonify({
        "error": f"Die Upload-Datei überschreitet das Limit von {MAX_UPLOAD_BYTES // 1024**3} GiB."
    }), 413


@app.post("/api/restore-upload")
def api_restore_upload():
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    uploaded_path = None
    database_name = ""
    try:
        set_restore_status("uploading", "Upload läuft")
        database_name = request.form.get("database_name", "")
        uploaded = request.files.get("backup_file")
        if uploaded is None or not uploaded.filename or not uploaded.filename.endswith(".resolve.backup"):
            raise ValueError("Bitte eine .resolve.backup-Datei auswählen.")
        database_directory = BACKUP_ROOT / "imports"
        database_directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            prefix="upload-", suffix=".resolve.backup", dir=database_directory, delete=False
        ) as temporary:
            uploaded_path = Path(temporary.name)
            uploaded.save(temporary)
        if uploaded_path.stat().st_size == 0:
            raise ValueError("Die Resolve-Backup-Datei ist leer.")
        set_restore_status("restoring", "Wiederherstellung läuft", database_name)
        with backup_lock():
            database = restore_uploaded_backup(uploaded_path, database_name)
        status = set_restore_status("complete", f"Fertig: {database}", database)
        return jsonify({"ok": True, "database": database, "restore_status": status})
    except BlockingIOError:
        message = "Fehler: Ein Backup oder Restore läuft bereits."
        set_restore_status("error", message, database_name or None)
        return jsonify({"error": message}), 409
    except RequestEntityTooLarge:
        message = (
            f"Fehler: Die Upload-Datei überschreitet das Limit von "
            f"{MAX_UPLOAD_BYTES // 1024**3} GiB."
        )
        set_restore_status("error", message, database_name or None)
        return jsonify({"error": message}), 413
    except psycopg.errors.DuplicateDatabase:
        message = f"Fehler: Die Bibliothek „{database_name}“ existiert bereits."
        set_restore_status("error", message, database_name or None)
        return jsonify({"error": message}), 409
    except ValueError as exc:
        message = f"Fehler: {exc}"
        set_restore_status("error", message, database_name or None)
        return jsonify({"error": message}), 400
    except Exception as exc:
        app.logger.exception("Uploaded database restore failed")
        message = f"Fehler: {exc}"
        set_restore_status("error", message, database_name or None)
        return jsonify({"error": message}), 500
    finally:
        if uploaded_path is not None:
            uploaded_path.unlink(missing_ok=True)


@app.post("/api/backups/<path:filename>/restore")
def api_restore_backup(filename):
    if not require_login():
        return jsonify({"error": "unauthorized"}), 401
    data = request.get_json(silent=True) or {}
    database_name = data.get("database_name")
    if not isinstance(database_name, str):
        return jsonify({"error": "Der Name der neuen Bibliothek ist erforderlich."}), 400
    try:
        set_restore_status("restoring", "Wiederherstellung läuft", database_name)
        with backup_lock():
            database = restore_backup(filename, database_name)
        status = set_restore_status("complete", f"Fertig: {database}", database)
        return jsonify({"ok": True, "database": database, "restore_status": status})
    except BlockingIOError:
        message = "Fehler: Ein Backup läuft bereits."
        set_restore_status("error", message, database_name)
        return jsonify({"error": message}), 409
    except psycopg.errors.DuplicateDatabase:
        message = f"Fehler: Die Bibliothek „{database_name}“ existiert bereits."
        set_restore_status("error", message, database_name)
        return jsonify({"error": message}), 409
    except ValueError as exc:
        message = f"Fehler: {exc}"
        set_restore_status("error", message, database_name)
        return jsonify({"error": message}), 400
    except Exception as exc:
        app.logger.exception("Database restore failed")
        message = f"Fehler: {exc}"
        set_restore_status("error", message, database_name)
        return jsonify({"error": message}), 500
