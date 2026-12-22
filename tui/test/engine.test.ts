// The engine without a terminal: frames are read back as text.
import { describe, expect, test } from "bun:test"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createApp, type Config, type Env } from "../src/engine/app"
import { readPng } from "../src/png"

const map = readPng(readFileSync(join(import.meta.dir, "../assets/maps.png")))
const CFG: Config = {
  you: "tester", endpoint: "http://127.0.0.1:9/v1", model: "test-model", provider: "local", kind: "openai", root: "/tmp/project",
  budget: 16_000, maxTurns: 15, hands: ["read"], look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" },
}

function harness(cfg: Config | null, size: [number, number] = [160, 48], link = "", keys: Record<string, boolean> = {}, secrets: string[] = [],
  signIn?: (provider: string) => Promise<{ ok: boolean; email?: string; models?: string[]; problem?: string }>,
  extra: Partial<Env["setup"]> = {}, more: Partial<Env> = {}) {
  let clock = 0
  const asked: string[] = [], calls: string[] = []
  const env: Env = {
    map, size: () => size, aspect: () => 2, now: () => clock, reduced: false, user: "someone", quant: 0xfc, link,
    ask: (t) => asked.push(t), stop: () => calls.push("stop"), forget: () => calls.push("forget"), quit: () => calls.push("quit"),
    decide: (id, approve, always, scope) => calls.push(`decide ${id} ${approve ? "yes" : "no"}${always ? " always" : ""}${scope ? ` ${scope}` : ""}`),
    openProject: (name) => calls.push(`open ${name}`),
    decideDevice: (node, allow, approve) => calls.push(`device ${node} ${allow ? "in" : "out"}${approve ? " approve" : ""}`),
    save: () => calls.push("save"),
    setup: {
      machine: () => ({ minds: [{ name: "m1", where: "llama.cpp on :8080", endpoint: "http://127.0.0.1:8080/v1" }], dirs: [{ path: "/tmp/project", shown: "/tmp/project", kind: "git" }], found: [["model", "m1", 1], ["agent", "ok", 1], ["terminal", "kitty", 1], ["link", "local", 1]], configPath: "~/.config/daex/config.json", keys }),
      detect: () => {}, folder: (p) => p, tilde: (p) => p, hasKey: (ref) => secrets.includes(ref), signIn,
      check: async (i) => ({ ok: true, text: `check ${i}` }), ...extra,
    },
    ...more,
  }
  const app = createApp(env, cfg ? structuredClone(cfg) : null)
  const step = (secs: number, fps = 30) => {
    let o
    for (let i = 0; i < secs * fps; i++) o = app.frame((clock += 1000 / fps))
    return o!
  }
  const text = (o: ReturnType<typeof step>) => {
    const rows: string[] = []
    for (let y = 0; y < o.h; y++) rows.push(String.fromCharCode(...o.ch.slice(y * o.w, (y + 1) * o.w)).trimEnd())
    return rows.join("\n")
  }
  const key = (key: string, mods: object = {}) => app.press({ key, ...mods })
  const type = (s: string) => [...s].forEach((c) => key(c))
  return { app, step, text, key, type, asked, calls }
}

describe("arrival", () => {
  test("the intro draws him, then the prompt appears, and a key skips it without typing", () => {
    const h = harness(CFG)
    h.app.recall(null)
    const early = h.text(h.step(0.5))
    expect(early).not.toContain("ask about")
    expect(early).toMatch(/[⠁-⣿]/) // dots
    h.key("x")
    const after = h.text(h.step(0.2))
    expect(after).toContain("I have you, tester. I can read project, and nothing else.")
    expect(after).not.toContain("› x")
  })

  test("a return within 15 minutes skips the intro and restores the draft", () => {
    const h = harness(CFG)
    h.app.recall({ at: Date.now() - 60_000, draft: "half a question", history: [], scroll: 0, started: false, raw: false, mono: false })
    expect(h.text(h.step(0.3))).toContain("half a question")
  })
})

describe("approvals", () => {
  test("a request waits in the chat, Alt keys answer it, and the outcome is said", () => {
    const h = harness({ ...CFG, hands: ["read", "write"] })
    h.app.recall(null)
    h.step(5)
    h.type("make out.txt")
    h.key("Enter")
    h.app.onAgent({ type: "ready", restored: 0 })
    h.app.onAgent({ type: "approval", id: "a_1", tool: "write_file", summary: "create out.txt (2 chars)", detail: "hi", risk: "write", expires: "2026-12-17T00:00:00Z" })
    let s = h.text(h.step(0.5))
    expect(s).toContain("ICARUS ASKS")
    expect(s).toContain("Write: create out.txt (2 chars)")
    expect(s).toContain("Alt+A  always allow this")
    h.type("y") // typing is typing, not an answer
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual([])
    h.key("y", { altKey: true })
    expect(h.calls).toContain("decide a_1 yes")
    h.app.onAgent({ type: "decided", id: "a_1", decision: "approved", by: "pixel-8", always: false })
    s = h.text(h.step(0.5))
    expect(s).toContain("Approved on pixel-8: create out.txt (2 chars)")
    expect(s).not.toContain("ICARUS ASKS") // settled: the card is gone
    h.key("n", { altKey: true }) // nothing waits now
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual(["decide a_1 yes"])
  })

  test("all of a kind can be allowed, for one agent or the team", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    const ask = { type: "approval", id: "a_k", tool: "run_command", summary: "run `python3 -c 1`", detail: "$ python3 -c 1", risk: "execute", expires: "", kinds: "scripts written inside a command" } as const
    h.app.onAgent(ask)
    let s = h.text(h.step(0.5))
    expect(s).toContain("Or all scripts written inside a command:")
    expect(s).toContain("Alt+K")
    expect(s).not.toContain("Alt+W") // his own request: there is no team to speak of
    h.key("w", { altKey: true })
    h.key("k", { altKey: true })
    h.app.onAgent({ type: "decided", id: "a_k", decision: "approved", by: "local", always: false, granted: { scope: "agent", label: "scripts" } })
    h.app.onAgent({ ...ask, id: "a_t", worker: { session: "s_w", name: "claude-1", title: "Claude Code" } })
    s = h.text(h.step(0.5))
    expect(s).toContain("from Claude Code")
    expect(s).toContain("from the whole team")
    h.key("w", { altKey: true })
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual(["decide a_k yes agent", "decide a_t yes team"])
    h.app.onAgent({ type: "decided", id: "a_t", decision: "approved", by: "local", always: false, granted: { scope: "team", label: "scripts" } })
    expect(h.text(h.step(0.5))).toContain("Also scripts, from the whole team, until the mode is switched.")
  })

  test("one answer does for what the card lists, and for nothing else", () => {
    const h = harness(CFG, [160, 60])
    h.app.recall(null)
    h.step(5)
    const ask = (id: string, summary: string, more = {}) =>
      h.app.onAgent({ type: "approval", id, tool: "run_command", summary, detail: "$ x", risk: "execute", expires: "", kinds: "commands that use the internet", worker: { session: `s_${id}`, name: `daex-${id}`, title: "DAEX" }, ...more })
    ask("a", "run `curl x`")
    expect(h.text(h.step(0.2))).not.toContain("Alt+R")
    ask("b", "run `curl y`")
    ask("c", "run `rm -rf z`", { kinds: undefined, risk: "sensitive" })
    ask("d", "run `a very long one…`")
    ask("e", "edit q.txt", { tool: "edit_file", kinds: "changes to project files" })
    const s = h.text(h.step(0.2))
    expect(s).toContain("The same from one more, and 3 other requests after this:")
    expect(s).toContain("DAEX: run `curl y`")
    expect(s).toContain("do all 2 listed")
    ask("f", "run `curl late`") // not on the card yet when the key is pressed
    h.key("r", { altKey: true })
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual(["decide a yes", "decide b yes"])
    h.key("r", { altKey: true })
    expect(h.calls.filter((c) => c.startsWith("decide")).length).toBe(2)
  })

  test("a used-up budget asks in its own words, and cannot be allowed for always", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "approval", id: "b", tool: "budget", summary: "let your agents go on: they have used 2h of 2h", detail: "used so far: 2h", risk: "execute", expires: "" })
    const s = h.text(h.step(0.2))
    expect(s).toContain("THE BUDGET IS USED UP")
    expect(s).toContain("go on")
    expect(s).not.toContain("always allow")
    h.key("a", { altKey: true })
    expect(h.calls.some((c) => c.startsWith("decide"))).toBe(false)
    h.key("y", { altKey: true })
    expect(h.calls).toContain("decide b yes")
  })

  test("a lead's agents are listed under it, and /lead and /budget are sent on", () => {
    const sent: string[] = []
    const h = harness(CFG, [160, 60], undefined, undefined, undefined, undefined, undefined, {
      openSession: () => {}, startLead: (lead, task) => sent.push(`${lead}: ${task}`), setBudget: (limit) => sent.push(`budget ${limit}`) })
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "ready", restored: 1, session: "s_1", project: "p", root: "/p", projects: [] })
    const s = (id: string, title: string, more = {}) => ({ id, title, project: "p", active: Date.now(), busy: false, doing: "", waiting: "", ...more })
    h.app.onSessions([s("s_3", "the tables", { agent: "daex", parent: "s_2", name: "daex-1", busy: true, doing: "reading" }), s("s_1", "the chat", { used: "2 turns", budget: "2 turns of 9 turns" }),
      s("s_2", "the feature", { agent: "lead", role: "lead", parent: "s_1", name: "backend" })])
    h.key("s", { altKey: true })
    const rows = h.text(h.step(0.5)).split("\n"), at = (t: string) => rows.findIndex((r) => r.includes(t)), col = (t: string) => rows[at(t)]!.indexOf(t)
    expect(at("the chat")).toBeLessThan(at("the feature"))
    expect(at("the feature")).toBeLessThan(at("the tables"))
    expect([col("the feature") - col("the chat"), col("the tables") - col("the feature")]).toEqual([2, 2])
    h.key("s", { altKey: true })
    for (const line of ["/lead backend build it all", "/budget 2h, 500k tokens", "/budget"]) (h.type(line), h.key("Enter"))
    expect(sent).toEqual(["backend: build it all", "budget 2h, 500k tokens", "budget undefined"])
  })

  test("on a Mac the card shows Option keys, and takes what they type", () => {
    const h = harness(CFG, undefined, undefined, undefined, undefined, undefined, undefined, { keys: { mac: true, symbols: true } })
    h.app.recall(null)
    h.step(5)
    const ask = { type: "approval", tool: "run_command", summary: "run `ls`", detail: "$ ls", risk: "execute", expires: "" } as const
    h.app.onAgent({ ...ask, id: "a_1" })
    const s = h.text(h.step(0.5))
    expect(s).toContain("⌥Y  do it")
    expect(s).toContain("⌥X  don't")
    expect(s).not.toContain("Alt+")
    h.type("sm")
    h.type("å") // a letter in a word is not "always"
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual([])
    expect(h.text(h.step(0.2))).toContain("små")
    h.type("≈")
    h.type("¥")
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual(["decide a_1 no", "decide a_1 yes"])
    h.app.onAgent({ type: "decided", id: "a_1", decision: "approved", by: "local", always: false })
    h.type("¥") // nothing asks: it is the symbol
    expect(h.text(h.step(0.2))).toContain("små¥")
  })

  test("a sensitive request cannot be allowed for always", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "approval", id: "a_2", tool: "run_command", summary: "run `git push`", detail: "$ git push", risk: "sensitive", expires: "" })
    const s = h.text(h.step(0.5))
    expect(s).toContain("ICARUS ASKS · SENSITIVE")
    expect(s).not.toContain("always allow")
    h.key("a", { altKey: true })
    expect(h.calls.filter((c) => c.startsWith("decide"))).toEqual([])
  })
})

