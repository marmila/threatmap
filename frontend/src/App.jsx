import { useCallback, useEffect, useRef, useState } from 'react'
import AnalyticsPage from './components/AnalyticsPage.jsx'
import AttackerDetail from './components/AttackerDetail.jsx'
import GlobeMap from './components/GlobeMap.jsx'
import StatsPanel from './components/StatsPanel.jsx'
import { ToastContainer, useThreatToasts } from './components/ThreatToast.jsx'
import { Button } from './components/ui.jsx'
import { useWebSocket } from './hooks/useWebSocket.js'
import { useWindowSize } from './hooks/useWindowSize.js'
import { getJSON, usePolling } from './lib/api.js'
import { C, EVENT_TYPES, MONO } from './lib/theme.js'

const MAX_ARCS = 300
const ARC_TTL_MS = 60000
const MAX_FEED = 200

function Legend() {
  const items = Object.entries(EVENT_TYPES).filter(([k]) => k !== 'cowrie.command.failed' && k !== 'opencanary.http_proxy.request')
  return (
    <div style={{
      position: 'fixed', bottom: 24, left: 24, background: C.panel, backdropFilter: 'blur(8px)',
      border: `1px solid ${C.border}`, borderRadius: 6, padding: '12px 14px', fontFamily: MONO, zIndex: 10,
    }}>
      <div style={{ color: C.accent, fontSize: 9, letterSpacing: 2, marginBottom: 8 }}>ARC COLORS</div>
      {items.map(([k, { label, color }]) => (
        <div key={k} style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 4 }}>
          <div style={{ width: 9, height: 9, background: color, borderRadius: 2 }} />
          <span style={{ color: C.muted, fontSize: 10 }}>{label}</span>
        </div>
      ))}
    </div>
  )
}

export default function App() {
  const { isMobile } = useWindowSize()
  const [page, setPage] = useState(() => (window.location.hash === '#analytics' ? 'analytics' : 'globe'))
  const [arcs, setArcs] = useState([])
  const [events, setEvents] = useState([])
  const [connected, setConnected] = useState(false)
  const [selected, setSelected] = useState(null) // { ip, event? }
  const [now, setNow] = useState(Date.now())
  const { toasts, push: pushToast, dismiss: dismissToast } = useThreatToasts()
  const arcSeq = useRef(0)

  const onGlobe = page === 'globe'
  const { data: summary } = usePolling(onGlobe ? '/api/summary?days=1' : null, 60000)
  const { data: timeseries } = usePolling(onGlobe ? '/api/timeseries?days=7' : null, 60000)

  useEffect(() => {
    const onHash = () => setPage(window.location.hash === '#analytics' ? 'analytics' : 'globe')
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  // One timer expires old arcs (instead of one setTimeout per event).
  useEffect(() => {
    const t = setInterval(() => {
      const n = Date.now()
      setNow(n)
      setArcs((prev) => (prev.some((a) => n - a._added > ARC_TTL_MS) ? prev.filter((a) => n - a._added <= ARC_TTL_MS) : prev))
    }, 1000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    getJSON('/api/events/recent?limit=100').then((recent) => {
      setEvents((prev) => [...prev, ...recent].slice(0, MAX_FEED))
      // Replay recent history briefly so the globe isn't empty on load.
      const added = Date.now() - ARC_TTL_MS / 2
      setArcs(recent.slice(0, 100).map((e) => ({ ...e, id: `h${arcSeq.current++}`, _added: added })))
    }).catch(() => {})
  }, [])

  const handleEvent = useCallback((event) => {
    setArcs((prev) => [{ ...event, id: `l${arcSeq.current++}`, _added: Date.now() }, ...prev].slice(0, MAX_ARCS))
    setEvents((prev) => [event, ...prev].slice(0, MAX_FEED))
    pushToast(event)
  }, [pushToast])

  useWebSocket(handleEvent, { onOpen: () => setConnected(true), onClose: () => setConnected(false) })

  const close = useCallback(() => setSelected(null), [])
  const selectIp = useCallback((ip) => setSelected({ ip }), [])
  const selectEvent = useCallback((event) => setSelected({ ip: event.src_ip, event }), [])

  return (
    <>
      {page === 'analytics' ? (
        <AnalyticsPage onBack={() => { window.location.hash = '' }} onSelectIp={selectIp} isMobile={isMobile} />
      ) : (
        <>
          <GlobeMap arcs={arcs} />
          <ToastContainer toasts={toasts} onDismiss={dismissToast} onSelect={selectEvent} isMobile={isMobile} />
          {!isMobile && <Legend />}
          <Button onClick={() => { window.location.hash = 'analytics' }}
            style={{ position: 'fixed', top: 24, left: 24, zIndex: 11, color: C.accent }}>ANALYTICS</Button>
          <StatsPanel events={events} summary={summary} timeseries={timeseries} connected={connected}
            isMobile={isMobile} onSelectEvent={selectEvent} onSelectIp={selectIp} now={now} />
        </>
      )}
      <AttackerDetail ip={selected?.ip} event={selected?.event} onClose={close} isMobile={isMobile} />
    </>
  )
}
