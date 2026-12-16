// The DAEX interface, with no idea what it is drawn on or who answers. It takes a size, a clock,
// keys, points and agent events, and fills a grid of cells (glyph, foreground, background).
import { Art, SCHEMES, type Layout } from "./art"
import { Chat, DIM, FAINT, HINT, WHITE, type Entry, type Hit } from "./chat"
import type { MapImage } from "./figure"
import { Grid, type Cells } from "./grid"
import { LineEditor, type Key } from "./input"
import { Setup, type Config, type Machine, type SetupHost } from "./setup"
import { clamp, hex, ign, numw, ss, wrap } from "./util"

export type { Config, Machine, Key, Entry }

/** what the agent connector reports, as the bridge sends it */
export type AgentEvent =
  | { type: "ready"; restored: number }
  | { type: "infer" }
  | { type: "step"; name: string; args: string; phrase: string; output: string; chars: number }
  | { type: "context"; tokens: number; budget: number; high: number; trims: number }
  | { type: "reply"; text: string; done: boolean; reason: string; turns: number }
  | { type: "error"; message: string }
  | { type: "stopped" }
  | { type: "reset" }
  | { type: "down"; message: string } // the agent process is gone, or never started

export interface Env {
  map: MapImage
  size(): [number, number]
  aspect(): number
  now(): number
  reduced: boolean
  /** the login name, offered as what to call you */
  user: string
  /** colour bits kept: 0xfc locally, fewer over a slow link */
  quant: number
  ask(text: string): void
  stop(): void
  forget(): void
  quit(): void
  /** settings were kept: write them and apply */
  save(cfg: Config): void
  setup: Pick<SetupHost, "machine" | "check" | "folder" | "tilde"> & { detect(): void }
  link: string // "", or "over ssh" and the like, said in the status line
}

export interface Remembered {
  at: number
  draft: string
  history: string[]
  scroll: number
  started: boolean
  raw: boolean
  mono: boolean
}

const AWAY_MINUTES = 15
const MONO = hex("#b9b5ad")