describe("projects", () => {
  const PROJECTS = [{ name: "daex-desk", root: "/tmp/project" }, { name: "icarus", root: "/tmp/icarus" }]

  test("with none open it says so, and /project completes names and opens one", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.app.onAgent({ type: "ready", restored: 0, project: null, root: null, projects: PROJECTS })
    h.key("x")
    let s = h.text(h.step(0.5))
    expect(s).toContain("No project is open: ask about anything,")
    expect(s).toContain("or /project opens one.")
    h.type("/project ic")
    s = h.text(h.step(0.2))
    expect(s).toContain("/project icarus")
    expect(s).not.toContain("/project daex-desk")
    h.key("Enter") // takes the suggestion and runs it
    expect(h.calls).toContain("open icarus")
    h.type("/project nope")
    h.key("Enter")
    expect(h.text(h.step(0.2))).toContain("No project called nope")
  })

  test("a project opened elsewhere is said in the chat and named in the status", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("hello")
    h.key("Enter")
    h.app.onAgent({ type: "ready", restored: 0, project: "daex-desk", root: "/tmp/project", projects: PROJECTS })
    h.app.onAgent({ type: "project", name: "icarus", root: "/tmp/icarus", by: "pixel-8" })
    let s = h.text(h.step(0.5))
    expect(s).toContain("Pixel-8 opened icarus, putting daex-desk away.")
    expect(s).toContain("/tmp/icarus")
    h.app.onAgent({ type: "project", name: null, root: null, by: "agent" })
    s = h.text(h.step(0.5))
    expect(s).toContain("Icarus put icarus away. No project is open.")
    expect(s).toContain("no project open")
  })
})

describe("permission modes", () => {
  const HANDS = { ...CFG, hands: ["read", "write", "run"] }
  test("Shift+Tab goes round them, /mode names one, and the prompt says which it is", () => {
    const h = harness(HANDS, undefined, undefined, undefined, undefined, undefined, undefined, { setMode: (m) => (h.calls.push(`mode ${m}`), true) })
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "ready", restored: 0, mode: "ask" })
    h.type("hi")
    h.key("Enter")
    expect(h.text(h.step(0.5))).toContain("changes, runs · asks first")
    h.key("Tab", { shiftKey: true })
    expect(h.calls).toContain("mode auto")
    h.app.onAgent({ type: "mode", mode: "auto", by: "local" })
    expect(h.text(h.step(0.5))).toContain("changes, runs · auto")
    h.type("/mode re")
    h.key("Enter")
    expect(h.calls).toContain("mode read")
    h.app.onAgent({ type: "mode", mode: "read", by: "pixel-8" })
    const s = h.text(h.step(0.5))
    expect(s).toContain("read only for now")
    expect(s).toContain("Pixel-8 switched to read only.")
  })
  test("a mode cannot give what setup did not", () => {
    const h = harness(CFG, undefined, undefined, undefined, undefined, undefined, undefined, { setMode: (m) => (h.calls.push(`mode ${m}`), true) })
    h.app.recall(null)
    h.step(5)
    h.key("Tab", { shiftKey: true })
    expect(h.calls).toEqual([])
    expect(h.text(h.step(0.2))).toContain("only given reading")
  })
})

