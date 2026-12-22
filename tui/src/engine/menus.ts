// What the slash commands open when they are typed alone: a model, a colour, a device, a project
// to choose. The app lends them what they need (Ctx); the list itself is picker.ts.
import { SCHEMES, SCHEME_NAMES } from "./art"
import type { SessionInfo } from "./app"
import type { Choice, Menu } from "./picker"
import { meant } from "./picker"
import type { Config } from "./setup"
import type { AgentInfo, Mode, ModelInfo } from "../protocol"
import { hex } from "./util"

export interface Device { name: string; node: string; login?: string | null; may: string[]; connected?: number }
export interface Devices { devices: Device[]; pending: { node: string; login?: string | null; address: string }[] }
export interface Models {
  providers: { provider: string; kind: string; local: boolean; models: string[]; problem?: string }[]
  roles: Record<string, { provider: string; model: string }>
}
export interface Tokens { input: number; cached: number; output: number }
/** /v1/usage: the chat's own, its agents', and all that is kept */
export interface Used {
  today: Tokens; week: Tokens; chat: Tokens | null
  agents: { name: string; title: string; used: string; busy: boolean }[]
  used: string; budget: string
}
export type Role = "main" | "worker" | "lead"

/** what the menus reach outside for; each is there only where the host can do it */
export interface MenuHost {
  /** the models every provider offers; null: they could not be listed */
  models?(): Promise<Models | null>
  /** run a role on a model, if its provider has it ("main" as the provider: as the main model). "": done, else why not */
  useModel?(role: Role, provider: string, model: string): Promise<string>
  /** keep the colours in the config */
  saveColours?(scheme: string, accent?: string): void
  /** the paired devices and those that ask; null: the Portal did not answer */
  devices?(): Promise<Devices | null>
  /** change what one may do, or remove it. The list as it is then */
  setDevice?(name: string, change: { may: string[] } | { remove: true }): Promise<Devices | null>
  /** folders a typed path could be going on to */
  completeFolder?(typed: string, base: string): string[]
  findFolder?(typed: string, base: string): { path: string; home?: true } | { problem: string }
  /** the leads that know this project */
  leads?(root: string): string[]
  /** name a session. "": done, else why not */
  rename?(id: string, title: string): Promise<string>
  /** what a chat and its agents used; null: the Portal did not answer, or is too old to say */
  usage?(session?: string): Promise<Used | null>
  /** what the Portal says of itself */
  portal?(): Promise<{ started: string; port: number; busy: number } | null>
}

export interface Ctx {
  host: MenuHost
  decideDevice?(node: string, allow: boolean, approve?: boolean): void
  tilde(p: string): string
  say(s: string): void
  open(p: Menu, find?: string): void
  /** the list is another now, if this one is still open */
  update(p: Menu, choices: Choice[], note?: string): void
  isOpen(p: Menu): boolean
  close(): void
  /** put this in the prompt, to be finished */
  type(s: string): void
  cfg(): Config | null
  reload(): void
  agent(): { project?: string | null; root?: string | null; projects: { name: string; root: string }[]; agents: AgentInfo[]; model?: ModelInfo; who?: unknown; session?: string; tokens: number; budget: number; usage?: Tokens }
  setModel(m: ModelInfo): void
  sessions(): SessionInfo[]
  mode(): Mode
  modes: { id: Mode; name: string; does: string }[]
  setMode(m: Mode): void
  openProject(wanted: string | null, trusted?: boolean): void
}

/** a colour typed as #rgb or #rrggbb; null if it is not one, "" if it could not be read on black */
export function colour(text: string): string | null {
  const m = /^#?([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(text.trim())
  if (!m || (!text.trim().startsWith("#") && m[1]!.length === 3)) return null
  const v = hex("#" + m[1]), light = 0.2126 * (v >> 16) + 0.7152 * ((v >> 8) & 255) + 0.0722 * (v & 255)
  return light < 70 ? "" : "#" + v.toString(16).padStart(6, "0")
}

