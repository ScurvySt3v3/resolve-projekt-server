#!/usr/bin/env python3
import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import psycopg

sys.path.insert(0, "/app")
import backup

BASE_URL = "http://127.0.0.1:8080"
FIXTURE = Path("/tmp/test_github.resolve.backup")
PASSWORD = os.environ["POSTGRES_PASSWORD"]
BACKUP_ROOT = Path("/backups")


class Client:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def request(self, path, data=None, headers=None, method=None):
        request = urllib.request.Request(
            BASE_URL + path,
            data=data,
            headers=headers or {},
            method=method or ("POST" if data is not None else "GET"),
        )
        try:
            response = self.opener.open(request, timeout=60)
        except urllib.error.HTTPError as error:
            response = error
        body = response.read()
        content_type = response.headers.get("Content-Type", "")
        payload = json.loads(body) if "application/json" in content_type else body
        return response.status, response.headers, payload

    def json(self, path, payload=None):
        data = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        return self.request(path, data, headers)

    def upload(self, path, database, filename, content):
        boundary = "----ResolveIntegrationBoundary"
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"database_name\"\r\n\r\n{database}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"backup_file\"; "
            f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        return self.request(
            path,
            body,
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )


def connect(database="postgres"):
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        port=int(os.environ["POSTGRES_PORT"]),
        dbname=database,
        user=os.environ["POSTGRES_USER"],
        password=PASSWORD,
        connect_timeout=5,
    )


def query(database, statement):
    with connect(database) as connection:
        with connection.cursor() as cursor:
            cursor.execute(statement)
            return cursor.fetchone()[0]


def assert_database_absent(database):
    found = query(
        "postgres",
        "SELECT count(*) FROM pg_database WHERE datname = "
        + "'" + database.replace("'", "''") + "'",
    )
    assert found == 0, f"unexpected database remains: {database}"


def manual_files(database):
    return [
        path
        for path in BACKUP_ROOT.rglob("*.resolve")
        if backup._backup_info(path) == ("manual", database)
    ]


def multipart_database_name(filename):
    return urllib.parse.quote(filename, safe="")