describe("sessions", () => {
  const one = (id: string, title: string, more = {}) => ({ id, title, project: "daex-desk", active: Date.now() - 120_000, busy: false, doing: "", waiting: "", ...more })
  const open = (size: [number, number] = [160, 48]) => {
    let bells = 0
    const h = harness(CFG, size, undefined, undefined, undefined, undefined, undefined,
      { openSession: (id) => h.calls.push(`session ${id}`), deleteSession: (id) => h.calls.push(`delete ${id}`), bell: () => bells++ })
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "ready", restored: 0, session: "s_me", project: "daex-desk", root: "/tmp/project", projects: [] })
    h.type("something else")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "Yes.", done: true, reason: "answered", turns: 1 })
    return { ...h, bells: () => bells }
  }

  test("the panel puts those at work first, typing narrows it, Enter shows one's past without ringing", () => {
    const h = open()
    h.app.onSessions([one("s_me", "something else"), one("s_1", "fix the gate"), one("s_2", "draw wings", { project: "icarus", busy: true, doing: "reading art.ts" })])
    h.key("s", { altKey: true })
    let s = h.text(h.step(0.3))
    expect(s).toContain("SESSIONS")
    expect(s).toContain("1 working")
    expect(s).toContain("reading art.ts")
    expect(s.indexOf("draw wings")).toBeLessThan(s.indexOf("fix the gate"))
    expect(s).toContain("here · daex-desk · 2 min ago")
    h.type("wing") // goes to the panel, not the prompt
    s = h.text(h.step(0.2))
    expect(s).not.toContain("fix the gate")
    h.key("Enter")
    expect(h.calls).toEqual(["session s_2"])
    expect(h.app.log).toEqual([]) // the other session's words are gone
    h.app.onAgent({ type: "ready", restored: 2, session: "s_2", clear: true, replay: true, project: "icarus", root: "/tmp/icarus", projects: [] })
    h.app.onAgent({ type: "project", name: "daex-desk", root: "/tmp/project", by: "agent" }) // open then, not now
    h.app.onAgent({ type: "asked", text: "draw wings" })
    h.app.onAgent({ type: "approval", id: "a_1", tool: "write_file", summary: "create w", detail: "x", risk: "write", expires: "" })
    h.app.onAgent({ type: "decided", id: "a_1", decision: "approved", by: "local", always: false })
    h.app.onAgent({ type: "reply", text: "Drawn.", done: true, reason: "answered", turns: 1 })
    h.app.onAgent({ type: "asked", text: "and the tail" })
    h.app.onAgent({ type: "caughtUp", busy: true })
    s = h.text(h.step(0.5))
    expect(s).toContain("Drawn.")
    expect(s).toContain("SESSIONS") // it stays beside the chat, where there is room
    expect(h.bells()).toBe(0)
    expect(h.app.busy).toBe(true) // it was still at it
    h.key("Escape")
    expect(h.calls).toContain("stop")
  })
  test("Delete asks once more, any other key keeps it, and erasing this one starts another", () => {
    const h = open()
    h.app.onSessions([one("s_me", "something else"), one("s_1", "fix the gate"), one("s_2", "draw wings")])
    h.key("s", { altKey: true })
    h.key("Delete")
    expect(h.text(h.step(0.2))).toContain("Erase it? Delete again")
    h.key("Escape")
    h.key("Delete")
    expect(h.calls).toEqual([])
    h.key("Delete")
    expect(h.calls).toEqual(["delete s_1"])
    let s = h.text(h.step(0.2))
    expect(s).not.toMatch(/  fix the gate/)
    h.type("something")
    h.key("d", { altKey: true })
    h.key("d", { altKey: true })
    expect(h.calls).toEqual(["delete s_1", "session null", "delete s_me"])
  })
  test("one working elsewhere shows in the side panel, and says when it needs you or is done", () => {
    const h = open()
    h.app.onSessions([one("s_1", "fix the gate", { busy: true, doing: "running tests" })])
    let s = h.text(h.step(0.3))
    expect(s).toContain("Active agents")
    expect(s).toContain("running tests")
    expect(h.bells()).toBe(0)
    h.app.onSessions([one("s_1", "fix the gate", { busy: true, waiting: "run `git push`" })])
    s = h.text(h.step(0.3))
    expect(s).toContain("needs you: run `git push`")
    expect(s).toContain("“fix the gate” needs you: Alt+S")
    h.app.onSessions([one("s_1", "fix the gate")])
    expect(h.text(h.step(0.3))).toContain("“fix the gate” has finished: Alt+S")
    expect(h.bells()).toBe(2)
  })
  test("an agent that waits for you asks in the chat it was started from, and can be opened from there", () => {
    const h = open(), worker = { session: "s_w", name: "claude-1a2b", title: "Claude Code" }
    const ask = { type: "approval", id: "a_w", tool: "run_command", summary: "run npm test", detail: "npm test", risk: "execute", expires: "", worker } as const
    h.app.onAgent(ask)
    let s = h.text(h.step(0.3))
    expect(s).toContain("CLAUDE CODE ASKS")
    expect(s).toContain("Run: npm test")
    h.app.onSessions([one("s_w", "fix it", { busy: true, waiting: "run npm test", agent: "claude", parent: "s_me", name: "claude-1a2b" })])
    expect(h.bells()).toBe(1) // the card has said it
    h.key("y", { altKey: true })
    expect(h.calls).toContain("decide a_w yes")
    h.app.onAgent({ type: "decided", id: "a_w", decision: "approved", by: "local", always: false })
    expect(h.text(h.step(0.3))).toContain("Approved for Claude Code: run npm test")
    // answered elsewhere while this window was away: what still waits is sent again after the hello
    h.app.onAgent(ask)
    h.app.onAgent({ type: "ready", restored: 2, session: "s_me", project: "daex-desk", root: "/tmp/project", projects: [] })
    expect(h.text(h.step(0.3))).not.toContain("ASKS")
    h.app.onAgent(ask)
    h.key("o", { altKey: true })
    expect(h.calls).toContain("session s_w")
  })
  test("the team chat: who said what to whom, who is on it, and words for one of them", () => {
    for (const size of [[160, 48], [90, 40]] as [number, number][]) {
      const calls: string[] = []
      const h = harness(CFG, size, undefined, undefined, undefined, undefined, undefined,
        { openSession: (id) => calls.push(`session ${id}`), openTeam: (on) => calls.push(`team ${on}`), teamSay: (to, text) => calls.push(`${to}: ${text}`) })
      h.app.recall(null)
      h.step(5)
      h.app.onAgent({ type: "ready", restored: 0, session: "s_me", project: "daex-desk", root: "/tmp/project", projects: [] })
      h.app.onSessions([one("s_w", "fix the gate", { busy: true, doing: "reading gate.py", agent: "claude", parent: "s_me", name: "claude-1a2b", root: "/tmp/project" }),
        one("s_x", "elsewhere", { agent: "codex", parent: "s_o", name: "codex-9f", root: "/tmp/other" })])
      h.key("g", { altKey: true })
      expect(calls).toEqual(["team true"])
      h.app.onAgent({ type: "channel", root: "/tmp/project" })
      const me = { name: "icarus", session: "s_me" }, w = { name: "claude-1a2b", session: "s_w" }
      const said = (id: number, kind: string, from: object, to: object, text: string, more = {}) => h.app.onAgent({ type: "said", line: { id, at: Date.now(), kind, from, to, text, files: 0, approval: false, ...more } as any })
      said(1, "handoff", me, w, "fix the gate")
      said(2, "ask", w, me, "which port?")
      said(2, "ask", w, me, "which port?") // sent again
      said(3, "done", w, me, "Fixed.", { files: 2 })
      let s = h.text(h.step(0.4))
      expect(s).toContain("Icarus gives fix the gate a task")
      expect(s.match(/fix the gate asks Icarus/g)).toHaveLength(1)
      expect(s).toContain("fix the gate tells Icarus it is done")
      expect(s).toContain("2 files changed in its copy")
      expect(s).not.toContain("codex-9f") // on another project
      if (size[0] > 120) {
        expect(s).toContain("reading gate.py")
        const side = s.split("\n").map((r) => r.slice(size[0] - 42)), at = side.findIndex((r) => r.includes("fix the gate"))
        expect(side[at + 1]).toContain("claude-1a2b") // the title heads it, and under it what @ calls it
      }
      h.type("@cl")
      expect(h.text(h.step(0.2))).toContain("@claude-1a2b")
      h.key("Tab")
      h.type("use 81")
      expect(h.text(h.step(0.2))).toContain("to claude-1a2b")
      h.key("Enter")
      h.type("how is it going?")
      h.key("Enter")
      expect(calls.slice(1)).toEqual(["claude-1a2b: use 81", "icarus: how is it going?"])
      const rows = h.text(h.step(0.2)).split("\n"), y = rows.findIndex((r) => r.includes("fix the gate asks Icarus"))
      h.app.click(rows[y]!.indexOf("fix the gate") + 1, y) // a name opens its session
      expect(calls.slice(3)).toEqual(["team false", "session s_w"])
    }
  })
  test("the team chat: agents with the same task, and one whose session is gone, go by their names", () => {
    const h = harness(CFG, [160, 48], undefined, undefined, undefined, undefined, undefined, { openTeam: () => {}, openSession: () => {} })
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "ready", restored: 0, session: "s_me", project: "p", root: "/tmp/p", projects: [] })
    const w = (id: string, name: string, title: string) => one(id, title, { agent: "claude", parent: "s_me", name, root: "/tmp/p" })
    h.app.onSessions([w("s_a", "claude-aa", "same"), w("s_b", "claude-bb", "same"), w("s_c", "claude-cc", "a task with far more words than a heading has room for")])
    h.key("g", { altKey: true })
    ;["aa", "cc", "gone"].forEach((n, i) => h.app.onAgent({ type: "said", line: { id: i + 1, at: Date.now(), kind: "done", from: { name: `claude-${n}`, session: `s_${n[0]}`.replace("s_g", "s_gone") }, to: { name: "icarus", session: "s_me" }, text: "ok", files: 0, approval: false } }))
    const s = h.text(h.step(0.4))
    expect(s).toContain("claude-aa tells Icarus")
    expect(s).toContain("claude-gone tells Icarus")
    expect(s).toContain("a task with far more words than… tells Icarus")
  })
  test("the team chat needs a project, and Esc leaves it", () => {
    const calls: string[] = []
    const h = harness(CFG, undefined, undefined, undefined, undefined, undefined, undefined, { openTeam: (on) => calls.push(`team ${on}`) })
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "ready", restored: 0, session: "s_me", project: null, root: null, projects: [] })
    h.type("/team")
    h.key("Enter")
    expect(h.text(h.step(0.2))).toContain("Open a project first")
    h.app.onAgent({ type: "project", name: "p", root: "/tmp/p", by: "local" })
    h.key("g", { altKey: true })
    expect(h.text(h.step(0.3))).toContain("Nothing was said on this project yet")
    h.key("Escape")
    expect(calls).toEqual(["team true", "team false"])
    expect(h.text(h.step(0.3))).not.toContain("Nothing was said")
  })
  test("a report from an agent is a turn of his own: shown, waited for, and stopped like any", () => {
    const h = open()
    h.app.onAgent({ type: "report", from: [{ title: "Antigravity", name: "antigravity-1", kind: "done", text: "" }, { title: "Codex", name: "codex-2", kind: "blocked", text: "" }] })
    const s = h.text(h.step(0.3))
    expect(s).toContain("Antigravity is done (antigravity-1).")
    expect(s).toContain("Codex could not finish (codex-2).")
    expect(h.app.busy).toBe(true)
    h.key("Escape")
    expect(h.calls).toContain("stop")
    h.app.onAgent({ type: "reply", text: "The gate is fixed.", done: true, reason: "answered", turns: 1, more: true })
    expect(h.app.busy).toBe(true) // a question asked meanwhile is next
    h.app.onAgent({ type: "reply", text: "Yes.", done: true, reason: "answered", turns: 1 })
    expect(h.app.busy).toBe(false)
  })
  test("/exit is not kept as a draft for the next window, and an unsent line is", () => {
    for (const [line, kept] of [["/exit", ""], ["/quit", ""], ["half a thought", "half a thought"]] as const) {
      const h = harness(CFG)
      h.app.recall(null)
      h.step(5)
      h.type(line)
      if (!kept) h.key("Enter"), expect(h.calls).toEqual(["quit"])
      expect(h.app.remember().draft).toBe(kept)
    }
  })
  test("a window shows the folder it was started in, not the config's, and new sessions start there", () => {
    const h = harness(CFG, undefined, undefined, undefined, undefined, undefined, undefined, { folder: () => "", openSession: (id, root) => h.calls.push(`session ${id} [${root}]`) })
    h.app.recall(null)
    h.step(5)
    expect(h.text(h.step(0.2))).toContain("No project is open")
    h.type("/new")
    h.key("Enter")
    expect(h.calls).toEqual(["session null []"])
  })
  test("another agent: a task handed over, listed under this session, and shown by its own name", () => {
    const h = harness(CFG, undefined, undefined, undefined, undefined, undefined, undefined,
      { openSession: (id) => h.calls.push(`session ${id}`), startWorker: (n, t) => h.calls.push(`start ${n}: ${t}`), land: () => h.calls.push("land"), setMode: (m) => (h.calls.push(`mode ${m}`), true) })
    h.app.recall(null)
    h.step(5)
    const agents = [{ name: "antigravity", title: "Antigravity", installed: true }, { name: "codex", title: "Codex", installed: false }]
    h.app.onAgent({ type: "ready", restored: 0, session: "s_me", project: "p", root: "/tmp/p", projects: [], agents })
    h.type("/land")
    h.key("Enter")
    h.type("/agent ")
    let s = h.text(h.step(0.2))
    expect(s).toContain("/agent antigravity")
    expect(s).not.toContain("/agent codex") // not installed
    h.key("Tab")
    h.type("fix the gate: all of it")
    h.key("Enter")
    expect(h.calls).toEqual(["start antigravity: fix the gate: all of it"])
    h.app.onAgent({ type: "worker", session: "s_w", state: "working", text: "Antigravity is on it: fix the gate" })
    h.app.onSessions([one("s_x", "unrelated", { busy: true }), one("s_w", "fix the gate", { busy: true, doing: "editing gate.py", agent: "antigravity", parent: "s_me" }), one("s_me", "the plan", { busy: true })])
    h.key("s", { altKey: true })
    s = h.text(h.step(0.3))
    expect(s).toContain("Antigravity is on it")
    expect(s).toContain("antigravity · editing gate.py")
    const row = (t: string) => s.split("\n").findIndex((l) => l.slice(118).includes(t)), col = (t: string) => s.split("\n")[row(t)]!.lastIndexOf(t)
    expect(row("fix the gate")).toBe(row("the plan") + 2) // right under the one it came from
    expect(col("fix the gate")).toBe(col("the plan") + 2)
    h.type("antigrav")
    h.key("Enter")
    expect(h.calls.at(-1)).toBe("session s_w")
    h.app.onAgent({ type: "ready", restored: 0, session: "s_w", clear: true, replay: true, project: "p", root: "/tmp/p", projects: [], agents, who: { name: "antigravity", title: "Antigravity", model: "gemini-4-neon" } })
    h.app.onAgent({ type: "asked", text: "fix the gate" })
    h.app.onAgent({ type: "step", name: "note", args: "", phrase: "Reading the gate first.", output: "", chars: 0 })
    h.app.onAgent({ type: "approval", id: "a_1", tool: "run_command", summary: "run `make test`", detail: "$ make test", risk: "execute", expires: "" })
    h.app.onAgent({ type: "caughtUp", busy: true })
    s = h.text(h.step(0.5))
    expect(s).toContain("ANTIGRAVITY ASKS")
    expect(s).toContain("gemini-4-neon")
    expect(s).not.toContain("ICARUS")
    h.key("Tab", { shiftKey: true }) // it has a mode, though Icarus was only given reading
    expect(h.calls.at(-1)).toBe("mode auto")
    h.app.onAgent({ type: "reply", text: "Fixed.", done: true, reason: "end_turn", turns: 1 })
    h.type("/land")
    h.key("Enter")
    expect(h.calls.at(-1)).toBe("land")
  })
  test("when he only hands work out, that is what the window says, and the mode still switches", () => {
    const h = harness({ ...CFG, hands: ["read", "write", "run"] }, undefined, undefined, undefined, undefined, undefined, undefined, { setMode: (m) => (h.calls.push(`mode ${m}`), true) })
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "ready", restored: 0, session: "s_me", hands: ["read"], mode: "ask", project: "p", root: "/tmp/p", projects: [], agents: [{ name: "daex", title: "DAEX", installed: true }] })
    h.app.onAgent({ type: "reply", text: "Yes.", done: true, reason: "answered", turns: 1 })
    const s = h.text(h.step(0.4))
    expect(s).toContain("hands out · asks first")
    expect(s).not.toContain("changes files")
    h.key("Tab", { shiftKey: true })
    expect(h.calls).toContain("mode auto")
  })
  test("an agent's session leads back to its chat, which stays above it in the list while it works", () => {
    const h = open(), agent = { agent: "antigravity", parent: "s_me" }
    const list = (busy: boolean) => h.app.onSessions([one("s_w", "fix the gate", { ...agent, busy }), one("s_o", "older"), one("s_me", "something else")])
    const visit = () => {
      h.app.onAgent({ type: "ready", restored: 0, session: "s_w", parent: "s_me", clear: true, replay: true, project: "p", root: "/tmp/p", projects: [], who: { name: "antigravity", title: "Antigravity" } })
      h.app.onAgent({ type: "asked", text: "fix the gate" })
      h.app.onAgent({ type: "caughtUp", busy: false })
    }
    h.key("b", { altKey: true }) // his own chat: nowhere to go
    expect(h.calls).toEqual([])
    list(true)
    h.key("s", { altKey: true })
    h.key("Enter") // the agent
    expect(h.calls.at(-1)).toBe("session s_w")
    visit()
    const s = h.text(h.step(0.4)), row = (t: string) => s.split("\n").findIndex((l) => l.slice(118).includes(t))
    expect(row("something else")).toBeGreaterThan(row("Active")) // idle itself, yet with its agent
    expect(row("fix the gate")).toBe(row("something else") + 2)
    expect(row("Earlier")).toBeGreaterThan(row("fix the gate"))
    expect(s).toContain("← something else  Alt+B")
    const back = () => expect(h.calls.at(-1)).toBe("session s_me")
    h.key("b", { altKey: true }), back()
    visit(), h.step(0.2), h.calls.push("-"), h.key("Escape"), back()
    visit(), h.step(0.2), h.calls.push("-"), h.type("/back"), h.key("Enter"), back()
    visit(), h.step(0.2), h.calls.push("-"), h.key("s", { altKey: true }), h.key("s", { altKey: true }), h.key("Enter")
    if (h.calls.at(-1) === "-") h.key("s", { altKey: true }), h.key("Enter") // it was open: that hid it
    back()
    visit()
    const rows = h.text(h.step(0.2)).split("\n"), y = rows.findIndex((l) => l.includes("← something else"))
    h.calls.push("-"), h.app.click(rows[y]!.indexOf("←") + 3, y), back()
    visit()
    h.app.onSessions([one("s_w", "fix the gate", agent)]) // the chat was erased
    h.calls.push("-"), h.key("b", { altKey: true })
    expect(h.calls.at(-1)).toBe("-")
    expect(h.text(h.step(0.2))).toContain("is gone")
  })
  test("many sessions scroll with the choice, on a small window too, and Esc gives the keys back", () => {
    const h = open([80, 24])
    h.app.onSessions(Array.from({ length: 60 }, (_, i) => one(`s_${i}`, `task number ${i}.`)))
    h.type("/resume")
    h.key("Enter")
    expect(h.text(h.step(0.3))).toContain("more")
    for (let i = 0; i < 70; i++) h.key("ArrowDown")
    expect(h.text(h.step(0.3))).toContain("task number 59.")
    h.key("Escape")
    h.type("typed")
    const s = h.text(h.step(0.3))
    expect(s).not.toContain("SESSIONS")
    expect(s).toContain("typed")
  })
  test("/new starts another and keeps this one", () => {
    const h = harness(CFG, undefined, undefined, undefined, undefined, undefined, undefined, { openSession: (id, root) => h.calls.push(`session ${id} ${root}`) })
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "ready", restored: 0, project: "icarus", root: "/tmp/icarus", projects: [] })
    h.type("/new")
    h.key("Enter")
    expect(h.calls).toEqual(["session null /tmp/icarus"]) // with the same project open
  })
})

