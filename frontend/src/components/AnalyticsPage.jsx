import { useEffect, useState } from 'react'
import { usePolling } from '../lib/api.js'
import {
  C, MONO, PROTOCOLS, ago, countryName, eventLabel, fmt, pct, protocolColor, protocolLabel, scoreColor, statusColor,
} from '../lib/theme.js'
import { BarList, Bars, Button, Card, Country, Empty, Flag, Label, Segmented, Stat, StatusDot } from './ui.jsx'

const WINDOWS = [[1, 'TODAY'], [7, '7D'], [30, '30D'], [90, '90D']]
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function Section({ title, children }) {
  return (
    <>
      <div style={{ fontSize: 10, letterSpacing: 3, color: C.accent, borderBottom: `1px solid ${C.border}`, padding: '28px 0 8px', marginBottom: 14 }}>{title}</div>
      {children}
    </>
  )
}

function Grid({ cols, isMobile, children }) {
  return <div style={{ display: 'grid', gridTemplateColumns: isMobile ? '1fr' : `repeat(${cols}, minmax(0, 1fr))`, gap: 14 }}>{children}</div>
}

function ActivityChart({ ts, days }) {
  if (!ts) return <Empty />
  if (days === 1) {
    const bars = ts.hourly.map((h) => {
      const hour = new Date(h.hour).getUTCHours()
      return { key: h.hour, label: String(hour).padStart(2, '0'), title: `${String(hour).padStart(2, '0')}:00 UTC · ${fmt(h.count)}`, segments: [{ value: h.count, color: C.amber }] }
    })
    return <Bars bars={bars} height={120} labelEvery={3} />
  }
  const protocols = Object.keys(PROTOCOLS)
  const bars = ts.daily.map((d) => ({
    key: d.date,
    label: d.date.slice(5),
    title: `${d.date} · ${fmt(d.total)}\n${Object.entries(d.protocols).sort((a, b) => b[1] - a[1]).map(([p, n]) => `${protocolLabel(p)} ${fmt(n)}`).join('\n')}`,
    segments: [...protocols, ...Object.keys(d.protocols).filter((p) => !PROTOCOLS[p])]
      .map((p) => ({ value: d.protocols[p] || 0, color: protocolColor(p) })),
  }))
  return (
    <>
      <Bars bars={bars} height={140} labelEvery={days > 30 ? 7 : days > 7 ? 3 : 1} />
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', marginTop: 10 }}>
        {protocols.map((p) => (
          <span key={p} style={{ fontSize: 10, color: C.muted, display: 'flex', alignItems: 'center', gap: 5 }}>
            <span style={{ width: 9, height: 9, background: protocolColor(p), borderRadius: 2 }} />{protocolLabel(p)}
          </span>
        ))}
      </div>
    </>
  )
}

function Heatmap({ matrix }) {
  const max = Math.max(...matrix.flat(), 1)
  return (
    <div style={{ overflowX: 'auto' }}>
      <div style={{ minWidth: 520 }}>
        {matrix.map((row, d) => (
          <div key={d} style={{ display: 'grid', gridTemplateColumns: '34px repeat(24, 1fr)', gap: 2, marginBottom: 2 }}>
            <span style={{ fontSize: 10, color: C.faint }}>{DAYS[d]}</span>
            {row.map((n, h) => (
              <div key={h} title={`${DAYS[d]} ${String(h).padStart(2, '0')}:00 UTC · ${fmt(n)}`}
                style={{ height: 16, borderRadius: 2, background: n ? `rgba(239,68,68,${0.12 + 0.88 * (n / max)})` : C.card }} />
            ))}
          </div>
        ))}
        <div style={{ display: 'grid', gridTemplateColumns: '34px repeat(24, 1fr)', gap: 2 }}>
          <span />
          {Array.from({ length: 24 }, (_, h) => (
            <span key={h} style={{ fontSize: 8, color: C.faint, textAlign: 'center' }}>{h % 6 === 0 ? String(h).padStart(2, '0') : ''}</span>
          ))}
        </div>
      </div>
    </div>
  )
}

