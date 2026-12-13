import asyncio
import ipaddress
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Path, Query, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse

import config
import intel
import migrations
import queries
import rollups
from db import close_db, ensure_indexes, get_db
from hub import hub
from pipeline import Pipeline

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)
# httpx logs every request at INFO (OTX paging alone is dozens of lines); keep only warnings.
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)


API_DESCRIPTION = """
Read-only API behind the ThreatMap dashboard. All endpoints are `GET`; there is no write API.

**Windows.** `days` is a whole number of UTC days: `1` = today, `7` = today and the previous 6 days.
Allowed values: `1`, `7`, `30`, `90`.

**Caching.** Responses are cached briefly in memory (5 s to 5 min, see each endpoint), so numbers can
lag live data by that much.

**Live stream.** `WS /ws/events` (not listed below, OpenAPI can't describe WebSockets) sends one JSON event
per message, in the same shape as the items of `/api/events/recent`. Replayed events older than
`LIVE_BROADCAST_MAX_AGE_S` are stored but not broadcast.

**Auth.** None in the app itself; put it behind an auth proxy before exposing it.
"""

TAGS = [
    {"name": "events", "description": "Raw honeypot events"},
    {"name": "analytics", "description": "Aggregates for the dashboard, built from daily rollups"},
    {"name": "attackers", "description": "Per-IP profiles and the blocklist"},
    {"name": "ops", "description": "Health of sensors, pipeline and integrations"},
]

WINDOW_QUERY = {"description": "Window in whole UTC days: 1, 7, 30 or 90", "json_schema_extra": {"enum": list(queries.WINDOWS)}}
INVALID_WINDOW = {422: {"description": "`days` is not one of 1, 7, 30, 90"}}


def _window(days: int) -> int:
    if days not in queries.WINDOWS:
        raise HTTPException(422, f"days must be one of {queries.WINDOWS}")
    return days