describe("devices", () => {
  test("a device asking to connect is a card; Alt keys let it in or turn it away", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "ready", restored: 0 })
    h.app.onAgent({ type: "device", node: "pixel-8", login: "me@github", address: "100.1.2.3" })
    h.app.onAgent({ type: "device", node: "pixel-8", login: "me@github", address: "100.1.2.3" }) // replayed: one card
    let s = h.text(h.step(0.5))
    expect(s).toContain("A DEVICE ASKS")
    expect(s).toContain("pixel-8 wants to connect")
    expect(s).toContain("Tailscale user me@github")
    h.key("a", { altKey: true })
    expect(h.calls).toContain("device pixel-8 in approve")
    h.app.onAgent({ type: "deviceDecided", node: "pixel-8", decision: "allowed", by: "local" })
    s = h.text(h.step(0.5))
    expect(s).not.toContain("A DEVICE ASKS")
    expect(s).toContain("pixel-8 may connect now.")
  })
})

describe("chat", () => {
  test("only speech enters; work is one line that folds into a count", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("what does harness.py do?")
    h.key("Enter")
    h.key("f", { altKey: true }) // beside him, not the chat
    expect(h.asked).toEqual(["what does harness.py do?"])
    h.app.onAgent({ type: "ready", restored: 0 })
    h.app.onAgent({ type: "step", name: "read_file", args: '{"path":"harness.py"}', phrase: "reading harness.py", output: "x", chars: 1 })
    h.app.onAgent({ type: "step", name: "search", args: '{"pattern":"Agent"}', phrase: "searching for “Agent”", output: "y", chars: 1 })
    let s = h.text(h.step(0.5))
    expect(s).toContain("searching for “Agent”")
    expect(s).not.toContain("reading harness.py") // replaced, not stacked
    h.app.onAgent({ type: "reply", text: "It runs the loop.\nLine two\nLine three\nLine four\nLine five", done: true, reason: "answered", turns: 3 })
    s = h.text(h.step(0.5))
    expect(s).toContain("It runs the loop.")
    expect(s).toContain("Line five") // the latest reply is shown whole
    expect(s).toContain("2 steps")
    expect(s).not.toContain("more lines")
    expect(s).not.toContain("searching for")
    // a newer reply folds the earlier one to three lines
    h.type("and then?")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: Array.from({ length: 15 }, (_, i) => `Row ${i + 1}`).join("\n"), done: true, reason: "answered", turns: 1 })
    s = h.text(h.step(0.5))
    expect(s).not.toContain("Line four")
    expect(s).toContain("2 more lines   2 steps")
    expect(s).toContain("Row 12") // the latest, to its ceiling
    expect(s).not.toContain("Row 13")
    expect(s).toContain("3 more lines")
  })

  test("the chat: replies whole with steps inline, him small in a side panel; Alt+F puts him back", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("explain it")
    h.key("Enter")
    expect(h.app.state.full).toBe(true) // the chat is where a conversation goes
    h.key("f", { altKey: true })
    expect(h.app.state.full).toBe(false)
    h.app.onAgent({ type: "step", name: "read_file", args: "{}", phrase: "reading harness.py", output: "", chars: 0 })
    h.step(2)
    const text = "## Overview\nThe harness runs a loop.\n\n- first point that is long enough to wrap onto a second line when the column is narrow, which it is not here but the words go on and on past a hundred columns\n- second\n```\nconst x = 1\n```\n" + Array.from({ length: 30 }, (_, i) => `Paragraph ${i + 1}.`).join("\n")
    h.app.onAgent({ type: "reply", text, done: true, reason: "answered", turns: 2 })
    const dots = (o: { ch: Uint16Array; w: number }, from = 0, to = o.w) => o.ch.filter((c, i) => c > 0x2800 && c < 0x2900 && i % o.w >= from && i % o.w < to).length
    let o = h.step(0.5), s = h.text(o)
    expect(s).toContain("more lines")
    // clicking the count opens the full chat at that reply
    const rows = s.split("\n"), y = rows.findIndex((r) => r.includes("more lines"))
    h.app.click(rows[y]!.indexOf("more lines"), y)
    o = h.step(2)
    s = h.text(o)
    expect(h.app.state.full).toBe(true)
    expect(dots(o, 160 - 42)).toBeGreaterThan(30) // he is in the panel
    expect(dots(o, 0, 160 - 42)).toBe(0) // and only there
    expect(s).toMatch(/^ {5}Overview/m) // the reply from its top, at the left, heading without its marks
    expect(s).not.toContain("## Overview")
    expect(s).not.toContain("```")
    expect(s).toMatch(/\n {7}const x = 1/) // code, indented
    expect(s).toMatch(/- first point[^\n]*\n {7}\S/) // a list item hangs under its text
    expect(s).not.toContain("more lines") // whole
    expect(s).toContain("→ reading harness.py") // the step, inline
    for (let i = 0; i < 6; i++) h.key("PageDown")
    s = h.text(h.step(0.3))
    expect(s).not.toContain("Jump to latest")
    expect(s).toMatch(/▣ Icarus · test-model · 2s · 1 step/) // who answered, with what, how long
    expect(s).toMatch(/┃ › /) // the prompt, in its box
    expect(s).toContain("Context")
    // it is still the chat: a question can be asked from it, and Esc stops it before it leaves
    h.type("and the second point?")
    h.key("Enter")
    expect(h.asked.at(-1)).toBe("and the second point?")
    h.key("Escape")
    expect(h.calls.at(-1)).toBe("stop")
    expect(h.app.state.full).toBe(true)
    h.app.onAgent({ type: "reply", text: "It is short.", done: true, reason: "answered", turns: 1 })
    s = h.text(h.step(0.5))
    expect(s).toContain("It is short.")
    h.key("f", { altKey: true })
    o = h.step(2)
    expect(h.app.state.full).toBe(false)
    expect(h.text(o)).not.toContain("▣ Icarus")
    expect(dots(o, 0, 100)).toBeGreaterThan(100) // he is back, full size
    // Enter on an empty line opens it again
    h.key("Enter")
    h.step(0.8)
    expect(h.app.state.full).toBe(true)
  })

  test("the chat is the default for a conversation; it starts and starts again under him, greeted", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    expect(h.text(h.step(0.1))).toContain("I have you, tester.")
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "Hello.", done: true, reason: "answered", turns: 1 })
    let s = h.text(h.step(1.5))
    expect(h.app.state.full).toBe(true)
    expect(s).toContain("▣ Icarus")
    expect(s).not.toContain("I have you")
    h.type("/new")
    h.key("Enter")
    expect(h.calls).toContain("forget")
    h.app.onAgent({ type: "reset" })
    s = h.text(h.step(1.5))
    expect(h.app.state.full).toBe(false)
    expect(h.app.state.started).toBe(false)
    expect(s).toContain("I have you, tester.")
    // the choice of him over the chat is remembered for the next time
    h.type("again")
    h.key("Enter")
    h.key("f", { altKey: true })
    expect(h.app.remember().him).toBe(true)
  })

  test("Alt+T in the chat opens every step, over the chat and the panel", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("go")
    h.key("Enter")
    h.app.onAgent({ type: "step", name: "read_file", args: '{"path":"a.py"}', phrase: "reading a.py", output: "line one", chars: 8 })
    h.app.onAgent({ type: "reply", text: "Done.", done: true, reason: "answered", turns: 2 })
    h.step(1)
    h.key("t", { altKey: true })
    let s = h.text(h.step(0.8))
    expect(s).toContain("everything, unfiltered")
    expect(s).toContain('$ read_file({"path":"a.py"})')
    expect(s).not.toContain("Context") // the panel gives way
    h.key("t", { altKey: true })
    s = h.text(h.step(0.8))
    expect(s).not.toContain("everything, unfiltered")
    expect(s).toContain("Context")
  })

  test("/ suggests commands: arrows choose, Tab completes, Enter runs, a known one is coloured", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "Hello.", done: true, reason: "answered", turns: 1 })
    h.step(1)
    h.type("/")
    let o = h.step(0.2), s = h.text(o)
    for (const c of ["/new", "/view", "/settings", "/setup", "/help", "/exit"]) expect(s).toContain(c)
    expect(s).toContain("this one is kept")
    h.type("se")
    s = h.text(h.step(0.2))
    expect(s).toContain("/settings")
    expect(s).toContain("/setup")
    expect(s).not.toContain("/new ")
    h.key("ArrowDown")
    h.key("Tab")
    s = h.text(h.step(0.2))
    expect(s).toMatch(/› \/setup/)
    // the command takes the accent; plain text does not
    o = h.step(0.1)
    const rows = h.text(o).split("\n"), y = rows.findIndex((r) => r.includes("› /setup")), x = rows[y]!.indexOf("/setup")
    expect(o.fg[y * o.w + x]).toBe(o.fg[y * o.w + x - 2]) // the colour of the › mark, the accent
    h.key("End")
    h.type(" now")
    o = h.step(0.1)
    expect(o.fg[y * o.w + x + 8]).not.toBe(o.fg[y * o.w + x]) // what follows the command is plain
    h.key("u", { ctrlKey: true }) // clear the line
    h.type("/vi")
    h.key("Enter") // runs the suggestion, though the line is not the whole name
    expect(h.app.state.full).toBe(false)
    h.type("hello there")
    s = h.text(h.step(0.2))
    expect(s).not.toContain("forget this conversation") // no suggestions for a sentence
  })

  test("a text-only frame shows the words at once and leaves the art exactly as it was", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    const o = h.step(0.5)
    const art = Array.from(o.ch, (c, i) => (c > 0x2800 && c < 0x2900 ? i : -1)).filter((i) => i >= 0)
    const before = art.map((i) => [o.ch[i], o.fg[i]])
    h.type("abc")
    const t = h.app.frame(1e9, false) // far in the future: the art would have moved, had it been drawn
    expect(h.text(t)).toContain("› abc")
    expect(art.map((i) => [t.ch[i], t.fg[i]])).toEqual(before)
  })

  test("over SSH a large figure holds still and sends nothing; the small one in the panel still moves", () => {
    const h = harness(CFG, [160, 48], "over ssh")
    h.app.recall(null)
    h.step(0.05)
    expect(h.app.state.draw).toBe(1) // no intro to draw over the link
    const same = (a: { ch: Uint16Array; fg: Uint32Array }, b: { ch: Uint16Array; fg: Uint32Array }) => a.ch.every((c, i) => c === b.ch[i] && a.fg[i] === b.fg[i])
    const copy = (o: { ch: Uint16Array; fg: Uint32Array; w: number; h: number; bg: Uint32Array; lk: Uint16Array }) => ({ ...o, ch: o.ch.slice(), fg: o.fg.slice() })
    h.step(3)
    const a = copy(h.step(0.05)), b = h.step(2.1) // two seconds on, cursor blink in step
    expect(same(a, b) || a.ch.filter((c, i) => c !== b.ch[i]).length <= 3).toBe(true) // the cursor, and a dot settling
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "Hello.", done: true, reason: "answered", turns: 1 })
    const c = copy(h.step(0.1)) // the chat at once: no slide
    expect(h.text(c)).toContain("▣ Icarus")
    const d = h.step(1)
    const moved = c.ch.filter((x, i) => x !== d.ch[i] && i % 160 >= 118).length
    expect(moved).toBeGreaterThan(0) // the panel figure drifts
  })

  test("the full chat in a narrow window: no panel, he leaves", () => {
    const h = harness(CFG, [100, 40])
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "Hello.", done: true, reason: "answered", turns: 1 })
    const o = h.step(1.5), s = h.text(o)
    expect(o.ch.filter((c) => c > 0x2800 && c < 0x2900).length).toBeLessThan(5)
    expect(s).toContain("▣ Icarus")
    expect(s).not.toContain("Context") // no panel
    expect(s).toContain("/tmp/project · test-model") // the status says it instead
  })

  test("Alt+T opens everything, unfiltered, and Esc closes it", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("q")
    h.key("Enter")
    h.app.onAgent({ type: "step", name: "read_file", args: '{"path":"a.py"}', phrase: "reading a.py", output: "print(1)", chars: 8 })
    h.app.onAgent({ type: "reply", text: "one\ntwo\nthree\nfour", done: true, reason: "answered", turns: 2 })
    h.key("t", { altKey: true })
    const s = h.text(h.step(0.6))
    expect(s).toContain("everything, unfiltered")
    expect(s).toContain('$ read_file({"path":"a.py"})')
    expect(s).toContain("four")
    h.key("Escape")
    expect(h.text(h.step(0.6))).not.toContain("everything, unfiltered")
  })

  test("Esc stops an answer; a line typed while busy is kept, not sent", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("first")
    h.key("Enter")
    h.type("second")
    h.key("Enter")
    expect(h.asked).toEqual(["first"])
    expect(h.text(h.step(0.2))).toContain("second")
    h.key("Escape")
    expect(h.calls).toContain("stop")
    h.app.onAgent({ type: "stopped" })
    expect(h.text(h.step(0.2))).toContain("stopped, and that question was forgotten")
  })

  test("context fullness overexposes him, and /new clears it", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.app.onAgent({ type: "context", tokens: 12_500, budget: 16_000, high: 0.8, trims: 0 })
    h.step(2)
    expect(h.text(h.step(0.1))).toContain("context 78%")
    h.type("/new")
    h.key("Enter")
    expect(h.calls).toContain("forget")
  })

  test("emoji, tabs, wide and control characters stay one narrow cell each", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "Hi! 👋\tok 漢字 \u0007bell", done: true, reason: "answered", turns: 1 })
    const o = h.step(0.5)
    for (const c of o.ch) expect(c < 32 || (c >= 0xd800 && c <= 0xdfff)).toBe(false)
    expect(h.text(o)).toContain("Hi! □  ok □□  bell")
  })

  test("a narrow window puts him behind the text and still renders", () => {
    const h = harness(CFG, [80, 24])
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "reply", text: "hello", done: true, reason: "answered", turns: 1 })
    expect(h.text(h.step(1))).toContain("hello")
  })
})

