import { useEffect, useMemo, useRef } from 'react'
import Globe from 'react-globe.gl'
import { eventColor } from '../lib/theme.js'
import { useWindowSize } from '../hooks/useWindowSize.js'

const rgba = (hex, a) => {
  const n = parseInt(hex.slice(1), 16)
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`
}

export default function GlobeMap({ arcs }) {
  const globeRef = useRef()
  const { width, height } = useWindowSize()

  useEffect(() => {
    const ctrl = globeRef.current?.controls()
    if (!ctrl) return
    ctrl.autoRotate = true
    ctrl.autoRotateSpeed = 0.4
  }, [])

  const points = useMemo(
    () => arcs.map((a) => ({ lat: a.src_lat, lng: a.src_lon, color: rgba(eventColor(a.event_type), 0.8) })),
    [arcs],
  )

  const labels = useMemo(() => {
    const seen = new Set()
    const out = []
    for (const a of arcs) {
      if (a.src_lat == null || !a.src_country_code || seen.has(a.src_country_code)) continue
      seen.add(a.src_country_code)
      out.push({ lat: a.src_lat, lng: a.src_lon, text: a.src_city || a.src_country || a.src_country_code })
    }
    return out
  }, [arcs])

  return (
    <Globe
      ref={globeRef}
      width={width}
      height={height}
      globeImageUrl="/textures/earth-night.jpg"
      backgroundImageUrl="/textures/night-sky.png"
      arcsData={arcs}
      arcStartLat="src_lat"
      arcStartLng="src_lon"
      arcEndLat="dst_lat"
      arcEndLng="dst_lon"
      arcColor={(d) => [rgba(eventColor(d.event_type), 0.9), rgba(eventColor(d.event_type), 0)]}
      arcDashLength={0.4}
      arcDashGap={0.2}
      arcDashAnimateTime={4000}
      arcStroke={0.6}
      pointsData={points}
      pointColor="color"
      pointRadius={0.25}
      pointAltitude={0.01}
      labelsData={labels}
      labelText="text"
      labelColor={() => 'rgba(200,220,255,0.75)'}
      labelSize={0.45}
      labelAltitude={0.01}
      labelDotRadius={0.3}
      labelDotColor={() => 'rgba(200,220,255,0.4)'}
      labelResolution={2}
    />
  )
}
