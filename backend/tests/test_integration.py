"""Tests against a real MongoDB (skipped if none is reachable; see conftest.py)."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx

import migrations
import pipeline
import queries
import rollups
from main import create_app


def _raw(ip="1.2.3.4", eventid="cowrie.login.failed", ts=None, **kw):
    ts = ts or datetime.now(timezone.utc)
    return json.dumps({"eventid": eventid, "src_ip": ip, "timestamp": ts.isoformat(),
                       "honeypot_host": "hp-eu-01", "username": "root", "password": "123456", **kw}).encode()


async def test_new_ip_is_counted_once_under_concurrency(db):
    # Regression: a new IP sending many events within 5 minutes was counted as new each time.
    await asyncio.gather(*(pipeline.process(db, _raw()) for _ in range(30)))
    await rollups.buffer.flush(db)
    s = await queries.summary(db, 1)
    assert s["events"] == 30
    assert s["unique_ips"] == 1
    assert s["new_ips"] == 1
    attacker = await db.attackers.find_one({"_id": "1.2.3.4"})
    assert attacker["events"] == 30
    assert attacker["event_types"] == {"cowrie|login|failed": 30}


async def test_returning_and_multi_protocol_flags(db):
    sent = []
    pipeline.hub.broadcast = sent.append  # capture instead of fan-out
    try:
        await pipeline.process(db, _raw())
        await pipeline.process(db, json.dumps({"logtype": 2000, "src_host": "1.2.3.4",
                                               "logdata": {"USERNAME": "a"}}).encode())
    finally:
        del pipeline.hub.broadcast
    assert sent[0]["is_new"] and not sent[0]["is_returning"]
    assert sent[1]["is_returning"] and sent[1]["is_multi"] and sent[1]["previous_count"] == 1


async def test_replayed_events_are_stored_but_not_broadcast(db):
    sent = []
    pipeline.hub.broadcast = sent.append
    try:
        old = datetime.now(timezone.utc) - timedelta(hours=1)
        assert await pipeline.process(db, _raw(ts=old)) is not None
    finally:
        del pipeline.hub.broadcast
    assert sent == []
    assert await db.events.count_documents({}) == 1


async def test_bad_messages_are_skipped_not_fatal(db):
    for value in (b"not json", b"[]", None, json.dumps({"eventid": "cowrie.login.failed"}).encode()):
        assert await pipeline.process(db, value) is None
    assert pipeline.stats.skipped == 4


async def test_hostile_usernames_do_not_break_counters(db):
    # Regression: credentials were field *names* in one document ("$", "." broke updates; 16MB cap).
    for user in ("$where", "a.b.c", "x" * 5000):
        await pipeline.process(db, _raw(username=user, password=user))
    assert await rollups.buffer.flush(db) > 0
    s = await queries.summary(db, 1)
    assert {u["key"] for u in s["usernames"]} == {"$where", "a.b.c", "x" * 300}


async def test_timeseries_includes_current_hour_and_today(db):
    await pipeline.process(db, _raw())
    await rollups.buffer.flush(db)
    ts = await queries.timeseries(db, 7)
    assert ts["hourly"][-1]["count"] == 1
    assert ts["daily"][-1]["total"] == 1 and len(ts["daily"]) == 7


async def test_api_endpoints(db):
    await pipeline.process(db, _raw(eventid="cowrie.command.input", input="cat /proc/cpuinfo"))
    await rollups.buffer.flush(db)
    app = create_app(start_pipeline=False)
    app.state.db = db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        recent = (await c.get("/api/events/recent?limit=5")).json()
        assert recent[0]["src_ip"] == "1.2.3.4" and "timestamp" in recent[0]
        assert isinstance(recent[0]["dst_lat"], float)  # regression: historical arcs had NaN endpoints
        s = (await c.get("/api/summary?days=7")).json()
        assert s["techniques"][0]["key"] == "System recon"
        assert s["commands"][0]["key"] == "cat /proc/cpuinfo"
        assert (await c.get("/api/summary?days=3")).status_code == 422
        assert (await c.get("/api/events/recent?limit=100000")).status_code == 422
        profile = (await c.get("/api/ip/1.2.3.4")).json()
        assert profile["events"] == 1 and profile["techniques"][0]["label"] == "System recon"
        assert (await c.get("/api/ip/nope")).status_code == 422
        assert (await c.get("/api/ip/8.8.8.8")).status_code == 404
        assert (await c.get("/api/blocklist")).text == "1.2.3.4\n"
        health = (await c.get("/api/health")).json()
        assert health["sensors"][0]["name"] == "hp-eu-01" and health["sensors"][0]["status"] == "green"


async def test_offsets_roundtrip(db):
    pipeline.offsets.mark(0, 41)
    pipeline.offsets.mark(0, 40)  # out-of-order completion never moves the offset back
    pipeline.offsets.mark(1, 7)
    await pipeline.offsets.save(db)
    assert await pipeline.offsets.load(db) == {0: 41, 1: 7}


async def test_migration_of_legacy_data(db):
    now = datetime.now(timezone.utc)
    legacy = {
        "src_ip": "7.7.7.7", "src_lat": 1.0, "src_lon": 2.0, "src_country": "X", "src_country_code": "XX",
        "dst_lat": 45.0, "dst_lon": 9.0, "event_type": "cowrie.command.input", "protocol": "ssh",
        "honeypot": "hp-eu-01", "command": "echo OK", "username": "root", "password": "pw",
        "shodan_org": "Evil Hosting", "shodan_ports": [22], "abuse_isp": "Other ISP", "abuse_score": 90,
        "known_threat": True, "is_hot": False, "previous_count": 3,
        "vuln_hint": {"label": "C2 beacon check", "cve": None, "tier": "technique"},
    }
    await db.events.insert_many([
        {**legacy, "_ts": now, "timestamp": now.isoformat()},
        {**legacy, "_ts": now - timedelta(days=1), "timestamp": (now - timedelta(days=1)).isoformat()},
        # pre-_ts event: should get _ts from its timestamp
        {**legacy, "timestamp": (now - timedelta(days=2)).isoformat().replace("+00:00", "Z")},
        {**legacy, "event_type": "opencanary.unknown", "_ts": now},
    ])
    await db.ip_cache.insert_one({"ip": "7.7.7.7", "abuse_data": {"score": 90}, "abuse_cached_at": now,
                                  "shodan_data": {"org": "Evil Hosting"}, "shodan_cached_at": now})
    await db.stats.insert_one({"_id": "password_counts", "counts": {"pw": 3}})
    await db.events.create_index([("username", 1)])

    await migrations.run(db)
    await migrations.run(db)  # second run is a no-op

    # The automatic migration is additive: old data stays so the previous image still works.
    assert await db.events.count_documents({}) == 4
    assert await db.events.count_documents({"_ts": {"$exists": True}}) == 4
    ev = await db.events.find_one({"event_type": "cowrie.command.input"})
    assert ev["shodan_ports"] == [22] and ev["vuln_hint"]["label"] == "C2 beacon check"
    assert ev["org"] == "Evil Hosting" and ev["software"] == "cowrie"
    assert ev["technique"]["label"] == "Shell liveness check"
    assert {"stats", "ip_cache"} <= set(await db.list_collection_names())

    a = await db.attackers.find_one({"_id": "7.7.7.7"})
    assert a["events"] == 3 and a["abuse"]["score"] == 90 and a["shodan"]["org"] == "Evil Hosting"
    assert a["event_types"] == {"cowrie|command|input": 3}
    assert a["techniques"] == {"Shell liveness check": 3}

    s = await queries.summary(db, 7)
    assert s["events"] == 3 and s["unique_ips"] == 1 and s["new_ips"] == 1
    assert s["passwords"] == [{"key": "pw", "count": 3}]
    assert s["orgs"][0]["key"] == "Evil Hosting"
    assert s["known_threat_events"] == 3
    assert sum(d["total"] for d in (await queries.timeseries(db, 7))["daily"]) == 3

    assert "username_1" not in await db.events.index_information()

    # The manual, irreversible prune removes the legacy data.
    await migrations.prune_legacy(db)
    assert await db.events.count_documents({}) == 3
    ev = await db.events.find_one({})
    assert "shodan_ports" not in ev and "dst_lat" not in ev and "vuln_hint" not in ev
    assert ev["technique"]["label"] == "Shell liveness check"
    names = set(await db.list_collection_names())
    assert "stats" not in names and "ip_cache" not in names
    assert (await queries.summary(db, 7))["events"] == 3  # rollups unaffected
