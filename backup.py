import fcntl
import hashlib
import hmac
import os
import re
import subprocess
import uuid
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import psycopg
from psycopg import sql

BACKUP_ROOT = Path(os.environ.get("BACKUP_ROOT", "/backups"))
LOCK_PATH = Path(os.environ.get("BACKUP_LOCK_PATH", "/config/backup.lock"))
KIND_DIRS = {"daily": "taeglich", "monthly": "monatlich", "manual": "manuell"}
SAFE_DATABASE_FOLDER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
DATABASE_CONNECTION_STRING = re.compile(
    r"^(?:postgres(?:ql)?://|(?:dbname|host|port|user|password|service|options)\s*=)",
    re.IGNORECASE,
)
SYSTEM_DATABASES = frozenset({"postgres", "template0", "template1"})
BACKUP_NAME = re.compile(r"^(daily|monthly|manual)-(.+)-(\d{8}-\d{6}(?:-\d{1,6})?)\.resolve$")
LEGACY_NAME = re.compile(r"^(daily|monthly|manual)-(\d{8}-\d{6})\.resolve$")
SAFE_FILENAME_DATABASE = re.compile(r"[^A-Za-z0-9_.-]+")
TRANSIENT_BACKUP_ERRORS = (
    "database is being accessed by other users",
    "could not obtain lock",
    "lock not available",
    "canceling statement due to lock timeout",
    "canceling statement due to statement timeout",
)


@contextmanager
def backup_lock():
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOCK_PATH.open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _database_directory(database):
    folder = database if SAFE_DATABASE_FOLDER.fullmatch(database) and database not in (".", "..") else f"~{database.encode('utf-8').hex()}"
    return BACKUP_ROOT / folder


def ensure_backup_dirs():
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)


def ensure_database_dirs(database):
    ensure_backup_dirs()
    for folder in KIND_DIRS.values():
        (_database_directory(database) / folder).mkdir(parents=True, exist_ok=True)


def _database_filename(database):
    return SAFE_FILENAME_DATABASE.sub("_", database).strip("._-") or "database"


def _backup_timestamp():
    return datetime.now(ZoneInfo("Europe/Berlin")).strftime("%Y%m%d-%H%M%S")


def pg_env(database=None):
    env = os.environ.copy()
    env["PGHOST"] = os.environ.get("POSTGRES_HOST", "postgres")
    env["PGPORT"] = os.environ.get("POSTGRES_PORT", "5432")
    env["PGUSER"] = os.environ.get("POSTGRES_USER", "postgres")
    env["PGPASSWORD"] = os.environ.get("POSTGRES_PASSWORD", "DaVinci")
    env["PGDATABASE"] = database or os.environ.get("POSTGRES_DB", "postgres")
    return env


