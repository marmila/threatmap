"""Daily counters that back every dashboard number.

Each event increments a handful of (day, dim, key) counters in memory; a single
flusher writes them as upserts every few seconds. Documents look like
{dim: "password", day: 2026-11-28T00:00Z, key: "123456", n: 412} and expire with the
same retention as events, so totals and breakdowns always describe the same window.
Values live in `key`, never in field names, so attacker-controlled strings are safe.
"""
import asyncio
import logging
from collections import Counter
from datetime import datetime, timezone

from pymongo import UpdateOne
from pymongo.errors import BulkWriteError

from parsing import SHA1_RE

logger = logging.getLogger(__name__)

FLUSH_INTERVAL_S = 10
KEY_MAX = 300


def day_of(ts: datetime) -> datetime:
    return datetime(ts.year, ts.month, ts.day, tzinfo=timezone.utc)


def event_keys(event: dict, *, is_new_ip: bool) -> list[tuple[str, str]]:
    """The (dim, key) pairs one stored event contributes to."""
    et = event["event_type"]
    keys = [
        ("total", "all"),
        ("hour", f"{event['ts'].hour:02d}"),
        ("protocol", event["protocol"]),
        ("honeypot", event["honeypot"]),
        ("software", event["software"]),
        ("event_type", et),
        ("country", event.get("src_country_code") or "??"),
        ("ip", event["src_ip"]),
    ]
    if event.get("org"):
        keys.append(("org", event["org"][:KEY_MAX]))
    if event.get("technique"):
        keys.append(("technique", event["technique"]["label"]))
    if event.get("username"):
        keys.append(("username", event["username"][:KEY_MAX]))
    if event.get("password") and not SHA1_RE.match(event["password"]):
        keys.append(("password", event["password"][:KEY_MAX]))
    if event.get("command"):
        dim = "redis_command" if et == "opencanary.redis.command" else "command"
        keys.append((dim, event["command"][:KEY_MAX]))
    if event.get("path"):
        keys.append(("http_path", event["path"][:KEY_MAX]))
    if event.get("known_threat"):
        keys.append(("flag", "known_threat"))
    if is_new_ip:
        keys.append(("flag", "new_ip"))
    return keys


class RollupBuffer:
    def __init__(self):
        self._counts: Counter = Counter()

    def __len__(self):
        return len(self._counts)

    def record(self, event: dict, *, is_new_ip: bool):
        day = day_of(event["ts"])
        for dim, key in event_keys(event, is_new_ip=is_new_ip):
            self._counts[(day, dim, key)] += 1

    def drain(self) -> Counter:
        counts, self._counts = self._counts, Counter()
        return counts

    def restore(self, counts: Counter):
        self._counts.update(counts)

    async def flush(self, db) -> int:
        counts = self.drain()
        if not counts:
            return 0
        items = list(counts.items())
        ops = [
            UpdateOne({"dim": dim, "day": day, "key": key}, {"$inc": {"n": n}}, upsert=True)
            for (day, dim, key), n in items
        ]
        try:
            await db.rollups.bulk_write(ops, ordered=False)
        except BulkWriteError as e:
            failed = {err["index"] for err in e.details.get("writeErrors", [])}
            self.restore(Counter({items[i][0]: items[i][1] for i in failed}))
            logger.warning("Rollup flush: %d of %d writes failed, will retry", len(failed), len(ops))
        except Exception as e:
            # Nothing is known to have been applied; keep everything for the next attempt.
            self.restore(counts)
            logger.warning("Rollup flush failed, will retry: %s", e)
            return 0
        return len(ops)


buffer = RollupBuffer()


async def run_flusher(db):
    while True:
        await asyncio.sleep(FLUSH_INTERVAL_S)
        await buffer.flush(db)
