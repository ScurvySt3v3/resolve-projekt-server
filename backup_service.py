import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backup import (
    backup_database,
    backup_lock,
    is_transient_backup_error,
    list_databases,
    prune_backups,
)

CONFIG_PATH = Path("/config/settings.json")
RETRIES_PATH = Path("/config/backup_retries.json")
RETRY_DELAY = timedelta(minutes=15)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backup-service")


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


def _retry_key(kind, database):
    return json.dumps([kind, database], ensure_ascii=False, separators=(",", ":"))


def load_retries():
    if not RETRIES_PATH.exists():
        return {}
    data = json.loads(RETRIES_PATH.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Die gespeicherten Backup-Wiederholungen sind ungültig.")
    return data


def save_retries(retries):
    RETRIES_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = RETRIES_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(retries, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, RETRIES_PATH)


def pending_retries():
    retries = load_retries()
    result = []
    for item in retries.values():
        result.append({
            "type": item["type"],
            "database": item["database"],
            "next_attempt": item["next_attempt"],
        })
    return sorted(result, key=lambda item: item["next_attempt"])


def schedule_retry(kind, database, now=None):
    now = now or datetime.now(timezone.utc)
    retries = load_retries()
    key = _retry_key(kind, database)
    if key not in retries:
        retries[key] = {
            "type": kind,
            "database": database,
            "next_attempt": (now + RETRY_DELAY).isoformat(timespec="seconds"),
        }
        save_retries(retries)
    return datetime.fromisoformat(retries[key]["next_attempt"])


def cancel_retry(kind, database):
    retries = load_retries()
    if retries.pop(_retry_key(kind, database), None) is not None:
        save_retries(retries)


def _run_one_backup(kind, database, now=None):
    try:
        backup_database(kind, database, sql_dump=load_settings()["sql_dump"])
    except Exception as exc:
        if is_transient_backup_error(exc):
            next_attempt = schedule_retry(kind, database, now=now)
            logger.warning(
                "%s backup for %s is temporarily blocked; retry scheduled for %s UTC: %s",
                kind,
                database,
                next_attempt.isoformat(),
                exc,
            )
        else:
            cancel_retry(kind, database)
            logger.exception("%s backup failed for %s; not retrying", kind, database)
        return False
    cancel_retry(kind, database)
    logger.info("%s backup completed for %s", kind, database)
    return True


def run_scheduled_backups(now=None):
    now = now or datetime.now(timezone.utc)
    try:
        with backup_lock():
            databases = list_databases()
            if not databases:
                logger.warning("No Resolve databases found for scheduled backup")
                return
            for database in databases:
                _run_one_backup("daily", database["name"], now=now)
                if now.astimezone(ZoneInfo("Europe/Berlin")).day == 1:
                    _run_one_backup("monthly", database["name"], now=now)
            settings = load_settings()
            prune_backups(settings["daily_retention"], settings["monthly_retention"])
            logger.info("Scheduled database backup cycle completed")
    except BlockingIOError:
        logger.info("Scheduled backup skipped because another backup or restore is running")
    except Exception:
        logger.exception("Could not run scheduled database backup cycle")


def run_due_retries(now=None):
    now = now or datetime.now(timezone.utc)
    retries = load_retries()
    due = [
        (key, item)
        for key, item in retries.items()
        if datetime.fromisoformat(item["next_attempt"]) <= now
    ]
    for key, item in due:
        try:
            with backup_lock():
                backup_database(item["type"], item["database"], sql_dump=load_settings()["sql_dump"])
        except BlockingIOError:
            item["next_attempt"] = (now + RETRY_DELAY).isoformat(timespec="seconds")
            logger.info("Retry deferred for %s because another backup or restore is running", item["database"])
        except Exception as exc:
            if is_transient_backup_error(exc):
                item["next_attempt"] = (now + RETRY_DELAY).isoformat(timespec="seconds")
                logger.warning(
                    "Retry for %s remains temporarily blocked; next attempt %s UTC: %s",
                    item["database"],
                    item["next_attempt"],
                    exc,
                )
            else:
                retries.pop(key, None)
                logger.exception("Retry backup failed for %s; not retrying", item["database"])
        else:
            retries.pop(key, None)
            logger.info("Retry backup completed for %s", item["database"])
        save_retries(retries)


def main():
    initial_settings = load_settings()
    hour, minute = (int(part) for part in initial_settings["backup_time"].split(":"))
    scheduler = BlockingScheduler(
        timezone="Europe/Berlin",
        executors={"default": {"type": "threadpool", "max_workers": 1}},
    )
    scheduler.add_job(
        run_scheduled_backups,
        CronTrigger(hour=hour, minute=minute, timezone="Europe/Berlin"),
        id="database-backups",
        replace_existing=True,
    )
    scheduler.add_job(
        run_due_retries,
        IntervalTrigger(seconds=10),
        id="backup-retries",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        refresh_schedule,
        IntervalTrigger(seconds=5),
        id="refresh-settings",
        replace_existing=True,
    )
    refresh_schedule.scheduler = scheduler
    refresh_schedule.last_modified = CONFIG_PATH.stat().st_mtime_ns if CONFIG_PATH.exists() else None
    logger.info("Backup scheduler started for %02d:%02d Europe/Berlin", hour, minute)
    scheduler.start()


def refresh_schedule():
    scheduler = refresh_schedule.scheduler
    try:
        modified = CONFIG_PATH.stat().st_mtime_ns if CONFIG_PATH.exists() else None
        if modified == refresh_schedule.last_modified or modified is None:
            return
        settings = load_settings()
        hour, minute = (int(part) for part in settings["backup_time"].split(":"))
        scheduler.reschedule_job(
            "database-backups",
            trigger=CronTrigger(hour=hour, minute=minute, timezone="Europe/Berlin"),
        )
        refresh_schedule.last_modified = modified
        logger.info("Backup time updated to %02d:%02d Europe/Berlin", hour, minute)
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        logger.exception("Could not reload backup settings")


if __name__ == "__main__":
    main()