describe("setup", () => {
  test("first run walks every step, writes nothing until check, and ends with ICARUS", async () => {
    const h = harness(null)
    h.step(1)
    expect(h.text(h.step(0.5))).toContain("This is what is already here.")
    h.key("Enter") // found
    h.step(0.5)
    for (let i = 0; i < 10; i++) h.key("Backspace")
    h.type("Diizzy")
    h.key("Enter") // you
    h.key("Enter") // mind: the first one found
    h.key("Enter") // hands
    h.key("Enter") // team
    h.key("Enter") // limits
    h.key("Enter") // look
    expect(h.text(h.step(1))).toContain("write it and start")
    h.key("Enter")
    for (let i = 0; i < 4; i++) {
      h.step(0.7)
      await Bun.sleep(1)
    }
    h.step(0.1)
    expect(h.app.inSetup).toBe(false)
    expect(h.app.config?.you).toBe("Diizzy")
    expect(h.app.config?.root).toBe("")
    h.step(4)
    expect(h.text(h.step(3))).toContain("I have you, Diizzy.")
  })

  test("finish later after a failed model check still runs the config write step", async () => {
    const ran: number[] = []
    const h = harness(null, [160, 48], "", {}, [], undefined, {
      check: async (i) => {
        ran.push(i)
        return i === 0 ? { ok: false, text: "The model did not answer.", detail: "server is off" } : { ok: true, text: `check ${i}` }
      },
    })
    h.step(1)
    h.key("Enter") // found
    h.key("Enter") // you
    h.key("Enter") // mind
    h.key("Enter") // hands
    h.key("Enter") // team
    h.key("Enter") // limits
    h.key("Enter") // look
    h.key("Enter") // start checks
    h.step(0.7)
    await Bun.sleep(5)
    expect(h.text(h.step(0.2))).toContain("finish later")
    h.key("l") // finish later
    for (let i = 0; i < 4; i++) {
      h.step(0.7)
      await Bun.sleep(1)
    }
    expect(ran).toEqual([0, 1, 2]) // check 1 (write config) was NOT skipped
    expect(h.app.inSetup).toBe(false)
  })
})

