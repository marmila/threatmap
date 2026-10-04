import asyncio
import logging
import motor.motor_asyncio
import os

logger = logging.getLogger(__name__)

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "threatmap")

_client = None
_db = None


def get_db():
    global _client, _db
    if _db is None:
        _client = motor.motor_asyncio.AsyncIOMotorClient(MONGO_URI)
        _db = _client[MONGO_DB]
    return _db


async def close_db():
    global _client
    if _client:
        _client.close()


async def ensure_indexes():
    col = get_db().events

    # Drop indexes that are now redundant or cause excess write amplification.
    # {timestamp_1}: string field replaced by _ts (BSON Date) in all queries.
    # {event_type_1}: single-field index fully covered by {event_type,command}
    #   and {event_type,path} compound indexes (MongoDB uses compound prefix).
    # {org_1}: orgs_stats uses $or on shodan_org/abuse_isp/org; single-field
    #   index doesn't help $or, and write cost is not worth it.
    for dead_index in ("timestamp_1", "event_type_1", "org_1"):
        try:
            await col.drop_index(dead_index)
            logger.info(f"Dropped redundant index: {dead_index}")
        except Exception:
            pass  # already absent

    # Create/ensure surviving indexes (idempotent).
    await col.create_index([("src_ip", 1), ("protocol", 1)])
    await col.create_index([("_ts", 1)], expireAfterSeconds=90 * 24 * 3600)
    await col.create_index([("_ts", 1), ("known_threat", 1)])
    await col.create_index([("_ts", 1), ("software", 1)])
    await col.create_index([("event_type", 1), ("command", 1)])
    await col.create_index([("event_type", 1), ("path", 1)])
    await col.create_index([("honeypot", 1), ("_ts", 1)])
    await col.create_index([("protocol", 1), ("_ts", 1)])
    await col.create_index([("username", 1)])
    await col.create_index([("password", 1)])
    await col.create_index([("shodan_org", 1)])
    # Covering indexes for top_ips and top_countries aggregations — avoids COLLSCAN+doc reads
    # on 853K+ events collection. All fields needed by each pipeline are in the index,
    # so MongoDB does an index-only scan with no document fetches.
    await col.create_index([("src_ip", 1), ("src_country", 1), ("src_country_code", 1), ("known_threat", 1)])
    await col.create_index([("src_country", 1), ("src_country_code", 1)])

    cache = get_db().ip_cache
    await cache.create_index([("ip", 1)], unique=True)
    await cache.create_index([("expires_at", 1)], expireAfterSeconds=0)
    # Drop non-sparse versions — {$exists:true} queries on non-sparse indexes read
    # every document to verify the field (brutal on Longhorn network storage).
    for dead in ("abuse_cached_at_1", "shodan_cached_at_1", "shodan_scanned_at_1", "abuse_data.score_1"):
        try:
            await cache.drop_index(dead)
        except Exception:
            pass
    # Sparse: only index IPs where the field actually exists.
    # {field: {$exists:true}} count queries become fully covered — zero doc reads.
    await cache.create_index([("abuse_cached_at", 1)], sparse=True)
    await cache.create_index([("shodan_cached_at", 1)], sparse=True)
    await cache.create_index([("shodan_scanned_at", 1)], sparse=True)
    await cache.create_index([("abuse_data.score", 1)], sparse=True)

    logger.info("MongoDB indexes ensured")


