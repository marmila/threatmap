"""Read-side queries for the API. Everything aggregate comes from `rollups`."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

import config
import intel
import migrations
import pipeline
import signatures
from rollups import day_of

WINDOWS = (1, 7, 30, 90)
TOP_N = 10


class TTLCache:
    """Tiny single-flight cache: concurrent requests for a cold key share one query."""

    def __init__(self, max_entries: int = 2000):
        self._data: dict = {}
        self._locks: dict = {}
        self.max_entries = max_entries  # per-IP keys are client-chosen, so the cache must stay bounded

    def _prune(self):
        now = time.monotonic()
        for k in [k for k, (_, exp) in self._data.items() if exp <= now]:
            del self._data[k]
        while len(self._data) > self.max_entries:  # dicts keep insertion order: drop the oldest
            del self._data[next(iter(self._data))]
        for k in [k for k, lock in self._locks.items() if k not in self._data and not lock.locked()]:
            del self._locks[k]

    async def get(self, key, ttl: float, factory):
        hit = self._data.get(key)
        if hit and hit[1] > time.monotonic():
            return hit[0]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._data.get(key)
            if hit and hit[1] > time.monotonic():
                return hit[0]
            value = await factory()
            self._data[key] = (value, time.monotonic() + ttl)
            if len(self._data) > self.max_entries:
                self._prune()
            return value


cache = TTLCache()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def window_start(days: int, now: datetime) -> datetime:
    """Windows are whole UTC days: days=1 is today, days=7 is today and the 6 days before."""
    return day_of(now) - timedelta(days=days - 1)


async def _group(db, dim: str, since: datetime, limit: int | None = None) -> list[dict]:
    pipe = [
        {"$match": {"dim": dim, "day": {"$gte": since}}},
        {"$group": {"_id": "$key", "n": {"$sum": "$n"}}},
        {"$sort": {"n": -1, "_id": 1}},
    ]
    if limit:
        pipe.append({"$limit": limit})
    cursor = await db.rollups.aggregate(pipe, allowDiskUse=True)
    return [{"key": d["_id"], "count": d["n"]} async for d in cursor]


async def _distinct(db, dim: str, since: datetime) -> int:
    cursor = await db.rollups.aggregate([
        {"$match": {"dim": dim, "day": {"$gte": since}}},
        {"$group": {"_id": "$key"}},
        {"$count": "n"},
    ], allowDiskUse=True)
    rows = await cursor.to_list(1)
    return rows[0]["n"] if rows else 0


def threat_source(ip: str, attacker: dict | None) -> str | None:
    src = intel.feeds.lookup(ip)
    if src:
        return src
    score = ((attacker or {}).get("abuse") or {}).get("score")
    return "AbuseIPDB" if score is not None and score >= intel.ABUSE_THREAT_SCORE else None


async def summary(db, days: int) -> dict:
    now = utcnow()
    since = window_start(days, now)
    dims = ["protocol", "honeypot", "event_type", "software", "flag"]
    top_dims = ["country", "ip", "org", "technique", "username", "password", "command", "redis_command", "http_path"]
    results = await asyncio.gather(
        _group(db, "total", since),
        _distinct(db, "ip", since),
        *(_group(db, d, since) for d in dims),
        *(_group(db, d, since, TOP_N) for d in top_dims),
    )
    total, unique_ips, *rest = results
    full = dict(zip(dims, rest[:len(dims)], strict=False))
    top = dict(zip(top_dims, rest[len(dims):], strict=False))
    flags = {r["key"]: r["count"] for r in full["flag"]}

    # Decorate top IPs with what we know about them.
    ips = [r["key"] for r in top["ip"]]
    known = {}
    if ips:
        async for a in db.attackers.find({"_id": {"$in": ips}}, {"country_code": 1, "abuse.score": 1, "events": 1}):
            known[a["_id"]] = a
    top_ips = []
    for r in top["ip"]:
        a = known.get(r["key"])
        top_ips.append({
            "ip": r["key"],
            "count": r["count"],
            "country_code": (a or {}).get("country_code"),
            "abuse_score": ((a or {}).get("abuse") or {}).get("score"),
            "threat_source": threat_source(r["key"], a),
        })

    return {
        "days": days,
        "since": since,
        "events": total[0]["count"] if total else 0,
        "unique_ips": unique_ips,
        "new_ips": flags.get("new_ip", 0),
        "known_threat_events": flags.get("known_threat", 0),
        "protocols": full["protocol"],
        "honeypots": full["honeypot"],
        "software": full["software"],
        "event_types": full["event_type"],
        "countries": top["country"],
        "ips": top_ips,
        "orgs": top["org"],
        "techniques": [{**r, **signatures.technique_meta(r["key"])} for r in top["technique"]],
        "usernames": top["username"],
        "passwords": top["password"],
        "commands": top["command"],
        "redis_commands": top["redis_command"],
        "http_paths": top["http_path"],
    }


def hourly_buckets(now: datetime) -> list[datetime]:
    """The 24 hour-starts ending with the current (partial) hour, oldest first."""
    current = now.replace(minute=0, second=0, microsecond=0)
    return [current - timedelta(hours=23 - i) for i in range(24)]


def daily_buckets(days: int, now: datetime) -> list[datetime]:
    start = window_start(days, now)
    return [start + timedelta(days=i) for i in range(days)]


async def timeseries(db, days: int) -> dict:
    now = utcnow()
    since = window_start(days, now)

    async def by_day_key(dim: str, start: datetime) -> list[dict]:
        cursor = await db.rollups.aggregate([
            {"$match": {"dim": dim, "day": {"$gte": start}}},
            {"$group": {"_id": {"day": "$day", "key": "$key"}, "n": {"$sum": "$n"}}},
        ])
        return await cursor.to_list(None)

    proto_rows, hour_rows = await asyncio.gather(
        by_day_key("protocol", since),
        by_day_key("hour", min(since, window_start(2, now))),
    )

    per_day: dict[datetime, dict] = {}
    for r in proto_rows:
        per_day.setdefault(r["_id"]["day"], {})[r["_id"]["key"]] = r["n"]
    daily = []
    for day in daily_buckets(days, now):
        protocols = per_day.get(day, {})
        daily.append({"date": day.date().isoformat(), "total": sum(protocols.values()), "protocols": protocols})

    per_hour = {(r["_id"]["day"], int(r["_id"]["key"])): r["n"] for r in hour_rows}
    hourly = [
        {"hour": h.isoformat(), "count": per_hour.get((day_of(h), h.hour), 0)}
        for h in hourly_buckets(now)
    ]

    heat = [[0] * 24 for _ in range(7)]  # [ISO weekday-1][hour]
    for (day, hour), n in per_hour.items():
        if day >= since:
            heat[day.weekday()][hour] += n

    return {"days": days, "daily": daily, "hourly": hourly, "heatmap": heat}


def _freshness(last_seen: datetime | None, now: datetime) -> dict:
    if last_seen is None:
        return {"last_seen": None, "age_s": None, "status": "red"}
    age = (now - last_seen).total_seconds()
    status = "green" if age < 300 else "yellow" if age < 1800 else "red"
    return {"last_seen": last_seen, "age_s": int(age), "status": status}


async def _last_seen_by(db, field: str) -> list[dict]:
    now = utcnow()
    names = [n for n in await db.events.distinct(field) if n and n != "unknown"]

    async def last(name):
        doc = await db.events.find_one({field: name}, {"_ts": 1}, sort=[("_ts", -1)])
        return {"name": name, **_freshness(doc["_ts"] if doc else None, now)}

    return sorted(await asyncio.gather(*(last(n) for n in names)), key=lambda r: r["name"])


async def health(db) -> dict:
    sensors, protocols = await asyncio.gather(_last_seen_by(db, "honeypot"), _last_seen_by(db, "protocol"))
    return {
        "sensors": sensors,
        "protocols": protocols,
        "pipeline": pipeline.stats.as_dict(getattr(pipeline, "active_queue", None)),
        "migration": migrations.state,
        "intel": intel.status(),
    }


EVENT_PROJECTION = {
    "_id": 0, "_ts": 1, "src_ip": 1, "src_lat": 1, "src_lon": 1, "src_country": 1,
    "src_country_code": 1, "src_city": 1, "event_type": 1, "protocol": 1, "honeypot": 1,
    "username": 1, "password": 1, "command": 1, "path": 1, "duration": 1,
    "known_threat": 1, "threat_source": 1, "abuse_score": 1, "org": 1, "technique": 1,
}


def serialize_event(doc: dict) -> dict:
    out = {k: v for k, v in doc.items() if k != "_ts"}
    out["timestamp"] = doc["_ts"].isoformat()
    out["dst_lat"], out["dst_lon"] = config.HOME_LAT, config.HOME_LON
    return out


async def recent_events(db, limit: int) -> list[dict]:
    cursor = db.events.find({}, EVENT_PROJECTION).sort("_ts", -1).limit(limit)
    return [serialize_event(d) async for d in cursor]


async def ip_profile(db, ip: str) -> dict | None:
    attacker, events = await asyncio.gather(
        db.attackers.find_one({"_id": ip}),
        db.events.find({"src_ip": ip}, EVENT_PROJECTION).sort("_ts", -1).limit(25).to_list(25),
    )
    if not attacker and not events:
        return None
    attacker = attacker or {}
    techniques = sorted(
        ({"label": k, "count": v, **signatures.technique_meta(k)} for k, v in (attacker.get("techniques") or {}).items()),
        key=lambda t: -t["count"],
    )
    event_types = sorted(
        ({"event_type": k.replace("|", "."), "count": v} for k, v in (attacker.get("event_types") or {}).items()),
        key=lambda t: -t["count"],
    )
    return {
        "ip": ip,
        "events": attacker.get("events", len(events)),
        "first_seen": attacker.get("first_seen"),
        "last_seen": attacker.get("last_seen"),
        "protocols": sorted(p for p in attacker.get("protocols", []) if p),
        "country": attacker.get("country"),
        "country_code": attacker.get("country_code"),
        "threat_source": threat_source(ip, attacker),
        "abuse": attacker.get("abuse") or None,
        "abuse_checked_at": attacker.get("abuse_checked_at"),
        "shodan": attacker.get("shodan") or None,
        "shodan_checked_at": attacker.get("shodan_checked_at"),
        "reported_at": attacker.get("reported_at"),
        "event_types": event_types,
        "techniques": techniques,
        "recent": [serialize_event(e) for e in events],
    }


async def blocklist(db, days: int, min_events: int) -> list[str]:
    since = utcnow() - timedelta(days=days)
    cursor = db.attackers.find(
        {"last_seen": {"$gte": since}, "events": {"$gte": min_events}}, {"_id": 1}
    ).limit(200_000)
    return sorted([d["_id"] async for d in cursor])
