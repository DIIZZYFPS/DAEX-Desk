// One terminal grid that art and text share. Art is drawn as dots in a 2×4 braille sub-grid
// per cell; text is written over it. `compose` turns both into the cells a host shows.
import { clamp, mix } from "./util"

const BIT = [1, 8, 2, 16, 4, 32, 64, 128]
export const VOID = 0x030304
export const NONE = -1
/** drawn around words, not part of them: bars, the edge of the prompt, the cursor */
const FRAME = new Set([..."┃╹▀▎▏"].map((c) => c.charCodeAt(0)))

/**
 * One cell holds one narrow glyph. Control characters become spaces; anything outside the
 * Basic Multilingual Plane (emoji) or drawn two columns wide becomes a narrow mark, so a
 * reply cannot push the layout out of line or hand the terminal half a character.
 */
export function cellCode(cp: number): number {
  if (cp < 32 || (cp >= 0x7f && cp < 0xa0)) return 32
  if (cp > 0xffff || (cp >= 0xd800 && cp <= 0xdfff)) return 0x25a1 // □
  if (
    (cp >= 0x1100 && cp <= 0x115f) || (cp >= 0x2e80 && cp <= 0xa4cf) || (cp >= 0xac00 && cp <= 0xd7a3) ||
    (cp >= 0xf900 && cp <= 0xfaff) || (cp >= 0xfe30 && cp <= 0xfe4f) || (cp >= 0xff00 && cp <= 0xff60) || (cp >= 0xffe0 && cp <= 0xffe6)
  )
    return 0x25a1
  if (cp >= 0x300 && cp <= 0x36f) return 32 // a combining mark has no cell of its own
  return cp
}

export interface Cells {
  w: number
  h: number
  ch: Uint16Array
  fg: Uint32Array
  bg: Uint32Array
  /** cells that are part of a link, which hosts underline */
  lk: Uint16Array
}

export class Grid {
  w = 0
  h = 0
  /** cell shape relative to 1:2, so the picture is corrected for the reported cell size */
  asp = 1
  ys = 1
  mask = new Uint8Array(0) // braille dots lit per cell
  sum = new Float32Array(0) // summed brightness of the dots in a cell
  cnt = new Uint16Array(0)
  hot = new Float32Array(0) // overexposure heat
  pL = new Float32Array(0) // trails: fading brightness and the dot that left it
  pM = new Uint8Array(0)
  zb = new Float32Array(0) // depth per dot
  occ = new Float32Array(0) // the body's silhouette, which hides what is behind it
  kill = new Uint8Array(0) // cells the art may not use
  cov = new Uint8Array(0) // cells the figure covers
  mute = new Float32Array(0) // art behind text: grayed
  tc = new Uint16Array(0) // text glyph, 0 = none
  tf = new Uint32Array(0)
  tb = new Int32Array(0)
  lk = new Uint16Array(0) // the link a text cell belongs to: its place in urls, from 1
  private urls: string[] = []
  private cp = new Uint32Array(0) // the character meant, where a cell can only show a mark for it
  /** while the figure is drawn: his brackets and labels are not words to choose or copy */
  drawing = false
  /** how the text on a row follows the row above (util.Join), for copying it whole */
  join = new Uint8Array(0)
  /** columns from `panel[0]` on have this background behind the art too: a side panel. Cleared each frame */
  panel: [x: number, bg: number] | null = null
  /** the art as last composed, blank under text: a text-only frame lays the words over it again */
  artCh = new Uint16Array(0)
  artFg = new Uint32Array(0)
  artValid = false
  out: Cells = { w: 0, h: 0, ch: new Uint16Array(0), fg: new Uint32Array(0), bg: new Uint32Array(0), lk: new Uint16Array(0) }

  resize(w: number, h: number, aspect: number) {
    this.asp = clamp(aspect / 2, 0.7, 1.6)
    this.ys = 1 / this.asp
    this.w = w = Math.max(20, w)
    this.h = h = Math.max(8, h)
    const n = w * h
    this.mask = new Uint8Array(n)
    this.sum = new Float32Array(n)
    this.cnt = new Uint16Array(n)
    this.hot = new Float32Array(n)
    this.pL = new Float32Array(n)
    this.pM = new Uint8Array(n)
    this.zb = new Float32Array(n * 8)
    this.occ = new Float32Array(n * 8)
    this.kill = new Uint8Array(n)
    this.cov = new Uint8Array(n)
    this.mute = new Float32Array(n)
    this.artCh = new Uint16Array(n)
    this.artFg = new Uint32Array(n)
    this.artValid = false
    this.tc = new Uint16Array(n)
    this.tf = new Uint32Array(n)
    this.tb = new Int32Array(n)
    this.lk = new Uint16Array(n)
    this.cp = new Uint32Array(n)
    this.join = new Uint8Array(h)
    this.urls = []
    this.out = { w, h, ch: new Uint16Array(n), fg: new Uint32Array(n), bg: new Uint32Array(n), lk: new Uint16Array(n) }
  }

