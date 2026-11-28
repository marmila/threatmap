// Single source of truth for colours and labels (previously duplicated in 5 files).

export const MONO = "'Courier New', monospace"

export const C = {
  bg: '#0a0d14',
  panel: 'rgba(15,17,23,0.88)',
  card: '#0f1117',
  border: '#1e2535',
  text: '#f1f5f9',
  muted: '#94a3b8',
  dim: '#64748b',
  faint: '#475569',
  accent: '#4ade80',
  amber: '#fbbf24',
  orange: '#f97316',
  red: '#ef4444',
  blue: '#60a5fa',
  violet: '#a78bfa',
}

export const PROTOCOLS = {
  ssh: { label: 'SSH', color: '#60a5fa' },
  telnet: { label: 'TELNET', color: '#c4b5fd' },
  http: { label: 'HTTP', color: '#a78bfa' },
  ftp: { label: 'FTP', color: '#22d3ee' },
  mysql: { label: 'MYSQL', color: '#4ade80' },
  mssql: { label: 'MSSQL', color: '#14b8a6' },
  redis: { label: 'REDIS', color: '#fb923c' },
  rdp: { label: 'RDP', color: '#ec4899' },
}
export const protocolColor = (p) => PROTOCOLS[p]?.color || C.faint
export const protocolLabel = (p) => PROTOCOLS[p]?.label || (p || '?').toUpperCase()

export const EVENT_TYPES = {
  'cowrie.login.success': { label: 'Login accepted', color: '#ef4444' },
  'cowrie.login.failed': { label: 'Login attempt', color: '#fbbf24' },
  'cowrie.command.input': { label: 'Command executed', color: '#f97316' },
  'cowrie.command.failed': { label: 'Command failed', color: '#f97316' },
  'cowrie.session.file_download': { label: 'File download', color: '#f43f5e' },
  'opencanary.http.request': { label: 'HTTP probe', color: '#a78bfa' },
  'opencanary.http_proxy.request': { label: 'HTTP proxy probe', color: '#a78bfa' },
  'opencanary.ftp.login': { label: 'FTP login', color: '#22d3ee' },
  'opencanary.ssh.login': { label: 'SSH login', color: '#fbbf24' },
  'opencanary.telnet.login': { label: 'Telnet login', color: '#c4b5fd' },
  'opencanary.mysql.login': { label: 'MySQL login', color: '#4ade80' },
  'opencanary.mssql.login': { label: 'MSSQL login', color: '#14b8a6' },
  'opencanary.rdp.login': { label: 'RDP login', color: '#ec4899' },
  'opencanary.redis.command': { label: 'Redis command', color: '#fb923c' },
}
export const eventColor = (t) => EVENT_TYPES[t]?.color || C.amber
export const eventLabel = (t) => EVENT_TYPES[t]?.label || (t || '').replace(/^(cowrie|opencanary)\./, '')

export const scoreColor = (s) => (s >= 75 ? C.red : s >= 50 ? C.orange : s >= 25 ? C.amber : C.accent)
export const statusColor = (s) => (s === 'green' ? C.accent : s === 'yellow' ? C.amber : C.red)

const regionNames = typeof Intl !== 'undefined' && Intl.DisplayNames
  ? new Intl.DisplayNames(['en'], { type: 'region' })
  : null
export const countryName = (code) => {
  if (!code || code === '??') return 'Unknown'
  try { return regionNames?.of(code) || code } catch { return code }
}

export const fmt = (n) => (typeof n === 'number' ? n.toLocaleString() : '—')
export const pct = (part, whole) => (whole > 0 ? `${((part / whole) * 100).toFixed(1)}%` : '—')

export function ago(ts, now = Date.now()) {
  if (!ts) return 'never'
  const s = Math.max(0, Math.floor((now - new Date(ts).getTime()) / 1000))
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}
