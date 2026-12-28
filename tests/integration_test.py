#!/usr/bin/env python3
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/test-fixtures/resolve/test_github.resolve.backup"
PASSWORD = "ResolveIntegrationPassword"


def docker(*args, check=True):
    result = subprocess.run(
        ["docker", *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if check and result.returncode:
        raise RuntimeError(
            f"docker {' '.join(args)} failed:\n{result.stdout}{result.stderr}"
        )
    return result


def run(image):
    if not FIXTURE.is_file():
        raise AssertionError(f"missing integration fixture: {FIXTURE}")
    run_id = uuid.uuid4().hex[:12]
    network = f"resolve-it-{run_id}"
    pg_container = f"resolve-it-pg-{run_id}"
    web_container = f"resolve-it-web-{run_id}"
    volumes = {
        "postgres": f"resolve-it-postgres-{run_id}",
        "backups": f"resolve-it-backups-{run_id}",
        "config": f"resolve-it-config-{run_id}",
    }
    cleanup_commands = []
    try:
        docker("network", "create", network)
        cleanup_commands.append(("network", "rm", network))
        for volume in volumes.values():
            docker("volume", "create", volume)
            cleanup_commands.append(("volume", "rm", volume))
        docker(
            "run", "--rm", "-v", f"{volumes['config']}:/config",
            "--entrypoint", "sh", "postgres:18", "-c",
            "printf '%s' "
            "'{\"backup_time\":\"02:00\",\"daily_retention\":1,"
            "\"monthly_retention\":1,\"sql_dump\":true}' > /config/settings.json",
        )

        docker(
            "run", "-d", "--name", pg_container, "--network", network,
            "--network-alias", "postgres",
            "-e", "POSTGRES_USER=postgres",
            "-e", f"POSTGRES_PASSWORD={PASSWORD}",
            "-e", "POSTGRES_DB=postgres",
            "-v", f"{volumes['postgres']}:/var/lib/postgresql",
            "postgres:18",
        )
        cleanup_commands.append(("rm", "-f", pg_container))
        for _ in range(90):
            result = docker(
                "exec", pg_container, "pg_isready", "-h", "127.0.0.1",
                "-U", "postgres", check=False,
            )
            if result.returncode == 0:
                break
            time.sleep(1)
        else:
            raise AssertionError("PostgreSQL 18 did not become ready")

        docker(
            "run", "-d", "--name", web_container, "--network", network,
            "-e", "POSTGRES_HOST=postgres",
            "-e", "POSTGRES_PORT=5432",
            "-e", "POSTGRES_USER=postgres",
            "-e", f"POSTGRES_PASSWORD={PASSWORD}",
            "-e", "POSTGRES_DB=postgres",
            "-e", "SESSION_SECRET=resolve-integration-test-session-secret",
            "-v", f"{volumes['backups']}:/backups",
            "-v", f"{volumes['config']}:/config",
            "-v", f"{FIXTURE}:/tmp/test_github.resolve.backup:ro",
            image,
        )
        cleanup_commands.append(("rm", "-f", web_container))
        try:
            docker("exec", web_container, "python3", "/app/tests/integration_client.py")
            print("PostgreSQL 18 upload/restore/delete/backup integration passed")
        except Exception:
            logs = docker("logs", web_container, check=False).stdout
            if logs:
                print(logs, file=sys.stderr)
            raise
    finally:
        cleanup_failures = []
        for command in reversed(cleanup_commands):
            result = docker(*command, check=False)
            if result.returncode:
                cleanup_failures.append(
                    f"docker {' '.join(command)} failed:\n"
                    f"{result.stdout}{result.stderr}"
                )
        if cleanup_failures:
            raise RuntimeError(
                "Integration-test cleanup failed:\n" + "\n".join(cleanup_failures)
            )


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: integration_test.py IMAGE")
    run(sys.argv[1])