function AttackersTable({ rows, onSelectIp, isMobile }) {
  if (!rows?.length) return <Empty />
  const th = { textAlign: 'left', color: C.faint, fontSize: 9, letterSpacing: 1, padding: '0 14px 10px 0', fontWeight: 'normal' }
  const td = { padding: '7px 14px 7px 0', borderTop: `1px solid ${C.border}`, whiteSpace: 'nowrap' }
  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 11 }}>
        <thead><tr>{['IP', 'COUNTRY', 'EVENTS', 'ABUSE', 'FLAGGED BY'].map((h) => <th key={h} style={th}>{h}</th>)}</tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.ip} onClick={() => onSelectIp(r.ip)} style={{ cursor: 'pointer' }}>
              <td style={{ ...td, color: C.blue }}>{r.ip}</td>
              <td style={{ ...td, color: C.muted }}><Flag code={r.country_code} />{isMobile ? r.country_code : countryName(r.country_code)}</td>
              <td style={{ ...td, color: C.accent, fontWeight: 'bold' }}>{fmt(r.count)}</td>
              <td style={{ ...td, color: r.abuse_score != null ? scoreColor(r.abuse_score) : C.faint }}>{r.abuse_score ?? '—'}</td>
              <td style={{ ...td, color: r.threat_source ? C.red : C.faint, maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis' }}>{r.threat_source || '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Freshness({ rows, format = (n) => n }) {
  if (!rows?.length) return <Empty>No data yet</Empty>
  return rows.map((r) => (
    <div key={r.name} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11, marginBottom: 8 }}>
      <span style={{ color: C.muted }}>{format(r.name)}</span>
      <span style={{ display: 'flex', alignItems: 'center', gap: 8, color: C.faint }}>{ago(r.last_seen)} <StatusDot color={statusColor(r.status)} /></span>
    </div>
  ))
}

function KV({ k, v, color = C.muted }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, marginBottom: 6, gap: 10 }}>
      <span style={{ color: C.faint }}>{k}</span><span style={{ color, textAlign: 'right' }}>{v}</span>
    </div>
  )
}

function PipelineCard({ health }) {
  if (!health) return <Card title="PIPELINE"><Empty>Loading…</Empty></Card>
  const p = health.pipeline
  const intel = health.intel
  const lag = p.kafka_lag
  return (
    <Card title="PIPELINE">
      <KV k="KAFKA" v={p.kafka_connected ? 'connected' : 'disconnected'} color={p.kafka_connected ? C.accent : C.red} />
      <KV k="CONSUMER LAG" v={lag == null ? '—' : fmt(lag)} color={lag > 1000 ? C.orange : C.muted} />
      <KV k="ENRICHMENT QUEUE" v={fmt(p.queue)} />
      <KV k="PROCESSED / SKIPPED / FAILED" v={`${fmt(p.processed)} / ${fmt(p.skipped)} / ${fmt(p.failed)}`} color={p.failed ? C.orange : C.muted} />
      <KV k="LAST EVENT" v={ago(p.last_event_at)} />
      <KV k="LIVE VIEWERS" v={fmt(p.ws_clients)} />
      <Label style={{ marginTop: 14 }}>THREAT FEEDS</Label>
      {Object.entries(intel.feeds).map(([name, f]) => (
        <KV key={name} k={name.toUpperCase()} v={`${fmt(f.ips)} IPs · ${f.updated ? ago(f.updated) : 'never'}`} color={f.ips ? C.muted : C.orange} />
      ))}
      <Label style={{ marginTop: 14 }}>API CALLS SINCE RESTART</Label>
      {[['ABUSEIPDB CHECK', intel.abuseipdb], ['ABUSEIPDB REPORT', intel.abuseipdb_reports], ['SHODAN', intel.shodan]].map(([k, g]) => (
        <KV key={k} k={k} v={g.blocked_until ? `rate-limited until ${new Date(g.blocked_until).toLocaleTimeString()}` : `${fmt(g.calls)} calls · ${fmt(g.errors)} errors`}
          color={g.blocked_until ? C.orange : C.muted} />
      ))}
    </Card>
  )
}

