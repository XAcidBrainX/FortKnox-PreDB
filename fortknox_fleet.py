"""FortKnox Fleet Control – OpenCode-gestützte Serververwaltung.

Bietet Endpunkte unter /fleet/... für:
- Inventar aller verbundenen Server (Tailscale-Auto-Discovery + lokaler Server)
- Status- und Sicherheitsprüfung über die lokale/entfernte OpenCode-HTTP-API
- OpenCode-Sessions und Chat-Nachrichten je Server

Die Passwörter der entfernten OpenCode-Server werden ausschließlich in
/var/www/FortKnox-PreDB/storage/fleet/servers.json (Modus 0600, root) abgelegt
und niemals über die API ausgegeben.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


BASE_DIR = Path("/var/www/FortKnox-PreDB")
FLEET_DIR = BASE_DIR / "storage" / "fleet"
SERVERS_FILE = FLEET_DIR / "servers.json"
CACHE_DIR = FLEET_DIR / "cache"
LOCAL_SERVICE_JSON = Path("/root/.config/opencode/service.json")

STATUS_CACHE_TTL = 30
SECURITY_CACHE_TTL = 300
SHELL_TIMEOUT_MS = 60000

router = APIRouter(prefix="/fleet", tags=["fleet"])


# ---------------------------------------------------------------------------
# Read-only Erfassungsskript (wird über die OpenCode-Shell-API ausgeführt)
# ---------------------------------------------------------------------------

COLLECT_SCRIPT = r'''#!/bin/bash
emit() {
  local key="$1"; shift
  local val="$*"
  val=$(printf '%s' "$val" | tr '\n\r' '  ' | cut -c1-600)
  printf '%s=%s\n' "$key" "$val"
}
HOSTNAME_V=$(hostname 2>/dev/null)
KERNEL_V=$(uname -r 2>/dev/null)
OS_V=$( (. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-unknown}") )
UPTIME_V=$(cut -d. -f1 /proc/uptime 2>/dev/null)
LOAD_V=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)
MEM_TOTAL=$(awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null)
MEM_AVAIL=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null)
DISK_LINE=$(df -Pm / 2>/dev/null | awk 'NR==2{print $2" "$3" "$4" "$5}')
DISK_TOTAL=$(echo "$DISK_LINE" | awk '{print $1}')
DISK_USED=$(echo "$DISK_LINE" | awk '{print $2}')
DISK_AVAIL=$(echo "$DISK_LINE" | awk '{print $3}')
DISK_PCT=$(echo "$DISK_LINE" | awk '{gsub(/%/,"",$4); print $4}')
FAILED_NAMES=$(systemctl --failed --no-legend --plain --type=service 2>/dev/null | awk '$1 !~ /^user@/ {print $1}' | paste -sd, -)
FAILED_UNITS=$(printf '%s' "$FAILED_NAMES" | awk -F, 'NF && $0!=""{print NF} /^$/{print 0}')
PUBLIC_PORTS=$(ss -tlnH 2>/dev/null | awk '{addr=$4; port=addr; sub(/^.*:/,"",port); sub(/:[^:]*$/,"",addr); if (addr=="0.0.0.0" || addr=="*" || addr=="[::]" || addr=="::") print port}' | sort -n -u | paste -sd, -)
ALL_PORTS=$(ss -tlnH 2>/dev/null | awk '{print $4}' | sed -E 's/^.*://' | sort -n -u | paste -sd, -)
if command -v ufw >/dev/null 2>&1; then
  UFW_STATUS=$(ufw status 2>/dev/null | head -1 | awk '{print tolower($2)}')
else
  UFW_STATUS=not-installed
fi
IPT_DEFAULT=$(iptables -S INPUT 2>/dev/null | awk 'NR==1{print $3}')
if systemctl list-unit-files 2>/dev/null | grep -q '^fail2ban.service'; then
  FAIL2BAN_ACTIVE=$(systemctl is-active fail2ban 2>/dev/null || true)
  FAIL2BAN_BANNED=$(fail2ban-client status sshd 2>/dev/null | awk -F: '/Currently banned/{gsub(/[^0-9]/,"",$2); print $2}')
else
  FAIL2BAN_ACTIVE=not-installed
  FAIL2BAN_BANNED=
fi
SSH_PERMIT_ROOT=$(sshd -T 2>/dev/null | awk '$1=="permitrootlogin"{print $2}')
SSH_PASSWORD_AUTH=$(sshd -T 2>/dev/null | awk '$1=="passwordauthentication"{print $2}')
if command -v apt-get >/dev/null 2>&1; then
  APT_UPGRADABLE=$(apt-get -s upgrade 2>/dev/null | grep -c '^Inst ' || true)
else
  APT_UPGRADABLE=unknown
fi
if [ -f /var/run/reboot-required ]; then REBOOT_REQUIRED=yes; else REBOOT_REQUIRED=no; fi
DOCKER_ACTIVE=$(systemctl is-active docker 2>/dev/null || echo inactive)
OPENCODE_VERSION_V=$(command -v opencode >/dev/null 2>&1 && opencode --version 2>/dev/null | head -1 || echo none)
UID0_EXTRA=$(getent passwd 2>/dev/null | awk -F: '$3==0{print $1}' | grep -v '^root$' | paste -sd, -)
EMPTY_PASSWORDS=$(awk -F: '($2==""){c++} END{print c+0}' /etc/shadow 2>/dev/null)
ROOT_WORLD_WRITABLE=$(find /root -maxdepth 1 -type f -perm -0002 2>/dev/null | wc -l)
ROOT_WORLD_WRITABLE_LIST=$(find /root -maxdepth 1 -type f -perm -0002 2>/dev/null | head -5 | paste -sd, -)
LD_PRELOAD_EXISTS=no
[ -e /etc/ld.so.preload ] && LD_PRELOAD_EXISTS=yes
KERNEL_TAINT=$(cat /proc/sys/kernel/tainted 2>/dev/null)
VIRT=$(systemd-detect-virt 2>/dev/null || echo unknown)
RKHUNTER_INSTALLED=no
[ -f /var/lib/rkhunter/db/rkhunter.dat ] && RKHUNTER_INSTALLED=yes
SSH_ROOT_AUTHORIZED_KEYS=$(wc -l < /root/.ssh/authorized_keys 2>/dev/null || echo 0)

emit HOSTNAME "$HOSTNAME_V"
emit KERNEL "$KERNEL_V"
emit OS "$OS_V"
emit UPTIME "$UPTIME_V"
emit LOAD "$LOAD_V"
emit MEM_TOTAL_KB "$MEM_TOTAL"
emit MEM_AVAIL_KB "$MEM_AVAIL"
emit DISK_TOTAL_MB "$DISK_TOTAL"
emit DISK_USED_MB "$DISK_USED"
emit DISK_AVAIL_MB "$DISK_AVAIL"
emit DISK_PCT "$DISK_PCT"
emit FAILED_UNITS "$FAILED_UNITS"
emit FAILED_NAMES "$FAILED_NAMES"
emit PUBLIC_PORTS "$PUBLIC_PORTS"
emit ALL_PORTS "$ALL_PORTS"
emit UFW_STATUS "$UFW_STATUS"
emit IPT_DEFAULT "$IPT_DEFAULT"
emit FAIL2BAN_ACTIVE "$FAIL2BAN_ACTIVE"
emit FAIL2BAN_BANNED "$FAIL2BAN_BANNED"
emit SSH_PERMIT_ROOT "$SSH_PERMIT_ROOT"
emit SSH_PASSWORD_AUTH "$SSH_PASSWORD_AUTH"
emit APT_UPGRADABLE "$APT_UPGRADABLE"
emit REBOOT_REQUIRED "$REBOOT_REQUIRED"
emit DOCKER_ACTIVE "$DOCKER_ACTIVE"
emit OPENCODE_VERSION "$OPENCODE_VERSION_V"
emit UID0_EXTRA "$UID0_EXTRA"
emit EMPTY_PASSWORDS "$EMPTY_PASSWORDS"
emit ROOT_WORLD_WRITABLE "$ROOT_WORLD_WRITABLE"
emit ROOT_WORLD_WRITABLE_LIST "$ROOT_WORLD_WRITABLE_LIST"
emit LD_PRELOAD_EXISTS "$LD_PRELOAD_EXISTS"
emit KERNEL_TAINT "$KERNEL_TAINT"
emit VIRT "$VIRT"
emit RKHUNTER_INSTALLED "$RKHUNTER_INSTALLED"
emit SSH_ROOT_AUTHORIZED_KEYS "$SSH_ROOT_AUTHORIZED_KEYS"
'''


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now() -> float:
    return time.time()


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_dirs() -> None:
    FLEET_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(FLEET_DIR, 0o700)
        os.chmod(CACHE_DIR, 0o700)
    except OSError:
        pass


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:48] or "server"


def _server_id_valid(server_id: str) -> bool:
    return bool(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", server_id))


def _session_id_valid(session_id: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{3,96}", session_id))


def _safe_cache_path(server_id: str) -> Path:
    return CACHE_DIR / f"{server_id}.json"


def _load_servers() -> dict[str, dict[str, Any]]:
    _ensure_dirs()
    if not SERVERS_FILE.exists():
        return {}
    try:
        raw = json.loads(SERVERS_FILE.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            servers = raw.get("servers", raw)
            if isinstance(servers, dict):
                return servers
        if isinstance(raw, list):
            return {s["id"]: s for s in raw if isinstance(s, dict) and s.get("id")}
    except (OSError, ValueError):
        pass
    return {}


def _save_servers(servers: dict[str, dict[str, Any]]) -> None:
    _ensure_dirs()
    tmp = SERVERS_FILE.with_suffix(".json.tmp")
    payload = {"version": 1, "servers": servers}
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, SERVERS_FILE)
    try:
        os.chmod(SERVERS_FILE, 0o600)
    except OSError:
        pass


def _read_local_opencode_password() -> str:
    try:
        data = json.loads(LOCAL_SERVICE_JSON.read_text(encoding="utf-8"))
        return str(data.get("password") or "")
    except (OSError, ValueError):
        return os.environ.get("OPENCODE_PASSWORD", "")


def _ensure_local_server(servers: dict[str, dict[str, Any]]) -> bool:
    if "fortknox-cloud" in servers:
        servers["fortknox-cloud"]["local"] = True
        servers["fortknox-cloud"].setdefault("name", "FortKnox Cloud")
        servers["fortknox-cloud"].setdefault("host", "127.0.0.1")
        servers["fortknox-cloud"]["url"] = "http://127.0.0.1:49374"
        return False
    servers["fortknox-cloud"] = {
        "id": "fortknox-cloud",
        "name": "FortKnox Cloud",
        "host": "127.0.0.1",
        "url": "http://127.0.0.1:49374",
        "local": True,
        "enabled": True,
        "tags": ["gateway", "web", "database"],
        "opencode_password": "",
        "source": "local",
        "added_at": _utc_iso(),
    }
    return True


def _discover_tailscale(servers: dict[str, dict[str, Any]]) -> bool:
    changed = False
    try:
        res = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return changed
        status = json.loads(res.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return changed

    for peer in (status.get("Peer") or {}).values():
        if not isinstance(peer, dict):
            continue
        os_name = str(peer.get("OS") or "").lower()
        if os_name != "linux":
            continue
        host_name = str(peer.get("HostName") or "").strip()
        ips = peer.get("TailscaleIPs") or []
        ipv4 = next((ip for ip in ips if ":" not in str(ip)), "")
        if not host_name or not ipv4:
            continue
        sid = _slugify(host_name)
        existing = servers.get(sid)
        if existing:
            if existing.get("host") != ipv4:
                existing["host"] = ipv4
                existing["url"] = f"http://{ipv4}:49374"
                changed = True
            continue
        # avoid duplicate by IP
        if any(str(s.get("host")) == ipv4 for s in servers.values()):
            continue
        servers[sid] = {
            "id": sid,
            "name": host_name,
            "host": ipv4,
            "url": f"http://{ipv4}:49374",
            "local": False,
            "enabled": True,
            "tags": ["tailscale"],
            "opencode_password": "",
            "source": "tailscale",
            "added_at": _utc_iso(),
            "tailscale_online": bool(peer.get("Online")),
        }
        changed = True
    return changed


def _get_servers_ensured() -> dict[str, dict[str, Any]]:
    servers = _load_servers()
    changed = _ensure_local_server(servers)
    changed = _discover_tailscale(servers) or changed
    if changed:
        _save_servers(servers)
    return servers


def _public_server(server: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": server["id"],
        "name": server.get("name") or server["id"],
        "host": server.get("host") or "",
        "url": server.get("url") or "",
        "local": bool(server.get("local")),
        "enabled": bool(server.get("enabled", True)),
        "tags": server.get("tags") or [],
        "has_password": bool(_password_for(server)),
        "source": server.get("source") or "manual",
        "tailscale_online": server.get("tailscale_online"),
    }


def _password_for(server: dict[str, Any]) -> str:
    if server.get("local"):
        return _read_local_opencode_password()
    return str(server.get("opencode_password") or "")


def _parse_url(url: str) -> tuple[str, int, str]:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme or "http"
    host = parsed.hostname or ""
    port = parsed.port or (443 if scheme == "https" else 80)
    base = f"{scheme}://{parsed.netloc}"
    return host, port, base.rstrip("/")


def _basic_auth_header(password: str) -> str:
    token = base64.b64encode(f"opencode:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _opencode_http(
    server: dict[str, Any],
    method: str,
    path: str,
    body: Optional[dict[str, Any]] = None,
    timeout: float = 10.0,
    use_auth: bool = True,
) -> dict[str, Any]:
    """Perform an HTTP request against a server's OpenCode service."""
    host, port, base = _parse_url(server.get("url", ""))
    if not host:
        return {"status": 0, "json": None, "text": "Ungültige Server-URL", "error": "invalid_url"}
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if use_auth:
        pw = _password_for(server)
        if pw:
            headers["Authorization"] = _basic_auth_header(pw)
    req = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            text = raw.decode("utf-8", errors="replace")
            parsed = None
            if text.strip():
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
            return {"status": resp.status, "json": parsed, "text": text, "error": None}
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        text = raw.decode("utf-8", errors="replace")
        parsed = None
        try:
            parsed = json.loads(text)
        except ValueError:
            pass
        return {"status": exc.code, "json": parsed, "text": text, "error": None}
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        return {"status": 0, "json": None, "text": "", "error": str(getattr(exc, "reason", exc))}