async def backfill_stats_counters():
    """Initialize materialized counters in the stats collection from existing events.

    Skipped if counters already exist (pod restarts, data persists in MongoDB).
    After init, _persist() keeps them updated via $inc — no more full-collection scans.
    """
    stats_col = get_db().stats
    existing = await stats_col.count_documents(
        {"_id": {"$in": ["protocol_counts", "honeypot_counts", "event_type_counts", "org_counts"]}}
    )
    if existing == 4:
        logger.info("Stats counters already initialized, skipping backfill")
        return

    col = get_db().events
    logger.info("Initializing stats counters from existing events (one-time)...")

    protocol_agg, honeypot_agg, event_type_agg, org_agg = await asyncio.gather(
        col.aggregate([{"$group": {"_id": "$protocol", "count": {"$sum": 1}}}]).to_list(None),
        col.aggregate([{"$group": {"_id": {"honeypot": "$honeypot", "protocol": "$protocol"}, "count": {"$sum": 1}}}]).to_list(None),
        col.aggregate([{"$group": {"_id": "$event_type", "count": {"$sum": 1}}}]).to_list(None),
        col.aggregate([
            {"$match": {"$or": [{"org": {"$nin": [None, ""]}}, {"shodan_org": {"$nin": [None, ""]}}, {"abuse_isp": {"$nin": [None, ""]}}]}},
            {"$project": {"_org": {"$ifNull": ["$org", {"$ifNull": ["$shodan_org", "$abuse_isp"]}]}}},
            {"$match": {"_org": {"$nin": [None, ""]}}},
            {"$group": {"_id": "$_org", "count": {"$sum": 1}}},
        ]).to_list(None),
    )

    protocol_counts = {(r["_id"] or "unknown"): r["count"] for r in protocol_agg}

    honeypot_counts: dict = {}
    for r in honeypot_agg:
        hp = r["_id"]["honeypot"] or "unknown"
        proto = r["_id"]["protocol"] or "unknown"
        if hp not in honeypot_counts:
            honeypot_counts[hp] = {"total": 0}
        honeypot_counts[hp]["total"] += r["count"]
        honeypot_counts[hp][proto] = r["count"]

    # Replace dots with | so MongoDB doesn't interpret keys as nested paths.
    event_type_counts = {(r["_id"] or "unknown").replace(".", "|"): r["count"] for r in event_type_agg}
    org_counts = {(r["_id"] or "unknown").replace(".", "|"): r["count"] for r in org_agg}

    await asyncio.gather(
        stats_col.update_one({"_id": "protocol_counts"}, {"$set": {"counts": protocol_counts}}, upsert=True),
        stats_col.update_one({"_id": "honeypot_counts"}, {"$set": {"counts": honeypot_counts}}, upsert=True),
        stats_col.update_one({"_id": "event_type_counts"}, {"$set": {"counts": event_type_counts}}, upsert=True),
        stats_col.update_one({"_id": "org_counts"}, {"$set": {"counts": org_counts}}, upsert=True),
    )
    logger.info("Stats counters initialized")


async def backfill_last_seen():
    """One-time backfill: compute last_seen per honeypot and protocol from existing events.

    After init, _flush_counters() keeps them current via $max every 30s.
    Without this, pipeline_health shows empty sensors/protocols until the first event flush.
    """
    stats_col = get_db().stats
    existing = await stats_col.count_documents(
        {"_id": {"$in": ["honeypot_last_seen", "protocol_last_seen"]}}
    )
    if existing == 2:
        logger.info("Last-seen counters already initialized, skipping backfill")
        return
    col = get_db().events
    logger.info("Initializing last-seen counters from existing events (one-time)...")
    sensor_agg, protocol_agg = await asyncio.gather(
        col.aggregate([{"$group": {"_id": "$honeypot", "ts": {"$max": "$_ts"}}}]).to_list(None),
        col.aggregate([
            {"$match": {"protocol": {"$nin": [None, "unknown"]}}},
            {"$group": {"_id": "$protocol", "ts": {"$max": "$_ts"}}},
        ]).to_list(None),
    )
    honeypot_ts = {r["_id"]: r["ts"] for r in sensor_agg if r["_id"]}
    protocol_ts = {r["_id"]: r["ts"] for r in protocol_agg if r["_id"]}
    await asyncio.gather(
        stats_col.update_one({"_id": "honeypot_last_seen"}, {"$set": {"ts": honeypot_ts}}, upsert=True),
        stats_col.update_one({"_id": "protocol_last_seen"}, {"$set": {"ts": protocol_ts}}, upsert=True),
    )
    logger.info(f"Last-seen counters initialized: {len(honeypot_ts)} sensors, {len(protocol_ts)} protocols")


