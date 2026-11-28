import { useMemo, useState } from 'react'
import { C, MONO, ago, eventColor, eventLabel, fmt, pct, protocolColor, protocolLabel } from '../lib/theme.js'
import { BarList, Badge, Bars, Country, Flag, Label, Segmented } from './ui.jsx'

function Feed({ events, onSelect, isMobile, now }) {
  const [paused, setPaused] = useState(null) // frozen copy of events while paused
  const [protocol, setProtocol] = useState(null)
  const source = paused || events

  const rows = useMemo(() => {
    const counts = {}
    const filtered = source.filter((e) => !protocol || e.protocol === protocol)
    for (const e of filtered) counts[e.src_ip] = (counts[e.src_ip] || 0) + 1
    const seen = new Set()
    const out = []
    for (const e of filtered) {
      if (seen.has(e.src_ip)) continue
      seen.add(e.src_ip)
      out.push({ ...e, _count: counts[e.src_ip] })
      if (out.length >= (isMobile ? 15 : 30)) break
    }
    return out
  }, [source, protocol, isMobile])

  const perMin = events.filter((e) => now - new Date(e.timestamp).getTime() < 60000).length
  const protocols = [...new Set(events.map((e) => e.protocol))].filter(Boolean)

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6, minHeight: 0 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 11 }}>
        <span style={{ color: paused ? C.amber : C.faint }}>
          {paused
            ? `PAUSED · +${events.filter((e) => !paused[0] || new Date(e.timestamp) > new Date(paused[0].timestamp)).length} new`
            : `${perMin}/min live`}
        </span>
        <button onClick={() => setPaused(paused ? null : events)} style={{
          background: 'none', border: `1px solid ${C.border}`, color: C.muted, cursor: 'pointer',
          fontSize: 10, padding: '2px 6px', borderRadius: 3, fontFamily: MONO,
        }}>{paused ? '▶ RESUME' : '⏸ PAUSE'}</button>
      </div>
      {protocols.length > 1 && (
        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
          {protocols.map((p) => (
            <span key={p} onClick={() => setProtocol(protocol === p ? null : p)} style={{ cursor: 'pointer', opacity: protocol && protocol !== p ? 0.35 : 1 }}>
              <Badge color={protocolColor(p)}>{protocolLabel(p)}</Badge>
            </span>
          ))}
        </div>
      )}
      {rows.length === 0 && <div style={{ color: C.faint, fontSize: 11 }}>Waiting for events…</div>}
      {rows.map((e) => (
        <div key={e.src_ip} onClick={() => onSelect(e)} style={{
          padding: '6px 8px', background: '#13161f', borderRadius: 4, fontSize: 11, cursor: 'pointer',
          borderLeft: `2px solid ${eventColor(e.event_type)}`,
        }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
            <span style={{ color: C.blue }}>{e.src_ip}</span>
            <span style={{ display: 'flex', gap: 3 }}>
              {e._count > 1 && <Badge color={C.dim}>×{e._count}</Badge>}
              {e.is_hot && <Badge color={C.orange}>HOT</Badge>}
              {e.is_multi && <Badge color="#818cf8">MULTI</Badge>}
              {e.is_new && <Badge color={C.accent}>NEW</Badge>}
              {e.known_threat && <Badge color={C.red}>THREAT</Badge>}
            </span>
          </div>
          <div style={{ color: C.muted, marginTop: 2 }}>
            <Flag code={e.src_country_code} />{e.src_country || 'Unknown'}{e.src_city ? ` · ${e.src_city}` : ''}
          </div>
          <div style={{ color: C.muted, marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            <span style={{ color: protocolColor(e.protocol) }}>{protocolLabel(e.protocol)}</span>
            {' · '}{eventLabel(e.event_type)}{e.username ? ` · ${e.username}` : ''}{e.command ? ` · ${e.command}` : ''}{e.path ? ` · ${e.path}` : ''}
          </div>
          {e.technique?.tier === 'cve' && (
            <div style={{ fontSize: 10, marginTop: 2, color: C.red }}>⚠ {e.technique.label} · {e.technique.cve}</div>
          )}
        </div>
      ))}
    </div>
  )
}

function Activity({ timeseries }) {
  const [period, setPeriod] = useState('24h')
  if (!timeseries) return null
  const bars = period === '24h'
    ? timeseries.hourly.map((h) => {
        const hour = new Date(h.hour).getUTCHours()
        return { key: h.hour, label: hour % 6 === 0 ? String(hour).padStart(2, '0') : '', title: `${String(hour).padStart(2, '0')}:00 UTC · ${fmt(h.count)}`, segments: [{ value: h.count, color: C.amber }] }
      })
    : timeseries.daily.map((d) => ({ key: d.date, label: d.date.slice(5), title: `${d.date} · ${fmt(d.total)}`, segments: [{ value: d.total, color: C.amber }] }))
  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
        <Label style={{ marginBottom: 0 }}>{period === '24h' ? 'EVENTS / HOUR (UTC)' : 'EVENTS / DAY'}</Label>
        <Segmented options={[['24h', '24H'], ['7d', '7D']]} value={period} onChange={setPeriod} />
      </div>
      <Bars bars={bars} height={50} />
    </div>
  )
}

