// Chat: speech is kept, work is one line that replaces itself, everything else waits to be asked for.
import type { Layout } from "./art"
import type { Grid } from "./grid"
import type { LineEditor } from "./input"
import { shown } from "../keys"
import { hold, type Span } from "./links"
import { clamp, hex, plural, shade, wrap, wrapped, type Join } from "./util"
import TOKENS from "../../../design/tokens.json"

// colours and words come from design/tokens.json, shared with the Android app
const { text: T, surface: S, words: W } = TOKENS
export const WHITE = hex(T.white), DIM = hex(T.dim), FAINT = hex(T.faint), HINT = hex(T.hint)
export const SOFT = hex(T.soft), META = hex(T.meta), TOOL = hex(T.tool), BODY = hex(T.body)
/** the full chat's surfaces, a step above the void: your messages, the composer, the side panel */
export const RAISED = hex(S.raised), FIELD = hex(S.field), PANEL = hex(S.panel), WARN = hex(S.warn)

export type Entry =
  | { k: "say"; who: string; text: string; done?: boolean; reason?: string; secs?: number; model?: string }
  | { k: "tool"; who: string; text: string; raw: string; out: string; chars: number }
  | { k: "sys"; who: string; text: string } // stopped, failed, a fresh conversation: shown as text, never as speech

/** rows a reply may take: the latest in full up to a ceiling, older ones folded */
export const LATEST_LINES = 12, OLDER_LINES = 3

export type Hit = [x: number, y: number, n: number, act: () => void]

const UNFINISHED: Record<string, string> = W.unfinished

/** the reply as a sentence, not as markdown: the trace keeps the original */
const plain = (s: string) =>
  s
    .replace(/^```.*$/gm, "")
    .replace(/\*\*|__/g, "")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/`/g, "")
    .replace(/\n{2,}/g, "\n")
    .trim()