async def backfill_unique_ip_count():
    """One-time backfill: count distinct src_ip values into stats.unique_ip_count.

    After init, _flush_counters() increments it by 1 per new IP seen (previous_count==0).
    Eliminates the DISTINCT_SCAN from /api/stats and analytics_overview on every cold hit.
    """
    stats_col = get_db().stats
    if await stats_col.count_documents({"_id": "unique_ip_count"}):
        logger.info("Unique IP count already initialized, skipping backfill")
        return
    col = get_db().events
    logger.info("Initializing unique IP count (one-time DISTINCT_SCAN)...")
    result = await col.aggregate([
        {"$group": {"_id": "$src_ip"}},
        {"$count": "count"},
    ]).to_list(1)
    count = result[0]["count"] if result else 0
    await stats_col.update_one({"_id": "unique_ip_count"}, {"$set": {"count": count}}, upsert=True)
    logger.info(f"Unique IP count initialized: {count}")


async def backfill_credential_counters():
    """One-time backfill: initialize username_counts and password_counts from existing events.

    Runs in background at startup. Skipped if both docs already exist.
    After init, _flush_counters() keeps them updated via $inc.
    Without this, the first cold hit on /api/stats/credentials would scan 850K+ events.
    """
    stats_col = get_db().stats
    existing = await stats_col.count_documents(
        {"_id": {"$in": ["username_counts", "password_counts"]}}
    )
    if existing == 2:
        logger.info("Credential counters already initialized, skipping backfill")
        return

    col = get_db().events
    logger.info("Initializing credential counters from existing events (one-time)...")

    username_agg, password_agg = await asyncio.gather(
        col.aggregate([
            {"$match": {"username": {"$nin": [None, ""]}}},
            {"$group": {"_id": "$username", "count": {"$sum": 1}}},
        ]).to_list(None),
        col.aggregate([
            {"$match": {"password": {"$nin": [None, ""], "$not": {"$regex": "^[0-9a-f]{40}$"}}}},
            {"$group": {"_id": "$password", "count": {"$sum": 1}}},
        ]).to_list(None),
    )

    username_counts = {r["_id"][:200].replace(".", "|"): r["count"] for r in username_agg if r["_id"]}
    password_counts = {r["_id"][:200].replace(".", "|"): r["count"] for r in password_agg if r["_id"]}

    await asyncio.gather(
        stats_col.update_one({"_id": "username_counts"}, {"$set": {"counts": username_counts}}, upsert=True),
        stats_col.update_one({"_id": "password_counts"}, {"$set": {"counts": password_counts}}, upsert=True),
    )
    logger.info(f"Credential counters initialized: {len(username_counts)} usernames, {len(password_counts)} passwords")


async def backfill_software_org():
    """One-time backfill: add software + org fields to existing events that lack them.

    Runs in background at startup. New events get the fields at insert time.
    Anchored regex on event_type uses the compound index prefix for a B-tree range scan.
    """
    col = get_db().events
    r1 = await col.update_many(
        {"software": {"$exists": False}, "event_type": {"$regex": "^cowrie\\."}},
        {"$set": {"software": "cowrie"}},
    )
    r2 = await col.update_many(
        {"software": {"$exists": False}, "event_type": {"$regex": "^opencanary\\."}},
        {"$set": {"software": "opencanary"}},
    )
    r3 = await col.update_many(
        {
            "org": {"$exists": False},
            "$or": [
                {"shodan_org": {"$nin": [None, ""]}},
                {"abuse_isp": {"$nin": [None, ""]}},
            ],
        },
        [{"$set": {"org": {"$ifNull": ["$shodan_org", "$abuse_isp"]}}}],
    )
    logger.info(
        f"Backfill done: software={r1.modified_count + r2.modified_count} docs, "
        f"org={r3.modified_count} docs"
    )
