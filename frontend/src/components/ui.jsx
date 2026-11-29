import { C, MONO, countryName, fmt } from '../lib/theme.js'

export function Flag({ code }) {
  if (!code || code.length !== 2 || code === '??') return null
  return (
    <img src={`/flags/${code.toLowerCase()}.svg`} alt="" width={16} height={12}
      style={{ verticalAlign: 'middle', marginRight: 5 }}
      onError={(e) => { e.currentTarget.style.display = 'none' }} />
  )
}

export function Country({ code }) {
  return <span><Flag code={code} />{countryName(code)}</span>
}

export function Badge({ children, color, bg }) {
  return (
    <span style={{
      display: 'inline-block', padding: '1px 6px', borderRadius: 3, fontSize: 10, fontWeight: 'bold',
      letterSpacing: 1, color, background: bg || `${color}22`, border: `1px solid ${color}55`, whiteSpace: 'nowrap',
    }}>{children}</span>
  )
}

export function Label({ children, color = C.accent, style }) {
  return <div style={{ color, fontSize: 10, letterSpacing: 2, marginBottom: 10, ...style }}>{children}</div>
}

export function Card({ title, color, children, style }) {
  return (
    <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 6, padding: 16, minWidth: 0, ...style }}>
      {title && <Label color={color}>{title}</Label>}
      {children}
    </div>
  )
}

export function Empty({ children = 'No data in this window' }) {
  return <div style={{ fontSize: 11, color: C.faint, padding: '6px 0' }}>{children}</div>
}

export function Stat({ label, value, sub, color = C.text }) {
  return (
    <div style={{ background: C.card, border: `1px solid ${C.border}`, borderRadius: 6, padding: '12px 14px', minWidth: 0 }}>
      <div style={{ fontSize: 9, color: C.faint, letterSpacing: 2, marginBottom: 8 }}>{label}</div>
      <div style={{ fontSize: 24, fontWeight: 'bold', color, lineHeight: 1 }}>{typeof value === 'number' ? fmt(value) : value ?? '—'}</div>
      {sub && <div style={{ fontSize: 10, color: C.faint, marginTop: 6 }}>{sub}</div>}
    </div>
  )
}

// Horizontal bar list. rows: [{ key, count, label?, onClick?, extra? }]
export function BarList({ rows, color = C.accent, colorOf, empty, limit }) {
  if (!rows?.length) return <Empty>{empty}</Empty>
  const shown = limit ? rows.slice(0, limit) : rows
  const max = Math.max(...shown.map((r) => r.count), 1)
  return (
    <div>
      {shown.map((r, i) => {
        const c = colorOf ? colorOf(r) : color
        return (
          <div key={`${r.key}-${i}`} onClick={r.onClick} style={{ marginBottom: 7, cursor: r.onClick ? 'pointer' : 'default' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 11 }}>
              <span title={typeof r.key === 'string' ? r.key : undefined}
                style={{ color: C.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0 }}>
                {r.label ?? r.key}
              </span>
              <span style={{ color: C.dim, flexShrink: 0 }}>{r.extra}{fmt(r.count)}</span>
            </div>
            <div style={{ height: 3, background: C.border, borderRadius: 2, marginTop: 3 }}>
              <div style={{ height: '100%', width: `${(r.count / max) * 100}%`, background: c, borderRadius: 2 }} />
            </div>
          </div>
        )
      })}
    </div>
  )
}

export function Segmented({ options, value, onChange }) {
  return (
    <div style={{ display: 'inline-flex', border: `1px solid ${C.border}`, borderRadius: 4, overflow: 'hidden' }}>
      {options.map(([v, label]) => (
        <button key={v} onClick={() => onChange(v)} style={{
          background: v === value ? C.border : 'transparent', color: v === value ? C.text : C.dim,
          border: 'none', padding: '5px 10px', fontSize: 10, letterSpacing: 1, cursor: 'pointer', fontFamily: MONO,
        }}>{label}</button>
      ))}
    </div>
  )
}

export function Button({ children, onClick, style }) {
  return (
    <button onClick={onClick} style={{
      background: C.panel, border: `1px solid ${C.border}`, color: C.muted, fontFamily: MONO, fontSize: 10,
      letterSpacing: 2, padding: '7px 12px', borderRadius: 4, cursor: 'pointer', ...style,
    }}>{children}</button>
  )
}

export function StatusDot({ color }) {
  return <span style={{ width: 8, height: 8, borderRadius: '50%', display: 'inline-block', background: color, boxShadow: `0 0 6px ${color}` }} />
}

// Vertical bars. bars: [{ key, label, segments: [{ value, color }] , title }]
export function Bars({ bars, height = 90, labelEvery = 1 }) {
  const totals = bars.map((b) => b.segments.reduce((s, x) => s + x.value, 0))
  const max = Math.max(...totals, 1)
  return (
    <div style={{ display: 'flex', alignItems: 'flex-end', gap: 2, height: height + 16 }}>
      {bars.map((b, i) => (
        <div key={b.key} title={b.title} style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', alignItems: 'stretch' }}>
          <div style={{ height, display: 'flex', flexDirection: 'column-reverse' }}>
            {b.segments.map((s, j) => s.value > 0 && (
              <div key={j} style={{ height: `${(s.value / max) * 100}%`, minHeight: 1, background: s.color, opacity: 0.85 }} />
            ))}
          </div>
          <div style={{ fontSize: 8, color: C.faint, textAlign: 'center', marginTop: 4, height: 12, overflow: 'hidden', whiteSpace: 'nowrap' }}>
            {i % labelEvery === 0 ? b.label : ''}
          </div>
        </div>
      ))}
    </div>
  )
}
