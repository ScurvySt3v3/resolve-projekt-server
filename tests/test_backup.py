import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.backup_root = backup.BACKUP_ROOT
        backup.BACKUP_ROOT = Path(self.tempdir.name)
        backup.ensure_backup_dirs()

    def tearDown(self):
        backup.BACKUP_ROOT = self.backup_root
        self.tempdir.cleanup()

    def test_backup_names_preserve_database_and_type(self):
        with patch("backup.subprocess.run") as run:
            def create_output(command, **_kwargs):
                if "-f" in command:
                    output = Path(command[command.index("-f") + 1])
                else:
                    output = Path(command[command.index("--file") + 1])
                output.write_text("dump")
                return type("Result", (), {"returncode": 0, "stderr": ""})()

            run.side_effect = create_output
            result = backup.backup_database("daily", "Resolve Project")

        self.assertTrue(result.is_file())
        self.assertEqual(result.parent.name, "taeglich")
        self.assertEqual(result.parent.parent.name, "~5265736f6c76652050726f6a656374")
        self.assertTrue(result.with_suffix(".sql").is_file())
        self.assertEqual(backup.list_backups()[0]["database"], "Resolve Project")

    def test_retention_is_per_database_and_never_removes_manual(self):
        older = backup.BACKUP_ROOT / "db" / "taeglich" / "daily-6462-20200101-000000.resolve"
        newer = backup.BACKUP_ROOT / "db" / "taeglich" / "daily-6462-20200102-000000.resolve"
        other_db = backup.BACKUP_ROOT / "dc" / "taeglich" / "daily-6463-20200101-000000.resolve"
        manual = backup.BACKUP_ROOT / "db" / "manuell" / "manual-6462-20200101-000000.resolve"
        for path in (older, newer, other_db, manual):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("dump")
        os.utime(older, (1, 1))
        os.utime(newer, (2, 2))
        os.utime(other_db, (1, 1))
        os.utime(manual, (1, 1))
        older.with_suffix(".sql").write_text("sql")
        manual.with_suffix(".sql").write_text("sql")

        removed = backup.prune_backups(daily_limit=1, monthly_limit=12)

        self.assertEqual(removed, [older.name])
        self.assertFalse(older.exists())
        self.assertFalse(older.with_suffix(".sql").exists())
        self.assertTrue(newer.exists())
        self.assertTrue(other_db.exists())
        self.assertTrue(manual.exists())
        self.assertTrue(manual.with_suffix(".sql").exists())

    def test_existing_flat_layout_remains_readable(self):
        old_file = backup.BACKUP_ROOT / "daily" / "daily-20200101-010203.resolve"
        old_file.parent.mkdir(parents=True)
        old_file.write_text("old custom backup")
        old_file.with_suffix(".sql").write_text("old sql backup")

        item = backup.list_backups()[0]

        self.assertEqual(item["database"], "postgres")
        self.assertEqual(item["type"], "daily")
        self.assertEqual(item["size"], len("old custom backup") + len("old sql backup"))
        self.assertEqual(backup.find_backup_file(old_file.name), old_file)

    def test_backup_batch_uses_current_database_list_each_time(self):
        with patch("backup.list_databases", side_effect=[
            [{"name": "ResolveA"}, {"name": "ResolveB"}],
            [{"name": "ResolveA"}, {"name": "ResolveB"}, {"name": "ResolveC"}],
        ]), patch("backup.backup_database") as create:
            backup.backup_all_databases("daily")
            backup.backup_all_databases("daily")

        self.assertEqual(
            [call.args[1] for call in create.call_args_list],
            ["ResolveA", "ResolveB", "ResolveA", "ResolveB", "ResolveC"],
        )


if __name__ == "__main__":
    unittest.main()
