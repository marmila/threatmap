import { useCallback, useEffect, useRef, useState } from 'react'

export async function getJSON(url) {
  const r = await fetch(url)
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`)
  return r.json()
}

// Fetch `url` now and every `intervalMs`; keeps the last good data on error.
export function usePolling(url, intervalMs) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(false)
  const urlRef = useRef(url)
  urlRef.current = url

  const load = useCallback(async () => {
    if (!urlRef.current) return
    const requested = urlRef.current
    setLoading(true)
    try {
      const d = await getJSON(requested)
      if (requested === urlRef.current) { setData(d); setError(null) }
    } catch (e) {
      setError(e)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (!url) { setData(null); return undefined }
    load()
    if (!intervalMs) return undefined
    const t = setInterval(load, intervalMs)
    return () => clearInterval(t)
  }, [url, intervalMs, load])

  return { data, error, loading, reload: load }
}
