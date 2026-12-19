import unittest
from datetime import datetime, timezone
from unittest.mock import patch
from apscheduler.triggers.cron import CronTrigger
import backup
import backup_service


class BerlinTimeTests(unittest.TestCase):
    def test_schedule_tracks_summer_and_winter(self):
        trigger = CronTrigger(hour=23, minute=0, timezone='Europe/Berlin')
        for month, utc_hour in ((1, 22), (7, 21)):
            now = datetime(2026, month, 5, tzinfo=timezone.utc)
            result = trigger.get_next_fire_time(None, now)
            self.assertEqual((result.hour, result.minute), (23, 0))
            self.assertEqual(result.astimezone(timezone.utc).hour, utc_hour)

    def test_monthly_backup_uses_berlin_date(self):
        now = datetime(2026, 1, 31, 23, 30, tzinfo=timezone.utc)
        with patch.object(backup_service, 'backup_lock'), patch.object(backup_service, 'list_databases', return_value=[{'name': 'db'}]), patch.object(backup_service, '_run_one_backup') as run, patch.object(backup_service, 'load_settings', return_value={'daily_retention': 1, 'monthly_retention': 1}), patch.object(backup_service, 'prune_backups'):
            backup_service.run_scheduled_backups(now)
        self.assertEqual([call.args[0] for call in run.call_args_list], ['daily', 'monthly'])

    def test_filename_uses_berlin_timezone(self):
        with patch.object(backup, 'datetime', wraps=backup.datetime) as clock:
            backup._backup_timestamp()
        self.assertEqual(str(clock.now.call_args.args[0]), 'Europe/Berlin')
