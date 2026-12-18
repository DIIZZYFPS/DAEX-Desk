// Settings › config: every setting in ~/.config/daex/config.json by its dotted path, edited in
// place. Each change is checked and saved by the same code as `daex config set` (daexconfig.py),
// so a value the Portal could not run with is refused with the reason, and nothing is written.
import type { Hit } from "./chat"
import { BODY, DIM, HINT, SOFT, WHITE } from "./chat"
import type { Grid } from "./grid"
import type { Key } from "./input"
import { hex, wrap } from "./util"
import { shown } from "../keys"

export interface ConfigHost {
  /** the config as daexconfig.py reads it (keys written in it masked), and where it is */
  read(): Promise<{ ok: boolean; cfg?: any; path?: string; problem?: string }>
  /** set a dotted path to a typed value (JSON or text), or remove it (null) */
  set(path: string, value: string | null): Promise<{ ok: boolean; problems?: string[]; moved?: string | null }>
}

type Row = { path: string; value: unknown }
const RED = hex("#ff6a5a")

/** the leaves of the config, by path: objects are walked, anything else is one value */
export function leaves(cfg: any, prefix = ""): Row[] {
  const out: Row[] = []
  for (const [k, v] of Object.entries(cfg ?? {})) {
    const path = prefix ? `${prefix}.${k}` : k
    if (path === "version") continue // the program's to change
    if (v && typeof v === "object" && !Array.isArray(v) && Object.keys(v).length) out.push(...leaves(v, path))
    else out.push({ path, value: v })
  }
  return out
}

/** a value as it is typed: text as is, the rest as JSON */
export const typed = (v: unknown) => (typeof v === "string" ? v : JSON.stringify(v))

export class ConfigPage {
  rows: Row[] = []
  sel = 0
  top = 0
  text: string | null = null // a value (or for a new one, "path = value") being typed
  adding = false
  private asWas = false // the value is as it was when opened: what is pasted takes its place
  msg = ""
  problems: string[] = []
  loading = true
  pending = false
  file = ""

  constructor(
    private host: ConfigHost,
    private saved: () => void, // the config changed: the other settings pages read it again
    private close: () => void,
  ) {
    this.load()
  }

  get busy() {
    return this.loading || this.pending
  }

  load(keepPath?: string) {
    this.loading = true
    this.host.read().then(
      (r) => {
        this.loading = false
        if (!r.ok) {
          this.problems = [r.problem || "the config could not be read"]
          return
        }
        this.file = r.path ?? ""
        this.rows = leaves(r.cfg)
        const at = keepPath ? this.rows.findIndex((x) => x.path === keepPath) : -1
        this.sel = Math.max(0, Math.min(at >= 0 ? at : this.sel, this.rows.length - 1))
      },
      (e) => {
        this.loading = false
        this.problems = [String(e?.message ?? e)]
      },
    )
  }

  private apply(path: string, value: string | null) {
    this.pending = true
    this.problems = []
    this.msg = ""
    this.host.set(path, value).then(
      (r) => {
        this.pending = false
        if (!r.ok) {
          this.problems = r.problems?.length ? r.problems : ["not saved"]
          return
        }
        this.text = null
        this.adding = false
        this.msg = value === null ? `removed ${path}` : r.moved ? `saved; the key is kept in secrets.json as ${r.moved}` : `saved ${path}`
        this.saved()
        this.load(path)
      },
      (e) => {
        this.pending = false
        this.problems = [String(e?.message ?? e)]
      },
    )
  }

