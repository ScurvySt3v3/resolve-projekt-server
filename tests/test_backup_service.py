import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import backup_service


class BackupRetryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.retries_path = backup_service.RETRIES_PATH
        backup_service.RETRIES_PATH = Path(self.tempdir.name) / "backup_retries.json"

    def tearDown(self):
        backup_service.RETRIES_PATH = self.retries_path
        self.tempdir.cleanup()

    def test_transient_database_lock_is_retried_after_fifteen_minutes(self):
        now = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
        error = RuntimeError("pg_dump: error: could not obtain lock on relation")

        with patch("backup_service.backup_database", side_effect=error):
            self.assertFalse(backup_service._run_one_backup("daily", "ResolveLibrary", now))

        [retry] = backup_service.pending_retries()
        self.assertEqual(retry["database"], "ResolveLibrary")
        self.assertEqual(
            datetime.fromisoformat(retry["next_attempt"]),
            now + timedelta(minutes=15),
        )

    def test_existing_retry_does_not_create_parallel_attempt_or_reset_deadline(self):
        now = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
        first = backup_service.schedule_retry("daily", "ResolveLibrary", now)
        second = backup_service.schedule_retry(
            "daily", "ResolveLibrary", now + timedelta(minutes=5)
        )

        self.assertEqual(first, second)
        self.assertEqual(len(backup_service.pending_retries()), 1)

    def test_due_retry_uses_simulated_time_and_clears_after_success(self):
        now = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
        backup_service.schedule_retry("daily", "ResolveLibrary", now - timedelta(minutes=15))

        with patch("backup_service.backup_lock", return_value=nullcontext()), patch(
            "backup_service.backup_database"
        ) as backup_database:
            backup_service.run_due_retries(now=now)

        backup_database.assert_called_once_with("daily", "ResolveLibrary", sql_dump=False)
        self.assertEqual(backup_service.pending_retries(), [])

    def test_still_locked_retry_is_deferred_again_without_busy_loop(self):
        now = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
        backup_service.schedule_retry("daily", "ResolveLibrary", now - timedelta(minutes=15))

        with patch("backup_service.backup_lock", side_effect=BlockingIOError):
            backup_service.run_due_retries(now=now)

        [retry] = backup_service.pending_retries()
        self.assertEqual(
            datetime.fromisoformat(retry["next_attempt"]),
            now + timedelta(minutes=15),
        )

    def test_permanent_failure_is_not_retried(self):
        now = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
        backup_service.schedule_retry("daily", "ResolveLibrary", now - timedelta(minutes=15))

        with patch("backup_service.backup_lock", return_value=nullcontext()), patch(
            "backup_service.backup_database",
            side_effect=RuntimeError("permission denied"),
        ):
            backup_service.run_due_retries(now=now)

        self.assertEqual(backup_service.pending_retries(), [])

    def test_scheduled_cycle_continues_after_one_library_is_temporarily_locked(self):
        now = datetime(2026, 12, 19, 13, 0, tzinfo=timezone.utc)
        with patch("backup_service.backup_lock", return_value=nullcontext()), patch(
            "backup_service.list_databases",
            return_value=[{"name": "LockedLibrary"}, {"name": "AvailableLibrary"}],
        ), patch(
            "backup_service.backup_database",
            side_effect=[
                RuntimeError("could not obtain lock on relation"),
                None,
            ],
        ) as backup_database, patch("backup_service.prune_backups"):
            backup_service.run_scheduled_backups(now=now)

        self.assertEqual(
            [call.args for call in backup_database.call_args_list],
            [("daily", "LockedLibrary"), ("daily", "AvailableLibrary")],
        )
        [retry] = backup_service.pending_retries()
        self.assertEqual(retry["database"], "LockedLibrary")


if __name__ == "__main__":
    unittest.main()
