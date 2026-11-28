// Copy globe textures from the three-globe package into public/ so they are served
// with the app instead of fetched from a CDN at runtime.
import { copyFileSync, mkdirSync } from 'node:fs'

mkdirSync('public/textures', { recursive: true })
for (const f of ['earth-night.jpg', 'night-sky.png']) {
  copyFileSync(`node_modules/three-globe/example/img/${f}`, `public/textures/${f}`)
}