  draw(G: Grid, x: number, cw: number, h: number, t: number, accent: number, hits: Hit[]) {
    const y0 = 3, foot = h - 7 - Math.min(3, this.problems.length), n = Math.max(3, foot - y0)
    if (this.sel < this.top) this.top = this.sel
    if (this.sel >= this.top + n) this.top = this.sel - n + 1
    G.str(x, y0 - 1, (this.file || "config").slice(0, cw), DIM)
    if (this.loading && !this.rows.length) G.str(x, y0 + 1, "Reading" + ".".repeat(((t * 3) | 0) % 4), DIM)
    const pw = Math.min(Math.floor(cw * 0.45), Math.max(12, ...this.rows.map((r) => r.path.length + 2)))
    this.rows.slice(this.top, this.top + n).forEach((row, i) => {
      const at = this.top + i, on = at === this.sel && !this.adding, r = y0 + i
      if (on) G.chr(x - 2, r, "▎", accent)
      G.str(x, r, row.path.slice(0, pw - 1), on ? WHITE : SOFT)
      const editing = on && this.text !== null
      const v = editing ? "" : typed(row.value)
      G.str(x + pw, r, v.slice(0, cw - pw), row.value === null ? DIM : on ? WHITE : BODY)
      if (editing) this.drawText(G, x + pw, r, t, accent, cw - pw)
      hits.push([x, r, cw, () => {
        this.sel = at
        this.press({ key: "Enter" })
      }])
    })
    if (this.top + n < this.rows.length) G.str(x, y0 + n, `↓ ${this.rows.length - this.top - n} more`, HINT)
    let r = foot + 1
    if (this.adding && this.text !== null) {
      G.str(x, r - 1, "a new setting: path = value, e.g. agent.temperature = 0.3", DIM)
      this.drawText(G, x, r, t, accent, cw)
      r += 1
    }
    for (const p of this.problems.slice(0, 3)) {
      G.str(x, r, "×", RED)
      G.str(x + 2, r, p.slice(0, cw - 2), WHITE)
      r++
    }
    if (this.msg && !this.problems.length) G.str(x, r, this.msg.slice(0, cw), accent)
    const row = this.rows[this.sel]
    if (this.text === null && row && !this.problems.length && !this.msg) {
      const note = NOTES[row.path.replace(/^(providers|models)\.[^.]+/, "$1.*")]
      if (note) wrap(note, cw).slice(0, 2).forEach((l, i) => G.str(x, r + i, l, HINT))
    }
    G.str(x, h - 3,
      this.pending ? "saving…"
      : this.text !== null ? shown("Enter saves   Esc leaves it   Ctrl+U empties it   text, or JSON: 3, true, null, [..]")
      : "↑↓ move   Enter change   n new   d remove   Esc back", DIM)
  }

  private drawText(G: Grid, x: number, r: number, t: number, accent: number, w: number) {
    const v = this.text ?? "", shown = v.length > w - 4 ? "…" + v.slice(-(w - 5)) : v
    G.str(x, r, "› ", accent)
    G.str(x + 2, r, shown, WHITE)
    if (t % 1.1 < 0.65) G.chr(x + 2 + shown.length, r, "▏", WHITE)
  }

  /** text from the clipboard: into what is being typed, else as a new value for the setting chosen, kept by Enter */
  paste(s: string) {
    if (this.pending || !s) return
    if (this.text === null) {
      if (!this.rows[this.sel]) return
      this.msg = ""
      this.problems = []
      this.asWas = true
    }
    this.text = ((this.asWas ? "" : this.text ?? "") + s).slice(0, 2000)
    this.asWas = false
  }

