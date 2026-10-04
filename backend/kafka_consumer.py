import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Callable, Awaitable

from geoip import lookup
from otx_poller import is_known_threat, check_abuseipdb, check_shodan, report_to_abuseipdb
from db import get_db

logger = logging.getLogger(__name__)

KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "kafka-kafka-bootstrap.kafka.svc.cluster.local:9092")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "attack-events")
KAFKA_SECURITY_PROTOCOL = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
KAFKA_SASL_MECHANISM = os.getenv("KAFKA_SASL_MECHANISM", "")
KAFKA_USERNAME = os.getenv("KAFKA_USERNAME", "")
KAFKA_PASSWORD = os.getenv("KAFKA_PASSWORD", "")
HOME_LAT = float(os.getenv("HOME_LAT", "45.4654"))
HOME_LON = float(os.getenv("HOME_LON", "9.1859"))
ENRICHMENT_WORKERS = int(os.getenv("ENRICHMENT_WORKERS", "8"))
ENRICHMENT_QUEUE_MAXSIZE = int(os.getenv("ENRICHMENT_QUEUE_MAXSIZE", "500"))

_ip_timestamps: dict[str, list[float]] = {}  # ip -> recent hit timestamps for velocity detection
_ip_check_cache: dict[str, tuple[int, bool, float]] = {}  # ip -> (prev_count, is_multi, expires_at)
_IP_CHECK_TTL = 300.0

_SHA1_RE = re.compile(r'^[0-9a-f]{40}$')

# In-memory counter buffer — flushed to MongoDB every 30s instead of on every insert.
# Prevents write lock contention when 8 workers simultaneously $inc the same 3 docs.
_counter_buf: dict[str, dict[str, int]] = {
    "protocol_counts": {},
    "honeypot_counts": {},
    "event_type_counts": {},
    "org_counts": {},
    "username_counts": {},
    "password_counts": {},
    "new_ip_inc": {},  # {"_": n} — count of first-ever IPs this flush interval
}
# Tracks max last_seen timestamp per protocol and honeypot — flushed alongside counters.
# Lets pipeline_health read two O(1) stats docs instead of scanning 850K+ events.
_last_seen_buf: dict[str, dict[str, datetime]] = {
    "protocol_last_seen": {},
    "honeypot_last_seen": {},
}
_counter_lock = asyncio.Lock()
_COUNTER_FLUSH_INTERVAL = 30.0

VULN_SIGNATURES = [
    # CVE tier — unambiguous exploit payload signatures
    {"pattern": r"\$\{jndi:", "fields": ["path", "command"], "label": "Log4Shell", "cve": "CVE-2021-44228", "tier": "cve"},
    {"pattern": r"\(\)\s*\{\s*:;\s*\};", "fields": ["path", "command"], "label": "Shellshock", "cve": "CVE-2014-6271", "tier": "cve"},
    {"pattern": r"/vendor/phpunit/phpunit/src/Util/PHP/eval-stdin\.php", "fields": ["path"], "label": "PHPUnit RCE", "cve": "CVE-2017-9841", "tier": "cve"},
    {"pattern": r"(?i)\.php\?[a-z0-9_]+=https?://", "fields": ["path"], "label": "PHP remote include", "cve": "CVE-2011-3379", "tier": "cve"},
    # Technique tier — SSH persistence and backdoor
    {"pattern": r"authorized_keys", "fields": ["command"], "label": "SSH key injection", "tier": "technique"},
    {"pattern": r"chattr\s+-[ia]+\s+\.ssh", "fields": ["command"], "label": "SSH dir unlock (chattr)", "tier": "technique"},
    {"pattern": r"mdrfckr", "fields": ["command"], "label": "mdrfckr botnet", "tier": "technique"},
    # Technique tier — system recon (bot fingerprinting scripts)
    {"pattern": r"/proc/(meminfo|cpuinfo|version|uptime)", "fields": ["command"], "label": "System recon", "tier": "technique"},
    {"pattern": r"uname\s+-[a-z\s]+", "fields": ["command"], "label": "OS fingerprinting", "tier": "technique"},
    # Technique tier — C2 and beacon
    {"pattern": r"^echo\s+OK$", "fields": ["command"], "label": "C2 beacon check", "tier": "technique"},
    # Technique tier — Redis scanners
    {"pattern": r"^MGLNDD_", "fields": ["command"], "label": "Redis MGLNDD scanner", "tier": "technique"},
    {"pattern": r"\b(CONFIG\s+GET|CONFIG\s+SET|SLAVEOF|DEBUG\s+SLEEP)\b", "fields": ["command"], "label": "Redis RCE attempt", "tier": "technique"},
    # Technique tier — HTTP scanners
    {"pattern": r"/wp-login\.php|/xmlrpc\.php", "fields": ["path"], "label": "WordPress brute force", "tier": "technique"},
    {"pattern": r"/\.git/|/\.env$|/\.htaccess|/\.htpasswd", "fields": ["path"], "label": "Sensitive file exposure", "tier": "technique"},
    {"pattern": r"/actuator/|/metrics$|/health$|/env$|/dump$", "fields": ["path"], "label": "Spring Actuator scan", "tier": "technique"},
    {"pattern": r"/(phpmyadmin|pma|adminer)", "fields": ["path"], "label": "DB admin panel scan", "tier": "technique"},
    {"pattern": r"/cgi-bin/", "fields": ["path"], "label": "CGI scanner", "tier": "technique"},
    {"pattern": r"(?i)(union\s+select|or\s+1=1|'--)", "fields": ["path", "command"], "label": "SQL injection probe", "tier": "technique"},
    {"pattern": r"(?i)<script|javascript:|onerror=", "fields": ["path", "command"], "label": "XSS probe", "tier": "technique"},
]


