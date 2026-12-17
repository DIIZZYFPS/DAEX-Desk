// The agent connector: follows a session on the Portal (ADR-0003) over its WebSocket, in the
// DAEX event protocol (protocol.ts), and turns its envelopes into the engine's events.
// The Portal is started if it is not running: by its systemd unit when one is installed,
// otherwise as a process of its own, so it outlives this window and answers survive it.
import { spawn } from "node:child_process"
import { existsSync, mkdirSync, openSync, readFileSync } from "node:fs"
import { homedir } from "node:os"
import { join, resolve } from "node:path"
import { configDir, readJson, stateDir, tilde, writeJson } from "./config"
import type { AgentEvent, Config } from "./engine/app"
import { decode, encode, toAgentEvent, TUI_HELLO, type ClientEvent } from "./protocol"

const MODULES = ["harness.py", "tools.py", "client.py", "daex.py", "events.py", "agent_stdio.py", "portal/__main__.py"]
const RETRIES = [500, 1_000, 2_000, 4_000] // reconnecting after a drop, in ms

/** where the Portal listens: DAEX_PORTAL_PORT (tests), else the config's portal.port */
export const portalPort = () =>
  Number(process.env.DAEX_PORTAL_PORT) || Number(readJson<{ portal?: { port?: number } }>(join(configDir(), "config.json"))?.portal?.port) || 8795
const CURSOR_FILE = () => join(stateDir(), "portal-cursor.json")
/** the Portal this window started, if it did (tests stop it) */
export let startedPortal: number | null = null

export interface AgentHome {
  python: string | null
  dir: string | null
  problem: string // "" when it can run
}

/** Python, and a folder holding the agent's modules: DAEX_HOME, this checkout, or ~/Projects/DAEX-Desk. */
export async function locateAgent(): Promise<AgentHome> {
  const python = Bun.which("python3") ?? Bun.which("python")
  const here = resolve(import.meta.dir, "../..") // the repository, when run from source
  const tried = [process.env.DAEX_HOME, here, join(homedir(), "Projects/DAEX-Desk")].filter(Boolean) as string[]
  const dir = tried.find((d) => MODULES.every((m) => existsSync(join(d, m)))) ?? null
  if (!python) return { python, dir, problem: "python3 is not installed" }
  const ok = Bun.spawnSync([python, "-c", "import sys; sys.exit(sys.version_info < (3, 10))"]).exitCode === 0
  if (!ok) return { python, dir, problem: "python 3.10 or newer is needed" }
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
        cwd: home.dir!, detached: true, stdio: ["ignore", out, out],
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

interface Cursor {
  root: string
  session: string
  last: number
}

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

  constructor(
    private cfg: Config,
    private onEvent: (e: AgentEvent) => void,
    private opts: { cursor?: boolean } = {},
  ) {}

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

  private open(port: number, token: string, fresh = false) {
    const ws = new WebSocket(`ws://127.0.0.1:${port}/v1/stream`, { headers: { Authorization: `Bearer ${token}` } } as any)
    this.ws = ws
    this.ready = false
    ws.onopen = () => {
      // Follow where this window left off: the same session, from the last event it saw.
      const saved = this.opts.cursor === false || fresh ? null : readJson<Cursor>(CURSOR_FILE())
      const resume = this.session ? { session: this.session, since: this.lastId }
        : saved && saved.root === this.cfg.root ? { session: saved.session, since: saved.last } : {}
      const c = this.cfg
      this.since = "since" in resume ? resume.since : undefined
      // Resuming follows the conversation as it is, with whatever project is open in it now; a
      // new start names the setup's folder, which the Portal opens in the conversation. The
      // agent's settings are the config's: the Portal reads the file, and follows its changes.
      ws.send(encode({ type: "hello", data: { ...TUI_HELLO, ...("session" in resume ? resume : { root: c.root }) } }))
    }
    ws.onmessage = (m) => this.line(String(m.data))
    ws.onclose = (ev) => {
      if (this.ws !== ws) return // replaced on purpose
      this.ws = null
      this.ready = false
      if (this.closing) return
      if (!this.connection && /no session/.test(ev.reason) && !fresh) return this.open(port, token, true) // the saved session is gone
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
      this.session = d.session
      if (e.stream !== this.stream) this.lastId = 0
      this.stream = e.stream
      // Caught up from `since` (the replay follows), or new here: from the latest event on.
      this.lastId = this.since ?? Number(d.last ?? 0)
      for (const q of this.queue.splice(0)) this.ws?.send(q)
      // with the project open in the session now, which Icarus may have changed while this window was away
      const t = toAgentEvent(e)
      if ("event" in t) this.onEvent(t.event)
      this.saveCursor()
      return
    }
    if (e.id > 0 && e.stream === this.stream) {
      if (e.id <= this.lastId) return // delivered twice
      this.lastId = e.id
    }
    if (e.type === "message.user") {
      if (d.connection === this.connection && this.asked.delete(d.ref)) {
        this.mine.add(d.turn)
        this.current = d.turn
      } else this.onEvent({ type: "asked", text: String(d.text ?? "") })
      return
    }
    const t = toAgentEvent(e)
    if ("fatal" in t) return void this.note(t.fatal)
    if ("ignored" in t) return void (e.type === "error" && this.note(t.ignored))
    if (t.ends && this.mine.delete(d.turn)) this.busy = this.mine.size > 0
    this.onEvent(t.event)
    if (e.type === "message.final" || e.type === "session.reset" || e.type === "error") this.saveCursor()
  }

  private note(line: string) {
    this.notes.push(line)
    if (this.notes.length > 20) this.notes.shift()
  }

  private saveCursor() {
    if (this.opts.cursor === false || !this.session) return
    try {
      writeJson(CURSOR_FILE(), { root: this.cfg.root, session: this.session, last: this.lastId } satisfies Cursor)
    } catch {}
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
  decide(id: string, approve: boolean, always = false) {
    if (this.ready && this.ws?.readyState === WebSocket.OPEN)
      this.ws.send(encode({ type: "approval.decision", data: { id, decision: approve ? "approve" : "deny", ...(always && { always }) } }))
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
  forget() {
    if (this.alive) this.send({ type: "session.new", data: {} })
    else this.onEvent({ type: "reset" })
  }
  /** after the model, the folder or the limits changed */
  async restart(cfg: Config) {
    const folder = cfg.root !== this.cfg.root
    this.cfg = cfg
    this.close()
    if (folder) this.session = "" // another folder is another session
    await this.start()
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
    }, { cursor: false })
    const timer = setTimeout(() => finish({ ok: false, detail: "it did not say it was ready within 30 seconds" }), 30_000)
    conn.start()
  })
}

export { tilde }
