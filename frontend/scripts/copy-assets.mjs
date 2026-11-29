// Copy static assets from npm packages into public/ so the app serves them itself:
// no runtime requests to CDNs (the CSP only allows 'self'), and viewers' IPs aren't
// leaked to third parties.
import { copyFileSync, cpSync, mkdirSync } from 'node:fs'

mkdirSync('public/textures', { recursive: true })
for (const f of ['earth-night.jpg', 'night-sky.png']) {
  copyFileSync(`node_modules/three-globe/example/img/${f}`, `public/textures/${f}`)
}

// Country flags (4:3 SVG), served as /flags/<iso2>.svg
cpSync('node_modules/flag-icons/flags/4x3', 'public/flags', { recursive: true })
