import { useEffect, useRef } from 'react'

const WS_URL = import.meta.env.VITE_WS_URL ||
  `${window.location.protocol === 'https:' ? 'wss' : 'ws'}://${window.location.host}/ws/events`

// Auto-reconnecting WebSocket with exponential backoff (1s → 30s).
export function useWebSocket(onEvent, { onOpen, onClose } = {}) {
  const handlers = useRef({ onEvent, onOpen, onClose })
  handlers.current = { onEvent, onOpen, onClose }

  useEffect(() => {
    let ws
    let timer
    let delay = 1000
    let disposed = false

    const connect = () => {
      ws = new WebSocket(WS_URL)
      ws.onopen = () => { delay = 1000; handlers.current.onOpen?.() }
      ws.onmessage = (e) => {
        let data
        try { data = JSON.parse(e.data) } catch { return }
        handlers.current.onEvent(data)
      }
      ws.onclose = () => {
        handlers.current.onClose?.()
        if (disposed) return
        timer = setTimeout(connect, delay)
        delay = Math.min(delay * 2, 30000)
      }
      ws.onerror = () => ws.close()
    }

    connect()
    return () => {
      disposed = true
      clearTimeout(timer)
      ws?.close()
    }
  }, [])
}
