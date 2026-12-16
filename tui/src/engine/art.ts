// Icarus: sparse dots falling on a void, and the machine that measures him.
// Ported from the Icarus draft's engine.js, without the team views.
import { figures, TIPS, type MapImage, type Particle } from "./figure"
import type { Grid } from "./grid"
import { clamp, hex, ign, mix, rand, reseed, shade, ss } from "./util"

// ui is Icarus's own colour; below home everything fades to ash
export const SCHEMES: Record<string, { ramp: number[][]; burn: number[]; ui: number }> = {
  ash: { ramp: [[26, 26, 28], [85, 85, 87], [150, 150, 152], [226, 226, 228]], burn: [255, 207, 110], ui: hex("#ffcf6e") },
  gold: { ramp: [[70, 32, 8], [236, 134, 26], [255, 207, 110], [255, 249, 232]], burn: [255, 238, 178], ui: hex("#ffcf6e") },
  charcoal: { ramp: [[48, 46, 44], [126, 122, 116], [208, 202, 192], [250, 247, 240]], burn: [255, 255, 250], ui: hex("#e8e4dc") },
  blackwall: { ramp: [[86, 8, 20], [194, 14, 44], [255, 36, 66], [255, 224, 232]], burn: [255, 224, 232], ui: hex("#ffc9cf") },
  oni: { ramp: [[8, 42, 78], [0, 176, 230], [36, 244, 148], [232, 255, 246]], burn: [57, 255, 20], ui: hex("#00f0ff") },
}
export const SCHEME_NAMES = Object.keys(SCHEMES)
export const BOXES = ["focus", "full", "core", "off"] as const
export type BoxMode = (typeof BOXES)[number]
const RED = hex("#ff3b30")
const WRONG = ["BIRD", "UNKNOWN", "DEBRIS", "ANGEL", "BIRD", "COMET"]
const RIGHT = "TUMBLE_DETECTED"

/** where the conversation is, and what is left for him */
export interface Layout {
  sp: "rest" | "share" | "crop"
  chat: { x: number; w: number } | null
  x: number
  w: number
  behind: boolean
  k: number
}

/** setup draws him one part per answer */
export interface Partial {
  parts: Record<string, number>
  focus: string[] | null
  name: string
}

const OF: Record<number, string> = { 1: "legs", 2: "arms", 3: "head", 4: "arms", 5: "torso", 6: "legs", 8: "wings", 9: "wings" }

export class Art {
  readonly figure: (step: number) => ReturnType<ReturnType<typeof figures>>
  // the fall's clock is the host's, so every window shows the same moment. It is never reset
  t = (Date.now() / 1000) % 21600
  drift = this.t
  air = 0
  gust = 0
  // moods, eased toward what is true
  burn = 0
  infer = 0
  volume = 0
  want = { infer: false, voice: false, burn: 0 }
  fall = 2 // 0 still, 1 drift, 2 plunge
  /** a remote link: the same figure, moving less, so fewer cells change. No plunges, gentler flutter, no air */
  calm = false
  /** he holds his pose: his motion clock stops, so nothing about him changes and nothing is sent */
  still = false
  mt = 0 // motion time: what his movement follows; `t` keeps running for everything else
  fallK = 1
  cvMode: BoxMode = "focus"
  // introduction: the pen draws him, he joins the fall, then text may begin
  draw = 1
  drawSecs = 8
  fallAmt = 1
  hold = 9
  intro: "first" | "restart" | null = null
  partial: Partial | null = null
  mouse: [number, number, number] = [-1, -1, -99]
  seenParts: Record<string, number[]> = {}
  private boxes: Record<string, { v: number[]; d: number[] }> = {}
  private focusKey = "main"
  private focusAge = 9
  private misT = -1
  private misIn = 18
  private misN = 0
  private readonly AIR: number[][]
  private readonly SHED: { src: number; x: number; y0: number; v: number; s: number; ph: number }[]

