# ThreatMap

> **Why this exists:** I built ThreatMap to practise a full stack end to end: honeypots,
> log shipping over WireGuard, Kafka on Kubernetes (Strimzi), Vault-managed secrets, a Python
> async backend, MongoDB and a React/WebGL frontend. It's a learning project, not a security
> product. Two honeypots see the same commodity internet noise that GreyNoise, DShield and
> AbuseIPDB already aggregate from thousands of sensors. The one directly useful output is the
> [blocklist](#blocklist): every IP that touched a honeypot is hostile by definition.

Cowrie (SSH/Telnet) and OpenCanary (HTTP/FTP/MySQL/MSSQL/RDP/Redis) honeypots on two Oracle Cloud
VMs capture real attacks. Events flow over WireGuard → Fluentd → Kafka into a Python backend that
enriches them (MaxMind GeoLite2, AlienVault OTX, Abuse.ch Feodo, AbuseIPDB, Shodan), stores them in
MongoDB and streams them over WebSocket to a 3D globe.

![Architecture](docs/threatmap-architecture.svg)

## Screenshots

Screenshots use synthetic demo data.

![Globe with live feed](docs/threatmap-screen.png)

![Attacker profile](docs/threatmap-attack-detail.png)

![Analytics](docs/threatmap-analytics.png)

---

## What it shows

**Globe.** Each event animates an arc from the attacker's location to the honeypot. The side panel has two tabs:
- **Live feed:** one row per attacker IP, with badges for NEW (first time seen), MULTI (has used several
  protocols), HOT (more than 10 events per minute) and THREAT (in a threat feed or AbuseIPDB score ≥ 50).
- **Today:** today's numbers, the 24h/7d activity chart, top countries, attackers and techniques.

Clicking an attacker opens their profile: the event you clicked, first and last seen, every technique
observed, reputation (AbuseIPDB, threat feeds), Shodan host data and the last 25 events.

**Analytics** (`#analytics`). Every panel uses the same window: today, 7, 30 or 90 days.
- Overview: events, unique IPs, new IPs, share from known threats, logins accepted, commands run.
- Activity: daily volume stacked by protocol, plus a day × hour heatmap.
- Who: top attackers (clickable), countries, hosting networks, protocols, event types.
- What they try: techniques/CVE signatures, usernames, passwords, shell commands, HTTP paths, Redis commands.
- Sensors & pipeline: last event per sensor and protocol, Kafka connection and lag, enrichment queue,
  processed/skipped/failed counts, threat-feed freshness, and API calls and rate limits since restart.

---

## Architecture

### Data model (MongoDB)

| Collection | One document per | Purpose | Expires |
|---|---|---|---|
| `events` | honeypot event | Lean event record (no copied enrichment) | 90 days after the event (`_ts`) |
| `attackers` | source IP | Counters, first/last seen, protocols, per-IP event-type and technique counts, cached AbuseIPDB/Shodan data, last report time | 90 days after last seen |
| `rollups` | (day, dimension, value) | Daily counters behind every dashboard number, e.g. `{dim: "password", day, key: "123456", n}` | 91 days |
| `meta` | — | Schema version, Kafka offsets, persisted AbuseIPDB blacklist | — |

Because events, attackers and rollups expire on the same horizon (`RETENTION_DAYS`), every number on
the dashboard describes the same window. Values like passwords live in `rollups.key`, not in field
names, so attacker-controlled strings can't break updates and no document can grow past 16 MB.

### Pipeline guarantees

- **No silent loss on restart.** Processed Kafka offsets are saved to MongoDB every 10s. On restart the
  consumer resumes from them, so events produced while the backend was down are processed.
  (Manual partition assignment is kept because the cluster's group coordinator is unreliable.)
- **Backpressure, not dropping.** When enrichment falls behind, the consumer waits and Kafka buffers.
- **Replays don't flood the globe.** Events older than `LIVE_BROADCAST_MAX_AGE_S` are stored but not broadcast.
- **Exact per-IP flags.** One atomic `find_one_and_update` per event on `attackers` returns the previous
  state, so new/returning/multi-protocol flags are exact even with concurrent workers. It also brings
  back the cached enrichment in the same round trip.
- **Slow browsers can't stall the pipeline.** Each WebSocket client has its own bounded queue.
- **Poison messages are skipped**, counted and logged. They never cause a reconnect loop.
- **Run exactly one backend replica** (`replicas: 1`, `strategy: Recreate`). With manual assignment, a second
  replica would consume every partition again and double-count.

### Threat intelligence

Feeds only *classify* attackers. Arcs come from real honeypot connections, never from a feed.

| Source | Refresh | Notes |
|---|---|---|
| AlienVault OTX | full load at startup and every 24h; incremental merge every 5 min | IPv4 indicators from subscribed pulses |
| Abuse.ch Feodo Tracker | every 5 min | botnet C2 IPs |
| AbuseIPDB blacklist | at most every 8h (free plan: 5/day) | confidence ≥ 90, persisted in `meta` so restarts don't spend quota |
| AbuseIPDB check | per IP, cached 24h in `attackers` | score ≥ 50 marks the IP as a known threat |
| AbuseIPDB report | per IP, at most once per 24h | Cowrie login/command events only; disable with `ABUSEIPDB_REPORT=false` |
| Shodan host | per IP, cached 30 days in `attackers` | rate-limited to ~1 req/s; host lookups cost no credits on Membership |

Every feed is kept separately and refreshed independently, so a failed or partial refresh never wipes
another feed. When an API returns HTTP 429 the backend pauses calls to it until `Retry-After`. Failed
lookups are not retried for 10 minutes.

---

## Stack

| Layer | Technology |
|---|---|
| Honeypots | [Cowrie](https://github.com/cowrie/cowrie) + [OpenCanary](https://github.com/thinkst/opencanary) (Docker, `--network host`) on two Oracle Cloud E2.1.Micro VMs |
| Log shipping | Fluent-Bit → WireGuard → Fluentd → Kafka (Strimzi) |
| Backend | Python 3.12, FastAPI, kafka-python-ng, PyMongo async API, httpx |
| Persistence | MongoDB ≥ 4.2 (CI tests against 4.4) |
| Frontend | React 18, react-globe.gl, Vite |
| Secrets | HashiCorp Vault + ExternalSecrets |

## Repo structure

```
backend/
  main.py          FastAPI app: routes, startup/shutdown
  pipeline.py      Kafka consumer thread, enrichment workers, offsets, live broadcast
  parsing.py       Cowrie/OpenCanary record → normalised event (pure)
  signatures.py    Technique / CVE payload signatures
  attackers.py     Per-IP upsert, cached AbuseIPDB/Shodan lookups, reporting
  intel.py         Threat feeds and external API clients
  rollups.py       Daily counter buffer + flusher
  queries.py       Read-side queries for the API
  hub.py           WebSocket fan-out
  migrations.py    Versioned one-time data migration (also runnable as a script)
  db.py, geoip.py, config.py
  tests/           Unit tests + integration tests against a real MongoDB
frontend/src/
  App.jsx                    Globe page, live events, routing (#analytics)
  components/GlobeMap.jsx    3D globe
  components/StatsPanel.jsx  Live feed + today panel (desktop side panel / mobile sheet)
  components/AttackerDetail.jsx  Attacker profile modal
  components/AnalyticsPage.jsx   Analytics dashboard
  components/ThreatToast.jsx     Toasts for known threats / high abuse scores
  components/ui.jsx          Shared UI pieces
  lib/theme.js, lib/api.js   Colours/labels, fetch helpers
docs/                        Honeypot setup, backup/restore, roadmap
```

---

## Configuration

### Backend environment variables

| Variable | Default | Description |
|---|---|---|
| `KAFKA_BOOTSTRAP` | `kafka-kafka-bootstrap.kafka.svc.cluster.local:9092` | Kafka bootstrap servers |
| `KAFKA_TOPIC` | `attack-events` | Topic to consume |
| `KAFKA_SECURITY_PROTOCOL` | `PLAINTEXT` | `SASL_PLAINTEXT` or `SASL_SSL` for auth |
| `KAFKA_SASL_MECHANISM` | – | e.g. `SCRAM-SHA-512` |
| `KAFKA_USERNAME` / `KAFKA_PASSWORD` | – | Kafka SCRAM credentials |
| `MONGO_URI` | `mongodb://localhost:27017` | MongoDB connection string |
| `MONGO_DB` | `threatmap` | Database name |
| `GEOIP_DB_PATH` | `/data/GeoLite2-City.mmdb` | MaxMind GeoLite2 City database |
| `OTX_API_KEY` | – | AlienVault OTX key (optional) |
| `ABUSEIPDB_API_KEY` | – | AbuseIPDB key (optional) |
| `ABUSEIPDB_REPORT` | `true` | Auto-report Cowrie attackers to AbuseIPDB |
| `SHODAN_API_KEY` | – | Shodan key (optional) |
| `HOME_LAT` / `HOME_LON` | `45.4654` / `9.1859` | Arc destination on the globe |
| `RETENTION_DAYS` | `90` | Retention for events, attackers and rollups. Changing it later needs the TTL indexes updated (`collMod`) |
| `ENRICHMENT_WORKERS` | `8` | Concurrent enrichment workers |
| `ENRICHMENT_QUEUE_MAXSIZE` | `500` | Queue between Kafka and workers; when full, the consumer waits |
| `LIVE_BROADCAST_MAX_AGE_S` | `120` | Older events (replays) are stored but not sent to the globe |
| `CORS_ORIGINS` | – (CORS off) | Comma-separated origins allowed to call the API from another site. The dashboard uses the same origin and doesn't need it |
| `WS_MAX_CLIENTS` | `100` | Maximum concurrent live-stream clients; further connections are refused |

Frontend: `VITE_WS_URL` overrides the WebSocket URL (default: same host, `/ws/events`). The frontend
container runs nginx as a non-root user and **listens on port 8080**.

### Vault secrets

Secrets live in HashiCorp Vault (KV v2, mount `secret/`) and are synced to Kubernetes with ExternalSecrets.
They are populated by `ansible/tasks/load_threatmap_credentials_into_vault.yml` (Stage 5 playbook), which is
Vault-first: it only prompts for missing keys and auto-generates the MongoDB and Kafka passwords.

| Vault path | Keys |
|---|---|
| `secret/threatmap/otx` | `otx_api_key` |
| `secret/threatmap/abuseipdb` | `api_key` |
| `secret/threatmap/shodan` | `api_key` |
| `secret/threatmap/maxmind` | `license_key`, `account_id` |
| `secret/threatmap/mongodb` | `password` |
| `secret/kafka/threatmap` | `username`, `password` (also written to `threatmap-backend-kafka-secret` in the `kafka` namespace for the Strimzi `KafkaUser`) |

### Access

The app has no built-in login: authentication is done in front of it. In this deployment the frontend,
API and WebSocket sit behind **Keycloak** (OIDC) at the gateway, configured in the cluster repo. If you run
it elsewhere, put an OIDC proxy in front before exposing it, including `/docs` and `/openapi.json` if they
are routed to the backend.

### Security measures in the app

- **Frontend:** nginx runs non-root (`nginx-unprivileged`, port 8080) and sends a strict Content-Security-Policy
  (`'self'` only, no third-party scripts or images), `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy:
  no-referrer` and a restrictive `Permissions-Policy`. Globe textures and country flags are bundled with the app,
  so viewers make no requests to CDNs.
- **Backend:** runs as uid 10001; read-only `GET` API with validated parameters; CORS off by default; capped
  WebSocket clients and per-client queues; bounded response cache, so client-chosen IPs can't grow memory.
- **Attacker-controlled data** (usernames, passwords, commands, HTTP paths) is stored as values, never as
  MongoDB field names, and rendered as text by React (no raw HTML).
- **CI:** GitHub Actions pinned to commit SHAs, read-only token by default, Dependabot for actions,
  pip, npm and base images.

---

## API

Interactive docs are served by the backend at `/docs` (Swagger UI) and `/redoc`; the schema is at `/openapi.json`.

All windows (`days`) are whole UTC days: `1` = today, `7` = today and the previous 6 days. Allowed values: `1, 7, 30, 90`.

| Endpoint | Description |
|---|---|
| `GET /api/events/recent?limit=100` | Latest events (1–500) |
| `GET /api/summary?days=1` | Totals (events, unique/new IPs, known-threat events) and breakdowns: protocols, sensors, software, event types, top countries, IPs, networks, techniques, usernames, passwords, commands, Redis commands, HTTP paths |
| `GET /api/timeseries?days=7` | `daily` (per-protocol counts per day), `hourly` (last 24 hours, ending with the current hour), `heatmap` (7 × 24, weekday × UTC hour) |
| `GET /api/ip/{ip}` | Attacker profile: counters, first/last seen, techniques, event types, reputation, Shodan data, last 25 events |
| `GET /api/health` | Last event per sensor/protocol (green < 5 min, yellow < 30 min, red), pipeline stats, migration status, threat-feed and API status |
| `GET /api/blocklist?days=7&min_events=1` | Plain-text list of attacker IPs (see below) |
| `WS /ws/events` | Live event stream (one JSON event per message) |
| `GET /healthz` | Liveness probe |

### Blocklist

`/api/blocklist` returns every IP seen by a honeypot in the last `days` days, one per line. Nobody
legitimate connects to a honeypot, so this list has no false positives. You can feed it to a firewall,
[CrowdSec](https://www.crowdsec.net/) or fail2ban to protect real servers.

### Live event schema

```json
{
  "timestamp": "2026-11-28T15:30:00.123000+00:00",
  "src_ip": "1.2.3.4",
  "src_lat": 37.5, "src_lon": 127.0,
  "src_country": "South Korea", "src_country_code": "KR", "src_city": "Seoul",
  "dst_lat": 45.4654, "dst_lon": 9.1859,
  "event_type": "cowrie.command.input",
  "protocol": "ssh", "honeypot": "honeypot-eu-01", "software": "cowrie",
  "username": null, "password": null,
  "command": "cat /proc/cpuinfo", "path": null, "duration": null,
  "known_threat": true, "threat_source": "AbuseIPDB", "abuse_score": 100,
  "org": "DigitalOcean, LLC",
  "technique": { "label": "System recon", "cve": null, "tier": "technique" },
  "is_new": false, "is_returning": true, "is_multi": false, "is_hot": false, "previous_count": 14
}
```

`/api/events/recent` returns the same fields except the `is_*` flags and `previous_count`, which are
only known at the moment of the event.

---

## Upgrading existing data (schema v1)

The first start of this version runs a one-time migration in the background, before the Kafka
consumer starts. The API keeps answering while it runs and `/api/health` shows its progress.
**It only adds data:**

1. gives events that never had `_ts` one (they were never expiring), adds a `technique` field next to
   the old `vuln_hint` (with corrected labels), and adds `software`/`org`;
2. builds `attackers` from events and merges in the old `ip_cache`;
3. builds `rollups` from events;
4. drops indexes the new code doesn't use (the previous image recreates its own if you roll back).

Old collections and fields stay where they are, so **rolling back to the previous image is safe**.
Every step is idempotent: if it fails, restart the pod and it resumes. You can also run it by hand:
`kubectl -n threatmap exec deploy/threatmap-backend -- python migrations.py`.

Once you're happy with the new version, **take a backup** ([docs/mongodb-backup-restore.md](docs/mongodb-backup-restore.md))
and reclaim the space. This step is irreversible: it strips the enrichment copied into every old event,
deletes junk events (unknown OpenCanary logtypes) and drops the old `stats` and `ip_cache` collections.

```bash
kubectl -n threatmap exec deploy/threatmap-backend -- python migrations.py --prune-legacy
```

There are no stored Kafka offsets on the first start, so the consumer starts at the end of the topic.
Events produced during that one migration window are not processed.

---

## Development

```bash
# Backend
cd backend
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
docker run -d --rm -p 27099:27017 mongo:4.4          # tests use MONGO_TEST_URI, default localhost:27099
.venv/bin/pytest -q && .venv/bin/ruff check .
uvicorn main:app --reload                             # needs Kafka, MongoDB and a GeoLite2 mmdb

# Frontend (proxies /api and /ws to localhost:8000)
cd frontend
npm ci && npm run dev
```

The integration tests are skipped if no MongoDB is reachable. CI runs lint, backend tests (against MongoDB 4.4)
and the frontend build. Images are published only if all of them pass.

## Honeypot setup

See [docs/honeypot-setup.md](docs/honeypot-setup.md): Oracle Cloud VMs, WireGuard, SSH port migration,
Cowrie and OpenCanary in Docker, Fluent-Bit (TLS + shared key) and end-to-end verification.

**Critical Fluent-Bit setting:** the Forward output to Fluentd must set `time_as_integer On`. Otherwise
Fluent-Bit sends msgpack `EventTime` timestamps, which Fluentd rejects with `skip invalid event` and
silently drops every event.

## Images

Published to GHCR on every push to `main` (after tests pass), tagged `latest` and `sha-<commit>`:

```
ghcr.io/marmila/threatmap-backend
ghcr.io/marmila/threatmap-frontend
```

Pin deployments to a `sha-` tag rather than `latest` so a rollback is one line.
