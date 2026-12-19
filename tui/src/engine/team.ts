// The team chat: what the agents on a project, Icarus and the user said to each other. Only the
// short messages of the project's channel; a name opens the session that holds all the rest.
import type { Layout } from "./art"
import { composer, DIM, FAINT, RAISED, SOFT, WARN, WHITE, type ChatFrame, type Hit } from "./chat"
import type { Grid } from "./grid"
import { hold, type Span } from "./links"
import { clamp, plural, wrapped, type Join } from "./util"

export interface Party { name: string; session: string | null }
export interface TeamLine { id: number; at: number; kind: string; from: Party; to: Party; text: string; files: number; approval: boolean }

/** a message's heading, read as a sentence: who, what it does, to whom */
const SAYS: Record<string, [does: string, after: string]> = {
  handoff: ["gives", "a task"],
  ask: ["asks", ""],
  reply: ["answers", ""],
  note: ["tells", ""],
  done: ["tells", "it is done"],
  blocked: ["tells", "it could not finish"],
}
export const called = (p: Party) => (p.name === "user" ? "you" : p.name === "icarus" ? "Icarus" : p.name)
const clock = (at: number) => {
  const d = new Date(at), hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`
  return d.toDateString() === new Date().toDateString() ? hm : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${hm}`
}

interface TRow { head?: TeamLine; s?: string; links?: Span[]; join?: Join; foot?: string; mine?: boolean }

export class TeamChat {
  on = false
  lines: TeamLine[] = []
  private scroll = 0
  private last = 0
  private visible = 10

  open() {
    this.on = true
    this.clear()
  }
  clear() {
    this.lines = []
    this.scroll = this.last = 0
  }
  add(l: TeamLine) {
    if (this.lines.some((x) => x.id === l.id)) return
    this.lines.push(l)
    if (this.lines.length > 1000) this.lines.splice(0, 200)
  }
  page(d: number) {
    this.scroll = Math.max(0, this.scroll + d)
  }
  get pageSize() {
    return Math.max(3, this.visible - 2)
  }

  /** `top`: the first row that is its own; `enter` opens the session a name stands for; `label`: what to show for it */
  draw(G: Grid, R: Layout, o: ChatFrame, top: number, enter: (p: Party) => void, label: (p: Party) => string = called) {
    const { h } = G, { x: X, w: CW } = R.chat!, TW = Math.max(16, Math.min(CW - 6, 100)), rows: TRow[] = []
    for (const l of this.lines) {
      const mine = l.from.name === "user"
      if (rows.length) rows.push({})
      rows.push({ head: l, mine })
      const [text, show] = hold(l.text)
      for (const part of text.split("\n"))
        wrapped(part, TW).forEach(([q, join]) => {
          const [s, links] = show(q)
          rows.push({ s, links, join, mine })
        })
      if (l.files) rows.push({ foot: `${plural(l.files, "file")} changed in its copy` })
    }
    const bot = h - 8, vis = Math.max(1, bot - top)
    if (this.scroll && rows.length > this.last) this.scroll += rows.length - this.last // reading back: what you read stays put
    this.last = rows.length
    this.visible = vis
    this.scroll = clamp(this.scroll, 0, Math.max(0, rows.length - vis))
    if (!rows.length) G.str(X + 3, top + 1, "Nothing was said on this project yet. What agents are given, ask and report shows here.".slice(0, CW - 4), DIM)
    let y = rows.length > vis ? bot - rows.length + this.scroll : top // a short talk starts at the top
    for (const q of rows) {
      if (y >= top && y < bot) {
        G.join[y] = q.join ?? 0
        const bg = q.mine ? RAISED : undefined
        if (q.mine) G.fill(X, X + CW, y, RAISED), G.chr(X, y, "┃", o.accent, RAISED)
        if (q.head) this.heading(G, X + 3, y, CW - 4, q.head, o, bg, enter, label)
        else if (q.foot) G.str(X + 3, y, q.foot, FAINT)
        else if (q.s) {
          G.str(X + 3, y, q.s, WHITE, bg)
          q.links?.forEach(([c, n, url]) => G.link(X + 3 + c, y, n, url))
        }
      }
      y++
    }
    if (this.scroll) {
      const s = "Jump to latest ↓"
      G.str(X + CW - s.length, bot, s, o.accent)
      o.hits.push([X + CW - s.length, bot, s.length, () => (this.scroll = 0)])
    }
    composer(G, R, o, [["@", "to one agent"], ["alt+g", "back to the chat"]])
  }

  private heading(G: Grid, x: number, y: number, w: number, l: TeamLine, o: ChatFrame, bg: any, enter: (p: Party) => void, label: (p: Party) => string) {
    const [does, after] = SAYS[l.kind] ?? SAYS.note!, verb = l.from.name === "user" ? does.slice(0, -1) : does, hits: Hit[] = []
    let c = x
    const put = (s: string, col: number, p?: Party) => {
      const t = s.slice(0, Math.max(0, x + w - c))
      G.str(c, y, t, col, bg)
      if (p?.session && t) hits.push([c, y, t.length, () => enter(p)])
      c += t.length
    }
    const colour = (p: Party) => (p.name === "icarus" ? o.accent : p.name === "user" ? WHITE : SOFT)
    put(label(l.from), colour(l.from), l.from)
    put(` ${l.approval && l.kind === "ask" ? "waits for" : verb} `, l.approval && l.kind === "ask" ? WARN : DIM)
    put(label(l.to), colour(l.to), l.to)
    if (after) put(` ${after}`, l.kind === "blocked" ? WARN : DIM)
    put(`  ${clock(l.at)}`, FAINT)
    o.hits.push(...hits)
  }
}