def create_app(start_pipeline: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = get_db()
        app.state.db = db
        pipeline = Pipeline(db)
        tasks: list[asyncio.Task] = []

        async def boot():
            # Index builds and the one-time migration can take minutes on a large
            # collection; run them in the background so the API answers health checks.
            # Retry until MongoDB answers: after a node reboot DNS may not resolve yet, and a
            # failure here used to end boot() silently, so the Kafka consumer never started.
            while True:
                try:
                    await ensure_indexes(db)
                    break
                except Exception as e:
                    logger.warning("MongoDB not ready (%r), retrying in 10s", e)
                    await asyncio.sleep(10)
            try:
                await migrations.run(db)
            except Exception:
                pass  # logged in migrations; new events are still written in the new format
            await pipeline.start()

        app.state.boot_task = None
        app.state.pipeline = pipeline
        if start_pipeline:
            app.state.boot_task = asyncio.create_task(boot())
            tasks += [
                app.state.boot_task,
                asyncio.create_task(intel.run_feed_poller(db)),
                asyncio.create_task(rollups.run_flusher(db)),
            ]
        yield
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pipeline.stop()
        await rollups.buffer.flush(db)
        await intel.close_http()
        await close_db()

    app = FastAPI(title="ThreatMap API", version="1", description=API_DESCRIPTION, openapi_tags=TAGS, lifespan=lifespan)
    if config.CORS_ORIGINS:
        app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["GET"], allow_headers=["*"])

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket):
        await hub.serve(websocket)

    @app.get("/api/events/recent", tags=["events"], summary="Latest events")
    async def recent_events(limit: int = Query(100, ge=1, le=500, description="Number of events, newest first")):
        """Latest events with source/destination coordinates, protocol, event type, technique and
        threat-feed match. Used to draw the initial arcs on the globe. Cached 5 s."""
        return await queries.cache.get(("recent", limit), 5, lambda: queries.recent_events(app.state.db, limit))

    @app.get("/api/summary", tags=["analytics"], summary="Totals and top lists for a window", responses=INVALID_WINDOW)
    async def summary(days: int = Query(1, **WINDOW_QUERY)):
        """Totals (events, unique IPs, new IPs, events from known threats) plus breakdowns: protocols,
        sensors, software, event types, top countries, IPs, networks, techniques, usernames, passwords,
        commands, Redis commands and HTTP paths. Cached 30 s for today, 5 min otherwise."""
        days = _window(days)
        return await queries.cache.get(("summary", days), 30 if days == 1 else 300,
                                       lambda: queries.summary(app.state.db, days))

    @app.get("/api/timeseries", tags=["analytics"], summary="Activity over time", responses=INVALID_WINDOW)
    async def timeseries(days: int = Query(7, **WINDOW_QUERY)):
        """`daily`: per-protocol counts for each day of the window. `hourly`: the last 24 hours, ending
        with the current hour. `heatmap`: 7 × 24 counts (weekday × UTC hour). Cached 30 s."""
        days = _window(days)
        return await queries.cache.get(("timeseries", days), 30, lambda: queries.timeseries(app.state.db, days))

    @app.get("/api/ip/{ip}", tags=["attackers"], summary="Attacker profile",
             responses={404: {"description": "IP never seen (or expired)"}, 422: {"description": "Not a valid IP address"}})
    async def ip_profile(ip: str = Path(description="IPv4 or IPv6 address", examples=["203.0.113.7"])):
        """Counters, first/last seen, protocols, techniques and event types for one IP, its reputation
        (AbuseIPDB score, threat-feed match), cached Shodan host data and its last 25 events. Cached 30 s."""
        try:
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            raise HTTPException(422, "invalid IP address") from None
        profile = await queries.cache.get(("ip", ip), 30, lambda: queries.ip_profile(app.state.db, ip))
        if profile is None:
            raise HTTPException(404, "IP not seen")
        return profile

    @app.get("/api/health", tags=["ops"], summary="Sensor, pipeline and integration status")
    async def health():
        """Last event per sensor and protocol with a status (green < 5 min, yellow < 30 min, red),
        Kafka connection and lag, processed/skipped/failed counts, migration status, threat-feed
        freshness and API call / rate-limit counters since restart. Cached 10 s."""
        return await queries.cache.get(("health",), 10, lambda: queries.health(app.state.db))

    @app.get("/api/blocklist", response_class=PlainTextResponse, tags=["attackers"], summary="Plain-text IP blocklist",
             responses={200: {"content": {"text/plain": {"example": "198.51.100.4\n203.0.113.7\n"}}}})
    async def blocklist(
        days: int = Query(7, ge=1, le=config.RETENTION_DAYS, description="Only IPs seen in the last N days"),
        min_events: int = Query(1, ge=1, description="Only IPs with at least this many events in total"),
    ):
        """Every IP that touched a honeypot recently, one per line. Honeypots have no legitimate users,
        so this is a zero-false-positive list for firewalls, CrowdSec or fail2ban. Cached 5 min."""
        ips = await queries.cache.get(("blocklist", days, min_events), 300,
                                      lambda: queries.blocklist(app.state.db, days, min_events))
        return "\n".join(ips) + ("\n" if ips else "")

    @app.get("/healthz", tags=["ops"], summary="Liveness probe")
    async def healthz():
        """`{"status": "ok"}` while the process serves requests and the event pipeline is alive.
        503 if startup failed or the Kafka consumer thread exited, so Kubernetes restarts the pod.
        Does not fail while MongoDB or Kafka are merely unreachable: those are retried in place."""
        boot = getattr(app.state, "boot_task", None)
        if boot is not None and boot.done() and (boot.cancelled() or boot.exception() is not None):
            raise HTTPException(503, "startup failed")
        pipe = getattr(app.state, "pipeline", None)
        consumer = pipe._consumer if pipe is not None else None
        if consumer is not None and consumer.done() and not pipe._stop.is_set():
            raise HTTPException(503, "Kafka consumer stopped")
        return {"status": "ok"}

    return app


app = create_app()