def _run_shell(server: dict[str, Any], command: str, timeout_ms: int = SHELL_TIMEOUT_MS) -> dict[str, Any]:
    create = _opencode_http(
        server,
        "POST",
        "/api/shell",
        {"command": command, "timeout": timeout_ms},
        timeout=10.0,
    )
    if create["status"] != 200:
        return {"ok": False, "error": f"OpenCode-Shell-API: HTTP {create['status']}", "output": ""}
    payload = create.get("json") or {}
    data = payload.get("data") if isinstance(payload, dict) else None
    shell_id = (data or {}).get("id") if isinstance(data, dict) else None
    if not shell_id:
        return {"ok": False, "error": "Keine Shell-ID von OpenCode erhalten", "output": ""}

    deadline = _now() + (timeout_ms / 1000.0) + 10
    exit_code = None
    status = "running"
    try:
        while _now() < deadline:
            info = _opencode_http(server, "GET", f"/api/shell/{urllib.parse.quote(shell_id)}", timeout=8.0)
            if info["status"] != 200:
                return {"ok": False, "error": f"Shell-Status HTTP {info['status']}", "output": ""}
            info_data = ((info.get("json") or {}).get("data") or {})
            status = str(info_data.get("status") or "")
            if status != "running":
                exit_code = info_data.get("exit")
                break
            time.sleep(0.25)
        if status == "running":
            return {"ok": False, "error": "Zeitüberschreitung bei der Statusabfrage", "output": ""}

        out = _opencode_http(
            server,
            "GET",
            f"/api/shell/{urllib.parse.quote(shell_id)}/output?cursor=0&limit=200000",
            timeout=10.0,
        )
        output = ""
        if out["status"] == 200:
            output = str((((out.get("json") or {}).get("data") or {}).get("output")) or "")
        ok = (status == "exited" and exit_code in (0, None))
        return {
            "ok": ok,
            "status": status,
            "exit": exit_code,
            "output": output,
            "error": None if ok else f"Shell-Status {status}, Exit {exit_code}",
        }
    finally:
        try:
            _opencode_http(server, "DELETE", f"/api/shell/{urllib.parse.quote(shell_id)}", timeout=5.0)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Security analysis
