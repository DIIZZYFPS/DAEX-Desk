// The TUI's side of the event protocol: translation, and the real connector, Portal and
// agent end to end against a fake model (no model server needed; python3 and websockets are).
import { afterAll, beforeAll, describe, expect, test } from "bun:test"
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import type { AgentEvent, Config } from "../src/engine/app"
import { decode, encode, toAgentEvent, type Envelope } from "../src/protocol"

const env = (type: string, data: object, id = 1): Envelope => ({
  v: 1, id, ts: "2026-12-16T00:00:00Z", stream: "session:s_1", type, data,
  scope: { conversation: "c_1", visibility: "private" }, actor: { kind: "icarus", name: "Icarus" },
})

describe("translation", () => {
  test("each core event becomes the engine's event", () => {
    expect(toAgentEvent(env("hello", { restored: 4 }))).toEqual({ event: { type: "ready", restored: 4 } })
    const model = { provider: "anthropic", kind: "anthropic", model: "claude-sonnet-5-5", local: false }
    expect(toAgentEvent(env("hello", { restored: 0, model }))).toEqual({ event: { type: "ready", restored: 0, model } })
    const usage = { input: 1200, cached: 900, output: 40 }
    expect(toAgentEvent(env("status", { turn: 1, kind: "context", text: "", context: { tokens: 10, budget: 100, high: 0.8, trims: 0, usage } })))
      .toEqual({ event: { type: "context", tokens: 10, budget: 100, high: 0.8, trims: 0, usage } })
    expect(toAgentEvent(env("approval.request", { id: "a_1", turn: 2, tool: "edit_file", summary: "edit x.py", detail: "-a\n+b", risk: "write", project: "/p", expires: "2026-12-17T00:00:00Z" })))
      .toEqual({ event: { type: "approval", id: "a_1", tool: "edit_file", summary: "edit x.py", detail: "-a\n+b", risk: "write", expires: "2026-12-17T00:00:00Z" } })
    expect(toAgentEvent(env("session.project", { project: "icarus", root: "/p/icarus", by: "agent" })))
      .toEqual({ event: { type: "project", name: "icarus", root: "/p/icarus", by: "agent", projects: undefined } })
    expect(toAgentEvent(env("device.request", { node: "pixel", login: "me@x", address: "100.1.1.1" })))
      .toEqual({ event: { type: "device", node: "pixel", login: "me@x", address: "100.1.1.1" } })
    expect(toAgentEvent(env("device.decision", { node: "pixel", decision: "denied", by: "local" })))
      .toEqual({ event: { type: "deviceDecided", node: "pixel", decision: "denied", by: "local" } })
    expect(toAgentEvent(env("approval.decision", { id: "a_1", turn: 2, decision: "denied", by: "pixel-8" })))
      .toEqual({ event: { type: "decided", id: "a_1", decision: "denied", by: "pixel-8", always: false } })
    expect(toAgentEvent(env("status", { turn: 1, kind: "thinking", text: "thinking" }))).toEqual({ event: { type: "infer" } })
    expect(toAgentEvent(env("status", { turn: 1, kind: "tool", text: "reading a.py", tool: { name: "read_file", args: "{}", output: "x", chars: 1 } })))
      .toEqual({ event: { type: "step", name: "read_file", args: "{}", phrase: "reading a.py", output: "x", chars: 1 } })
    expect(toAgentEvent(env("status", { turn: 1, kind: "context", text: "", context: { tokens: 5, budget: 10, high: 0.8, trims: 0 } })))
      .toEqual({ event: { type: "context", tokens: 5, budget: 10, high: 0.8, trims: 0 } })
    expect(toAgentEvent(env("message.final", { turn: 1, text: "hi", done: true, reason: "answered", turns: 1 })))
      .toEqual({ event: { type: "reply", text: "hi", done: true, reason: "answered", turns: 1 }, ends: true })
    expect(toAgentEvent(env("error", { turn: 1, code: "stopped", message: "" }))).toEqual({ event: { type: "stopped" }, ends: true })
    expect(toAgentEvent(env("error", { turn: 1, code: "model", message: "down" }))).toEqual({ event: { type: "error", message: "down" }, ends: true })
    expect(toAgentEvent(env("team.message", { kind: "done", from: { name: "claude-1", session: "s_2" }, to: { name: "user", session: null }, text: "Fixed.", changes: { files: ["a", "b"] } }, 7)))
      .toEqual({ event: { type: "said", line: { id: 7, at: Date.parse("2026-12-16T00:00:00Z"), kind: "done", from: { name: "claude-1", session: "s_2" }, to: { name: "user", session: null }, text: "Fixed.", files: 2, approval: false } } })
    expect(toAgentEvent(env("session.reset", { conversation: "c_2" }))).toEqual({ event: { type: "reset" } })
  })
  test("fatal, turnless errors and unknown types stay out of the chat", () => {
    expect(toAgentEvent(env("error", { turn: null, code: "fatal", message: "no agent" }))).toEqual({ fatal: "no agent" })
    expect("ignored" in toAgentEvent(env("error", { turn: null, code: "protocol", message: "bad line" }))).toBe(true)
    expect("ignored" in toAgentEvent(env("lead.status", {}))).toBe(true)
  })
  test("decode takes only v1 envelopes; encode writes v1 client events", () => {
    expect(decode("not json")).toBeNull()
    expect(decode(JSON.stringify({ ...env("hello", {}), v: 2 }))).toBeNull()
    expect(decode(JSON.stringify(env("hello", {})))?.type).toBe("hello")
    const line = JSON.parse(encode({ type: "message.user", data: { text: "hi", ref: 3 } }))
    expect(line).toMatchObject({ v: 1, type: "message.user", data: { text: "hi", ref: 3 } })
    expect(line.id).toBeUndefined()
  })
})

