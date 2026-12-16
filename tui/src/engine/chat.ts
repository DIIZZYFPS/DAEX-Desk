// Chat: speech is kept, work is one line that replaces itself, everything else waits to be asked for.
import type { Layout } from "./art"
import type { Grid } from "./grid"
import type { LineEditor } from "./input"
import { clamp, hex, plural, shade, wrap } from "./util"

export const WHITE = hex("#d9d6cf"), DIM = hex("#6c6862"), FAINT = hex("#3f3c38"), HINT = hex("#57534d")
export const SOFT = hex("#a8a49c"), META = hex("#4b4843"), TOOL = hex("#9a958c"), BODY = hex("#c4c0b8")

export type Entry =
  | { k: "say"; who: string; text: string; done?: boolean; reason?: string }
  | { k: "tool"; who: string; text: string; raw: string; out: string; chars: number }
  | { k: "sys"; who: string; text: string } // stopped, failed, a fresh conversation: shown as text, never as speech

/** rows a reply may take: the latest in full up to a ceiling, older ones folded */
export const LATEST_LINES = 12, OLDER_LINES = 3

export type Hit = [x: number, y: number, n: number, act: () => void]

const UNFINISHED: Record<string, string> = {
  max_turns: "ran out of steps, ask it to go on",
  length: "cut off at the token limit",
  over_budget: "the conversation is full, /new starts another",
  empty: "it said nothing",
}

/** the reply as a sentence, not as markdown: the trace keeps the original */
const plain = (s: string) =>
  s
    .replace(/^```.*$/gm, "")
    .replace(/\*\*|__/g, "")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/`/g, "")
    .replace(/\n{2,}/g, "\n")
    .trim()

interface Row {
  who?: string
  s?: string
  me?: boolean
  dim?: boolean
  meta?: string
  open?: number
}

export interface ChatFrame {
  accent: number
  t: number
  busy: boolean
  hits: Hit[]
  editor: LineEditor
  inputOn: boolean
  hint: string
  status: string
}

export class Chat {
  log: Entry[] = []
  scroll = 0
  private lastL = 0
  raw = false
  trace = false
  drawer = 0 // eased toward trace
  private sel = -1
  private dscroll = 0
  private drawerRows = 0
  private drawerVisible = 1

  add(e: Entry) {
    this.log.push(e)
    if (this.log.length > 2000) this.log.splice(0, 500)
  }
  clear() {
    this.log = []
    this.scroll = this.dscroll = 0
    this.sel = -1
  }
  /** the work since the last thing said: [steps, latest phrase] */
  work(): [number, string] {
    let n = 0, text = "thinking"
    for (let i = this.log.length - 1; i >= 0; i--) {
      const m = this.log[i]!
      if (m.k !== "tool") break
      if (!n) text = m.text
      n++
    }
    return [n, text]
  }
  openTrace(at = -1) {
    this.trace = true
    this.sel = at
    this.dscroll = -1 // placed on the next draw, when the rows are known
  }
  page(d: number) {
    if (this.trace) this.dscroll = clamp(this.dscroll + d, 0, Math.max(0, this.drawerRows - this.drawerVisible))
    else this.scroll = Math.max(0, this.scroll + d)
  }
  get pageSize() {
    return this.trace ? Math.max(3, this.drawerVisible - 2) : 10
  }

  /** speech, with the steps before each reply folded into a count */
  private digest() {
    const out: { m: Entry; i: number; steps: number }[] = []
    let steps = 0
    this.log.forEach((m, i) => {
      if (m.k === "tool") steps++
      else {
        out.push({ m, i, steps: m.who === "you" ? 0 : steps })
        if (m.who !== "you") steps = 0
      }
    })
    return out
  }