# ---------------------------------------------------------------------------

SEVERITY_WEIGHT = {"critical": 35, "high": 18, "medium": 8, "low": 2}
SEVERITY_LABEL = {"critical": "Kritisch", "high": "Hoch", "medium": "Mittel", "low": "Niedrig"}


def _to_int(value: Any, default: int = 0) -> int:
    try:
        text = str(value).strip()
        if not text:
            return default
        return int(float(text))
    except (TypeError, ValueError):
        return default


def _parse_collector(output: str) -> dict[str, str]:
    metrics: dict[str, str] = {}
    for line in output.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            metrics[key.strip()] = value.strip()
    return metrics


def _build_security(metrics: dict[str, str]) -> dict[str, Any]:
    findings: list[dict[str, str]] = []

    def add(severity: str, title: str, detail: str) -> None:
        findings.append({"severity": severity, "title": title, "detail": detail})

    ufw = metrics.get("UFW_STATUS", "unknown") or "unknown"
    ipt = metrics.get("IPT_DEFAULT", "") or ""
    if ufw != "active" and ipt == "ACCEPT":
        add("high", "Firewall inaktiv", f"UFW: {ufw}, iptables INPUT-Policy: {ipt}")
    elif ufw != "active" and ufw != "not-installed":
        add("medium", "UFW nicht aktiv", f"UFW-Status: {ufw}")

    ports: set[int] = set()
    for part in (metrics.get("PUBLIC_PORTS") or "").split(","):
        part = part.strip()
        if part.isdigit():
            ports.add(int(part))

    db_ports = sorted(ports & {1433, 1521, 3306, 5432, 6379, 11211, 27017})
    if db_ports:
        add("high", "Datenbankdienst öffentlich erreichbar", "Ports: " + ", ".join(map(str, db_ports)))

    remote_ports = sorted(ports & {8888, 10000, 8765, 49374, 3000, 8090, 8080, 8081, 9000, 9001, 9333, 9222})
    if remote_ports:
        add("medium", "Admin-/Remote-Dienste öffentlich erreichbar", "Ports: " + ", ".join(map(str, remote_ports)))

    file_ports = sorted(ports & {445, 139, 21, 23, 3389})
    if file_ports:
        add("medium", "Dateifreigabe/Fernzugriff öffentlich erreichbar", "Ports: " + ", ".join(map(str, file_ports)))

    ssh_root = (metrics.get("SSH_PERMIT_ROOT") or "").lower()
    ssh_password = (metrics.get("SSH_PASSWORD_AUTH") or "").lower()
    if ssh_root == "yes" and ssh_password == "yes":
        add("high", "SSH: Root-Login mit Passwort möglich", "PermitRootLogin=yes, PasswordAuthentication=yes")
    elif ssh_root == "yes":
        add("medium", "SSH: Root-Login erlaubt", "PermitRootLogin=yes")
    elif ssh_password == "yes":
        add("medium", "SSH: Passwort-Authentifizierung aktiv", "PasswordAuthentication=yes")

    f2b = (metrics.get("FAIL2BAN_ACTIVE") or "").lower()
    if f2b not in ("active",):
        add("medium", "Fail2ban nicht aktiv", f"Status: {f2b or 'unbekannt'}")

    apt = _to_int(metrics.get("APT_UPGRADABLE"), 0)
    if apt > 0:
        add("low" if apt <= 10 else "medium", "Systemupdates verfügbar", f"{apt} aktualisierbare Pakete")

    disk_pct = _to_int(metrics.get("DISK_PCT"), 0)
    if disk_pct >= 90:
        add("high", "Festplatte fast voll", f"Belegung /: {disk_pct}%")
    elif disk_pct >= 80:
        add("medium", "Festplatte stark belegt", f"Belegung /: {disk_pct}%")
    elif disk_pct >= 75:
        add("low", "Festplatte über 75% belegt", f"Belegung /: {disk_pct}%")

    mem_total = _to_int(metrics.get("MEM_TOTAL_KB"), 0)
    mem_avail = _to_int(metrics.get("MEM_AVAIL_KB"), 0)
    if mem_total > 0:
        avail_pct = round(mem_avail / mem_total * 100, 1)
        if avail_pct < 8:
            add("high", "Wenig freier Arbeitsspeicher", f"Verfügbar: {avail_pct}%")
        elif avail_pct < 15:
            add("medium", "Arbeitsspeicher knapp", f"Verfügbar: {avail_pct}%")

    failed = _to_int(metrics.get("FAILED_UNITS"), 0)
    if failed > 0:
        names = metrics.get("FAILED_NAMES") or ""
        detail = names[:240] if names else f"{failed} Unit(s)"
        add("low", "Fehlgeschlagene Systemd-Dienste", detail)

    if (metrics.get("REBOOT_REQUIRED") or "").lower() == "yes":
        add("low", "Neustart erforderlich", "/var/run/reboot-required ist gesetzt")

    uid0_extra = (metrics.get("UID0_EXTRA") or "").strip()
    if uid0_extra:
        add("critical", "Zusätzliche UID-0-Benutzer", uid0_extra)

    empty_pw = _to_int(metrics.get("EMPTY_PASSWORDS"), 0)
    if empty_pw > 0:
        add("critical", "Konten ohne Passwort", f"{empty_pw} Konto/Konten mit leerem Passwortfeld")

    if (metrics.get("LD_PRELOAD_EXISTS") or "").lower() == "yes":
        add("critical", "/etc/ld.so.preload vorhanden", "Mögliche Library-Injection")

    world_writable = _to_int(metrics.get("ROOT_WORLD_WRITABLE"), 0)
    if world_writable > 0:
        add(
            "medium",
            "Weltweit beschreibbare Dateien in /root",
            metrics.get("ROOT_WORLD_WRITABLE_LIST") or f"{world_writable} Datei(en)",
        )

    score = 100
    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for finding in findings:
        severity = finding["severity"]
        counts[severity] = counts.get(severity, 0) + 1
        score -= SEVERITY_WEIGHT.get(severity, 0)
    score = max(0, min(100, score))

    if counts["critical"] > 0 or score < 65:
        grade = "critical"
        label = "Kritisch"
    elif score < 85:
        grade = "warning"
        label = "Achtung"
    else:
        grade = "ok"
        label = "Gut"

    findings.sort(key=lambda f: ["critical", "high", "medium", "low"].index(f["severity"]))
    return {
        "score": score,
        "grade": grade,
        "label": label,
        "findings": findings,
        "counts": counts,
        "generated_at": _utc_iso(),
    }


