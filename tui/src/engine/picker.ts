// A list to choose from, over the conversation and just above the prompt: what /model, /theme,
// /devices and the like open. It has the keys while it is open, so nothing under it is answered blind.
import type { Hit } from "./chat"
import { DIM, FAINT, HINT, RAISED, SOFT, WHITE } from "./chat"
import type { Grid } from "./grid"
import type { Key } from "./input"
import { clamp, shade, wrap } from "./util"
import { shown } from "../keys"

export interface Choice {
  id: string
  name: string
  does?: string
  now?: boolean // the one in use: the list opens on it
  dot?: boolean // marked, without being where it opens
  head?: string // the group it begins, or is in
  colours?: number[] // shown as a swatch
  plain?: boolean // only to be read: it cannot be chosen
}

export interface Menu {
  title: string
  choices: Choice[]
  note?: string // may be several lines; in place of the list while there is none, or above it
  hint?: string | ((c: Choice | undefined) => string)
  find?: boolean // typing filters (default); else letters go to `key`
  /** Enter, or a click. True keeps the list open */
  pick?(c: Choice): boolean | void
  /** another one is under the arrow */
  move?(c: Choice): void
  /** a key the list has no use for; true if it was taken */
  key?(k: string, c: Choice | undefined): boolean | void
  /** typed text as a choice of its own, such as a colour */
  typed?(text: string): Choice | null
  /** closed without choosing */
  cancel?(): void
}

/** how well a word is meant by what was typed: 0 not at all, the larger the better. Forgives a letter left out or wrong */
export function meant(typed: string, word: string): number {
  const q = typed.toLowerCase(), w = word.toLowerCase()
  if (!q) return 1
  if (w === q) return 100
  if (w.startsWith(q)) return 90
  const at = w.indexOf(q)
  if (at >= 0) return /[^a-z0-9]/.test(w[at - 1] ?? "") ? 80 : 70
  let i = 0
  for (const c of w) if (c === q[i]) i++
  if (i === q.length && q.length > 1 && w[0] === q[0]) return 50
  if (q.length > 2) {
    // one letter wrong, or two that changed places
    const near = (a: string, b: string) => a.length === b.length && [...a].filter((c, j) => c !== b[j]).length <= 1
    const start = w.slice(0, q.length)
    if (near(q, start)) return 40
    for (let j = 0; j < q.length - 1; j++) if (q.slice(0, j) + q[j + 1] + q[j] + q.slice(j + 2) === start) return 40
  }
  return 0
}

export class Picker {
  find = ""
  sel = 0
  constructor(public p: Menu, find = "") {
    this.find = find
    const now = this.shown().findIndex((c) => c.now)
    this.sel = Math.max(0, now)
  }

  shown(): Choice[] {
    const q = this.find.trim()
    if (!q) return this.p.choices
    const own = this.p.typed?.(q)
    const words = q.split(/\s+/)
    const found = this.p.choices
      .map((c, i) => ({ c, i, n: Math.min(...words.map((w) => Math.max(meant(w, c.name), c.does?.toLowerCase().includes(w.toLowerCase()) ? 20 : 0, c.head?.toLowerCase().startsWith(w.toLowerCase()) ? 15 : 0))) }))
      .filter((x) => x.n > 0)
      .sort((a, b) => b.n - a.n || a.i - b.i)
      .map((x) => ({ ...x.c, head: undefined }))
    return own ? [own, ...found] : found
  }
  get at(): Choice | undefined {
    return this.shown()[this.sel]
  }
  /** other choices: the one under the arrow stays, if it is still there */
  set(choices: Choice[], note?: string) {
    const was = this.at?.id, first = !this.p.choices.length
    this.p.choices = choices
    this.p.note = note
    const all = this.shown(), i = all.findIndex((c) => (first || was === undefined ? c.now : c.id === was))
    this.sel = clamp(i >= 0 ? i : first ? 0 : this.sel, 0, Math.max(0, all.length - 1))
  }
  private go(d: number) {
    const n = this.shown().length
    if (!n) return
    this.sel = Math.abs(d) === 1 ? (this.sel + d + n) % n : clamp(this.sel + d, 0, n - 1)
    this.p.move?.(this.at!)
  }
  private filter(s: string) {
    this.find = s
    this.sel = 0
    if (this.at) this.p.move?.(this.at)
  }
  /** "close": it is done; "cancel": left without choosing */
  press(e: Key): "close" | "cancel" | null {
    const k = e.key, finds = this.p.find !== false
    if (k === "Escape") return this.find ? (this.filter(""), null) : "cancel"
    if (k === "ArrowUp") this.go(-1)
    else if (k === "ArrowDown") this.go(1)
    else if (k === "PageUp") this.go(-8)
    else if (k === "PageDown") this.go(8)
    else if (k === "Enter") return this.choose(this.at)
    else if (e.altKey || e.ctrlKey) return null
    else if (finds && k === "Backspace") this.filter(this.find.slice(0, -1))
    else if (finds && [...k].length === 1) this.filter(this.find + k)
    else this.p.key?.(k, this.at)
    return null
  }
  paste(s: string) {
    if (this.p.find !== false) this.filter(this.find + s)
  }
  private choose(c: Choice | undefined): "close" | null {
    if (!c || c.plain) return null
    return this.p.pick?.(c) === true ? null : "close"
  }

