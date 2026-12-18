# DaVinci Resolve Project Server

Ein schlanker PostgreSQL-18-Project-Server mit Webverwaltung und einem separaten Backup-Dienst.

## Start mit Docker Compose

```bash
docker compose up -d --build
```

Das Dashboard ist unter `http://SERVER-IP:8080` erreichbar. Melde dich mit denselben PostgreSQL-Zugangsdaten an, die Resolve Studio verwendet. Die Voreinstellung ist `postgres` / `DaVinci`; Werte stehen in `.env`.

PostgreSQL wird standardmäßig auf allen Host-Adressen veröffentlicht. Für eine bestimmte Server-IP trage diese in `.env` als `SERVER_IP` ein; der Port-Eintrag entspricht dann `SERVER-IP-ADRESSE:5432:5432`. In Resolve Studio als Project Server Host die Server-IP und Port `5432` eintragen.

## Webverwaltung und Backups

Die Datenbankübersicht zeigt alle nicht-template PostgreSQL-Datenbanken außer der administrativen Datenbank `postgres`. Mit „Alle Datenbanken sichern“ werden die jeweils vorhandenen Datenbanken manuell gesichert. Der Scheduler ermittelt die Datenbankliste bei jedem Lauf erneut und berücksichtigt damit auch neu angelegte Resolve-Datenbanken.

Der separate Compose-Dienst `backup` erstellt tägliche Backups und am Monatsersten zusätzlich monatliche Backups, standardmäßig um `02:00 UTC`. Die Aufbewahrung beträgt 30 tägliche und 12 monatliche Sicherungen je Datenbank; manuelle Sicherungen werden davon nicht gelöscht. Zeit und Retention können im Dashboard angepasst werden. Änderungen der Uhrzeit werden vom Dienst übernommen, ohne dass der Stack neu gestartet werden muss.

Jede Sicherung wird als PostgreSQL Custom-Format (`.resolve`, downloadbar und via `pg_restore` wiederherstellbar) sowie als Plain-SQL (`.sql`) gespeichert. Im Dashboard fragt „Wiederherstellen“ nach einem Namen für eine neue Bibliothek und verlangt eine Bestätigung. Es wird nur eine noch nicht vorhandene Datenbank angelegt; bestehende Datenbanken werden nie überschrieben. Nach erfolgreicher Wiederherstellung zeigt das Dashboard den neuen Bibliotheksnamen an.

Für eine lokale PostgreSQL-/Resolve-Installation kann das heruntergeladene Archiv auf die lokale Datenbank zurückgespielt werden:

```bash
createdb ResolveProject
pg_restore --clean --if-exists --no-owner --dbname=ResolveProject backup.resolve
# Alternativ:
psql --set ON_ERROR_STOP=1 --dbname=ResolveProject --file=backup.sql
```

## Cosmos Cloud

`cosmos-compose.yml` kann importiert werden. Vor dem Start kann `SERVER_IP` auf die Host-IP und `WEB_IMAGE` auf das veröffentlichte Registry-Image gesetzt werden. Standardwerte halten die Datei direkt mit Docker Compose startbar.

## GitHub Actions und Container-Registry

`.github/workflows/docker-publish.yml` baut das Web-Image bei Pushes auf `main` und Versionstags und veröffentlicht es standardmäßig nach GHCR. Lege für eine alternative Registry folgende GitHub-Repository-Secrets an:

| Secret | Zweck |
|---|---|
| `REGISTRY` | Registry-Host, z. B. `registry.example.com`; Standard ist `ghcr.io` |
| `REGISTRY_USERNAME` | Registry-Benutzer; Standard ist der GitHub-Actions-Benutzer |
| `REGISTRY_PASSWORD` | Registry-Token; GHCR verwendet standardmäßig `GITHUB_TOKEN` |

Für Cosmos Cloud setze `WEB_IMAGE` auf `ghcr.io/scurvyst3v3/resolve-projekt-server-test:latest` oder den tatsächlichen Namen deiner Registry.