# ---------------------------------------------------------------------------
# Caching and probing
# ---------------------------------------------------------------------------

def _load_cache(server_id: str) -> dict[str, Any]:
    path = _safe_cache_path(server_id)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(server_id: str, data: dict[str, Any]) -> None:
    _ensure_dirs()
    path = _safe_cache_path(server_id)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _probe_tcp(server: dict[str, Any], timeout: float = 2.0) -> tuple[bool, str]:
    host, port, _ = _parse_url(server.get("url", ""))
    if not host:
        return False, "Ungültige URL"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError as exc:
        return False, str(exc)


def _empty_security(reason: str) -> dict[str, Any] | None:
    return None


def _probe_server(server: dict[str, Any], force_refresh: bool = False) -> dict[str, Any]:
    cached = _load_cache(server["id"])
    now = _now()
    password = _password_for(server)

    online, tcp_error = _probe_tcp(server)
    result: dict[str, Any] = {
        **{k: _public_server(server)[k] for k in ("id", "name", "host", "url", "local", "enabled", "tags", "source")},
        "has_password": bool(password),
        "online": online,
        "opencode_reachable": False,
        "opencode_authenticated": False,
        "opencode_version": None,
        "hostname": None,
        "metrics": None,
        "security": None,
        "state": "offline",
        "state_label": "Nicht erreichbar",
        "error": None if online else (tcp_error or "TCP-Verbindung fehlgeschlagen"),
        "last_probe": _utc_iso(),
    }

    if not online:
        if cached.get("info"):
            result.update({k: cached["info"].get(k) for k in ("opencode_version", "hostname", "opencode_authenticated")})
        return result

    info = _opencode_http(server, "GET", "/api/info", timeout=6.0, use_auth=bool(password))
    result["opencode_reachable"] = info["status"] in (200, 401, 403)
    if info["status"] == 200 and isinstance(info.get("json"), dict):
        info_json = info["json"]
        result["opencode_authenticated"] = True
        result["opencode_version"] = info_json.get("version")
        result["hostname"] = info_json.get("hostname")
        result["state"] = "online"
        result["state_label"] = "Online"
    elif info["status"] in (401, 403):
        result["state"] = "auth_required" if not password else "auth_failed"
        result["state_label"] = "Passwort erforderlich" if not password else "Passwort ungültig"
        result["error"] = "OpenCode-Passwort erforderlich" if not password else "OpenCode-Passwort ungültig"
        if cached.get("info"):
            result.update({k: cached["info"].get(k) for k in ("opencode_version", "hostname")})
        return result
    else:
        result["state"] = "error"
        result["state_label"] = "OpenCode-Fehler"
        result["error"] = info.get("error") or f"OpenCode HTTP {info['status']}"
        return result

    # authenticated: refresh status/security from cache or via collector
    cache_ts = float(cached.get("ts") or 0)
    cache_age = now - cache_ts
    need_status = force_refresh or cache_age > STATUS_CACHE_TTL or not cached.get("info")
    need_security = force_refresh or cache_age > SECURITY_CACHE_TTL or not cached.get("security")

    if need_status or need_security:
        shell_res = _run_shell(server, COLLECT_SCRIPT, SHELL_TIMEOUT_MS)
        if not shell_res.get("ok") and server.get("local"):
            # Fallback für den lokalen Server, falls die OpenCode-Shell gerade nicht verfügbar ist
            try:
                proc = subprocess.run(
                    ["bash", "-c", COLLECT_SCRIPT],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                shell_res = {"ok": proc.returncode == 0, "output": proc.stdout, "error": proc.stderr[:300]}
            except (OSError, subprocess.SubprocessError) as exc:
                shell_res = {"ok": False, "output": "", "error": str(exc)}

        if shell_res.get("ok"):
            metrics = _parse_collector(shell_res.get("output") or "")
            security = _build_security(metrics)
            cached = {
                "ts": now,
                "info": {
                    "opencode_version": result["opencode_version"],
                    "hostname": result["hostname"],
                    "opencode_authenticated": True,
                },
                "metrics": metrics,
                "security": security,
            }
            _save_cache(server["id"], cached)
        else:
            if cached.get("security"):
                result["error"] = "Statusabfrage fehlgeschlagen – letzter Stand wird angezeigt"
                result["metrics"] = cached.get("metrics")
                result["security"] = cached.get("security")
            else:
                result["error"] = shell_res.get("error") or "Statusabfrage fehlgeschlagen"
    else:
        cached = cached or {}

    if cached.get("metrics") is not None:
        result["metrics"] = cached.get("metrics")
    if cached.get("security"):
        result["security"] = cached.get("security")
        sec = cached["security"]
        result["security_summary"] = {
            "score": sec.get("score"),
            "grade": sec.get("grade"),
            "label": sec.get("label"),
            "counts": sec.get("counts"),
            "findings": len(sec.get("findings") or []),
        }
    return result


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class ServerCreate(BaseModel):
    name: str
    host: str
    url: Optional[str] = None
    password: Optional[str] = None
    tags: Optional[list[str]] = None


class PasswordUpdate(BaseModel):
    password: str


class SessionCreate(BaseModel):
    title: Optional[str] = None


class MessageCreate(BaseModel):
    text: str


# ---------------------------------------------------------------------------
# Inventory endpoints
# ---------------------------------------------------------------------------

@router.get("/servers")
def list_servers() -> dict[str, Any]:
    servers = _get_servers_ensured()
    return {
        "servers": [_public_server(s) for s in sorted(servers.values(), key=lambda x: (not x.get("local"), x.get("name", "")))],
        "generated_at": _utc_iso(),
    }


@router.post("/servers")
def create_server(req: ServerCreate) -> dict[str, Any]:
    name = req.name.strip()
    host = req.host.strip()
    if not name or not host:
        raise HTTPException(status_code=400, detail="Name und Host sind erforderlich")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,255}", host):
        raise HTTPException(status_code=400, detail="Ungültiger Host")
    url = (req.url or f"http://{host}:49374").strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Ungültige OpenCode-URL")

    servers = _get_servers_ensured()
    base = _slugify(name)
    sid = base
    idx = 2
    while sid in servers:
        sid = f"{base}-{idx}"
        idx += 1
    servers[sid] = {
        "id": sid,
        "name": name,
        "host": host,
        "url": url,
        "local": False,
        "enabled": True,
        "tags": req.tags or ["manual"],
        "opencode_password": req.password or "",
        "source": "manual",
        "added_at": _utc_iso(),
    }
    _save_servers(servers)
    return {"server": _public_server(servers[sid]), "success": True}