  constructor(map: MapImage) {
    this.AIR = Array.from({ length: 130 }, () => [rand(), rand(), rand() ** 1.6, 0.6 + rand() * 0.8])
    this.SHED = Array.from({ length: 24 }, (_, i) => ({
      src: [2, 4, 5, 11, 12, 3, 9, 1][i % 8]!, x: rand() * 760 - 10, y0: rand(), v: 0.05 + rand() * 0.06, s: 0.5 + rand() * 0.6, ph: rand() * 6.28,
    }))
    reseed(9001)
    this.figure = figures(map)
  }

  /** 'first' ever, after setup; 'restart' on an arrival. The drift is never reset */
  begin(kind: "first" | "restart") {
    this.intro = kind
    this.boxes = {}
    this.misT = -1
    this.hold = 0
    this.focusKey = "main"
    this.draw = 0
    this.fallAmt = 0
    this.drawSecs = kind === "first" ? 8 : 2.2
  }
  /** setup has drawn him: now, once, he is named and begins to fall */
  firstFall() {
    this.partial = null
    this.intro = "first"
    this.draw = 1
    this.fallAmt = 0
    this.hold = 0
    this.boxes = {}
  }
  skip() {
    this.draw = this.fallAmt = 1
    this.hold = 9
  }
  get introducing() {
    return this.draw < 1 || this.fallAmt < 1
  }
  /** the art alone, before any text is shown */
  get bare() {
    return !this.partial && (this.draw < 1 || this.fallAmt < 1 || this.hold < 0.9)
  }
  resetBoxes() {
    this.boxes = {}
  }

  update(dt: number, rush = 0) {
    if (this.draw < 1) this.draw = Math.min(1, this.draw + dt / this.drawSecs)
    else if (this.fallAmt < 1 && !this.partial) this.fallAmt = Math.min(1, this.fallAmt + dt / (this.intro === "first" ? 2.6 : 1.2))
    else this.hold += dt
    const e = (k: number) => 1 - Math.exp(-dt * k)
    this.burn += (this.want.burn - this.burn) * e(3)
    this.infer += ((this.want.infer ? 1 : 0) - this.infer) * e(4)
    this.volume += ((this.want.voice ? 1 : 0) - this.volume) * e(4)
    const plunges = this.fall === 2 && !this.calm
    this.fallK += ((plunges ? 1 : 0) - this.fallK) * e(3)
    this.t += dt
    const m = this.still ? 0 : dt
    this.mt += m
    this.drift += m * this.fallAmt * (this.fall ? 1 + this.infer * 1.1 : 0)
    // a plunge about every six seconds
    const beat = (this.mt * 0.16) % 1
    const g = plunges && this.fallAmt === 1 ? ss(0.56, 0.64, beat) * (1 - ss(0.68, 0.94, beat)) : 0
    this.gust += (g - this.gust) * e(9)
    this.air += m * this.fallAmt * (1 + this.infer * 1.2 + this.gust * 1.6 + rush * 7)
  }

  /** what is moving enough to be worth drawing often */
  get live() {
    return this.introducing || this.hold < 1.8 || this.gust > 0.02 || this.infer > 0.02 || this.volume > 0.02 || !!this.partial
  }

  /** the air rushing up past him: the camera falls with him */
  drawAir(G: Grid, R: Layout) {
    if (this.calm) return
    if (this.fall !== 2 || this.fallAmt <= 0.15) return
    const { w, h } = G
    for (const [x, y, z, s] of this.AIR as [number, number, number, number][]) {
      const Y = (1 - ((((y + this.air * s * (0.03 + z * 0.09)) % 1) + 1) % 1)) * h * 4.4
      const n = 1 + (z * 4 + this.gust * 6 * (0.4 + z)) * s
      if (x * w * 2 < (R.behind ? 0 : R.x * 2)) continue
      for (let k = 0; k < n; k++) G.dot(x * w * 2, Y + k, -0.9 + z * 0.4, this.fallAmt * (0.1 + z * 0.13) * (1 - k / n), true)
    }
  }

