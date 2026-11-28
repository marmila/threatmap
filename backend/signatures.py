"""Technique / exploit signatures matched against attacker input.

Labels are used as MongoDB field names (attackers.techniques.<label>) and must not
contain '.' or start with '$' — enforced by tests.
"""
import re

# (label, cve, tier, fields, pattern). First match wins, so specific exploits go first.
_SIGNATURES = [
    # Exploit tier: unambiguous payloads for a specific CVE.
    ("Log4Shell", "CVE-2021-44228", "cve", ("path", "command"), r"\$\{jndi:"),
    ("Shellshock", "CVE-2014-6271", "cve", ("path", "command"), r"\(\)\s*\{\s*:;\s*\};"),
    ("PHPUnit RCE", "CVE-2017-9841", "cve", ("path",), r"/vendor/phpunit/phpunit/src/Util/PHP/eval-stdin\.php"),
    # Technique tier.
    ("PHP remote file include", None, "technique", ("path",), r"\.php\?[a-z0-9_]+=https?://"),
    ("SSH key injection", None, "technique", ("command",), r"authorized_keys"),
    ("SSH dir unlock (chattr)", None, "technique", ("command",), r"chattr\s+-[ia]+\s+\S*\.ssh"),
    ("mdrfckr botnet", None, "technique", ("command",), r"mdrfckr"),
    ("System recon", None, "technique", ("command",), r"/proc/(meminfo|cpuinfo|version|uptime)"),
    ("OS fingerprinting", None, "technique", ("command",), r"\buname\s+-[a-z]+"),
    ("Shell liveness check", None, "technique", ("command",), r"^echo\s+ok$"),
    ("Redis MGLNDD scanner", None, "technique", ("command",), r"^MGLNDD_"),
    ("Redis RCE attempt", None, "technique", ("command",), r"\b(CONFIG\s+SET|SLAVEOF|REPLICAOF|MODULE\s+LOAD)\b"),
    ("WordPress brute force", None, "technique", ("path",), r"/wp-login\.php|/xmlrpc\.php"),
    ("Sensitive file exposure", None, "technique", ("path",), r"/\.git/|/\.env$|/\.htaccess|/\.htpasswd"),
    ("Spring Actuator scan", None, "technique", ("path",), r"/actuator(/|$)"),
    ("DB admin panel scan", None, "technique", ("path",), r"/(phpmyadmin|pma|adminer)"),
    ("CGI scanner", None, "technique", ("path",), r"/cgi-bin/"),
    ("SQL injection probe", None, "technique", ("path", "command"), r"(union\s+select|\bor\s+1=1|'--)"),
    ("XSS probe", None, "technique", ("path", "command"), r"(<script|javascript:|onerror=)"),
]

SIGNATURES = [
    {"label": label, "cve": cve, "tier": tier, "fields": fields, "re": re.compile(pattern, re.IGNORECASE)}
    for label, cve, tier, fields, pattern in _SIGNATURES
]

# Fallback when no payload signature matches: what the event itself tells us.
EVENT_TYPE_TECHNIQUES = {
    "cowrie.login.failed": "SSH brute force",
    "cowrie.login.success": "SSH login accepted",
    "cowrie.command.input": "SSH command execution",
    "cowrie.command.failed": "SSH command execution",
    "opencanary.ssh.login": "SSH brute force",
    "opencanary.telnet.login": "Telnet brute force",
    "opencanary.ftp.login": "FTP brute force",
    "opencanary.mysql.login": "MySQL brute force",
    "opencanary.mssql.login": "MSSQL brute force",
    "opencanary.rdp.login": "RDP brute force",
    "opencanary.http.request": "HTTP scan",
    "opencanary.redis.command": "Redis probe",
}

# Labels written by earlier versions -> current label (used by the migration).
RENAMED_LABELS = {
    "PHP remote include": "PHP remote file include",
    "C2 beacon check": "Shell liveness check",
    "SSH credential compromise": "SSH login accepted",
}

TECHNIQUE_META = {s["label"]: {"cve": s["cve"], "tier": s["tier"]} for s in SIGNATURES}
for _label in EVENT_TYPE_TECHNIQUES.values():
    TECHNIQUE_META.setdefault(_label, {"cve": None, "tier": "technique"})


def match_technique(event_type: str, path: str | None, command: str | None) -> dict | None:
    values = {"path": path, "command": command}
    for sig in SIGNATURES:
        for field in sig["fields"]:
            value = values.get(field)
            if value and sig["re"].search(value):
                return {"label": sig["label"], "cve": sig["cve"], "tier": sig["tier"]}
    label = EVENT_TYPE_TECHNIQUES.get(event_type)
    return {"label": label, "cve": None, "tier": "technique"} if label else None


def technique_meta(label: str) -> dict:
    return TECHNIQUE_META.get(label, {"cve": None, "tier": "technique"})
