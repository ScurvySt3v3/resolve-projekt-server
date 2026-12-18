import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backup import backup_all_databases, backup_lock, prune_backups

CONFIG_PATH = Path("/config/settings.json")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backup-service")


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


def run_scheduled_backups():
    try:
        with backup_lock():
            backup_all_databases("daily")
            if datetime.now(timezone.utc).day == 1:
                backup_all_databases("monthly")
            settings = load_settings()
            prune_backups(settings["daily_retention"], settings["monthly_retention"])
            logger.info("Scheduled database backups completed")
    except BlockingIOError:
        logger.info("Backup skipped because another backup or restore is running")
    except Exception:
        logger.exception("Scheduled database backup failed")


def main():
    initial_settings = load_settings()
    hour, minute = (int(part) for part in initial_settings["backup_time"].split(":"))
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        run_scheduled_backups,
        CronTrigger(hour=hour, minute=minute, timezone="UTC"),
        id="database-backups",
        replace_existing=True,
    )
    scheduler.add_job(
        refresh_schedule,
        IntervalTrigger(seconds=5),
        id="refresh-settings",
        replace_existing=True,
    )
    refresh_schedule.scheduler = scheduler
    refresh_schedule.last_modified = CONFIG_PATH.stat().st_mtime_ns if CONFIG_PATH.exists() else None
    logger.info("Backup scheduler started for %02d:%02d UTC", hour, minute)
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
            trigger=CronTrigger(hour=hour, minute=minute, timezone="UTC"),
        )
        refresh_schedule.last_modified = modified
        logger.info("Backup time updated to %02d:%02d UTC", hour, minute)
    except (OSError, ValueError, KeyError, json.JSONDecodeError):
        logger.exception("Could not reload backup settings")


if __name__ == "__main__":
    main()
