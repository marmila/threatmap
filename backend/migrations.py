"""One-time, versioned migration of existing data to the current schema.

The automatic part (run at startup, before the Kafka consumer starts, or by hand with
`python migrations.py`) is additive only: it builds `attackers` and `rollups` and adds
fields to `events`, but deletes nothing. The previous image keeps working on the same
database, so rolling back is safe. Every step is idempotent; restart to retry.

Reclaiming space is a separate, irreversible step. Run it only after a backup
(docs/mongodb-backup-restore.md) and once you're happy with the new version:
    python migrations.py --prune-legacy
It deletes junk events, strips enrichment copied into every old event, and drops the
old `stats` and `ip_cache` collections.
"""
import asyncio
import logging
import re
import sys
from datetime import datetime, timezone

import db as dbmod
from signatures import RENAMED_LABELS

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
state: dict = {"status": "pending", "step": None, "error": None}

# Fields copied into every event by earlier versions; they now live once per IP in `attackers`.
_LEGACY_EVENT_FIELDS = [
    "dst_lat", "dst_lon", "is_hot", "is_returning", "is_multi", "previous_count",
    "abuse_total_reports", "abuse_distinct_users", "abuse_last_reported", "abuse_isp",
    "abuse_usage_type", "abuse_is_tor", "shodan_ports", "shodan_tags", "shodan_vulns",
    "shodan_org", "shodan_hostnames", "shodan_domains", "shodan_os", "shodan_last_update",
    "shodan_banners", "shodan_http_titles", "shodan_ssl_cns", "timestamp",
]

_DAY = {"$dateFromParts": {"year": {"$year": "$_ts"}, "month": {"$month": "$_ts"}, "day": {"$dayOfMonth": "$_ts"}}}
_NONEMPTY = {"$nin": [None, ""]}
# Old junk events (unknown OpenCanary logtypes, missing IP) are left in place but ignored.
_VALID = {"event_type": {"$nin": [None, "opencanary.unknown"]}, "src_ip": _NONEMPTY}


def _dots_to_pipes(expr):
    """Server-side str.replace('.', '|') that works on MongoDB 4.2 (no $replaceAll)."""
    return {"$reduce": {
        "input": {"$split": [expr, "."]},
        "initialValue": "",
        "in": {"$cond": [{"$eq": ["$$value", ""]}, "$$this", {"$concat": ["$$value", "|", "$$this"]}]},
    }}


def _truncated(field: str, n: int = 300):
    return {"$substrCP": [{"$toString": f"${field}"}, 0, n]}


async def _normalize_events(db):
    ev = db.events
    # Events stored before `_ts` existed never expired. Derive it from the sensor timestamp.
    await ev.update_many({"_ts": {"$exists": False}}, [{"$set": {"_ts": {
        "$convert": {"input": "$timestamp", "to": "date", "onError": "$$NOW", "onNull": "$$NOW"}
    }}}])
    # Copy (not rename) so the previous image still finds `vuln_hint`.
    await ev.update_many({"vuln_hint": {"$exists": True}, "technique": {"$exists": False}},
                         [{"$set": {"technique": "$vuln_hint"}}])
    for old, new in RENAMED_LABELS.items():
        await ev.update_many({"technique.label": old},
                             {"$set": {"technique.label": new, "technique.cve": None, "technique.tier": "technique"}})
    await ev.update_many({"software": {"$exists": False}}, [{"$set": {"software": {"$cond": [
        {"$eq": [{"$substrCP": ["$event_type", 0, 7]}, "cowrie."]}, "cowrie", "opencanary"]}}}])
    await ev.update_many({"org": {"$exists": False}}, [{"$set": {"org": {"$ifNull": ["$shodan_org", "$abuse_isp"]}}}])
    await ev.update_many({"honeypot": {"$in": [None, ""]}}, {"$set": {"honeypot": "unknown"}})
    await ev.update_many({"protocol": {"$in": [None, ""]}}, {"$set": {"protocol": "unknown"}})


async def _build_attackers(db):
    await db.attackers.drop()
    await dbmod.ensure_indexes(db)
    await (await db.events.aggregate([
        {"$match": _VALID},
        {"$sort": {"_ts": 1}},
        {"$group": {
            "_id": "$src_ip",
            "first_seen": {"$min": "$_ts"},
            "last_seen": {"$max": "$_ts"},
            "events": {"$sum": 1},
            "protocols": {"$addToSet": "$protocol"},
            "country": {"$last": "$src_country"},
            "country_code": {"$last": "$src_country_code"},
        }},
        {"$merge": {"into": "attackers", "whenMatched": "replace", "whenNotMatched": "insert"}},
    ], allowDiskUse=True)).to_list(None)

    for field, match, key in (
        ("event_types", {"event_type": _NONEMPTY}, _dots_to_pipes("$event_type")),
        ("techniques", {"technique.label": _NONEMPTY}, _dots_to_pipes("$technique.label")),
    ):
        await (await db.events.aggregate([
            {"$match": {"$and": [_VALID, match]}},
            {"$group": {"_id": {"ip": "$src_ip", "k": key}, "n": {"$sum": 1}}},
            {"$group": {"_id": "$_id.ip", "kv": {"$push": {"k": "$_id.k", "v": "$n"}}}},
            {"$project": {field: {"$arrayToObject": "$kv"}}},
            {"$merge": {"into": "attackers", "whenMatched": "merge", "whenNotMatched": "discard"}},
        ], allowDiskUse=True)).to_list(None)


