# DaVinci Resolve Project Server

> **Status: Frühe Alpha-Version**
>
> Dieses Projekt wurde vollständig von KI im Rahmen von Vibe Coding entwickelt. Es befindet sich noch in einer frühen Entwicklungsphase und ist nicht als produktionsreife Software zu verstehen.

Ein schlanker PostgreSQL-18-Project-Server mit Webverwaltung und einem separaten Backup-Dienst. Ein unabhängiges Projekt, kein offizielles Produkt von Blackmagic Design.

**Sicherheit:** Die mitgelieferten Standardzugangsdaten sind ausschließlich für die Ersteinrichtung gedacht. Setze vor dem Einsatz ein individuelles, starkes Datenbankpasswort und gib Datenbank und Dashboard nicht direkt ins Internet frei.

## Start mit Docker Compose

```bash
docker compose up -d --build
```

Das Dashboard ist unter `http://SERVER-IP:8080` erreichbar. Melde dich mit denselben PostgreSQL-Zugangsdaten an, die Resolve Studio verwendet. Die Voreinstellung ist `postgres` / `DaVinci`; Werte stehen in `.env`.

PostgreSQL wird standardmäßig auf allen Host-Adressen veröffentlicht. Für eine bestimmte Server-IP trage diese in `.env` als `SERVER_IP` ein; der Port-Eintrag entspricht dann `SERVER-IP-ADRESSE:5432:5432`. In Resolve Studio als Project Server Host die Server-IP und Port `5432` eintragen.

## Webverwaltung und Backups

Die Datenbankübersicht zeigt alle nicht-template PostgreSQL-Datenbanken außer der administrativen Datenbank `postgres`. Mit „Alle Datenbanken sichern“ werden die jeweils vorhandenen Datenbanken manuell gesichert. Der Scheduler ermittelt die Datenbankliste bei jedem Lauf erneut und berücksichtigt damit auch neu angelegte Resolve-Datenbanken.

Der separate Compose-Dienst `backup` erstellt tägliche Backups und am Monatsersten zusätzlich monatliche Backups, standardmäßig um `02:00 Uhr Berliner Zeit`. Die Aufbewahrung beträgt 30 tägliche und 12 monatliche Sicherungen je Datenbank; manuelle Sicherungen werden davon nicht gelöscht. Zeit und Retention können im Dashboard angepasst werden. Änderungen der Uhrzeit werden vom Dienst übernommen, ohne dass der Stack neu gestartet werden muss.

Neue Sicherungen liegen pro Bibliothek in den Ordnern `taeglich/`, `monatlich/` und `manuell/`; die bisherige flache Backup-Ablage bleibt lesbar.

Jede Sicherung wird als PostgreSQL Custom-Format (`.resolve`, downloadbar und via `pg_restore` wiederherstellbar) sowie als Plain-SQL (`.sql`) gespeichert. Im Dashboard fragt „Wiederherstellen“ nach einem Namen für eine neue Bibliothek und verlangt eine Bestätigung. Es wird nur eine noch nicht vorhandene Datenbank angelegt; bestehende Datenbanken werden nie überschrieben. Nach erfolgreicher Wiederherstellung zeigt das Dashboard den neuen Bibliotheksnamen an.

Downloads heißen `.resolve.backup` und bleiben PostgreSQL-Custom-Format; vorhandene `.resolve`-Sicherungen werden weiter unterstützt. Eigene `.resolve.backup`-Dateien können über „Backup importieren“ in eine neue Bibliothek eingespielt werden. Uploads sind auf 10 GiB begrenzt und werden vor dem Anlegen der Datenbank geprüft. Status und Fehler der letzten Wiederherstellung bleiben im Dashboard sichtbar. SHA-256-Prüfsummen werden mit den Backups gespeichert und vor einem Restore geprüft; ältere Dateien ohne Prüfsumme sind als „Nicht geprüft“ gekennzeichnet.

Manuelle Sicherungen können einzeln gelöscht werden; tägliche und monatliche Sicherungen werden ausschließlich durch ihre Aufbewahrungsregeln entfernt. Das Löschen einer Bibliothek verlangt die exakte Eingabe ihres Namens, bricht bei aktiven Verbindungen ab und lässt ihre Sicherungen bestehen. Vorübergehend blockierte automatische Backups werden nur für die betroffene Bibliothek nach 15 Minuten erneut versucht.