  begin(dt: number) {
    this.panel = null
    this.kill.fill(0)
    this.cov.fill(0)
    this.mask.fill(0)
    this.sum.fill(0)
    this.cnt.fill(0)
    this.hot.fill(0)
    this.zb.fill(-9)
    this.occ.fill(-9)
    this.tc.fill(0)
    this.tb.fill(NONE)
    this.lk.fill(0)
    this.join.fill(0)
    this.urls = []
    this.mute.fill(0)
    const fade = 0.78 ** (dt * 60), pL = this.pL // per second, never per frame
    for (let i = 0; i < pL.length; i++)
      if (pL[i]) {
        pL[i]! *= fade
        if (pL[i]! < 0.05) pL[i] = 0
      }
  }

  /** a dot in sub-cell coordinates (2 across, 4 down per cell) */
  dot(x: number, y: number, z: number, l: number, solid = false, heat = 0, trail = false): boolean {
    const w = this.w
    if (!(x >= 0 && y >= 0 && x < w * 2 && y < this.h * 4)) return false
    x |= 0
    y |= 0
    const o = y * w * 2 + x
    if (z < this.zb[o]! - 0.015 || (solid && z < this.occ[o]! - 0.01)) return false
    this.zb[o] = z
    const c = (y >> 2) * w + (x >> 1), bit = BIT[(y & 3) * 2 + (x & 1)]!
    this.cov[c] = 1
    this.mask[c]! |= bit
    this.sum[c]! += l
    this.cnt[c]!++
    if (heat) this.hot[c]! += heat
    if (trail && l * 0.72 > this.pL[c]!) {
      this.pL[c] = l * 0.72
      this.pM[c] = bit
    }
    return true
  }

  chr(c: number, r: number, s: string, col: number, bg = NONE) {
    c |= 0
    r |= 0
    if (c < 0 || r < 0 || c >= this.w || r >= this.h) return
    const i = r * this.w + c
    const code = s.codePointAt(0) ?? 32
    this.tc[i] = cellCode(code)
    this.cp[i] = this.drawing ? 0 : code
    this.tf[i] = col
    this.tb[i] = bg
    this.lk[i] = 0
  }

  /** the n cells of text from c on lead to an address; text drawn over them later does not */
  link(c: number, r: number, n: number, url: string) {
    if (r < 0 || r >= this.h) return
    const id = this.urls.push(url)
    for (let q = Math.max(0, c); q < Math.min(this.w, c + n); q++) this.lk[r * this.w + q] = id
  }
  /** the first and last cell with words between two columns of a row, or null */
  words(r: number, from: number, to: number): [number, number] | null {
    const on = (q: number) => {
      const k = this.tc[r * this.w + q]!
      return k > 32 && !FRAME.has(k) && this.cp[r * this.w + q] !== 0
    }
    let a = Math.max(0, from), b = Math.min(this.w, to) - 1
    while (a <= b && !on(a)) a++
    while (b >= a && !on(b)) b--
    return a <= b ? [a, b] : null
  }
  /** the words between two columns of a row, as they were written, at the column they stand in */
  read(r: number, from: number, to: number): string {
    const at = this.words(r, from, to)
    if (!at) return ""
    let s = " ".repeat(at[0] - Math.max(0, from))
    for (let q = at[0]; q <= at[1]; q++) {
      const i = r * this.w + q, k = this.tc[i]!
      s += k <= 32 || FRAME.has(k) ? " " : String.fromCodePoint(this.cp[i] || 32)
    }
    return s
  }
  linkAt(c: number, r: number): string | undefined {
    const i = r * this.w + c
    return c >= 0 && c < this.w && this.tc[i] ? this.urls[this.lk[i]! - 1] : undefined
  }

  str(c: number, r: number, s: string, col: number, bg = NONE) {
    let i = 0
    for (const ch of s) this.chr(c + i++, r, ch, col, bg) // by code point, so a surrogate pair is one cell
  }

