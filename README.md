# FortKnox PreDB

[![PHP](https://img.shields.io/badge/PHP-8.2%2B-777BB4?logo=php&logoColor=white)](https://www.php.net/)
[![MariaDB](https://img.shields.io/badge/MariaDB-MySQL-003545?logo=mariadb&logoColor=white)](https://mariadb.org/)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Status](https://img.shields.io/badge/Status-Production-brightgreen.svg)](https://github.com/XAcidBrainX/FortKnox-PreDB)

> **Release Intelligence & Control Center** – IRC-gestützte PreDB, Release-Parser, Web-API und Admin-Panel in einer PHP-Anwendung.

FortKnox PreDB sammelt Release-Ankündigungen aus IRC-Channels, parst daraus strukturierte Metadaten (Titel, Gruppe, Jahr, Staffel/Episode, Auflösung, Quelle, Sprache, Codec), speichert sie in MariaDB und stellt sie über ein Dashboard, eine öffentliche JSON-API und ein passwortgeschütztes Control Center bereit.

---

## Screenshots

### Landingpage

![FortKnox PreDB Landingpage](docs/screenshots/landing.jpg)

### Dashboard – Release Intelligence & Control Center

![FortKnox Dashboard](docs/screenshots/dashboard.jpg)

### Admin – IRC Bots & Netzwerke

![FortKnox Control Center](docs/screenshots/admin-redacted.jpg)

---

## Inhaltsverzeichnis

- [Screenshots](#screenshots)
- [Features](#features)
- [Architektur](#architektur)
- [Voraussetzungen](#voraussetzungen)
- [Installation](#installation)
- [Konfiguration](#konfiguration)
- [Betrieb](#betrieb)
- [CLI-Tools](#cli-tools)
- [Weboberfläche & API](#weboberfläche--api)
- [Datenbank](#datenbank)
- [Sicherheit](#sicherheit)
- [Projektstruktur](#projektstruktur)
- [Tests](#tests)
- [Weiterführende Dokumentation](#weiterführende-dokumentation)
- [Lizenz](#lizenz)

---

## Features

- **IRC-Bots & Multi-Netzwerk-Betrieb** – Verbindet sich mit einem oder mehreren IRC-Netzwerken, verarbeitet Channel-Nachrichten und versendet Ankündigungen über eine persistente Outbox.
- **Release-Parser** – Erkennt Metadaten wie Kategorie, Gruppe, Jahr, Staffel/Episode, Auflösung, Quelle, Sprache und Codec aus Release-Namen.
- **Duplikaterkennung & Import** – Prüft eingehende Releases, legt Release, Gruppe und Events an und verhindert doppelte Einträge.
- **PreDB-Dashboard** – Suche, Filter, Sortierung, Pagination und Live-Feed über Millionen von Releases.
- **Moderation** – Releases nuken/unnuken, als Dupe markieren und die komplette Event-Historie einsehen.
- **Admin-Control-Center** – Bot-/Netzwerkverwaltung, externe Quellen, Benutzerverwaltung, Backups, Logs, Statistiken und FiSH-Status.
- **Externe Quellen & Crawler** – Import aus konfigurierbaren Quellen sowie Crawler für PreDBNet, PreDB.org und generische Quellen.
- **Webhooks** – Optionale Benachrichtigungen (z. B. Discord) bei neuen Releases.
- **FiSH-10-Verschlüsselung** – Blowfish (ECB/CBC) und DH1080-Schlüsselaustausch für IRC-Channels, inklusive verschlüsselter Schlüsselablage.
- **Backup & Wartung** – Komprimierte Datenbank-Dumps, Konfigurationsbackups und Rotation.
- **Besucherstatistik** – Datensparsame, pseudonyme Tageszählung ohne Tracking-Cookie.

---

## Architektur

```text
IRC-Netzwerk(e)
      │
      ▼
  IRC-Bot (bin/fortknox-irc)
      │  Nachrichten parsen & filtern
      ▼
  AnnouncementHandler ──► ReleaseParser
                              │
                              ▼
                        ImportService
                         │         │
                         ▼         ▼
                  MariaDB      irc_outbox / Webhooks
                  (PDO)
                         │
                         ▼
             Web-API & Dashboard (public/)
```

| Bereich | Aufgabe | Zentrale Dateien |
|---|---|---|
| IRC | Verbindung, Login, Channels, FiSH, Outbox | `src/IRC/`, `bin/fortknox-irc` |
| Parser | Erkennung der Release-Metadaten | `src/PreDB/ReleaseParser.php`, `src/PreDB/Parser/` |
| Import | Duplikatprüfung, Persistenz, Webhooks | `src/PreDB/ImportService.php` |
| Datenbank | PDO-Verbindung, Migrationen | `src/Database/`, `database/migrations/` |
| Web/API | Dashboard, Auth, Admin, Releases | `public/index.php`, `src/Web/Controller/` |
| Crawler | Externe Release-Quellen | `bin/fortknox-*-crawler` |
| Betrieb | Backups, Wartung, Updates, Prüfungen | `bin/` |

---

## Voraussetzungen

- **PHP ≥ 8.2** mit `pdo`, `pdo_mysql`, `mysqli`, `json`, `openssl`
- **MariaDB / MySQL** (InnoDB, `utf8mb4`)
- **Composer**
- **Apache** (oder vergleichbarer Webserver mit Rewrite-Unterstützung) mit `public/` als DocumentRoot
- **systemd** für den Betrieb der IRC-Bots (empfohlen)
- Optional: `mysqldump`, `gzip`, `tar` für Backup- und Update-Skripte

---

## Installation

```bash
# 1. Repository klonen
git clone https://github.com/XAcidBrainX/FortKnox-PreDB.git
cd FortKnox-PreDB

# 2. Abhängigkeiten installieren
composer install --no-dev --optimize-autoloader

# 3. Konfiguration anlegen
cp .env.example .env
chmod 600 .env
# .env anpassen (Datenbank, Admin, IRC, Webhook)

# 4. Datenbank anlegen und Migrationen ausführen
php bin/fortknox-migrate

# 5. Webserver auf public/ zeigen lassen
#    Apache-Beispiel: deploy/apache/
```

### Webserver

Der DocumentRoot muss auf `public/` zeigen. Die mitgelieferte `.htaccess` leitet Anfragen auf `public/index.php` um. Beispielkonfigurationen liegen unter `deploy/apache/`.

### IRC-Bot als systemd-Service

```ini
# /etc/systemd/system/fortknox-irc@.service
[Unit]
Description=FortKnox PreDB IRC Bot (%i)
After=network-online.target mariadb.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/var/www/FortKnox-PreDB
ExecStart=/usr/bin/php /var/www/FortKnox-PreDB/bin/fortknox-irc --network-id=%i
Restart=always
RestartSec=10
User=root

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now fortknox-irc@1.service
```

---

## Konfiguration

Alle Laufzeit-Einstellungen erfolgen über `.env` (Vorlage: `.env.example`). Wichtige Variablen:

| Variable | Beschreibung |
|---|---|
| `APP_ENV`, `APP_DEBUG`, `APP_URL` | Anwendungsmodus und Basis-URL |
| `DB_HOST`, `DB_PORT`, `DB_DATABASE`, `DB_USERNAME`, `DB_PASSWORD` | MariaDB/MySQL-Verbindung |
| `ADMIN_USER`, `ADMIN_PASSWORD_HASH` | Fallback-Adminzugang (Passwort-Hash via `password_hash()`) |
| `IRC_HOST`, `IRC_PORT`, `IRC_TLS`, `IRC_NICK`, `IRC_USERNAME`, `IRC_REALNAME`, `IRC_PASSWORD`, `IRC_CHANNELS` | IRC-Fallback-Konfiguration |
| `WEBHOOK_ENABLED`, `WEBHOOK_URL` | Optionale Webhook-Benachrichtigungen |
| `IRC_FISH_PEER_NICK` | Freigegebener Peer für DH1080-Schlüsselaustausch |

> **Hinweis:** Die maßgebliche Konfiguration für IRC-Netzwerke liegt in der Tabelle `irc_networks` und wird im Admin-Panel verwaltet. Die IRC-Werte aus `.env` dienen nur als Fallback.

> **Sicherheit:** `.env` enthält Zugangsdaten und darf niemals committet, geloggt oder öffentlich geteilt werden. Empfohlene Dateirechte: `0600` (bzw. `0640` mit passender Gruppe).

---

## Betrieb

```bash
# Release-Namen parsen (ohne Datenbankänderung)
php bin/fortknox-parse "Show.Name.S03E07.1080p.WEB-DL.x264-GRP"

# IRC-Protokollparser testen
php bin/fortknox-irc-parser-test

# Release-Filter testen
php bin/fortknox-irc-filter-test

# Datenbankmigrationen ausführen (vorher Backup!)
php bin/fortknox-migrate

# Backup erstellen (DB-Dump + .env, Rotation nach 7 Tagen)
php bin/fortknox-backup

# Crawler (per Cron oder systemd-Timer)
php bin/fortknox-sources-crawler
php bin/fortknox-predbnet-crawler
php bin/fortknox-predborg-crawler
```

Weitere Betriebsdetails, Logpfade, systemd-Services und Wartungsabläufe stehen in [`docs/HOWTO.md`](docs/HOWTO.md).

---

## CLI-Tools

| Befehl | Zweck |
|---|---|
| `bin/fortknox` | Anwendungsname und Version ausgeben |
| `bin/fortknox-parse <release>` | Release-Namen parsen und Metadaten anzeigen |
| `bin/fortknox-import` | Releases importieren |
| `bin/fortknox-migrate` | Datenbankmigrationen ausführen |
| `bin/fortknox-db-test` | Datenbankverbindung prüfen |
| `bin/fortknox-irc` | IRC-Bot starten (`--network-id=<id>`) |
| `bin/fortknox-irc-key` | FiSH-Channel-Schlüssel verwalten (`--network-id`, `--channel`, `--list`, `--remove`) |
| `bin/fortknox-irc-test` | IRC-Integrationstest |
| `bin/fortknox-irc-parser-test` | IRC-Protokollparser testen |
| `bin/fortknox-irc-filter-test` | Release-Filter testen |
| `bin/fortknox-backup` | Datenbank- und Konfigurationsbackup |
| `bin/fortknox-maintenance.sh` | Wartungsaufgaben |
| `bin/fortknox-update.sh` | Update-Ablauf mit Backup und Migrationen |
| `bin/fortknox-sources-crawler` | Konfigurierte externe Quellen abrufen |
| `bin/fortknox-predbnet-crawler` | PreDB.net-Crawler |
| `bin/fortknox-predborg-crawler` | PreDB.org-Crawler |

---

## Weboberfläche & API

### Seiten

| Pfad | Beschreibung |
|---|---|
| `/` | Landingpage mit Live-Kennzahlen |
| `/dashboard.html` | Release-Suche, Filter, Live-Feed und Statistiken |
| `/release.html` | Release-Detailansicht inkl. Events |
| `/presite.html` | Öffentlicher Release-Feed |
| `/admin.html` | Passwortgeschütztes Control Center |

### Öffentliche API

| Methode | Endpunkt | Beschreibung |
|---|---|---|
| `GET` | `/api/releases` | Neueste Releases (max. 100) |
| `GET` | `/api/releases/search` | Suche mit Filtern: `q`, `category`, `year`, `group`, `resolution`, `language`, `codec`, `sort`, `order`, `page`, `limit` |
| `GET` | `/api/releases/live` | Live-Feed ab `after_id` |
| `GET` | `/api/releases/{id}` | Release-Details inkl. Events |
| `GET` | `/api/releases/{id}/events` | Event-Historie eines Releases |
| `GET` | `/api/dashboard` | Dashboard-Kennzahlen |
| `POST` | `/api/visits/track` | Anonymisierter Besuchszähler |

### Authentifizierung

| Methode | Endpunkt | Beschreibung |
|---|---|---|
| `POST` | `/api/auth/login` | Anmeldung |
| `POST` | `/api/auth/logout` | Abmeldung |
| `GET` | `/api/auth/status` | Session-Status |

### Admin-API (Session-geschützt)

| Bereich | Endpunkte |
|---|---|
| Moderation | `POST /api/releases/{id}/nuke`, `/unnuke`, `/dupe` |
| Bots & Netzwerke | `GET/POST /api/admin/bots`, `POST /api/admin/bots/{id}/start\|stop\|restart\|delete` |
| Externe Quellen | `GET/POST /api/admin/sources`, `POST /api/admin/sources/{id}/toggle\|delete` |
| Backups | `GET /api/admin/backups`, `POST /api/admin/backups/config\|full`, `GET .../{filename}/download`, `POST .../{filename}/delete` |
| Benutzer | `GET/POST /api/admin/users`, `POST /api/admin/users/{id}/toggle\|delete` |
| Monitoring | `GET /api/admin/monitor/stats`, `/logs`, `POST /api/admin/monitor/fish-key` |
| The Lounge | `GET/POST /api/admin/lounge/users`, `POST .../{name}/reset\|delete` |

---

## Datenbank

Die Migrationen liegen in `database/migrations/` und werden über `bin/fortknox-migrate` angewendet; angewendete Migrationen werden in der Tabelle `migrations` protokolliert.

| Tabelle | Zweck |
|---|---|
| `releases` | Release-Datensätze inkl. Metadaten |
| `release_groups` | Release-Gruppen |
| `release_events` | Historie (Nuke, UnNuke, Dupe, …) |
| `nuke_history` | Nuke-Historie |
| `irc_networks` | Konfigurierte IRC-Netzwerke/Bots |
| `irc_outbox` | Ausgehende IRC-Nachrichten |
| `irc_channel_keys` | AES-256-GCM-verschlüsselte FiSH-Channel-Schlüssel |
| `external_sources` | Externe Quellen für Crawler |
| `admin_users` | Admin-Konten |
| `daily_visitors` | Pseudonyme Tages-Besucherzählung |
| `migrations` | Angewendete Migrationen |

---

## Sicherheit

- `.env`, Schlüssel (`.key`, `.pem`, `.crt`) und Backups sind in `.gitignore` ausgeschlossen – **niemals committen**.
- Admin-Passwörter werden als Hash gespeichert; Admin-Routen sind über Sessions geschützt.
- FiSH-Channel-Schlüssel werden AES-256-GCM-verschlüsselt abgelegt; der Masterschlüssel liegt separat unter `storage/` (Dateirechte `0600`).
- IRC-Logs maskieren `PASS`- und NickServ-`IDENTIFY`/`RECOVER`-Payloads; Logs nur im authentifizierten Adminbereich einsehen.
- Vor Migrationen, Importen oder Updates immer ein Backup mit `bin/fortknox-backup` erstellen.
- Ein Backup-Restore sollte regelmäßig in einer Testdatenbank verifiziert werden.

---

## Projektstruktur

```text
FortKnox-PreDB/
├── bin/                      # CLI-Tools, Bot-Start, Crawler, Backup, Wartung
├── config/                   # Konfigurationsverzeichnis
├── database/
│   ├── migrations/           # SQL-Migrationen
│   └── seeds/                # Seed-Daten
├── deploy/                   # Apache-, The-Lounge- und Benutzerverwaltungs-Artefakte
├── docs/                     # Betriebsanleitung (HOWTO.md)
├── public/                   # DocumentRoot: index.php, HTML-Seiten, Assets
│   ├── assets/               # CSS und Bilder
│   └── monitor/              # IRC-Monitor
├── src/
│   ├── Core/                 # Anwendungskern
│   ├── Database/             # PDO-Verbindung & MigrationRunner
│   ├── IRC/                  # IRC-Client, Session, FiSH/DH1080
│   ├── Notifications/        # Webhook-Service
│   ├── PreDB/                # Parser, Import, Repository
│   ├── Security/             # Sicherheitskomponenten
│   └── Web/                  # Router, Controller, Responses
├── storage/                  # Logs, Backups, Laufzeit-Schlüssel (nicht committet)
├── tests/                    # FiSH-/DH1080-Tests
├── .env.example              # Konfigurationsvorlage
└── composer.json
```

---

## Tests & Prüfungen

```bash
# PHP-Syntaxprüfung
find src public bin -type f -name '*.php' -print0 | xargs -0 -n1 php -l

# Composer-Validierung
composer validate --no-check-publish

# Parser- und Filter-Beispiele
php bin/fortknox-irc-parser-test
php bin/fortknox-irc-filter-test
php bin/fortknox-parse "Show.Name.S03E07.1080p.WEB-DL.x264-GRP"

# FiSH-/DH1080-Tests
php tests/IRC/fish-test.php
php tests/IRC/dh1080-test.php
```

---

## Weiterführende Dokumentation

- [`docs/HOWTO.md`](docs/HOWTO.md) – ausführliche Betriebsanleitung, Dienste, Logs, API-Übersicht, Sicherheitsregeln und Änderungsprotokoll
- [`deploy/thelounge/README.md`](deploy/thelounge/README.md) – The-Lounge-Theme
- [`deploy/lounge-user-management/README.md`](deploy/lounge-user-management/README.md) – Benutzerverwaltung für The Lounge

---

## Lizenz

MIT – siehe `composer.json`. Weitere Details können bei Bedarf in einer `LICENSE`-Datei ergänzt werden.
