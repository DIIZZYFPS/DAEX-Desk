// Keys as terminals send them, on a Mac and elsewhere.
import { beforeEach, describe, expect, test } from "bun:test"
import { parseKeypress } from "@opentui/core"
import { LineEditor } from "../src/engine/input"
import { fromTerminal, keyboard, macKeys, optioned, shown } from "../src/keys"

const sent = (bytes: string) => fromTerminal(parseKeypress(bytes, { useKittyKeyboard: true }) as any)
const on = (mac: boolean, symbols = false) => Object.assign(keyboard, { mac, symbols })
beforeEach(() => on(false))

describe("keys from the terminal", () => {
  test("Option and Command edit as on a Mac, however the terminal sends them", () => {
    on(true)
    for (const s of ["\x1bb", "\x1b[1;3D", "\x1b\x1b[D"]) expect(sent(s)).toEqual({ key: "ArrowLeft", ctrlKey: true })
    expect(sent("\x1bf")).toEqual({ key: "ArrowRight", ctrlKey: true })
    expect(sent("\x1b\x7f")).toEqual({ key: "Backspace", ctrlKey: true })
    expect(sent("\x1b[127;9u")).toEqual({ key: "u", ctrlKey: true })
    expect(sent("\x1b[1;9D")).toEqual({ key: "Home" })
    expect(sent("\x1b[99;9u")).toBe("copy")
    expect(sent("\x1b[118;9u")).toBe("paste")
    expect(sent("\x1b[121;9u")).toBeNull() // Command and a letter is not that letter
  })
  test("elsewhere Alt+B and Alt+F stay what they were, and typing is typing", () => {
    expect(sent("\x1bb")).toMatchObject({ key: "b", altKey: true })
    expect(sent("\x1by")).toMatchObject({ key: "y", altKey: true })
    expect(sent("y")).toMatchObject({ key: "y", altKey: false, ctrlKey: false })
    expect(sent("ø")).toMatchObject({ key: "ø", altKey: false })
    expect(sent("\x01")).toMatchObject({ key: "a", ctrlKey: true })
  })
  test("with Option held, the letter counts and not its symbol", () => {
    expect(sent("\x1b[165::121;3u")).toMatchObject({ key: "y", altKey: true })
  })
  test("Option's symbols are shortcuts only on a layout that has them, and letters only where nothing is written", () => {
    on(true)
    expect(optioned({ key: "¥" }, false)).toEqual({ key: "¥" })
    on(true, true)
    expect(optioned({ key: "¥" }, true)).toMatchObject({ key: "y", altKey: true })
    expect(optioned({ key: "å" }, false)).toMatchObject({ key: "a", altKey: true })
    expect(optioned({ key: "å" }, true)).toEqual({ key: "å" })
    expect(optioned({ key: "y" }, false)).toEqual({ key: "y" })
  })
  test("a word is deleted to either side", () => {
    const e = new LineEditor()
    e.set("one two three")
    e.press({ key: "ArrowLeft", ctrlKey: true })
    e.press({ key: "Backspace", ctrlKey: true })
    expect(e.text).toBe("one three")
    e.press({ key: "Delete", ctrlKey: true })
    expect(e.text).toBe("one ")
  })
})

test("whose keyboard it is", () => {
  const us = () => "U.S."
  expect(macKeys("darwin", {}, us)).toEqual({ mac: true, symbols: true })
  expect(macKeys("darwin", {}, () => "German")).toEqual({ mac: true, symbols: false })
  expect(macKeys("linux", {}, us)).toEqual({ mac: false, symbols: false })
  expect(macKeys("linux", { LC_TERMINAL: "iTerm2" }, us)).toEqual({ mac: true, symbols: false }) // over SSH
  expect(macKeys("darwin", { DAEX_KEYS: "pc" }, us)).toEqual({ mac: false, symbols: false })
  expect(macKeys("linux", { DAEX_KEYS: "mac-us" }, us)).toEqual({ mac: true, symbols: true })
})

test("shortcuts are named as the keyboard has them", () => {
  expect(shown("Alt+N don't (Shift+Tab)")).toBe("Alt+N don't (Shift+Tab)")
  on(true)
  expect(shown("Alt+Y do it · Alt+N don't · Alt+B back (Shift+Tab)")).toBe("⌥Y do it · ⌥X don't · ⌥P back (⇧Tab)")
})