_EVENT_TYPE_HINTS: dict[str, dict] = {
    "cowrie.login.failed":      {"label": "SSH brute force", "tier": "technique"},
    "cowrie.login.success":     {"label": "SSH credential compromise", "tier": "technique"},
    "cowrie.command.input":     {"label": "SSH command execution", "tier": "technique"},
    "cowrie.command.failed":    {"label": "SSH command execution", "tier": "technique"},
    "opencanary.mysql.login":   {"label": "MySQL brute force", "tier": "technique"},
    "opencanary.ftp.login":     {"label": "FTP brute force", "tier": "technique"},
    "opencanary.telnet.login":  {"label": "Telnet brute force", "tier": "technique"},
    "opencanary.ssh.login":     {"label": "SSH brute force", "tier": "technique"},
    "opencanary.http.request":  {"label": "HTTP scan", "tier": "technique"},
    "opencanary.redis.command": {"label": "Redis probe", "tier": "technique"},
}


def _match_vuln_hint(path: str | None, command: str | None, password: str | None) -> dict | None:
    candidate = {"path": path, "command": command, "password": password}
    for sig in VULN_SIGNATURES:
        for field in sig["fields"]:
            value = candidate.get(field)
            if value and re.search(sig["pattern"], value, re.IGNORECASE):
                return {"label": sig["label"], "cve": sig.get("cve"), "tier": sig["tier"]}
    return None


_OPENCANARY_LOGTYPES: dict[int, tuple[str, str]] = {
    2000: ("opencanary.ftp.login", "ftp"),
    3000: ("opencanary.http.request", "http"),
    3001: ("opencanary.http.request", "http"),  # 3001=credential POST, 3000=page hit
    4000: ("opencanary.http_proxy.request", "http"),
    4002: ("opencanary.ssh.login", "ssh"),
    6001: ("opencanary.telnet.login", "telnet"),
    8001: ("opencanary.mysql.login", "mysql"),
    9001: ("opencanary.mssql.login", "mssql"),
    13001: ("opencanary.rdp.login", "rdp"),
    17001: ("opencanary.redis.command", "redis"),
}


async def _db_check_ip(ip: str, protocol: str) -> tuple[int, bool]:
    """Returns (prev_event_count, is_multi_protocol).

    Cached for 5 min per IP. For a hot IP (185.166.25.150 has 61k events) the
    COUNT_SCAN takes ~1.5s. Without caching that fires on every packet.

    Thundering herd protection: when the cache entry expires, immediately renew
    the TTL using the stale value before hitting MongoDB. Concurrent workers find
    the renewed entry and return the stale value instead of all going to DB.
    """
    now = time.time()
    cached = _ip_check_cache.get(ip)
    if cached and now < cached[2]:
        return cached[0], cached[1]
    if cached:
        # Optimistically extend TTL so concurrent workers don't pile on MongoDB.
        _ip_check_cache[ip] = (cached[0], cached[1], now + _IP_CHECK_TTL)
    db = get_db()
    prev_count, other_protocols = await asyncio.gather(
        db.events.count_documents({"src_ip": ip}),
        db.events.distinct("protocol", {"src_ip": ip, "protocol": {"$nin": [None, protocol]}}),
    )
    result = (prev_count, len(other_protocols) > 0)
    _ip_check_cache[ip] = (*result, now + _IP_CHECK_TTL)
    return result


