import tempfile
import unittest
from pathlib import Path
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
        self.backup_path.write_bytes(b"backup")

    def tearDown(self):
        backup.BACKUP_ROOT = self.backup_root
        self.tempdir.cleanup()

    def test_restore_creates_requested_database_without_dropping_existing_ones(self):
        with patch("backup.psycopg.connect") as connect, patch("backup.subprocess.run") as run:
            run.return_value.returncode = 0
            result = backup.restore_backup(self.filename, "Resolve New")

        self.assertEqual(result, "Resolve New")
        self.assertEqual(run.call_count, 1)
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
                backup.restore_backup(self.filename, "é" * 32)
        connect.assert_not_called()


if __name__ == "__main__":
    unittest.main()