describe("who does the work", () => {
  const W = (name: string, title: string, o: object = {}) => ({ name, title, ready: true, missing: "", builtin: false, add: false, size: "", prefer: false, ...o })
  test("one is chosen once it starts and is signed in; an adapter is installed only when asked for", async () => {
    const tried: string[] = []
    let signedIn = false, has = false
    const agents = {
      list: async () => [W("daex", "DAEX", { builtin: true, prefer: true }), W("claude", "Claude Code", { ready: has, missing: "is not installed here", add: true, size: "380 MB" }),
        W("opencode", "OpenCode", { ready: false, missing: "is not installed here. https://opencode.ai" })],
      check: async (name: string, add: boolean) => {
        tried.push(`${add ? "add" : "check"} ${name}`)
        has = true
        return signedIn ? { ok: true, text: "Claude Code: starts and is signed in, on opus" } : { ok: false, text: "Claude Code: it is not signed in. To sign in: claude auth login" }
      },
    }
    const saved: Config[] = []
    const h = harness({ ...CFG, hands: ["read", "write"] }, [160, 48], "", {}, [], undefined, { agents }, { save: (c) => saved.push(c) })
    h.app.recall(null)
    h.step(5)
    h.type("/settings")
    h.key("Enter")
    await Bun.sleep(1)
    expect(h.text(h.step(0.5))).toMatch(/work goes to +DAEX/)
    for (let i = 0; i < 3; i++) h.key("ArrowDown")
    h.key("Enter")
    let s = h.text(h.step(1))
    expect(s).toContain("Who should do the work?")
    expect(s).toMatch(/● DAEX, your own model/)
    expect(s).toContain("Space installs it, 380 MB")
    h.key("ArrowDown")
    h.step(0.5)
    expect(tried).toEqual([]) // moving over it does nothing
    h.key(" ")
    expect(h.text(h.step(0.1))).toContain("installing, 380 MB")
    await Bun.sleep(2)
    s = h.text(h.step(0.2))
    expect(s).toContain("claude auth login")
    expect(s).toMatch(/● DAEX/) // not chosen: it would fail
    signedIn = true
    h.key(" ")
    await Bun.sleep(2)
    expect(tried).toEqual(["add claude", "check claude"])
    s = h.text(h.step(0.2))
    expect(s).toMatch(/● Claude Code +starts and is signed in/)
    h.key("ArrowDown")
    h.key(" ")
    expect(h.text(h.step(0.1))).toContain("https://opencode.ai")
    h.key("Enter")
    expect(saved.at(-1)?.prefer).toBe("claude")
  })
})