/** a reply as prose for the full-width chat: headings, hanging list items, indented code */
function prose(text: string, width: number, accent: number): [string, number, Span[]?, Join?][] {
  const rows: [string, number, Span[]?, Join?][] = []
  let code = false
  for (const whole of text.split("\n")) {
    if (/^\s*```/.test(whole)) {
      code = !code
      continue
    }
    const [line, show] = hold(whole, !code)
    const add = (lead: string, [q, join]: [string, Join], col: number) => {
      const [s, links] = show(q)
      rows.push([lead + s, col, links.map(([c, n, url]) => [c + lead.length, n, url]), join])
    }
    if (code) wrapped(line, width - 2).forEach((q) => add("  ", q, TOOL))
    else if (/^#{1,6}\s/.test(line)) {
      if (rows.length && rows.at(-1)![0]) rows.push(["", 0])
      wrapped(line.replace(/^#+\s+/, "").replace(/\*\*|__|`/g, ""), width).forEach((q) => add("", q, accent))
    } else {
      const t = line.replace(/\*\*|__|`/g, ""), bullet = /^\s*([-*•]|\d+[.)])\s+/.exec(t)
      if (bullet) {
        // a list item hangs under its own text, not under its mark
        const pad = " ".repeat(bullet[0].length)
        wrapped(t.slice(bullet[0].length), width - pad.length).forEach((q, j) => add(j ? pad : bullet[0], q, WHITE))
      } else wrapped(t, width).forEach((q) => add("", q, WHITE))
    }
  }
  while (rows.length && !rows.at(-1)![0]) rows.pop()
  return rows
}

interface Row {
  who?: string
  s?: string
  join?: Join
  links?: Span[]
  me?: boolean
  dim?: boolean
  meta?: string
  open?: number
  read?: boolean // the message was cut: its count opens the full chat there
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
  model?: string
  /** who answers here, when it is not Icarus */
  name?: string
  side?: boolean // the side panel is there, and says what the status line would
  lead?: { n: number; col: number } // a command at the start of the prompt
  team?: boolean // other agents are on this project: their chat is a key away
  hands?: string // what it may do, in a word or two ("reads only", "asks first")
}

const ICON: [RegExp, string][] = [[/^(read|open)/, "→"], [/^(list|find|glob|search|grep)/, "✱"], [/note/, "◆"]]
const icon = (raw: string) => ICON.find(([r]) => r.test(raw))?.[1] ?? "•"
const took = (s: number) => (s < 60 ? `${Math.max(1, Math.round(s))}s` : `${(s / 60) | 0}m ${String(Math.round(s % 60)).padStart(2, "0")}s`)

interface FRow {
  s?: string
  join?: Join
  links?: Span[]
  col?: number
  block?: boolean // your message: a raised block with a bar
  tool?: string // a step, with its icon
  foot?: [string, number][]
  spin?: boolean
  at?: number
}

const underline = (G: Grid, x: number, y: number, links?: Span[]) => links?.forEach(([c, n, url]) => G.link(x + c, y, n, url))

/** the prompt of the full chat and the team's: a box at the bottom, who it goes to, and the keys under it */
export function composer(G: Grid, R: Layout, o: ChatFrame, keys: [string, string][]) {
  const { h } = G, { x: X, w: CW } = R.chat!, accent = o.accent, name = o.name ?? "Icarus"
  // the prompt: a box with the bar, and under the line who answers and with what
  for (let r = h - 7; r <= h - 4; r++) G.fill(X, X + CW, r, FIELD), G.chr(X, r, "┃", accent, FIELD)
  o.editor.draw(G, X + 2, h - 6, CW - 3, o.inputOn, o.t, { mark: accent, text: WHITE, hint: HINT, dim: DIM }, o.hint, "", o.lead)
  G.fill(X, X + CW, h - 6, FIELD)
  G.str(X + 4, h - 4, name, accent, FIELD)
  if (o.model) G.str(X + 6 + name.length, h - 4, o.model.slice(0, CW - 30), DIM, FIELD)
  const hands = o.hands ?? "reads only"
  G.str(X + CW - 2 - hands.length, h - 4, hands, FAINT, FIELD)
  G.chr(X, h - 3, "╹", accent)
  G.str(X + 1, h - 3, "▀".repeat(Math.max(0, CW - 1)), FIELD)
  // under the box: the status where there is no panel to say it, and the keys
  let kx = X + CW
  for (const [k, a] of [...keys].reverse()) {
    kx -= a.length + k.length + 3
    G.str(kx, h - 2, k, SOFT)
    G.str(kx + k.length + 1, h - 2, a, DIM)
  }
  if (!o.side) G.str(X + 1, h - 2, o.status.slice(0, Math.max(0, kx - X - 3)), FAINT)
}

export class Chat {
  log: Entry[] = []
  scroll = 0
  private lastL = 0
  raw = false
  trace = false
  /** the full chat: every reply whole, steps inline; he moves to the side panel, or leaves if there is no room */
  full = false // set by the app each frame
  wants = false // a click asked for the full chat: the app takes it from here
  side = false
  private name = "Icarus" // who answers, as of the last draw
  /** the name in the column beside the words, which holds nine */
  private get label() {
    const n = this.name.toUpperCase()
    return n.length > 9 ? n.slice(0, 8) + "…" : n
  }
  drawer = 0 // eased toward the art being gone
  private sel = -1
  private jump = -1 // a message to bring to the top on the next draw
  private visible = 10
  private lastCut = -1 // the latest reply, if it did not fit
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
    this.sel = this.jump = this.lastCut = -1
  }
  /** the art is gone: a trace, or the full chat without a side panel */
  get open() {
    return this.trace || (this.full && !this.side)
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
  /** the chat alone, with every reply whole; `at` is brought to the top, else the latest reply that did not fit */
  openFull(at = this.lastCut) {
    this.wants = true
    this.trace = false
    this.jump = at
    this.scroll = 0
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
    return this.trace ? Math.max(3, this.drawerVisible - 2) : Math.max(3, this.visible - 2)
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
    this.name = o.name ?? "Icarus"
    if (this.full) return this.drawFull(G, R, o)
    const { h } = G, { x, w: cwid } = R.chat!, body = Math.max(16, Math.min(cwid - 12, 68)), L: Row[] = []
    const accent = o.accent
    if (this.raw)
      this.log.forEach((m) => {
        const p = m.k === "say" ? m.text : m.k === "tool" ? "$ " + m.raw : `(${m.text})`
        const [text, show] = hold(p, false)
        wrapped(text, body).forEach(([q, join], i) => {
          const [s, links] = show(q)
          L.push({ who: i ? "" : m.who, s, links, join, me: m.who === "you", dim: m.k !== "say" })
        })
        L.push({})
      })
    else {
      const D = this.digest()
      // the reply you are reading now is shown whole; earlier ones fold, so history stays compact
      const latest = D.findLast(({ m }) => m.k === "say" && m.who !== "you")?.i
      this.lastCut = -1
      D.forEach(({ m, i, steps }, j) => {
        const same = j > 0 && D[j - 1]!.m.who === m.who && D[j - 1]!.m.k === m.k
        if (j && !same) L.push({}) // a blank row only when the speaker changes
        const bits: string[] = []
        if (m.k === "sys") {
          if (steps) bits.push(plural(steps, "step"))
          L.push({ meta: [m.text, ...bits].join("   "), open: i })
          return
        }
        const his = m.who !== "you", [text, show] = hold(m.text, his), all = wrapped(his ? plain(text) : text, body).map(([q, join]) => [...show(q), join] as const)
        const room = i === latest || m.who === "you" ? LATEST_LINES : OLDER_LINES, cut = all.length > room
        ;(cut ? all.slice(0, room) : all).forEach(([s, links, join], k) => L.push({ who: k || same ? "" : m.who, s, links, join, me: m.who === "you" }))
        if (cut) bits.push(`${all.length - room} more lines`)
        if (cut && i === latest) this.lastCut = i
        if (steps) bits.push(plural(steps, "step"))
        if (m.k === "say" && m.done === false && m.reason) bits.push(UNFINISHED[m.reason] ?? m.reason)
        if (bits.length) L.push({ meta: bits.join("   "), open: i, read: cut })
      })
    }
    const strip = this.raw ? 0 : 4, bot = h - 5 - strip
    if (this.scroll && L.length > this.lastL) this.scroll += L.length - this.lastL // reading back: what you read stays put
    this.lastL = L.length
    this.visible = bot - 3
    this.scroll = clamp(this.scroll, 0, Math.max(0, L.length - bot + 4))
    let y = bot - L.length + this.scroll
    if (this.scroll) G.str(x + 10, bot, `${this.scroll} lines newer   PgDn`, accent)
    for (const q of L) {
      if (y > 2 && y < bot) {
        if (q.who) G.str(x, y, q.me ? q.who : this.label, q.me ? DIM : accent)
        G.join[y] = q.join ?? 0
        if (q.s) G.str(x + 10, y, q.s, q.me ? SOFT : q.dim ? DIM : WHITE), underline(G, x + 10, y, q.links)
        if (q.meta) {
          const s = q.meta.slice(0, body), at = q.open!
          G.str(x + 10, y, s, this.trace && this.sel === at ? accent : META)
          // a cut reply opens to be read; a count of steps opens the work behind it
          o.hits.push([x + 10, y, s.length, q.read ? () => this.openFull(at) : () => (this.trace && this.sel === at ? (this.trace = false) : this.openTrace(at))])
        }
      }
      y++
    }
    // work: one line above the prompt that replaces itself
    if (strip && o.busy) {
      const [n, text] = this.work(), r = h - 6, dots = "⠁⠂⠄⡀⢀⠠⠐⠈"[((o.t * 8) | 0) % 8]!
      G.str(x, r, this.label.slice(0, 7), shade(accent, 0.5))
      G.chr(x + 8, r, dots, shade(accent, 0.8))
      const s = (text + (n > 1 ? `   ${n} steps` : "")).slice(0, body)
      G.str(x + 10, r, s, DIM)
      o.hits.push([x, r, 10 + s.length, () => (this.trace ? (this.trace = false) : this.openTrace())])
    }
    o.editor.draw(G, x, h - 3, cwid, o.inputOn, o.t, { mark: accent, text: WHITE, hint: HINT, dim: DIM }, o.hint, "", o.lead)
    G.str(x + 2, h - 2, o.status.slice(0, cwid - 2), FAINT)
    this.drawDrawer(G, R, accent)
  }

  private lastF = 0
  /**
   * The full chat, laid out the way terminal agents usually are: your messages as raised blocks with a bar,
   * replies as prose with their steps inline and a line under each saying who, with what, and how long,
   * and the prompt in a box at the bottom.
   */
  private drawFull(G: Grid, R: Layout, o: ChatFrame) {
    const { h } = G, { x: X, w: CW } = R.chat!, accent = o.accent, TW = Math.max(16, Math.min(CW - 6, 100))
    const rows: FRow[] = [], starts: number[] = []
    let steps = 0
    this.log.forEach((m, i) => {
      starts[i] = rows.length
      if (m.k === "say" && m.who === "you") {
        if (rows.length) rows.push({})
        rows.push({ block: true, at: i })
        const [text, show] = hold(m.text, false)
        wrapped(text, TW).forEach(([q, join]) => {
          const [s, links] = show(q)
          rows.push({ block: true, s, links, join, at: i })
        })
        rows.push({ block: true, at: i })
        steps = 0
      } else if (m.k === "tool") {
        if (!steps++) rows.push({})
        rows.push({ s: m.text, tool: icon(m.raw), at: i })
      } else if (m.k === "say") {
        rows.push({})
        prose(m.text, TW, accent).forEach(([s, col, links, join]) => rows.push({ s, col, links, join }))
        rows.push({})
        const foot: [string, number][] = [["▣ ", accent], [this.name, accent]]
        if (m.model) foot.push([` · ${m.model}`, DIM])
        if (m.secs) foot.push([` · ${took(m.secs)}`, DIM])
        if (steps) foot.push([` · ${plural(steps, "step")}`, DIM])
        if (m.done === false && m.reason) foot.push([` · ${UNFINISHED[m.reason] ?? m.reason}`, WARN])
        rows.push({ foot, at: i })
        steps = 0
      } else {
        rows.push({})
        const [text, show] = hold(m.text), [s, links] = show(text)
        rows.push({ s, links, col: META, at: i })
      }
    })
    if (o.busy) rows.push({}, { spin: true })

    // rows 1 .. bot-1 hold the conversation; the box below holds the prompt
    const bot = h - 8, vis = bot - 1
    if (this.jump >= 0 && starts[this.jump] !== undefined) this.scroll = rows.length - starts[this.jump]! - vis // that message at the top
    this.jump = -1
    if (this.scroll && rows.length > this.lastF) this.scroll += rows.length - this.lastF // reading back: what you read stays put
    this.lastF = rows.length
    this.visible = vis
    this.scroll = clamp(this.scroll, 0, Math.max(0, rows.length - vis))
    let y = bot - rows.length + this.scroll
    for (const q of rows) {
      if (y >= 1 && y < bot) {
        G.join[y] = q.join ?? 0
        if (q.block) {
          G.fill(X, X + CW, y, RAISED)
          G.chr(X, y, "┃", accent, RAISED)
          if (q.s) G.str(X + 3, y, q.s, WHITE, RAISED), underline(G, X + 3, y, q.links)
          const at = q.at!
          if (q.s) o.hits.push([X, y, CW, () => this.openTrace(at)])
        } else if (q.tool) {
          const at = q.at!, s = q.s!.slice(0, TW - 2)
          G.chr(X + 3, y, q.tool, DIM)
          G.str(X + 5, y, s, DIM)
          o.hits.push([X + 3, y, s.length + 2, () => this.openTrace(at)])
        } else if (q.foot) {
          let c = X + 3
          for (const [s, col] of q.foot) G.str(c, y, s, col), (c += [...s].length)
          const at = q.at!
          o.hits.push([X + 3, y, c - X - 3, () => this.openTrace(at)])
        } else if (q.spin) {
          // the steps are listed above it as they come: this only says he is still at it
          G.chr(X + 3, y, "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[((o.t * 12) | 0) % 10]!, accent)
          G.str(X + 5, y, "thinking", DIM)
        } else if (q.s) G.str(X + 3, y, q.s, q.col ?? WHITE), underline(G, X + 3, y, q.links)
      }
      y++
    }
    if (this.scroll) {
      const s = "Jump to latest ↓"
      G.str(X + CW - s.length, bot, s, accent)
      o.hits.push([X + CW - s.length, bot, s.length, () => (this.scroll = 0)])
    }

    composer(G, R, { ...o, name: this.name }, o.busy ? [["esc", "stop"]] : [["/", "commands"], ["alt+f", "him"], ["alt+t", "every step"], ...(o.team && o.side ? [["alt+g", "team"] as [string, string]] : [])])
    this.drawDrawer(G, R, accent)
  }


  /** everything, unfiltered. The art gives up its room, and takes it back when you are done reading */
  private drawDrawer(G: Grid, R: Layout, accent: number) {
    if (this.drawer <= 0.5 || !this.trace) return
    const { w, h } = G
    const X = this.full ? 4 : R.behind ? Math.max(2, w < 110 ? 2 : R.chat!.x + R.chat!.w + 4) : R.x + 2, W2 = w - X - 4
    G.clearRect(X - 2, 2, w, h)
    const rows: [string, number, Span[]?, Join?][] = []
    G.join.fill(0)
    const add = (text: string, width: number, col: number, lead = "") => {
      const [held, show] = hold(text, false) // unfiltered: markdown stays as it was written
      wrapped(held, width).forEach(([q, join]) => {
        const [s, links] = show(q)
        rows.push([lead + s, col, links.map(([c, n, url]) => [c + lead.length, n, url]), join])
      })
    }
    let start = 0
    this.log.forEach((m, i) => {
      if (i === this.sel) start = rows.length
      if (m.k === "say") {
        rows.push([m.who === "you" ? m.who : this.name.toUpperCase(), m.who === "you" ? DIM : accent])
        add(m.text, W2 - 2, m.who === "you" ? SOFT : WHITE)
      } else if (m.k === "tool") {
        add("$ " + m.raw, W2 - 2, TOOL)
        const lines = m.out.split("\n"), shown = lines.slice(0, 12)
        shown.forEach((q) => add(q, W2 - 4, HINT, "  "))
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
    G.str(X, 3, this.name.toUpperCase(), accent)
    G.str(X + this.name.length + 2, 3, "everything, unfiltered", DIM)
    G.str(w - 16, 3, shown("Alt+T closes"), DIM)
    const from = Math.max(0, rows.length - vis - this.dscroll)
    rows.slice(from, from + vis).forEach((q, i) => {
      G.str(X, top + i, q[0].slice(0, W2), q[1])
      underline(G, X, top + i, q[2])
      G.join[top + i] = q[3] ?? 0
    })
    if (most) G.str(X, h - 2, `line ${from + Math.min(vis, rows.length - from)} of ${rows.length}   PgUp PgDn`, FAINT)
  }
}