  private pose(G: Grid, R: Layout) {
    const H = G.h * 4, W = R.w * 2, X = R.x * 2
    const base = Math.min((H * G.asp) / 775, W / 690) * R.k
    return {
      x: X + W * (R.sp === "crop" ? 0.56 : 0.5),
      y: H * (R.sp === "crop" ? 0.5 : R.sp === "rest" ? 0.45 : 0.505),
      s: base * (R.sp === "rest" ? 0.87 : 1),
      a: 1,
    }
  }

  private spring(k: string, g: number[], dt: number) {
    const s = (this.boxes[k] ||= { v: [...g], d: [0, 0, 0, 0] }), st = 46 * (1 - this.gust * 0.7)
    for (let i = 0; i < 4; i++) {
      s.d[i]! += ((g[i]! - s.v[i]!) * st - s.d[i]! * 8.5) * dt
      s.v[i]! += s.d[i]! * dt
    }
    return s.v as [number, number, number, number]
  }

  private drawn(q: Particle) {
    const P = this.partial!.parts
    return (
      (q.edge && q.l < 8 && q.ord / 0.32 < P.contour!) ||
      (q.l > 7 ? (q.ord - 0.48) / 0.42 : q.edge ? 2 : clamp((q.ord - 0.26) / 0.5)) < (P[OF[q.l]!] ?? -1)
    )
  }

  /** the tracker's name for him. It is wrong now and then, doubts itself, and is retyped */
  label(dt: number): string {
    if (this.partial) return this.partial.name
    if (this.draw < 1) return this.draw < 0.58 ? "UNKNOWN" : this.draw < 0.84 ? "BIRD" : "BIRD?"
    if (this.intro === "first" && this.fallAmt < 1) {
      // the only time it ever calls him by name
      const n = (this.fallAmt * 22) | 0
      return this.fallAmt < 0.12 ? "" : "ICARUS".slice(0, n - 2) + (n < 9 ? "_" : "")
    }
    if (this.misT < 0) {
      this.misIn -= dt * (1 + this.gust * 2)
      if (this.misIn <= 0) this.misT = 0
      return RIGHT
    }
    this.misT += dt
    const word = WRONG[this.misN % 6]!
    if (this.misT < 0.12) return ""
    if (this.misT < 1.35) return word
    if (this.misT < 1.7) return word + "?"
    const n = ((this.misT - 1.7) * 34) | 0
    if (n >= RIGHT.length) {
      this.misT = -1
      this.misN++
      this.misIn = 24 + Math.random() * 26
      return RIGHT
    }
    return RIGHT.slice(0, n) + "_"
  }

