// The agent connector: follows a session on the Portal (ADR-0003) over its WebSocket, in the
// DAEX event protocol (protocol.ts), and turns its envelopes into the engine's events.
// The Portal is started if it is not running: by its systemd unit when one is installed,
// otherwise as a process of its own, so it outlives this window and answers survive it.
import { spawn } from "node:child_process"
import { existsSync, mkdirSync, openSync, readFileSync } from "node:fs"
import { homedir } from "node:os"
import { join, resolve } from "node:path"
import { configDir, readJson, stateDir, tilde } from "./config"
import type { AgentEvent, Config, SessionInfo } from "./engine/app"
import type { Devices, Used } from "./engine/menus"
import { decode, encode, toAgentEvent, TUI_HELLO, type ClientEvent, type Envelope, type Mode, type Scope } from "./protocol"

const MODULES = ["harness.py", "tools.py", "client.py", "daex.py", "events.py", "agent_stdio.py", "portal/__main__.py"]
const RETRIES = [500, 1_000, 2_000, 4_000] // reconnecting after a drop, in ms

/** where the Portal listens: DAEX_PORTAL_PORT (tests), else the config's portal.port */
export const portalPort = () =>
  Number(process.env.DAEX_PORTAL_PORT) || Number(readJson<{ portal?: { port?: number } }>(join(configDir(), "config.json"))?.portal?.port) || 8795
/** the Portal this window started, if it did (tests stop it) */
export let startedPortal: number | null = null

export interface AgentHome {
  python: string | null
  dir: string | null
  problem: string // "" when it can run
}

/** Python, and a folder holding the agent's modules: DAEX_HOME, this checkout, or ~/Projects/DAEX-Desk. */
export async function locateAgent(): Promise<AgentHome> {
  const candidates = ["python3", "python"].map((n) => Bun.which(n)).filter((p, i, a): p is string => Boolean(p) && a.indexOf(p) === i)
  const here = resolve(import.meta.dir, "../..") // the repository, when run from source
  const tried = [process.env.DAEX_HOME, here, join(homedir(), "Projects/DAEX-Desk")].filter(Boolean) as string[]
  const dir = tried.find((d) => MODULES.every((m) => existsSync(join(d, m)))) ?? null
  if (!candidates.length) return { python: null, dir, problem: "python3 is not installed" }
  const python = candidates.find((p) => {
    try {
      return Bun.spawnSync([p, "-c", "import sys; sys.exit(sys.version_info < (3, 10))"]).exitCode === 0
    } catch {
      return false
    }
  }) ?? null
  if (!python) return { python: candidates[0] ?? null, dir, problem: "python 3.10 or newer is needed" }
  if (!dir) return { python, dir, problem: `agent code not found: set DAEX_HOME to the folder with ${MODULES.join(", ")}` }
  return { python, dir, problem: "" }
}

async function healthy(port: number): Promise<boolean> {
  try {
    const r = await fetch(`http://127.0.0.1:${port}/v1/health`, { signal: AbortSignal.timeout(1_500) })
    return r.ok
  } catch {
    return false
  }
}

/** The Portal's port and token, starting the Portal first if it is not running. */
export async function ensurePortal(): Promise<{ port: number; token: string } | { problem: string }> {
  const port = portalPort()
  if (!(await healthy(port))) {
    const home = await locateAgent()
    if (home.problem) return { problem: home.problem }
    const unit = !process.env.DAEX_PORTAL_PORT && Bun.which("systemctl")
      ? Bun.spawnSync(["systemctl", "--user", "cat", "daex-portal.service"], { stdout: "ignore", stderr: "ignore" })
      : null
    if (unit?.exitCode === 0) {
      Bun.spawnSync(["systemctl", "--user", "start", "daex-portal.service"])
    } else {
      mkdirSync(stateDir(), { recursive: true, mode: 0o700 })
      const out = openSync(join(stateDir(), "portal.log"), "a", 0o600)
      const child = spawn(home.python!, ["-m", "portal", "serve", "--port", String(port)], {
        cwd: home.dir!, detached: true, windowsHide: true, stdio: ["ignore", out, out],
        env: { ...process.env, PYTHONDONTWRITEBYTECODE: "1" },
      })
      child.unref()
      startedPortal = child.pid ?? null
    }
    let up = false
    for (let i = 0; i < 60 && !up; i++) {
      await Bun.sleep(250)
      up = await healthy(port)
    }
    if (!up) return { problem: `the Portal did not start on port ${port}; see ${tilde(join(stateDir(), "portal.log"))}` }
  }
  try {
    return { port, token: readFileSync(join(configDir(), "portal-token"), "utf8").trim() }
  } catch {
    return { problem: `no Portal token in ${tilde(join(configDir(), "portal-token"))}` }
  }
}

