// The DAEX interface, with no idea what it is drawn on or who answers. It takes a size, a clock,
// keys, points and agent events, and fills a grid of cells (glyph, foreground, background).
import { Art, SCHEMES, SCHEME_NAMES, type Layout } from "./art"
import { Chat, DIM, FAINT, HINT, PANEL, RAISED, SOFT, WHITE, type Entry, type Hit } from "./chat"
import type { MapImage } from "./figure"
import { Grid, type Cells } from "./grid"
import { LineEditor, type Key } from "./input"
import { keyboard, optioned, shortcut, shown } from "../keys"
import { Setup, type Config, type Machine, type SetupHost } from "./setup"
import { createMenus, matching, type MenuHost } from "./menus"
import { Picker, type Menu } from "./picker"
import { called, TeamChat, type Party, type TeamLine } from "./team"
import { clamp, hex, ign, numw, shade, ss, wrap } from "./util"
import type { AgentInfo, AskingWorker, Mode, ModelInfo, Scope, Usage, Who } from "../protocol"
import TOKENS from "../../../design/tokens.json"

export type { Config, Machine, Key, Entry }

/** a session, whether or not a window is on it: `doing` is its latest step, `waiting` the approval it needs */
export interface SessionInfo { id: string; title: string; project: string | null; active: number; busy: boolean; doing: string; waiting: string
  agent?: string; parent?: string; name?: string; root?: string; role?: string
  discord?: boolean // it is held there: --continue does not go back to it
  used?: string; budget?: string } // a chat's: what its agents used, and of which limits. Before those: another agent than Icarus, the session it was started from, what the others call it, and its project

/** the agent as the engine sees it. agent.ts translates the bridge's protocol events (protocol.ts) into these */
export type AgentEvent =
  | { type: "ready"; restored: number; budget?: number; model?: ModelInfo; project?: string | null; root?: string | null; projects?: { name: string; root: string }[]; mode?: Mode; session?: string; parent?: string; hands?: string[]; who?: Who; agents?: AgentInfo[]
      clear?: boolean // another session than the one shown
      replay?: boolean } // its past follows, up to caughtUp
  | { type: "caughtUp"; busy: boolean } // busy: it is still answering
  | { type: "gone" } // the session was deleted from another window; a new one follows
  | { type: "mode"; mode: Mode; by: string } // the permission mode was switched, by anyone
  | { type: "project"; name: string | null; root: string | null; by: string; projects?: { name: string; root: string }[] } // opened or put away, by anyone
  | { type: "worker"; session: string | null; state: "working" | "failed" | "landed" | "paused" | "budget"; text: string } // another agent took a task, or its work landed
  | { type: "channel"; root: string } // the project whose team chat follows
  | { type: "said"; line: TeamLine } // something said on it
  | { type: "device"; node: string; login: string | null; address: string } // an unknown device asks to connect
  | { type: "deviceDecided"; node: string; decision: string; by: string }
  | { type: "asked"; text: string; waits?: boolean } // a question from another device following the session; waits: asked on the team chat, and this window waits for the answer too
  | { type: "infer" }
  | { type: "step"; name: string; args: string; phrase: string; output: string; chars: number }
  | { type: "context"; tokens: number; budget: number; high: number; trims: number; usage?: Usage }
  | { type: "reply"; text: string; done: boolean; reason: string; turns: number; more?: boolean } // more: another question is still being answered
  | { type: "error"; message: string; more?: boolean }
  | { type: "stopped"; more?: boolean }
  | { type: "refused"; message: string } // something asked of the Portal outside a question, that it would not do
  | { type: "report"; from: { title: string; name: string; kind: string; text: string }[] } // agents he gave work to reported, and he is reading it
  | { type: "reset" }
  | { type: "approval"; id: string; tool: string; summary: string; detail: string; risk: string; expires: string; worker?: AskingWorker; kinds?: string } // it waits for you; worker: an agent started from here does
  | { type: "decided"; id: string; decision: string; by: string; always: boolean; granted?: { scope: Scope; label: string } } // how a request ended, wherever it was answered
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
  decide(id: string, approve: boolean, always?: boolean, scope?: Scope): void
  /** open a project in the conversation, by name, or none */
  openProject?(name: string | null): void
  /** switch the permission mode; false when there is no session to switch it in */
  setMode?(mode: Mode): boolean
  /** erase a session for good */
  deleteSession?(id: string): void
  /** go back to a session, or start another (null) with this folder open; this one is kept */
  openSession?(id: string | null, root?: string | null): void
  /** hand a task to another agent, by name */
  startWorker?(name: string, task: string): void
  /** give a feature to a lead, by name, who hands out the parts */
  startLead?(lead: string, task: string): void
  /** how much the agents of this chat may use from now on; nothing: ask how much they did */
  setBudget?(limit?: string): void
  /** follow the open project's team chat, or no longer */
  openTeam?(open: boolean): void
  /** say something there, to icarus or an agent by name */
  teamSay?(to: string, text: string): void
  /** bring the work of the agent in this session into the project's branch */
  land?(): void
  /** let a device that asked connect, or turn it away */
  decideDevice?(node: string, allow: boolean, approve?: boolean): void
  /** open a web address in the browser, or put it on the clipboard where there is none. "": neither could be done */
  openLink?(url: string): "opened" | "copied" | ""
  /** put text on the clipboard; whether it got there */
  copy?(text: string): Promise<boolean>
  /** call for attention outside the window (the terminal bell); optional */
  bell?(): void
  /** the folder a new session starts with ("": none); default: the config's */
  folder?(): string
  quit(): void
  /** settings were kept: write them and apply */
  save(cfg: Config): void
  setup: Pick<SetupHost, "machine" | "check" | "folder" | "tilde" | "hasKey" | "signIn" | "cancelSignIn" | "listModels" | "config" | "reload" | "agents"> & { detect(): void }
  /** a Mac's keys, and whether Option's symbols are known; default: neither (keys.ts) */
  keys?: { mac: boolean; symbols: boolean }
  /** what the menus of the slash commands reach outside for */
  menus?: MenuHost
  /** a folder to open once connected, when that needs asking first */
  opens?: string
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
  him?: boolean // the conversation beside him, instead of the chat
  panel?: boolean // the sessions, in the side panel
}

/** the slash commands, as the prompt suggests and completes them */
export interface Command { name: string; does: string; group: string; alias?: string[] }
export const COMMANDS: Command[] = [
  { group: "Sessions", name: "/new", does: "start another session; this one is kept" },
  { group: "Sessions", name: "/resume", does: "the sessions: go back, delete  (Alt+S)", alias: ["/sessions", "/history"] },
  { group: "Sessions", name: "/rename", does: "call this session something else", alias: ["/title"] },
  { group: "Sessions", name: "/back", does: "from an agent's session to the chat it came from  (Alt+B)" },
  { group: "Sessions", name: "/copy", does: "put the last answer on the clipboard" },
  { group: "Sessions", name: "/stop", does: "end the answer that is under way  (Esc)", alias: ["/cancel"] },
  { group: "Team", name: "/team", does: "what the agents on this project say to each other  (Alt+G)" },
  { group: "Team", name: "/agent", does: "hand a task to another agent", alias: ["/worker"] },
  { group: "Team", name: "/lead", does: "give a feature to a lead, who splits it up" },
  { group: "Team", name: "/budget", does: "what agents may use before you are asked: 2h, 500k, off" },
  { group: "Team", name: "/land", does: "bring this agent's work into your branch", alias: ["/merge"] },
  { group: "What he works with", name: "/project", does: "open a project, or any folder", alias: ["/open", "/folder", "/cd"] },
  { group: "What he works with", name: "/model", does: "what he, the worker and the leads think with" },
  { group: "What he works with", name: "/mode", does: "read only, ask first, or auto  (Shift+Tab)", alias: ["/permissions"] },
  { group: "What he works with", name: "/devices", does: "what your phone and others may do; remove them", alias: ["/phone"] },
  { group: "DAEX", name: "/theme", does: "the colours", alias: ["/colors", "/colours", "/colour", "/accent"] },
  { group: "DAEX", name: "/view", does: "switch between the chat and him  (Alt+F)" },
  { group: "DAEX", name: "/status", does: "the model, the context, the Portal: how things are" },
  { group: "DAEX", name: "/usage", does: "tokens used: this chat, its agents, today, the week", alias: ["/tokens", "/cost"] },
  { group: "DAEX", name: "/settings", does: "how he looks, the model, the folder, the limits", alias: ["/config"] },
  { group: "DAEX", name: "/setup", does: "first-time setup again" },
  { group: "DAEX", name: "/help", does: "every command and key", alias: ["/keys", "/commands"] },
  { group: "DAEX", name: "/exit", does: "quit", alias: ["/quit"] },
]
const command = (word: string) => COMMANDS.find((c) => c.name === word || c.alias?.includes(word))

/** the permission modes, in the order Shift+Tab goes through them */
const MODES: { id: Mode; name: string; does: string }[] = [
  { id: "read", name: "read only", does: "he reads freely; changes and commands are refused" },
  { id: "ask", name: "asks first", does: "he reads freely; every change and command asks you" },
  { id: "auto", name: "auto", does: "harmless changes and commands go ahead; risky ones ask" },
]
const ago = (at: number) => {
  const m = Math.max(0, (Date.now() - at) / 60_000)
  return m < 1 ? "just now" : m < 60 ? `${Math.floor(m)} min ago` : m < 1440 ? `${Math.floor(m / 60)} h ago` : `${Math.floor(m / 1440)} d ago`
}

const AWAY_MINUTES = 15
const MONO = hex("#b9b5ad")
// approvals: the card must not be missed, and a sensitive one must not be mistaken for a plain one
const MARKED = hex("#33466e") // text chosen with the mouse
const ADDED = hex("#8fca8f"), REMOVED = hex("#e08585"), DANGER = hex("#ff7a5c"), INK = hex("#141416")

