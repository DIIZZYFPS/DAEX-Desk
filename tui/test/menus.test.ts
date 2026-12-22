// The lists that slash commands open, and what they send on.
import { describe, expect, test } from "bun:test"
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { createApp, type Config, type Env } from "../src/engine/app"
import { colour, matching, type Devices, type MenuHost, type Models } from "../src/engine/menus"
import { meant } from "../src/engine/picker"
import { saveColours } from "../src/config"
import { complete, expand, findFolder } from "../src/folders"
import { readPng } from "../src/png"

const map = readPng(readFileSync(join(import.meta.dir, "../assets/maps.png")))
const CFG: Config = {
  you: "tester", endpoint: "http://127.0.0.1:9/v1", model: "small", provider: "local", kind: "openai", root: "/tmp/project",
  budget: 16_000, maxTurns: 15, hands: ["read", "write"], look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" },
}
const MODELS: Models = {
  providers: [
    { provider: "local", kind: "openai", local: true, models: ["small", "big"] },
    { provider: "anthropic", kind: "anthropic", local: false, models: ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"] },
    { provider: "broken", kind: "openai", local: false, models: [], problem: "its key is not there" },
  ],
  roles: { main: { provider: "local", model: "small" } },
}

function harness(host: MenuHost = {}, size: [number, number] = [150, 48]) {
  let clock = 0, at = CFG.model // what the config says after a switch
  const calls: string[] = []
  const env: Env = {
    map, size: () => size, aspect: () => 2, now: () => clock, reduced: true, user: "x", quant: 0xfc, link: "",
    ask: (t) => calls.push(`ask ${t}`), stop: () => calls.push("stop"), forget: () => {}, quit: () => {},
    decide: (id, yes) => calls.push(`decide ${id} ${yes}`), openProject: (n) => calls.push(`open ${n}`), setMode: (m) => (calls.push(`mode ${m}`), true),
    startWorker: (n, t) => calls.push(`agent ${n}: ${t}`), startLead: (n, t) => calls.push(`lead ${n}: ${t}`), setBudget: (l) => calls.push(`budget ${l}`),
    decideDevice: (n, allow, approve) => calls.push(`device ${n} ${allow} ${!!approve}`), copy: async (t) => (calls.push(`copy ${t}`), true), openSession: () => {},
    save: () => calls.push("save"),
    setup: { reload: () => ({ ...structuredClone(CFG), model: at }), machine: () => null, detect: () => {}, folder: (p) => p, tilde: (p) => p.replace("/home/me", "~"), hasKey: () => false, check: async () => ({ ok: true, text: "" }) },
    menus: { ...host, ...(host.useModel && { useModel: async (r, p, m) => {
      const problem = await host.useModel!(r, p, m)
      if (!problem && r === "main") at = m
      return problem
    } }) },
  }
  const app = createApp(env, structuredClone(CFG))
  app.recall(null)
  const text = () => {
    let o = app.frame((clock += 33))
    for (let i = 0; i < 8; i++) o = app.frame((clock += 33))
    return Array.from({ length: o.h }, (_, y) => String.fromCharCode(...o.ch.slice(y * o.w, (y + 1) * o.w)).trimEnd()).join("\n")
  }
  const key = (k: string, mods = {}) => app.press({ key: k, ...mods })
  const type = (s: string) => [...s].forEach((c) => key(c))
  const run = async (s: string) => (type(s), key("Enter"), await Bun.sleep(1))
  app.onAgent({ type: "ready", restored: 0, session: "s_1", project: "alpha", root: "/home/me/alpha", projects: [{ name: "alpha", root: "/home/me/alpha" }, { name: "beta", root: "/home/me/beta" }], agents: [{ name: "claude", title: "Claude Code", installed: true }, { name: "codex", title: "Codex", installed: false }] })
  app.press({ key: "x" }), app.press({ key: "Backspace" })
  return { app, text, key, type, run, calls }
}

describe("commands", () => {
  test("a word finds the one it means, misspelt or by another name", () => {
    const all = [{ name: "/devices" }, { name: "/theme", alias: ["/colors"] }, { name: "/model" }, { name: "/mode" }, { name: "/resume" }]
    for (const [typed, name] of [["/dev", "/devices"], ["/colr", "/theme"], ["/mode", "/mode"], ["/modl", "/model"], ["/thmee", "/theme"], ["/resmue", "/resume"]] as const) expect(matching(typed, all)[0]?.name).toBe(name)
    expect(matching("/zzz", all)).toEqual([])
    expect(meant("opus", "claude-opus-5-5")).toBeGreaterThan(meant("pus", "claude-opus-5-5"))
  })
  test("the list is grouped, says how things stand, and leaves out what is of no use here", async () => {
    const h = harness()
    h.type("/")
    const s = h.text()
    for (const t of ["Sessions", "Team", "What he works with", "/devices", "asks first", "/theme", "ash", "/model", "small"]) expect(s).toContain(t)
    expect(s).not.toContain("/land")
    expect(s).not.toContain("/back")
    h.key("Escape")
    await h.run("/nonsense")
    expect(h.text()).toContain("/nonsense is not a command")
    h.key("Escape") // the line stayed, to be put right
    await h.run("/land")
    expect(h.text()).toContain("Open an agent's session first") // typed out, it says why
  })
  test("in a small window the list scrolls with the arrow", () => {
    const h = harness({}, [70, 18])
    h.type("/")
    expect(h.text()).toContain("/new")
    h.key("ArrowUp")
    const s = h.text()
    expect(s).toContain("/exit")
    expect(s).not.toContain("/new ")
  })
  test("a chosen agent waits for its task in the prompt", async () => {
    const h = harness()
    await h.run("/agent")
    expect(h.text()).toContain("Claude Code")
    expect(h.text()).not.toContain("Codex")
    h.key("Enter")
    expect(h.calls).toEqual([])
    h.type("fix it")
    h.key("Enter")
    expect(h.calls).toEqual(["agent claude: fix it"])
  })
  test("/copy, /rename, /status and /help", async () => {
    const named: string[] = []
    const h = harness({ rename: async (id, t) => (named.push(`${id} ${t}`), ""), portal: async () => ({ started: new Date().toISOString(), port: 8795, busy: 0 }) })
    await h.run("/copy")
    expect(h.text()).toContain("no answer to copy")
    h.app.onAgent({ type: "reply", text: "Forty two.", done: true, reason: "answered", turns: 1 })
    await h.run("/copy")
    expect(h.calls).toEqual(["copy Forty two."])
    await h.run("/rename the gate, again")
    expect(named).toEqual(["s_1 the gate, again"])
    expect(h.text()).toContain("“the gate, again” now")
    await h.run("/status")
    expect(h.text()).toContain("port 8795, since just now")
    h.key("Escape")
    await h.run("/help")
    h.type("devices")
    expect(h.text()).toContain("what your phone and others may do")
    h.key("Enter")
    expect(h.text()).toContain("› /devices")
  })
})

describe("/usage", () => {
  const t = (input: number, cached: number, output: number) => ({ input, cached, output })
  test("the chat, its agents and the week", async () => {
    const asked: (string | undefined)[] = []
    const h = harness({ usage: async (s) => (asked.push(s), { chat: t(120_000, 90_000, 4_000), today: t(1_500_000, 0, 20_000), week: t(0, 0, 0), agents: [{ name: "claude-1a2b", title: "Claude Code", used: "3 turns, 5m", busy: true }], used: "3 turns, 5m", budget: "3 turns of 20 turns" }) })
    h.app.onSessions([{ id: "s_w", title: "fix the gate", project: null, active: 0, busy: true, doing: "", waiting: "", agent: "claude", parent: "s_1", name: "claude-1a2b" }])
    await h.run("/usage")
    const s = h.text()
    expect(s).toMatch(/fix the gate +claude-1a2b · 3 turns, 5m/)
    for (const w of ["120k in (90k of it cached) · 4,000 out", "3 turns, 5m · at work", "3 turns of 20 turns", "1.5M in · 20k out", "nothing yet"]) expect(s).toContain(w)
    expect(asked).toEqual(["s_1"])
  })
  test("an older Portal: what this window knows, and why not more", async () => {
    const h = harness({ usage: async () => null })
    h.app.onAgent({ type: "context", tokens: 900, budget: 16_000, high: 0.8, trims: 0, usage: t(2_000, 0, 50) })
    await h.run("/tokens")
    for (const w of ["daex restart", "2,000 in · 50 out", "900 of 16,000"]) expect(h.text()).toContain(w)
  })
})

describe("/theme", () => {
  test("moving shows the colours, Esc puts the old ones back, Enter keeps them", async () => {
    const kept: string[] = []
    const h = harness({ saveColours: (s, a) => kept.push(`${s} ${a}`) })
    await h.run("/theme")
    expect(h.text()).toContain("charcoal")
    h.key("ArrowDown")
    expect(h.app.config!.look.scheme).toBe("gold")
    h.key("Escape")
    expect(h.app.config!.look).toEqual(CFG.look)
    await h.run("/theme")
    h.key("ArrowDown")
    h.key("Enter")
    await h.run("/theme #7fd4ff")
    expect(h.app.config!.look).toMatchObject({ scheme: "gold", accent: "#7fd4ff" })
    await h.run("/theme #101010")
    expect(h.text()).toContain("too dark")
    await h.run("/theme oni") // a scheme brings its own accent
    expect(h.app.config!.look.accent).toBeUndefined()
    expect(kept).toEqual(["gold undefined", "gold #7fd4ff", "oni undefined"])
    await h.run("/theme")
    h.type("#f80")
    expect(h.app.config!.look.accent).toBe("#ff8800")
    h.key("Escape"), h.key("Escape")
    expect(h.app.config!.look).toMatchObject({ scheme: "oni" })
    expect(h.app.config!.look.accent).toBeUndefined()
  })
  test("colours", () => {
    expect([colour("#7fd4ff"), colour("7fd4ff"), colour("#fff"), colour("fff"), colour("#000"), colour("gold")]).toEqual(["#7fd4ff", "#7fd4ff", "#ffffff", null, "", null])
  })
  test("only the colours are written to the config", () => {
    const file = join(mkdtempSync(join(tmpdir(), "daex-")), "config.json")
    writeFileSync(file, JSON.stringify({ version: 2, models: { main: { provider: "a", model: "changed meanwhile" } }, tui: { look: { scheme: "ash", fall: 1, accent: "#ffffff" }, other: 1 } }))
    saveColours("gold", undefined, file)
    expect(JSON.parse(readFileSync(file, "utf8"))).toEqual({ version: 2, models: { main: { provider: "a", model: "changed meanwhile" } }, tui: { look: { scheme: "gold", fall: 1 }, other: 1 } })
  })
})

describe("/model", () => {
  const host = (used: string[], problem = ""): MenuHost => ({ models: async () => MODELS, useModel: async (...a) => (used.push(a.join(" ")), problem) })
  test("lists every provider's, marks the one in use, and switches", async () => {
    const used: string[] = [], h = harness(host(used))
    await h.run("/model")
    const s = h.text()
    for (const t of ["local, on your machines", "● small", "anthropic, hosted", "its key is not there", "in every session"]) expect(s).toContain(t)
    h.type("haiku")
    h.key("Enter")
    await Bun.sleep(1)
    expect(used).toEqual(["main anthropic claude-haiku-5-5"])
    expect(h.text()).toContain("claude-haiku-5-5 from the next question on")
  })
  test("one that is named needs no choosing; several that fit are offered", async () => {
    const used: string[] = [], h = harness(host(used))
    await h.run("/model opus")
    await h.run("/model worker sonnet")
    await h.run("/model lead same")
    expect(used).toEqual(["main anthropic claude-opus-5-5", "worker anthropic claude-sonnet-5-5"])
    expect(h.text()).toContain("same as main is the one in use")
    await h.run("/model claude")
    expect(h.text()).toContain("claude-haiku-5-5")
    expect(used.length).toBe(2)
    h.key("Escape"), h.key("Escape")
    await h.run("/model")
    h.key("Tab")
    expect(h.text()).toContain("same as main")
  })
  test("an answer keeps the name of the model that gave it", async () => {
    const h = harness(host([]))
    await h.run("who are you?")
    await h.run("/model opus")
    h.app.onAgent({ type: "reply", text: "The small one.", done: true, reason: "answered", turns: 1 })
    expect(h.text()).toMatch(/▣ \S+ · small/)
    await h.run("and now?")
    h.app.onAgent({ type: "reply", text: "The large one.", done: true, reason: "answered", turns: 1 })
    expect(h.text()).toMatch(/▣ \S+ · small[\s\S]*▣ \S+ · claude-opus-5-5/)
  })
  test("a provider that does not have it changes nothing", async () => {
    const h = harness(host([], "anthropic does not list it"))
    await h.run("/model opus")
    expect(h.text()).toContain("Not switched: anthropic does not list it")
    expect(h.text()).toContain("small")
  })
})

describe("/devices", () => {
  const start = (): Devices => ({ devices: [{ name: "phone", node: "phone", login: "me@x", may: ["read", "chat"], connected: 1 }, { name: "tablet", node: "tablet", may: ["read"], connected: 0 }], pending: [{ node: "laptop", address: "100.1.1.1" }] })
  const host = (at: Devices, did: string[]): MenuHost => ({
    devices: async () => structuredClone(at),
    setDevice: async (name, to) => {
      did.push(`${name} ${JSON.stringify(to)}`)
      if ("remove" in to) at.devices = at.devices.filter((d) => d.name !== name)
      else at.devices.find((d) => d.name === name)!.may = to.may
      return structuredClone(at)
    },
  })
  test("shows who is connected and what each may do, changes it, and removes on the second x", async () => {
    const did: string[] = [], h = harness(host(start(), did))
    await h.run("/devices")
    let s = h.text()
    for (const t of ["Asking to connect", "laptop", "● phone", "connected · read, chat · me@x", "not connected · read"]) expect(s).toContain(t)
    h.key("y")
    expect(h.calls).toEqual(["device laptop true false"])
    h.key("ArrowDown")
    h.key("a")
    await Bun.sleep(1)
    expect(h.text()).toContain("read, chat, approve")
    expect(h.text()).toContain("phone may read, chat, approve now.") // in the list, which lies over the usual place
    h.key("c")
    await Bun.sleep(1)
    h.key("x")
    expect(h.text()).toContain("Remove it? x again")
    h.key("ArrowDown"), h.key("ArrowUp"), h.key("x") // moving away takes it back
    expect(did.some((d) => d.includes("remove"))).toBe(false)
    h.key("x")
    await Bun.sleep(1)
    s = h.text()
    expect(did.at(-1)).toBe('phone {"remove":true}')
    expect(s).toContain("cut off")
    expect(s).not.toContain("● phone")
  })
  test("an older Portal changes nothing, and that is said", async () => {
    const did: string[] = [], at = start()
    at.pending = []
    for (const d of at.devices) delete d.connected
    const h = harness(host(at, did))
    await h.run("/devices")
    expect(h.text()).toContain("daex restart")
    h.key("a")
    await Bun.sleep(1)
    expect(did).toEqual([])
  })
})

describe("an open list", () => {
  test("has the keys: a request under it is not answered blind, and is there when it closes", async () => {
    const h = harness()
    await h.run("/mode")
    h.app.onAgent({ type: "approval", id: "a", tool: "run_command", summary: "run `x`", detail: "$ x", risk: "execute", expires: "" })
    expect(h.text()).toContain("MODE")
    h.key("y", { altKey: true })
    expect(h.calls).toEqual([])
    h.key("Escape")
    expect(h.text()).toContain("ASKS")
    h.key("y", { altKey: true })
    expect(h.calls).toEqual(["decide a true"])
  })
  test("is clicked", async () => {
    const h = harness()
    await h.run("/mode")
    const rows = h.text().split("\n"), y = rows.findIndex((r) => r.includes("read only") && r.includes("refused"))
    h.app.click(rows[y]!.indexOf("read only"), y)
    expect(h.calls).toEqual(["mode read"])
    expect(h.text()).not.toContain("MODE ")
  })
})

describe("/project with a folder", () => {
  const home = mkdtempSync(join(tmpdir(), "daex-home-"))
  for (const d of ["Projects/Alpha", "Projects/alpha two", "Projects/.hidden", "Pictures"]) mkdirSync(join(home, d), { recursive: true })
  writeFileSync(join(home, "Projects/a file"), "")
  const find = (t: string, base = home) => findFolder(t, base, home)

  test("typed, pasted or relative, it is found", () => {
    const two = join(home, "Projects/alpha two")
    const candidates = ["~/Projects/alpha two", `'${two}'`, ...(process.platform === "win32" ? [] : [two.replace(" ", "\\ ")]), "Projects/alpha two", "./Projects/alpha two/"]
    for (const t of candidates) expect(find(t)).toEqual({ path: two })
    expect(expand("~", "/", home)).toBe(home)
    expect(find("~")).toEqual({ path: home, home: true })
    for (const t of ["/", ".."]) expect(find(t)).toHaveProperty("problem")
    expect(find("~/nope")).toEqual({ problem: `There is no folder ${join(home, "nope")}.` })
    expect(find("~/Projects/a file")).toHaveProperty("problem")
  })
  test("home is opened when it is trusted, and asked about once", async () => {
    const h = harness({ findFolder: (t) => find(t) })
    await h.run("/project ~")
    expect(h.text()).toContain("DO YOU TRUST")
    expect(h.text()).toContain("keys and sign-ins")
    h.key("Enter") // the first choice is no
    expect(h.text()).not.toContain("DO YOU TRUST")
    expect(h.calls).toEqual([])
    h.app.onAgent({ type: "ready", restored: 0, model: { provider: "anthropic", model: "m", local: false } })
    await h.run("/project ~")
    expect(h.text().replace(/[^!-~]+/g, " ")).toContain("sent to anthropic")
    h.key("ArrowDown"), h.key("Enter")
    expect(h.calls).toEqual([`open ${home}`])
    h.app.onAgent({ type: "ready", restored: 0, session: "s_1", project: null, root: null, projects: [{ name: "home", root: home }] })
    await h.run("/project ~")
    expect(h.calls).toEqual([`open ${home}`, `open ${home}`]) // it is one of the projects now
  })
  test("it completes", () => {
    const of = (t: string) => complete(t, home, 8, home).map((p) => p.slice(home.length + 1).replaceAll("\\", "/"))
    expect(of("~/P")).toEqual(["Pictures", "Projects"])
    expect(of("~/Projects/")).toEqual(["Projects", "Projects/Alpha", "Projects/alpha two"])
    expect(of("~/Projects/al")).toEqual(["Projects/Alpha", "Projects/alpha two"])
    expect(of("~/nope/x")).toEqual([])
  })
  test("the prompt completes with Tab and opens with Enter; a project's name goes first", async () => {
    const h = harness({ completeFolder: (t, b) => complete(t, b, 8, home), findFolder: (t) => find(t) })
    h.type(`/project ${home}/Pro`)
    h.key("Tab")
    h.type("alpha t")
    expect(h.text()).toContain("alpha two")
    h.key("Enter")
    await h.run("/open beta")
    await h.run("/project Pictures")
    await h.run("/project nowhere")
    expect(h.text()).toContain("No project called nowhere")
    await h.run("/project")
    expect(h.text()).toContain("another folder…")
    h.type("none")
    h.key("Enter")
    expect(h.calls).toEqual([`open ${join(home, "Projects/alpha two")}`, "open beta", `open ${join(home, "Pictures")}`, "open null"])
  })
})