/** the sessions where something was asked, the latest first. With `start`, the Portal is started if it has to be */
export async function listSessions(start = false): Promise<SessionInfo[]> {
  const portal = start ? await ensurePortal() : { port: portalPort(), token: readFileSync(join(configDir(), "portal-token"), "utf8").trim() }
  if ("problem" in portal) throw new Error(portal.problem)
  const r = await fetch(`http://127.0.0.1:${portal.port}/v1/sessions`, {
    headers: { Authorization: `Bearer ${portal.token}` }, signal: AbortSignal.timeout(5_000),
  })
  if (!r.ok) throw new Error(`the Portal answered ${r.status}`)
  const { sessions } = (await r.json()) as { sessions: any[] }
  // one where nothing was asked is not worth listing, unless agents were started from it
  const parents = new Set(sessions.map((s) => s.parent).filter(Boolean))
  return sessions
    .filter((s) => ((s.surface === TUI_HELLO.surface || s.surface === "discord" || s.agent) && s.title) || parents.has(s.session))
    .map((s) => ({ id: s.session, title: s.title || "untitled chat", project: s.project ?? null, active: Number(s.active) * 1000, busy: Number(s.busy) > 0, doing: String(s.doing ?? ""), waiting: String(s.waiting ?? ""),
      ...(s.surface === "discord" && { discord: true }), ...(s.used && { used: String(s.used), budget: String(s.budget ?? "") }), ...(s.role && { role: String(s.role) }),
      ...(s.agent && { agent: String(s.agent), parent: String(s.parent ?? ""), name: String(s.name ?? ""), root: String(s.root ?? "") }) }))
}

/** ask the running Portal for something; null when it does not answer */
async function portalGet<T>(path: string): Promise<T | null> {
  try {
    const token = readFileSync(join(configDir(), "portal-token"), "utf8").trim()
    const r = await fetch(`http://127.0.0.1:${portalPort()}${path}`, { headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(5_000) })
    return r.ok ? ((await r.json()) as T) : null
  } catch {
    return null
  }
}
export const listDevices = () => portalGet<Devices>("/v1/devices")
export const getUsage = (session = "") => portalGet<Used>(`/v1/usage?session=${encodeURIComponent(session)}`)
export const portalHealth = () => portalGet<{ started: string; busy: number }>("/v1/health")

export class AgentConnector {
  private ws: WebSocket | null = null
  private ready = false
  private closing = false
  private busy = false
  private ref = 0
  private asked = new Set<number>() // refs of questions sent, not yet numbered by the session
  private mine = new Set<number>() // the session's turns for questions from this window
  private current: number | null = null // the turn of the latest question from here
  private queue: string[] = [] // events sent before the Portal said hello back
  private notes: string[] = [] // protocol complaints that belong to no turn
  private connection = ""
  private session = ""
  private stream = ""
  private lastId = 0 // events are numbered per stream; a repeat is dropped
  private retry = 0
  private since: number | undefined // what the hello asked to catch up from
  private replayTo = 0 // events up to this id are a session's past, being shown again
  private running: number[] = [] // the turns a session gone back to was still answering
  private root: string | null // the project a new session starts with

  constructor(
    private cfg: Config,
    private onEvent: (e: AgentEvent) => void,
    /** the session to go back to; without it, this window starts one of its own */
    private wanted: string | null = null,
  ) {
    this.root = cfg.root
  }

  get alive() {
    return !!this.ws && this.ws.readyState <= WebSocket.OPEN
  }

  async start() {
    if (this.alive) return
    this.closing = false
    const portal = await ensurePortal()
    if ("problem" in portal) return this.onEvent({ type: "down", message: `The agent cannot start: ${portal.problem}.` })
    this.open(portal.port, portal.token)
  }

  private open(port: number, token: string) {
    const ws = new WebSocket(`ws://127.0.0.1:${port}/v1/stream`, { headers: { Authorization: `Bearer ${token}` } } as any)
    this.ws = ws
    this.ready = false
    ws.onopen = () => {
      // After a drop: the same session, from the last event seen. Going back to one: all of it,
      // from its first event. Otherwise a session of this window's own, with the folder open in
      // it. The agent's settings are the config's: the Portal reads the file and its changes.
      const follow = this.session ? { session: this.session, since: this.lastId }
        : this.wanted ? { session: this.wanted, since: 0 }
        : { new: true, ...(this.root && { root: this.root }) }
      this.since = "since" in follow ? follow.since : undefined
      ws.send(encode({ type: "hello", data: { ...TUI_HELLO, ...follow } }))
    }
    ws.onmessage = (m) => this.line(String(m.data))
    ws.onclose = (ev) => {
      if (this.ws !== ws) return // replaced on purpose
      this.ws = null
      this.ready = false
      if (this.closing) return
      if (/no session/.test(ev.reason) && (this.session || this.wanted)) {
        if (this.session) this.onEvent({ type: "gone" })
        this.idle()
        this.session = "" // it is gone: a new one
        this.wanted = null
        return this.open(port, token)
      }
      if (this.retry < RETRIES.length) {
        // The Portal keeps answering while the window is away: come back and catch up.
        const wait = RETRIES[this.retry++]
        setTimeout(() => { if (!this.closing && !this.ws) this.start() }, wait)
        return
      }
      const why = this.notes.at(-1) || ev.reason || `the connection closed (${ev.code})`
      this.busy = false
      this.onEvent({ type: "down", message: `The agent is not reachable: ${why}` })
    }
  }

