// Setup: he is drawn as you answer, one part per question. Settings: the same pages, with him whole.
// Nothing is written before the last step, and Enter all the way through is safe.
import { BOXES, SCHEME_NAMES, type Art, type Layout } from "./art"
import type { Hit } from "./chat"
import { BODY, DIM, HINT, META, SOFT, WHITE } from "./chat"
import type { Grid } from "./grid"
import type { Key } from "./input"
import { clamp, hex, wrap } from "./util"
import { shown } from "../keys"
import { ConfigPage, type ConfigHost } from "./configpage"

export interface Look {
  scheme: string
  accent?: string // "#rrggbb", in place of the scheme's own
  space: "share" | "crop"
  fall: number // 0 still, 1 drift, 2 plunge
  boxes: (typeof BOXES)[number]
}

export interface Config {
  you: string
  endpoint: string // the main model's server: an OpenAI-compatible /v1 URL, or Anthropic's
  model: string // the model asked for; a server on this machine answers with the one it has
  provider: string // its name in the config's providers (local, anthropic, openrouter...)
  kind: "openai" | "anthropic" | "chatgpt"
  key?: string // a reference to its key (secret:NAME, env:VAR), never the key itself
  newKey?: string // a key typed in setup: written to secrets.json with the config, then dropped
  root: string // the one folder the agent may read
  budget: number
  maxTurns: number
  prefer?: string // who gets the work Icarus hands out (agents.py); none: as the config has it
  hands: string[] // read, and write and run if given: those ask before each change (gate.py)
  look: Look
}

export interface Mind {
  name: string
  where: string
  endpoint: string
}

export interface Machine {
  minds: Mind[]
  dirs: { path: string; shown: string; kind: string }[]
  found: [string, string, 0 | 1 | 2][] // label, what, 1 ready / 0 missing / 2 works but limited
  configPath: string
  keys?: Record<string, boolean> // which providers' key variables are set (never their values)
}

/** an agent Icarus can hand work to (daex agent list) */
export interface Worker {
  name: string
  title: string
  ready: boolean // can be started; whether it is signed in shows when it is
  missing: string // why not, and what to do
  builtin: boolean // DAEX itself, on your own model
  add: boolean // DAEX can install what it needs
  size: string // what that takes on disk
  prefer: boolean
}

export interface SetupHost {
  agents?: {
    list(): Promise<Worker[]>
    /** start it and see that it is signed in; with `add`, install its adapter first */
    check(name: string, add: boolean): Promise<{ ok: boolean; text: string }>
  }
  machine(): Machine | null
  check(i: number, cfg: Config): Promise<{ ok: boolean; text?: string; detail?: string }>
  /** the absolute folder a typed path names, or null if it is not one */
  folder(path: string): string | null
  /** a path as the user would write it, with ~ */
  tilde(path: string): string
  /** whether a key reference (secret:NAME, env:VAR) has a key behind it; the key is not read out */
  hasKey?(ref: string): boolean
  /** sign in to a provider that uses accounts (chatgpt): signed in already, or in the browser */
  signIn?(provider: string): Promise<{ ok: boolean; email?: string; models?: string[]; problem?: string }>
  /** cancel an in-flight browser sign-in so its local callback port is freed immediately */
  cancelSignIn?(): void
  /** list models an API-key provider accepts, for the model step right after a key is given */
  listModels?(endpoint: string, kind: "openai" | "anthropic", keyOrRef: string): Promise<string[]>
  /** the whole config, setting by setting (settings › config) */
  config?: ConfigHost
  /** the config file changed under the pages: their view of it, read again */
  reload?(): Config | null
  done(cfg: Config): void
  close(): void
}

