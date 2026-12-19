import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import backup


class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.backup_root = backup.BACKUP_ROOT
        backup.BACKUP_ROOT = Path(self.tempdir.name)
        backup.ensure_backup_dirs()
        self.filename = "manual-5265736f6c766554657374-20261218-000000.resolve"
        self.backup_path = backup.BACKUP_ROOT / "ResolveTest" / "manuell" / self.filename
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_path.write_bytes(b"PGDMP test custom archive")

    def tearDown(self):
        backup.BACKUP_ROOT = self.backup_root
        self.tempdir.cleanup()

    def test_restore_creates_requested_database_without_dropping_existing_ones(self):
        with patch("backup.psycopg.connect") as connect, patch(
            "backup.subprocess.run",
            side_effect=[SimpleNamespace(returncode=0, stderr=""), SimpleNamespace(returncode=0, stderr="")],
        ) as run:
            result = backup.restore_backup(self.filename, "Resolve New")

        self.assertEqual(result, "Resolve New")
        self.assertEqual(run.call_count, 2)
        command = run.call_args.args[0]
        self.assertEqual(command[0], "pg_restore")
        self.assertIn("--dbname=Resolve New", command)
        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        create_statement = cursor.execute.call_args.args[0]
        self.assertIn("Resolve New", repr(create_statement))
        self.assertNotIn("DROP DATABASE", repr(create_statement))

    def test_restore_rejects_names_longer_than_postgres_identifier_limit(self):
        with patch("backup.psycopg.connect") as connect:
            with self.assertRaisesRegex(ValueError, "63"):
                backup.restore_backup(self.filename, "a" * 64)
        connect.assert_not_called()

    def test_restore_rejects_connection_strings_as_database_names(self):
        with patch("backup.psycopg.connect") as connect:
            with self.assertRaisesRegex(ValueError, "Verbindungsangabe"):
                backup.restore_backup(self.filename, "postgresql://localhost/db")
        connect.assert_not_called()

    def test_restore_rejects_bad_checksum_before_creating_database(self):
        backup._write_checksum(self.backup_path)
        self.backup_path.write_bytes(b"PGDMP modified custom archive")
        with patch("backup.psycopg.connect") as connect:
            with self.assertRaisesRegex(ValueError, "Prüfsumme"):
                backup.restore_backup(self.filename, "ResolveNew")
        connect.assert_not_called()

    def test_restore_failure_drops_only_the_new_database_without_force(self):
        with patch("backup.psycopg.connect") as connect, patch(
            "backup.subprocess.run",
            side_effect=[
                SimpleNamespace(returncode=0, stderr=""),
                SimpleNamespace(returncode=1, stderr="restore failed"),
            ],
        ):
            with self.assertRaisesRegex(RuntimeError, "restore failed"):
                backup.restore_backup(self.filename, "ResolveNew")

        cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        drop_statement = cursor.execute.call_args.args[0]
        self.assertIn("DROP DATABASE", repr(drop_statement))
        self.assertNotIn("FORCE", repr(drop_statement))


if __name__ == "__main__":
    unittest.main()