  draw(G: Grid, R: Layout, o: ChatFrame) {
    const { h } = G, { x, w: cwid } = R.chat!, body = Math.max(16, Math.min(cwid - 12, 68)), L: Row[] = []
    const accent = o.accent
    if (this.raw)
      this.log.forEach((m) => {
        const p = m.k === "say" ? m.text : m.k === "tool" ? "$ " + m.raw : `(${m.text})`
        wrap(p, body).forEach((q, i) => L.push({ who: i ? "" : m.who, s: q, me: m.who === "you", dim: m.k !== "say" }))
        L.push({})
      })
    else {
      const D = this.digest()
      // the reply you are reading now is shown whole; earlier ones fold, so history stays compact
      const latest = D.findLast(({ m }) => m.k === "say" && m.who !== "you")?.i
      D.forEach(({ m, i, steps }, j) => {
        const same = j > 0 && D[j - 1]!.m.who === m.who && D[j - 1]!.m.k === m.k
        if (j && !same) L.push({}) // a blank row only when the speaker changes
        const bits: string[] = []
        if (m.k === "sys") {
          if (steps) bits.push(plural(steps, "step"))
          L.push({ meta: [m.text, ...bits].join("   "), open: i })
          return
        }
        const all = wrap(m.k === "say" && m.who !== "you" ? plain(m.text) : m.text, body)
        const room = i === latest || m.who === "you" ? LATEST_LINES : OLDER_LINES, cut = all.length > room
        ;(cut ? all.slice(0, room) : all).forEach((q, k) => L.push({ who: k || same ? "" : m.who, s: q, me: m.who === "you" }))
        if (cut) bits.push(`${all.length - room} more lines`)
        if (steps) bits.push(plural(steps, "step"))
        if (m.k === "say" && m.done === false && m.reason) bits.push(UNFINISHED[m.reason] ?? m.reason)
        if (bits.length) L.push({ meta: bits.join("   "), open: i })
      })
    }
    const strip = this.raw ? 0 : 4, bot = h - 5 - strip
    if (this.scroll && L.length > this.lastL) this.scroll += L.length - this.lastL // reading back: what you read stays put
    this.lastL = L.length
    this.scroll = clamp(this.scroll, 0, Math.max(0, L.length - bot + 4))
    let y = bot - L.length + this.scroll
    if (this.scroll) G.str(x + 10, bot, `${this.scroll} lines newer   PgDn`, accent)
    for (const q of L) {
      if (y > 2 && y < bot) {
        if (q.who) G.str(x, y, q.who.slice(0, 9), q.me ? DIM : accent)
        if (q.s) G.str(x + 10, y, q.s, q.me ? SOFT : q.dim ? DIM : WHITE)
        if (q.meta) {
          const s = q.meta.slice(0, body), at = q.open!
          G.str(x + 10, y, s, this.trace && this.sel === at ? accent : META)
          o.hits.push([x + 10, y, s.length, () => (this.trace && this.sel === at ? (this.trace = false) : this.openTrace(at))])
        }
      }
      y++
    }
    // work: one line above the prompt that replaces itself
    if (strip && o.busy) {
      const [n, text] = this.work(), r = h - 6, dots = "⠁⠂⠄⡀⢀⠠⠐⠈"[((o.t * 8) | 0) % 8]!
      G.str(x, r, "ICARUS", shade(accent, 0.5))
      G.chr(x + 8, r, dots, shade(accent, 0.8))
      const s = (text + (n > 1 ? `   ${n} steps` : "")).slice(0, body)
      G.str(x + 10, r, s, DIM)
      o.hits.push([x, r, 10 + s.length, () => (this.trace ? (this.trace = false) : this.openTrace())])
    }
    o.editor.draw(G, x, h - 3, cwid, o.inputOn, o.t, { mark: accent, text: WHITE, hint: HINT, dim: DIM }, o.hint)
    G.str(x + 2, h - 2, o.status.slice(0, cwid - 2), FAINT)
    this.drawDrawer(G, R, accent)
  }

  /** everything, unfiltered. The art gives up its room, and takes it back when you are done reading */
  private drawDrawer(G: Grid, R: Layout, accent: number) {
    if (this.drawer <= 0.5 || !this.trace) return
    const { w, h } = G
    const X = R.behind ? Math.max(2, w < 110 ? 2 : R.chat!.x + R.chat!.w + 4) : R.x + 2, W2 = w - X - 4
    G.clearRect(X - 2, 2, w, h)
    const rows: [string, number][] = []
    let start = 0
    this.log.forEach((m, i) => {
      if (i === this.sel) start = rows.length
      if (m.k === "say") {
        rows.push([m.who, m.who === "you" ? DIM : accent])
        wrap(m.text, W2 - 2).forEach((q) => rows.push([q, m.who === "you" ? SOFT : WHITE]))
      } else if (m.k === "tool") {
        wrap("$ " + m.raw, W2 - 2).forEach((q) => rows.push([q, TOOL]))
        const lines = m.out.split("\n"), shown = lines.slice(0, 12)
        shown.forEach((q) => wrap(q, W2 - 4).forEach((z) => rows.push(["  " + z, HINT])))
        if (m.chars > m.out.length || lines.length > shown.length) rows.push([`  … ${m.chars} chars in all`, FAINT])
      } else rows.push([`(${m.text})`, DIM])
      rows.push(["", 0])
    })
    const top = 5, vis = Math.max(1, h - 3 - top)
    this.drawerRows = rows.length
    this.drawerVisible = vis
    const most = Math.max(0, rows.length - vis)
    if (this.dscroll < 0) this.dscroll = this.sel >= 0 ? clamp(rows.length - start - vis, 0, most) : 0
    this.dscroll = clamp(this.dscroll, 0, most)
    G.str(X, 3, "ICARUS", accent)
    G.str(X + 8, 3, "everything, unfiltered", DIM)
    G.str(w - 16, 3, "Alt+T closes", DIM)
    const from = Math.max(0, rows.length - vis - this.dscroll)
    rows.slice(from, from + vis).forEach((q, i) => G.str(X, top + i, q[0].slice(0, W2), q[1]))
    if (most) G.str(X, h - 2, `line ${from + Math.min(vis, rows.length - from)} of ${rows.length}   PgUp PgDn`, FAINT)
  }
}