@router.delete("/servers/{server_id}")
def delete_server(server_id: str) -> dict[str, Any]:
    servers = _get_servers_ensured()
    if server_id not in servers:
        raise HTTPException(status_code=404, detail="Server nicht gefunden")
    if servers[server_id].get("local"):
        raise HTTPException(status_code=400, detail="Der lokale Server kann nicht entfernt werden")
    del servers[server_id]
    _save_servers(servers)
    path = _safe_cache_path(server_id)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return {"success": True}


@router.post("/servers/{server_id}/password")
def set_server_password(server_id: str, req: PasswordUpdate) -> dict[str, Any]:
    servers = _get_servers_ensured()
    server = servers.get(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server nicht gefunden")
    server["opencode_password"] = req.password
    _save_servers(servers)
    path = _safe_cache_path(server_id)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    result = _probe_server(server, force_refresh=True)
    return {"success": True, "server": result}


@router.post("/servers/{server_id}/probe")
def probe_server(server_id: str) -> dict[str, Any]:
    servers = _get_servers_ensured()
    server = servers.get(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server nicht gefunden")
    return {"server": _probe_server(server, force_refresh=True)}


@router.get("/overview")
def fleet_overview(refresh: bool = False) -> dict[str, Any]:
    servers = _get_servers_ensured()
    active = [s for s in servers.values() if s.get("enabled", True)]
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(active)))) as pool:
        futures = [pool.submit(_probe_server, s, refresh) for s in active]
        for future in futures:
            try:
                results.append(future.result())
            except Exception as exc:  # pragma: no cover - defensive
                results.append({"state": "error", "error": str(exc)})

    results.sort(key=lambda s: (not s.get("local", False), (s.get("name") or "").lower()))
    online = sum(1 for r in results if r.get("online"))
    authenticated = sum(1 for r in results if r.get("opencode_authenticated"))
    auth_required = sum(1 for r in results if r.get("state") == "auth_required")
    scores = [r["security"]["score"] for r in results if isinstance(r.get("security"), dict)]
    severity_totals = {"critical": 0, "high": 0, "medium": 0, "low": 0}
    for r in results:
        sec = r.get("security")
        if isinstance(sec, dict):
            for sev, count in (sec.get("counts") or {}).items():
                severity_totals[sev] = severity_totals.get(sev, 0) + int(count)
    return {
        "servers": results,
        "summary": {
            "total": len(results),
            "online": online,
            "authenticated": authenticated,
            "auth_required": auth_required,
            "avg_security_score": round(sum(scores) / len(scores), 1) if scores else None,
            "severity_totals": severity_totals,
        },
        "generated_at": _utc_iso(),
    }


