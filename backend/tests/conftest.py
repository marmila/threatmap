import os
import sys
import uuid
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Never call real APIs from tests.
for var in ("OTX_API_KEY", "ABUSEIPDB_API_KEY", "SHODAN_API_KEY"):
    os.environ[var] = ""

MONGO_TEST_URI = os.getenv("MONGO_TEST_URI", "mongodb://localhost:27099")

GEO = {"lat": 52.52, "lon": 13.40, "country": "Germany", "country_code": "DE", "city": "Berlin"}


@pytest.fixture(autouse=True)
def _reset_singletons(monkeypatch):
    import geoip
    import intel
    import pipeline
    import queries
    import rollups

    monkeypatch.setattr(geoip, "lookup", lambda ip: dict(GEO))
    rollups.buffer.drain()
    pipeline.stats.__init__()
    pipeline.velocity.__init__()
    pipeline.offsets.__init__()
    intel.feeds.__init__()
    queries.cache.__init__()
    yield


@pytest_asyncio.fixture
async def db():
    from pymongo import AsyncMongoClient

    client = AsyncMongoClient(MONGO_TEST_URI, tz_aware=True, serverSelectionTimeoutMS=2000)
    try:
        await client.admin.command("ping")
    except Exception:
        await client.close()
        pytest.skip(f"MongoDB not reachable at {MONGO_TEST_URI}")
    name = f"threatmap_test_{uuid.uuid4().hex[:8]}"
    database = client[name]
    import db as dbmod

    await dbmod.ensure_indexes(database)
    yield database
    await client.drop_database(name)
    await client.close()
