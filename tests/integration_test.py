#!/usr/bin/env python3
import subprocess
import sys
import tempfile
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
    with tempfile.TemporaryDirectory(prefix="resolve-integration-") as workdir:
        root = Path(workdir)
        postgres_data = root / "postgres"
        backup_data = root / "backups"
        config_data = root / "config"
        for directory in (postgres_data, backup_data, config_data):
            directory.mkdir()
        (config_data / "settings.json").write_text(
            '{"backup_time":"02:00","daily_retention":1,"monthly_retention":1}',
            encoding="utf-8",
        )
        docker("network", "create", network)
        try:
            docker(
                "run", "-d", "--name", pg_container, "--network", network,
                "--network-alias", "postgres",
                "-e", "POSTGRES_USER=postgres",
                "-e", f"POSTGRES_PASSWORD={PASSWORD}",
                "-e", "POSTGRES_DB=postgres",
                "-v", f"{postgres_data}:/var/lib/postgresql",
                "postgres:18",
            )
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
                "-v", f"{backup_data}:/backups",
                "-v", f"{config_data}:/config",
                "-v", f"{FIXTURE}:/tmp/test_github.resolve.backup:ro",
                image,
            )
            docker("exec", web_container, "python3", "/app/tests/integration_client.py")
            print("PostgreSQL 18 upload/restore/delete/backup integration passed")
        except Exception:
            logs = docker("logs", web_container, check=False).stdout
            if logs:
                print(logs, file=sys.stderr)
            raise
        finally:
            docker("rm", "-f", web_container, check=False)
            docker("rm", "-f", pg_container, check=False)
            docker("network", "rm", network, check=False)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: integration_test.py IMAGE")
    run(sys.argv[1])