export default function AnalyticsPage({ onBack, onSelectIp, isMobile }) {
  const [days, setDays] = useState(7)
  const { data: s, loading, reload } = usePolling(`/api/summary?days=${days}`, 300000)
  const { data: ts } = usePolling(`/api/timeseries?days=${days}`, 300000)
  const { data: health } = usePolling('/api/health', 30000)

  useEffect(() => {
    const prev = document.body.style.overflow
    document.body.style.overflow = 'auto'
    return () => { document.body.style.overflow = prev }
  }, [])

  const eventCount = (type) => s?.event_types.find((t) => t.key === type)?.count || 0
  const windowLabel = WINDOWS.find(([d]) => d === days)[1]
  const migrating = health?.migration?.status === 'running'

  return (
    <div style={{ background: C.bg, minHeight: '100vh', color: C.text, fontFamily: MONO }}>
      <div style={{ maxWidth: 1400, margin: '0 auto', padding: isMobile ? 16 : '24px 32px 48px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 16 }}>
            <Button onClick={onBack}>← GLOBE</Button>
            <span style={{ fontSize: isMobile ? 13 : 17, letterSpacing: 4, color: C.accent }}>ANALYTICS</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <Segmented options={WINDOWS} value={days} onChange={setDays} />
            <Button onClick={reload}>{loading ? '…' : '↺'}</Button>
          </div>
        </div>
        <div style={{ fontSize: 10, color: C.faint, marginTop: 8 }}>
          Windows are whole UTC days. Data is kept for 90 days.
        </div>
        {migrating && (
          <div style={{ marginTop: 12, padding: 10, border: `1px solid ${C.amber}`, color: C.amber, fontSize: 11, borderRadius: 4 }}>
            Data migration in progress ({health.migration.step}). Numbers will be incomplete until it finishes.
          </div>
        )}

        <Section title={`OVERVIEW · ${windowLabel}`}>
          <div style={{ display: 'grid', gridTemplateColumns: isMobile ? '1fr 1fr' : 'repeat(6, minmax(0,1fr))', gap: 12 }}>
            <Stat label="EVENTS" value={s?.events} />
            <Stat label="UNIQUE IPs" value={s?.unique_ips} color={C.violet} />
            <Stat label="NEW IPs" value={s?.new_ips} color={C.accent} sub="first seen in window" />
            <Stat label="FROM KNOWN THREATS" value={s ? pct(s.known_threat_events, s.events) : null} color={C.red} sub={s && `${fmt(s.known_threat_events)} events`} />
            <Stat label="LOGINS ACCEPTED" value={s && eventCount('cowrie.login.success')} color={C.orange} sub="by the SSH honeypot" />
            <Stat label="COMMANDS RUN" value={s && eventCount('cowrie.command.input')} color={C.orange} sub="interactive sessions" />
          </div>
        </Section>

        <Section title={days === 1 ? 'ACTIVITY · LAST 24 HOURS (UTC)' : `ACTIVITY BY PROTOCOL · ${windowLabel}`}>
          <Grid cols={days === 1 ? 1 : 2} isMobile={isMobile}>
            <Card><ActivityChart ts={ts} days={days} /></Card>
            {days > 1 && <Card title="WHEN (DAY × HOUR, UTC)">{ts ? <Heatmap matrix={ts.heatmap} /> : <Empty />}</Card>}
          </Grid>
        </Section>

        <Section title="WHO">
          <Grid cols={3} isMobile={isMobile}>
            <Card title="TOP ATTACKERS" color={C.blue} style={{ gridColumn: isMobile ? undefined : 'span 2' }}>
              <AttackersTable rows={s?.ips} onSelectIp={onSelectIp} isMobile={isMobile} />
            </Card>
            <Card title="COUNTRIES"><BarList rows={s?.countries.map((c) => ({ ...c, label: <Country code={c.key} /> }))} /></Card>
            <Card title="NETWORKS / HOSTING" color={C.violet}><BarList rows={s?.orgs} color={C.violet} /></Card>
            <Card title="PROTOCOLS">
              <BarList rows={s?.protocols.map((p) => ({ ...p, label: protocolLabel(p.key) }))} colorOf={(r) => protocolColor(r.key)} />
            </Card>
            <Card title="EVENT TYPES">
              <BarList rows={s?.event_types.map((e) => ({ ...e, label: eventLabel(e.key) }))} color={C.amber} />
            </Card>
          </Grid>
        </Section>

        <Section title="WHAT THEY TRY">
          <Grid cols={3} isMobile={isMobile}>
            <Card title="TECHNIQUES" color={C.red}>
              <BarList rows={s?.techniques.map((t) => ({ ...t, label: t.cve ? `${t.key} · ${t.cve}` : t.key }))}
                colorOf={(r) => (r.tier === 'cve' ? C.red : C.violet)} />
            </Card>
            <Card title="USERNAMES" color={C.amber}><BarList rows={s?.usernames} color={C.amber} /></Card>
            <Card title="PASSWORDS" color={C.orange}><BarList rows={s?.passwords} color={C.orange} /></Card>
            <Card title="SHELL COMMANDS" color={C.orange}><BarList rows={s?.commands} color={C.orange} empty="No shell commands in this window" /></Card>
            <Card title="HTTP PATHS" color={C.violet}><BarList rows={s?.http_paths} color={C.violet} empty="No HTTP probes in this window" /></Card>
            <Card title="REDIS COMMANDS" color="#fb923c"><BarList rows={s?.redis_commands} color="#fb923c" empty="No Redis commands in this window" /></Card>
          </Grid>
        </Section>

        <Section title="SENSORS & PIPELINE">
          <Grid cols={3} isMobile={isMobile}>
            <Card title="SENSORS">
              <Freshness rows={health?.sensors} />
              {s?.honeypots?.length > 0 && <>
                <Label style={{ marginTop: 14 }}>EVENTS · {windowLabel}</Label>
                <BarList rows={s.honeypots} color={C.blue} />
              </>}
            </Card>
            <Card title="PROTOCOLS LAST SEEN"><Freshness rows={health?.protocols} format={protocolLabel} /></Card>
            <PipelineCard health={health} />
          </Grid>
          <div style={{ fontSize: 10, color: C.faint, marginTop: 14 }}>
            Blocklist of every IP seen in the last 7 days: <a href="/api/blocklist?days=7" style={{ color: C.accent }}>/api/blocklist?days=7</a>{' '}
            (plain text, one IP per line, for firewalls, CrowdSec or fail2ban).
          </div>
        </Section>
      </div>
    </div>
  )
}