def _check_velocity(ip: str) -> bool:
    now = time.time()
    cutoff = now - 60.0
    ts = _ip_timestamps.get(ip, [])
    ts = [t for t in ts if t > cutoff]
    ts.append(now)
    _ip_timestamps[ip] = ts
    return len(ts) > 10

_SKIP_EVENT_TYPES = {
    "cowrie.session.connect",
    "cowrie.session.params",
    "cowrie.session.closed",
    "cowrie.client.kex",
    "cowrie.client.lex",
    "cowrie.client.size",
    "cowrie.client.var",
    "cowrie.client.fingerprint",
    "cowrie.client.version",
    "cowrie.log.closed",
    "cowrie.direct-tcpip.request",
    "cowrie.direct-tcpip.data",
    "cowrie.direct-tcpip.ja4h",
}


async def _cleanup_velocity_cache():
    while True:
        await asyncio.sleep(300)
        now = time.time()
        cutoff = now - 60.0
        stale = [ip for ip, ts in list(_ip_timestamps.items()) if not any(t > cutoff for t in ts)]
        for ip in stale:
            _ip_timestamps.pop(ip, None)
        expired = [ip for ip, entry in list(_ip_check_cache.items()) if now > entry[2]]
        for ip in expired:
            _ip_check_cache.pop(ip, None)


async def start_kafka_consumer(broadcast: Callable[[dict], Awaitable[None]]):
    loop = asyncio.get_event_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=ENRICHMENT_QUEUE_MAXSIZE)

    for _ in range(ENRICHMENT_WORKERS):
        asyncio.create_task(_enrichment_worker(queue, broadcast))
    asyncio.create_task(_cleanup_velocity_cache())
    asyncio.create_task(_flush_counters())

    await loop.run_in_executor(None, _consume_loop, queue, loop)


def _enqueue(loop: asyncio.AbstractEventLoop, queue: asyncio.Queue, raw: dict):
    def _put():
        try:
            queue.put_nowait(raw)
        except asyncio.QueueFull:
            logger.warning("Enrichment queue full, dropping oldest event")
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            queue.put_nowait(raw)
    loop.call_soon_threadsafe(_put)


def _consume_loop(queue: asyncio.Queue, loop: asyncio.AbstractEventLoop):
    from kafka import KafkaConsumer, TopicPartition

    # No group_id — manual partition assignment bypasses the group coordinator.
    # cluster-dual-role-2 has a persistent GroupCoordinatorNotAvailableError that
    # keeps the consumer in a permanent rebalance loop with no partition assignment.
    # Since there is only one consumer instance, group coordination adds no value.
    consumer_kwargs = dict(
        bootstrap_servers=KAFKA_BOOTSTRAP,
        value_deserializer=lambda m: json.loads(m.decode("utf-8")),
        enable_auto_commit=False,
        security_protocol=KAFKA_SECURITY_PROTOCOL,
    )
    if KAFKA_SASL_MECHANISM:
        consumer_kwargs["sasl_mechanism"] = KAFKA_SASL_MECHANISM
        consumer_kwargs["sasl_plain_username"] = KAFKA_USERNAME
        consumer_kwargs["sasl_plain_password"] = KAFKA_PASSWORD

    while True:
        consumer = None
        try:
            consumer = KafkaConsumer(**consumer_kwargs)

            # Retry until topic metadata arrives (broker may be initializing).
            partitions = None
            for _ in range(30):
                partitions = consumer.partitions_for_topic(KAFKA_TOPIC)
                if partitions:
                    break
                time.sleep(1)
            if not partitions:
                raise RuntimeError(f"No partitions found for topic {KAFKA_TOPIC}")

            tps = [TopicPartition(KAFKA_TOPIC, p) for p in sorted(partitions)]
            consumer.assign(tps)
            consumer.seek_to_end(*tps)
            logger.info(f"Kafka consumer started: topic={KAFKA_TOPIC} partitions={sorted(partitions)}")

            for msg in consumer:
                _enqueue(loop, queue, msg.value)
        except Exception as e:
            logger.error(f"Kafka consumer failed: {e}, retrying in 10s")
            if consumer:
                try:
                    consumer.close()
                except Exception:
                    pass
            time.sleep(10)