const ROLES: Role[] = ["main", "worker", "lead"]
const RUNS: Record<Role, string> = { main: "Icarus, and who has no model of its own", worker: "DAEX's own worker", lead: "leads" }
const TOO_DARK = "That is too dark to be read here: take a lighter one."

export function createMenus(x: Ctx) {
  const { host, say } = x

  // ---------- /model ----------
  function model(words = "") {
    if (!host.models || !host.useModel) return say("Switching models needs DAEX's own code here: /settings can.")
    const first = words.trim().split(/\s+/)[0]!.toLowerCase() as Role, named = ROLES.includes(first)
    let role: Role = named ? first : "main", listed: Models | null = null
    let wanted = named ? words.trim().slice(first.length).trim() : words.trim()
    if (role === "main" && wanted.toLowerCase() === "same") wanted = ""
    const choices = (): Choice[] => {
      const now = listed!.roles[role], out: Choice[] = []
      if (role !== "main") out.push({ id: "same", name: "same as main", does: listed!.roles.main?.model, now: !now })
      for (const p of listed!.providers) {
        if (p.problem) out.push({ id: `!${p.provider}`, name: p.provider, does: p.problem, plain: true, head: p.provider })
        for (const m of p.models) out.push({ id: `${p.provider}\n${m}`, name: m, head: `${p.provider}${p.local ? ", on your machines" : ", hosted"}`, now: now?.provider === p.provider && now.model === m })
      }
      return out
    }
    const note = () => `${role} · runs ${RUNS[role]}, in every session`
    const use = async (c: Choice) => {
      const [provider, name] = c.id === "same" ? ["main", ""] : (c.id.split("\n") as [string, string])
      if (c.now) return say(`${c.name} is the one in use.`)
      say(`Asking ${c.id === "same" ? "for that" : provider}…`)
      const problem = await host.useModel!(role, provider, name)
      if (problem) return say(`Not switched: ${problem}`)
      x.reload()
      if (role === "main") {
        x.setModel({ provider, model: name, local: listed!.providers.find((p) => p.provider === provider)?.local })
        return say(`${name} from the next question on, in every session. Nothing said so far is lost.`)
      }
      say(c.id === "same" ? `The ${role === "worker" ? "worker uses" : "leads use"} the main model now.` : `${name} for ${role === "worker" ? "DAEX's worker" : "leads"}, from their next task on.`)
    }
    const p: Menu = {
      title: "MODEL", choices: [], note: "asking your providers…",
      hint: "Enter switch · Tab main, worker, lead · /settings adds providers · Esc leave",
      pick: (c) => void use(c),
      key: (k) => {
        if (k !== "Tab" || !listed) return false
        role = ROLES[(ROLES.indexOf(role) + 1) % ROLES.length]!
        x.update(p, choices(), note())
        return true
      },
    }
    x.open(p, wanted)
    void host.models().then((got) => {
      if (!x.isOpen(p)) return
      if (!got) return x.update(p, [], "Your providers could not be asked. daex doctor says why.")
      listed = got
      const all = choices()
      if (wanted) { // named outright: no need to choose
        const of = all.filter((c) => !c.plain), exact = of.find((c) => c.name.toLowerCase() === wanted.toLowerCase()), some = of.filter((c) => c.name.toLowerCase().includes(wanted.toLowerCase()))
        const one = exact ?? (/^(same|main)$/i.test(wanted) && role !== "main" ? of[0] : some.length === 1 ? some[0] : undefined)
        if (one) return x.close(), void use(one)
      }
      x.update(p, all, note())
    })
  }

  // ---------- /theme ----------
  function theme(words = "") {
    const cfg = x.cfg()
    if (!cfg) return
    const look = cfg.look, was = { scheme: look.scheme, accent: look.accent }
    const show = (scheme: string, accent?: string) => {
      look.scheme = scheme
      if (accent) look.accent = accent
      else delete look.accent
    }
    const keep = (id: string) => {
      id.startsWith("#") ? show(was.scheme, id) : show(id)
      host.saveColours?.(look.scheme, look.accent)
      say(id.startsWith("#") ? `${id} on ${was.scheme}.` : `${id[0]!.toUpperCase()}${id.slice(1)}.`)
    }
    const w = words.trim().toLowerCase()
    if (w) {
      const c = colour(w), one = SCHEME_NAMES.find((n) => n === w) ?? SCHEME_NAMES.filter((n) => n.startsWith(w))[0]
      if (c === "") return say(TOO_DARK)
      if (c) return keep(c)
      return one ? keep(one) : say(`No colours called ${w}. There are ${SCHEME_NAMES.join(", ")}, or a colour such as #7fd4ff.`)
    }
    const rgb = (c: number[]) => ((c[0]! & 255) << 16) | ((c[1]! & 255) << 8) | (c[2]! & 255)
    x.open({
      title: "THEME",
      choices: SCHEME_NAMES.map((n) => ({ id: n, name: n, colours: [...SCHEMES[n]!.ramp.map(rgb), SCHEMES[n]!.ui], now: !was.accent && n === was.scheme })),
      hint: "Enter keep · Esc as it was · or type a colour: #7fd4ff",
      typed: (t) => {
        const c = colour(t)
        if (c === null) return null
        return c ? { id: c, name: c, does: `the accent, on ${was.scheme}`, colours: [hex(c)] } : { id: "", name: t, does: TOO_DARK, plain: true }
      },
      move: (c) => (!c.id ? undefined : c.id.startsWith("#") ? show(was.scheme, c.id) : show(c.id)),
      pick: (c) => keep(c.id),
      cancel: () => show(was.scheme, was.accent),
    })
  }

  // ---------- /devices ----------
  function devices() {
    if (!host.devices || !host.setDevice) return say("Devices come with the Portal.")
    let at: Devices | null = null, sure = "", timer: ReturnType<typeof setInterval> | null = null
    const live = () => at?.devices.every((d) => d.connected !== undefined) ?? true
    const choices = (): Choice[] => [
      ...at!.pending.map((d) => ({ id: `?${d.node}`, name: d.node, head: "Asking to connect", does: `from ${d.address}${d.login ? ` · ${d.login}` : ""}` })),
      ...at!.devices.map((d) => ({
        id: d.name, name: d.name, head: "Paired", dot: !!d.connected,
        does: sure === d.name ? "Remove it? x again"
          : [d.connected === undefined ? "" : d.connected ? `connected${d.connected > 1 ? ` (${d.connected})` : ""}` : "not connected", ["read", ...["chat", "approve"].filter((m) => d.may.includes(m))].join(", "), d.login ?? ""].filter(Boolean).join(" · "),
      })),
    ]
    const note = () => !at ? "The Portal did not answer." : !live() ? "The Portal runs older code: daex restart, and this can change things."
      : !at.devices.length && !at.pending.length ? "None yet. A phone on your Tailscale network asks here when DAEX is opened on it." : undefined
    const show = (got: Devices | null) => {
      if (!x.isOpen(p)) return void (timer && clearInterval(timer))
      at = got
      x.update(p, got ? choices() : [], note())
    }
    const change = async (d: Device, to: { may: string[] } | { remove: true }) => {
      if (!live()) return say("The Portal runs older code. daex restart first.")
      const got = await host.setDevice!(d.name, to), now = got?.devices.find((o) => o.name === d.name)
      show(got)
      if ("remove" in to) return say(!got || now ? `${d.name} was not removed.` : `${d.name} is removed, and cut off. It cannot ask again for an hour.`)
      const want = to.may.filter((m) => m !== "read").sort().join(), has = (now?.may ?? []).filter((m) => m !== "read").sort().join()
      say(want !== has ? `${d.name} was not changed.` : `${d.name} may ${want ? `read, ${want.split(",").reverse().join(", ")}` : "only read"} now.`)
    }
    const p: Menu = {
      title: "DEVICES", choices: [], note: "asking the Portal…", find: false,
      hint: (c) => !c ? "Esc leave" : c.id.startsWith("?") ? "y let in · a let in, and answer requests · n turn away · Esc leave" : "c chat · a answer requests, direct agents · x remove · Esc leave",
      pick: () => true,
      move: () => {
        if (!sure) return
        sure = ""
        if (at) x.update(p, choices(), note())
      },
      key: (k, c) => {
        if (!c || !at) return false
        if (c.id.startsWith("?")) {
          if (!"yan".includes(k)) return false
          x.decideDevice?.(c.id.slice(1), k !== "n", k === "a")
          setTimeout(() => void host.devices!().then(show), 250)
          return true
        }
        const d = at.devices.find((o) => o.name === c.id)
        if (!d) return false
        if (k === "x" || k === "Delete") {
          if (sure === d.name) return (sure = ""), void change(d, { remove: true }), true
          sure = d.name
        } else {
          sure = ""
          const perm = k === "c" ? "chat" : k === "a" ? "approve" : ""
          if (perm) void change(d, { may: d.may.includes(perm) ? d.may.filter((m) => m !== perm) : [...d.may, perm] })
        }
        x.update(p, choices(), note())
        return true
      },
    }
    x.open(p)
    const look = () => void host.devices!().then(show)
    look()
    timer = setInterval(() => (x.isOpen(p) ? look() : clearInterval(timer!)), 2_000)
    ;(timer as { unref?(): void }).unref?.()
  }

  // ---------- the smaller ones ----------
  function mode() {
    x.open({ title: "MODE", choices: x.modes.map((m) => ({ id: m.id, name: m.name, does: m.does, now: m.id === x.mode() })), hint: "Enter switch · Shift+Tab goes round them · Esc leave", pick: (c) => x.setMode(c.id as Mode) })
  }
  function project() {
    const a = x.agent()
    x.open({
      title: "PROJECT",
      choices: [
        ...a.projects.map((p) => ({ id: p.name, name: p.name, does: x.tilde(p.root), now: p.name === a.project })),
        ...(host.completeFolder ? [{ id: "/", name: "another folder…", does: "any on this machine, by its path" }] : []),
        ...(a.project ? [{ id: "", name: "none", does: "put the open one away" }] : []),
      ],
      hint: "Enter open · Esc leave",
      pick: (c) => (c.id === "/" ? x.type(process.platform === "win32" ? "/project ~\\" : "/project ~/") : x.openProject(c.id || null)),
    })
  }
  /** before a home folder is opened: it holds far more than a project */
  function trust(path: string) {
    const m = x.agent().model, to = m?.local === false ? m.provider || "a provider" : ""
    x.open({
      title: "DO YOU TRUST HIM WITH THIS?", find: false,
      note: [`${path} is your whole home folder. He and the agents you start could read everything in it${to ? `, and what he reads is sent to ${to}` : ""}.`,
        "The places where keys and sign-ins are usually kept stay closed to him. A key in a file elsewhere does not.",
        "Changes and commands follow the mode, as ever. It joins your projects, so a paired device that may chat can open it too."].join("\n"),
      choices: [{ id: "", name: "no, leave it" }, { id: path, name: "yes, I trust it", does: "you are not asked again" }],
      hint: "Enter choose · Esc leave",
      pick: (c) => (c.id ? x.openProject(c.id, true) : say("Not opened.")),
    })
  }
  function agent() {
    const have = x.agent().agents.filter((a) => a.installed)
    if (!have.length) return say("No agent is installed yet: /settings, or daex agent list.")
    x.open({ title: "AGENT", choices: have.map((a) => ({ id: a.name, name: a.name, does: a.title })), hint: "Enter, then say what it should do · Esc leave", pick: (c) => x.type(`/agent ${c.id} `) })
  }
  function lead() {
    const root = x.agent().root, here = x.sessions().filter((s) => s.role === "lead" && s.root === root)
    const names = [...new Set([...here.map((s) => s.name!), ...(root && host.leads ? host.leads(root) : [])])]
    x.open({
      title: "LEAD",
      choices: [...names.map((n) => ({ id: n, name: n, does: here.find((s) => s.name === n)?.title ?? "knows this project" })), { id: "", name: "a new one…", does: "named for what it looks after, such as backend" }],
      hint: "Enter, then say what is to be built · Esc leave", pick: (c) => x.type(c.id ? `/lead ${c.id} ` : "/lead "),
    })
  }
  function usage() {
    const a = x.agent()
    const count = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1e4 ? `${Math.round(n / 1e3)}k` : n.toLocaleString("en-US"))
    const tokens = (t: Tokens) => (t.input || t.output ? `${count(t.input)} in${t.cached ? ` (${count(t.cached)} of it cached)` : ""} · ${count(t.output)} out` : "nothing yet")
    const rows = (u: Used | null): Choice[] => {
      const own = u?.chat ?? (a.who ? undefined : a.usage)
      const task = (name: string) => x.sessions().find((s) => s.agent && s.role !== "lead" && s.name === name)?.title
      const cut = (s: string) => (s.length > 32 ? s.slice(0, 31) + "…" : s)
      const all: [string, string, string][] = [
        ...(own ? [["This chat", "Icarus", tokens(own)] as [string, string, string]] : []),
        ["This chat", "context", `${a.tokens.toLocaleString("en-US")} of ${a.budget.toLocaleString("en-US")} tokens${a.who ? ", this agent's" : ""}`],
        ...(u?.agents ?? []).map((w): [string, string, string] => ["Its agents", cut(task(w.name) ?? w.name), [task(w.name) ? w.name : w.title === w.name ? "" : w.title, w.used || "nothing yet", w.busy ? "at work" : ""].filter(Boolean).join(" · ")]),
        ...(u?.used ? [["Its agents", "together", u.used] as [string, string, string]] : []),
        ...(u?.budget ? [["Its agents", "budget", u.budget] as [string, string, string]] : []),
        ...(u ? [["Icarus and DAEX's worker, in every session kept", "today", tokens(u.today)], ["Icarus and DAEX's worker, in every session kept", "last 7 days", tokens(u.week)]] as [string, string, string][] : []),
      ]
      return all.map(([head, name, does], i) => ({ id: String(i), head, name, does, plain: true }))
    }
    const p: Menu = { title: "USAGE", choices: rows(null), note: host.usage ? "adding it up…" : undefined, find: false, hint: "/budget sets what agents may use · Esc leave" }
    x.open(p)
    void host.usage?.(a.session).then((u) => x.update(p, rows(u), u ? undefined : "The Portal could not say more: it may run older code (daex restart)."))
  }
  function page(title: string, rows: [string, string][], note?: string) {
    x.open({ title, choices: rows.map(([name, does], i) => ({ id: String(i), name, does, plain: true })), note, hint: "Esc leave" })
  }
  return { model, theme, devices, mode, project, trust, agent, lead, usage, page }
}

/** the commands a word could mean, the likeliest first */
export function matching<T extends { name: string; alias?: string[] }>(typed: string, all: T[]): T[] {
  const q = typed.replace(/^\//, "")
  return all
    .map((c, i) => ({ c, i, n: Math.max(meant(q, c.name.slice(1)), ...(c.alias ?? []).map((a) => meant(q, a.slice(1)) - 1)) }))
    .filter((m) => m.n > 0)
    .sort((a, b) => b.n - a.n || a.i - b.i)
    .map((m) => m.c)
}