  private line(line: string) {
    const e = decode(line)
    if (!e) return
    const d = e.data as any
    if (e.type === "hello") {
      this.ready = true
      this.retry = 0
      this.connection = d.connection
      const clear = this.session !== d.session // a new session, or another: what was shown is not its
      this.session = d.session
      this.wanted = null
      if (e.stream !== this.stream) this.lastId = 0
      this.stream = e.stream
      // Caught up from `since` (the replay follows), or new here: from the latest event on.
      this.lastId = this.since ?? Number(d.last ?? 0)
      for (const q of this.queue.splice(0)) this.ws?.send(q)
      // with the project open in the session now, which Icarus may have changed while this window was away
      const t = toAgentEvent(e)
      this.replayTo = clear && this.since !== undefined ? Number(d.last ?? 0) : 0
      this.running = this.replayTo ? (d.turns ?? []) : []
      if ("event" in t) this.onEvent({ ...t.event, clear, replay: this.replayTo > 0 } as AgentEvent)
      return
    }
    if (e.id > 0 && e.stream === this.stream) {
      if (e.id <= this.lastId) return // delivered twice
      this.lastId = e.id
      // The past has been shown. Its very last event can be one the Portal leaves out, so a
      // later one ends it too.
      if (this.replayTo && e.id >= this.replayTo) {
        const last = e.id === this.replayTo
        this.replayTo = 0
        if (last) this.take(e)
        // still at it: its answer is this window's to wait for, and to stop
        this.busy = this.running.length > 0
        this.mine = new Set(this.running)
        this.current = this.running[0] ?? null
        this.onEvent({ type: "caughtUp", busy: this.busy })
        if (last) return
      }
    }
    this.take(e)
  }

  private take(e: Envelope) {
    const d = e.data as any
    if (e.type === "message.user") {
      if (d.connection === this.connection && this.asked.delete(d.ref)) {
        this.mine.add(d.turn)
        this.current = d.turn
      } else {
        const here = d.ref === "team" && !d.connection // asked on the team's chat: answered here, as a question from this window
        if (here) (this.mine.add(d.turn), (this.current ??= d.turn), (this.busy = true))
        this.onEvent({ type: "asked", text: String(d.text ?? ""), ...(here && { waits: true }) })
      }
      return
    }
    if (e.type === "team.report") { // he answers it by himself: waited for, and stopped, as a question from here
      this.mine.add(d.turn)
      this.current ??= d.turn
      this.busy = true
    }
    const t = toAgentEvent(e)
    if ("fatal" in t) return void this.note(t.fatal)
    if ("ignored" in t) {
      if (e.type === "error") {
        this.note(t.ignored)
        if (d.code !== "conflict") this.onEvent({ type: "refused", message: String(d.message ?? "") }) // a conflict: it was settled elsewhere
      }
      return
    }
    if (t.ends && this.mine.delete(d.turn)) {
      this.busy = this.mine.size > 0
      if (this.current === d.turn) this.current = this.mine.values().next().value ?? null
    }
    this.onEvent(t.ends && this.busy ? ({ ...t.event, more: true } as AgentEvent) : t.event)
  }

  private note(line: string) {
    this.notes.push(line)
    if (this.notes.length > 20) this.notes.shift()
  }

  private send(e: ClientEvent) {
    const s = encode(e)
    if (this.ready && this.ws?.readyState === WebSocket.OPEN) this.ws.send(s)
    else this.queue.push(s)
  }

