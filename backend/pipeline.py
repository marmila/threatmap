"""Kafka -> enrichment -> MongoDB -> WebSocket.

The consumer thread blocks when the enrichment queue is full (backpressure), so
Kafka acts as the buffer and nothing is dropped. Processed offsets are stored in
MongoDB, so a restart resumes where it stopped instead of skipping to the end.
Manual partition assignment is kept because the cluster's group coordinator is unreliable.
"""
import asyncio
import concurrent.futures
import json
import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone

import attackers
import config
import geoip
import intel
import parsing
import rollups
import signatures
from hub import hub

logger = logging.getLogger(__name__)

OFFSET_SAVE_INTERVAL_S = 10


class Stats:
    def __init__(self):
        self.processed = 0
        self.skipped = 0
        self.failed = 0
        self.last_event_at: datetime | None = None
        self.kafka_connected = False
        self.kafka_lag: int | None = None
        self.started = False

    def as_dict(self, queue: asyncio.Queue | None) -> dict:
        return {
            "running": self.started,
            "kafka_connected": self.kafka_connected,
            "kafka_lag": self.kafka_lag,
            "queue": queue.qsize() if queue else 0,
            "processed": self.processed,
            "skipped": self.skipped,
            "failed": self.failed,
            "last_event_at": self.last_event_at,
            "ws_clients": len(hub),
        }


stats = Stats()
active_queue: asyncio.Queue | None = None


class Velocity:
    """Flags IPs with more than `threshold` events in the last `window` seconds."""

    def __init__(self, window: float = 60.0, threshold: int = 10):
        self.window, self.threshold = window, threshold
        self._hits: dict[str, deque] = {}

    def hit(self, ip: str, now: float) -> bool:
        q = self._hits.setdefault(ip, deque())
        q.append(now)
        while q and q[0] <= now - self.window:
            q.popleft()
        return len(q) > self.threshold

    def prune(self, now: float):
        for ip in [ip for ip, q in self._hits.items() if not q or q[-1] <= now - self.window]:
            del self._hits[ip]

    def __len__(self):
        return len(self._hits)


velocity = Velocity()


class OffsetTracker:
    """Highest processed offset per partition. With N concurrent workers a crash can
    re-process or skip at most N in-flight messages; acceptable for this data."""

    def __init__(self):
        self.done: dict[int, int] = {}
        self._saved: dict[int, int] = {}

    def mark(self, partition: int, offset: int):
        if offset > self.done.get(partition, -1):
            self.done[partition] = offset

    async def load(self, db) -> dict[int, int]:
        doc = await db.meta.find_one({"_id": "kafka_offsets"})
        if not doc or doc.get("topic") != config.KAFKA_TOPIC:
            return {}
        return {int(p): o for p, o in doc.get("offsets", {}).items()}

    async def save(self, db):
        if self.done == self._saved:
            return
        snapshot = dict(self.done)
        await db.meta.update_one(
            {"_id": "kafka_offsets"},
            {"$set": {"topic": config.KAFKA_TOPIC, "offsets": {str(p): o for p, o in snapshot.items()}}},
            upsert=True,
        )
        self._saved = snapshot


offsets = OffsetTracker()

# Keep references to fire-and-forget tasks so they aren't garbage collected mid-flight.
_background: set[asyncio.Task] = set()


def spawn(coro):
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


# ---------------------------------------------------------------------------
# Processing
# ---------------------------------------------------------------------------

LEAN_FIELDS = (
    "src_ip", "src_lat", "src_lon", "src_country", "src_country_code", "src_city",
    "event_type", "protocol", "honeypot", "software", "username", "password",
    "command", "path", "duration", "known_threat", "threat_source", "abuse_score",
    "org", "technique",
)


async def process(db, value: bytes | None, now: datetime | None = None) -> dict | None:
    """Process one raw Kafka message. Returns the stored event (for tests) or None if skipped."""
    now = now or datetime.now(timezone.utc)
    try:
        raw = json.loads(value) if value else None
    except (ValueError, UnicodeDecodeError):
        raw = None
    event = parsing.normalize(raw, now) if raw else None
    if not event:
        stats.skipped += 1
        return None
    ip = event["src_ip"]
    geo = geoip.lookup(ip)
    if not geo:
        stats.skipped += 1
        return None

    technique = signatures.match_technique(event["event_type"], event["path"], event["command"])
    prev = await attackers.touch(db, event, geo, technique["label"] if technique else None)
    abuse, shodan = await asyncio.gather(
        attackers.abuse(db, ip, prev, now),
        attackers.shodan(db, ip, prev, now),
    )
    feed_source = intel.feeds.lookup(ip)
    abuse_score = abuse.get("score")
    abuse_threat = abuse_score is not None and abuse_score >= intel.ABUSE_THREAT_SCORE
    threat_source = feed_source or ("AbuseIPDB" if abuse_threat else None)

    event.update({
        "src_lat": geo["lat"],
        "src_lon": geo["lon"],
        "src_country": geo.get("country"),
        "src_country_code": geo.get("country_code"),
        "src_city": geo.get("city"),
        "known_threat": threat_source is not None,
        "threat_source": threat_source,
        "abuse_score": abuse_score,
        "org": shodan.get("org") or abuse.get("isp"),
        "technique": technique,
    })
    doc = {k: event[k] for k in LEAN_FIELDS}
    doc["_ts"] = event["ts"]
    await db.events.insert_one(doc)

    is_new = prev is None
    rollups.buffer.record(event, is_new_ip=is_new)
    stats.processed += 1
    stats.last_event_at = now

    if config.ABUSEIPDB_REPORT:
        spawn(attackers.maybe_report(db, ip, event["event_type"], now))

    if (now - event["ts"]).total_seconds() <= config.LIVE_BROADCAST_MAX_AGE_S:
        hub.broadcast(public_event(event, prev, is_hot=velocity.hit(ip, time.time())))
    return doc


