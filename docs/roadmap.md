# ThreatMap — Roadmap

Backlog of planned improvements, grouped by area.

---

## Alerts

- **Telegram bot** — push notification on `cowrie.login.success`, `known_threat=true`, or `abuse_score >= 90`; backend webhook call after enrichment in `pipeline.process()`. No dashboard watching required.
- **Daily digest** — automated morning message: yesterday's event count, unique IPs, top country, known threat hits, AbuseIPDB quota used. Single Telegram message, cron-triggered or backend-scheduled.
- **Honeypot health alert** — if no events arrive in N minutes, send an alert; detects Fluent-Bit crash, WireGuard drop, or Kafka issue silently killing the pipeline. `/api/health` already exposes per-sensor freshness, Kafka lag and failure counts, so this is just a poller + notifier.
- **Quota warning** — alert when AbuseIPDB/Shodan report HTTP 429 (`/api/health` → `intel.*.blocked_until`).

---

## New honeypot protocols (OpenCanary)

Each needs: OCI ingress rule, iptables rule, OpenCanary config key, `OPENCANARY_LOGTYPES` entry in `backend/parsing.py`, colour/label in `frontend/src/lib/theme.js`.

- **VNC** (port 5900) — common on exposed home servers and Raspberry Pis
- **Elasticsearch** (port 9200) — data exfiltration probes, index deletion attacks
- **HTTP Proxy** (port 8080) — already in `OPENCANARY_LOGTYPES` (logtype 4000), just needs enabling in OpenCanary config

---

## New honeypot software

- **WordPress honeypot** — fake `/wp-login.php` + `/wp-admin` that logs credential stuffing attempts; WordPress is 40% of the web so every scanner probes it; WPot or a simple Flask app; completely different attacker population from Cowrie SSH with real credential lists being sprayed
- **Docker API honeypot** (port 2375) — fake exposed Docker daemon; captures cloud-native attackers trying to escape to host via unauthenticated Docker socket; very real attack pattern against misconfigured servers
- **Kubernetes API honeypot** (port 6443) — fake k8s apiserver returning plausible cluster info; nation-state and automated scanners probe for exposed clusters; a hit here is a notable event
- **Conpot (ICS/SCADA)** — Modbus (port 502), S7 (port 102); completely different threat category capturing OT/ICS targeting; even one hit per week is alarming; exposes nation-state level scanning activity
- **Mailoney (SMTP)** — captures spam relay attempts and phishing infrastructure; completely different attacker population from SSH/HTTP; port 25
- **Dionaea** — captures actual malware binaries dropped during exploit attempts; stores samples with SHA256; correlate with Malware Bazaar
- **Cowrie fake filesystem + download capture** — enable Cowrie's fake filesystem so attackers can browse and "download" files; capture what they wget/curl during sessions (actual malware dropped on the honeypot)

---

## Security

- **Isolate the honeypot VMs from the homelab** — the VMs are meant to be compromised, yet their WireGuard peers can reach the whole LAN. On the WireGuard hub, allow each honeypot peer only `10.0.0.66:24224` (Fluentd) and drop everything else; restrict real SSH (2222) to a trusted IP or the tunnel. Highest-priority item.
- **Keycloak OIDC** — oauth2-proxy + the in-cluster Keycloak in front of the frontend, `/api`, `/ws` and `/docs` via the Gateway API HTTPRoute; keep `/healthz` open for probes. Decide how machines fetch `/api/blocklist` (internal-only route or a service account).
- **NetworkPolicies** — default-deny in the `threatmap` namespace (Cilium), then allow frontend → backend, backend → MongoDB/Kafka, backend → internet:443 for threat feeds.
- **Fluent-Bit TLS verification** — Fluent-Bit runs with `tls.verify Off`; ship Fluentd's CA to the VMs and turn verification on.

---

## Infrastructure

- **Third VM in different region** (US East or Asia Pacific) — different attacker populations and timing patterns; adds a third arc origin on the globe; exposes geographic targeting differences
- **MongoDB backup to RustFS** — migrate daily cron backup (currently mongodump → SCP to honeypot) to S3-compatible RustFS for proper offsite storage
- **Do not scale the backend horizontally** — the consumer uses manual partition assignment (the group coordinator is broken), so every replica would consume every partition and double-count. Run exactly one replica (`replicas: 1`, `strategy: Recreate`). Scaling would first need a working consumer group.
- **AbuseIPDB threshold gating** — only call AbuseIPDB for IPs with >= 3 events in the last hour; cuts quota usage significantly without losing coverage on serious attackers