def run():
    assert FIXTURE.is_file() and FIXTURE.read_bytes()[:5] == b"PGDMP"
    client = Client()
    status, _, _ = client.request(
        "/login",
        urllib.parse.urlencode(
            {"username": os.environ["POSTGRES_USER"], "password": PASSWORD}
        ).encode(),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert status == 200

    status, _, initial_status = client.json("/api/restore-status", {})
    assert status == 200 and initial_status["state"] == "uploading"
    status, _, uploaded = client.upload(
        "/api/restore-upload",
        "ResolveFixture",
        "test_github.resolve.backup",
        FIXTURE.read_bytes(),
    )
    assert status == 200 and uploaded["database"] == "ResolveFixture", uploaded
    status, _, dashboard = client.json("/api/status")
    assert status == 200
    assert dashboard["restore_status"]["message"] == "Fertig: ResolveFixture"
    project_and_timeline = query(
        "ResolveFixture",
        'SELECT (SELECT count(*) FROM public."SM_Project") > 0 '
        'AND (SELECT count(*) FROM public."Sm2Timeline") > 0',
    )
    assert project_and_timeline is True, "fixture restore lost Resolve project or timeline records"

    status, _, invalid_upload = client.upload(
        "/api/restore-upload",
        "RejectedUpload",
        "not-a-resolve.resolve.backup",
        b"not a PostgreSQL archive",
    )
    assert status == 400, invalid_upload
    assert_database_absent("RejectedUpload")
    status, _, dashboard = client.json("/api/status")
    assert dashboard["restore_status"]["state"] == "error"

    with connect() as connection:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute('CREATE DATABASE "ProtectedExisting"')
    with connect("ProtectedExisting") as connection:
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE keep_me(value text)")
            cursor.execute("INSERT INTO keep_me VALUES ('protected')")

    status, _, manual_result = client.json("/api/backups", {})
    assert status == 200 and manual_result["count"] >= 2, manual_result
    status, _, second_manual_result = client.json("/api/backups", {})
    assert status == 200 and second_manual_result["count"] >= 2, second_manual_result
    status, _, dashboard = client.json("/api/status")
    manual_items = [
        item for item in dashboard["backups"]["items"]
        if item["type"] == "manual" and item["database"] == "ResolveFixture"
    ]
    assert len(manual_items) == 2
    selected = manual_items[0]
    assert selected["name"].startswith("manual-ResolveFixture-")
    selected_path = next(BACKUP_ROOT.rglob(selected["name"]))
    sql_path = selected_path.with_suffix(".sql")
    checksum_path = selected_path.with_name(selected_path.name + ".sha256")
    sql_checksum_path = sql_path.with_name(sql_path.name + ".sha256")
    assert all(path.is_file() for path in (selected_path, sql_path, checksum_path, sql_checksum_path))

    status, headers, downloaded = client.request(
        f"/api/backups/{multipart_database_name(selected['name'])}"
    )
    assert status == 200 and downloaded[:5] == b"PGDMP"
    assert selected["name"] + ".backup" in headers.get("Content-Disposition", "")

    status, _, restored = client.json(
        f"/api/backups/{multipart_database_name(selected['name'])}/restore",
        {"database_name": "RestoreCopy"},
    )
    assert status == 200 and restored["database"] == "RestoreCopy", restored
    assert query(
        "RestoreCopy",
        'SELECT (SELECT count(*) FROM public."SM_Project") > 0 '
        'AND (SELECT count(*) FROM public."Sm2Timeline") > 0',
    ) is True
    status, _, dashboard = client.json("/api/status")
    assert dashboard["restore_status"]["message"] == "Fertig: RestoreCopy"

    status, _, duplicate_restore = client.json(
        f"/api/backups/{multipart_database_name(selected['name'])}/restore",
        {"database_name": "ProtectedExisting"},
    )
    assert status == 409, duplicate_restore
    assert query("ProtectedExisting", "SELECT value FROM keep_me") == "protected"
    assert query("postgres", "SELECT count(*) FROM pg_database WHERE datname='RestoreCopy'") == 1

    matching_manual = manual_files("ResolveFixture")
    second_path = next(path for path in matching_manual if path != selected_path)
    second_checksum = second_path.with_name(second_path.name + ".sha256")
    second_checksum.write_text("0" * 64 + "  " + second_path.name + "\n", encoding="ascii")
    status, _, bad_checksum = client.json(
        f"/api/backups/{multipart_database_name(second_path.name)}/restore",
        {"database_name": "ChecksumReject"},
    )
    assert status == 400 and "Prüfsumme" in bad_checksum["error"], bad_checksum
    assert_database_absent("ChecksumReject")

    status, _, wrong_backup_delete = client.json(
        f"/api/backups/{multipart_database_name(selected['name'])}/delete",
        {"confirm": False},
    )
    assert status == 400 and selected_path.is_file()
    status, _, deleted_backup = client.json(
        f"/api/backups/{multipart_database_name(selected['name'])}/delete",
        {"confirm": True},
    )
    assert status == 200, deleted_backup
    assert not any(path.exists() for path in (
        selected_path, sql_path, checksum_path, sql_checksum_path
    ))
    assert second_path.is_file()

    database_folder = BACKUP_ROOT / "ResolveFixture"
    daily_dir = database_folder / "taeglich"
    monthly_dir = database_folder / "monatlich"
    daily_dir.mkdir(parents=True, exist_ok=True)
    monthly_dir.mkdir(parents=True, exist_ok=True)
    encoded_database = "ResolveFixture".encode().hex()
    for kind, directory, dates in (
        ("daily", daily_dir, ("20200101-000000", "20200102-000000")),
        ("monthly", monthly_dir, ("20200101-000000", "20200201-000000")),
    ):
        for index, date in enumerate(dates, start=1):
            old_file = directory / f"{kind}-{encoded_database}-{date}.resolve"
            old_file.write_bytes(b"old test dump")
            old_file.with_suffix(".sql").write_text("old test SQL")
            old_file.with_name(old_file.name + ".sha256").write_text("old\n")
            old_sql = old_file.with_suffix(".sql")
            old_sql.with_name(old_sql.name + ".sha256").write_text("old\n")
            os.utime(old_file, (index, index))
    from backup_service import run_scheduled_backups

    run_scheduled_backups()
    assert len(list(daily_dir.glob("*.resolve"))) == 1
    assert len(list(monthly_dir.glob("*.resolve"))) == 1
    current_daily = next(daily_dir.glob("*.resolve"))
    assert current_daily.with_name(current_daily.name + ".sha256").is_file()
    assert current_daily.with_suffix(".sql").with_name(
        current_daily.with_suffix(".sql").name + ".sha256"
    ).is_file()
    for database in ("RestoreCopy", "ProtectedExisting"):
        assert list((BACKUP_ROOT / database / "taeglich").glob("*.resolve")), (
            f"automatic backup skipped newly discovered library: {database}"
        )
    assert second_path.is_file(), "automatic retention removed a manual backup"
    status, _, dashboard = client.json("/api/status")
    daily_item = next(
        item for item in dashboard["backups"]["items"]
        if item["type"] == "daily" and item["database"] == "ResolveFixture"
    )
    daily_file = next(BACKUP_ROOT.rglob(daily_item["name"]))
    status, _, automatic_delete = client.json(
        f"/api/backups/{multipart_database_name(daily_item['name'])}/delete",
        {"confirm": True},
    )
    assert status == 400 and daily_file.is_file(), automatic_delete
    retry_status_path = Path("/config/backup_retries.json")
    retry_status_path.write_text(
        json.dumps({
            '["daily","LockedLibrary"]': {
                "type": "daily",
                "database": "LockedLibrary",
                "next_attempt": "2026-12-19T13:15:00+00:00",
            }
        }),
        encoding="utf-8",
    )
    status, _, dashboard = client.json("/api/status")
    assert status == 200 and dashboard["schedule"]["retries"][0]["database"] == "LockedLibrary"
    retry_status_path.unlink()

    status, _, system_delete = client.json(
        "/api/databases/postgres/delete", {"confirmation": "postgres"}
    )
    assert status == 400, system_delete
    with connect("ProtectedExisting"):
        status, _, active_delete = client.json(
            "/api/databases/ProtectedExisting/delete",
            {"confirmation": "ProtectedExisting"},
        )
    assert status == 409, active_delete

    status, _, wrong_db_delete = client.json(
        "/api/databases/ProtectedExisting/delete",
        {"confirmation": "WrongName"},
    )
    assert status == 400
    protected_backups = manual_files("ProtectedExisting")
    assert protected_backups, "expected a manual backup for the library being deleted"
    status, _, deleted_database = client.json(
        "/api/databases/ProtectedExisting/delete",
        {"confirmation": "ProtectedExisting"},
    )
    assert status == 200, deleted_database
    assert_database_absent("ProtectedExisting")
    assert query("postgres", "SELECT count(*) FROM pg_database WHERE datname='ResolveFixture'") == 1
    assert query("postgres", "SELECT count(*) FROM pg_database WHERE datname='RestoreCopy'") == 1
    assert second_path.is_file(), "deleting a library removed its backups"
    assert all(path.is_file() for path in protected_backups)

    print("Upload, restore, checksum, retention, and deletion checks passed")


if __name__ == "__main__":
    run()
