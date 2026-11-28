import { useCallback, useEffect, useRef, useState } from 'react'
import { C, MONO, eventLabel } from '../lib/theme.js'
import { Flag } from './ui.jsx'

const TOAST_SCORE = 80

function Toast({ id, event, onDismiss, onSelect }) {
  const accent = event.known_threat ? C.red : '#fb923c'
  useEffect(() => {
    const t = setTimeout(() => onDismiss(id), 6000)
    return () => clearTimeout(t)
  }, [id, onDismiss])

  return (
    <div onClick={() => { onSelect(event); onDismiss(id) }} style={{
      background: 'rgba(15,17,23,0.95)', backdropFilter: 'blur(10px)', border: `1px solid ${accent}`,
      borderLeft: `3px solid ${accent}`, borderRadius: 5, padding: '10px 12px', cursor: 'pointer',
      fontFamily: MONO, width: 260, animation: 'toastIn 0.2s ease-out',
    }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 5 }}>
        <span style={{ background: accent, color: '#0f1117', fontSize: 8, fontWeight: 'bold', letterSpacing: 1.5, padding: '2px 6px', borderRadius: 3 }}>
          {event.known_threat ? 'KNOWN THREAT' : 'HIGH ABUSE SCORE'}
        </span>
        <Flag code={event.src_country_code} />
        <span style={{ color: C.muted, fontSize: 10 }}>{event.src_country || 'Unknown'}</span>
      </div>
      <div style={{ color: C.text, fontSize: 11, marginBottom: 3 }}>{event.src_ip}</div>
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10 }}>
        <span style={{ color: C.dim }}>{eventLabel(event.event_type)}</span>
        {event.abuse_score != null && <span style={{ color: accent, fontWeight: 'bold' }}>abuse {event.abuse_score}</span>}
      </div>
    </div>
  )
}

export function useThreatToasts() {
  const [toasts, setToasts] = useState([])
  const counter = useRef(0)
  const lastByIp = useRef(new Map())

  const dismiss = useCallback((id) => setToasts((prev) => prev.filter((t) => t.id !== id)), [])

  const push = useCallback((event) => {
    if (!event.known_threat && !(event.abuse_score >= TOAST_SCORE)) return
    // One toast per IP per minute, otherwise a single brute-forcer floods the screen.
    const now = Date.now()
    if (now - (lastByIp.current.get(event.src_ip) || 0) < 60000) return
    lastByIp.current.set(event.src_ip, now)
    if (lastByIp.current.size > 500) lastByIp.current.clear()
    const id = `toast-${++counter.current}`
    setToasts((prev) => [...prev, { id, event }].slice(-4))
  }, [])

  return { toasts, push, dismiss }
}

export function ToastContainer({ toasts, onDismiss, onSelect, isMobile }) {
  if (!toasts.length) return null
  return (
    <>
      <style>{'@keyframes toastIn { from { opacity: 0; transform: translateX(20px) } to { opacity: 1; transform: none } }'}</style>
      <div style={{
        position: 'fixed', zIndex: 20, display: 'flex', flexDirection: 'column-reverse', gap: 8,
        ...(isMobile ? { top: 16, left: 16, right: 16 } : { bottom: 24, right: 340 }),
      }}>
        {toasts.map((t) => <Toast key={t.id} {...t} onDismiss={onDismiss} onSelect={onSelect} />)}
      </div>
    </>
  )
}
