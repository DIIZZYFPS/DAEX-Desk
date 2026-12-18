import { expect, test } from "bun:test"
import { createApp } from "../src/engine/app"
import { hold } from "../src/engine/links"
import { wrap } from "../src/engine/util"
import { readPng } from "../src/png"
import { readFileSync } from "node:fs"
import { join } from "node:path"

const show = (s: string, width = 200, markdown = true) => {
  const [text, back] = hold(s, markdown)
  return wrap(text, width).map(back)
}

test("addresses are found without the sentence around them, and markdown shows its words", () => {
  expect(show("See https://a.b/c_(d)?x=1&y=__z. Then (http://e.f/g), **https://h.i/**!").flatMap(([, l]) => l.map((q) => q[2])))
    .toEqual(["https://a.b/c_(d)?x=1&y=__z", "http://e.f/g", "https://h.i/"])
  expect(show("read [the `full` docs](https://a.b/c) now")).toEqual([["read the full docs now", [[5, 13, "https://a.b/c"]]]])
  expect(show("[x](https://a.b)", 200, false)[0]![0]).toBe("[x](https://a.b)")
  expect(show("[x](javascript:alert) file:///etc/passwd")[0]![1]).toEqual([])
})
test("words that name another address do not hide where the link goes", () => {
  expect(show("[bank.com](https://evil.example/x)")[0]![0]).toBe("bank.com (https://evil.example/x)")
  expect(show("[a.b/c](https://a.b/c)")[0]![0]).toBe("a.b/c")
})
test("an address broken over rows leads to the whole of it from each", () => {
  const url = "https://example.com/" + "long/".repeat(8), rows = show(`at ${url} end`, 20)
  expect(rows.map(([s]) => s).join("")).toBe(`at${url}end`.replace("end", rows.at(-1)![0].endsWith(" end") ? " end" : "end"))
  for (const [, l] of rows.filter(([s]) => s.includes("long/"))) expect(l[0]![2]).toBe(url)
})
test("a click on a link opens it, in the chat and in the trace; text beside it does not", () => {
  let clock = 0
  const opened: string[] = [], size: [number, number] = [160, 48]
  const app = createApp({
    map: readPng(readFileSync(join(import.meta.dir, "../assets/maps.png"))), size: () => size, aspect: () => 2, now: () => clock, reduced: false, user: "x", quant: 0xfc, link: "",
    ask() {}, stop() {}, forget() {}, quit() {}, decide() {}, save() {}, openLink: (u) => (opened.push(u), "opened"), setup: { tilde: (p: string) => p } as any,
  }, { you: "t", endpoint: "http://127.0.0.1:9/v1", model: "m", provider: "local", kind: "openai", root: "/tmp/p", budget: 16_000, maxTurns: 15, hands: ["read"], look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" } })
  const step = (n: number) => { let o; for (let i = 0; i < n * 30; i++) o = app.frame((clock += 1000 / 30)); return o! }
  app.recall(null)
  step(5)
  for (const k of ["h", "i", "Enter"]) app.press({ key: k })
  app.onAgent({ type: "ready", restored: 0 })
  app.onAgent({ type: "reply", text: "It is in [the guide](https://a.b/guide).", done: true, reason: "answered", turns: 1 })
  for (const [words, dx] of [["the guide", 2], ["https://a.b/guide", 2]] as const) {
    const o = step(1), rows = Array.from({ length: o.h }, (_, y) => String.fromCharCode(...o.ch.slice(y * o.w, (y + 1) * o.w)))
    const y = rows.findIndex((r) => r.includes(words)), x = rows[y]!.indexOf(words)
    expect(o.lk[y * o.w + x + dx]).toBeGreaterThan(0)
    const before = opened.length
    app.click(x - 4, y)
    expect(opened.length).toBe(before)
    app.click(x + dx, y)
    expect(opened.length).toBe(before + 1)
    expect(opened.at(-1)).toBe("https://a.b/guide")
    app.press({ key: "t", altKey: true }) // the trace, where markdown is shown as written
  }
})