describe("connector and Portal", () => {
  // The fake model: each request takes the next scripted answer, after its delay.
  const script: { delay: number; text: string }[] = []
  let server: ReturnType<typeof Bun.serve>
  let dir: string
  let agentMod: typeof import("../src/agent")
  beforeAll(async () => {
    server = Bun.serve({
      port: 0,
      async fetch() {
        const next = script.shift() ?? { delay: 0, text: "(no script)" }
        await Bun.sleep(next.delay)
        return Response.json({
          choices: [{ message: { role: "assistant", content: next.text }, finish_reason: "stop" }],
          usage: { prompt_tokens: 100, completion_tokens: 5 },
        })
      },
    })
    dir = mkdtempSync(join(tmpdir(), "daex-proto-"))
    mkdirSync(join(dir, "project"))
    writeFileSync(join(dir, "project/a.txt"), "hello\n")
    // A Portal of its own: its own port, config and state, started by the connector.
    process.env.XDG_CONFIG_HOME = join(dir, "config")
    process.env.XDG_STATE_HOME = join(dir, "state")
    process.env.DAEX_PORTAL_PORT = String(20_000 + Math.floor(Math.random() * 20_000))
    agentMod = await import("../src/agent")
    // The agent's model is the config's: the Portal reads the file the TUI writes.
    const { saveConfig } = await import("../src/config")
    saveConfig(testConfig(), join(dir, "config/daex/config.json"))
  })
  afterAll(async () => {
    if (agentMod?.startedPortal) {
      try { process.kill(agentMod.startedPortal, "SIGTERM") } catch {}
    }
    server.stop(true)
    for (let i = 0; i < 10; i++) {
      try {
        rmSync(dir, { recursive: true, force: true })
        break
      } catch {
        await Bun.sleep(100)
      }
    }
  })

  function testConfig(): Config {
    return {
      you: "tester", endpoint: `http://127.0.0.1:${server.port}/v1`, model: "fake", provider: "local", kind: "openai",
      root: join(dir, "project"), budget: 16_000, maxTurns: 5, hands: ["read"],
      look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" },
    }
  }

  function connect(session: string | null = null) {
    const seen: AgentEvent[] = []
    const cfg = testConfig()
    const conn = new agentMod.AgentConnector(cfg, (e) => seen.push(e), session)
    const until = async (test: (e: AgentEvent) => boolean, ms = 15_000) => {
      const end = Date.now() + ms
      while (Date.now() < end) {
        const hit = seen.find(test)
        if (hit) return hit
        await Bun.sleep(20)
      }
      throw new Error(`not seen; saw ${JSON.stringify(seen)}`)
    }
    const type = (t: string) => (e: AgentEvent) => e.type === t
    return { conn, seen, until, type }
  }

  test("starts the Portal, then a question and its reply", async () => {
    const { conn, until, type } = connect()
    await conn.start()
    expect(await until(type("ready"))).toMatchObject({ type: "ready", restored: 0, budget: 16_000, project: "project" }) // the open project comes with it
    expect(agentMod.startedPortal).toBeGreaterThan(0)
    script.push({ delay: 0, text: "Hello back." })
    await conn.ask("hi")
    expect(await until(type("reply"))).toMatchObject({ type: "reply", text: "Hello back.", done: true })
    conn.close()
  }, 30_000)

  test("a stop reaches the agent mid-request and the question is forgotten", async () => {
    const { conn, seen, until, type } = connect()
    await conn.start()
    await until(type("ready"))
    script.push({ delay: 4_000, text: "too late" })
    await conn.ask("slow")
    await until(type("infer"))
    const t0 = Date.now()
    conn.stop()
    await until(type("stopped"))
    expect(Date.now() - t0).toBeLessThan(2_000)
    script.push({ delay: 0, text: "next one" })
    await conn.ask("again")
    expect(await until(type("reply"))).toMatchObject({ text: "next one" })
    expect(seen.filter((e) => e.type === "reply")).toHaveLength(1)
    conn.close()
  }, 30_000)

  test("each window has a session of its own; a window that names one follows it: each sees the other's questions", async () => {
    const a = connect()
    await a.conn.start()
    await a.until(a.type("ready"))
    script.push({ delay: 0, text: "only here" })
    await a.conn.ask("a question of its own")
    await a.until(a.type("reply"))
    const [mine] = await agentMod.listSessions()
    expect(mine).toMatchObject({ title: "a question of its own", project: "project" })
    const other = connect()
    await other.conn.start()
    expect(await other.until(other.type("ready"))).toMatchObject({ restored: 0, clear: true, replay: false })
    expect((await agentMod.listSessions())[0]!.id).toBe(mine!.id) // the empty one is not offered
    other.conn.close()
    const b = connect(mine!.id)
    await b.conn.start()
    expect(await b.until(b.type("ready"))).toMatchObject({ clear: true, replay: true })
    await b.until(b.type("caughtUp"))
    expect(b.seen.filter((e) => e.type === "asked" || e.type === "reply")).toMatchObject([{ text: "a question of its own" }, { text: "only here" }])
    a.seen.length = b.seen.length = 0
    script.push({ delay: 0, text: "for both" })
    await b.conn.ask("from the other window")
    expect(await a.until(a.type("asked"))).toEqual({ type: "asked", text: "from the other window" })
    expect(await a.until(a.type("reply"))).toMatchObject({ text: "for both" })
    expect(await b.until(b.type("reply"))).toMatchObject({ text: "for both" })
    expect(b.seen.some((e) => e.type === "asked")).toBe(false) // its own question is not repeated
    a.conn.close()
    b.conn.close()
  }, 30_000)

  test("an answer that finishes while the window is closed is there when its session is opened again", async () => {
    const first = connect()
    await first.conn.start()
    await first.until(first.type("ready"))
    script.push({ delay: 1_500, text: "answered while you were away" })
    await first.conn.ask("take your time")
    await first.until(first.type("infer"))
    first.conn.close() // the window closes mid-answer
    await Bun.sleep(2_500)
    const again = connect((await agentMod.listSessions())[0]!.id)
    await again.conn.start()
    expect(await again.until((e) => e.type === "reply")).toMatchObject({ text: "answered while you were away" })
    again.conn.close()
  }, 30_000)

  test("a session left while answering goes on, and can be gone back to, stopped and deleted", async () => {
    const { conn, seen, until, type } = connect()
    await conn.start()
    await until(type("ready"))
    script.push({ delay: 6_000, text: "too late" })
    await conn.ask("a long job")
    await until(type("infer"))
    await conn.openSession(null) // another, in the same window
    const job = (await agentMod.listSessions()).find((s) => s.title === "a long job")!
    expect(job).toMatchObject({ busy: true, doing: "thinking", waiting: "" })
    seen.length = 0
    await conn.openSession(job.id)
    expect(await until(type("caughtUp"))).toEqual({ type: "caughtUp", busy: true })
    conn.stop()
    await until(type("stopped"))
    seen.length = 0
    conn.deleteSession(job.id)
    await until(type("gone")) // let go, and on in a new one
    expect(await until(type("ready"))).toMatchObject({ clear: true, replay: false })
    expect((await agentMod.listSessions()).some((s) => s.id === job.id)).toBe(false)
    conn.close()
  }, 30_000)

  test("a mode is switched, and going to another session leaves it behind", async () => {
    const { conn, seen, until, type } = connect()
    await conn.start()
    expect(await until(type("ready"))).toMatchObject({ mode: "ask" })
    expect(conn.setMode("auto")).toBe(true)
    expect(await until(type("mode"))).toEqual({ type: "mode", mode: "auto", by: "local" })
    seen.length = 0
    await conn.openSession(null)
    expect(await until(type("ready"))).toMatchObject({ mode: "ask", clear: true, replay: false })
    conn.close()
  }, 30_000)

  test("a question to him on the team chat is answered there and in the chat, and waited for", async () => {
    const a = connect()
    await a.conn.start()
    await a.until(a.type("ready"))
    a.conn.openTeam(true)
    expect(await a.until(a.type("channel"))).toMatchObject({ root: join(dir, "project") })
    script.push({ delay: 300, text: "all is well" })
    a.conn.teamSay("icarus", "how is it going?")
    expect(await a.until(a.type("asked"))).toEqual({ type: "asked", text: "how is it going?", waits: true })
    expect(await a.until(a.type("reply"))).toMatchObject({ text: "all is well" })
    await a.until((e) => e.type === "said" && e.line.kind === "reply" && e.line.text === "all is well")
    a.conn.teamSay("nobody", "hello")
    expect(await a.until(a.type("worker"))).toMatchObject({ state: "failed" })
    a.conn.close()
  }, 30_000)
  test("forget starts a new conversation", async () => {
    const { conn, until, type } = connect()
    await conn.start()
    await until(type("ready"))
    conn.forget()
    expect(await until(type("reset"))).toEqual({ type: "reset" })
    conn.close()
  }, 30_000)
})