  draw_(G: Grid, R: Layout, dt: number, accent: number) {
    const p = this.pose(G, R), { w, h, ys: YS } = G
    if (p.a < 0.02) return
    const t = this.mt, drift = this.drift, fallAmt = this.fallAmt, gust = this.gust, infer = this.infer, burn = this.burn, draw = this.draw
    const D = this.figure(1 / p.s), small = p.s * 775 < h * 4 * 0.4
    const F = fallAmt * this.fallK, sway = Math.sin(drift * 0.53) * 12 * F, bob = Math.sin(t * 0.72) * (this.calm ? 5 : 13) * fallAmt + gust * 34
    const roll = Math.sin(drift * 0.44) * 0.04 * fallAmt + Math.sin(drift * 0.37) * 0.06 * F, yaw = Math.sin(drift * 0.11) * 0.24 * fallAmt
    const cr = Math.cos(roll), sr = Math.sin(roll), cy = Math.cos(yaw), sy = Math.sin(yaw)
    // limbs lag behind the back; a plunge throws the wings up
    const go = (X: number, Y: number, z: number, wing: boolean): [number, number, number] => {
      let x = X - 358, y = Y - 437
      const r = Math.hypot(X - 414, Y - 553) / 352, k = ss(0.18, 1.2, r) * F, q = t * 2.1 - r * 4.2
      x += k * (Math.sin(q * 0.8) * 5.6 - gust * Math.sign(X - 414) * (wing ? 26 : 9))
      y -= k * (Math.sin(q) * (wing ? 8 : 5) + gust * (wing ? 42 : 21))
      z = z * 352 + k * Math.cos(q * 0.7) * 10
      const a = x * cr + y * sr, b = y * cr - x * sr, f = 1300 / (1300 - (z * cy + a * sy))
      return [p.x + ((a * cy - z * sy) * f + sway) * p.s, p.y + (b * f + bob) * p.s * YS, (z * cy + a * sy) / 352]
    }
    for (const [x, y, z] of D.O) {
      const q = go(x, y, z, false)
      for (let j = 0; j < 2; j++)
        for (let i = 0; i < 2; i++) {
          const X = (q[0] | 0) + i, Y = (q[1] | 0) + j
          if (X >= 0 && Y >= 0 && X < w * 2 && Y < h * 4) {
            const o = Y * w * 2 + X
            if (q[2] > G.occ[o]!) G.occ[o] = q[2]
          }
        }
    }
    const B: Record<string, number[]> = {}
    const grow = (k: string, X: number, Y: number) => {
      const b = (B[k] ||= [1e9, 1e9, -1e9, -1e9])
      b[0] = Math.min(b[0]!, X / 2)
      b[1] = Math.min(b[1]!, Y / 4)
      b[2] = Math.max(b[2]!, X / 2)
      b[3] = Math.max(b[3]!, Y / 4)
    }
    const voice = this.volume * Math.abs(Math.sin(t * 5.1) * Math.sin(t * 2.3 + 1))
    const partial = this.partial
    for (const q of D.P) {
      if (partial ? !this.drawn(q) : q.ord > draw) continue
      let heat = 0, ember = false
      let l = q.tone * (q.wing ? 0.5 : 0.72) + q.tone * q.lit * (q.wing ? 0.62 : 1.12) + (q.wing ? 0.12 + 0.2 * q.tone : 0)
      let [X, Y, z] = go(q.x, q.y, q.z, q.wing)
      if (q.wing) {
        const k = q.l === 8 ? Math.hypot(q.x - 365, q.y - 540) / 520 : Math.hypot(q.x - 480, q.y - 580) / 330
        X += Math.sin(t * (3.6 + infer * 2) + k * 6) * (this.calm ? 2 : 7) * k * p.s * fallAmt
        // the wing tips burn and come apart as embers; more so when he is working, or overexposed
        const n = Math.sin(q.x * 0.05 + Math.cos(q.y * 0.06 + t * 0.5)) * 0.5 + Math.cos(q.y * 0.07 - t * 0.4) * 0.35
        const e = (k + n * 0.18 - 0.93 + burn * 0.22 + infer * 0.08 - (1 - fallAmt)) * 1.7
        // calm, the tips only burn while he is working or overexposed: embers change cells every frame
        if (e > 0 && !small && !(this.calm && infer < 0.3 && burn < 0.3)) {
          X += Math.sin(q.seed + t) * 50 * e * p.s
          Y -= (70 + 60 * Math.sin(q.seed * 3 + t * 0.7)) * e * p.s
          l = 0.44 + 0.4 * Math.sin(t * 6 + q.seed)
          heat = burn * 0.7
          ember = true
        }
      }
      if (burn > 0.02) {
        // overexposure: context fullness, lighting him from above
        const c = ss(-0.1, 0.92, ((437 - q.y) / 352) * 0.78 + q.lit * 0.52) * burn
        l += c * 1.5
        heat = Math.max(heat, c)
      }
      if (voice > 0.01) l *= 1 + voice * 0.9 * Math.max(0, Math.sin(Math.hypot(q.x - 414, q.y - 553) * 0.031 - t * 12))
      if (draw < 1) l += Math.max(0, 1 - (draw - q.ord) * 22) * 0.8 // brightest where the pen just touched
      if (q.wing && q.wg > 0.58 && !ember) grow(q.l === 8 ? "WING_SHEAR_L" : "WING_SHEAR_R", X, Y)
      const hit = G.dot(X, Y, z, l * p.a, !q.wing, heat, ember || (q.wing && q.wg > 0.86 && !small))
      if (hit && q.l < 8) grow("main", X, Y)
      if (hit && q.tip) grow(q.tip, X, Y)
      if (!small && F > 0.4 && q.seed < 3 + gust * 5) {
        const a = (t * 0.42 + q.seed * 7.13) % 1
        G.dot(X + Math.sin(q.seed + t) * 40 * a * p.s, Y - (a * a * 120 + a * 28) * p.s * YS, z - 0.05, (1 - a) * 0.4 * p.a, true)
      }
    }
    // loose feathers, decoupled from the body, tumble upward
    this.SHED.forEach((f, i) => {
      if ((draw < 1 && i >= 8) || (this.calm && i >= 4)) return
      const u = (f.y0 + drift * f.v) % 1, src = D.F[f.src]!, fade = ss(0, 0.1, u) * (1 - ss(0.86, 1, u)) * ss(0.2, 1, fallAmt)
      if ((small && i > 8) || fade < 0.02 || !src.length) return
      let mx = 0, my = 0
      for (const q of src) {
        mx += q[0]
        my += q[1]
      }
      mx /= src.length
      my /= src.length
      const a = Math.sin(t * 0.6 + f.ph) * 0.8, ca = Math.cos(a), sa = Math.sin(a), ro = 0.35 + 0.65 * Math.abs(Math.sin(t * 0.8 + f.ph))
      for (let k = 0; k < src.length; k += f.s < 0.8 ? 2 : 1) {
        const x = (src[k]![0] - mx) * f.s, y = (src[k]![1] - my) * f.s * ro
        const X = p.x + (f.x - 358 + Math.sin(t * 0.5 + f.ph) * 26 + x * ca - y * sa) * p.s, Y = p.y + (470 - u * 900 + x * sa + y * ca) * p.s * YS
        G.dot(X, Y, 0.4, (0.25 + 0.5 * src[k]![2]) * fade * p.a, false, 0, !small)
        if (i % 8 === 2 && !small && fade > 0.5) grow("DEBRIS_0" + (i >> 3), X, Y)
      }
    })
    if (draw < 1)
      D.F.forEach((src, i) => {
        if (draw > 0.8 + i * 0.0125) for (const q of src) G.dot(p.x + (q[0] - 358) * p.s, p.y + (q[1] - 437) * p.s * YS, 0.4, 0.25 + 0.5 * q[2], false)
      })
    else if (fallAmt < 1 && !small)
      D.F.forEach((src, i) => {
        if (partial && partial.parts.feathers! < (i + 1) / 14) return
        for (const q of src) G.dot(p.x + (q[0] - 358) * p.s, p.y + (q[1] - 437 - fallAmt * fallAmt * 160) * p.s * YS, 0.4, (0.25 + 0.5 * q[2]) * (1 - fallAmt), false)
      })
    this.seenParts = B
    if (!B.main || this.cvMode === "off" || draw < 0.34) return
    this.track(G, R, dt, accent, B, small)
  }

