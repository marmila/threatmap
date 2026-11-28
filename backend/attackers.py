"""One document per source IP: counters, first/last seen, and cached enrichment.

`touch()` is a single atomic upsert that returns the document *before* the update,
so "is this IP new / returning / multi-protocol" is exact even with concurrent workers,
and the cached AbuseIPDB/Shodan data arrives in the same round trip.
"""
import asyncio
import logging
import time
from datetime import datetime

from pymongo import ReturnDocument

import intel
from parsing import mongo_key

logger = logging.getLogger(__name__)

_PROJECTION = {
    "events": 1, "protocols": 1, "abuse": 1, "abuse_checked_at": 1,
    "shodan": 1, "shodan_checked_at": 1,
}

_inflight: dict[tuple[str, str], asyncio.Future] = {}
# Lookups that failed recently (network error, quota) aren't retried on every event.
_failed: dict[tuple[str, str], float] = {}
_FAILED_TTL_S = 600
_FAILED_MAX = 20_000


async def touch(db, event: dict, geo: dict, technique: str | None) -> dict | None:
    inc = {"events": 1, f"event_types.{mongo_key(event['event_type'])}": 1}
    if technique:
        inc[f"techniques.{mongo_key(technique)}"] = 1
    return await db.attackers.find_one_and_update(
        {"_id": event["src_ip"]},
        {
            "$inc": inc,
            "$min": {"first_seen": event["ts"]},
            "$max": {"last_seen": event["ts"]},
            "$addToSet": {"protocols": event["protocol"]},
            "$set": {"country": geo.get("country"), "country_code": geo.get("country_code")},
        },
        projection=_PROJECTION,
        upsert=True,
        return_document=ReturnDocument.BEFORE,
    )


def _fresh(prev: dict | None, field: str, ttl, now: datetime) -> bool:
    checked = (prev or {}).get(f"{field}_checked_at")
    return checked is not None and now - checked < ttl


def _recently_failed(key) -> bool:
    t = _failed.get(key)
    if t is None:
        return False
    if time.monotonic() - t > _FAILED_TTL_S:
        _failed.pop(key, None)
        return False
    return True


def _mark_failed(key):
    if len(_failed) >= _FAILED_MAX:
        cutoff = time.monotonic() - _FAILED_TTL_S
        for k in [k for k, t in _failed.items() if t < cutoff]:
            _failed.pop(k, None)
        if len(_failed) >= _FAILED_MAX:
            _failed.clear()
    _failed[key] = time.monotonic()


async def _cached_lookup(db, ip: str, field: str, ttl, prev: dict | None, now: datetime, fetch) -> dict:
    if _fresh(prev, field, ttl, now):
        return prev.get(field) or {}
    key = (field, ip)
    if key in _inflight:
        return await asyncio.shield(_inflight[key])
    if _recently_failed(key):
        return (prev or {}).get(field) or {}

    fut = asyncio.get_running_loop().create_future()
    _inflight[key] = fut
    try:
        data = await fetch(ip)
        if data is None:
            _mark_failed(key)
            data = (prev or {}).get(field) or {}
        else:
            await db.attackers.update_one(
                {"_id": ip}, {"$set": {field: data, f"{field}_checked_at": now}}
            )
        fut.set_result(data)
        return data
    except Exception as e:
        logger.warning("%s lookup for %s failed: %s", field, ip, e)
        data = (prev or {}).get(field) or {}
        fut.set_result(data)
        return data
    finally:
        if not fut.done():  # cancelled mid-lookup: don't leave waiters hanging
            fut.set_result((prev or {}).get(field) or {})
        _inflight.pop(key, None)


async def abuse(db, ip: str, prev: dict | None, now: datetime) -> dict:
    return await _cached_lookup(db, ip, "abuse", intel.ABUSE_TTL, prev, now, intel.abuseipdb_check)


async def shodan(db, ip: str, prev: dict | None, now: datetime) -> dict:
    return await _cached_lookup(db, ip, "shodan", intel.SHODAN_TTL, prev, now, intel.shodan_host)


async def maybe_report(db, ip: str, event_type: str, now: datetime):
    """Report at most once per REPORT_INTERVAL per IP. The DB update is the lock."""
    if event_type not in intel.REPORTABLE_TYPES:
        return
    claimed = await db.attackers.update_one(
        {"_id": ip, "$or": [
            {"reported_at": {"$exists": False}},
            {"reported_at": {"$lt": now - intel.REPORT_INTERVAL}},
        ]},
        {"$set": {"reported_at": now}},
    )
    if claimed.modified_count and not await intel.abuseipdb_report(ip, event_type):
        # Release the claim so a later event can retry.
        await db.attackers.update_one({"_id": ip, "reported_at": now}, {"$unset": {"reported_at": ""}})
