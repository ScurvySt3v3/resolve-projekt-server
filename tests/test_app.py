import json
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

import app as web_app


class UploadRequestTests(unittest.TestCase):
    def test_upload_size_limit_returns_json_and_persists_error_status(self):
        original_limit = web_app.app.config["MAX_CONTENT_LENGTH"]
        original_status_path = web_app.RESTORE_STATUS_PATH
        with tempfile.TemporaryDirectory() as tempdir:
            web_app.app.config["MAX_CONTENT_LENGTH"] = 128
            web_app.RESTORE_STATUS_PATH = Path(tempdir) / "restore_status.json"
            client = web_app.app.test_client()
            with client.session_transaction() as session:
                session["authenticated"] = True
            try:
                response = client.post(
                    "/api/restore-upload",
                    data={
                        "database_name": "OversizedUpload",
                        "backup_file": (BytesIO(b"x" * 256), "large.resolve.backup"),
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(response.status_code, 413)
                self.assertIn("überschreitet", response.get_json()["error"])
                status = json.loads(web_app.RESTORE_STATUS_PATH.read_text(encoding="utf-8"))
                self.assertEqual(status["state"], "error")
            finally:
                web_app.app.config["MAX_CONTENT_LENGTH"] = original_limit
                web_app.RESTORE_STATUS_PATH = original_status_path


if __name__ == "__main__":
    unittest.main()
