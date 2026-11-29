import asyncio
import ipaddress
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, WebSocket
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
            await ensure_indexes(db)
            try:
                await migrations.run(db)
            except Exception:
                pass  # logged in migrations; new events are still written in the new format
            await pipeline.start()

        if start_pipeline:
            tasks += [
                asyncio.create_task(boot()),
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

    app = FastAPI(title="ThreatMap", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["GET"], allow_headers=["*"])

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket):
        await hub.serve(websocket)

    @app.get("/api/events/recent")
    async def recent_events(limit: int = Query(100, ge=1, le=500)):
        return await queries.cache.get(("recent", limit), 5, lambda: queries.recent_events(app.state.db, limit))

    @app.get("/api/summary")
    async def summary(days: int = 1):
        days = _window(days)
        return await queries.cache.get(("summary", days), 30 if days == 1 else 300,
                                       lambda: queries.summary(app.state.db, days))

    @app.get("/api/timeseries")
    async def timeseries(days: int = 7):
        days = _window(days)
        return await queries.cache.get(("timeseries", days), 30, lambda: queries.timeseries(app.state.db, days))

    @app.get("/api/ip/{ip}")
    async def ip_profile(ip: str):
        try:
            ip = str(ipaddress.ip_address(ip))
        except ValueError:
            raise HTTPException(422, "invalid IP address") from None
        profile = await queries.ip_profile(app.state.db, ip)
        if profile is None:
            raise HTTPException(404, "IP not seen")
        return profile

    @app.get("/api/health")
    async def health():
        return await queries.cache.get(("health",), 10, lambda: queries.health(app.state.db))

    @app.get("/api/blocklist", response_class=PlainTextResponse)
    async def blocklist(days: int = Query(7, ge=1, le=config.RETENTION_DAYS), min_events: int = Query(1, ge=1)):
        """Every IP that touched a honeypot recently. Honeypots have no legitimate users,
        so this is a zero-false-positive list for firewalls, CrowdSec or fail2ban."""
        ips = await queries.cache.get(("blocklist", days, min_events), 300,
                                      lambda: queries.blocklist(app.state.db, days, min_events))
        return "\n".join(ips) + ("\n" if ips else "")

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    return app


app = create_app()
