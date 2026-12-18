// The prompt: one line, with a cursor, word deletion and history.
import type { Grid } from "./grid"

export interface Key {
  key: string // "a", "Enter", "ArrowUp", ...
  ctrlKey?: boolean
  altKey?: boolean
  shiftKey?: boolean
  typed?: string // the symbol it was, where Option typed one (keys.ts)
}

export class LineEditor {
  text = ""
  cur = 0
  history: string[] = []
  private hi = -1 // position in history while browsing, -1 = the draft
  private stash = ""

  set(s: string) {
    this.text = s
    this.cur = s.length
  }
  take(): string {
    const s = this.text
    if (s.trim() && this.history.at(-1) !== s) this.history.push(s)
    if (this.history.length > 200) this.history.shift()
    this.hi = -1
    this.set("")
    return s
  }
  insert(s: string) {
    this.text = this.text.slice(0, this.cur) + s + this.text.slice(this.cur)
    this.cur += s.length
    this.hi = -1
  }

  /** returns false if the key is not an editing key */
  press(e: Key): boolean {
    const k = e.key, s = this.text
    const wordLeft = () => {
      let i = this.cur
      while (i > 0 && s[i - 1] === " ") i--
      while (i > 0 && s[i - 1] !== " ") i--
      return i
    }
    if (e.ctrlKey) {
      if (k === "a") this.cur = 0
      else if (k === "e") this.cur = s.length
      else if (k === "u") {
        this.text = s.slice(this.cur)
        this.cur = 0
      } else if (k === "k") this.text = s.slice(0, this.cur)
      else if (k === "w" || k === "Backspace") {
        const i = wordLeft()
        this.text = s.slice(0, i) + s.slice(this.cur)
        this.cur = i
      } else if (k === "ArrowLeft") this.cur = wordLeft()
      else if (k === "ArrowRight") {
        let i = this.cur
        while (i < s.length && s[i] === " ") i++
        while (i < s.length && s[i] !== " ") i++
        this.cur = i
      } else if (k === "Delete") {
        this.text = s.slice(0, this.cur) + s.slice(this.cur).replace(/^ *[^ ]*/, "")
      } else return false
      return true
    }
    if (k === "Backspace") {
      if (this.cur > 0) {
        this.text = s.slice(0, this.cur - 1) + s.slice(this.cur)
        this.cur--
      }
    } else if (k === "Delete") this.text = s.slice(0, this.cur) + s.slice(this.cur + 1)
    else if (k === "ArrowLeft") this.cur = Math.max(0, this.cur - 1)
    else if (k === "ArrowRight") this.cur = Math.min(s.length, this.cur + 1)
    else if (k === "Home") this.cur = 0
    else if (k === "End") this.cur = s.length
    else if (k === "ArrowUp" || k === "ArrowDown") {
      const H = this.history
      if (!H.length) return true
      if (this.hi < 0) this.stash = s
      const i = k === "ArrowUp" ? (this.hi < 0 ? H.length - 1 : Math.max(0, this.hi - 1)) : this.hi < 0 ? -1 : this.hi + 1
      this.hi = i >= H.length ? -1 : i
      this.set(this.hi < 0 ? this.stash : H[this.hi]!)
    } else if (k.length === 1 && !e.altKey) this.insert(k)
    else return false
    return true
  }

  /** draw at x,y within width; the cursor blinks while `on` */
  draw(G: Grid, x: number, y: number, width: number, on: boolean, t: number, colours: { mark: number; text: number; hint: number; dim: number }, hint = "", label = "", lead?: { n: number; col: number }) {
    G.str(x, y, "› ", on ? colours.mark : colours.dim)
    G.str(x + 2, y, label, colours.dim)
    const room = Math.max(8, width - 3 - label.length), s = this.text
    // keep the cursor in view: scroll by whole thirds so the line does not crawl
    let from = 0
    if (s.length >= room) {
      const step = Math.max(4, (room / 3) | 0)
      from = Math.max(0, Math.min(s.length - room + 1, Math.ceil((this.cur - room + 2) / step) * step))
    }
    const vis = s.slice(from, from + room - 1), X = x + 2 + label.length
    if (vis) G.str(X, y, vis, colours.text)
    else if (hint) G.str(X + 2, y, hint, colours.hint)
    // the start of the line in its own colour: a command being typed
    if (lead) for (let i = from; i < Math.min(lead.n, from + vis.length); i++) G.chr(X + i - from, y, s[i]!, lead.col)
    if (from > 0) G.chr(X - 1, y, "…", colours.dim)
    if (on && t % 1.1 < 0.65) {
      // at the end a thin bar, as drawn; inside the text the letter under it is inverted
      if (this.cur < s.length) G.chr(X + this.cur - from, y, s[this.cur]!, 0x030304, colours.text)
      else G.chr(X + this.cur - from, y, "▏", colours.text)
    }
  }
}