export const LIMITS: [string, string, number, number][] = [
  ["Fit the model", "context sized from the model, 15 steps a question", 0, 15], // 0: the agent sizes it
  ["Short questions", "8k of context, 10 steps a question", 8_000, 10],
  ["Ordinary work", "16k of context, 15 steps a question", 16_000, 15],
  ["Long reads", "32k of context, 30 steps a question", 32_000, 30],
]
const HANDS: [string, string, string][] = [
  ["read, list and search", "inside the folder you pick", "read"],
  ["change files", "asks you before each change", "write"],
  ["run commands", "asks you before each command", "run"],
]
/** models run by someone else: what you ask, and what it reads, are sent to them */
export interface Hosted { name: string; label: string; kind: "openai" | "anthropic" | "chatgpt"; url: string; env: string; models: string[]; where: string; signIn?: boolean }
export const HOSTED: Hosted[] = [
  { name: "anthropic", label: "Claude", kind: "anthropic", url: "https://api.anthropic.com", env: "ANTHROPIC_API_KEY", where: "Anthropic",
    models: ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5", "claude-fable-5-2"] },
  { name: "chatgpt", label: "ChatGPT plan", kind: "chatgpt", url: "https://api.openai.com/v1", env: "", where: "OpenAI", models: [], signIn: true },
  { name: "openai", label: "OpenAI", kind: "openai", url: "https://api.openai.com/v1", env: "OPENAI_API_KEY", where: "OpenAI", models: [] },
  { name: "openrouter", label: "OpenRouter", kind: "openai", url: "https://openrouter.ai/api/v1", env: "OPENROUTER_API_KEY", where: "OpenRouter and the model's maker", models: [] },
  { name: "gemini", label: "Gemini", kind: "openai", url: "https://generativelanguage.googleapis.com/v1beta/openai", env: "GEMINI_API_KEY", where: "Google",
    models: ["gemini-2.5-pro", "gemini-2.5-flash"] },
]
const hosted = (name: string) => HOSTED.find((p) => p.name === name)
const MOTION = ["still", "drift", "plunge"]
const LOOK: [string, string[], (c: Config) => string, (c: Config, v: string) => void][] = [
  ["scheme", SCHEME_NAMES, (c) => c.look.scheme, (c, v) => ((c.look.scheme = v), delete c.look.accent)],
  ["size", ["share", "crop"], (c) => c.look.space, (c, v) => (c.look.space = v as Look["space"])],
  ["motion", MOTION, (c) => MOTION[c.look.fall]!, (c, v) => (c.look.fall = MOTION.indexOf(v))],
  ["boxes", [...BOXES], (c) => c.look.boxes, (c, v) => (c.look.boxes = v as Look["boxes"])],
]
const LOOKNOTE: Record<string, Record<string, string>> = {
  scheme: { ash: "Gray figure, gold machine." },
  size: { share: "Beside the conversation.", crop: "Larger than the screen, behind it." },
  motion: { still: "He hangs.", drift: "Feathers rise.", plunge: "He drops now and then." },
  boxes: { focus: "One thing looked at, the rest held.", full: "Everything tracked.", core: "Body, wings and debris.", off: "No machine at all." },
}
const STEP = [
  { id: "found", ask: "This is what is already here.", note: "Nothing has been changed.", part: "contour", focus: null },
  { id: "you", ask: "What should you be called?", note: "", part: "legs", focus: ["FOOT_R", "FOOT_L"] },
  { id: "mind", ask: "What should it think with?", note: "A server on this machine, or a hosted model. You can change this any time.", part: "head", focus: ["HEAD"] },
  { id: "hands", ask: "What may it do?", note: "Space gives or takes a hand. Changing files and running commands ask you first, here or on the phone; Shift+Tab switches that.", part: "arms", focus: ["HAND_L", "HAND_R"] },
  { id: "team", ask: "Who should do the work?", note: "Icarus hands changes and commands to them and tells you what came of it. The others run under their own sign-in and plan.", part: null, focus: ["HAND_L", "HAND_R"] },
  { id: "limits", ask: "How much may it take on at once?", note: "Past this it forgets old tool output first. He brightens as it fills.", part: "torso", focus: ["main"] },
  { id: "look", ask: "How should it look?", note: "", part: "wings", focus: ["WING_SHEAR_L", "WING_SHEAR_R"] },
  { id: "check", ask: "Ready to start.", note: "Nothing has been written yet.", part: null, focus: ["main"] },
] as const
type StepId = (typeof STEP)[number]["id"]
const SHORT: Partial<Record<StepId, string>> = { you: "you", mind: "thinks with", hands: "may", team: "work goes to", limits: "limits", look: "look" }
const PARTS = ["contour", "legs", "head", "arms", "torso", "wings", "feathers"]

const LAST = STEP.length - 2 // the last page with something to choose: the menu shows 1 to it, then config

type Row = [left: string, right: string, state: "on" | "off" | "yes" | "not" | "no" | "turn"]

export class Setup {
  i = 0
  sel = 0
  at = 0
  text: string | null = null // a line being typed
  msg = ""
  run: { n: number; t: number; bad: string; detail: string; pending: boolean; done: boolean; passed: string[] } | null = null
  readonly settings: boolean
  private seen = 0
  private menuSel = 1
  /** settings › config, when open */
  page: ConfigPage | null = null
  /** a hosted model being chosen: its key first, if it has none yet, then which model */
  sub: { p: Hosted; phase: "signin" | "key" | "model"; models?: string[]; loading?: boolean; problem?: string; email?: string } | null = null

  constructor(
    public cfg: Config,
    private host: SetupHost,
    private art: Art,
    settings: boolean,
    now: number,
  ) {
    this.settings = settings
    this.at = now
    this.listWorkers()
    if (settings) this.i = -1
    else {
      art.partial = { parts: Object.fromEntries(PARTS.map((k) => [k, 0])), focus: null, name: "UNKNOWN" }
      art.draw = 1
      art.fallAmt = 0
      art.hold = 9
      art.resetBoxes()
      this.enter(0, now)
    }
  }

  /** the agents, once asked for; the one being started or installed */
  private workers: Worker[] | null = null
  private trying: { name: string; add: boolean } | null = null
  private known: Record<string, string> = {} // what came of trying one

  private listWorkers() {
    this.host.agents?.list().then(
      (w) => {
        const first = !this.workers
        this.workers = w
        if (first && this.step?.id === "team") this.sel = Math.max(0, w.findIndex((q) => this.chosen(q)))
      },
      (e) => {
        this.workers = []
        this.msg = String(e?.message ?? e)
      },
    )
  }
  /** DAEX's own worker has the hands given on the page before, saved or not */
  private able = (w: Worker) => (w.builtin ? this.cfg.hands.length > 1 : w.ready)
  private chosen = (w: Worker) => (this.cfg.prefer ? w.name === this.cfg.prefer : w.prefer)
  /** start the one picked, installing what it needs first; it is chosen once it answers */
  private pickWorker(w: Worker | undefined) {
    if (!w || this.trying || !this.host.agents) return
    if (w.builtin) {
      if (this.able(w)) this.cfg.prefer = w.name
      else this.msg = "Your model was only given reading, on the page before."
      return
    }
    if (!w.ready && !w.add) return void (this.msg = `${w.title} ${w.missing}`)
    const mine = (this.trying = { name: w.name, add: !w.ready })
    this.host.agents.check(w.name, mine.add).then(
      (r) => {
        if (this.trying === mine) this.trying = null
        const said = r.text.replace(`${w.title}: `, "")
        if (r.ok) {
          this.cfg.prefer = w.name
          this.known[w.name] = said
          if (this.settings && this.i < 0) this.host.done(this.cfg) // the page was left meanwhile
        } else {
          this.known[w.name] = "not ready"
          this.msg = said
        }
        if (mine.add) this.listWorkers()
      },
      (e) => {
        if (this.trying === mine) this.trying = null
        this.msg = String(e?.message ?? e)
      },
    )
  }

  private get step() {
    return STEP[this.i]
  }
  /** the model picked is an OpenAI-compatible server: the config's "local" provider, unless it
   *  already had a name of its own for one */
  private openai() {
    if (this.cfg.kind !== "openai" || !this.cfg.provider || hosted(this.cfg.provider)) this.cfg.provider = "local"
    this.cfg.kind = "openai"
    this.cfg.key = undefined
    this.cfg.newKey = undefined
  }

  /** rows of the mind step: [shown, where, address or hosted:NAME, or "" for another address] */
  private minds() {
    const m = this.host.machine(), c = this.cfg
    if (this.sub?.phase === "model") {
      const p = this.sub.p, models = this.sub.models ?? p.models
      return [...models.map((q) => [q, q === models[0] && !this.sub!.models ? "a good start" : "", `model:${q}`] as [string, string, string]),
        [models.length ? "another model" : "name the model", p.name === "openrouter" ? "vendor/model, as OpenRouter names it" : "as the provider names it", "model:"] as [string, string, string]]
    }
    const L = (m?.minds ?? []).map((q) => [q.name, q.where, q.endpoint] as [string, string, string])
    if (c.endpoint && !hosted(c.provider) && !L.some((q) => q[2] === c.endpoint)) L.push([c.model || "configured", c.endpoint, c.endpoint])
    for (const p of HOSTED) {
      const has = c.provider === p.name ? `${c.model}, hosted`
        : p.signIn ? "sign in, on your plan"
        : m?.keys?.[p.env] ? `hosted, $${p.env} is set` : "hosted, needs a key"
      L.push([p.label, has, `hosted:${p.name}`])
    }
    return [...L, ["another address", "any OpenAI-compatible server", ""] as [string, string, string]]
  }
  private isOn(addr: string) {
    const c = this.cfg
    if (addr.startsWith("hosted:")) return c.provider === addr.slice(7)
    if (addr.startsWith("model:")) return !!addr.slice(6) && c.model === addr.slice(6) && c.provider === this.sub?.p.name
    return !!addr && addr === c.endpoint && !hosted(c.provider)
  }
  /** a hosted provider was picked: the key it has, else ask for one; then which model */
  private pickHosted(p: Hosted) {
    const c = this.cfg, m = this.host.machine()
    if (p.signIn) {
      this.sub = { p, phase: "signin" }
      this.text = null
      this.sel = 0
      this.signIn()
      return
    }
    const known = c.provider === p.name && c.key ? c.key
      : this.host.hasKey?.(`secret:${p.name}`) ? `secret:${p.name}`
      : m?.keys?.[p.env] ? `env:${p.env}` : null
    this.sel = 0
    if (known) {
      this.sub = { p, phase: "model" }
      this.pendingKey = known
      this.text = p.models.length ? null : (c.provider === p.name ? c.model : "")
      this.fetchModels(this.sub, known)
    } else {
      this.sub = { p, phase: "key" }
      this.text = ""
    }
  }
  /** ask an API-key provider for the models this key can use, so the user can pick instead of guessing */
  private fetchModels(sub: NonNullable<Setup["sub"]>, keyOrRef: string) {
    if (!this.host.listModels || sub.p.kind === "chatgpt") return
    sub.loading = true
    this.host.listModels(sub.p.url, sub.p.kind, keyOrRef).then(
      (listed) => {
        if (this.sub !== sub) return
        sub.loading = false
        if (!listed.length) return
        const defaults = sub.p.models.filter((m) => listed.includes(m))
        const rest = listed.filter((m) => !defaults.includes(m))
        sub.models = [...defaults, ...rest].slice(0, 12)
        if (this.text === "") this.text = null
        const at = sub.models.indexOf(this.cfg.model)
        if (at >= 0) this.sel = at
      },
      () => {
        if (this.sub === sub) sub.loading = false
      },
    )
  }
  /** signed in already, or the browser signs in; then the plan's own models are offered */
  private signIn() {
    const sub = this.sub
    if (!sub) return
    sub.problem = ""
    if (!this.host.signIn) {
      sub.problem = `sign in from a shell: daex login ${sub.p.name}`
      return
    }
    this.host.signIn(sub.p.name).then(
      (res) => {
        if (this.sub !== sub) return
        if (!res.ok) {
          sub.problem = res.problem || "the sign-in did not finish"
          return
        }
        sub.phase = "model"
        sub.models = res.models ?? []
        sub.email = res.email
        const at = sub.models.indexOf(this.cfg.model)
        this.sel = Math.max(0, at)
        this.text = sub.models.length ? null : this.cfg.provider === sub.p.name ? this.cfg.model : ""
      },
      (e) => {
        if (this.sub === sub) sub.problem = String(e?.message ?? e)
      },
    )
  }
  private pendingKey: string | null = null
  private typedKey: string | null = null
  private useHosted(model: string) {
    const p = this.sub!.p, c = this.cfg
    c.provider = p.name
    c.kind = p.kind
    c.endpoint = p.url
    c.model = model
    c.key = p.signIn ? undefined : this.typedKey ? `secret:${p.name}` : this.pendingKey ?? `secret:${p.name}`
    c.newKey = p.signIn ? undefined : this.typedKey ?? undefined
    this.sub = null
    this.text = null
    this.typedKey = this.pendingKey = null
  }
  private dirs() {
    const m = this.host.machine(), L = (m?.dirs ?? []).map((d) => [d.shown, d.kind, d.path] as [string, string, string])
    if (this.cfg.root && !L.some((d) => d[2] === this.cfg.root)) L.unshift([this.host.tilde(this.cfg.root), "picked", this.cfg.root])
    return [...L, ["another folder", "type its path", ""] as [string, string, string]]
  }

  private enter(i: number, now: number) {
    this.i = i
    this.at = now
    this.text = null
    this.run = null
    this.msg = ""
    this.sub = null
    const id = STEP[i]?.id
    this.sel =
      id === "limits" ? Math.max(0, LIMITS.findIndex((l) => l[2] === this.cfg.budget))
      : id === "mind" ? Math.max(0, this.minds().findIndex((m) => this.isOn(m[2])))
      : 0
    if (id === "team" && this.workers) this.sel = Math.max(0, this.workers.findIndex((w) => this.chosen(w)))
    if (id === "you") this.text = this.cfg.you
    if (!this.settings) this.seen = Math.max(this.seen, i)
    this.art.resetBoxes()
  }

  private short(id: StepId): string {
    const c = this.cfg
    if (id === "you") return c.you
    if (id === "mind") return !c.endpoint ? "not set" : hosted(c.provider) ? `${c.model}, hosted by ${hosted(c.provider)!.where}` : `${c.model}, ${c.endpoint.replace(/^https?:\/\//, "")}`
    if (id === "hands") return c.hands.length > 1 ? ["reads", c.hands.includes("write") && "changes files", c.hands.includes("run") && "runs commands"].filter(Boolean).join(", ") : "read only"
    if (id === "team") return this.workers?.find(this.chosen)?.title ?? c.prefer ?? "your own model"
    if (id === "limits") return (LIMITS.find((l) => l[2] === c.budget) ?? LIMITS[0]!)[0].toLowerCase()
    if (id === "look") return `${c.look.scheme}, ${c.look.space}`
    return ""
  }

  private rows(): Row[] {
    const id = this.step?.id, c = this.cfg
    if (id === "mind") {
      if (this.sub?.phase === "key" || this.sub?.phase === "signin") return []
      return this.minds().map((m) => [m[0], m[1], this.isOn(m[2]) ? "on" : "off"])
    }
    if (id === "hands") return HANDS.map((q) => [q[0], q[1], q[2] === "read" ? "yes" : c.hands.includes(q[2]) ? "on" : "off"])
    if (id === "team")
      return (this.workers ?? []).map((w) => [
        w.builtin ? `${w.title}, your own model` : w.title,
        this.trying?.name === w.name ? (this.trying.add ? `installing, ${w.size}…` : "starting it…")
          : this.known[w.name] ?? (w.builtin ? (this.able(w) ? "nothing to install" : "only given reading")
          : w.ready ? "" : w.add ? `Space installs it, ${w.size}` : "not installed"),
        this.able(w) && this.chosen(w) ? "on" : "off"])
    if (id === "limits") return LIMITS.map((l) => [l[0], l[1], l[2] === c.budget ? "on" : "off"])
    if (id === "look") return LOOK.map((l) => [l[0], l[2](c), "turn"])
    return []
  }

  private checks(): string[] {
    const m = this.host.machine()
    // the config is written before the agent is tried: the Portal starts it from the config
    return ["the model answers", `wrote ${m?.configPath ?? "the config"}`, "the agent starts"]
  }

  /** strokes arrive at the pace of a hand, never all at once */
  step_(dt: number, t: number) {
    if (!this.settings && this.art.partial) {
      const P = this.art.partial.parts
      for (const k of PARTS) {
        const at = STEP.findIndex((q) => q.part === k)
        const on = k === "contour" ? t - this.at > 0.4 || this.i > 0 : k === "feathers" ? this.i >= LAST : this.i > at
        P[k] = clamp(P[k]! + (on ? dt / (k === "contour" ? 2.2 : 1.6) : -dt / 0.5))
      }
      this.art.partial.focus = this.step ? [...(this.step.focus ?? ["main"])] : null
      this.art.partial.name = this.run ? "BIRD?" : this.i < LAST ? "UNKNOWN" : "BIRD"
    }
    const r = this.run
    if (r && !r.bad && !r.done && !r.pending) {
      r.t += dt
      if (r.t > 0.55) {
        if (r.n >= this.checks().length) {
          r.done = true
          this.host.done(this.cfg)
          return
        }
        r.pending = true
        const n = r.n
        this.host.check(n, this.cfg).then(
          (res) => {
            if (this.run !== r) return
            r.pending = false
            r.t = 0
            if (res.ok) {
              r.passed[n] = res.text ?? this.checks()[n]!
              r.n++
            } else {
              r.bad = res.text ?? "That did not work."
              r.detail = res.detail ?? ""
            }
          },
          (e) => {
            if (this.run !== r) return
            r.pending = false
            r.bad = "That did not work."
            r.detail = String(e?.message ?? e)
          },
        )
      }
    }
  }

  get live() {
    return !!this.run || !this.settings || !!this.page?.busy || !!this.trying || this.sub?.phase === "signin" || !!this.sub?.loading
  }

  /** the menu's last row: every setting, by name */
  private openConfig() {
    if (!this.host.config) return
    this.page = new ConfigPage(this.host.config, () => {
      const fresh = this.host.reload?.()
      if (fresh) this.cfg = structuredClone(fresh) // the other pages save from this: keep it current
    }, () => (this.page = null))
  }

  draw(G: Grid, R: Layout, t: number, hits: Hit[]) {
    const { w, h } = G, s = this.step, x = R.chat!.x, cw = R.chat!.w, c = hex("#ffcf6e"), age = t - this.at, SETT = this.settings
    G.str(4, 1, SETT ? "ICARUS" : "SETUP", SETT ? c : DIM)
    if (SETT) G.str(13, 1, this.page ? "› settings › config" : "› settings", DIM)
    if (SETT && this.page) {
      this.page.draw(G, x, cw, h, t, c, hits)
      return
    }
    if (SETT && this.i < 0) {
      let r = Math.max(4, h - 8 - (STEP.length - 2 + (this.host.config ? 1 : 0)) * 2)
      STEP.slice(1, LAST + 1).forEach((q, i) => {
        const on = this.menuSel === i + 1
        if (on) G.chr(x - 2, r, "▎", c)
        G.str(x, r, SHORT[q.id] ?? "", on ? WHITE : DIM)
        G.str(x + 14, r, this.short(q.id).slice(0, cw - 16), on ? WHITE : SOFT)
        hits.push([x, r, cw, () => this.enter(i + 1, t)])
        r += 2
      })
      if (this.host.config) {
        const on = this.menuSel === LAST + 1
        if (on) G.chr(x - 2, r, "▎", c)
        G.str(x, r, "config", on ? WHITE : DIM)
        G.str(x + 14, r, "every setting, by name: providers, roles, the Portal".slice(0, cw - 16), on ? WHITE : SOFT)
        hits.push([x, r, cw, () => this.openConfig()])
      }
      G.str(x, h - 3, "↑↓ move   Enter open   Esc done", DIM)
      return
    }
    if (!s) return
    const m = this.host.machine(), opts = this.rows()
    const kids =
      s.id === "found" ? (m?.found.length ?? 1)
      : s.id === "check" ? (this.run ? this.checks().length + 4 : 6 + (hosted(this.cfg.provider) ? 1 : 0) + (this.cfg.newKey ? 1 : 0))
      : s.id === "you" ? 1
      : Math.max(1, opts.length) + (s.id === "look" || s.id === "limits" ? 2 : 0) + (this.text !== null ? 2 : 0) + (s.id === "mind" && this.sub?.phase === "signin" ? 2 : 0)
    const top = h - 8 - kids
    // what has been answered stays above, one line each, and can be gone back to
    if (!SETT && this.i) {
      const P = STEP.slice(1, this.i), r0 = Math.max(3, top - 4 - P.length)
      P.forEach((q, i) => {
        const r = r0 + i
        if (r < top - 3) {
          G.str(x, r, SHORT[q.id] ?? "", META)
          G.str(x + 14, r, this.short(q.id).slice(0, cw - 16), DIM)
          hits.push([x, r, cw, () => this.enter(i + 1, t)])
        }
      })
    }
    const sub = s.id === "mind" ? this.sub : null
    const ask = s.id === "check" && this.run ? (this.run.done ? "" : this.run.bad ? this.run.bad : "Starting.")
      : sub ? (sub.phase === "signin" ? "Sign in with ChatGPT." : sub.phase === "key" ? `Your ${sub.p.label} API key?` : `Which ${sub.p.label} model?`)
      : s.ask
    G.str(x, top - 2, ask.slice(0, Math.floor(age * 60)).slice(0, cw), WHITE)
    let r = top
    if (s.id === "found") {
      if (!m) G.str(x, r, "Looking" + ".".repeat(((t * 3) | 0) % 4), DIM)
      else
        m.found.forEach((f, i) => {
          if (age > 0.35 + i * 0.22) {
            G.str(x, r, f[2] ? "·" : " ", f[2] === 2 ? hex("#c9a06a") : c)
            G.str(x + 2, r, f[0], DIM)
            G.str(x + 14, r, f[1].slice(0, cw - 14), f[2] ? BODY : DIM)
          }
          r++
        })
    } else if (s.id === "you") this.drawText(G, x, r, t, c)
    else if (s.id === "check") {
      const run = this.run
      if (!run) {
        const rows: [string, string][] = [
          ["writes", m?.configPath ?? "one config file"],
          ["reads", this.cfg.root ? this.host.tilde(this.cfg.root) : "none yet (/project opens any folder)"],
          ["undo", "delete that file"],
        ]
        const p = hosted(this.cfg.provider)
        if (p) rows.splice(2, 0, ["sends", `to ${p.where}: questions, and what it reads`])
        if (this.cfg.newKey) rows.splice(1, 0, ["keeps", `the ${p?.label ?? ""} key in secrets.json, only you can read it`])
        for (const q of rows) {
          G.str(x, r, q[0], DIM)
          G.str(x + 14, r, q[1].slice(0, cw - 14), BODY)
          r++
        }
        r++
        G.str(x, r, " Enter ", 0x000000, c)
        G.str(x + 8, r, "write it and start", WHITE)
        hits.push([x, r, 26, () => this.press({ key: "Enter" }, t)])
      } else {
        const L = this.checks()
        L.forEach((q, i) => {
          if (i < run.n) {
            G.str(x, r, "·", c)
            G.str(x + 2, r, (run.passed[i] ?? q).slice(0, cw - 2), SOFT)
          } else if (i === run.n && run.bad) {
            G.str(x, r, "×", hex("#ff6a5a"))
            G.str(x + 2, r, q, WHITE)
          } else if (i === run.n && run.pending) G.str(x + 2, r, q + ".".repeat(((t * 3) | 0) % 4), DIM)
          r++
        })
        if (run.bad) {
          if (run.detail) {
            for (const line of wrap(run.detail, Math.max(20, cw - 2)).slice(0, 3)) {
              G.str(x + 2, r, line, DIM)
              r++
            }
          }
          r += 1
          let X = x
          const acts: [string, string][] = [
            ...(run.n === 0 ? ([["m", "choose another"]] as [string, string][]) : []),
            ["r", "try again"],
            ["l", "finish later"],
          ]
          for (const [k, v] of acts) {
            G.str(X, r, k, c)
            G.str(X + 2, r, v, DIM)
            hits.push([X, r, v.length + 2, () => this.press({ key: k }, t)])
            X += v.length + 5
          }
        }
      }
    } else {
      if (!opts.length && !sub) G.str(x, r, s.id === "team" && !this.workers && this.host.agents ? "Looking" + ".".repeat(((t * 3) | 0) % 4) : "Nothing found.", DIM)
      if (sub?.phase === "signin") {
        if (sub.problem) {
          const lines = wrap(sub.problem, Math.max(20, cw - 2)).slice(0, 3)
          G.str(x, r, "×", hex("#ff6a5a"))
          lines.forEach((line, idx) => G.str(x + 2, r + idx, line, WHITE))
          const br = r + lines.length + 1
          G.str(x, br, "r", c)
          G.str(x + 2, br, "try again", DIM)
          hits.push([x, br, 11, () => this.press({ key: "r" }, t)])
        } else {
          G.str(x, r, ("Finish in the browser that opened" + ".".repeat(((t * 3) | 0) % 4)).slice(0, cw), BODY)
          G.str(x, r + 1, "No browser here? In a shell: daex login chatgpt, then pick it again.".slice(0, cw), DIM)
        }
      }
      if (sub?.phase === "model" && sub.loading) {
        G.str(x, r, ("Asking " + sub.p.label + " for its models" + ".".repeat(((t * 3) | 0) % 4)).slice(0, cw), DIM)
        r++
      }
      const lw = Math.max(22, ...opts.map((q) => q[0].length + 5))
      opts.forEach(([a, b, st], i) => {
        const on = this.sel === i && this.text === null, mk = { on: "●", off: "○", yes: "■", not: "□", no: " ", turn: "" }[st]
        if (on) G.chr(x - 2, r, "▎", c)
        if (mk) G.str(x, r, mk, st === "on" || st === "yes" ? c : DIM)
        const X = x + (mk ? 2 : 0)
        if (st === "turn") {
          G.str(X, r, a, on ? WHITE : DIM)
          G.str(x + 14, r, on ? `‹ ${b} ›` : `  ${b}`, on ? c : SOFT)
        } else {
          G.str(X, r, a.slice(0, lw - 3), st === "no" ? DIM : on ? WHITE : BODY)
          if (b) G.str(x + lw, r, b.slice(0, Math.max(0, cw - lw)), DIM)
        }
        hits.push([x, r, cw, () => {
          this.sel = i
          this.press({ key: st === "turn" ? "ArrowRight" : " " }, t)
        }])
        r++
      })
      if (s.id === "limits") G.str(x + 2, ++r, (LIMITS[this.sel]?.[1] ?? "").slice(0, cw - 2), DIM)
      if (s.id === "look") {
        const [k, , g] = LOOK[this.sel]!
        G.str(x, ++r, (LOOKNOTE[k]?.[g(this.cfg)] ?? "").slice(0, cw), DIM)
      }
      if (this.text !== null)
        this.drawText(G, x, (r += 2) - (opts.length ? 1 : 2), t, c,
          sub?.phase === "key" ? "paste it here" : sub ? "model name" : s.id === "mind" ? "http://" : "~/", sub?.phase === "key")
    }
    const note = sub?.p.signIn ? `Usage counts against your ChatGPT plan. What you ask, and what it reads, are sent to OpenAI.`
      : sub?.phase === "key" ? `Kept in secrets.json, which only you can read; never in config.json. Or set $${sub.p.env}.`
      : sub ? `Hosted: what you ask, and what it reads, are sent to ${sub.p.where}.`
      : s.id === "mind" && hosted(this.cfg.provider)?.signIn ? "Hosted: on your ChatGPT plan; what you ask, and what it reads, are sent to OpenAI."
      : s.id === "mind" && hosted(this.cfg.provider) ? `Hosted: what you ask, and what it reads, are sent to ${hosted(this.cfg.provider)!.where}.`
      : shown(s.note)
    if (this.msg) {
      const L = wrap(this.msg, cw).slice(0, 3) // what to do about it is often at the end
      L.forEach((line, i) => G.str(x, h - 4 - L.length + i, line, c))
    }
    else if (note && !this.run && age > 0.5) {
      const L = wrap(note, cw).slice(0, 2) // two lines at most, ending where one would
      L.forEach((line, i) => G.str(x, h - 4 - L.length + i, line, HINT))
    }
    const pickable = s.id === "team" || s.id === "mind"
    if (!this.run)
      G.str(
        x, h - 3,
        (this.text !== null ? "type   " : s.id === "look" ? "↑↓ ←→ change   " : pickable && opts.length ? "↑↓ Space picks   " : opts.length ? "↑↓ choose   " : "") +
          (SETT ? "Enter keeps   Esc back" : s.id === "check" ? "Esc back" : this.i ? "Enter next   Esc back" : "Enter next"),
        DIM,
      )
    if (!SETT) {
      const dots = STEP.map((_, i) => (i < this.i ? "•" : i === this.i ? "●" : "·")).join(" ")
      G.str(x + cw - dots.length, h - 3, dots, HINT)
    }
  }

  private drawText(G: Grid, x: number, r: number, t: number, c: number, hint = "", secret = false) {
    const typed = this.text ?? ""
    // a key is never drawn: its length, and its last four, say it arrived
    const v = secret && typed ? "•".repeat(Math.min(24, Math.max(0, typed.length - 4))) + typed.slice(-4) : typed
    G.str(x, r, "› ", c)
    G.str(x + 2, r, v || hint, v ? WHITE : DIM)
    if (t % 1.1 < 0.65) G.chr(x + 2 + v.length, r, "▏", WHITE)
  }

  /** returns true when the key was used */
  /** text from the clipboard, where something is being typed */
  paste(s: string) {
    if (this.settings && this.page) return this.page.paste(s)
    if (!s || this.run) return
    if (this.text === null) return void (this.msg = "Nothing is being typed here: Enter opens what can be.")
    this.msg = ""
    const address = /^https?:\/\//
    this.text = (address.test(s) && address.test(this.text) ? s : this.text + s).slice(0, 2000) // one address takes another's place
  }
  press(e: Key, t: number): boolean {
    const k = e.key, s = this.step, S = this.settings, opts = this.rows()
    this.msg = ""
    if (S && this.page) return this.page.press(e)
    if (S && this.i < 0) {
      if (k === "Escape") this.host.close()
      else if (k === "ArrowDown") this.menuSel = Math.min(this.host.config ? LAST + 1 : LAST, this.menuSel + 1)
      else if (k === "ArrowUp") this.menuSel = Math.max(1, this.menuSel - 1)
      else if (k === "Enter") this.menuSel > LAST ? this.openConfig() : this.enter(this.menuSel, t)
      return true
    }
    if (!s) return true
    const back = () => {
      if (S) {
        this.menuSel = this.i
        this.i = -1
        this.text = null
      } else if (this.i) this.enter(this.i - 1, t)
    }
    const next = () => {
      if (S) {
        this.host.done(this.cfg) // settings keep as soon as you leave a page
        back()
      } else if (this.i < STEP.length - 1) this.enter(this.i + 1, t)
    }
    const run = this.run
    if (run) {
      if (run.bad) {
        if (k === "m" && run.n === 0) this.enter(STEP.findIndex((q) => q.id === "mind"), t)
        else if (k === "r") Object.assign(run, { bad: "", detail: "", t: 0.3 })
        else if (k === "l") {
          // keep what was chosen; still run the remaining checks (including saving the config)
          run.passed[run.n] = this.checks()[run.n]! + ", not yet"
          run.n++
          Object.assign(run, { bad: "", detail: "", t: 0.3 })
        } else if (k === "Escape") this.run = null
      }
      return true
    }
    if (k === "Escape") {
      if (s.id === "mind" && this.sub) {
        if (this.sub.phase === "signin") this.host.cancelSignIn?.()
        this.sub = null
        this.text = null
        this.typedKey = this.pendingKey = null
        this.sel = Math.max(0, this.minds().findIndex((m) => this.isOn(m[2])))
      } else if (this.text !== null && s.id !== "you") this.text = null
      else back()
      return true
    }
    if (s.id === "mind" && this.sub?.phase === "signin") {
      if (k === "r" && this.sub.problem) this.signIn()
      return true // the browser is where this happens
    }
    if (this.text !== null) {
      if (k === "Enter") {
        const v = this.text.trim()
        if (s.id === "you") {
          if (!v) {
            this.msg = "Anything will do."
            return true
          }
          this.cfg.you = v.slice(0, 32)
          next()
        } else if (s.id === "mind" && this.sub?.phase === "key") {
          if (v.length < 8 || /\s/.test(v)) {
            this.msg = "That does not look like a key: paste it whole."
            return true
          }
          this.typedKey = v
          this.sub.phase = "model"
          this.sel = 0
          this.text = this.sub.p.models.length ? null : ""
          this.fetchModels(this.sub, v)
        } else if (s.id === "mind" && this.sub) {
          if (!v) {
            this.msg = "Name a model."
            return true
          }
          this.useHosted(v.slice(0, 120))
          next()
        } else if (s.id === "mind") {
          if (!/^https?:\/\/\S+/.test(v)) {
            this.msg = "It should start with http:// or https://"
            return true
          }
          this.cfg.endpoint = v.replace(/\/+$/, "").replace(/(?<!\/v1)$/, "/v1")
          this.cfg.model = new URL(v).host
          this.openai()
          this.text = null
          next()
        }
      } else if (e.ctrlKey && k === "u") this.text = ""
      else if (k === "Backspace") this.text = this.text.slice(0, -1)
      else if (k.length === 1 && !e.ctrlKey) this.text = (this.text + k).slice(0, 2000)
      return true
    }
    if (k === "ArrowDown") this.sel = Math.min(opts.length - 1, this.sel + 1)
    else if (k === "ArrowUp") this.sel = Math.max(0, this.sel - 1)
    else if (s.id === "look" && (k === "ArrowLeft" || k === "ArrowRight" || k === " ")) {
      const [, L, g, f] = LOOK[this.sel]!, i = L.indexOf(g(this.cfg))
      f(this.cfg, L[(i + (k === "ArrowLeft" ? L.length - 1 : 1)) % L.length]!)
      this.art.resetBoxes()
    } else if (k === " " || k === "Enter") {
      if (s.id === "mind") {
        const o = this.minds()[this.sel]!
        if (o[2].startsWith("model:")) {
          if (!o[2].slice(6)) this.text = this.cfg.provider === this.sub?.p.name ? this.cfg.model : ""
          else {
            this.useHosted(o[2].slice(6))
            if (k === "Enter") next()
          }
          return true
        }
        if (o[2].startsWith("hosted:")) {
          this.pickHosted(hosted(o[2].slice(7))!)
          return true
        }
        if (!o[2]) {
          this.text = hosted(this.cfg.provider) ? "" : this.cfg.endpoint
          return true
        }
        this.cfg.endpoint = o[2]
        this.cfg.model = o[0]
        this.openai()
        if (k === "Enter") next()
      } else if (s.id === "team") {
        const w = this.workers?.[this.sel]
        if (k === " ") this.pickWorker(w)
        else next()
      } else if (s.id === "limits") {
        const l = LIMITS[this.sel]!
        this.cfg.budget = l[2]
        this.cfg.maxTurns = l[3]
        if (k === "Enter") next()
      } else if (k === " " && s.id === "hands") {
        const hand = HANDS[this.sel]?.[2]
        if (hand === "read") this.msg = "Reading is how it works at all: it stays."
        else if (hand) this.cfg.hands = this.cfg.hands.includes(hand) ? this.cfg.hands.filter((h) => h !== hand) : [...this.cfg.hands, hand]
      } else if (k === "Enter") {
        if (s.id === "check") {
          if (!this.cfg.endpoint) this.msg = "Pick what it thinks with first."
          else this.run = { n: 0, t: 0, bad: "", detail: "", pending: false, done: false, passed: [] }
        } else next()
      }
    }
    return true
  }
}