describe("text chosen with the mouse", () => {
  const open = (text: string, ok = true) => {
    const copied: string[] = []
    const h = harness(CFG, [160, 48], undefined, undefined, undefined, undefined, undefined, { copy: async (s) => (copied.push(s), ok), openSession: (id) => h.calls.push(`session ${id}`) })
    h.app.recall(null)
    h.step(5)
    h.type("hi")
    h.key("Enter")
    h.app.onAgent({ type: "ready", restored: 0, session: "s_me" })
    h.app.onAgent({ type: "reply", text, done: true, reason: "answered", turns: 1 })
    const find = (t: string): [number, number] => {
      const rows = h.text(h.step(0.4)).split("\n"), y = rows.findIndex((r) => r.includes(t))
      return [rows[y]!.indexOf(t), y]
    }
    const pull = (a: [number, number], b: [number, number]) => (h.app.grab(...a), h.app.drag(...b), h.app.drop(...b))
    return { ...h, copied, find, pull }
  }
  const URL = `https://example.com/${"long/".repeat(30)}end`

  test("a drag copies the words as they were written: wrapped rows joined, margins and marks left out", async () => {
    const long = "one two three ".repeat(12).trim()
    const h = open(`Start 😀 here.\n${long}\n\n${URL}\n\n\`\`\`\nif x:\n    go()\n\`\`\`\n- item\nLast.`)
    const a = h.find("Start"), [bx, by] = h.find("Last.")
    h.pull(a, [bx + 4, by])
    expect(h.copied).toEqual([`Start 😀 here.\n${long}\n\n${URL}\n\n  if x:\n      go()\n- item\nLast.`])
    await Bun.sleep(1)
    const o = h.step(0.1)
    expect(h.text(o)).toContain("Copied 9 lines.")
    expect(o.bg[a[1] * o.w + a[0]]).toBe(0x33466e)
    expect(o.bg[a[1] * o.w + a[0] - 1]).not.toBe(0x33466e)
    expect(h.app.copyAgain()).toBe(true) // Ctrl+C
    expect(h.copied.length).toBe(2)
    expect(h.app.copyAgain()).toBe(false) // and then it means leaving again
    h.pull([bx + 4, by], a) // upwards is the same
    expect(h.copied[2]).toBe(h.copied[0]!)
    h.key("x")
    expect(h.step(0.1).bg[a[1] * 160 + a[0]]).not.toBe(0x33466e)
  })
  test("part of a line, and the side panel by itself; a press without a drag is still a click", () => {
    const h = open("The quick brown fox.")
    const [x, y] = h.find("quick")
    h.pull([x, y], [x + 4, y])
    expect(h.copied).toEqual(["quick"])
    const [px, py] = h.find("Context")
    h.pull([px, py], [0, py + 1]) // dragged out of the panel
    expect(h.copied[1]).toMatch(/^Context/)
    expect(h.copied[1]).not.toContain("fox")
    h.app.onSessions([{ id: "s_2", title: "other", project: null, active: Date.now(), busy: true, doing: "", waiting: "" }])
    const [sx, sy] = h.find("other")
    h.app.grab(sx, sy)
    expect(h.calls).toEqual([])
    h.app.drop(sx, sy)
    expect(h.calls).toEqual(["session s_2"])
    expect(h.copied.length).toBe(2)
  })
  test("in settings too, and it says so when the clipboard cannot be reached", async () => {
    const h = open("x", false)
    h.type("/settings")
    h.key("Enter")
    const [x, y] = h.find("test-model")
    h.pull([x, y], [x + 9, y])
    expect(h.copied).toEqual(["test-model"])
    await Bun.sleep(1)
    expect(h.text(h.step(0.1))).toContain("could not be copied")
  })
})

describe("settings › config", () => {
  /** a config file and daexconfig's checks, in memory */
  function fakeConfig(view: Config) {
    const file: any = {
      version: 2, you: view.you, root: view.root,
      providers: { local: { kind: "openai", url: view.endpoint } },
      models: { main: { provider: "local", model: view.model, context: 0 }, memory: null },
      agent: { budget: view.budget, maxTurns: view.maxTurns, hands: view.hands, temperature: 0.7 },
      portal: { port: 8795, lendModel: "local" },
    }
    const sets: [string, string | null][] = []
    const at = (path: string) => { const parts = path.split("."), last = parts.pop()!; let o = file; for (const p of parts) o = o[p] ??= {}; return [o, last] as const }
    const host = {
      read: async () => ({ ok: true, cfg: structuredClone(file), path: "~/.config/daex/config.json" }),
      set: async (path: string, value: string | null) => {
        sets.push([path, value])
        const [o, k] = at(path)
        let v: any = value
        try { v = value === null ? undefined : JSON.parse(value) } catch {}
        if (path === "agent.maxTurns" && !(v >= 1)) return { ok: false, problems: ["agent.maxTurns must be 1 or more"] }
        if (v === undefined) delete o[k]
        else o[k] = v
        return { ok: true, problems: [] }
      },
    }
    const reload = (): Config => ({ ...view, maxTurns: file.agent.maxTurns, model: file.models.main.model })
    return { file, sets, host, reload }
  }
  const settle = async (h: ReturnType<typeof harness>) => {
    await Bun.sleep(2)
    return h.text(h.step(0.2))
  }

  test("a paste is a value, never keys: it opens the setting chosen, takes the old value's place, and waits for Enter", async () => {
    const f = fakeConfig(CFG)
    const h = harness(CFG, [160, 48], "", {}, [], undefined, { config: f.host, reload: f.reload })
    h.app.recall(null)
    h.step(5)
    h.type("/settings")
    h.key("Enter")
    for (let i = 0; i < 9; i++) h.key("ArrowDown")
    h.key("Enter")
    await settle(h)
    h.app.paste("dnd-new\n") // d removes a setting and n adds one, when they are typed
    expect(h.text(h.step(0.2))).toContain("› dnd-new")
    expect(f.sets).toEqual([])
    h.key("Enter")
    await settle(h)
    expect(f.sets).toEqual([["you", "dnd-new"]])
    h.key("Enter")
    h.app.paste("  Ann ")
    h.type("a")
    h.app.paste("bel") // what was typed stays
    h.key("Enter")
    await settle(h)
    expect(f.sets.at(-1)).toEqual(["you", "Annabel"])
    h.key("Enter")
    h.key("u", { ctrlKey: true })
    h.type("X")
    h.key("Enter")
    await settle(h)
    expect(f.sets.at(-1)).toEqual(["you", "X"])
    h.key("d", { ctrlKey: true })
    expect(f.sets.length).toBe(3)
  })

  test("every setting by name; a bad value is refused with the reason, a good one saved and kept", async () => {
    const f = fakeConfig(CFG)
    const h = harness(CFG, [160, 48], "", {}, [], undefined, { config: f.host, reload: f.reload })
    h.app.recall(null)
    h.step(5)
    h.type("/settings")
    h.key("Enter")
    let s = h.text(h.step(0.5))
    expect(s).toContain("every setting, by name")
    for (let i = 0; i < 7; i++) h.key("ArrowDown")
    h.key("Enter")
    s = await settle(h)
    expect(s).toContain("› settings › config")
    expect(s).toContain("providers.local.url")
    expect(s).toContain("portal.lendModel")
    expect(s).not.toContain("version")
    // to agent.maxTurns
    const rows = s.split("\n"), want = rows.findIndex((r) => r.includes("agent.maxTurns")), first = rows.findIndex((r) => r.includes("you "))
    for (let i = 0; i < want - first; i++) h.key("ArrowDown")
    s = h.text(h.step(0.2))
    expect(s).toContain("Steps it may take for one question.")
    h.key("Enter")
    h.key("Backspace")
    h.key("Backspace")
    h.type("0")
    h.key("Enter")
    s = await settle(h)
    expect(s).toContain("agent.maxTurns must be 1 or more")
    expect(f.file.agent.maxTurns).toBe(15)
    h.key("Backspace")
    h.type("20")
    h.key("Enter")
    s = await settle(h)
    expect(s).toContain("saved agent.maxTurns")
    expect(f.file.agent.maxTurns).toBe(20)
    expect(h.app.config?.maxTurns).toBe(20) // read again: the side panel and the next save use it
    // leaving through another page saves that page's view: it must not put 15 back
    h.key("Escape") // the menu
    h.step(0.2)
    for (let i = 0; i < 7; i++) h.key("ArrowUp") // you
    h.key("Enter")
    h.step(0.2)
    h.key("Enter") // keeps the name: this page saves its whole view
    expect(h.calls.filter((c) => c === "save").length).toBe(1)
    expect(h.app.config?.maxTurns).toBe(20)
  })

  test("n adds a setting by path, d removes one", async () => {
    const f = fakeConfig(CFG)
    const h = harness(CFG, [160, 48], "", {}, [], undefined, { config: f.host, reload: f.reload })
    h.app.recall(null)
    h.step(5)
    h.type("/settings")
    h.key("Enter")
    for (let i = 0; i < 7; i++) h.key("ArrowDown")
    h.key("Enter")
    await settle(h)
    h.key("n")
    h.type("agent.compaction model")
    h.key("Enter")
    expect(await settle(h)).toContain("write it as path = value")
    for (let i = 0; i < 6; i++) h.key("Backspace")
    h.type("= model")
    h.key("Enter")
    expect(await settle(h)).toContain("saved agent.compaction")
    expect(f.file.agent.compaction).toBe("model")
    h.key("d") // the new one is selected
    expect(await settle(h)).toContain("removed agent.compaction")
    expect(f.sets).toEqual([["agent.compaction", "model"], ["agent.compaction", null]])
  })

  test("without the config host the menu has no config row", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("/settings")
    h.key("Enter")
    expect(h.text(h.step(0.5))).not.toContain("every setting, by name")
  })
})

