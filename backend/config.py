"""All runtime configuration, read once from the environment."""
import os


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "kafka-kafka-bootstrap.kafka.svc.cluster.local:9092")
KAFKA_TOPIC = os.getenv("KAFKA_TOPIC", "attack-events")
KAFKA_SECURITY_PROTOCOL = os.getenv("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
KAFKA_SASL_MECHANISM = os.getenv("KAFKA_SASL_MECHANISM", "")
KAFKA_USERNAME = os.getenv("KAFKA_USERNAME", "")
KAFKA_PASSWORD = os.getenv("KAFKA_PASSWORD", "")

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "threatmap")

GEOIP_DB_PATH = os.getenv("GEOIP_DB_PATH", "/data/GeoLite2-City.mmdb")

OTX_API_KEY = os.getenv("OTX_API_KEY", "")
ABUSEIPDB_API_KEY = os.getenv("ABUSEIPDB_API_KEY", "")
SHODAN_API_KEY = os.getenv("SHODAN_API_KEY", "")
# Auto-report attacking IPs to AbuseIPDB. On by default to preserve previous behaviour.
ABUSEIPDB_REPORT = os.getenv("ABUSEIPDB_REPORT", "true").lower() in ("1", "true", "yes")

HOME_LAT = _float("HOME_LAT", 45.4654)
HOME_LON = _float("HOME_LON", 9.1859)

ENRICHMENT_WORKERS = _int("ENRICHMENT_WORKERS", 8)
ENRICHMENT_QUEUE_MAXSIZE = _int("ENRICHMENT_QUEUE_MAXSIZE", 500)

# Events, attackers and rollups all expire on the same horizon, so every number
# the dashboard shows describes the same window.
RETENTION_DAYS = _int("RETENTION_DAYS", 90)

# Events older than this (e.g. replayed from Kafka after downtime) are stored but
# not broadcast, so the globe only animates what is happening now.
LIVE_BROADCAST_MAX_AGE_S = _int("LIVE_BROADCAST_MAX_AGE_S", 120)

# The dashboard calls the API on its own origin, so no CORS is needed by default.
# Set a comma-separated list only if another site must call the API from a browser.
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

# Cap on concurrent live-stream clients; extra connections are refused.
WS_MAX_CLIENTS = _int("WS_MAX_CLIENTS", 100)
