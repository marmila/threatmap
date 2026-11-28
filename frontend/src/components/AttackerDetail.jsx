import { useEffect, useState } from 'react'
import { getJSON } from '../lib/api.js'
import { C, MONO, ago, eventColor, eventLabel, fmt, protocolColor, protocolLabel, scoreColor } from '../lib/theme.js'
import { Badge, Country } from './ui.jsx'

function Section({ title, color = C.accent, children }) {
  return (
    <div style={{ marginBottom: 16 }}>
      <div style={{ color, fontSize: 9, letterSpacing: 2, borderBottom: `1px solid ${C.border}`, paddingBottom: 4, marginBottom: 8 }}>{title}</div>
      {children}
    </div>
  )
}

function Row({ k, v, color = C.text }) {
  if (v === null || v === undefined || v === '' || (Array.isArray(v) && !v.length)) return null
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, marginBottom: 4, fontSize: 11 }}>
      <span style={{ color: C.faint, flexShrink: 0 }}>{k}</span>
      <span style={{ color, textAlign: 'right', wordBreak: 'break-all' }}>{Array.isArray(v) ? v.join(', ') : v}</span>
    </div>
  )
}

const date = (d) => (d ? new Date(d).toLocaleString() : null)

// Modal for one attacker IP. `event` (optional) is the specific event that was clicked.
export default function AttackerDetail({ ip, event, onClose, isMobile }) {
  const [profile, setProfile] = useState(null)
  const [error, setError] = useState(null)

  useEffect(() => {
    const onKey = (e) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  useEffect(() => {
    setProfile(null); setError(null)
    if (!ip) return
    getJSON(`/api/ip/${encodeURIComponent(ip)}`).then(setProfile).catch(setError)
  }, [ip])

  if (!ip) return null
  const p = profile
  const abuse = p?.abuse
  const shodan = p?.shodan

  return (
    <>
      <div onClick={onClose} style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.6)', zIndex: 30 }} />
      <div style={{
        position: 'fixed', zIndex: 31, fontFamily: MONO, background: 'rgba(15,17,23,0.98)', overflowY: 'auto',
        border: `1px solid ${C.border}`,
        ...(isMobile
          ? { inset: 0, padding: '16px 14px 32px' }
          : { top: '50%', left: '50%', transform: 'translate(-50%,-50%)', width: 440, maxHeight: '86vh', borderRadius: 8, padding: 20 }),
      }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <span style={{ color: C.blue, fontSize: 15, fontWeight: 'bold' }}>{ip}</span>
          <button onClick={onClose} style={{ background: C.border, border: 'none', color: C.muted, cursor: 'pointer', fontSize: 14, padding: '4px 10px', borderRadius: 4 }}>✕</button>
        </div>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 14 }}>
          {p?.threat_source && <Badge color={C.red}>KNOWN THREAT</Badge>}
          {abuse?.is_tor && <Badge color={C.violet}>TOR</Badge>}
          {p?.protocols?.map((x) => <Badge key={x} color={protocolColor(x)}>{protocolLabel(x)}</Badge>)}
        </div>

        {event && (
          <Section title={`THIS EVENT · ${eventLabel(event.event_type).toUpperCase()}`} color={eventColor(event.event_type)}>
            <Row k="TIME" v={date(event.timestamp)} />
            <Row k="SENSOR" v={event.honeypot} />
            <Row k="TECHNIQUE" v={event.technique && `${event.technique.label}${event.technique.cve ? ` · ${event.technique.cve}` : ''}`}
              color={event.technique?.tier === 'cve' ? C.red : C.violet} />
            <Row k="USERNAME" v={event.username} />
            <Row k="PASSWORD" v={event.password} color={C.orange} />
            <Row k="COMMAND" v={event.command} color={C.orange} />
            <Row k="PATH" v={event.path} color={C.violet} />
          </Section>
        )}

        {error && <div style={{ color: C.red, fontSize: 11 }}>Could not load attacker profile.</div>}
        {!p && !error && <div style={{ color: C.faint, fontSize: 11 }}>Loading…</div>}

        {p && (
          <>
            <Section title="ATTACKER">
              <Row k="COUNTRY" v={<Country code={p.country_code} />} />
              <Row k="EVENTS (RETENTION)" v={fmt(p.events)} color={C.red} />
              <Row k="FIRST SEEN" v={date(p.first_seen)} />
              <Row k="LAST SEEN" v={p.last_seen && `${date(p.last_seen)} (${ago(p.last_seen)})`} />
              <Row k="REPORTED TO ABUSEIPDB" v={date(p.reported_at)} color={C.dim} />
            </Section>

            {p.techniques.length > 0 && (
              <Section title="TECHNIQUES OBSERVED">
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {p.techniques.map((t) => (
                    <Badge key={t.label} color={t.tier === 'cve' ? C.red : C.violet}>
                      {t.label}{t.cve ? ` · ${t.cve}` : ''} ×{fmt(t.count)}
                    </Badge>
                  ))}
                </div>
              </Section>
            )}

            {(p.threat_source || abuse) && (
              <Section title="REPUTATION" color={C.orange}>
                <Row k="FLAGGED BY" v={p.threat_source} color={C.red} />
                {abuse && <>
                  <Row k="ABUSEIPDB SCORE" v={`${abuse.score}/100`} color={scoreColor(abuse.score)} />
                  <Row k="REPORTS (90D)" v={abuse.total_reports ? fmt(abuse.total_reports) : null} />
                  <Row k="REPORTERS" v={abuse.distinct_users ? fmt(abuse.distinct_users) : null} />
                  <Row k="ISP" v={abuse.isp} color={C.muted} />
                  <Row k="USAGE" v={abuse.usage_type} color={C.muted} />
                </>}
              </Section>
            )}

            {shodan && Object.keys(shodan).length > 0 && (
              <Section title="SHODAN" color="#22d3ee">
                <Row k="ORG" v={shodan.org} color={C.muted} />
                <Row k="OS" v={shodan.os} color={C.muted} />
                <Row k="OPEN PORTS" v={shodan.ports?.slice(0, 15)} color={C.muted} />
                <Row k="SOFTWARE" v={shodan.banners} color="#38bdf8" />
                <Row k="HOSTNAMES" v={shodan.hostnames?.slice(0, 3)} color={C.muted} />
                <Row k="TAGS" v={shodan.tags} color={C.orange} />
                <Row k={`CVEs (${shodan.vulns?.length || 0})`} v={shodan.vulns?.slice(0, 5)} color={C.red} />
              </Section>
            )}

            {p.recent.length > 0 && (
              <Section title={`RECENT EVENTS (${p.recent.length})`}>
                {p.recent.map((e, i) => (
                  <div key={i} style={{ display: 'flex', gap: 8, fontSize: 10, marginBottom: 3, borderLeft: `2px solid ${eventColor(e.event_type)}`, paddingLeft: 6 }}>
                    <span style={{ color: C.faint, flexShrink: 0 }}>{new Date(e.timestamp).toLocaleString()}</span>
                    <span style={{ color: C.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {eventLabel(e.event_type)}{e.username ? ` · ${e.username}` : ''}{e.command ? ` · ${e.command}` : ''}{e.path ? ` · ${e.path}` : ''}
                    </span>
                  </div>
                ))}
              </Section>
            )}

            <div style={{ display: 'flex', gap: 14, fontSize: 10 }}>
              <a href={`https://www.abuseipdb.com/check/${ip}`} target="_blank" rel="noreferrer" style={{ color: C.orange }}>AbuseIPDB ↗</a>
              <a href={`https://otx.alienvault.com/indicator/ip/${ip}`} target="_blank" rel="noreferrer" style={{ color: C.violet }}>OTX ↗</a>
              <a href={`https://www.shodan.io/host/${ip}`} target="_blank" rel="noreferrer" style={{ color: '#22d3ee' }}>Shodan ↗</a>
            </div>
          </>
        )}
      </div>
    </>
  )
}