async def _merge_ip_cache(db):
    if "ip_cache" not in await db.list_collection_names():
        return
    await (await db.ip_cache.aggregate([
        {"$match": {"ip": _NONEMPTY}},
        {"$project": {
            "_id": "$ip",
            "abuse": "$abuse_data", "abuse_checked_at": "$abuse_cached_at",
            "shodan": "$shodan_data", "shodan_checked_at": "$shodan_cached_at",
            "reported_at": "$last_reported_at",
        }},
        {"$merge": {"into": "attackers", "whenMatched": "merge", "whenNotMatched": "discard"}},
    ], allowDiskUse=True)).to_list(None)


def _rollup_specs():
    sha1 = re.compile(r"^[0-9a-f]{40}$")
    return [
        ("total", {}, {"$literal": "all"}),
        ("hour", {}, {"$dateToString": {"format": "%H", "date": "$_ts"}}),
        ("protocol", {}, "$protocol"),
        ("honeypot", {}, "$honeypot"),
        ("software", {}, "$software"),
        ("event_type", {}, "$event_type"),
        ("country", {}, {"$ifNull": ["$src_country_code", "??"]}),
        ("ip", {}, "$src_ip"),
        ("org", {"org": _NONEMPTY}, _truncated("org")),
        ("technique", {"technique.label": _NONEMPTY}, "$technique.label"),
        ("username", {"username": _NONEMPTY}, _truncated("username")),
        ("password", {"password": {"$nin": [None, ""], "$not": sha1}}, _truncated("password")),
        ("command", {"command": _NONEMPTY, "event_type": {"$ne": "opencanary.redis.command"}}, _truncated("command")),
        ("redis_command", {"command": _NONEMPTY, "event_type": "opencanary.redis.command"}, _truncated("command")),
        ("http_path", {"path": _NONEMPTY}, _truncated("path")),
        ("flag", {"known_threat": True}, {"$literal": "known_threat"}),
    ]


def _rollup_pipeline(dim: str, match: dict, key, day=_DAY, base: dict | None = None) -> list:
    return [
        {"$match": {"$and": [_VALID if base is None else base, match]}},
        {"$group": {"_id": {"day": day, "key": key}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "dim": {"$literal": dim}, "day": "$_id.day", "key": "$_id.key", "n": 1}},
        {"$merge": {"into": "rollups", "on": ["dim", "day", "key"], "whenMatched": "replace", "whenNotMatched": "insert"}},
    ]


async def _build_rollups(db):
    await db.rollups.drop()
    await dbmod.ensure_indexes(db)
    for dim, match, key in _rollup_specs():
        logger.info("Building rollup: %s", dim)
        await (await db.events.aggregate(_rollup_pipeline(dim, match, key), allowDiskUse=True)).to_list(None)
    first_seen_day = {"$dateFromParts": {
        "year": {"$year": "$first_seen"}, "month": {"$month": "$first_seen"}, "day": {"$dayOfMonth": "$first_seen"}}}
    await (await db.attackers.aggregate(
        _rollup_pipeline("flag", {}, {"$literal": "new_ip"}, day=first_seen_day, base={}), allowDiskUse=True
    )).to_list(None)


async def _cleanup(db):
    # Dropping indexes is reversible: the previous image recreates its own at startup.
    for name in (await db.events.index_information()):
        if name != "_id_" and name not in dbmod.EVENT_INDEXES:
            await db.events.drop_index(name)
            logger.info("Dropped index events.%s", name)
    await db.attackers.update_many({"protocols": None}, {"$pull": {"protocols": None}})
    await db.attackers.update_many({"protocols": "unknown"}, {"$pull": {"protocols": "unknown"}})


async def prune_legacy(db) -> None:
    """Irreversible. Run manually after a backup: python migrations.py --prune-legacy"""
    doc = await db.meta.find_one({"_id": "schema"})
    if (doc or {}).get("version", 0) < SCHEMA_VERSION:
        raise RuntimeError("Run the v1 migration first (start the backend or run migrations.py)")
    ev = db.events
    await ev.delete_many({"$or": [
        {"event_type": {"$in": ["opencanary.unknown", None]}},
        {"src_ip": {"$in": [None, ""]}},
    ]})
    await ev.update_many({"dst_lat": {"$exists": True}},
                         {"$unset": {**{f: "" for f in _LEGACY_EVENT_FIELDS}, "vuln_hint": ""}})
    for name in ("stats", "ip_cache"):
        await db.drop_collection(name)
    await db.meta.delete_one({"_id": "blacklist_last_fetch"})
    logger.info("Legacy data pruned")


STEPS = [
    ("normalize events", _normalize_events),
    ("build attackers", _build_attackers),
    ("merge ip_cache", _merge_ip_cache),
    ("build rollups", _build_rollups),
    ("cleanup", _cleanup),
]


async def run(db) -> None:
    doc = await db.meta.find_one({"_id": "schema"})
    if (doc or {}).get("version", 0) >= SCHEMA_VERSION:
        state.update(status="done", step=None)
        return
    state.update(status="running", error=None)
    started = datetime.now(timezone.utc)
    try:
        for name, step in STEPS:
            state["step"] = name
            logger.info("Migration v%d: %s", SCHEMA_VERSION, name)
            await step(db)
    except Exception as e:
        state.update(status="failed", error=str(e))
        logger.exception("Migration failed at step '%s' (safe to retry by restarting)", state["step"])
        raise
    await db.meta.update_one(
        {"_id": "schema"},
        {"$set": {"version": SCHEMA_VERSION, "migrated_at": datetime.now(timezone.utc)}},
        upsert=True,
    )
    state.update(status="done", step=None)
    logger.info("Migration v%d complete in %s", SCHEMA_VERSION, datetime.now(timezone.utc) - started)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    async def _main():
        try:
            await run(dbmod.get_db())
            if "--prune-legacy" in sys.argv:
                await prune_legacy(dbmod.get_db())
        finally:
            await dbmod.close_db()

    asyncio.run(_main())
