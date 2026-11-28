"""MongoDB access (PyMongo async API) and index management.

Collections:
  events     one document per honeypot event (lean: no copied enrichment), TTL on _ts
  attackers  one document per source IP: counters, first/last seen, enrichment cache, TTL on last_seen
  rollups    daily counters {dim, day, key, n} that back every dashboard number, TTL on day
  meta       small state documents: schema version, Kafka offsets, AbuseIPDB blacklist
"""
import logging

from pymongo import ASCENDING, DESCENDING, AsyncMongoClient

import config

logger = logging.getLogger(__name__)

_client: AsyncMongoClient | None = None

# Index name -> spec. Anything else found on these collections is dropped by the migration.
EVENT_INDEXES = {
    "_ts_1": ([("_ts", ASCENDING)], {"expireAfterSeconds": config.RETENTION_DAYS * 86400}),
    "src_ip_1__ts_-1": ([("src_ip", ASCENDING), ("_ts", DESCENDING)], {}),
    "honeypot_1__ts_1": ([("honeypot", ASCENDING), ("_ts", ASCENDING)], {}),
    "protocol_1__ts_1": ([("protocol", ASCENDING), ("_ts", ASCENDING)], {}),
}
ATTACKER_INDEXES = {
    "last_seen_1": ([("last_seen", ASCENDING)], {"expireAfterSeconds": config.RETENTION_DAYS * 86400}),
}
ROLLUP_INDEXES = {
    "dim_1_day_1_key_1": ([("dim", ASCENDING), ("day", ASCENDING), ("key", ASCENDING)], {"unique": True}),
    # One extra day so a full RETENTION_DAYS window is always present.
    "day_1": ([("day", ASCENDING)], {"expireAfterSeconds": (config.RETENTION_DAYS + 1) * 86400}),
}


def get_client() -> AsyncMongoClient:
    global _client
    if _client is None:
        _client = AsyncMongoClient(config.MONGO_URI, tz_aware=True)
    return _client


def get_db():
    return get_client()[config.MONGO_DB]


async def close_db():
    global _client
    if _client is not None:
        await _client.close()
        _client = None


async def _ensure(collection, specs: dict):
    for name, (keys, opts) in specs.items():
        await collection.create_index(keys, name=name, **opts)


async def ensure_indexes(db=None):
    db = db if db is not None else get_db()
    await _ensure(db.events, EVENT_INDEXES)
    await _ensure(db.attackers, ATTACKER_INDEXES)
    await _ensure(db.rollups, ROLLUP_INDEXES)
    logger.info("MongoDB indexes ensured")
