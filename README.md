# Resolve Project Server

Docker-Compose-Projekt für einen DaVinci Resolve Project Server mit PostgreSQL 18 und geschütztem Web-Dashboard.

## Schnellstart

```bash
cp .env .env.local
docker compose up -d --build
```

Das Dashboard läuft standardmäßig auf `http://localhost:8080`. Anmeldung: Benutzer `postgres`, Passwort `DaVinci`. Diese Werte können in `.env` geändert werden.

## DaVinci Resolve Studio

In **DaVinci Resolve Studio → Project Server / Neue Verbindung** verwenden:

- Host: IP-Adresse oder DNS-Name des Docker-Hosts
- Port: `5432`
- Benutzer: `postgres`
- Passwort: `DaVinci`

## Backups

Das Dashboard erstellt PostgreSQL-Dumps in `/backups` als `.resolve` (Custom-Format) und `.sql` (Plain-SQL). Automatische tägliche und monatliche Sicherungen werden anhand der jeweiligen Retention bereinigt. Manuelle Sicherungen liegen separat und werden niemals automatisch gelöscht.

Alternativer Container-Aufruf:

```bash
docker compose exec web sh /app/scripts/backup.sh manual
```

## Registry

Die GitHub Action veröffentlicht standardmäßig nach GHCR:

```text
ghcr.io/ScurvySt3v3/resolve-projekt-server-test:latest
```

Optional unter Repository → Settings → Secrets and variables → Actions:

| Variable/Secret | Bedeutung |
|---|---|
| `REGISTRY` | Alternative Registry, z. B. `registry.example.com` |
| `REGISTRY_USERNAME` | Registry-Benutzer |
| `REGISTRY_PASSWORD` | Registry-Token oder Passwort |

Für GHCR reichen GitHub-Berechtigung und `GITHUB_TOKEN` aus. Das Repository muss Packages schreiben dürfen.