  /** the list, ending on the row `bottom`; `done` is told when a click closes it, and `says` takes the hint's place for a moment */
  draw(G: Grid, x: number, bottom: number, width: number, accent: number, hits: Hit[], blink: boolean, done: () => void, says = "") {
    const p = this.p, W = Math.min(width, G.w - x - 2), all = this.shown(), inner = W - 4, notes = p.note ? wrap(p.note, inner) : []
    type Row = { c?: Choice; i?: number; head?: string }
    const rows: Row[] = []
    let head: string | undefined
    all.forEach((c, i) => {
      if (c.head && c.head !== head) rows.push({ head: (head = c.head) })
      rows.push({ c, i })
    })
    const extra = 3 + notes.length, most = Math.max(1, Math.min(16, bottom - 1 - extra)), vis = Math.min(Math.max(rows.length, 1), most)
    const at = Math.max(0, rows.findIndex((r) => r.i === this.sel)), from = clamp(at - (vis >> 1), 0, Math.max(0, rows.length - vis))
    const top = bottom - vis - extra + 1
    G.clearRect(x, top, x + W, bottom + 1)
    for (let y = top; y <= bottom; y++) {
      G.fill(x, x + W, y, RAISED)
      hits.push([x, y, W, () => {}]) // what is under it is not clicked through it
    }
    const put = (y: number, dx: number, s: string, col: number, bg = RAISED, room = inner - dx) => room > 0 && G.str(x + 2 + dx, y, s.length > room ? s.slice(0, Math.max(0, room - 1)) + "…" : s, col, bg)
    put(top, 0, p.title, accent)
    if (p.find !== false) {
      const dx = p.title.length + 2
      put(top, dx, `› ${this.find}${blink ? "▏" : ""}`, WHITE)
      if (!this.find) put(top, dx + 4, "type to find", HINT)
    }
    if (all.length > vis) put(top, inner - `${this.sel + 1} of ${all.length}`.length, `${this.sel + 1} of ${all.length}`, FAINT)
    let y = top + 1
    for (const line of notes) put(y++, 0, line, DIM)
    if (!rows.length && !p.note) put(y, 0, "none like that", DIM)
    const col = Math.min(inner - 12, Math.max(14, ...all.map((c) => c.name.length + 3)) + 2)
    rows.slice(from, from + vis).forEach((r) => {
      if (r.head) return void put(y++, 0, r.head, SOFT)
      const c = r.c!, on = r.i === this.sel, bg = on ? shade(accent, 0.32) : RAISED
      G.fill(x, x + W, y, bg)
      put(y, 0, c.now || c.dot ? "●" : " ", accent, bg)
      put(y, 2, c.name, on ? WHITE : c.plain ? DIM : accent, bg, c.does || c.colours ? col - 3 : inner - 2)
      let dx = col
      for (const v of c.colours ?? []) {
        put(y, dx, "██", v, bg)
        dx += 2
      }
      if (c.does) put(y, dx + (c.colours ? 2 : 0), shown(c.does), on ? WHITE : DIM, bg)
      const i = r.i!
      hits.push([x, y, W, () => {
        this.sel = i
        if (this.choose(c) === "close") done()
        else p.move?.(c)
      }])
      y++
    })
    const hint = typeof p.hint === "function" ? p.hint(this.at) : p.hint ?? "Enter choose · Esc leave"
    says ? put(bottom, 0, says, accent) : put(bottom, 0, shown(hint), DIM)
  }
}
