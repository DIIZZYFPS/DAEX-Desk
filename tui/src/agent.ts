// The agent connector: runs agent_stdio.py and turns its JSON lines into events.
// The bridge's source is built into the TUI and written next to its state, so a compiled
// binary carries the bridge it was built with; the agent's own modules are found on disk.
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { join, resolve } from "node:path"
import BRIDGE from "../../agent_stdio.py" with { type: "text" }
import { MEMORY_FILE, STATE_DIR, tilde } from "./config"
import type { AgentEvent, Config } from "./engine/app"

const MODULES = ["harness.py", "tools.py", "client.py", "daex.py"]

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

/** the bridge, written out once per version so python can run it */
function bridgeScript(): string {
  const file = join(STATE_DIR, "agent_stdio.py")
  let current = ""
  try {
    current = readFileSync(file, "utf8")
  } catch {}
  if (current !== BRIDGE) {
    mkdirSync(STATE_DIR, { recursive: true, mode: 0o700 })
    writeFileSync(file, BRIDGE, { mode: 0o600 })
  }
  return file
}

type Proc = ReturnType<typeof Bun.spawn>

export class AgentConnector {
  private proc: Proc | null = null
  private ready = false
  private busy = false
  private id = 0
  private queue: string[] = [] // lines sent before the bridge said it was ready
  private stderr: string[] = []
  private fatal = ""

  constructor(
    private cfg: Config,
    private onEvent: (e: AgentEvent) => void,
    private opts: { memory?: string | null } = {},
  ) {}

  get alive() {
    return !!this.proc && this.proc.exitCode === null
  }

  async start() {
    if (this.alive) return
    const home = await locateAgent()
    if (home.problem) return this.onEvent({ type: "down", message: `The agent cannot start: ${home.problem}.` })
    this.ready = false
    this.fatal = ""
    this.stderr = []
    const c = this.cfg, memory = this.opts.memory === undefined ? MEMORY_FILE : this.opts.memory
    const args = [home.python!, "-u", bridgeScript(), "--root", c.root, "--endpoint", c.endpoint, "--budget", String(c.budget), "--max-turns", String(c.maxTurns)]
    if (memory) args.push("--memory", memory)
    const proc = Bun.spawn(args, {
      stdin: "pipe",
      stdout: "pipe",
      stderr: "pipe",
      env: { ...process.env, DAEX_AGENT_DIR: home.dir!, PYTHONDONTWRITEBYTECODE: "1" },
    })
    this.proc = proc
    this.read(proc.stdout as ReadableStream<Uint8Array>, (line) => this.line(line))
    this.read(proc.stderr as ReadableStream<Uint8Array>, (line) => {
      this.stderr.push(line)
      if (this.stderr.length > 20) this.stderr.shift()
    })
    proc.exited.then((code) => {
      if (this.proc !== proc) return // replaced on purpose
      this.proc = null
      const why = this.fatal || this.stderr.filter((l) => l.trim()).at(-1) || `it exited with ${code}`
      const was = this.busy
      this.busy = false
      this.onEvent({ type: "down", message: was ? `The agent stopped while answering: ${why}` : `The agent is not running: ${why}` })
    })
  }

  private async read(stream: ReadableStream<Uint8Array>, each: (line: string) => void) {
    const dec = new TextDecoder()
    let buf = ""
    try {
      for await (const chunk of stream) {
        buf += dec.decode(chunk, { stream: true })
        let i
        while ((i = buf.indexOf("\n")) >= 0) {
          each(buf.slice(0, i))
          buf = buf.slice(i + 1)
        }
      }
    } catch {}
  }

  private line(line: string) {
    let m: any
    try {
      m = JSON.parse(line)
    } catch {
      return
    }
    if (m.type === "fatal") {
      this.fatal = String(m.message)
      return
    }
    if (m.type === "ready") {
      this.ready = true
      for (const q of this.queue.splice(0)) this.write(q)
    }
    if (m.type === "reply" || m.type === "error" || m.type === "stopped") this.busy = false
    this.onEvent(m as AgentEvent)
  }

  private write(s: string) {
    const sink = this.proc?.stdin
    if (!sink || typeof sink === "number") return
    sink.write(s + "\n")
    sink.flush()
  }
  private send(msg: object) {
    const s = JSON.stringify(msg)
    if (this.ready && this.alive) this.write(s)
    else this.queue.push(s)
  }

  async ask(text: string) {
    if (!this.alive) await this.start() // it went down: one try to bring it back
    if (!this.alive) return
    this.busy = true
    this.send({ type: "ask", id: ++this.id, text })
  }
  /** stop the current question; the agent forgets it, as Ctrl-C does in daex.py */
  stop() {
    if (this.busy) this.proc?.kill("SIGINT")
  }
  forget() {
    if (this.alive) this.send({ type: "new" })
    else this.onEvent({ type: "reset" })
  }
  /** after the model, the folder or the limits changed */
  async restart(cfg: Config) {
    this.cfg = cfg
    this.close()
    await this.start()
  }
  close() {
    const p = this.proc
    this.proc = null
    this.ready = false
    this.queue = []
    if (p && p.exitCode === null) {
      try {
        if (p.stdin && typeof p.stdin !== "number") p.stdin.end()
      } catch {}
      p.kill("SIGTERM")
    }
  }
}

/** For setup: start the agent with these choices, see that it says ready, and stop it again. */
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
    }, { memory: null })
    const timer = setTimeout(() => finish({ ok: false, detail: "it did not say it was ready within 15 seconds" }), 15_000)
    conn.start()
  })
}

export { tilde }
