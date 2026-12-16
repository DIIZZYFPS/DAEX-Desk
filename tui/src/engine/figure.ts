// Particles from the drawing. maps.png holds, per pixel: tone (R), estimated depth (G) and
// body part (B / 6). The figure is re-stippled for the cells it has rather than squashed into them.
import { clamp, ign, rand } from "./util"

export interface MapImage {
  w: number
  h: number
  d: Uint8Array | Uint8ClampedArray // RGBA
}

export interface Particle {
  ord: number // when the intro's pen reaches it, 0..1
  wg: number // distance along a wing
  edge: boolean
  x: number
  y: number
  z: number
  tone: number
  lit: number
  wing: boolean
  l: number // body part label
  tip: string | null
  seed: number
}

export interface Figure {
  P: Particle[]
  O: [number, number, number][] // the silhouette, for occlusion
  F: [number, number, number][][] // the feathers, by feather
}

// Named parts the tracking layer can look at: [label, x0, y0, x1, y1] in map pixels.
export const TIPS: Record<string, [number, number, number, number, number]> = {
  FOOT_R: [1, 246, 268, 298, 332],
  HAND_L: [2, 318, 304, 376, 360],
  HEAD: [3, 448, 376, 542, 506],
  HAND_R: [4, 545, 736, 600, 790],
  FOOT_L: [6, 42, 642, 120, 686],
}

export function figures(MAP: MapImage) {
  const lod = new Map<number, Figure>()
  const at = (x: number, y: number, k: number) =>
    MAP.d[(clamp(y | 0, 0, MAP.h - 1) * MAP.w + clamp(x | 0, 0, MAP.w - 1)) * 4 + k]!
  const lab = (x: number, y: number) => Math.round(at(x, y, 2) / 6)
  const dep = (x: number, y: number) => (at(x, y, 1) / 255) * 1.3 - 0.6

  /** the figure for a map-pixel step per sub-cell dot. Cached in steps of 16% */
  return function figure(step: number): Figure {
    const key = Math.round(Math.log(step) / Math.log(1.16))
    const hit = lod.get(key)
    if (hit) return hit
    step = 1.16 ** key
    const P: Particle[] = [], O: Figure["O"] = [], F: Figure["F"] = Array.from({ length: 13 }, () => [])
    for (let gy = 0, y = step / 2; y < MAP.h; y += step, gy++)
      for (let gx = 0, x = step / 2; x < MAP.w; x += step, gx++) {
        const X = x + (rand() - 0.5) * step * 0.35, Y = y + (rand() - 0.5) * step * 0.35, l = lab(X, Y)
        if (!l) continue
        let s = 0, mx = 0, n = 0
        for (let j = -1; j < 2; j++)
          for (let i = -1; i < 2; i++) {
            const a = x + (i * step) / 3, b = y + (j * step) / 3
            if (lab(a, b) !== l) continue
            const v = at(a, b, 0) / 255
            s += v
            n++
            if (v > mx) mx = v
          }
        const tone = n ? (s / n) * 0.65 + mx * 0.35 : 0, z = dep(X, Y)
        if (l < 8) O.push([X, Y, z - 0.035])
        if (tone * (l >= 20 ? 2.2 : 1.5) < 0.1 + ign(gx, gy) * 0.8) continue
        if (l >= 20) {
          F[l - 20]?.push([X, Y, tone])
          continue
        }
        const e = 5, g = (a: number, b: number) => (lab(a, b) === l ? dep(a, b) : z - 0.02)
        const nx = (g(X - e, Y) - g(X + e, Y)) * 35, ny = (g(X, Y + e) - g(X, Y - e)) * 35, nl = Math.hypot(nx, ny, 1)
        let tip: string | null = null
        for (const k in TIPS) {
          const T = TIPS[k]!
          if (l === T[0] && X > T[1] && Y > T[2] && X < T[3] && Y < T[4]) tip = k
        }
        const wg = l === 8 ? Math.hypot(X - 365, Y - 540) / 520 : l === 9 ? Math.hypot(X - 480, Y - 580) / 330 : 0
        const edge = !(lab(X - 6, Y) && lab(X + 6, Y) && lab(X, Y - 6) && lab(X, Y + 6))
        const ord =
          l > 7
            ? 0.48 + 0.38 * Math.min(1, wg) + rand() * 0.04
            : edge
              ? 0.02 + ((Math.atan2(Y - 560, X - 340) / 6.2832 + 1.25) % 1) * 0.3
              : 0.26 + 0.28 * ((X * 0.7 + Y * 0.5) / (MAP.w * 0.7 + MAP.h * 0.5)) + 0.14 * (1 - tone) + rand() * 0.03
        P.push({
          ord, wg, edge, x: X, y: Y, z, tone,
          lit: Math.max(0, (nx / nl) * 0.28 + (ny / nl) * 0.86 + 0.42 / nl) ** 1.32,
          wing: l === 8 || l === 9, l, tip, seed: rand() * 100,
        })
      }
    const r = { P, O, F }
    lod.set(key, r)
    return r
  }
}
