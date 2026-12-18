import os
import subprocess
from datetime import datetime
from pathlib import Path

BACKUP_ROOT = Path(os.environ.get("BACKUP_ROOT", "/backups"))


def ensure_backup_dirs():
    for kind in ("daily", "monthly", "manual"):
        (BACKUP_ROOT / kind).mkdir(parents=True, exist_ok=True)


def pg_env():
    env = os.environ.copy()
    env["PGHOST"] = os.environ.get("POSTGRES_HOST", "postgres")
    env["PGPORT"] = os.environ.get("POSTGRES_PORT", "5432")
    env["PGUSER"] = os.environ.get("POSTGRES_USER", "postgres")
    env["PGPASSWORD"] = os.environ.get("POSTGRES_PASSWORD", "DaVinci")
    env["PGDATABASE"] = os.environ.get("POSTGRES_DB", "postgres")
    return env


def create_backup(kind="manual"):
    if kind not in ("daily", "monthly", "manual"):
        raise ValueError("Invalid backup type")
    ensure_backup_dirs()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = BACKUP_ROOT / kind
    resolve_file = directory / f"{kind}-{stamp}.resolve"
    sql_file = directory / f"{kind}-{stamp}.sql"
    env = pg_env()

    custom = subprocess.run(
        ["pg_dump", "-Fc", "-Z", "6", "-f", str(resolve_file)],
        env=env,
        capture_output=True,
        text=True,
    )
    if custom.returncode:
        resolve_file.unlink(missing_ok=True)
        raise RuntimeError(custom.stderr.strip() or "pg_dump custom format failed")

    plain = subprocess.run(
        ["pg_dump", "--format=plain", "--no-owner", "--file", str(sql_file)],
        env=env,
        capture_output=True,
        text=True,
    )
    if plain.returncode:
        sql_file.unlink(missing_ok=True)
        raise RuntimeError(plain.stderr.strip() or "pg_dump SQL format failed")

    return resolve_file


def list_backups():
    ensure_backup_dirs()
    result = []
    for kind in ("daily", "monthly", "manual"):
        for path in sorted((BACKUP_ROOT / kind).glob("*"), key=lambda p: p.stat().st_mtime, reverse=True):
            if path.suffix not in (".resolve", ".sql"):
                continue
            # SQL sidecars are preserved for local recovery, but the UI exposes one restore/download item.
            if path.suffix == ".sql":
                continue
            stat = path.stat()
            sql_path = path.with_suffix(".sql")
            result.append({
                "name": path.name,
                "type": kind,
                "size": stat.st_size,
                "size_with_sql": stat.st_size + (sql_path.stat().st_size if sql_path.exists() else 0),
                "created": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
                "sql_name": sql_path.name if sql_path.exists() else None,
            })
    return result


def prune_backups(daily_limit, monthly_limit):
    ensure_backup_dirs()
    removed = []
    for kind, limit in (("daily", daily_limit), ("monthly", monthly_limit)):
        # Manual backups live in their own directory and are never candidates.
        files = sorted((BACKUP_ROOT / kind).glob("*"), key=lambda p: p.stat().st_mtime)
        excess = max(0, len([p for p in files if p.suffix == ".resolve"]) - limit)
        resolve_files = [p for p in files if p.suffix == ".resolve"]
        for path in resolve_files[:excess]:
            sql_path = path.with_suffix(".sql")
            path.unlink(missing_ok=True)
            sql_path.unlink(missing_ok=True)
            removed.append(path.name)
    return removed


def restore_backup(filename):
    if "/" in filename or "\\" in filename:
        raise ValueError("Invalid filename")
    candidates = [
        path
        for path in BACKUP_ROOT.glob("*/*")
        if path.name == filename
        and path.suffix in (".resolve", ".sql")
    ]
    if len(candidates) != 1:
        raise ValueError("Backup not found")
    path = candidates[0]
    if path.suffix not in (".resolve", ".sql"):
        raise ValueError("Unsupported backup format")
    env = pg_env()

    if path.suffix == ".resolve":
        command = [
            "pg_restore", "--clean", "--if-exists", "--no-owner",
            "--dbname", env["PGDATABASE"], str(path),
        ]
    else:
        command = ["psql", "--set", "ON_ERROR_STOP=1", "--dbname", env["PGDATABASE"], "--file", str(path)]

    result = subprocess.run(command, env=env, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Restore failed")
    return True
