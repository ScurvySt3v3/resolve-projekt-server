import fcntl
import os
import re
import subprocess
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg import sql

BACKUP_ROOT = Path(os.environ.get("BACKUP_ROOT", "/backups"))
LOCK_PATH = Path(os.environ.get("BACKUP_LOCK_PATH", "/config/backup.lock"))
BACKUP_NAME = re.compile(r"^(daily|monthly|manual)-([0-9a-f]+)-(\d{8}-\d{6}(?:-\d{6})?)\.resolve$")
LEGACY_NAME = re.compile(r"^(daily|monthly|manual)-(\d{8}-\d{6})\.resolve$")


@contextmanager
def backup_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_PATH.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def ensure_backup_dirs():
    for kind in ("daily", "monthly", "manual"):
        (BACKUP_ROOT / kind).mkdir(parents=True, exist_ok=True)


def pg_env(database=None):
    env = os.environ.copy()
    env["PGHOST"] = os.environ.get("POSTGRES_HOST", "postgres")
    env["PGPORT"] = os.environ.get("POSTGRES_PORT", "5432")
    env["PGUSER"] = os.environ.get("POSTGRES_USER", "postgres")
    env["PGPASSWORD"] = os.environ.get("POSTGRES_PASSWORD", "DaVinci")
    env["PGDATABASE"] = database or os.environ.get("POSTGRES_DB", "postgres")
    return env


