"""Normalise raw Cowrie / OpenCanary log records into one event shape. Pure functions."""
import ipaddress
import re
from datetime import datetime, timedelta, timezone

# Cowrie session plumbing: no attacker intent, not stored.
COWRIE_SKIP = {
    "cowrie.session.connect", "cowrie.session.params", "cowrie.session.closed",
    "cowrie.client.kex", "cowrie.client.lex", "cowrie.client.size", "cowrie.client.var",
    "cowrie.client.fingerprint", "cowrie.client.version", "cowrie.log.closed",
    "cowrie.direct-tcpip.request", "cowrie.direct-tcpip.data", "cowrie.direct-tcpip.ja4h",
}

OPENCANARY_LOGTYPES: dict[int, tuple[str, str]] = {
    2000: ("opencanary.ftp.login", "ftp"),
    3000: ("opencanary.http.request", "http"),   # page hit
    3001: ("opencanary.http.request", "http"),   # credential POST
    4000: ("opencanary.http_proxy.request", "http"),
    4002: ("opencanary.ssh.login", "ssh"),
    6001: ("opencanary.telnet.login", "telnet"),
    8001: ("opencanary.mysql.login", "mysql"),
    9001: ("opencanary.mssql.login", "mssql"),
    13001: ("opencanary.rdp.login", "rdp"),
    17001: ("opencanary.redis.command", "redis"),
}

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_EVENT_TYPE_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
_MAX_FIELD = 1000
_MAX_CLOCK_SKEW = timedelta(minutes=5)


def _clean_ip(value) -> str | None:
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError:
        return None


def _text(value) -> str | None:
    if value is None:
        return None
    s = str(value)
    return s[:_MAX_FIELD] if s else None


def _event_time(parsed: datetime | None, now: datetime) -> datetime:
    """Sensor time if plausible, else ingest time. Future timestamps (bad clocks) are clamped."""
    if parsed is None:
        return now
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    if parsed > now + _MAX_CLOCK_SKEW:
        return now
    return parsed


def _parse_iso(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_opencanary_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _event(ts, src_ip, event_type, protocol, honeypot, software, **fields) -> dict:
    return {
        "ts": ts,
        "src_ip": src_ip,
        "event_type": event_type,
        "protocol": protocol,
        "honeypot": _text(honeypot) or "unknown",
        "software": software,
        "username": _text(fields.get("username")),
        "password": _text(fields.get("password")),
        "command": _text(fields.get("command")),
        "path": _text(fields.get("path")),
        "duration": fields.get("duration") if isinstance(fields.get("duration"), (int, float)) else None,
    }


def normalize(raw: dict, now: datetime) -> dict | None:
    """Return a normalised event, or None if the record is noise or malformed."""
    if not isinstance(raw, dict):
        return None
    if "logtype" in raw:
        return _opencanary(raw, now)
    return _cowrie(raw, now)


def _cowrie(raw: dict, now: datetime) -> dict | None:
    event_type = raw.get("eventid")
    if not isinstance(event_type, str) or event_type in COWRIE_SKIP or not _EVENT_TYPE_RE.match(event_type):
        return None
    src_ip = _clean_ip(raw.get("src_ip"))
    if not src_ip:
        return None
    return _event(
        _event_time(_parse_iso(raw.get("timestamp")), now),
        src_ip, event_type, raw.get("protocol") or "ssh", raw.get("honeypot_host"), "cowrie",
        username=raw.get("username"), password=raw.get("password"),
        command=raw.get("input"), duration=raw.get("duration"),
    )


def _opencanary(raw: dict, now: datetime) -> dict | None:
    mapped = OPENCANARY_LOGTYPES.get(raw.get("logtype"))
    if not mapped:
        return None  # startup messages, port scans and other logtypes we don't model
    event_type, protocol = mapped
    src_ip = _clean_ip(raw.get("src_host"))
    if not src_ip:
        return None
    logdata = raw.get("logdata") if isinstance(raw.get("logdata"), dict) else {}
    return _event(
        _event_time(_parse_opencanary_time(raw.get("utc_time")), now),
        src_ip, event_type, protocol, raw.get("honeypot_host"), "opencanary",
        username=logdata.get("USERNAME") or logdata.get("USER"),
        password=logdata.get("PASSWORD"),
        path=logdata.get("PATH") if protocol == "http" else None,
        command=(logdata.get("CMD") or logdata.get("COMMAND")) if protocol == "redis" else None,
    )


def mongo_key(value: str) -> str:
    """Make a string safe to use as a MongoDB field name."""
    return value.replace(".", "|").lstrip("$") or "_"