export function createApp(env: Env, cfg: Config | null, log: Entry[] = []) {
  const G = new Grid(), art = new Art(env.map), chat = new Chat(), editor = new LineEditor()
  chat.log = log
  let setup: Setup | null = null
  let started = false, mono = false, first = false
  let busy = false, voiceUntil = -1, flash: [string, number] = ["", -99]
  let agent: { state: "starting" | "ready" | "down"; error: string; tokens: number; budget: number; high: number } = {
    state: "starting", error: "", tokens: 0, budget: cfg?.budget ?? 16_000, high: 0.8,
  }
  let hits: Hit[] = [], last = env.now(), RS: { x: number; w: number; k: number } | null = null
  const look = () => (setup ? setup.cfg.look : cfg?.look) ?? { scheme: "ash", space: "share" as const, fall: 2, boxes: "focus" as const }
  const say = (s: string) => (flash = [s, art.t])
  const folder = () => (cfg?.root ? cfg.root.split("/").filter(Boolean).at(-1) ?? cfg.root : "")

  // ---------- layout: where the conversation is and what is left for him ----------
  function layout(): Layout {
    const { w } = G
    if (!setup && (art.draw < 1 || art.fallAmt < 1 || art.hold < 0.9)) return { sp: "rest", chat: null, x: 0, w, behind: false, k: 1 }
    const sp = !setup && !started ? "rest" : look().space
    if (sp === "rest") return { sp, chat: null, x: 0, w, behind: false, k: 1 }
    if (w < 110) return { sp, chat: { x: 3, w: w - 6 }, x: 0, w, behind: true, k: 1.15 }
    if (sp === "share") {
      const c = clamp(Math.round(w * 0.42), 50, 84)
      return { sp, chat: { x: 4, w: c - 6 }, x: c, w: w - c, behind: false, k: 1 }
    }
    return { sp, chat: { x: 4, w: Math.min(84, Math.round(w * 0.5)) }, x: Math.round(w * 0.26), w: Math.round(w * 0.74), behind: true, k: 1.6 }
  }

  // ---------- what he says without a model: written by code from events, so it cannot invent anything ----------
  function greeting(): string {
    if (agent.state === "down" && agent.error) return agent.error
    if (first && cfg) return `I have you, ${cfg.you}. I can read ${folder()}, and nothing else.`
    const asked = chat.log.filter((m) => m.k === "say" && m.who === "you").length
    if (asked && !started) return `${numw(asked)} question${asked > 1 ? "s" : ""} so far. Enter on an empty line shows them.`
    return ""
  }
  function status(): string {
    if (!cfg) return ""
    const pct = agent.tokens ? `context ${Math.round((agent.tokens / agent.budget) * 100)}%` : ""
    return [env.setup.tilde(cfg.root), cfg.model, pct, env.link].filter(Boolean).join(" · ")
  }

  function drawHome() {
    const { w, h } = G, x = Math.max(4, (w >> 1) - 30), g = greeting(), accent = accentNow()
    if (g) wrap(g, 60).forEach((q, i, A) => G.str(x + 2, h - 4 - A.length - 1 + i, q, agent.state === "down" ? hex("#c9a06a") : WHITE))
    editor.draw(G, x, h - 4, 62, true, art.t, { mark: accent, text: WHITE, hint: HINT, dim: DIM }, g ? "" : cfg ? `ask about ${folder()}` : "")
    G.str(x + 2, h - 2, status().slice(0, 58), FAINT)
  }

  const accentNow = () => (mono ? MONO : SCHEMES[look().scheme]?.ui ?? SCHEMES.ash!.ui)

  function drawText(R: Layout) {
    const { h } = G, accent = accentNow()
    G.str(4, 1, "ICARUS", accent)
    if (art.t - flash[1] < 3.5) G.str(R.chat ? R.chat.x + 2 : Math.max(4, (G.w >> 1) - 28), h - 5, flash[0].slice(0, G.w - 8), DIM)
    if (!R.chat) return drawHome()
    chat.draw(G, R, {
      accent, t: art.t, busy, hits, editor, inputOn: true,
      hint: busy ? "Esc stops it" : chat.log.length ? "" : `ask about ${folder()}`,
      status: status(),
    })
  }

  function frame(T: number): Cells {
    const dt = Math.min(0.12, (T - last) / 1000)
    last = T
    const L = look()
    art.fall = L.fall
    art.cvMode = L.boxes
    art.want.infer = busy
    art.want.voice = art.t < voiceUntil
    art.update(dt)
    chat.drawer += ((chat.trace ? 1 : 0) - chat.drawer) * (1 - Math.exp(-dt * 7))
    G.begin(dt)
    const R0 = layout(), e = RS ? 1 - Math.exp(-dt * 5) : 1
    RS = RS ? { x: RS.x + (R0.x - RS.x) * e, w: RS.w + (R0.w - RS.w) * e, k: RS.k + (R0.k - RS.k) * e } : { x: R0.x, w: R0.w, k: R0.k }
    const R: Layout = { ...R0, ...RS, x: Math.round(RS.x) }
    const { w, h } = G, accent = accentNow()
    art.drawAir(G, R)
    art.draw_(G, R, dt, accent)
    // beside the text he stands clear of it; behind it, he is muted
    if (R.chat) {
      const a = R.behind ? R.chat.x + R.chat.w + 2 : R.x
      for (let y = 0; y < h; y++)
        for (let x = 0; x < w; x++) {
          const i = y * w + x, k = R.behind ? 1 - ss(a - 10, a + 8, x) : x < a ? 2 : 0
          G.mute[i] = k
          if ((x < a - 1 && !R.behind) || (R.behind && x < a - 2)) G.tc[i] = 0
          if (k === 2) G.kill[i] = 1
        }
    }
    if (chat.drawer > 0.02)
      for (let y = 0; y < h; y++)
        for (let x = 0; x < w; x++)
          if (ign(x, y) < chat.drawer * 1.02) {
            G.kill[y * w + x] = 1
            if (chat.drawer > 0.6) G.tc[y * w + x] = 0
          }
    if (setup) setup.step_(dt, art.t)
    const bare = !setup && art.bare
    if (!R.chat && !bare) {
      const mx = Math.max(4, (w >> 1) - 30)
      for (let y = h - (greeting() ? 8 : 6); y < h; y++)
        for (let x = 0; x < w; x++) {
          const i = y * w + x
          G.tc[i] = 0
          if (x >= mx - 3 && x < mx + 64 && y !== h - 1 && y !== h - 3) G.kill[i] = 1
        }
    }
    if (!bare) {
      // text arrives through a dither, not all at once
      const show = clamp((art.hold - 0.9) / 0.7), pre = show < 1 ? G.tc.slice() : null
      hits = []
      if (setup) setup.draw(G, R, art.t, hits)
      else drawText(R)
      if (pre)
        for (let i = 0; i < w * h; i++)
          if (ign(i % w, (i / w) | 0) > show && G.tc[i] !== pre[i]) {
            G.tc[i] = 0
            G.tb[i] = -1
          }
    }
    const S = SCHEMES[look().scheme] ?? SCHEMES.ash!
    return G.compose(S.ramp, S.burn, !!R.chat, env.quant)
  }

  // ---------- setup and settings ----------
  const setupHost = (settings: boolean): SetupHost => ({
    ...env.setup,
    done: (c) => {
      if (settings) {
        cfg = structuredClone(c)
        env.save(cfg)
        return
      }
      cfg = structuredClone(c)
      setup = null
      art.firstFall()
      first = true
      started = false
    },
    close: () => {
      setup = null
      art.resetBoxes()
    },
  })
  function openSetup() {
    env.setup.detect()
    const base: Config = cfg
      ? structuredClone(cfg)
      : { you: env.user, endpoint: "", model: "", root: "", budget: 16_000, maxTurns: 15, look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" } }
    setup = new Setup(base, setupHost(false), art, false, art.t)
  }
  function openSettings() {
    if (!cfg) return openSetup()
    env.setup.detect()
    art.skip()
    setup = new Setup(structuredClone(cfg), setupHost(true), art, true, art.t)
  }

  // ---------- keys. Letters only act through Alt; otherwise they are typing ----------
  function send() {
    const s = editor.text.trim()
    if (!s) {
      if (!started && chat.log.length) started = true
      return
    }
    if (s.startsWith("/")) {
      const cmd = s.split(/\s+/)[0]!
      if (cmd === "/new") {
        editor.take()
        if (busy) env.stop()
        env.forget()
        return
      }
      if (cmd === "/settings") return editor.take(), openSettings()
      if (cmd === "/setup") return editor.take(), openSetup()
      if (cmd === "/exit" || cmd === "/quit") return env.quit()
      if (cmd === "/help") {
        editor.take()
        return say("/new forgets   /settings   /exit   Alt+T everything   Alt+L size   Esc stops or rests")
      }
      return say(`${cmd} is not a command. /help lists them.`)
    }
    if (busy) return say("Still answering. Esc stops it, and your line waits here.")
    editor.take()
    first = false
    started = true
    chat.scroll = 0
    chat.add({ k: "say", who: "you", text: s })
    busy = true
    env.ask(s)
  }

  function press(e: Key): boolean {
    const k = e.key
    if (setup) return setup.press(e, art.t)
    // any key skips the introduction, and is not typed
    if (art.introducing) {
      art.skip()
      return true
    }
    if (e.altKey && k.length === 1) {
      const c = k.toLowerCase()
      if (c === "t") chat.trace ? (chat.trace = false) : chat.openTrace()
      else if (c === "l" && cfg) {
        cfg.look.space = cfg.look.space === "share" ? "crop" : "share"
        art.resetBoxes()
      } else if (c === "c") mono = !mono
      else if (c === "v") chat.raw = !chat.raw
      else return false
      return true
    }
    if (k === "PageUp") return chat.page(chat.pageSize), true
    if (k === "PageDown") return chat.page(-chat.pageSize), true
    if (k === "Escape") {
      if (chat.trace) chat.trace = false
      else if (busy) env.stop()
      else if (editor.text) editor.set("")
      else started = false // an empty queue gives the art back
      return true
    }
    if (k === "Enter") return send(), true
    if (k === "Tab") return true
    return editor.press(e)
  }

  // ---------- the agent, as the connector reports it ----------
  function onAgent(ev: AgentEvent) {
    switch (ev.type) {
      case "ready":
        agent.state = "ready"
        agent.error = ""
        // the agent remembers nothing: do not show a conversation it cannot continue
        if (!ev.restored && chat.log.length && !busy) chat.clear()
        break
      case "infer":
        break
      case "step":
        chat.add({ k: "tool", who: "ICARUS", text: ev.phrase, raw: `${ev.name}(${ev.args})`, out: ev.output, chars: ev.chars })
        break
      case "context":
        agent.tokens = ev.tokens
        agent.budget = ev.budget
        agent.high = ev.high
        // overexposure: peaks just before the history is trimmed, clears after
        art.want.burn = ss(0.5, 1, ev.tokens / (ev.budget * ev.high))
        break
      case "reply":
        busy = false
        chat.add({ k: "say", who: "ICARUS", text: ev.text || "(nothing)", done: ev.done, reason: ev.reason })
        voiceUntil = art.t + clamp(ev.text.split(/\s+/).length * 0.12, 1.2, 6)
        break
      case "error":
        busy = false
        chat.add({ k: "sys", who: "ICARUS", text: ev.message.includes("unreachable") ? `could not reach the model: ${ev.message}` : ev.message })
        break
      case "stopped":
        busy = false
        chat.add({ k: "sys", who: "ICARUS", text: "stopped, and that question was forgotten" })
        break
      case "reset":
        chat.clear()
        agent.tokens = 0
        art.want.burn = 0
        started = false
        say("A fresh conversation.")
        break
      case "down":
        if (busy) chat.add({ k: "sys", who: "ICARUS", text: ev.message })
        busy = false
        agent.state = "down"
        agent.error = ev.message
        break
    }
  }

  // ---------- leaving and coming back. He does not stop, so nothing restarts ----------
  function remember(): Remembered {
    return { at: Date.now(), draft: editor.text, history: editor.history.slice(-100), scroll: chat.scroll, started, raw: chat.raw, mono }
  }
  function recall(m: Partial<Remembered> | null) {
    editor.history = m?.history ?? []
    mono = !!m?.mono
    chat.raw = !!m?.raw
    const away = m?.at ? (Date.now() - m.at) / 60000 : Infinity
    if (away <= AWAY_MINUTES) {
      // a short absence puts you back exactly where you were
      editor.set(m?.draft ?? "")
      chat.scroll = m?.scroll ?? 0
      started = !!m?.started && chat.log.length > 0
      art.skip()
    } else if (!env.reduced) art.begin("restart")
  }

  /** how much is moving, so the host knows how often to bother drawing */
  const pace = (): "live" | "rest" =>
    art.live || setup?.live || busy || art.t - flash[1] < 3.6 || Math.abs(chat.drawer - (chat.trace ? 1 : 0)) > 0.02 || (RS && Math.abs(RS.x - layout().x) > 0.5)
      ? "live"
      : "rest"

  const resize = () => {
    const [w, h] = env.size()
    G.resize(w, h, env.aspect())
    art.resetBoxes()
    RS = null
  }
  resize()
  if (!cfg) openSetup()

  return {
    frame,
    press,
    paste: (s: string) => {
      if (setup) {
        for (const c of s.replace(/\s+/g, " ")) setup.press({ key: c }, art.t)
        return
      }
      if (art.introducing) art.skip()
      editor.insert(s.replace(/\r\n?/g, "\n").replace(/\n+$/, "").replace(/\n/g, " "))
    },
    click: (c: number, y: number) => {
      for (const [a, b, n, act] of [...hits].reverse())
        if (y === b && c >= a && c < a + n) {
          act()
          return
        }
    },
    point: (c: number, y: number) => (art.mouse = [c, y, art.t]),
    wheel: (d: number) => (setup ? setup.press({ key: d > 0 ? "ArrowDown" : "ArrowUp" }, art.t) : chat.page(-d * 3)),
    resize,
    onAgent,
    remember,
    recall,
    pace,
    openSettings,
    get config() {
      return cfg
    },
    get log() {
      return chat.log
    },
    get busy() {
      return busy
    },
    get inSetup() {
      return !!setup
    },
    get state() {
      return { started, busy, setup: !!setup, trace: chat.trace, w: G.w, h: G.h, draw: art.draw, fallAmt: art.fallAmt, hold: art.hold, greeting: greeting() }
    },
  }
}

export type App = ReturnType<typeof createApp>