  /** open 0 = held (corners only), 1 = looked at */
  bracket(a: number, b: number, c: number, d: number, open: number, col: number) {
    a = Math.round(a)
    b = Math.round(b)
    c = Math.round(c)
    d = Math.round(d)
    const n = Math.round(open * Math.min(6, (c - a) * 0.3)), m = Math.round(open * Math.min(3, (d - b) * 0.3))
    for (let i = 1; i <= n; i++)
      for (const y of [b, d]) {
        this.chr(a + i, y, "─", col)
        this.chr(c - i, y, "─", col)
      }
    for (let i = 1; i <= m; i++)
      for (const x of [a, c]) {
        this.chr(x, b + i, "│", col)
        this.chr(x, d - i, "│", col)
      }
    this.chr(a, b, "┌", col)
    this.chr(c, b, "┐", col)
    this.chr(a, d, "└", col)
    this.chr(c, d, "┘", col)
  }

  /** a background over [x0, x1) on row r, under any text there and blank where there is none; a cell with its own background keeps it */
  fill(x0: number, x1: number, r: number, bg: number) {
    if (r < 0 || r >= this.h) return
    const w = this.w
    for (let q = Math.max(0, x0); q < Math.min(w, x1); q++) {
      const i = r * w + q
      if (!this.tc[i]) (this.tc[i] = 32), (this.tf[i] = 0)
      if (this.tb[i]! < 0) this.tb[i] = bg
    }
  }

  /** start a frame that only changes the words: the art stays as it was last composed */
  beginText() {
    this.panel = null
    this.tc.fill(0)
    this.tb.fill(NONE)
    this.lk.fill(0)
    this.join.fill(0)
    this.urls = []
  }
  /** the words over the art as last composed; cheap, and it sends only what the words changed */
  composeText(): Cells {
    const { out, tc, tf, tb, artCh, artFg } = this, n = this.w * this.h, w = this.w, [px, pb] = this.panel ?? [w, VOID]
    for (let i = 0; i < n; i++) {
      const k = tc[i]!
      out.bg[i] = k && tb[i]! >= 0 ? tb[i]! : i % w >= px ? pb : VOID
      out.ch[i] = k || artCh[i]!
      out.fg[i] = k ? tf[i]! : artFg[i]!
      out.lk[i] = k ? this.lk[i]! : 0
    }
    return out
  }

  /** clear text and keep the art out of a rectangle */
  clearRect(x0: number, y0: number, x1: number, y1: number) {
    const w = this.w
    for (let r = Math.max(0, y0); r < Math.min(this.h, y1); r++)
      for (let q = Math.max(0, x0); q < Math.min(w, x1); q++) {
        this.tc[r * w + q] = 0
        this.tb[r * w + q] = NONE
        this.lk[r * w + q] = 0
        this.kill[r * w + q] = 1
      }
  }

  /**
   * Text where there is text; elsewhere the braille dots, coloured along the scheme's ramp.
   * `quant` drops low colour bits, so a cell that barely changed is not sent again.
   */
  compose(ramp: number[][], burn: number[], chat: boolean, quant: number): Cells {
    const { out, tc, tf, tb, mask, pL, pM, sum, cnt, hot, kill, mute } = this
    const n = this.w * this.h, w = this.w, [px, pb] = this.panel ?? [w, VOID]
    for (let i = 0; i < n; i++) {
      const k = tc[i]!
      out.bg[i] = k && tb[i]! >= 0 ? tb[i]! : i % w >= px ? pb : VOID
      out.lk[i] = k ? this.lk[i]! : 0
      if (k) {
        out.ch[i] = k
        out.fg[i] = tf[i]!
        this.artCh[i] = 32
        this.artFg[i] = 0
        continue
      }
      const live = mask[i]!, tr = pL[i]!
      out.ch[i] = 32
      out.fg[i] = 0
      if ((!live && !(tr > 0.05)) || kill[i] || tc[i - 1] || tc[i + 1]) continue
      if (!live && chat && mute[i]! >= 1) continue
      const q = clamp(live ? (sum[i]! / cnt[i]!) * 0.76 : tr * 0.55), z = Math.min(2.999, q * 3), a = z | 0, f = z - a
      const m = Math.min(1, mute[i]!), ht = live ? clamp(hot[i]! / cnt[i]!) : 0, gm = 26 + q * 44
      let c = 0
      for (let j = 0; j < 3; j++) {
        let v = mix(ramp[a]![j]!, ramp[a + 1]![j]!, f)
        v += (burn[j]! * (0.35 + 0.65 * q) - v) * ht
        v = mix(v, gm, m)
        c = (c << 8) | (v & quant)
      }
      out.ch[i] = 0x2800 | (live || pM[i]!)
      out.fg[i] = c
    }
    // what is not text: kept, for frames that only change the words
    for (let i = 0; i < n; i++) if (tc[i] === 0) (this.artCh[i] = out.ch[i]!), (this.artFg[i] = out.fg[i]!)
    this.artValid = true
    return out
  }
}