Für eine lokale PostgreSQL-/Resolve-Installation kann das heruntergeladene Archiv auf eine lokale Datenbank zurückgespielt werden:

```bash
createdb ResolveProject
pg_restore --clean --if-exists --no-owner --dbname=ResolveProject backup.resolve.backup
# Alternativ:
psql --set ON_ERROR_STOP=1 --dbname=ResolveProject --file=backup.sql
```

## Cosmos Cloud

`cosmos-compose.yml` direkt in Cosmos Cloud importieren. Erforderliche Importfelder: `STACK_DIR` (ein Verzeichnisname unter `/volume1/docker/`), `SERVER_IP` (Host-IP für PostgreSQL) und `WEB_HOST` (Hostname für die native Cosmos-Route) sowie `POSTGRES_PASSWORD`. `POSTGRES_USER` ist optional und standardmäßig `postgres`.

Die drei Bind-Mounts sind `/volume1/docker/${STACK_DIR}/postgres`, `/volume1/docker/${STACK_DIR}/backups` und `/volume1/docker/${STACK_DIR}/config`. PostgreSQL wird an `${SERVER_IP}:5432` gebunden. Das Webinterface verwendet ausschließlich die native Cosmos-Route zum internen Port `8080`, ohne zusätzlichen Host-Webport. Das App-Icon wird von `/static/resolve-server.png` ausgeliefert und in Container-Label und Route verwendet.

Die Backup-Zeit gilt in der Zeitzone Europe/Berlin und folgt der Sommer- und Winterzeit. `SESSION_SECRET` wird von der App automatisch generiert und dauerhaft unter dem `config`-Mount gespeichert.

## GitHub Actions und Container-Registry

`.github/workflows/docker-publish.yml` prüft Git-Historie und Quellcode mit Gitleaks und baut, scannt und veröffentlicht nur geprüfte AMD64- und ARM64-Images privat nach GHCR. Veröffentlichung erfordert das standardmäßige `GITHUB_TOKEN` mit `packages: write`. Das öffentliche Quellcode-Repository und die private Container-Registry haben getrennte Sichtbarkeitseinstellungen. Ohne Registry-Zugang lässt sich das Image wie oben beschrieben aus dem Quellcode lokal bauen.

## Lizenz und Drittanbieter

Der eigene Projektcode steht unter der [MIT-Lizenz](LICENSE). Unveränderte Drittanbieter-Komponenten behalten ihre jeweiligen Lizenzen. Die Hauptabhängigkeiten sind:

| Komponente | Lizenz |
| --- | --- |
| [PostgreSQL](https://www.postgresql.org/about/licence/) | PostgreSQL License |
| [Python](https://docs.python.org/3/license.html) | PSF License und weitere Hinweise der Python-Distribution |
| [Flask](https://github.com/pallets/flask/blob/main/LICENSE.txt), [Werkzeug](https://github.com/pallets/werkzeug/blob/main/LICENSE.txt), [Jinja](https://github.com/pallets/jinja/blob/main/LICENSE.txt) | BSD-3-Clause |
| [APScheduler](https://github.com/agronholm/apscheduler/blob/master/LICENSE.txt), [Gunicorn](https://github.com/benoitc/gunicorn/blob/master/LICENSE) | MIT |
| [Psycopg 3](https://github.com/psycopg/psycopg/blob/master/LICENSE.txt) | LGPL-3.0 |
| [Debian](https://www.debian.org/legal/licenses/) und [util-linux](https://github.com/util-linux/util-linux/blob/master/README.licensing) | Verschiedene freie Lizenzen, u. a. GPL, LGPL und BSD |

Die aufgelisteten Laufzeitkomponenten werden über das PostgreSQL-Basisimage und den Debian-Paketmanager bezogen. Für sämtliche enthaltenen Pakete gelten die jeweiligen Lizenz- und Urheberrechtshinweise; die MIT-Lizenz dieses Projekts ersetzt sie nicht. DaVinci Resolve selbst ist nicht Bestandteil dieses Projekts oder seines Container-Images.