async def _enrichment_worker(queue: asyncio.Queue, broadcast: Callable):
    while True:
        raw = await queue.get()
        try:
            event = await _enrich(raw)
            if event:
                asyncio.create_task(report_to_abuseipdb(event["src_ip"], event["event_type"]))
                await broadcast(event)
                await _persist(event)
        except Exception as e:
            logger.warning(f"Enrichment failed: {e}")
        finally:
            queue.task_done()


async def _enrich(raw: dict) -> dict | None:
    if "logtype" in raw:
        return await _enrich_opencanary(raw)

    src_ip = raw.get("src_ip")
    if not src_ip:
        return None

    if raw.get("eventid") in _SKIP_EVENT_TYPES:
        return None

    geo = lookup(src_ip)
    if not geo:
        return None

    protocol = raw.get("protocol", "ssh")
    otx_threat, threat_source = is_known_threat(src_ip)
    (abuse_threat, abuse_data), shodan_data, (prev_count, is_multi) = await asyncio.gather(
        check_abuseipdb(src_ip),
        check_shodan(src_ip),
        _db_check_ip(src_ip, protocol),
    )
    is_hot = _check_velocity(src_ip)

    return {
        "timestamp": raw.get("timestamp", datetime.now(timezone.utc).isoformat()),
        "src_ip": src_ip,
        "src_lat": geo["lat"],
        "src_lon": geo["lon"],
        "src_country": geo["country"],
        "src_country_code": geo["country_code"],
        "src_city": geo.get("city"),
        "dst_lat": HOME_LAT,
        "dst_lon": HOME_LON,
        "event_type": raw.get("eventid", "ssh.login"),
        "username": raw.get("username"),
        "password": raw.get("password"),
        "command": raw.get("input"),
        "path": None,
        "duration": raw.get("duration"),
        "honeypot": raw.get("honeypot_host"),
        "protocol": protocol,
        "is_hot": is_hot,
        "known_threat": otx_threat or abuse_threat,
        "threat_source": threat_source if otx_threat else ("AbuseIPDB" if abuse_threat else None),
        "is_returning": prev_count > 0,
        "is_multi": is_multi,
        "previous_count": prev_count,
        "abuse_score": abuse_data.get("score", 0),
        "abuse_total_reports": abuse_data.get("total_reports", 0),
        "abuse_distinct_users": abuse_data.get("distinct_users", 0),
        "abuse_last_reported": abuse_data.get("last_reported"),
        "abuse_isp": abuse_data.get("isp"),
        "abuse_usage_type": abuse_data.get("usage_type"),
        "abuse_is_tor": abuse_data.get("is_tor", False),
        "shodan_ports": shodan_data.get("ports", []),
        "shodan_tags": shodan_data.get("tags", []),
        "shodan_vulns": shodan_data.get("vulns", []),
        "shodan_org": shodan_data.get("org"),
        "shodan_hostnames": shodan_data.get("hostnames", []),
        "shodan_domains": shodan_data.get("domains", []),
        "shodan_os": shodan_data.get("os"),
        "shodan_last_update": shodan_data.get("last_update"),
        "shodan_banners": shodan_data.get("banners", []),
        "shodan_http_titles": shodan_data.get("http_titles", []),
        "shodan_ssl_cns": shodan_data.get("ssl_cns", []),
        "vuln_hint": _match_vuln_hint(None, raw.get("input"), raw.get("password")) or _EVENT_TYPE_HINTS.get(raw.get("eventid", "")),
    }


