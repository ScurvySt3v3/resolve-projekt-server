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
            result = backup.backup_database("daily", "Resolve Project", sql_dump=True)

        self.assertTrue(result.is_file())
        self.assertRegex(
            result.name,
            r"^daily-Resolve_Project-\d{8}-\d{6}\.resolve$",
        )
        self.assertEqual(result.parent.name, "taeglich")
        self.assertEqual(result.parent.parent.name, "~5265736f6c76652050726f6a656374")
        self.assertTrue(result.with_suffix(".sql").is_file())
        self.assertEqual(backup.verify_checksum(result), "verified")
        self.assertEqual(backup.verify_checksum(result.with_suffix(".sql")), "verified")
        listed = backup.list_backups()[0]
        self.assertEqual(listed["database"], "Resolve Project")
        self.assertEqual(backup.find_backup_file(result.name), result)
        self.assertTrue(listed["checksum_available"])
        self.assertEqual(
            listed["size"],
            sum(path.stat().st_size for path in (
                result,
                result.with_suffix(".sql"),
                backup._checksum_path(result),
                backup._checksum_path(result.with_suffix(".sql")),
            )),
        )

    def test_backup_names_are_readable_safe_and_never_overwrite_existing_files(self):
        invocation = 0

        def create_output(command, **_kwargs):
            nonlocal invocation
            invocation += 1
            output = Path(
                command[command.index("-f") + 1]
                if "-f" in command
                else command[command.index("--file") + 1]
            )
            output.write_text(f"dump-{invocation}")
            return type("Result", (), {"returncode": 0, "stderr": ""})()

        with patch("backup._backup_timestamp", return_value="20261219-150805"), patch(
            "backup.subprocess.run", side_effect=create_output
        ):
            first = backup.backup_database("manual", "synology/test")
            second = backup.backup_database("manual", "synology/test")

        self.assertEqual(first.name, "manual-synology_test-20261219-150805.resolve")
        self.assertEqual(second.name, "manual-synology_test-20261219-150805-000001.resolve")
        self.assertEqual(first.read_text(), "dump-1")
        self.assertEqual(second.read_text(), "dump-2")
        self.assertEqual(invocation, 2)
        self.assertEqual(backup.verify_checksum(first), "verified")
        self.assertFalse(list(first.parent.glob("*.sql*")))
        self.assertEqual(backup._backup_info(first), ("manual", "synology/test"))
        self.assertEqual(backup._backup_info(second), ("manual", "synology/test"))
        self.assertEqual(backup.find_backup_file(first.name), first)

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

    def test_manual_backup_deletion_removes_only_selected_set_and_checksums(self):
        selected = backup.BACKUP_ROOT / "db" / "manuell" / "manual-6462-20200101-000000.resolve"
        other = backup.BACKUP_ROOT / "db" / "manuell" / "manual-6462-20200102-000000.resolve"
        automatic = backup.BACKUP_ROOT / "db" / "taeglich" / "daily-6462-20200101-000000.resolve"
        for path in (selected, other, automatic):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"dump")
            path.with_suffix(".sql").write_bytes(b"sql")
            backup._write_checksum(path)
            backup._write_checksum(path.with_suffix(".sql"))

        backup.delete_manual_backup(selected.name)

        for path in (selected, selected.with_suffix(".sql")):
            self.assertFalse(path.exists())
            self.assertFalse(backup._checksum_path(path).exists())
        self.assertTrue(other.exists())
        self.assertTrue(other.with_suffix(".sql").exists())
        self.assertTrue(automatic.exists())

    def test_daily_and_monthly_cleanup_removes_checksum_files_only_for_automatic_backups(self):
        daily = backup.BACKUP_ROOT / "db" / "taeglich" / "daily-6462-20200101-000000.resolve"
        newer_daily = backup.BACKUP_ROOT / "db" / "taeglich" / "daily-6462-20200102-000000.resolve"
        monthly = backup.BACKUP_ROOT / "db" / "monatlich" / "monthly-6462-20200101-000000.resolve"
        newer_monthly = backup.BACKUP_ROOT / "db" / "monatlich" / "monthly-6462-20200201-000000.resolve"
        manual = backup.BACKUP_ROOT / "db" / "manuell" / "manual-6462-20200101-000000.resolve"
        for path in (daily, newer_daily, monthly, newer_monthly, manual):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"dump")
            backup._write_checksum(path)
        os.utime(daily, (1, 1))
        os.utime(newer_daily, (2, 2))
        os.utime(monthly, (1, 1))
        os.utime(newer_monthly, (2, 2))
        os.utime(manual, (1, 1))

        backup.prune_backups(daily_limit=1, monthly_limit=1)

        self.assertFalse(daily.exists())
        self.assertFalse(backup._checksum_path(daily).exists())
        self.assertFalse(monthly.exists())
        self.assertFalse(backup._checksum_path(monthly).exists())
        self.assertTrue(manual.exists())
        self.assertTrue(backup._checksum_path(manual).exists())

    def test_existing_flat_layout_remains_readable(self):
        old_file = backup.BACKUP_ROOT / "daily" / "daily-20200101-010203.resolve"
        old_file.parent.mkdir(parents=True)
        old_file.write_text("old custom backup")
        old_file.with_suffix(".sql").write_text("old sql backup")

        item = backup.list_backups()[0]

        self.assertEqual(item["database"], "postgres")
        self.assertEqual(item["type"], "daily")
        self.assertEqual(item["size"], len("old custom backup") + len("old sql backup"))
        self.assertFalse(item["checksum_available"])
        self.assertEqual(backup.find_backup_file(old_file.name), old_file)

    def test_checksum_mismatch_is_rejected_and_missing_checksum_is_unverified(self):
        path = backup.BACKUP_ROOT / "db" / "manuell" / "manual-6462-20200101-000000.resolve"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"backup")
        self.assertEqual(backup.verify_checksum(path), "unverified")
        backup._write_checksum(path)
        path.write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "Prüfsumme"):
            backup.verify_checksum(path)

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
