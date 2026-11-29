"""Threat intelligence: IP reputation feeds (OTX, Feodo, AbuseIPDB blacklist) and
per-IP lookups (AbuseIPDB check/report, Shodan host).

Each feed is kept in its own set so refreshing one never wipes another, and the
rate-limited AbuseIPDB blacklist is persisted so it survives restarts.
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx

import config

logger = logging.getLogger(__name__)

OTX_BASE = "https://otx.alienvault.com/api/v1"
ABUSEIPDB_BASE = "https://api.abuseipdb.com/api/v2"
SHODAN_BASE = "https://api.shodan.io"
FEODO_URL = "https://feodotracker.abuse.ch/downloads/ipblocklist.txt"

FEED_REFRESH_S = 300
OTX_FULL_RELOAD_S = 24 * 3600
BLACKLIST_MIN_INTERVAL = timedelta(hours=8)  # free plan: 5 blacklist calls/day

ABUSE_TTL = timedelta(hours=24)
SHODAN_TTL = timedelta(days=30)
REPORT_INTERVAL = timedelta(hours=24)
ABUSE_THREAT_SCORE = 50
REPORTABLE_TYPES = {"cowrie.login.failed", "cowrie.login.success", "cowrie.command.input"}

_http: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    global _http
    if _http is None:
        _http = httpx.AsyncClient(timeout=15, headers={"User-Agent": "threatmap"})
    return _http


async def close_http():
    global _http
    if _http is not None:
        await _http.aclose()
        _http = None


# ---------------------------------------------------------------------------
# Feeds
# ---------------------------------------------------------------------------

class ThreatFeeds:
    def __init__(self):
        self.otx: dict[str, str] = {}      # ip -> pulse name
        self.feodo: set[str] = set()
        self.blacklist: set[str] = set()
        self.updated: dict[str, datetime] = {}

    def lookup(self, ip: str) -> str | None:
        if ip in self.otx:
            return self.otx[ip]
        if ip in self.feodo:
            return "Feodo Tracker"
        if ip in self.blacklist:
            return "AbuseIPDB Blacklist"
        return None

    def replace_otx(self, ips: dict[str, str]):
        self.otx = ips
        self.updated["otx"] = _now()

    def merge_otx(self, ips: dict[str, str]):
        for ip, name in ips.items():
            self.otx.setdefault(ip, name)
        self.updated["otx"] = _now()

    def replace_feodo(self, ips: set[str]):
        self.feodo = ips
        self.updated["feodo"] = _now()

    def replace_blacklist(self, ips: set[str], fetched_at: datetime):
        self.blacklist = ips
        self.updated["blacklist"] = fetched_at

    def status(self) -> dict:
        return {
            "otx": {"ips": len(self.otx), "updated": self.updated.get("otx")},
            "feodo": {"ips": len(self.feodo), "updated": self.updated.get("feodo")},
            "abuseipdb_blacklist": {"ips": len(self.blacklist), "updated": self.updated.get("blacklist")},
        }


feeds = ThreatFeeds()


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _fetch_otx(since: datetime | None) -> dict[str, str] | None:
    if not config.OTX_API_KEY:
        return None
    ips: dict[str, str] = {}
    params: dict | None = {"limit": 50}
    if since:
        params["modified_since"] = since.strftime("%Y-%m-%dT%H:%M:%S")
    url: str | None = f"{OTX_BASE}/pulses/subscribed"
    pages = 0
    while url and pages < 40:
        # OTX's subscribed-pulses endpoint is sometimes slow on its side; 15 s (client default) timed out
        r = await http().get(url, headers={"X-OTX-API-KEY": config.OTX_API_KEY}, params=params, timeout=60)
        if r.status_code != 200:
            logger.warning("OTX HTTP %s", r.status_code)
            return None if pages == 0 else ips
        data = r.json()
        for pulse in data.get("results", []):
            name = pulse.get("name") or "OTX"
            for ind in pulse.get("indicators", []):
                if ind.get("type") == "IPv4" and ind.get("indicator"):
                    ips.setdefault(ind["indicator"], name)
        url, params, pages = data.get("next"), None, pages + 1
    return ips


async def _fetch_feodo() -> set[str] | None:
    r = await http().get(FEODO_URL)
    if r.status_code != 200:
        logger.warning("Feodo HTTP %s", r.status_code)
        return None
    return {ln.strip() for ln in r.text.splitlines() if ln.strip() and not ln.startswith("#")}


async def _refresh_blacklist(db, force: bool = False):
    """Load the persisted blacklist; fetch a new one if it is older than the minimum interval."""
    doc = await db.meta.find_one({"_id": "abuseipdb_blacklist"})
    if doc:
        feeds.replace_blacklist(set(doc.get("ips", [])), doc["fetched_at"])
    if not config.ABUSEIPDB_API_KEY:
        return
    if doc and not force and _now() - doc["fetched_at"] < BLACKLIST_MIN_INTERVAL:
        return
    r = await http().get(
        f"{ABUSEIPDB_BASE}/blacklist",
        headers={"Key": config.ABUSEIPDB_API_KEY, "Accept": "text/plain"},
        params={"confidenceMinimum": 90},
        timeout=60,
    )
    if r.status_code != 200:
        logger.warning("AbuseIPDB blacklist HTTP %s", r.status_code)
        return
    ips = {ln.strip() for ln in r.text.splitlines() if ln.strip()}
    fetched_at = _now()
    feeds.replace_blacklist(ips, fetched_at)
    await db.meta.update_one(
        {"_id": "abuseipdb_blacklist"},
        {"$set": {"ips": sorted(ips), "fetched_at": fetched_at}},
        upsert=True,
    )
    logger.info("AbuseIPDB blacklist refreshed: %d IPs", len(ips))


async def run_feed_poller(db):
    """Keep all feeds fresh. Each step fails independently and keeps the last good data."""
    last_full_otx = 0.0
    last_otx_fetch: datetime | None = None
    while True:
        try:
            await _refresh_blacklist(db)
        except Exception as e:
            logger.warning("Blacklist refresh failed: %r", e)

        try:
            if time.monotonic() - last_full_otx > OTX_FULL_RELOAD_S or last_otx_fetch is None:
                started = _now()
                ips = await _fetch_otx(None)
                if ips is not None:
                    feeds.replace_otx(ips)
                    last_full_otx, last_otx_fetch = time.monotonic(), started
                    logger.info("OTX full load: %d IPs", len(ips))
            else:
                started = _now()
                ips = await _fetch_otx(last_otx_fetch - timedelta(minutes=2))
                if ips is not None:
                    feeds.merge_otx(ips)
                    last_otx_fetch = started
        except Exception as e:
            logger.warning("OTX refresh failed: %r", e)

        try:
            ips = await _fetch_feodo()
            if ips is not None:
                feeds.replace_feodo(ips)
        except Exception as e:
            logger.warning("Feodo refresh failed: %r", e)

        await asyncio.sleep(FEED_REFRESH_S)


# ---------------------------------------------------------------------------
# Per-IP lookups
# ---------------------------------------------------------------------------

class RateGate:
    """Stops calling an API after it says we are over quota, until it says we can retry."""

    def __init__(self, name: str):
        self.name = name
        self.blocked_until = 0.0
        self.calls = 0
        self.errors = 0

    def open(self) -> bool:
        return time.time() >= self.blocked_until

    def block(self, response: httpx.Response, default_s: int):
        retry = response.headers.get("Retry-After")
        delay = int(retry) if retry and retry.isdigit() else default_s
        self.blocked_until = time.time() + delay
        logger.warning("%s rate-limited, pausing for %ds", self.name, delay)

    def status(self) -> dict:
        blocked = self.blocked_until > time.time()
        return {
            "calls": self.calls,
            "errors": self.errors,
            "blocked_until": datetime.fromtimestamp(self.blocked_until, timezone.utc) if blocked else None,
        }


abuse_gate = RateGate("AbuseIPDB")
shodan_gate = RateGate("Shodan")
report_gate = RateGate("AbuseIPDB report")
_shodan_lock = asyncio.Lock()
_shodan_last_call = 0.0


async def abuseipdb_check(ip: str) -> dict | None:
    """Returns reputation data, or None if unavailable (no key, rate-limited, error)."""
    if not config.ABUSEIPDB_API_KEY or not abuse_gate.open():
        return None
    abuse_gate.calls += 1
    try:
        r = await http().get(
            f"{ABUSEIPDB_BASE}/check",
            headers={"Key": config.ABUSEIPDB_API_KEY, "Accept": "application/json"},
            params={"ipAddress": ip, "maxAgeInDays": 90},
        )
    except httpx.HTTPError as e:
        abuse_gate.errors += 1
        logger.warning("AbuseIPDB check failed for %s: %s", ip, e)
        return None
    if r.status_code == 429:
        abuse_gate.block(r, 3600)
        return None
    if r.status_code != 200:
        abuse_gate.errors += 1
        return None
    d = r.json().get("data", {})
    return {
        "score": d.get("abuseConfidenceScore", 0),
        "total_reports": d.get("totalReports", 0),
        "distinct_users": d.get("numDistinctUsers", 0),
        "last_reported": d.get("lastReportedAt"),
        "isp": d.get("isp"),
        "usage_type": d.get("usageType"),
        "is_tor": d.get("isTor", False),
    }


async def shodan_host(ip: str) -> dict | None:
    """Returns Shodan host data ({} if Shodan has no record), or None if unavailable."""
    global _shodan_last_call
    if not config.SHODAN_API_KEY or not shodan_gate.open():
        return None
    async with _shodan_lock:  # Shodan allows ~1 request/second
        wait = 1.1 - (time.monotonic() - _shodan_last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _shodan_last_call = time.monotonic()
        shodan_gate.calls += 1
        try:
            r = await http().get(f"{SHODAN_BASE}/shodan/host/{ip}", params={"key": config.SHODAN_API_KEY})
        except httpx.HTTPError as e:
            shodan_gate.errors += 1
            logger.warning("Shodan lookup failed for %s: %s", ip, e)
            return None
    if r.status_code == 404:
        return {}
    if r.status_code == 429:
        shodan_gate.block(r, 600)
        return None
    if r.status_code != 200:
        shodan_gate.errors += 1
        return None
    return parse_shodan(r.json())


def parse_shodan(d: dict) -> dict:
    banners, titles, cns = [], [], []
    for svc in d.get("data") or []:
        product, version = svc.get("product"), svc.get("version")
        if product:
            label = f"{product} {version}" if version else product
            if label not in banners:
                banners.append(label)
        title = ((svc.get("http") or {}).get("title") or "").strip()
        if title and title not in titles:
            titles.append(title)
        cn = (((svc.get("ssl") or {}).get("cert") or {}).get("subject") or {}).get("CN")
        if cn and cn not in cns:
            cns.append(cn)
    vulns = d.get("vulns")
    return {
        "ports": sorted(d.get("ports") or []),
        "tags": d.get("tags") or [],
        "vulns": sorted(vulns.keys() if isinstance(vulns, dict) else (vulns or [])),
        "org": d.get("org"),
        "asn": d.get("asn"),
        "hostnames": d.get("hostnames") or [],
        "domains": d.get("domains") or [],
        "os": d.get("os"),
        "last_update": d.get("last_update"),
        "banners": banners[:5],
        "http_titles": titles[:3],
        "ssl_cns": cns[:3],
    }


async def abuseipdb_report(ip: str, event_type: str) -> bool:
    if not (config.ABUSEIPDB_API_KEY and config.ABUSEIPDB_REPORT) or not report_gate.open():
        return False
    if event_type == "cowrie.command.input":
        categories, comment = "22", "SSH intrusion: commands executed in honeypot"
    elif event_type == "cowrie.login.success":
        categories, comment = "22", "SSH unauthorized login to honeypot"
    else:
        categories, comment = "18,22", "SSH brute-force against honeypot"
    report_gate.calls += 1
    try:
        r = await http().post(
            f"{ABUSEIPDB_BASE}/report",
            headers={"Key": config.ABUSEIPDB_API_KEY, "Accept": "application/json"},
            data={"ip": ip, "categories": categories, "comment": comment},
        )
    except httpx.HTTPError as e:
        report_gate.errors += 1
        logger.warning("AbuseIPDB report failed for %s: %s", ip, e)
        return False
    if r.status_code == 429:
        report_gate.block(r, 3600)
        return False
    if r.status_code != 200:
        report_gate.errors += 1
        return False
    return True


def status() -> dict:
    return {
        "feeds": feeds.status(),
        "abuseipdb": abuse_gate.status(),
        "abuseipdb_reports": report_gate.status(),
        "shodan": shodan_gate.status(),
    }