async def _enrich_opencanary(raw: dict) -> dict | None:
    src_ip = raw.get("src_host", "")
    if not src_ip:
        return None

    logtype = raw.get("logtype")
    event_type, protocol = _OPENCANARY_LOGTYPES.get(logtype, ("opencanary.unknown", "unknown"))

    logdata = raw.get("logdata") or {}
    username = logdata.get("USERNAME") or logdata.get("USER")
    password = logdata.get("PASSWORD")
    path = logdata.get("PATH") if protocol == "http" else None
    command = logdata.get("CMD") or logdata.get("COMMAND") if protocol == "redis" else None

    utc_time = raw.get("utc_time", "")
    try:
        ts = datetime.strptime(utc_time, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=timezone.utc).isoformat()
    except (ValueError, TypeError):
        ts = datetime.now(timezone.utc).isoformat()

    geo = lookup(src_ip)
    if not geo:
        return None

    otx_threat, threat_source = is_known_threat(src_ip)
    (abuse_threat, abuse_data), shodan_data, (prev_count, is_multi) = await asyncio.gather(
        check_abuseipdb(src_ip),
        check_shodan(src_ip),
        _db_check_ip(src_ip, protocol),
    )
    is_hot = _check_velocity(src_ip)

    return {
        "timestamp": ts,
        "src_ip": src_ip,
        "src_lat": geo["lat"],
        "src_lon": geo["lon"],
        "src_country": geo["country"],
        "src_country_code": geo["country_code"],
        "src_city": geo.get("city"),
        "dst_lat": HOME_LAT,
        "dst_lon": HOME_LON,
        "event_type": event_type,
        "username": username,
        "password": password,
        "command": command,
        "path": path,
        "duration": None,
        "honeypot": raw.get("honeypot_host"),
        "protocol": protocol,
        "is_hot": is_hot,
        "known_threat": otx_threat or abuse_threat,
        "threat_source": threat_source if otx_threat else ("AbuseIPDB" if abuse_threat else None),
        "is_returning": prev_count > 0,
        "is_multi": is_multi,
        "previous_count": prev_count,
        "abuse_score": abuse_data.get("score", 0),
        "abuse_total_reports": abuse_data.get("total_reports", 0),
        "abuse_distinct_users": abuse_data.get("distinct_users", 0),
        "abuse_last_reported": abuse_data.get("last_reported"),
        "abuse_isp": abuse_data.get("isp"),
        "abuse_usage_type": abuse_data.get("usage_type"),
        "abuse_is_tor": abuse_data.get("is_tor", False),
        "shodan_ports": shodan_data.get("ports", []),
        "shodan_tags": shodan_data.get("tags", []),
        "shodan_vulns": shodan_data.get("vulns", []),
        "shodan_org": shodan_data.get("org"),
        "shodan_hostnames": shodan_data.get("hostnames", []),
        "shodan_domains": shodan_data.get("domains", []),
        "shodan_os": shodan_data.get("os"),
        "shodan_last_update": shodan_data.get("last_update"),
        "shodan_banners": shodan_data.get("banners", []),
        "shodan_http_titles": shodan_data.get("http_titles", []),
        "shodan_ssl_cns": shodan_data.get("ssl_cns", []),
        "vuln_hint": _match_vuln_hint(path, command, password) or _EVENT_TYPE_HINTS.get(event_type),
    }


def _buffer_counters(event: dict):
    protocol = event.get("protocol") or "unknown"
    honeypot = event.get("honeypot") or "unknown"
    event_type_key = (event.get("event_type") or "unknown").replace(".", "|")
    org = event.get("shodan_org") or event.get("abuse_isp") or None

    buf = _counter_buf
    buf["protocol_counts"][protocol] = buf["protocol_counts"].get(protocol, 0) + 1
    hp = buf["honeypot_counts"].setdefault(honeypot, {})
    hp["total"] = hp.get("total", 0) + 1
    hp[protocol] = hp.get(protocol, 0) + 1
    buf["event_type_counts"][event_type_key] = buf["event_type_counts"].get(event_type_key, 0) + 1
    if org:
        org_key = org.replace(".", "|")
        buf["org_counts"][org_key] = buf["org_counts"].get(org_key, 0) + 1

    now = datetime.now(timezone.utc)
    proto_ls = _last_seen_buf["protocol_last_seen"]
    if protocol not in proto_ls or now > proto_ls[protocol]:
        proto_ls[protocol] = now
    hp_ls = _last_seen_buf["honeypot_last_seen"]
    if honeypot not in hp_ls or now > hp_ls[honeypot]:
        hp_ls[honeypot] = now

    if event.get("previous_count") == 0:
        buf["new_ip_inc"]["_"] = buf["new_ip_inc"].get("_", 0) + 1

    username = event.get("username")
    if username:
        k = username[:200].replace(".", "|")
        buf["username_counts"][k] = buf["username_counts"].get(k, 0) + 1

    password = event.get("password")
    if password and not _SHA1_RE.match(password):
        k = password[:200].replace(".", "|")
        buf["password_counts"][k] = buf["password_counts"].get(k, 0) + 1