function Today({ summary, timeseries, onSelectIp }) {
  if (!summary) return <div style={{ color: C.faint, fontSize: 11 }}>Loading…</div>
  const s = summary
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, fontSize: 10, color: C.faint }}>
        <div><div style={{ color: C.text, fontSize: 18, fontWeight: 'bold' }}>{fmt(s.unique_ips)}</div>unique IPs</div>
        <div><div style={{ color: C.accent, fontSize: 18, fontWeight: 'bold' }}>{fmt(s.new_ips)}</div>first seen today</div>
        <div><div style={{ color: C.red, fontSize: 18, fontWeight: 'bold' }}>{pct(s.known_threat_events, s.events)}</div>from known threats</div>
        <div><div style={{ color: C.orange, fontSize: 18, fontWeight: 'bold' }}>
          {fmt(s.event_types.find((t) => t.key === 'cowrie.command.input')?.count || 0)}</div>commands executed</div>
      </div>
      <Activity timeseries={timeseries} />
      <div>
        <Label>PROTOCOLS</Label>
        <BarList rows={s.protocols.map((p) => ({ ...p, label: protocolLabel(p.key) }))} colorOf={(r) => protocolColor(r.key)} />
      </div>
      <div>
        <Label>TOP COUNTRIES</Label>
        <BarList rows={s.countries.map((c) => ({ ...c, label: <Country code={c.key} /> }))} limit={6} />
      </div>
      <div>
        <Label>TOP ATTACKERS</Label>
        <BarList limit={6} color={C.blue} rows={s.ips.map((r) => ({
          key: r.ip, count: r.count, onClick: () => onSelectIp(r.ip),
          label: <span><Flag code={r.country_code} /><span style={{ color: C.blue }}>{r.ip}</span>{r.threat_source && <span style={{ color: C.red }}> ●</span>}</span>,
        }))} />
      </div>
      <div>
        <Label>TECHNIQUES</Label>
        <BarList limit={6} rows={s.techniques} colorOf={(r) => (r.tier === 'cve' ? C.red : C.violet)} />
      </div>
    </div>
  )
}

export default function StatsPanel({ events, summary, timeseries, connected, isMobile, onSelectEvent, onSelectIp, now }) {
  const [tab, setTab] = useState('feed')
  const [open, setOpen] = useState(true)
  const lastTs = events[0]?.timestamp

  const container = isMobile
    ? {
        position: 'fixed', bottom: 0, left: 0, right: 0, maxHeight: open ? (tab === 'feed' ? '50vh' : '85vh') : 44,
        borderTop: `1px solid ${C.border}`, borderRadius: '14px 14px 0 0', padding: '8px 14px 16px',
      }
    : { position: 'fixed', top: 0, right: 0, width: 320, height: '100vh', borderLeft: `1px solid ${C.border}`, padding: '14px 16px' }

  return (
    <div style={{
      ...container, background: C.panel, backdropFilter: 'blur(8px)', zIndex: 10, fontFamily: MONO,
      display: 'flex', flexDirection: 'column', gap: 10, overflow: 'hidden',
    }}>
      {isMobile && <div onClick={() => setOpen(!open)} style={{ width: 36, height: 4, background: '#334155', borderRadius: 2, margin: '0 auto', cursor: 'pointer', flexShrink: 0 }} />}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexShrink: 0 }}>
        <div>
          <div style={{ color: C.text, fontSize: 13, fontWeight: 'bold', letterSpacing: 2 }}>THREATMAP</div>
          <div style={{ marginTop: 6, display: 'flex', alignItems: 'center', gap: 6 }}>
            <Badge color={connected ? C.accent : C.red}>{connected ? '● LIVE' : '○ OFFLINE'}</Badge>
            {lastTs && <span style={{ color: C.faint, fontSize: 10 }}>{ago(lastTs, now)}</span>}
          </div>
        </div>
        <div style={{ textAlign: 'right' }}>
          <div style={{ color: C.text, fontSize: 24, fontWeight: 'bold', lineHeight: 1 }}>{fmt(summary?.events)}</div>
          <div style={{ color: C.faint, fontSize: 10, marginTop: 3 }}>events today (UTC)</div>
        </div>
      </div>
      <div style={{ display: 'flex', borderBottom: `1px solid ${C.border}`, flexShrink: 0 }}>
        {[['feed', 'LIVE FEED'], ['today', 'TODAY']].map(([k, label]) => (
          <button key={k} onClick={() => { setTab(k); setOpen(true) }} style={{
            flex: 1, padding: '6px 0', background: 'transparent', border: 'none', fontFamily: MONO, fontSize: 11, letterSpacing: 1.5,
            borderBottom: `2px solid ${tab === k ? C.accent : 'transparent'}`, color: tab === k ? C.text : C.faint, cursor: 'pointer',
          }}>{label}</button>
        ))}
      </div>
      <div style={{ overflowY: 'auto', flex: 1, minHeight: 0 }}>
        {tab === 'feed'
          ? <Feed events={events} onSelect={onSelectEvent} isMobile={isMobile} now={now} />
          : <Today summary={summary} timeseries={timeseries} onSelectIp={onSelectIp} />}
      </div>
      {!isMobile && (
        <div style={{ color: '#334155', fontSize: 10, flexShrink: 0 }}>{import.meta.env.VITE_APP_VERSION || 'dev'}</div>
      )}
    </div>
  )
}