# ---------------------------------------------------------------------------
# OpenCode session proxy
# ---------------------------------------------------------------------------

def _server_for_opencode(server_id: str) -> dict[str, Any]:
    servers = _get_servers_ensured()
    server = servers.get(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server nicht gefunden")
    if not _password_for(server):
        raise HTTPException(status_code=400, detail="Für diesen Server ist kein OpenCode-Passwort hinterlegt")
    return server


def _ensure_opencode_ok(resp: dict[str, Any], action: str) -> Any:
    status = resp.get("status")
    if status == 200 and resp.get("json") is not None:
        return resp["json"]
    if status == 401:
        raise HTTPException(status_code=401, detail="OpenCode lehnt das gespeicherte Passwort ab")
    if status == 0:
        raise HTTPException(status_code=503, detail=f"Server nicht erreichbar: {resp.get('error') or 'Verbindungsfehler'}")
    raise HTTPException(status_code=502, detail=f"OpenCode-Fehler bei {action}: HTTP {status}")


@router.get("/servers/{server_id}/sessions")
def list_server_sessions(server_id: str) -> dict[str, Any]:
    server = _server_for_opencode(server_id)
    resp = _opencode_http(server, "GET", "/api/session?limit=50", timeout=12.0)
    payload = _ensure_opencode_ok(resp, "Session-Liste")
    data = payload.get("data") if isinstance(payload, dict) else None
    sessions = data if isinstance(data, list) else []
    return {"sessions": sessions, "server_id": server_id}


@router.post("/servers/{server_id}/sessions")
def create_server_session(server_id: str, req: SessionCreate) -> dict[str, Any]:
    server = _server_for_opencode(server_id)
    title = (req.title or f"Fleet: {server.get('name') or server_id}").strip()[:120]
    resp = _opencode_http(server, "POST", "/api/session", {"title": title}, timeout=15.0)
    payload = _ensure_opencode_ok(resp, "Session-Erstellung")
    data = payload.get("data") if isinstance(payload, dict) else None
    return {"session": data or payload, "server_id": server_id}


@router.get("/servers/{server_id}/sessions/{session_id}/messages")
def get_session_messages(server_id: str, session_id: str, limit: int = 100) -> dict[str, Any]:
    if not _session_id_valid(session_id):
        raise HTTPException(status_code=400, detail="Ungültige Session-ID")
    server = _server_for_opencode(server_id)
    limit = max(1, min(200, int(limit)))
    resp = _opencode_http(
        server,
        "GET",
        f"/api/session/{urllib.parse.quote(session_id)}/message?limit={limit}",
        timeout=15.0,
    )
    payload = _ensure_opencode_ok(resp, "Nachrichten")
    data = payload.get("data") if isinstance(payload, dict) else None
    messages = data if isinstance(data, list) else []
    return {"messages": messages, "server_id": server_id, "session_id": session_id}


@router.post("/servers/{server_id}/sessions/{session_id}/messages")
def send_session_message(server_id: str, session_id: str, req: MessageCreate) -> dict[str, Any]:
    if not _session_id_valid(session_id):
        raise HTTPException(status_code=400, detail="Ungültige Session-ID")
    text = req.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Nachricht ist leer")
    if len(text) > 20000:
        raise HTTPException(status_code=400, detail="Nachricht ist zu lang")
    server = _server_for_opencode(server_id)
    resp = _opencode_http(
        server,
        "POST",
        f"/api/session/{urllib.parse.quote(session_id)}/prompt",
        {"text": text},
        timeout=20.0,
    )
    payload = _ensure_opencode_ok(resp, "Nachricht senden")
    return {"success": True, "result": payload}


@router.post("/servers/{server_id}/sessions/{session_id}/interrupt")
def interrupt_session(server_id: str, session_id: str) -> dict[str, Any]:
    if not _session_id_valid(session_id):
        raise HTTPException(status_code=400, detail="Ungültige Session-ID")
    server = _server_for_opencode(server_id)
    resp = _opencode_http(
        server,
        "POST",
        f"/api/session/{urllib.parse.quote(session_id)}/interrupt",
        {},
        timeout=10.0,
    )
    if resp["status"] not in (200, 204):
        _ensure_opencode_ok(resp, "Session-Unterbrechung")
    return {"success": True}


@router.delete("/servers/{server_id}/sessions/{session_id}")
def delete_session(server_id: str, session_id: str) -> dict[str, Any]:
    if not _session_id_valid(session_id):
        raise HTTPException(status_code=400, detail="Ungültige Session-ID")
    server = _server_for_opencode(server_id)
    resp = _opencode_http(
        server,
        "DELETE",
        f"/api/session/{urllib.parse.quote(session_id)}",
        timeout=10.0,
    )
    if resp["status"] not in (200, 204):
        _ensure_opencode_ok(resp, "Session löschen")
    return {"success": True}