async def _flush_counters():
    while True:
        await asyncio.sleep(_COUNTER_FLUSH_INTERVAL)
        async with _counter_lock:
            proto = dict(_counter_buf["protocol_counts"])
            hp = {k: dict(v) for k, v in _counter_buf["honeypot_counts"].items()}
            et = dict(_counter_buf["event_type_counts"])
            org = dict(_counter_buf["org_counts"])
            usernames = dict(_counter_buf["username_counts"])
            passwords = dict(_counter_buf["password_counts"])
            new_ip_inc = _counter_buf["new_ip_inc"].get("_", 0)
            proto_ls = dict(_last_seen_buf["protocol_last_seen"])
            hp_ls = dict(_last_seen_buf["honeypot_last_seen"])
            _counter_buf["protocol_counts"].clear()
            _counter_buf["honeypot_counts"].clear()
            _counter_buf["event_type_counts"].clear()
            _counter_buf["org_counts"].clear()
            _counter_buf["username_counts"].clear()
            _counter_buf["password_counts"].clear()
            _counter_buf["new_ip_inc"].clear()
            _last_seen_buf["protocol_last_seen"].clear()
            _last_seen_buf["honeypot_last_seen"].clear()

        if not any([proto, hp, et, org, usernames, passwords, new_ip_inc, proto_ls, hp_ls]):
            continue

        db = get_db()
        ops = []
        if proto:
            ops.append(db.stats.update_one(
                {"_id": "protocol_counts"},
                {"$inc": {f"counts.{k}": v for k, v in proto.items()}},
                upsert=True,
            ))
        if et:
            ops.append(db.stats.update_one(
                {"_id": "event_type_counts"},
                {"$inc": {f"counts.{k}": v for k, v in et.items()}},
                upsert=True,
            ))
        if org:
            ops.append(db.stats.update_one(
                {"_id": "org_counts"},
                {"$inc": {f"counts.{k}": v for k, v in org.items()}},
                upsert=True,
            ))
        for honeypot_name, counts in hp.items():
            inc = {f"counts.{honeypot_name}.{k}": v for k, v in counts.items()}
            ops.append(db.stats.update_one(
                {"_id": "honeypot_counts"},
                {"$inc": inc},
                upsert=True,
            ))
        if new_ip_inc:
            ops.append(db.stats.update_one(
                {"_id": "unique_ip_count"},
                {"$inc": {"count": new_ip_inc}},
                upsert=True,
            ))
        if usernames:
            ops.append(db.stats.update_one(
                {"_id": "username_counts"},
                {"$inc": {f"counts.{k}": v for k, v in usernames.items()}},
                upsert=True,
            ))
        if passwords:
            ops.append(db.stats.update_one(
                {"_id": "password_counts"},
                {"$inc": {f"counts.{k}": v for k, v in passwords.items()}},
                upsert=True,
            ))
        if proto_ls:
            ops.append(db.stats.update_one(
                {"_id": "protocol_last_seen"},
                {"$max": {f"ts.{k}": v for k, v in proto_ls.items()}},
                upsert=True,
            ))
        if hp_ls:
            ops.append(db.stats.update_one(
                {"_id": "honeypot_last_seen"},
                {"$max": {f"ts.{k}": v for k, v in hp_ls.items()}},
                upsert=True,
            ))
        try:
            await asyncio.gather(*ops)
        except Exception as e:
            logger.warning(f"Counter flush failed: {e}")


async def _persist(event: dict):
    try:
        db = get_db()
        software = "cowrie" if event.get("event_type", "").startswith("cowrie.") else "opencanary"
        org = event.get("shodan_org") or event.get("abuse_isp") or None
        doc = {**event, "_ts": datetime.now(timezone.utc), "software": software}
        if org:
            doc["org"] = org
        async with _counter_lock:
            _buffer_counters(event)
        await db.events.insert_one(doc)
    except Exception as e:
        logger.warning(f"MongoDB write failed: {e}")