describe("hosted models", () => {
  /** through setup to the mind step, with the first steps answered */
  const toMind = (h: ReturnType<typeof harness>) => {
    h.step(1)
    h.key("Enter") // found
    h.step(0.5)
    h.key("Enter") // you: the name offered
    h.step(0.5)
  }
  const KEY = "sk-ant-api03-SECRETVALUE-1234wxyz"

  test("Claude asks for its key, never shows it, then which model; nothing is written until check", async () => {
    const h = harness(null)
    toMind(h)
    let s = h.text(h.step(0.6))
    expect(s).toContain("What should it think with?")
    expect(s).toContain("m1") // the local one found is still first
    expect(s).toContain("Claude")
    expect(s).toContain("hosted, needs a key")
    h.key("ArrowDown") // Claude
    h.key("Enter")
    s = h.text(h.step(0.6))
    expect(s).toContain("Your Claude API key?")
    expect(s).toContain("Kept in secrets.json, which only you can read; never in")
    h.type("short")
    h.key("Enter")
    expect(h.text(h.step(0.2))).toContain("does not look like a key")
    for (let i = 0; i < 5; i++) h.key("Backspace")
    h.type(KEY)
    s = h.text(h.step(0.3))
    expect(s).not.toContain("SECRETVALUE")
    expect(s).toContain("wxyz") // its last four say it arrived
    h.key("Enter")
    s = h.text(h.step(0.6))
    expect(s).toContain("Which Claude model?")
    expect(s).toContain("claude-sonnet-5-5")
    expect(s).toContain("Hosted: what you ask, and what it reads, are sent to")
    h.key("ArrowDown") // claude-opus-5-5
    h.key("Enter")
    expect(h.calls).not.toContain("save")
    h.key("Enter") // hands
    h.key("Enter") // team
    h.key("Enter") // limits
    h.key("Enter") // look
    s = h.text(h.step(1))
    expect(s).toContain("sends")
    expect(s).toContain("to Anthropic: questions, and what it reads")
    expect(s).toContain("the Claude key in secrets.json")
    expect(s).toContain("claude-opus-5-5, hosted by Anthropic")
    expect(s).not.toContain("SECRETVALUE")
    h.key("Enter")
    for (let i = 0; i < 4; i++) {
      h.step(0.7)
      await Bun.sleep(1)
    }
    const c = h.app.config!
    expect(c).toMatchObject({ provider: "anthropic", kind: "anthropic", model: "claude-opus-5-5", endpoint: "https://api.anthropic.com", key: "secret:anthropic", newKey: KEY })
  })

  test("a key already in the environment, or in secrets.json, is used without asking", () => {
    let h = harness(null, [160, 48], "", { ANTHROPIC_API_KEY: true })
    toMind(h)
    expect(h.text(h.step(0.6))).toContain("$ANTHROPIC_API_KEY is set")
    h.key("ArrowDown")
    h.key("Enter")
    expect(h.text(h.step(0.6))).toContain("Which Claude model?")
    h.key("Enter")
    h.step(0.2)
    h.key("Escape") // back to the mind step, to see it
    expect(h.text(h.step(0.6))).toContain("claude-sonnet-5-5, hosted")

    h = harness(null, [160, 48], "", {}, ["secret:openrouter"])
    toMind(h)
    h.key("ArrowDown")
    h.key("ArrowDown")
    h.key("ArrowDown")
    h.key("ArrowDown") // OpenRouter
    h.key("Enter")
    let s = h.text(h.step(0.6))
    expect(s).toContain("Which OpenRouter model?")
    expect(s).toContain("vendor/model")
    h.type("moonshotai/kimi-k3")
    h.key("Enter")
    h.step(0.2)
    h.key("Escape")
    s = h.text(h.step(0.6))
    expect(s).toContain("moonshotai/kimi-k3, hosted")
  })

  test("a ChatGPT plan signs in in the browser, offers the plan's models, and keeps no key", async () => {
    let tries = 0
    const h = harness(null, [160, 48], "", {}, [], async (provider) => {
      tries++
      await Bun.sleep(5)
      return tries === 1 ? { ok: false, problem: "the sign-in was cancelled" } : { ok: true, email: "me@example.com", models: ["gpt-6.2-sol", "gpt-6.1-sol"] }
    })
    toMind(h)
    let s = h.text(h.step(0.6))
    expect(s).toContain("ChatGPT plan")
    expect(s).toContain("sign in, on your plan")
    h.key("ArrowDown")
    h.key("ArrowDown") // ChatGPT plan
    h.key("Enter")
    s = h.text(h.step(0.6))
    expect(s).toContain("Sign in with ChatGPT.")
    expect(s).toContain("Finish in the browser that opened")
    expect(s).toContain("Usage counts against your ChatGPT plan.")
    await Bun.sleep(20)
    s = h.text(h.step(0.3))
    expect(s).toContain("the sign-in was cancelled")
    h.key("r")
    await Bun.sleep(20)
    s = h.text(h.step(0.6))
    expect(s).toContain("Which ChatGPT plan model?")
    expect(s).toContain("gpt-6.1-sol")
    expect(s).not.toContain("a good start") // the plan's own list, not a guess
    h.key("ArrowDown")
    h.key("Enter") // gpt-6.1-sol
    expect(h.app.config ?? null).toBeNull() // nothing is written yet
    h.key("Enter") // hands
    h.key("Enter") // team
    h.key("Enter") // limits
    h.key("Enter") // look
    s = h.text(h.step(1))
    expect(s).toContain("to OpenAI: questions, and what it reads")
    expect(s).not.toContain("keeps") // no key to keep
    h.key("Enter")
    for (let i = 0; i < 4; i++) {
      h.step(0.7)
      await Bun.sleep(1)
    }
    expect(h.app.config).toMatchObject({ provider: "chatgpt", kind: "chatgpt", model: "gpt-6.1-sol", endpoint: "https://api.openai.com/v1" })
    expect(h.app.config!.key).toBeUndefined()
    expect(h.app.config!.newKey).toBeUndefined()
  })

  test("pressing Esc during ChatGPT sign-in cancels the in-flight login process", () => {
    let cancelled = 0
    const h = harness(null, [160, 48], "", {}, [], () => new Promise(() => {}), { cancelSignIn: () => { cancelled++ } })
    toMind(h)
    h.key("ArrowDown")
    h.key("ArrowDown") // ChatGPT plan
    h.key("Enter")
    expect(h.text(h.step(0.6))).toContain("Sign in with ChatGPT.")
    h.key("Escape")
    expect(cancelled).toBe(1)
  })

  test("Gemini uses GEMINI_API_KEY or a pasted key and offers Gemini models", async () => {
    const h = harness(null, [160, 48], "", { GEMINI_API_KEY: true })
    toMind(h)
    expect(h.text(h.step(0.6))).toContain("Gemini")
    expect(h.text(h.step(0.6))).toContain("$GEMINI_API_KEY is set")
    for (let i = 0; i < 5; i++) h.key("ArrowDown") // Gemini
    h.key("Enter")
    const s = h.text(h.step(0.6))
    expect(s).toContain("Which Gemini model?")
    expect(s).toContain("gemini-2.5-pro")
    h.key("Enter") // gemini-2.5-pro
    h.key("Enter") // hands
    h.key("Enter") // team
    h.key("Enter") // limits
    h.key("Enter") // look
    h.key("Enter") // check
    for (let i = 0; i < 4; i++) {
      h.step(0.7)
      await Bun.sleep(1)
    }
    expect(h.app.config).toMatchObject({
      provider: "gemini",
      kind: "openai",
      model: "gemini-2.5-pro",
      endpoint: "https://generativelanguage.googleapis.com/v1beta/openai",
      key: "env:GEMINI_API_KEY",
    })
  })

  test("in settings, going back to a local server drops the hosted key", () => {
    const h = harness({ ...CFG, provider: "anthropic", kind: "anthropic", endpoint: "https://api.anthropic.com", model: "claude-sonnet-5-5", key: "secret:anthropic" })
    h.app.recall(null)
    h.step(5)
    h.type("/settings")
    h.key("Enter")
    let s = h.text(h.step(0.6))
    expect(s).toContain("claude-sonnet-5-5, hosted by Anthropic")
    h.key("ArrowDown")
    h.key("Enter") // thinks with
    s = h.text(h.step(0.8))
    expect(s).toContain("Hosted: what you ask, and what it reads, are sent to")
    h.key("ArrowUp")
    h.key("ArrowUp")
    h.key("ArrowUp")
    h.key("ArrowUp") // m1, on this machine
    h.key("Enter")
    expect(h.calls).toContain("save")
    expect(h.app.config).toMatchObject({ provider: "local", kind: "openai", endpoint: "http://127.0.0.1:8080/v1", model: "m1" })
    expect(h.app.config!.key).toBeUndefined()
  })

  test("the side panel says where the model runs, and the tokens it used", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("hello")
    h.key("Enter") // the conversation, with the side panel
    h.app.onAgent({ type: "ready", restored: 0, model: { provider: "anthropic", kind: "anthropic", model: "claude-sonnet-5-5", local: false } })
    h.app.onAgent({ type: "context", tokens: 5000, budget: 100000, high: 0.8, trims: 0, usage: { input: 41234, cached: 30000, output: 812 } })
    let s = h.text(h.step(0.5))
    expect(s).toContain("claude-sonnet-5-5")
    expect(s).toContain("hosted: sent to anthropic")
    expect(s).toContain("41k in (30k cached) · 812 out")
    h.app.onAgent({ type: "ready", restored: 0, model: { provider: "local", kind: "openai", model: "qwen", local: true } })
    s = h.text(h.step(0.5))
    expect(s).toContain("runs on your machine")
  })
})

test("a frame at 284×70 is cheap enough", () => {
  const h = harness(CFG, [284, 70])
  h.app.recall(null)
  h.step(4)
  const t0 = performance.now()
  h.step(2)
  const per = (performance.now() - t0) / 60
  console.log(`  ${per.toFixed(2)} ms a frame at 284×70`)
  expect(per).toBeLessThan(33)
})