  /** true when the key was used */
  press(e: Key): boolean {
    const k = e.key
    if (this.pending) return true
    if (this.text !== null) {
      this.asWas = false
      if (k === "Escape") {
        this.text = null
        this.adding = false
        this.problems = []
      } else if (k === "Enter") {
        if (this.adding) {
          const m = /^\s*([\w-]+(?:\.[\w-]+)+)\s*=\s*(.*)$/.exec(this.text)
          if (!m) this.problems = ["write it as path = value, e.g. models.memory = null"]
          else this.apply(m[1]!, m[2]!.trim())
        } else {
          const row = this.rows[this.sel]
          if (row) this.apply(row.path, this.text)
        }
      } else if (e.ctrlKey && k === "u") this.text = ""
      else if (k === "Backspace") this.text = this.text.slice(0, -1)
      else if (k.length === 1 && !e.ctrlKey) this.text = (this.text + k).slice(0, 2000)
      return true
    }
    this.msg = ""
    if (k === "Escape") {
      this.close()
      return true
    }
    if (k === "ArrowDown") this.sel = Math.min(this.rows.length - 1, this.sel + 1)
    else if (k === "ArrowUp") this.sel = Math.max(0, this.sel - 1)
    else if (k === "PageDown") this.sel = Math.min(this.rows.length - 1, this.sel + 10)
    else if (k === "PageUp") this.sel = Math.max(0, this.sel - 10)
    else if (k === "Enter" || k === " ") {
      const row = this.rows[this.sel]
      if (row) {
        this.problems = []
        this.text = typed(row.value)
        this.asWas = true
      }
    } else if (e.ctrlKey || e.altKey) return true // not the letters below
    else if (k === "n") {
      this.problems = []
      this.adding = true
      this.text = ""
    } else if (k === "d" || k === "Delete") {
      const row = this.rows[this.sel]
      if (row) this.apply(row.path, null)
    } else if (k === "r") this.load(this.rows[this.sel]?.path)
    return true
  }
}

/** a line about what a setting does, for the one selected */
const NOTES: Record<string, string> = {
  you: "What Icarus calls you.",
  root: "The setup's folder: always one of the projects a conversation can open.",
  "providers.*.kind": "openai (any OpenAI-compatible server), anthropic, or chatgpt (a ChatGPT plan, signed in).",
  "providers.*.url": "The server's address; for openai, its /v1 base.",
  "providers.*.key": "secret:NAME (in secrets.json) or env:VAR. A key typed here is moved to secrets.json.",
  "providers.*.headers": "Extra request headers, as JSON.",
  "models.*.provider": "Which provider this role runs on.",
  "models.*.model": "The model's name, as the provider calls it.",
  "models.*.context": "Its context in tokens; 0 asks the server.",
  "models.worker": "The model DAEX's own worker uses; null: the main model.",
  "models.memory": "null: summaries are written by the main model.",
  "models.embed": "null: recall searches by keyword only.",
  "agent.budget": "The history's token budget; 0 sizes it from the model.",
  "agent.maxTurns": "Steps it may take for one question.",
  "agent.temperature": "Not sent to Claude or a ChatGPT plan, which refuse it.",
  "agent.hands": 'What your model may do, as Icarus or as the worker he hands work to: ["read"], plus "write" and "run", which ask you first.',
  "agent.compaction": "extractive (keeps sentences) or model (the memory model summarises).",
  "agent.orchestrate": "true: Icarus hands changes and commands to agents. false: he makes them himself too.",
  "workers.max": "How many agents may work at once; 0 is no limit.",
  "workers.prefer": "Who gets work when you name nobody: daex is your own model.",
  "workers.maxTurns": "Steps DAEX's own worker may take for one task; 0 is no limit.",
  "workers.chain": "Rounds of work Icarus may hand out before you say something; 0 is no limit.",
  "workers.copyMB": "The largest folder copied for an agent when it is not under git; 0 is no limit.",
  "providers.*.timeout": "Seconds to wait for an answer, the server's queue included (300).",
  "web.search": "tavily (needs a key), searxng (your own server, at web.url) or off. Reading pages needs neither.",
  "web.key": "Tavily's key. One typed or pasted here is moved to secrets.json; or secret:NAME, env:VAR.",
  "web.url": "The address of your SearXNG server, with json among its search.formats.",
  "portal.port": "The Portal's port; the model it lends is on the next. Restart the Portal after a change.",
  "portal.lendModel": "local, any or off: which main model paired devices may use.",
  "portal.localOnly": "true: the Portal listens on this machine only.",
}