export function createApp(env: Env, cfg: Config | null, log: Entry[] = []) {
  Object.assign(keyboard, env.keys ?? { mac: false, symbols: false })
  const G = new Grid(), art = new Art(env.map), chat = new Chat(), team = new TeamChat(), editor = new LineEditor()
  chat.log = log
  let setup: Setup | null = null
  let started = false, mono = false, first = false
  let busy = false, voiceUntil = -1, flash: [string, number] = ["", -99], askedAt = 0
  let askedOf: string | undefined // the model that was asked: another may be chosen before it answers
  // during a conversation the chat has the screen and he keeps the side panel; `him` puts him back beside it
  let him = false
  let mode: Mode = "ask"
  let sessions: SessionInfo[] | null = null // as last listed; null until then
  const fresh = new Set<string>() // finished while this window was on another, and not looked at since
  // the sessions panel: `panel` keeps it in the side panel, `focus` gives it the keys (and shows it anywhere).
  // `sel` is the chosen session's id, or "new"; `sure` the one a second Delete erases
  let panel = false, focus = false, find = "", sel = "new", sure = ""
  // a session's past is being shown again: its events are history, and `past` the project open at that point of it
  let replaying = false, past: string | null = null
  let pick = 0, picked = "" // the suggested command under the arrow, for the line it was chosen on
  // project: the one open in the conversation (null: none); undefined until the agent says
  let agent: { state: "starting" | "ready" | "down"; error: string; tokens: number; budget: number; high: number; model?: ModelInfo; usage?: Usage; project?: string | null; root?: string | null; session?: string; parent?: string; hands?: string[]; projects: { name: string; root: string }[]; who?: Who; agents: AgentInfo[] } = {
    state: "starting", error: "", tokens: 0, budget: cfg?.budget ?? 16_000, high: 0.8, projects: [], agents: [],
  }
  // requests waiting for an answer, oldest first: Alt+Y / Alt+N / Alt+A answer the first.
  // An approval (a change or a command), or a device asking to connect (id "device:<node>").
  let wants = env.opens ?? ""
  let picker: Picker | null = null // the list a command opened: it has the keys
  type Asking = { id: string; kind: "approval" | "device"; tool: string; summary: string; detail: string; risk: string; expires: number; node?: string; worker?: AskingWorker; kinds?: string }
  let asking: Asking[] = []
  let alike: string[] = [] // the requests that one answer covers, as the card last listed them
  let hits: Hit[] = [], last = env.now(), RS: { x: number; w: number; k: number } | null = null
  const look = () => (setup ? setup.cfg.look : cfg?.look) ?? { scheme: "ash", space: "share" as const, fall: 2, boxes: "focus" as const }
  const say = (s: string) => (flash = [s, art.t])
  /** who answers here: Icarus, or the agent this session belongs to */
  const name = () => agent.who?.title ?? "Icarus"
  const model = () => (agent.who ? agent.who.model ?? "" : cfg?.model)
  /** the whole width is words: the chat, or the team's */
  const wide = () => !setup && (team.on || (started && !him))
  const startsIn = () => env.folder?.() ?? cfg?.root ?? ""
  // what the conversation can look at: the open project, or the setup's folder until the agent says
  const folder = () =>
    agent.project !== undefined ? agent.project ?? "" : startsIn().split(/[\\/]/).filter(Boolean).at(-1) ?? ""

  function textFrame(): Cells {
    if (chat.wants) (him = false), (chat.wants = false)
    chat.full = wide()
    chat.side = chat.full && G.w >= 120
    G.beginText()
    const R: Layout = { ...layout(), ...RS!, x: Math.round(RS!.x) }
    if (!(!setup && art.bare)) {
      hits = []
      if (setup) drawSetup(R)
      else drawText(R)
    }
    return drawMark(G.composeText())
  }

  function drawSetup(R: Layout) {
    setup!.draw(G, R, art.t, hits)
    if (art.t - flash[1] < 3.5) G.str(4, G.h - 2, flash[0].slice(0, G.w - 8), DIM)
  }

  // ---------- text chosen with the mouse: dragged over, copied when let go ----------
  type Mark = { from: [number, number]; to: [number, number]; x0: number; x1: number; text: string | null } // text: once copied
  let mark: Mark | null = null, held: [number, number] | null = null
  /** its rows, each with the columns chosen. It stays in the part of the window it began in: the words or the side panel */
  function markRows(m: Mark): [y: number, from: number, to: number][] {
    const [a, b] = m.from[1] < m.to[1] || (m.from[1] === m.to[1] && m.from[0] <= m.to[0]) ? [m.from, m.to] : [m.to, m.from]
    return Array.from({ length: b[1] - a[1] + 1 }, (_, i) => {
      const y = a[1] + i
      return [y, y === a[1] ? Math.max(m.x0, a[0]) : m.x0, y === b[1] ? Math.min(m.x1, b[0] + 1) : m.x1]
    })
  }
  /** the words as they were written: rows that were only wrapped are one line again, and the margin is left out */
  function markText(m: Mark): string {
    const main = m.x0 === 0, rows = markRows(m).map(([y, from, to], i) => ({ s: G.read(y, from, to), join: main && i ? G.join[y]! : 0 }))
    const margin = Math.min(...rows.slice(1).filter((r) => r.s && !r.join).map((r) => r.s.search(/\S/)))
    let out = ""
    rows.forEach((r, i) => {
      if (!i) out = r.s.trimStart()
      else if (r.join) out += (r.join === 1 ? " " : "") + r.s.trimStart()
      else out += "\n" + r.s.slice(Number.isFinite(margin) ? margin : 0)
    })
    return out.replace(/^\n+|\s+$/g, "")
  }
  function drawMark(o: Cells): Cells {
    if (!mark) return o
    if (mark.text !== null && markText(mark) !== mark.text) return (mark = null), o // other words stand there now
    for (const [y, from, to] of markRows(mark)) {
      const at = G.words(y, from, to)
      if (at) for (let x = at[0]; x <= at[1]; x++) o.bg[y * o.w + x] = MARKED
    }
    return o
  }
  function copyMark(text: string) {
    const n = text.split("\n").length
    env.copy?.(text).then((ok) => say(ok ? `Copied${n > 1 ? ` ${n} lines` : ""}.` : "It could not be copied: hold Shift while dragging, and your terminal selects instead."))
  }
  function grab(c: number, y: number) {
    mark = null
    held = [c, y]
  }
  function drag(c: number, y: number) {
    if (!held || (!mark && c === held[0] && y === held[1])) return
    const edge = !setup && (panelShown() || (chat.side && !chat.trace)) ? G.w - Math.min(SIDE, G.w - 4) : G.w, side = held[0] >= edge
    // the conversation ends before the figure and the brackets around him
    const R = setup || chat.open ? null : layout().chat, words = R ? Math.min(edge, R.x + R.w) : edge
    mark = { from: held, to: [clamp(c, 0, G.w - 1), clamp(y, 0, G.h - 1)], x0: side ? edge : 0, x1: side ? G.w : words, text: null }
  }
  /** let go: a click if nothing was dragged over, else it is copied */
  function drop(c: number, y: number) {
    const was = held
    held = null
    if (!was) return
    if (!mark) return click(c, y)
    const text = markText(mark)
    if (!text) return void (mark = null)
    mark.text = text
    copyMark(text)
  }
  function click(c: number, y: number) {
    const url = G.linkAt(c, y)
    if (url && env.openLink) {
      const did = env.openLink(url)
      return say(did === "opened" ? `Opening ${url}` : did ? `Copied: ${url}` : `It could not be opened from here: ${url}`)
    }
    for (const [a, b, n, act] of [...hits].reverse())
      if (y === b && c >= a && c < a + n) return act()
  }

  // ---------- layout: where the conversation is and what is left for him ----------
  const SIDE = 42 // the full chat's side panel, where he stays small; only on windows of 120 and wider
  function layout(): Layout {
    const { w } = G
    if (!setup && !team.on && (art.draw < 1 || art.fallAmt < 1 || art.hold < 0.9)) return { sp: "rest", chat: null, x: 0, w, behind: false, k: 1 }
    // crop draws him so large that a remote link gets a frame every few seconds: there, he shares
    const sp = !setup && !started && !team.on ? "rest" : env.link && look().space === "crop" ? "share" : look().space
    if (sp === "rest") return { sp, chat: null, x: 0, w, behind: false, k: 1 }
    // the full chat: the conversation takes the width, and he keeps a side panel if there is room for one
    if (chat.full) {
      if (chat.side) return { sp, chat: { x: 2, w: w - SIDE - 4 }, x: w - SIDE, w: SIDE, behind: false, k: 0.9 }
      return { sp, chat: { x: w < 44 ? 1 : 2, w: w - (w < 44 ? 2 : 4) }, x: 0, w, behind: true, k: 1 }
    }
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
    if ((first || !chat.log.length) && cfg)
      return folder() ? (cfg.hands.length > 1 ? `I have you, ${cfg.you}. ${folder()} is open.` : `I have you, ${cfg.you}. I can read ${folder()}, and nothing else.`) : `I have you, ${cfg.you}. No project is open: ask about anything, or /project opens one.`
    const asked = chat.log.filter((m) => m.k === "say" && m.who === "you").length
    if (asked && !started) return `${numw(asked)} question${asked > 1 ? "s" : ""} so far. Enter on an empty line shows them.`
    return ""
  }
  function status(): string {
    if (!cfg) return ""
    const pct = agent.tokens ? `context ${Math.round((agent.tokens / agent.budget) * 100)}%` : ""
    const where = agent.project === undefined ? env.setup.tilde(startsIn()) : agent.root ? env.setup.tilde(agent.root) : "no project"
    return [where, model(), pct, chat.full ? "" : modeLabel(), env.link].filter(Boolean).join(" · ")
  }

  /** he changes nothing himself: what needs doing goes to agents (agent.orchestrate) */
  const handsOut = () => !agent.who && !!agent.hands && !agent.hands.includes("write") && !agent.hands.includes("run") && agent.agents.some((a) => a.installed)
  /** what he may do, in a word or two: setup's hands are the limit, the mode what they do now */
  function modeLabel(): string {
    if (agent.who) return mode === "read" ? "read only" : mode === "auto" ? "auto" : "asks first"
    if (handsOut()) return mode === "read" ? "read only" : `hands out · ${mode === "auto" ? "auto" : "asks first"}`
    if (!cfg || cfg.hands.length < 2) return "reads only"
    if (mode === "read") return "read only"
    const can = cfg.hands.includes("run") ? (cfg.hands.includes("write") ? "changes, runs" : "runs commands") : "changes files"
    return `${can} · ${mode === "auto" ? "auto" : "asks first"}`
  }
  function setMode(to: Mode) {
    if (!agent.who && !handsOut() && (!cfg || cfg.hands.length < 2)) return say("He was only given reading. /settings gives him changing files and running commands.")
    if (!env.setMode?.(to)) return say("Not connected yet: the mode was not switched.")
    const m = MODES.find((x) => x.id === to)!
    say(`${m.name[0]!.toUpperCase() + m.name.slice(1)}: ${m.does}.${agent.who || !members().length ? "" : " His agents follow."}`)
  }
  /** leave this session for another, or a new one; what is shown goes with it */
  function openSession(id: string | null) {
    if (!env.openSession) return
    closePicker()
    closeTeam()
    chat.clear()
    asking = asking.filter((q) => q.kind === "device")
    busy = started = false
    first = !id
    askedAt = agent.tokens = 0
    agent.usage = agent.who = agent.parent = undefined
    art.want.burn = 0
    mode = "ask"
    agent.session = id ?? undefined
    env.openSession(id, agent.project === undefined ? startsIn() : agent.root)
  }

  // ---------- the lists that commands open ----------
  function closePicker() {
    const was = picker
    picker = null
    was?.p.cancel?.()
  }
  const menus = createMenus({
    host: env.menus ?? {}, decideDevice: env.decideDevice, tilde: env.setup.tilde, say,
    open: (p: Menu, find) => {
      closePicker()
      chat.trace = false
      picker = new Picker(p, find)
      flash = ["", -99] // its hint is what matters now
    },
    update: (p, choices, note) => void (picker?.p === p && picker.set(choices, note)),
    isOpen: (p) => picker?.p === p,
    close: () => void (picker = null),
    type: (s) => editor.set(s),
    cfg: () => cfg,
    reload: () => {
      const c = env.setup.reload?.()
      if (c) cfg = structuredClone(c)
    },
    agent: () => agent,
    setModel: (m) => void (agent.who || (agent.model = m)),
    sessions: () => sessions ?? [],
    mode: () => mode, modes: MODES, setMode,
    openProject,
  })
  /** a project by its name, or any folder by its path: the Portal then lists it */
  function openProject(wanted: string | null, trusted = false) {
    if (!env.openProject) return say("Projects come with the Portal.")
    if (!wanted || /^none$/i.test(wanted)) return env.openProject(null)
    const listed = agent.projects.find((p) => p.name.toLowerCase() === wanted.toLowerCase())
    if (listed) return env.openProject(listed.name)
    const found = env.menus?.findFolder?.(wanted, agent.root ?? startsIn())
    if (!found) return /[\\/]/.test(wanted) ? env.openProject(wanted) : say(`No project called ${wanted}. /project shows them.`)
    if ("path" in found) return found.home && !trusted && !agent.projects.some((p) => p.root === found.path) ? menus.trust(found.path) : env.openProject(found.path)
    say(/[\\/~]/.test(wanted) ? found.problem : `No project called ${wanted}, and no folder of that name here. /project ~/… opens any folder.`)
  }
  /** how a command stands now, for the list of them */
  function standsAt(name: string): string {
    if (name === "/mode") return MODES.find((m) => m.id === mode)!.name
    if (name === "/theme") return look().accent ?? look().scheme
    if (name === "/project") return folder() || "none"
    if (name === "/model") return (agent.model?.model || cfg?.model || "").split("/").at(-1)!
    if (name === "/budget") return sessions?.find(here)?.budget || ""
    return ""
  }
  /** those of use here: the rest still work when typed, and say why not */
  const offered = () => COMMANDS.filter((c) => (c.name === "/land" ? !!agent.who && agent.who.name !== "lead" : c.name === "/back" ? !!agent.parent : c.name === "/stop" ? busy : c.name === "/copy" ? chat.log.some((m) => m.k === "say" && m.who !== "you") : true))
  function openStatus() {
    const own = sessions?.find(here), at = members().filter(working).length
    const rows = (portal: string): [string, string][] => ([
      ["session", own?.title ?? "new, nothing asked yet"], ["project", agent.root ? `${folder()} · ${env.setup.tilde(agent.root)}` : "none open"],
      ["model", `${model() || "its own choice"}${!agent.who && agent.model?.local === false ? ", hosted" : ""}`],
      ["context", `${agent.tokens.toLocaleString("en-US")} of ${agent.budget.toLocaleString("en-US")} tokens`], ["mode", modeLabel()],
      ["agents", members().length ? `${members().length} on this project, ${at} at work` : "none on this project"],
      ["they used", own?.budget || own?.used || "nothing"], ["requests", asking.length ? `${asking.length} waiting for you` : "none waiting"], ["Portal", portal], ["link", env.link || "local"],
    ])
    menus.page("STATUS", rows(agent.state === "down" ? agent.error : "connected"))
    const mine = picker
    void env.menus?.portal?.().then((p) => {
      if (picker && picker === mine) picker.set(rows(p ? `port ${p.port}, since ${ago(Date.parse(p.started))}` : "it does not answer").map(([name, does], i) => ({ id: String(i), name, does, plain: true })))
    })
  }
  const KEYS: [string, string][] = [
    ["Shift+Tab", "the next permission mode"], ["Alt+S", "the sessions"], ["Alt+B", "back from an agent to its chat"], ["Alt+G", "the team chat"], ["Alt+F", "the chat, or him"],
    ["Alt+T", "every step he took, whole"], ["Alt+L", "his size"], ["Alt+C", "him without colour"], ["Alt+V", "answers as they were written"], ["PgUp PgDn", "scroll"],
    ["Alt+Y Alt+N", "answer a request"], ["Alt+A", "allow exactly that from now on"], ["Alt+K Alt+W", "allow that kind for this agent, or the team"], ["Alt+R", "allow all that the card lists"],
    ["Alt+O", "open the session of who asks"], ["Esc", "stop, then clear, then leave"], ["Ctrl+V", "paste"], ["Ctrl+Q", "quit"],
  ]
  function openHelp() {
    menus.page("HELP", [])
    picker!.p.hint = "Enter puts a command in the prompt · Esc leave"
    picker!.set([...COMMANDS.map((c) => ({ id: c.name, name: c.name, does: c.does, head: c.group })), ...KEYS.map(([k, does]) => ({ id: k, name: shown(k), does, head: "Keys", plain: true }))])
    picker!.p.pick = (c) => editor.set(`${c.id} `.replace(/ $/, ""))
  }

  // ---------- the team chat ----------
  const members = () => {
    const all = (sessions ?? []).filter((s) => s.agent && s.name && s.root === agent.root)
    return [...all.filter(working), ...all.filter((s) => !working(s))]
  }
  /** an agent by its task, which says more than claude-1a2b3c4d; by its name where the task is not known, or is another's too */
  function label(p: Party): string {
    const all = sessions ?? [], s = p.session ? all.find((x) => x.id === p.session && x.agent) : undefined
    if (!s?.title || all.some((x) => x !== s && x.agent && x.root === s.root && x.title === s.title)) return called(p)
    return s.title.length > 32 ? s.title.slice(0, 31) + "…" : s.title
  }
  function openTeam() {
    if (!env.openTeam) return say("The team chat comes with the Portal.")
    if (agent.state !== "ready") return say("Not connected yet.")
    if (!agent.root) return say("Open a project first (/project): its agents share a chat.")
    chat.trace = false
    team.open()
    env.openTeam(true)
  }
  function closeTeam() {
    if (team.on) env.openTeam?.(false)
    team.on = false
  }
  /** who a line in the team chat goes to: the agent it begins with, else Icarus */
  function addressed(s: string): { to: string; text: string; shown: string } {
    const m = s.match(/^@(\S+)\s*([\s\S]*)$/)
    if (!m) return { to: "icarus", text: s, shown: "Icarus" }
    const q = m[1]!.toLowerCase(), all = members().filter((x) => x.name!.toLowerCase().startsWith(q)), one = all.find((x) => x.name!.toLowerCase() === q) ?? (all.length === 1 ? all[0] : undefined)
    return { to: one?.name ?? m[1]!, text: m[2]!.trim(), shown: q === "icarus" ? "Icarus" : one?.name ?? m[1]! }
  }
  function sendTeam(s: string) {
    const { to, text } = addressed(s)
    if (!text) return say(`Say something to it: @${to} and your words.`) // the line stays, to be finished
    editor.take()
    env.teamSay?.(to, text)
  }
  /** a name in the team chat opens its session */
  function visit(p: Party) {
    if (!p.session) return
    if (p.session === agent.session) return closeTeam(), void (started = true)
    if (sessions && !sessions.some((s) => s.id === p.session)) return say(`${called(p)}'s session is gone.`)
    enter(p.session)
  }
  const standing = (s: SessionInfo): [string, number] => (s.waiting ? [`◆ needs you: ${s.waiting}`, DANGER] : s.busy ? [s.doing || "thinking", DIM] : s.role === "lead" && sessions?.some((x) => x.parent === s.id && working(x)) ? ["waits for its agents", DIM] : ["free", FAINT])
  /** who is on it: down the side where there is room, else in a line at the top */
  function drawMembers(accent: number) {
    const { w, h } = G, all = members()
    if (!chat.side) {
      let x = 5
      for (const s of all) {
        const t = `${s.waiting ? "◆" : s.busy ? "●" : "○"} ${label({ name: s.name!, session: s.id })}`
        if (x + t.length > w - 4) break
        G.str(x, 1, t, s.waiting ? DANGER : s.busy ? accent : DIM)
        hits.push([x, 1, t.length, () => enter(s.id)])
        x += t.length + 3
      }
      return
    }
    const x0 = w - SIDE, x = x0 + 2, W = SIDE - 4
    G.panel = [x0, PANEL]
    G.clearRect(x0, 0, w, h)
    for (let y = 0; y < h; y++) G.fill(x0, w, y, PANEL)
    const put = (y: number, s: string, col: number) => G.str(x, y, s.slice(0, W), col, PANEL)
    put(1, "TEAM", accent)
    put(2, folder(), FAINT)
    const list: { name: string; does: string; state: [string, number]; act: () => void }[] = [
      { name: "Icarus", does: "hands out the work", state: !agent.who && busy ? [chat.work()[1], DIM] : ["", DIM], act: () => visit({ name: "icarus", session: agent.parent ?? agent.session ?? null }) },
      ...all.map((s) => ({ name: s.title, does: s.name!, state: standing(s), act: () => enter(s.id) })),
    ]
    let y = 4
    const room = Math.max(1, ((h - 3 - y) / 4) | 0)
    for (const m of list.slice(0, room)) {
      put(y, m.name.length > W ? m.name.slice(0, W - 1) + "…" : m.name, m === list[0] ? accent : WHITE)
      put(y + 1, m.does, SOFT) // an agent's: what @ calls it
      if (m.state[0]) put(y + 2, m.state[0], m.state[1])
      for (let i = 0; i < 3; i++) hits.push([x0, y + i, SIDE, m.act])
      y += 4
    }
    if (list.length > room) put(h - 2, shown(`${list.length - room} more: Alt+S`), DIM)
  }

  // ---------- the sessions panel ----------
  const here = (s: SessionInfo) => s.id === agent.session
  const working = (s: SessionInfo) => s.busy || !!s.waiting
  const panelShown = () => focus || (panel && chat.side && !chat.trace)
  /** the sessions with an agent at work in them or under them: a chat and its agents stay together */
  function active(all: SessionInfo[]) {
    const by = new Map(all.map((s) => [s.id, s]))
    const top = (s: SessionInfo) => {
      for (let i = 0; i < 4 && s.parent && by.has(s.parent); i++) s = by.get(s.parent)!
      return s.id
    }
    const at = new Set(all.filter(working).map(top))
    return (s: SessionInfo) => at.has(top(s))
  }
  /** what the panel lists: those at work first, whatever the order they were used in */
  function listed(): SessionInfo[] {
    const q = find.toLowerCase(), all = (sessions ?? []).filter((s) => `${s.title} ${s.project ?? ""} ${s.agent ?? ""}`.toLowerCase().includes(q))
    // each under the one it was started from, when that is in the same group
    const nested = (group: SessionInfo[]) => {
      const ids = new Set(group.map((s) => s.id)), under = (s: SessionInfo) => !!s.parent && ids.has(s.parent)
      const withOwn = (s: SessionInfo, deep = 0): SessionInfo[] => [s, ...(deep > 3 ? [] : group.filter((c) => c.parent === s.id && c !== s).flatMap((c) => withOwn(c, deep + 1)))]
      return group.filter((s) => !under(s)).flatMap((s) => withOwn(s))
    }
    const on = active(all)
    return [...nested(all.filter(on)), ...nested(all.filter((s) => !on(s)))]
  }
  function openPanel(filter = "") {
    if (!env.openSession) return say("Sessions come with the Portal.")
    panel = focus = true
    find = filter
    sure = ""
    const all = listed()
    sel = (all.find((s) => s.id === agent.parent) ?? all.find((s) => !here(s)) ?? all[0])?.id ?? "new" // from an agent: back, with Enter
  }
  function closePanel() {
    focus = false
    panel = false
    find = sure = ""
  }
  /** back to the prompt; the panel stays where there is room for it */
  function leavePanel() {
    focus = false
    find = sure = ""
  }
  function enter(id: string) {
    leavePanel()
    closeTeam()
    if (id === agent.session) return
    fresh.delete(id)
    const left = busy
    openSession(id === "new" ? null : id)
    if (left) say(shown("The one you left is still working. Alt+S shows it."))
  }
  /** from an agent's session to the one it was started from */
  function back() {
    if (!agent.parent) return say(shown("This is not an agent's session. Alt+S shows the others."))
    if (sessions && !sessions.some((s) => s.id === agent.parent)) return say(shown("The chat it was started from is gone. Alt+S shows the others."))
    enter(agent.parent)
  }
  function drawBack(x: number, y: number, accent: number) {
    if (!agent.parent || chat.trace) return
    const t = sessions?.find((s) => s.id === agent.parent)?.title ?? "the chat it came from", s = `← ${t.length > 36 ? t.slice(0, 35) + "…" : t}`
    G.str(x, y, s, accent)
    G.str(x + s.length + 2, y, shown("Alt+B"), DIM)
    hits.push([x, y, s.length + 7, back])
  }
  function erase(id: string) {
    const s = sessions?.find((x) => x.id === id)
    if (!s) return
    if (sure !== id) return void (sure = id)
    const all = listed(), i = all.findIndex((x) => x.id === id)
    sel = (all[i + 1] ?? all[i - 1])?.id ?? "new"
    sure = ""
    sessions = sessions!.filter((x) => x.id !== id)
    if (here(s)) openSession(null) // this window goes on in a new one
    env.deleteSession?.(id)
    say(`Deleted: ${s.title}`)
  }
  function pressPanel(e: Key): boolean {
    const k = e.key, ids = ["new", ...listed().map((s) => s.id)]
    const del = k === "Delete" || (e.altKey && k.toLowerCase() === "d")
    if (!del && sure) {
      sure = ""
      if (k === "Escape") return true // only says no to deleting
    }
    const move = (d: number) => (sel = ids[clamp(Math.max(0, ids.indexOf(sel)) + d, 0, ids.length - 1)]!)
    if (del) erase(sel)
    else if (k === "Escape") find ? (find = "") : leavePanel()
    else if (k === "ArrowUp") move(-1)
    else if (k === "ArrowDown") move(1)
    else if (k === "PageUp") move(-5)
    else if (k === "PageDown") move(5)
    else if (k === "Enter") enter(ids.includes(sel) ? sel : ids[1] ?? "new")
    else if (k === "Backspace") find = find.slice(0, -1)
    else if ([...k].length === 1 && !e.ctrlKey && !e.altKey) {
      find += k
      sel = listed()[0]?.id ?? "new"
    } else return k === "Tab"
    return true
  }
  function drawSessions(accent: number) {
    const { w, h } = G, wide = Math.min(SIDE, w - 4), x0 = w - wide, x = x0 + 2, W = wide - 4
    G.clearRect(x0, 0, w, h)
    for (let y = 0; y < h; y++) {
      G.fill(x0, w, y, PANEL)
      hits.push([x0, y, wide, () => {}]) // what is under it is not clicked through it
    }
    const all = listed(), at = all.filter(active(all)).length, busyNow = all.filter(working).length
    const put = (y: number, s: string, col: number, bg = PANEL, dx = 0) => G.str(x + dx, y, s.slice(0, W - dx), col, bg)
    put(1, "SESSIONS", accent)
    if (busyNow) put(1, `${busyNow} working`, DIM, PANEL, W - `${busyNow} working`.length)
    put(2, focus ? `› ${find}${art.t % 1.1 < 0.65 ? "▏" : ""}` : shown("Alt+S to choose"), focus ? WHITE : FAINT)
    if (focus && !find) put(2, "type to find", HINT, PANEL, 4)

    const rows: { id?: string; draw: (y: number, bg: number) => void }[] = []
    const gap = () => rows.push({ draw: () => {} })
    const head = (s: string) => rows.push({ draw: (y) => put(y, s, SOFT) })
    rows.push({ id: "new", draw: (y, bg) => put(y, "+ new session", focus && sel === "new" ? WHITE : accent, bg) })
    all.forEach((s, i) => {
      if (i === 0 || i === at) gap(), head(i < at ? "Active" : "Earlier")
      const mark = s.waiting ? "◆" : s.busy ? "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[env.reduced ? 0 : ((art.t * 8) | 0) % 10]! : fresh.has(s.id) ? "●" : here(s) ? "▸" : " "
      let dx = 0 // under the one it was started from, and that under its own
      for (let p = all.find((x) => x.id === s.parent); p && dx < 6; p = all.find((x) => x.id === p!.parent)) dx += 2
      const by = s.agent ? `${s.agent} · ` : ""
      rows.push({ id: s.id, draw: (y, bg) => (put(y, mark, s.waiting ? DANGER : accent, bg, dx), put(y, s.title, here(s) || (focus && sel === s.id) ? WHITE : SOFT, bg, dx + 2)) })
      rows.push({ id: s.id, draw: (y, bg) =>
        sure === s.id ? put(y, `${s.busy ? "Stop and erase" : "Erase"} it? Delete again`, DANGER, bg, dx + 2)
        : s.waiting ? put(y, `${by}needs you: ${s.waiting}`, DANGER, bg, dx + 2)
        : put(y, by + (s.busy ? s.doing || "thinking" : `${fresh.has(s.id) ? "finished · " : ""}${here(s) ? "here · " : ""}${s.project ?? "no project"} · ${ago(s.active)}`), DIM, bg, dx + 2) })
    })
    if (!all.length) gap(), head(sessions === null ? "listing…" : find ? "none like that" : "none yet")

    const top = 4, vis = Math.max(2, h - 3 - top)
    const a = rows.findIndex((r) => r.id === sel), b = rows.findLastIndex((r) => r.id === sel)
    // the chosen one is kept in view, with a little after it
    const from = focus && a >= 0 ? clamp(b + 3 - vis, 0, Math.max(0, Math.min(a, rows.length - vis))) : 0
    rows.slice(from, from + vis).forEach((r, i) => {
      const y = top + i, bg = focus && r.id === sel ? shade(accent, 0.32) : PANEL
      if (r.id && bg !== PANEL) G.clearRect(x0 + 1, y, w - 1, y + 1), G.fill(x0 + 1, w - 1, y, bg)
      r.draw(y, bg)
      const id = r.id
      if (id) hits.push([x0, y, wide, () => enter(id)])
    })
    if (rows.length > from + vis) put(h - 3, `↓ ${Math.ceil((rows.length - from - vis) / 2)} more`, FAINT)
    put(h - 2, focus ? "enter open · del erase · alt+s hide" : "", DIM)
  }
  /** the sessions, as the host lists them every few seconds: says what changed in the ones not on screen */
  function onSessions(now: SessionInfo[]) {
    const before = new Map((sessions ?? []).map((s) => [s.id, s]))
    for (const s of now) {
      if (here(s) || asking.some((q) => q.worker?.session === s.id)) continue // what it needs is on the card already
      const was = before.get(s.id), name = s.title.length > 40 ? s.title.slice(0, 39) + "…" : s.title
      if (s.waiting && !was?.waiting) say(shown(`“${name}” needs you: Alt+S`)), env.bell?.()
      else if (was?.busy && !s.busy) fresh.add(s.id), say(shown(`“${name}” has finished: Alt+S`)), env.bell?.()
    }
    sessions = now
  }

  function drawHome() {
    const { w, h } = G, x = Math.max(4, (w >> 1) - 30), g = greeting(), accent = accentNow()
    if (g) wrap(g, 60).forEach((q, i, A) => G.str(x + 2, h - 4 - A.length - 1 + i, q, agent.state === "down" ? hex("#c9a06a") : WHITE))
    editor.draw(G, x, h - 4, 62, !focus, art.t, { mark: accent, text: WHITE, hint: HINT, dim: DIM }, g ? "" : cfg ? `ask about ${folder() || "anything"}` : "", "", commandMark(accent))
    G.str(x + 2, h - 2, status().slice(0, 58), FAINT)
    drawOver(x, h - 6, 62, accent)
  }

  const accentNow = () => (mono ? MONO : look().accent ? hex(look().accent!) : SCHEMES[look().scheme]?.ui ?? SCHEMES.ash!.ui)

  function drawText(R: Layout) {
    drawWords(R)
    if (panelShown()) drawSessions(accentNow())
  }
  function drawWords(R: Layout) {
    const { h } = G, accent = accentNow(), full = chat.full && !!R.chat
    if (!full) G.str(4, 1, name().toUpperCase(), accent)
    if (art.t - flash[1] < 3.5) G.str(R.chat ? R.chat.x + (full ? 3 : 2) : Math.max(4, (G.w >> 1) - 28), full ? h - 8 : h - 5, flash[0].slice(0, G.w - 8), DIM)
    if (!R.chat) return drawHome(), drawBack(4, 2, accent)
    if (team.on) {
      const to = addressed(editor.text).shown
      team.draw(G, R, {
        accent, t: art.t, busy, hits, editor, inputOn: !focus, hint: asking.length ? approvalHint() : "to Icarus, or @name to one agent",
        status: status(), name: `to ${to}`, side: chat.side, hands: `team · ${folder()}`, lead: commandMark(accent),
      }, chat.side ? 1 : 3, visit, label)
      drawMembers(accent)
      return drawOver(R.chat.x, h - 8, Math.min(R.chat.w, 76), accent)
    }
    chat.draw(G, R, {
      accent, t: art.t, busy, hits, editor, inputOn: !focus,
      hint: asking.length ? approvalHint() : busy ? "Esc stops it" : chat.log.length ? "" : `ask about ${folder() || "anything"}`,
      status: status(), model: model(), name: name(), side: full && chat.side, lead: commandMark(accent),
      hands: modeLabel(), team: members().length > 0,
    })
    drawBack(full ? R.chat.x + 3 : 4, full ? 0 : 2, accent)
    if (full && chat.side && !chat.trace) drawSide(accent)
    if (!chat.trace) drawOver(R.chat.x, full ? h - 8 : h - 4, Math.min(R.chat.w, 76), accent)
  }

  /**
   * The oldest waiting request, as a card that ends just above the prompt: what it wants, the
   * change itself, and the keys, which are also buttons. It stays until the request is settled,
   * here or anywhere else, and its border breathes so it reads as waiting, not as history.
   */
  const ofTeam = (q: Asking) => !!q.worker || !!agent.parent
  function drawApproval(x: number, bottom: number, W: number, accent: number) {
    const q = asking[0]
    if (!q || W < 30) return void (alike = [])
    const hot = q.risk === "sensitive" ? DANGER : accent, who = (q.worker?.title ?? name()).toUpperCase()
    const pulse = env.reduced ? 1 : 0.7 + 0.3 * Math.sin(art.t * 4)
    const edge = shade(hot, pulse), bg = RAISED, inner = W - 4
    // the file names are in the title already: the diff's own header lines go
    const lines = q.detail.split("\n").filter((l) => !/^(---|\+\+\+) /.test(l))
    while (lines.length && !lines.at(-1)) lines.pop()
    const room = clamp(G.h - 14, 2, q.risk === "sensitive" ? 4 : 8)
    const part = lines.slice(0, room), more = lines.length - part.length
    // border, summary, blank, the change, its "more" line, blank, keys, border
    const all = q.kinds ? 2 : 0 // the same kind again: what it is, and the keys that allow it
    // others that want the same kind of thing: one answer does for those that are listed, whole, right here
    const said = (o: Asking) => `${o.worker?.title ?? name()}: ${o.summary}`
    const same = !q.kinds ? [] : asking.slice(1).filter((o) => o.kinds === q.kinds && o.tool === q.tool && o.risk === q.risk && !o.summary.includes("…") && said(o).length <= inner - 2)
    const listed = same.slice(0, clamp(G.h - 14 - part.length - 8, 0, 6)), rest = asking.length - 1 - listed.length
    alike = listed.length ? [q.id, ...listed.map((o) => o.id)] : []
    const group = listed.length ? listed.length + 2 : 0
    const top = bottom - (part.length + (more > 0 ? 1 : 0) + 6 + all + group) + 1, y1 = bottom
    if (top < 2) return void (alike = [])
    G.clearRect(x, top, x + W, y1 + 1)
    for (let y = top; y <= y1; y++) G.fill(x, x + W, y, bg)
    G.str(x, top, "╭" + "─".repeat(W - 2) + "╮", edge, bg)
    G.str(x, y1, "╰" + "─".repeat(W - 2) + "╯", edge, bg)
    for (let y = top + 1; y < y1; y++) (G.chr(x, y, "│", edge, bg), G.chr(x + W - 1, y, "│", edge, bg))
    G.str(x + 2, top, q.kind === "device" ? " A DEVICE ASKS " : q.risk === "sensitive" ? ` ${who} ASKS · SENSITIVE ` : q.tool === "budget" ? " THE BUDGET IS USED UP " : ` ${who} ASKS `, hot, bg)
    const left = Math.max(0, Math.round((q.expires - Date.now()) / 1000))
    const tail = ` ${asking.length > 1 ? `1 of ${asking.length} · ` : ""}${q.expires ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left` : ""} `
    if (tail.trim()) G.str(x + W - 2 - tail.length, top, tail, DIM, bg)
    const verb = q.tool === "run_command" ? "Run: " : q.tool === "edit_file" ? "Edit: " : q.tool === "write_file" ? "Write: " : ""
    const what = q.tool === "write_file" || !verb ? q.summary : q.summary.replace(/^(run|edit) /, "")
    G.str(x + 2, top + 1, `${verb}${what}`.slice(0, inner), WHITE, bg)
    let y = top + 3
    for (const l of part) {
      const col = l.startsWith("+") ? ADDED : l.startsWith("-") ? REMOVED : l.startsWith("@@") ? FAINT : SOFT
      G.str(x + 3, y++, l.slice(0, inner - 1), mono ? SOFT : col, bg)
    }
    if (more > 0 && q.kind === "approval") G.str(x + 3, y, shown(`… ${more} more lines   Alt+T shows the whole change`), FAINT, bg)
    if (more > 0) y++
    if (listed.length) {
      G.str(x + 2, ++y, `The same from ${listed.length === 1 ? "one more" : `${listed.length} more`}${rest ? `, and ${rest} other request${rest > 1 ? "s" : ""} after this` : ""}:`.slice(0, inner), DIM, bg)
      for (const o of listed) G.str(x + 4, ++y, said(o), SOFT, bg)
    }
    // the keys, as buttons
    const keys: [string, string, () => void][] = q.kind === "device"
      ? [
          ["Alt+Y", "let it in", () => env.decideDevice?.(q.node!, true)],
          ["Alt+A", "and let it approve", () => env.decideDevice?.(q.node!, true, true)],
          ["Alt+N", "turn it away", () => env.decideDevice?.(q.node!, false)],
        ]
      : [
          ["Alt+Y", q.tool === "budget" ? "go on" : "do it", () => env.decide(q.id, true)],
          ["Alt+N", q.tool === "budget" ? "no more" : "don't", () => env.decide(q.id, false)],
          ...(listed.length ? [["Alt+R", `do all ${listed.length + 1} listed`, () => decideAlike()] as [string, string, () => void]] : []),
          ...(q.risk === "sensitive" || q.tool === "budget" ? [] : [["Alt+A", "always allow this", () => env.decide(q.id, true, true)] as [string, string, () => void]]),
          ...(q.worker ? [["Alt+O", "open it", () => enter(q.worker!.session)] as [string, string, () => void]] : []),
        ]
    const buttons = (row: [string, string, () => void][], ky: number) => {
      let kx = x + 2
      for (const [k, label, act] of row) {
        const chip = ` ${shown(k)} `, wide = chip.length + 1 + label.length
        if (kx + wide > x + W - 2) break
        G.str(kx, ky, chip, k === "Alt+Y" ? INK : WHITE, k === "Alt+Y" ? hot : shade(hot, 0.35))
        G.str(kx + chip.length + 1, ky, label, k === "Alt+Y" ? WHITE : SOFT, bg)
        hits.push([kx, ky, wide, act])
        kx += wide + 3
      }
    }
    buttons(keys, y1 - 1 - all)
    if (q.kinds) {
      G.str(x + 2, y1 - 2, `Or all ${q.kinds}:`.slice(0, inner), DIM, bg)
      buttons([
        ["Alt+K", `from ${q.worker?.title ?? (agent.who ? name() : "him")}`, () => env.decide(q.id, true, false, "agent")],
        ...(ofTeam(q) ? [["Alt+W", "from the whole team", () => env.decide(q.id, true, false, "team")] as [string, string, () => void]] : []),
      ], y1 - 1)
    }
  }

  function decideAlike() {
    const ids = alike.filter((id) => asking.some((q) => q.id === id))
    alike = []
    for (const id of ids) env.decide(id, true)
  }

  const short = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e4 ? `${Math.round(n / 1e3)}k` : n >= 1e3 ? `${(n / 1e3).toFixed(1)}k` : String(n))
  /** the side panel: what this conversation is, with him above it, small */
  function drawSide(accent: number) {
    const { w, h } = G, x0 = w - SIDE, x = x0 + 2, W = SIDE - 4
    G.panel = [x0, PANEL]
    const text = (y: number, s: string, col: number) => (G.fill(x0, w, y, PANEL), G.str(x, y, s.slice(0, W), col, PANEL))
    const info: [string, number][] = []
    if (cfg) {
      const pct = agent.budget ? Math.round((agent.tokens / agent.budget) * 100) : 0
      info.push(["Context", SOFT], [`${agent.tokens.toLocaleString("en-US")} tokens`, DIM], [`${pct}% used of ${agent.budget.toLocaleString("en-US")}`, DIM], ["", 0])
      info.push(["Project", SOFT], [folder() || "none open", DIM], ["", 0])
      const w = agent.who, m = agent.model, hostedBy = m && m.local === false ? m.provider || "a provider" : !m && cfg.kind === "anthropic" ? cfg.provider : ""
      if (w?.name === "lead") info.push(["Agent", SOFT], [w.title, DIM], [w.model || "", DIM], ["", 0], ["Hands", SOFT], ["hands out work, changes nothing itself", DIM], [shown(`${modeLabel()}, where it asks (Shift+Tab)`), DIM])
      else if (w) info.push(["Agent", SOFT], [w.title, DIM], [w.model || "its own choice of model", DIM], ["", 0], ["Hands", SOFT], ["works in its own copy", DIM], [shown(`${modeLabel()}, where it asks (Shift+Tab)`), DIM], ["/land brings its work in", DIM])
      else info.push(["Model", SOFT], [m?.model || cfg.model, DIM], [hostedBy ? `hosted: sent to ${hostedBy}` : "runs on your machine", DIM])
      const u = agent.usage
      if (!w && u && (u.input || u.output))
        info.push([`${short(u.input)} in${u.cached ? ` (${short(u.cached)} cached)` : ""} · ${short(u.output)} out`, DIM])
      const ours = sessions?.find(here)
      if (ours?.used) info.push(["", 0], ["Its agents used", SOFT], ...(ours.budget || ours.used).split(", ").map((s): [string, number] => [s, DIM]))
      if (!w) info.push(["", 0], ["Hands", SOFT], ["reads, lists and searches files", DIM])
      const how = mode === "auto" ? "asking if risky" : "asking first"
      if (w) {} // said above
      else if (mode === "read" && (handsOut() || cfg.hands.length > 1)) info.push([shown("read only for now (Shift+Tab)"), DIM])
      else if (handsOut()) info.push([`hands work to agents, ${how}`, DIM])
      else {
        if (cfg.hands.includes("write")) info.push([`changes files, ${how}`, DIM])
        if (cfg.hands.includes("run")) info.push([`runs commands, ${how}`, DIM])
      }
      if (env.link) info.push(["", 0], ["Link", SOFT], [env.link, DIM])
    }
    // the other sessions at work, where they can be seen without asking; the whole list is a key away
    const others = (sessions ?? []).filter((s) => !here(s) && working(s)), count = h < 40 ? 0 : Math.min(others.length, 3)
    const about: (string | undefined)[] = []
    if (env.openSession) {
      const rows: [string, number][] = count ? [["Active agents", SOFT]] : []
      for (const s of others.slice(0, count)) {
        about[rows.length] = about[rows.length + 1] = s.id
        rows.push([s.title, WHITE], s.waiting ? [`◆ needs you: ${s.waiting}`, DANGER] : [`  ${s.agent ? `${s.agent} · ` : ""}${s.doing || "thinking"}`, DIM])
      }
      if (count) rows.push(["", 0])
      rows.push([`${others.length > count ? `${others.length} working · ` : ""}${shown("Alt+S sessions")}`, DIM], ["", 0])
      info.unshift(...rows)
    }
    const y0 = h - 2 - info.length
    // he keeps to the rows between the words: his dots and the brackets that track him
    G.clearRect(x0, 0, w, 4)
    G.clearRect(x0, y0 - 1, w, h)
    text(1, name().toUpperCase(), accent)
    text(2, !cfg ? "" : agent.project === undefined ? env.setup.tilde(startsIn()) : agent.root ? env.setup.tilde(agent.root) : "no project open", FAINT)
    info.forEach(([s, col], i) => {
      text(y0 + i, s, col)
      const id = about[i]
      if (id) hits.push([x0, y0 + i, SIDE, () => enter(id)])
    })
  }

  /**
   * One frame. With `artDue` false only the words are redrawn, over the art as it was last drawn: over a slow link
   * a keypress or a reply shows at once, and the art moves with what bandwidth is left.
   */
  function frame(T: number, artDue = true): Cells {
    if (!artDue && G.artValid && RS) return textFrame()
    const dt = Math.min(0.12, (T - last) / 1000)
    last = T
    const L = look()
    art.fall = L.fall
    art.calm = !!env.link
    art.cvMode = L.boxes
    art.want.infer = busy
    art.want.voice = art.t < voiceUntil
    // the chat is the conversation's view, unless he was asked back; a click on "more lines" beside him asks for it
    if (chat.wants) (him = false), (chat.wants = false)
    chat.full = wide()
    chat.side = chat.full && G.w >= 120
    // over a remote link a large body in motion is most of what is sent: he holds still there, and only the small
    // figure in the chat's side panel moves. Transitions jump to where they end rather than easing frame by frame
    const remote = !!env.link
    art.still = remote && !(chat.full && chat.side)
    if (remote && art.introducing && !setup) art.skip()
    art.update(dt)
    chat.drawer = remote ? (chat.open ? 1 : 0) : chat.drawer + ((chat.open ? 1 : 0) - chat.drawer) * (1 - Math.exp(-dt * 7))
    G.begin(dt)
    const R0 = layout(), e = RS && !remote ? 1 - Math.exp(-dt * 5) : 1
    RS = RS ? { x: RS.x + (R0.x - RS.x) * e, w: RS.w + (R0.w - RS.w) * e, k: RS.k + (R0.k - RS.k) * e } : { x: R0.x, w: R0.w, k: R0.k }
    const R: Layout = { ...R0, ...RS, x: Math.round(RS.x) }
    const { w, h } = G, accent = accentNow()
    G.drawing = true
    art.drawAir(G, R)
    art.draw_(G, R, dt, accent)
    G.drawing = false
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
      if (setup) drawSetup(R)
      else drawText(R)
      if (pre)
        for (let i = 0; i < w * h; i++)
          if (ign(i % w, (i / w) | 0) > show && G.tc[i] !== pre[i]) {
            G.tc[i] = 0
            G.tb[i] = -1
          }
    }
    const S = SCHEMES[look().scheme] ?? SCHEMES.ash!
    return drawMark(G.compose(S.ramp, S.burn, !!R.chat, env.quant))
  }

  // ---------- setup and settings ----------
  const setupHost = (settings: boolean): SetupHost => ({
    ...env.setup,
    reload: () => {
      const c = env.setup.reload?.() ?? null
      if (c && settings) cfg = structuredClone(c) // what the panel and the next save use
      return c
    },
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
      : { you: env.user, endpoint: "", model: "", provider: "local", kind: "openai", root: "", budget: 0, maxTurns: 15, hands: ["read"], look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" } }
    setup = new Setup(base, setupHost(false), art, false, art.t)
  }
  function openSettings() {
    if (!cfg) return openSetup()
    closePicker()
    env.setup.detect()
    art.skip()
    setup = new Setup(structuredClone(cfg), setupHost(true), art, true, art.t)
  }

  // ---------- keys. Letters only act through Alt; otherwise they are typing ----------
  function send() {
    const s = editor.text.trim()
    if (!s) {
      // an empty line: show the conversation again; beside him, the chat at the latest reply that did not fit
      if (!started && chat.log.length) started = true
      else if (started && him) chat.openFull()
      return
    }
    if (s.startsWith("/")) {
      const cmd = command(s.split(/\s+/)[0]!)?.name ?? s.split(/\s+/)[0]!
      if (cmd === "/new") {
        editor.take()
        if (!env.openSession) return busy && env.stop(), env.forget()
        const left = busy
        openSession(null)
        return say(left ? shown("A new session. The last one is still working: Alt+S shows it.") : shown("A new session. Alt+S goes back to the last one."))
      }
      if (cmd === "/resume") {
        editor.take()
        return openPanel(s.split(/\s+/).slice(1).join(" "))
      }
      if (cmd === "/back") return editor.take(), back()
      if (cmd === "/team") return editor.take(), team.on ? closeTeam() : openTeam()
      const rest = s.slice(s.split(/\s+/)[0]!.length).trim()
      if (cmd === "/mode") {
        editor.take()
        if (!rest) return menus.mode()
        const to = MODES.find((m) => m.id === rest.toLowerCase() || m.name === rest.toLowerCase())
        return to ? setMode(to.id) : say(`${rest} is not a mode: read, ask or auto.`)
      }
      if (cmd === "/model") return editor.take(), menus.model(rest)
      if (cmd === "/theme") return editor.take(), menus.theme(rest)
      if (cmd === "/devices") return editor.take(), menus.devices()
      if (cmd === "/status") return editor.take(), openStatus()
      if (cmd === "/usage") return editor.take(), menus.usage()
      if (cmd === "/stop") return editor.take(), busy ? env.stop() : say("Nothing is being answered.")
      if (cmd === "/copy") {
        editor.take()
        const last = chat.log.findLast((m) => m.k === "say" && m.who !== "you")
        return last ? copyMark(last.text) : say("There is no answer to copy yet.")
      }
      if (cmd === "/rename") {
        const id = agent.session
        if (!env.menus?.rename || !id) return editor.take(), say("Names come with the Portal.")
        if (!rest) return editor.set(`/rename ${sessions?.find(here)?.title ?? ""}`), say("Write its name, and Enter.")
        editor.take()
        return void env.menus.rename(id, rest).then((problem) => say(problem || `This session is “${rest}” now.`))
      }
      if (cmd === "/agent") {
        const [, who, task] = rest.match(/^(\S+)(?:\s+([\s\S]+))?$/) ?? []
        if (!env.startWorker) return editor.take(), say("Other agents come with the Portal.")
        if (!who) return editor.take(), menus.agent()
        if (!task) return say(`Say what ${who} should do, after its name.`) // the line stays, to be finished
        editor.take()
        env.startWorker(who, task.trim())
        return say(`Starting ${who}…`)
      }
      if (cmd === "/lead") {
        const [, who, task] = rest.match(/^(\S+)(?:\s+([\s\S]+))?$/) ?? []
        if (!env.startLead) return editor.take(), say("Leads come with the Portal.")
        if (!who) return editor.take(), menus.lead()
        if (!task) return say(`Say what ${who} should have built, after its name.`) // the line stays, to be finished
        editor.take()
        env.startLead(who, task.trim())
        return say(`Giving it to ${who}…`)
      }
      if (cmd === "/budget") {
        editor.take()
        if (!env.setBudget) return say("Budgets come with the Portal.")
        return env.setBudget(rest || undefined)
      }
      if (cmd === "/land") {
        editor.take()
        if (!agent.who || !env.land) return say(shown("Open an agent's session first (Alt+S): /land brings its work into your branch."))
        return busy ? say("It is still working: land it when it is done.") : env.land()
      }
      if (cmd === "/project") {
        editor.take()
        return rest ? openProject(rest) : menus.project()
      }
      if (cmd === "/settings") return editor.take(), openSettings()
      if (cmd === "/setup") return editor.take(), openSetup()
      if (cmd === "/exit") return editor.take(), env.quit() // taken first: what is left in the prompt is kept as a draft
      if (cmd === "/view") {
        editor.take()
        if (!started) return say("Ask something first: the view is for a conversation.")
        return toggleView()
      }
      if (cmd === "/help") return editor.take(), openHelp()
      const near = matching(cmd, COMMANDS)[0]
      return say(near ? `${cmd} is not a command. ${near.name}?` : `${cmd} is not a command. Type / to see them.`)
    }
    if (team.on) return sendTeam(s)
    if (busy) return say("Still answering. Esc stops it, and your line waits here.")
    editor.take()
    first = false
    started = true
    chat.scroll = 0
    if (!him) chat.openFull(-1)
    chat.add({ k: "say", who: "you", text: s })
    askedAt = env.now()
    askedOf = model()
    busy = true
    env.ask(s)
  }

  function press(e: Key): boolean {
    mark = null
    if (setup) return setup.press(e, art.t)
    e = optioned(e, !!(focus ? find : editor.text))
    const k = e.key
    // any key skips the introduction, and is not typed
    if (art.introducing) {
      art.skip()
      return true
    }
    if (picker) { // nothing under it is answered while it is open
      const was = picker, did = picker.press(e)
      if (picker === was && did) did === "cancel" ? closePicker() : (picker = null)
      return true
    }
    if (e.altKey && k.toLowerCase() === "s") return focus ? closePanel() : openPanel(), true
    if (focus && !(e.altKey && k.toLowerCase() !== "d") && !(k === "Tab" && e.shiftKey)) return pressPanel(e)
    if (e.altKey && k.length === 1) {
      const c = shortcut(k)
      const q = asking[0]
      if (q && (c === "y" || c === "n" || (c === "a" && q.risk !== "sensitive" && q.tool !== "budget"))) {
        if (q.kind === "device") env.decideDevice?.(q.node!, c !== "n", c === "a")
        else env.decide(q.id, c !== "n", c === "a")
        return true
      }
      if (q?.kinds && (c === "k" || (c === "w" && ofTeam(q)))) return env.decide(q.id, true, false, c === "k" ? "agent" : "team"), true
      if (c === "r" && alike.length) return decideAlike(), true
      if (q?.worker && c === "o") return enter(q.worker.session), true
      if (c === "g") return team.on ? closeTeam() : openTeam(), true
      if (team.on && (c === "t" || c === "f")) closeTeam()
      if (c === "t") chat.trace ? (chat.trace = false) : chat.openTrace()
      else if (c === "b") back()
      else if (c === "f" && started) toggleView()
      else if (c === "l" && cfg) {
        cfg.look.space = cfg.look.space === "share" ? "crop" : "share"
        art.resetBoxes()
      } else if (c === "c") mono = !mono
      else if (c === "v") chat.raw = !chat.raw
      else if (e.typed) editor.insert(e.typed) // no shortcut: the symbol itself was meant
      else return false
      return true
    }
    const pages = team.on ? team : chat
    if (k === "PageUp") return pages.page(pages.pageSize), true
    if (k === "PageDown") return pages.page(-pages.pageSize), true
    if (k === "Escape") {
      if (team.on) editor.text ? editor.set("") : closeTeam()
      else if (chat.trace) chat.trace = false
      else if (busy) env.stop()
      else if (editor.text) editor.set("")
      else if (agent.parent) back()
      else started = false // an empty line: back to where it began, him whole and the prompt under him
      return true
    }
    if (k === "Tab" && e.shiftKey) return setMode(MODES[(MODES.findIndex((m) => m.id === mode) + 1) % MODES.length]!.id), true
    // a line that is a command being typed: the arrows choose from the suggestions, Tab completes, Enter runs
    const sug = suggestions()
    if (sug.length) {
      if (k === "ArrowUp" || k === "ArrowDown") return (pick = (pick + (k === "ArrowUp" ? -1 : 1) + sug.length) % sug.length), (picked = editor.text), true
      if (k === "Tab") return editor.set(sug[pick]!.tab ?? sug[pick]!.name), true
      if (k === "Enter") return runSuggested(sug[pick]!), true
    }
    if (k === "Enter") return send(), true
    if (k === "Tab") return true
    return editor.press(e)
  }

  function approvalHint() {
    const q = asking[0]
    if (q?.kind === "device") return shown("Alt+Y let it in · Alt+N turn it away")
    if (q?.tool === "budget") return shown("Alt+Y go on · Alt+N no more")
    return q?.risk === "sensitive" ? shown("Alt+Y do it · Alt+N don't") : shown("Alt+Y do it · Alt+N don't · Alt+A always")
  }

  /** the chat, or him with the conversation beside him */
  function toggleView() {
    if (him) chat.openFull(-1)
    else (him = true), (chat.wants = false)
  }

  type Suggestion = { name: string; does: string; tab?: string; head?: string; now?: string }
  let folders: { of: string; at: number; found: string[] } = { of: "", at: -9, found: [] } // what a typed path could go on to, as last looked up
  /** what a line that is a command being typed could be, or go on to */
  function suggestions(): Suggestion[] {
    const s = editor.text, all = suggested(s)
    if (picked !== s) pick = 0
    pick = Math.min(pick, Math.max(0, all.length - 1))
    return all
  }
  function suggested(s: string): Suggestion[] {
    const line = s.match(/^(\/\S+)\s+(.*)$/), cmd = line && command(line[1]!)?.name, arg = line?.[2] ?? "", q = arg.toLowerCase()
    if (cmd === "/mode") return MODES.filter((m) => m.id.startsWith(q)).map((m) => ({ name: `/mode ${m.id}`, does: m.does }))
    if (cmd === "/agent" && !/\s/.test(arg)) return agent.agents.filter((a) => a.installed && a.name.startsWith(q)).map((a) => ({ name: `/agent ${a.name} `, does: a.title }))
    if (cmd === "/theme") return SCHEME_NAMES.filter((n) => n.startsWith(q)).map((n) => ({ name: `/theme ${n}`, does: "" }))
    if (cmd === "/project") {
      if (/^['"]?(~|\.|\/|[a-zA-Z]:)/.test(arg) || /[\\/]/.test(arg)) {
        const of = `${agent.root ?? startsIn()}\n${arg}`
        if (folders.of !== of || art.t - folders.at > 2) folders = { of, at: art.t, found: env.menus?.completeFolder?.(arg, agent.root ?? startsIn()) ?? [] }
        return folders.found.map((p) => {
          const shownPath = env.setup.tilde(p)
          const trail = p.includes("\\") ? "\\" : "/"
          const label = agent.projects.find((o) => o.root === p)?.name ?? (shownPath === "~" ? "your whole home folder" : "Tab drills in · Enter opens")
          return { name: `/project ${shownPath}`, does: label, tab: `/project ${shownPath.replace(/[\\/]$/, "")}${trail}` }
        })
      }
      return [...agent.projects.map((p) => ({ name: `/project ${p.name}`, does: env.setup.tilde(p.root) })), { name: "/project none", does: "put the open project away" }].filter((c) => c.name.slice(9).toLowerCase().startsWith(q))
    }
    const at = team.on && s.match(/^@(\S*)$/)
    if (at) return [{ name: "@icarus ", does: "hands out the work" }, ...members().map((m) => ({ name: `@${m.name} `, does: m.title }))].filter((m) => m.name.slice(1).toLowerCase().startsWith(at[1]!.toLowerCase())).slice(0, 8)
    if (!/^\/\S*$/.test(s)) return []
    const typed = command(s), all = offered() // one typed out is found even where it is of no use: it says why
    const found = s === "/" ? all : matching(s, typed && !all.includes(typed) ? [typed, ...all] : all)
    return found.map((c) => ({ name: c.name, does: c.does, now: standsAt(c.name), ...(s === "/" && { head: c.group }) }))
  }

  /** what lies over the conversation, just above the prompt: a list that was opened, else the commands and the card */
  function drawOver(x: number, bottom: number, W: number, accent: number) {
    if (picker) {
      const mine = picker
      return picker.draw(G, x, bottom, Math.max(W, Math.min(G.w - x - 2, 76)), accent, hits, art.t % 1.1 < 0.65, () => picker === mine && (picker = null), art.t - flash[1] < 3.5 ? flash[0] : "")
    }
    drawCommands(x, bottom, accent)
    drawApproval(x, bottom, W, accent)
  }
  function runSuggested(c: Suggestion) {
    editor.set(c.name)
    if (!c.name.endsWith(" ")) send() // else it wants more words
  }
  /** the suggestions, as a list over the conversation that ends just above the prompt */
  function drawCommands(x: number, bottom: number, accent: number) {
    const sug = suggestions()
    if (!sug.length) return
    const rows: (Suggestion & { i: number; title?: boolean })[] = [], heads = bottom - 2 >= sug.length + 5
    sug.forEach((c, i) => {
      if (heads && c.head && c.head !== sug[i - 1]?.head) rows.push({ ...c, i: -1, title: true })
      rows.push({ ...c, i })
    })
    const W = Math.min(G.w - x - 2, 76), vis = Math.min(rows.length, Math.max(3, bottom - 2)), at = rows.findIndex((r) => r.i === pick)
    const from = clamp(at - (vis >> 1), 0, rows.length - vis), top = bottom - vis + 1
    const col = Math.max(14, ...sug.map((c) => c.name.length + 4))
    G.clearRect(x, top, x + W, bottom + 1)
    rows.slice(from, from + vis).forEach((c, i) => {
      const y = top + i, on = c.i === pick, bg = on ? shade(accent, 0.32) : RAISED
      G.fill(x, x + W, y, bg)
      if (c.title) return void G.str(x + 2, y, c.head!, SOFT, bg)
      const now = (c.now ?? "").slice(0, 22), room = W - col - 2 - (now ? now.length + 2 : 0)
      const maxName = W - 4
      const label = c.name.length > maxName && c.name.startsWith("/project ")
        ? "/project …" + c.name.slice(-(maxName - 10))
        : c.name.slice(0, maxName)
      G.str(x + 2, y, label, on ? WHITE : accent, bg)
      if (room > 6) G.str(x + col, y, shown(c.does).slice(0, room), on ? WHITE : DIM, bg)
      if (now) G.str(x + W - 2 - now.length, y, now, on ? WHITE : SOFT, bg)
      hits.push([x, y, W, () => runSuggested(c)])
    })
  }
  /** a known command at the start of the line takes the accent */
  const commandMark = (accent: number) => {
    const word = editor.text.match(/^\/\S+/)?.[0]
    return word && command(word) ? { n: word.length, col: accent } : undefined
  }

  // ---------- the agent, as the connector reports it ----------
  function onAgent(ev: AgentEvent) {
    switch (ev.type) {
      case "ready":
        agent.state = "ready"
        agent.error = ""
        if (ev.budget) agent.budget = ev.budget // sized by the agent when the setup leaves it to the model
        if (ev.model) agent.model = ev.model
        if (ev.project !== undefined) (agent.project = ev.project), (agent.root = ev.root ?? null), (agent.projects = ev.projects ?? [])
        if (ev.mode) mode = ev.mode
        agent.who = ev.who
        agent.parent = ev.parent || undefined
        agent.hands = ev.hands
        if (ev.agents) agent.agents = ev.agents
        if (ev.session) agent.session = ev.session
        asking = asking.filter((q) => !q.worker) // those that still wait are sent again
        if (team.on) agent.root ? env.openTeam?.(true) : (team.on = false) // connected again
        replaying = !!ev.replay
        past = null
        // another session, or an agent that remembers nothing: do not show a conversation it
        // cannot continue. A question typed before it was ready is already this session's
        if ((ev.clear ?? !ev.restored) && chat.log.length && !busy) chat.clear()
        if (wants) openProject(wants), (wants = "")
        break
      case "caughtUp":
        replaying = false
        busy = busy || ev.busy
        started = chat.log.length > 0
        chat.scroll = 0
        if (started && !him) chat.openFull(-1)
        break
      case "gone":
        chat.clear()
        asking = asking.filter((q) => q.kind === "device")
        busy = started = false
        agent.tokens = 0
        say("That session was deleted. This is a new one.")
        break
      case "mode":
        if (!replaying) mode = ev.mode // the hello said the mode it is in now
        if (ev.by !== "local") chat.add({ k: "sys", who: "ICARUS", text: `${ev.by[0]!.toUpperCase() + ev.by.slice(1)} switched to ${MODES.find((m) => m.id === ev.mode)?.name ?? ev.mode}.` })
        break
      case "asked":
        started = true
        chat.add({ k: "say", who: "you", text: ev.text })
        if (ev.waits && !replaying) (busy = true), (askedAt = env.now()), (askedOf = model())
        break
      case "channel":
        team.clear() // all of it follows
        break
      case "said":
        team.add(ev.line)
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
        if (ev.usage) agent.usage = ev.usage
        // overexposure: peaks just before the history is trimmed, clears after
        art.want.burn = ss(0.5, 1, ev.tokens / (ev.budget * ev.high))
        break
      case "report":
        started = true
        if (!replaying) busy = true
        askedAt = env.now()
        askedOf = model()
        for (const a of ev.from) chat.add({ k: "sys", who: "ICARUS", text: a.kind === "done" ? `${a.title} is done (${a.name}).` : a.kind === "ask" ? `${a.title} asks him: ${a.text} (${a.name})` : a.kind === "note" ? `${a.title} tells him: ${a.text} (${a.name})` : `${a.title} could not finish (${a.name})${a.text ? `: ${a.text.split("\n")[0]}` : "."}` })
        break
      case "reply":
        busy = !!ev.more
        chat.add({ k: "say", who: "ICARUS", text: ev.text || "(nothing)", done: ev.done, reason: ev.reason, secs: askedAt ? (env.now() - askedAt) / 1000 : undefined, model: replaying ? undefined : askedOf ?? model() })
        if (!replaying) voiceUntil = art.t + clamp(ev.text.split(/\s+/).length * 0.12, 1.2, 6)
        break
      case "error":
        busy = !!ev.more
        chat.add({ k: "sys", who: "ICARUS", text: ev.message.includes("unreachable") ? TOKENS.words.model_unreachable.replace("{message}", ev.message) : ev.message })
        break
      case "refused":
        if (ev.message) say(`${ev.message[0]!.toUpperCase()}${ev.message.slice(1)}${/[.?!]$/.test(ev.message) ? "" : "."}`)
        break
      case "stopped":
        busy = !!ev.more
        chat.add({ k: "sys", who: "ICARUS", text: TOKENS.words.stopped })
        break
      case "approval":
        if (asking.some((q) => q.id === ev.id)) break // sent again on reconnecting
        started = true
        asking.push({ id: ev.id, kind: "approval", tool: ev.tool, summary: ev.summary, detail: ev.detail, risk: ev.risk, expires: Date.parse(ev.expires) || 0, worker: ev.worker, kinds: ev.kinds })
        // the change itself is the step's output: Alt+T shows it whole; the card above the prompt asks
        chat.add({ k: "tool", who: "ICARUS", text: `${ev.worker ? `${ev.worker.title} ` : ""}asks to ${ev.summary}`, raw: `${ev.tool} (${ev.risk})`, out: ev.detail, chars: ev.detail.length })
        if (!replaying) env.bell?.()
        if (picker) say("A request waits for you, under this list.")
        break
      case "project": {
        const was = replaying ? past : agent.project
        past = ev.name
        if (!replaying) {
          agent.project = ev.name
          agent.root = ev.root
          if (ev.projects) agent.projects = ev.projects
          if (team.on && ev.name !== was) ev.root ? env.openTeam?.(true) : (team.on = false)
        }
        if (ev.name === was) {
          // asked from here for what was so already: say so, rather than nothing
          if (ev.by === "local") chat.add({ k: "sys", who: "ICARUS", text: ev.name ? `${ev.name} is already open.` : "No project is open." })
          break
        }
        const who = ev.by === "agent" ? "" : ev.by === "local" ? "You " : `${ev.by} `
        const text = ev.name
          ? `${who || "Icarus "}opened ${ev.name}${was ? `, putting ${was} away` : ""}.`
          : `${who || "Icarus "}put ${was ?? "the project"} away. No project is open.`
        chat.add({ k: "sys", who: "ICARUS", text: text[0]!.toUpperCase() + text.slice(1) })
        break
      }
      case "worker":
        started = true
        if (team.on && ev.state !== "working") say(ev.text.split("\n")[0]!)
        for (const text of [...ev.text.split("\n"), ...(ev.state === "working" ? [shown("Alt+S follows it.")] : [])]) chat.add({ k: "sys", who: "ICARUS", text })
        break
      case "device": {
        const id = `device:${ev.node}`
        if (asking.some((q) => q.id === id)) break
        asking.push({
          id, kind: "device", node: ev.node, tool: "", risk: "device", expires: 0,
          summary: `${ev.node} wants to connect`,
          detail: [`from ${ev.address}${ev.login ? ` · Tailscale user ${ev.login}` : ""}`, "", "It could ask Icarus things and follow this conversation."].join("\n"),
        })
        env.bell?.()
        break
      }
      case "deviceDecided": {
        const id = `device:${ev.node}`
        if (!asking.some((q) => q.id === id)) break
        asking = asking.filter((q) => q.id !== id)
        const said = ev.decision === "allowed" ? `${ev.node} may connect now.` : ev.decision === "denied" ? `${ev.node} was turned away.` : `${ev.node} stopped asking.`
        chat.add({ k: "sys", who: "ICARUS", text: said })
        break
      }
      case "decided": {
        const was = asking.find((q) => q.id === ev.id)
        asking = asking.filter((q) => q.id !== ev.id)
        if (!was) break // settled before this window saw it
        const where = `${was.worker ? ` for ${was.worker.title}` : ""}${ev.by === "local" || ev.by === "core" ? "" : ` on ${ev.by}`}`
        const said =
          ev.decision === "approved" ? `Approved${where}${ev.always ? ", and allowed from now on" : ""}: ${was.summary}${ev.granted ? `\nAlso ${ev.granted.label}, from ${ev.granted.scope === "team" ? "the whole team" : was.worker?.title ?? name()}, until the mode is switched.` : ""}`
          : ev.decision === "denied" ? `Not approved${where}: ${was.summary}`
          : ev.decision === "expired" ? `Nobody answered in time, so it was not done: ${was.summary}`
          : `No longer asking: ${was.summary}`
        chat.add({ k: "sys", who: "ICARUS", text: said })
        break
      }
      case "reset":
        asking = asking.filter((q) => q.kind === "device" || q.worker) // a new conversation; devices and agents still wait
        chat.clear()
        first = true
        agent.tokens = 0
        art.want.burn = 0
        started = false
        if (!replaying) say("A fresh conversation.")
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
    return { at: Date.now(), draft: editor.text, history: editor.history.slice(-100), scroll: chat.scroll, started, raw: chat.raw, mono, him, panel }
  }
  function recall(m: Partial<Remembered> | null) {
    editor.history = m?.history ?? []
    mono = !!m?.mono
    chat.raw = !!m?.raw
    him = !!m?.him
    panel = !!m?.panel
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
    art.live || setup?.live || busy || focus || (team.on && sessions?.some(working)) || (panelShown() && sessions?.some(working)) || art.t - flash[1] < 3.6 || Math.abs(chat.drawer - (chat.open ? 1 : 0)) > 0.02 || (RS && Math.abs(RS.x - layout().x) > 0.5)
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
      mark = null
      if (setup) return setup.paste(s.replace(/\s+/g, " ").trim())
      if (art.introducing) art.skip()
      if (picker) return picker.paste(s.replace(/\s+/g, " ").trim())
      if (focus) return void (find += s.replace(/\s+/g, " ").trim())
      editor.insert(s.replace(/\r\n?/g, "\n").replace(/\n+$/, "").replace(/\n/g, " "))
    },
    click,
    grab,
    drag,
    drop,
    say,
    /** copy what is chosen once more, and let it go; false when nothing is */
    copyAgain: () => {
      const text = mark?.text
      mark = null
      if (text) copyMark(text)
      return !!text
    },
    point: (c: number, y: number) => (art.mouse = [c, y, art.t]),
    wheel: (d: number) => (picker && !setup ? void picker.press({ key: d > 0 ? "ArrowDown" : "ArrowUp" }) : focus && !setup ? pressPanel({ key: d > 0 ? "ArrowDown" : "ArrowUp" }) : setup ? setup.press({ key: d > 0 ? "ArrowDown" : "ArrowUp" }, art.t) : (team.on ? team : chat).page(-d * 3)),
    resize,
    onAgent,
    onSessions,
    /** the list is looked at, or something in it is moving: worth asking for often */
    get watching() {
      return panelShown() || team.on || !!sessions?.some(working)
    },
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
      return { started, busy, setup: !!setup, trace: chat.trace, full: started && !setup && (!him || chat.wants), w: G.w, h: G.h, draw: art.draw, fallAmt: art.fallAmt, hold: art.hold, greeting: greeting() }
    },
  }
}

export type App = ReturnType<typeof createApp>