  // ---------- the tracking layer ----------
  private track(G: Grid, R: Layout, dt: number, accent: number, B: Record<string, number[]>, small: boolean) {
    const { w } = G, t = this.mt, lim = R.chat && R.behind ? R.chat.x + R.chat.w : 0
    if (small) {
      const m = B.main!, b = this.spring("main", [m[0]! - 2, m[1]! - 1, m[2]! + 2, m[3]! + 1], dt)
      G.bracket(...b, 0, shade(accent, 0.42))
      return
    }
    // what earns the look: your pointer, then a plunge or a lost lock, the state, then a slow patrol
    let want: string | null = null, area = 1e9
    const [mx0, my0, mt] = this.mouse
    if (t - mt < 2.5)
      for (const k in B)
        if (k !== "main" && mx0 >= B[k]![0]! - 1 && mx0 <= B[k]![2]! + 1 && my0 >= B[k]![1]! - 1 && my0 <= B[k]![3]! + 1) {
          const a = (B[k]![2]! - B[k]![0]!) * (B[k]![3]! - B[k]![1]!)
          if (a < area) {
            area = a
            want = k
          }
        }
    const working = this.want.infer, hot = this.burn > 0.5, speaking = this.volume > 0.5
    const route = working
      ? ["HAND_L", "HAND_R", "HEAD", "FOOT_L", "FOOT_R", "main"]
      : ["main", "HEAD", "main", "HAND_L", "WING_SHEAR_L", "main", "HAND_R", "DEBRIS_01", "WING_SHEAR_R"]
    if (this.partial?.focus) want = this.partial.focus[Math.floor(t / 2.2) % this.partial.focus.length]!
    want ||=
      this.draw < 1 || this.fallAmt < 1 || this.gust > 0.25 || this.misT >= 0
        ? "main"
        : hot
          ? ["WING_SHEAR_L", "WING_SHEAR_R"][(t / 2.4) & 1]!
          : speaking
            ? "HEAD"
            : route[Math.floor(t / (working ? 1.1 : 3.8)) % route.length]!
    if (!B[want]) want = "main"
    if (want !== this.focusKey && (this.focusAge > 0.7 || !B[this.focusKey])) {
      this.focusKey = want
      this.focusAge = 0
    } else this.focusAge += dt
    const core = ["main", "WING_SHEAR_L", "WING_SHEAR_R", "DEBRIS_00", "DEBRIS_01", "DEBRIS_02"]
    const name = this.label(dt), m = B.main!, mx = (m[0]! + m[2]!) / 2, my = (m[1]! + m[3]!) / 2
    const names: [number, number, string, number][] = [], tail: typeof names = []
    const all = this.cvMode !== "focus"
    for (const k of this.cvMode === "core" ? core : ["main", ...Object.keys(TIPS), ...core.slice(1)]) {
      if (!B[k]) {
        delete this.boxes[k]
        continue
      }
      if (this.draw < 1 && k !== "main") continue
      const pad = k === "main" ? 2 : 1
      if (this.boxes[k] && Math.abs(this.boxes[k]!.v[1]! - B[k]![1]!) > 14 && k.startsWith("DEBRIS")) delete this.boxes[k]
      const b = this.spring(k, [B[k]![0]! - pad, B[k]![1]! - 1, B[k]![2]! + pad, B[k]![3]! + 1], dt), on = all || k === this.focusKey
      if ((k !== "main" && b[0] < Math.max(lim, R.x)) || (b[2] > w - 1 && k !== "main")) continue
      const c = hot && k.startsWith("WING") ? RED : accent
      G.bracket(...b, on ? ss(0, 0.45, all ? 1 : this.focusAge) : 0, on ? c : shade(accent, 0.34))
      if (k === "main") tail.push([Math.max(lim + 2, b[0] + 1), b[1] - 1, "ID:IC-042 // " + name, shade(accent, on || this.misT >= 0 || this.draw < 1 ? 1 : 0.34)])
      else if (on && b[1] >= 1) {
        const lx = b[2] + 2 + k.length < w ? b[2] + 2 : b[0] - k.length - 1
        names.push([lx, b[1], k, shade(c, all ? 0.5 : 0.75)])
        if (!all) names.push([lx, b[1] + 1, `${((b[0] + b[2]) / 2) | 0},${((b[1] + b[3]) / 2) | 0}`, shade(accent, 0.34)])
        const bx = (b[0] + b[2]) / 2, by = (b[1] + b[3]) / 2, n = Math.hypot(mx - bx, (my - by) * 2)
        for (let q = 4; q < n - 3; q += 3) {
          const X = mix(bx, mx, q / n) | 0, Y = mix(by, my, q / n) | 0
          if (X > R.x && X < w && !G.tc[Y * w + X] && !G.cov[Y * w + X]) G.chr(X, Y, "·", shade(accent, 0.34))
        }
      }
    }
    for (const a of [...names, ...tail]) G.str(...a)
  }
}