---

## Intelligence

- **Interaction depth score** — score each attacker by engagement level: connection=1, auth attempt=2, login success=5, command executed=10, file downloaded=20; surface "engaged attackers" vs mass scanners in the feed; pure backend enrichment, no new infrastructure
- **MITRE ATT&CK mapping** — formalize `technique` labels to ATT&CK tactics and technique IDs (T1110 brute force, T1059 command execution, T1105 file transfer, etc.); show tactic in event detail modal; makes the tool speak the language of actual threat intel reports
- **HaveIBeenPwned credential check** — on `cowrie.login.success`, check the password against HIBP's k-anonymity password API (free, no PII sent); surface "this password appears in 14M breach records" in event detail; tracks whether attackers use real-world leaked credentials
- **Canary credentials** — plant specific fake username/password combos in Cowrie `userdb.txt`; if those exact credentials later appear in attacks from a different IP, it means someone harvested and redistributed them; tracks credential laundering in the wild
- **Campaign detection** — group IPs by ASN + time window + credential patterns; surface "these 40 IPs are one scan campaign" vs random internet noise; store as `campaigns` collection in MongoDB
- **Attacker persistence tracking** — which IPs return day after day? Flag IPs seen on 3+ distinct calendar days as persistent; different threat model from one-shot scanners
- **Credential intelligence** — distinguish password spraying (same password, many IPs = coordinated campaign) from credential stuffing (many passwords, one IP = targeted brute force); expose in analytics
- **HTTP POST body capture** — OpenCanary HTTP honeypot logs path but not request body; capture login form payloads to see actual credentials being stuffed against the fake NAS
- **Password pattern grouping** — cluster top passwords by pattern (numeric-only, `admin`-variants, keyboard walks like `qwerty123`, default router passwords) instead of showing raw values
- **JA4 SSH fingerprinting** — Cowrie supports `ja4h` client fingerprinting; already appears in some events as `cowrie.direct-tcpip.ja4h`; parse and store the fingerprint to identify scanner tooling across IPs
- **ip-api.com proxy/hosting classification** — free, no API key, classifies IPs as hosting/datacenter vs residential/mobile; most attackers are datacenter, residential hits are notable; `proxy` and `hosting` flags available in the free JSON endpoint
- **Passive DNS** — on repeat attacker IPs, track hostname changes over time; a scanner that changes IPs but keeps the same hostname is still identifiable

---

## Globe & Visualization

- **Mobile flat map** — on small screens replace the 3D globe with a flat world map (deck.gl or SVG); the globe is hard to interact with on touch; data layer stays identical, renderer swaps based on viewport; required for mobile usability.
- **Multi-protocol attacker journey** — for an IP that hits more than one protocol in the same session window, show the sequence on the globe (port 22 → port 80 → port 3389); illustrates reconnaissance patterns vs targeted attacks
- **ASN attack bubble chart** — replace or complement the top orgs table with a bubble chart where bubble size = event volume from that ASN; click to drill into IPs from that network; makes network-level attack patterns immediately visual
- **Heatmap overlay** — attack density glow on countries, togglable layer on the 3D globe
- **Camera pan on login.success** — globe briefly auto-rotates to the origin country when a successful login is detected
- **Historical replay** — scrub a timeline slider and watch the arcs replay; useful for visualizing attack waves and campaign timing
- **Country drill-down** — click a country on the globe to see all attacks from it: top IPs, protocols, techniques, trend over time

---

## Analytics page

- **Attack wave detection** — show events-per-minute chart to surface burst attacks vs steady background noise
- **Returning attacker rate** — what % of today's IPs were also seen yesterday, last week? Tracks whether the attacker pool is rotating or persistent

---

## Data quality

- **ASN enrichment** — add ASN number and name from a local database (ip2asn or MaxMind ASN mmdb, free); cheaper than Shodan for org-level classification
- **Hosting vs residential classification** — tag IPs as cloud/VPS/datacenter vs residential based on ASN type; most scanners are datacenter, targeted attacks sometimes come from residential proxies
- **Event deduplication** — cowrie.session.connect → cowrie.login.failed → cowrie.login.success from the same session is currently 3 events; optionally collapse into one enriched session record
