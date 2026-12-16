// The engine without a terminal: frames are read back as text.
import { describe, expect, test } from "bun:test"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { createApp, type Config, type Env } from "../src/engine/app"
import { readPng } from "../src/png"

const map = readPng(readFileSync(join(import.meta.dir, "../assets/maps.png")))
const CFG: Config = {
  you: "tester", endpoint: "http://127.0.0.1:9/v1", model: "test-model", root: "/tmp/project",
  budget: 16_000, maxTurns: 15, look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" },
}

function harness(cfg: Config | null, size: [number, number] = [160, 48]) {
  let clock = 0
  const asked: string[] = [], calls: string[] = []
  const env: Env = {
    map, size: () => size, aspect: () => 2, now: () => clock, reduced: false, user: "someone", quant: 0xfc, link: "",
    ask: (t) => asked.push(t), stop: () => calls.push("stop"), forget: () => calls.push("forget"), quit: () => calls.push("quit"),
    save: () => calls.push("save"),
    setup: {
      machine: () => ({ minds: [{ name: "m1", where: "llama.cpp on :8080", endpoint: "http://127.0.0.1:8080/v1" }], dirs: [{ path: "/tmp/project", shown: "/tmp/project", kind: "git" }], found: [["model", "m1", 1], ["agent", "ok", 1], ["terminal", "kitty", 1], ["link", "local", 1]], configPath: "~/.config/daex/config.json" }),
      detect: () => {}, folder: (p) => p, tilde: (p) => p,
      check: async (i) => ({ ok: true, text: `check ${i}` }),
    },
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
    expect(after).toContain("ask about project")
    expect(after).not.toContain("› x")
  })

  test("a return within 15 minutes skips the intro and restores the draft", () => {
    const h = harness(CFG)
    h.app.recall({ at: Date.now() - 60_000, draft: "half a question", history: [], scroll: 0, started: false, raw: false, mono: false })
    expect(h.text(h.step(0.3))).toContain("half a question")
  })
})

describe("chat", () => {
  test("only speech enters; work is one line that folds into a count", () => {
    const h = harness(CFG)
    h.app.recall(null)
    h.step(5)
    h.type("what does harness.py do?")
    h.key("Enter")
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
    h.key("Enter") // limits
    h.key("Enter") // work: nothing picked yet
    expect(h.text(h.step(0.2))).toContain("Space picks a folder")
    h.key(" ")
    h.key("Enter")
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
    expect(h.app.config?.root).toBe("/tmp/project")
    h.step(4)
    expect(h.text(h.step(3))).toContain("I have you, Diizzy.")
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