def public_event(event: dict, prev: dict | None, *, is_hot: bool) -> dict:
    """What the browser receives for a live event (and the REST shape of recent events)."""
    prev_count = (prev or {}).get("events", 0)
    out = {k: event.get(k) for k in LEAN_FIELDS}
    out.update({
        "timestamp": event["ts"].isoformat(),
        "dst_lat": config.HOME_LAT,
        "dst_lon": config.HOME_LON,
        "is_hot": is_hot,
        "is_new": prev is None,
        "is_returning": prev_count > 0,
        "is_multi": any(p != event["protocol"] for p in (prev or {}).get("protocols", []) if p),
        "previous_count": prev_count,
    })
    return out


async def _worker(db, queue: asyncio.Queue):
    while True:
        partition, offset, value = await queue.get()
        try:
            await process(db, value)
        except Exception:
            stats.failed += 1
            logger.exception("Event processing failed (partition %s offset %s)", partition, offset)
        finally:
            offsets.mark(partition, offset)
            queue.task_done()


async def _housekeeping(db):
    while True:
        await asyncio.sleep(OFFSET_SAVE_INTERVAL_S)
        try:
            await offsets.save(db)
        except Exception as e:
            logger.warning("Saving Kafka offsets failed: %s", e)
        velocity.prune(time.time())


# ---------------------------------------------------------------------------
# Kafka consumer thread
# ---------------------------------------------------------------------------

def _consumer_kwargs() -> dict:
    kwargs = dict(
        bootstrap_servers=config.KAFKA_BOOTSTRAP,
        enable_auto_commit=False,
        security_protocol=config.KAFKA_SECURITY_PROTOCOL,
    )
    if config.KAFKA_SASL_MECHANISM:
        kwargs.update(
            sasl_mechanism=config.KAFKA_SASL_MECHANISM,
            sasl_plain_username=config.KAFKA_USERNAME,
            sasl_plain_password=config.KAFKA_PASSWORD,
        )
    return kwargs


def _consume(db, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue, stop: threading.Event):
    from kafka import KafkaConsumer, TopicPartition

    def put(item) -> bool:
        fut = asyncio.run_coroutine_threadsafe(queue.put(item), loop)
        while True:  # block until there is room (backpressure), but stay stoppable
            try:
                fut.result(timeout=1)
                return True
            except concurrent.futures.TimeoutError:
                if stop.is_set():
                    fut.cancel()
                    return False

    while not stop.is_set():
        consumer = None
        try:
            consumer = KafkaConsumer(**_consumer_kwargs())
            partitions = None
            for _ in range(30):
                partitions = consumer.partitions_for_topic(config.KAFKA_TOPIC)
                if partitions or stop.wait(1):
                    break
            if not partitions:
                raise RuntimeError(f"No partitions found for topic {config.KAFKA_TOPIC}")

            tps = [TopicPartition(config.KAFKA_TOPIC, p) for p in sorted(partitions)]
            consumer.assign(tps)
            stored = asyncio.run_coroutine_threadsafe(offsets.load(db), loop).result(timeout=30)
            stored.update(offsets.done)  # progress made since the last save wins
            begin, end = consumer.beginning_offsets(tps), consumer.end_offsets(tps)
            for tp in tps:
                last = stored.get(tp.partition)
                start = end[tp] if last is None else min(max(last + 1, begin[tp]), end[tp])
                consumer.seek(tp, start)
            logger.info("Kafka consumer started: topic=%s positions=%s",
                        config.KAFKA_TOPIC, {tp.partition: consumer.position(tp) for tp in tps})
            stats.kafka_connected = True

            last_lag = 0.0
            while not stop.is_set():
                for tp, msgs in consumer.poll(timeout_ms=1000, max_records=200).items():
                    for msg in msgs:
                        if not put((tp.partition, msg.offset, msg.value)):
                            return
                if time.monotonic() - last_lag > 30:
                    end = consumer.end_offsets(tps)
                    stats.kafka_lag = sum(max(0, end[tp] - consumer.position(tp)) for tp in tps)
                    last_lag = time.monotonic()
        except Exception as e:
            stats.kafka_connected = False
            logger.error("Kafka consumer failed: %s, retrying in 10s", e)
            stop.wait(10)
        finally:
            stats.kafka_connected = False
            if consumer is not None:
                try:
                    consumer.close()
                except Exception:
                    pass


class Pipeline:
    def __init__(self, db):
        self.db = db
        self.queue: asyncio.Queue | None = None
        self._stop = threading.Event()
        self._tasks: list[asyncio.Task] = []
        self._consumer: asyncio.Future | None = None

    async def start(self):
        loop = asyncio.get_running_loop()
        self.queue = asyncio.Queue(maxsize=config.ENRICHMENT_QUEUE_MAXSIZE)
        self._tasks = [asyncio.create_task(_worker(self.db, self.queue)) for _ in range(config.ENRICHMENT_WORKERS)]
        self._tasks.append(asyncio.create_task(_housekeeping(self.db)))
        self._consumer = loop.run_in_executor(None, _consume, self.db, loop, self.queue, self._stop)
        stats.started = True
        global active_queue
        active_queue = self.queue

    async def stop(self):
        self._stop.set()
        if self._consumer:
            try:
                await asyncio.wait_for(self._consumer, timeout=15)
            except Exception:
                pass
        if self.queue:
            try:  # let in-flight events finish so their offsets are recorded
                await asyncio.wait_for(self.queue.join(), timeout=10)
            except TimeoutError:
                pass
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await offsets.save(self.db)