  async ask(text: string) {
    if (!this.alive) await this.start() // it went down: one try to bring it back
    if (!this.alive) return
    this.busy = true
    const ref = ++this.ref
    this.asked.add(ref)
    this.send({ type: "message.user", data: { text, ref } })
  }
  /** stop the current question; the agent forgets it, as Ctrl-C does in daex.py.
   *  A control event: the session handles it at once, never behind the queue. */
  stop() {
    if (this.busy && this.ready && this.current !== null)
      this.ws?.send(encode({ type: "turn.control", data: { action: "stop", turn: this.current } }))
  }
  /** answer an approval request. A control event: it reaches the waiting turn at once */
  decide(id: string, approve: boolean, always = false, scope?: Scope) {
    if (this.ready && this.ws?.readyState === WebSocket.OPEN)
      this.ws.send(encode({ type: "approval.decision", data: { id, decision: approve ? "approve" : "deny", ...(always && { always }), ...(scope && { scope }) } }))
  }
  /** open one of the projects (by name; a folder from this machine), or none */
  openProject(name: string | null) {
    if (this.alive) this.send({ type: "project.open", data: { project: name } })
  }
  /** let a device that asked connect, or turn it away. A Portal matter: sent at once */
  decideDevice(node: string, allow: boolean, approve = false) {
    if (this.ready && this.ws?.readyState === WebSocket.OPEN)
      this.ws.send(encode({ type: "device.decision", data: { node, decision: allow ? "allow" : "deny", ...(approve && { approve }) } }))
  }
  /** switch the permission mode. A control event: it holds for the running turn too */
  setMode(mode: Mode): boolean {
    if (!this.ready || this.ws?.readyState !== WebSocket.OPEN) return false
    this.ws.send(encode({ type: "mode.set", data: { mode } }))
    return true
  }
  /** leave this session, which is kept, for another (by id), or for a new one with this folder open */
  async openSession(id: string | null, root: string | null = this.cfg.root) {
    this.close()
    this.session = ""
    this.wanted = id
    this.root = root
    this.idle()
    this.retry = 0
    await this.start()
  }
  private idle() {
    this.asked.clear()
    this.mine.clear()
    this.current = null
    this.busy = false
  }
  /** erase a session for good, stopping what it is doing */
  deleteSession(id: string) {
    this.send({ type: "session.delete", data: { session: id } })
  }
  /** name a session. "": done, else why not: the list says which, as an older Portal knows no names */
  async rename(id: string, title: string): Promise<string> {
    if (!this.ready) return "Not connected yet."
    this.send({ type: "session.rename", data: { session: id, title } })
    const want = title.split(/\s+/).join(" ").slice(0, 20)
    for (let i = 0; i < 5; i++) {
      await Bun.sleep(150)
      const got = await portalGet<{ sessions: { session: string; title: string }[] }>("/v1/sessions")
      if (got?.sessions.find((s) => s.session === id)?.title.startsWith(want)) return ""
    }
    return "It was not renamed: the Portal may run older code (daex restart)."
  }
  /** what a paired device may do, or no longer connect; the list as it is then */
  async setDevice(name: string, change: { may: string[] } | { remove: true }): Promise<Devices | null> {
    if (this.ready) this.send({ type: "device.set", data: { name, ...change } })
    await Bun.sleep(200)
    return listDevices()
  }
  /** hand a task to another agent, in a session of its own; worker.status says how it went */
  startWorker(name: string, task: string) {
    if (this.alive) this.send({ type: "worker.start", data: { agent: name, task } })
  }
  /** give a feature to a lead, who hands out the parts; worker.status says how it went */
  startLead(lead: string, task: string) {
    if (this.alive) this.send({ type: "worker.start", data: { lead, task } })
  }
  /** how much this chat's agents may use from now on; without a limit: ask how much they did */
  setBudget(limit?: string) {
    if (this.alive) this.send({ type: "budget.set", data: limit ? { limit } : {} })
  }
  /** follow what is said between the agents on the project that is open, or no longer */
  openTeam(open: boolean) {
    if (this.alive) this.send({ type: "team.open", data: { open } })
  }
  /** say something to icarus, or to an agent on the project by name */
  teamSay(to: string, text: string) {
    if (this.alive) this.send({ type: "team.say", data: { to, text } })
  }
  /** bring this worker's branch into the one the project has checked out */
  land() {
    if (this.alive) this.send({ type: "worker.land", data: {} })
  }
  forget() {
    if (this.alive) this.send({ type: "session.new", data: {} })
    else this.onEvent({ type: "reset" })
  }
  /** leave the session; the Portal and its agent keep running */
  close() {
    this.closing = true
    this.ready = false
    this.queue = []
    const ws = this.ws
    this.ws = null
    try {
      ws?.close(1000, "window closed")
    } catch {}
  }
}

/** For setup: reach the Portal with these choices, see that the session says hello, and leave. */
export async function tryAgent(cfg: Config): Promise<{ ok: boolean; detail: string }> {
  return new Promise((done) => {
    let settled = false
    const finish = (r: { ok: boolean; detail: string }) => {
      if (settled) return
      settled = true
      clearTimeout(timer)
      conn.close()
      done(r)
    }
    const conn = new AgentConnector(cfg, (e) => {
      if (e.type === "ready") finish({ ok: true, detail: "" })
      else if (e.type === "down") finish({ ok: false, detail: e.message })
    })
    const timer = setTimeout(() => finish({ ok: false, detail: "it did not say it was ready within 30 seconds" }), 30_000)
    conn.start()
  })
}

export { tilde }