def validate_database_name(database):
    if (
        not isinstance(database, str)
        or not database
        or not database.strip()
        or "\x00" in database
        or len(database.encode("utf-8")) > 63
        or not database.isprintable()
        or DATABASE_CONNECTION_STRING.match(database.lstrip())
    ):
        raise ValueError(
            "Bitte einen PostgreSQL-Datenbanknamen mit maximal 63 UTF-8-Bytes und keine "
            "Verbindungsangabe eingeben."
        )
    return database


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
                WHERE datallowconn
                  AND NOT datistemplate
                  AND datname <> 'postgres'
                  AND datname <> %s
                ORDER BY datname
                """,
                (os.environ.get("POSTGRES_DB", "postgres"),),
            )
            databases = [{"name": name, "size": size} for name, size in cursor.fetchall()]
    for database in databases:
        ensure_database_dirs(database["name"])
    return databases


def backup_database(kind, database, *, sql_dump=False):
    if kind not in KIND_DIRS:
        raise ValueError("Invalid backup type")
    if not database or "\x00" in database:
        raise ValueError("Invalid database name")

    ensure_database_dirs(database)
    timestamp = _backup_timestamp()
    filename = f"{kind}-{_database_filename(database)}-{timestamp}"
    directory = _database_directory(database) / KIND_DIRS[kind]
    temp_tag = f"{os.getpid()}-{uuid.uuid4().hex}"
    temp_resolve = directory / f".{filename}-{temp_tag}.resolve.tmp"
    temp_sql = directory / f".{filename}-{temp_tag}.sql.tmp"
    env = pg_env(database)
    created_files = []
    created_checksums = []
    try:
        custom = subprocess.run(
            ["pg_dump", "-Fc", "-Z", "6", "-f", str(temp_resolve)],
            env=env,
            capture_output=True,
            text=True,
        )
        if custom.returncode:
            raise RuntimeError(custom.stderr.strip() or f"Custom dump failed for {database}")

        if sql_dump:
            plain = subprocess.run(
                ["pg_dump", "--format=plain", "--no-owner", "--file", str(temp_sql)],
                env=env,
                capture_output=True,
                text=True,
            )
            if plain.returncode:
                raise RuntimeError(plain.stderr.strip() or f"SQL dump failed for {database}")

        for suffix in range(1_000_000):
            unique_name = filename if suffix == 0 else f"{filename}-{suffix:06d}"
            resolve_file = directory / f"{unique_name}.resolve"
            sql_file = directory / f"{unique_name}.sql"
            if any(
                candidate.exists()
                for candidate in (
                    resolve_file,
                    sql_file,
                    _checksum_path(resolve_file),
                    _checksum_path(sql_file),
                )
            ):
                continue
            try:
                os.link(temp_resolve, resolve_file)
            except FileExistsError:
                continue
            created_files.append(resolve_file)
            if sql_dump:
                try:
                    os.link(temp_sql, sql_file)
                except FileExistsError:
                    resolve_file.unlink()
                    created_files.remove(resolve_file)
                    continue
                created_files.append(sql_file)
            break
        else:
            raise FileExistsError("Could not allocate a unique backup filename")
        temp_resolve.unlink()
        created_checksums.append(_write_checksum(resolve_file))
        if sql_dump:
            temp_sql.unlink()
            created_checksums.append(_write_checksum(sql_file))
        return resolve_file
    except Exception:
        temp_resolve.unlink(missing_ok=True)
        temp_sql.unlink(missing_ok=True)
        for path in created_checksums + created_files:
            path.unlink(missing_ok=True)
        raise


def backup_all_databases(kind, *, sql_dump=False):
    databases = list_databases()
    if not databases:
        raise RuntimeError("Es wurden keine Resolve-Datenbanken gefunden.")
    created = []
    failures = []
    for database in databases:
        try:
            created.append(backup_database(kind, database["name"], sql_dump=sql_dump))
        except Exception as exc:
            failures.append(f"{database['name']}: {exc}")
    if failures:
        raise RuntimeError("Backups nicht vollständig: " + "; ".join(failures))
    return created


def is_transient_backup_error(error):
    message = str(error).lower()
    return any(indicator in message for indicator in TRANSIENT_BACKUP_ERRORS)


def _backup_info(path):
    match = BACKUP_NAME.match(path.name)
    if match:
        if path.parent.name not in KIND_DIRS.values():
            return None
        folder = path.parent.parent.name
        if folder.startswith("~"):
            try:
                database = bytes.fromhex(folder[1:]).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return None
        else:
            database = folder
        stored_name = match.group(2)
        if stored_name not in (
            database.encode("utf-8").hex(),
            _database_filename(database),
        ):
            return None
        return match.group(1), database
    match = LEGACY_NAME.match(path.name)
    if match:
        return match.group(1), os.environ.get("POSTGRES_DB", "postgres")
    return None


def _checksum_path(path):
    return path.with_name(path.name + ".sha256")


def _write_checksum(path):
    digest = hashlib.sha256()
    with path.open("rb") as backup_file:
        for chunk in iter(lambda: backup_file.read(1024 * 1024), b""):
            digest.update(chunk)
    checksum = _checksum_path(path)
    temporary = checksum.with_name(f".{checksum.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(f"{digest.hexdigest()}  {path.name}\n", encoding="ascii")
        os.link(temporary, checksum)
    finally:
        temporary.unlink(missing_ok=True)
    return checksum


def verify_checksum(path):
    checksum = _checksum_path(path)
    if not checksum.is_file():
        return "unverified"
    try:
        expected = checksum.read_text(encoding="ascii").split()[0]
    except (OSError, UnicodeError, IndexError) as exc:
        raise ValueError("Die gespeicherte Prüfsumme ist ungültig.") from exc
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("Die gespeicherte Prüfsumme ist ungültig.")
    digest = hashlib.sha256()
    with path.open("rb") as backup_file:
        for chunk in iter(lambda: backup_file.read(1024 * 1024), b""):
            digest.update(chunk)
    if not hmac.compare_digest(expected, digest.hexdigest()):
        raise ValueError("Die Prüfsumme stimmt nicht mit der Sicherungsdatei überein.")
    return "verified"


def _backup_files():
    ensure_backup_dirs()
    if not BACKUP_ROOT.exists():
        return
    for path in BACKUP_ROOT.rglob("*.resolve"):
        if path.is_file() and not path.is_symlink() and _backup_info(path):
            yield path


def _find_backup(filename):
    if "/" in filename or "\\" in filename:
        raise ValueError("Ungültiger Dateiname.")
    if filename.endswith(".resolve.backup"):
        filename = filename[: -len(".backup")]
    candidates = []
    for path in _backup_files():
        if path.name == filename:
            candidates.append(path)
        elif path.with_suffix(".sql").name == filename and path.with_suffix(".sql").is_file():
            candidates.append(path.with_suffix(".sql"))
    if len(candidates) != 1:
        raise ValueError("Backup nicht gefunden oder Dateiname mehrdeutig.")
    return candidates[0]


def find_backup_file(filename):
    return _find_backup(filename)


def delete_manual_backup(filename):
    path = _find_backup(filename)
    archive_path = path.with_suffix(".resolve") if path.suffix == ".sql" else path
    info = _backup_info(archive_path)
    if not info or info[0] != "manual":
        raise ValueError("Nur manuelle Sicherungen können gelöscht werden.")
    sql_path = archive_path.with_suffix(".sql")
    for candidate in (archive_path, sql_path, _checksum_path(archive_path), _checksum_path(sql_path)):
        candidate.unlink(missing_ok=True)
    return archive_path.name


def list_backups():
    result = []
    for path in _backup_files():
        info = _backup_info(path)
        if not info:
            continue
        kind, database = info
        sql_path = path.with_suffix(".sql")
        stat = path.stat()
        checksum_paths = (_checksum_path(path), _checksum_path(sql_path))
        checksum_size = sum(checksum.stat().st_size for checksum in checksum_paths if checksum.is_file())
        result.append({
            "name": path.name,
            "type": kind,
            "database": database,
            "size": stat.st_size + (sql_path.stat().st_size if sql_path.is_file() else 0) + checksum_size,
            "created": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(timespec="seconds"),
            "sql_name": sql_path.name if sql_path.is_file() else None,
            "checksum_available": _checksum_path(path).is_file(),
        })
    return sorted(result, key=lambda item: item["created"], reverse=True)


def prune_backups(daily_limit, monthly_limit):
    limits = {"daily": daily_limit, "monthly": monthly_limit}
    grouped = defaultdict(list)
    for path in _backup_files():
        kind, database = _backup_info(path)
        if kind in limits:
            grouped[kind, database].append(path)
    removed = []
    for (kind, _database), paths in grouped.items():
        paths.sort(key=lambda path: path.stat().st_mtime)
        for path in paths[:-limits[kind]] if len(paths) > limits[kind] else []:
            path.unlink()
            sql_path = path.with_suffix(".sql")
            sql_path.unlink(missing_ok=True)
            _checksum_path(path).unlink(missing_ok=True)
            _checksum_path(sql_path).unlink(missing_ok=True)
            removed.append(path.name)
    return removed


def _validate_custom_archive(path):
    with path.open("rb") as archive:
        if archive.read(5) != b"PGDMP":
            raise ValueError("Die Datei ist kein PostgreSQL-Custom-Format-Resolve-Backup.")
    result = subprocess.run(
        ["pg_restore", "--list", str(path)],
        capture_output=True,
        text=True,
    )
    if result.returncode:
        raise ValueError("Das Resolve-Backup ist beschädigt oder nicht lesbar.")


def restore_backup(filename, target_database):
    validate_database_name(target_database)
    path = _find_backup(filename)
    return _restore_path(path, target_database)


def restore_uploaded_backup(path, target_database):
    validate_database_name(target_database)
    if path.suffix != ".backup" or not path.is_file() or path.is_symlink():
        raise ValueError("Es ist nur eine reguläre .resolve.backup-Datei zulässig.")
    _validate_custom_archive(path)
    return _restore_path(path, target_database)


def _restore_path(path, target_database):
    verify_checksum(path)
    if path.suffix == ".resolve":
        _validate_custom_archive(path)
    elif path.suffix == ".backup":
        pass
    elif path.suffix != ".sql":
        raise ValueError("Nicht unterstütztes Backup-Format.")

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
    if path.suffix in (".resolve", ".backup"):
        command = ["pg_restore", "--no-owner", f"--dbname={target_database}", str(path)]
    elif path.suffix == ".sql":
        command = ["psql", "--set", "ON_ERROR_STOP=1", f"--dbname={target_database}", "--file", str(path)]
    else:
        raise ValueError("Nicht unterstütztes Backup-Format.")
    try:
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or f"Restore failed for {target_database}")
    except Exception as restore_exc:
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
                        sql.SQL("DROP DATABASE {}").format(sql.Identifier(target_database))
                    )
        except psycopg.Error as cleanup_error:
            raise RuntimeError(
                f"{restore_exc}; die unvollständige Bibliothek konnte nicht entfernt werden: {cleanup_error}"
            ) from restore_exc
        raise RuntimeError(str(restore_exc)) from restore_exc
    return target_database


def delete_database(database_name):
    validate_database_name(database_name)
    if (
        database_name in SYSTEM_DATABASES
        or database_name == os.environ.get("POSTGRES_DB", "postgres")
    ):
        raise ValueError("Systemdatenbanken können nicht gelöscht werden.")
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
                """
                SELECT count(*)
                FROM pg_stat_activity
                WHERE datname = %s AND pid <> pg_backend_pid()
                """,
                (database_name,),
            )
            (active_connections,) = cursor.fetchone()
            if active_connections:
                raise RuntimeError(
                    f"Die Bibliothek „{database_name}“ hat aktive Verbindungen und wurde nicht gelöscht."
                )
            cursor.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s AND datallowconn",
                (database_name,),
            )
            if cursor.fetchone() is None:
                raise FileNotFoundError(f"Die Bibliothek „{database_name}“ wurde nicht gefunden.")
            cursor.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database_name)))
    return database_name