def list_databases():
    with psycopg.connect(**{
        "host": os.environ.get("POSTGRES_HOST", "postgres"),
        "port": int(os.environ.get("POSTGRES_PORT", "5432")),
        "dbname": os.environ.get("POSTGRES_DB", "postgres"),
        "user": os.environ.get("POSTGRES_USER", "postgres"),
        "password": os.environ.get("POSTGRES_PASSWORD", "DaVinci"),
        "connect_timeout": 5,
    }) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT datname, pg_database_size(datname)
                FROM pg_database
                WHERE datallowconn AND NOT datistemplate AND datname <> 'postgres'
                ORDER BY datname
                """
            )
            return [{"name": name, "size": size} for name, size in cursor.fetchall()]


def backup_database(kind, database):
    if kind not in ("daily", "monthly", "manual"):
        raise ValueError("Invalid backup type")
    if not database or "\x00" in database:
        raise ValueError("Invalid database name")

    ensure_backup_dirs()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    filename = f"{kind}-{database.encode('utf-8').hex()}-{timestamp}"
    directory = BACKUP_ROOT / kind
    resolve_file = directory / f"{filename}.resolve"
    sql_file = directory / f"{filename}.sql"
    temp_resolve = directory / f".{filename}.resolve.tmp"
    temp_sql = directory / f".{filename}.sql.tmp"
    env = pg_env(database)
    try:
        custom = subprocess.run(
            ["pg_dump", "-Fc", "-Z", "6", "-f", str(temp_resolve)],
            env=env,
            capture_output=True,
            text=True,
        )
        if custom.returncode:
            raise RuntimeError(custom.stderr.strip() or f"Custom dump failed for {database}")

        plain = subprocess.run(
            ["pg_dump", "--format=plain", "--no-owner", "--file", str(temp_sql)],
            env=env,
            capture_output=True,
            text=True,
        )
        if plain.returncode:
            raise RuntimeError(plain.stderr.strip() or f"SQL dump failed for {database}")

        os.replace(temp_resolve, resolve_file)
        os.replace(temp_sql, sql_file)
        return resolve_file
    except Exception:
        temp_resolve.unlink(missing_ok=True)
        temp_sql.unlink(missing_ok=True)
        resolve_file.unlink(missing_ok=True)
        sql_file.unlink(missing_ok=True)
        raise


def backup_all_databases(kind):
    databases = list_databases()
    if not databases:
        raise RuntimeError("Es wurden keine Resolve-Datenbanken gefunden.")
    created = []
    failures = []
    for database in databases:
        try:
            created.append(backup_database(kind, database["name"]))
        except Exception as exc:
            failures.append(f"{database['name']}: {exc}")
    if failures:
        raise RuntimeError("Backups nicht vollständig: " + "; ".join(failures))
    return created


def _backup_database_name(path):
    match = BACKUP_NAME.match(path.name)
    if match:
        try:
            return bytes.fromhex(match.group(2)).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return None
    if LEGACY_NAME.match(path.name):
        return "postgres"
    return None


def list_backups():
    ensure_backup_dirs()
    result = []
    for kind in ("daily", "monthly", "manual"):
        for path in (BACKUP_ROOT / kind).glob("*.resolve"):
            database = _backup_database_name(path)
            if database is None:
                continue
            sql_path = path.with_suffix(".sql")
            stat = path.stat()
            result.append({
                "name": path.name,
                "type": kind,
                "database": database,
                "size": stat.st_size + (sql_path.stat().st_size if sql_path.exists() else 0),
                "created": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
                "sql_name": sql_path.name if sql_path.exists() else None,
            })
    return sorted(result, key=lambda item: item["created"], reverse=True)


def prune_backups(daily_limit, monthly_limit):
    ensure_backup_dirs()
    removed = []
    for kind, limit in (("daily", daily_limit), ("monthly", monthly_limit)):
        grouped = defaultdict(list)
        for path in (BACKUP_ROOT / kind).glob("*.resolve"):
            database = _backup_database_name(path)
            if database is not None:
                grouped[database].append(path)
        for paths in grouped.values():
            paths.sort(key=lambda path: path.stat().st_mtime)
            for path in paths[:-limit] if len(paths) > limit else []:
                path.unlink()
                path.with_suffix(".sql").unlink(missing_ok=True)
                removed.append(path.name)
    return removed


def restore_backup(filename, target_database):
    if "/" in filename or "\\" in filename:
        raise ValueError("Invalid filename")
    if not isinstance(target_database, str) or not target_database.strip() or "\x00" in target_database:
        raise ValueError("Ungültiger Name der neuen Bibliothek.")
    if len(target_database.encode("utf-8")) > 63:
        raise ValueError("Der Datenbankname darf höchstens 63 UTF-8-Bytes lang sein.")
    ensure_backup_dirs()
    candidates = [
        path
        for kind in ("daily", "monthly", "manual")
        for path in (BACKUP_ROOT / kind).glob("*")
        if path.name == filename and path.suffix in (".resolve", ".sql")
    ]
    if len(candidates) != 1:
        raise ValueError("Backup not found")
    path = candidates[0]
    database = _backup_database_name(path if path.suffix == ".resolve" else path.with_suffix(".resolve"))
    if database is None:
        raise ValueError("Database name could not be determined")

    admin_env = pg_env(os.environ.get("POSTGRES_DB", "postgres"))
    with psycopg.connect(**{
        "host": admin_env["PGHOST"],
        "port": int(admin_env["PGPORT"]),
        "dbname": admin_env["PGDATABASE"],
        "user": admin_env["PGUSER"],
        "password": admin_env["PGPASSWORD"],
        "connect_timeout": 5,
    }) as connection:
        connection.autocommit = True
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(target_database),
                    sql.Identifier(admin_env["PGUSER"]),
                )
            )

    env = pg_env(target_database)
    if path.suffix == ".resolve":
        command = ["pg_restore", "--no-owner", f"--dbname={target_database}", str(path)]
    else:
        command = [
            "psql",
            "--set",
            "ON_ERROR_STOP=1",
            f"--dbname={target_database}",
            "--file",
            str(path),
        ]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode:
        restore_error = result.stderr.strip() or f"Restore failed for {target_database}"
        try:
            with psycopg.connect(**{
                "host": admin_env["PGHOST"],
                "port": int(admin_env["PGPORT"]),
                "dbname": admin_env["PGDATABASE"],
                "user": admin_env["PGUSER"],
                "password": admin_env["PGPASSWORD"],
                "connect_timeout": 5,
            }) as connection:
                connection.autocommit = True
                with connection.cursor() as cursor:
                    cursor.execute(
                        sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(target_database))
                    )
        except psycopg.Error as cleanup_error:
            raise RuntimeError(
                f"{restore_error}; die unvollständige Bibliothek konnte nicht entfernt werden: {cleanup_error}"
            ) from cleanup_error
        raise RuntimeError(restore_error)
    return target_database
