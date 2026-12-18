// Keys as they are typed and shown. On a Mac, Alt is Option (⌥), and most terminals let it type
// symbols (⌥Y is ¥) unless told that it is Meta. What arrives is made into the keys the app knows.
import type { Key } from "./engine/input"

/** what a terminal's key parser gives (OpenTUI's) */
export interface RawKey { name?: string; sequence?: string; ctrl?: boolean; meta?: boolean; option?: boolean; shift?: boolean; super?: boolean; baseCode?: number }

/** whose keys these are: set once, by createApp. `symbols`: the layout is one where OPTION below holds */
export const keyboard = { mac: false, symbols: false }

const NAMES: Record<string, string> = {
  up: "ArrowUp", down: "ArrowDown", left: "ArrowLeft", right: "ArrowRight", return: "Enter", kpenter: "Enter", linefeed: "Enter",
  enter: "Enter", escape: "Escape", tab: "Tab", backspace: "Backspace", delete: "Delete", home: "Home", end: "End",
  pageup: "PageUp", pagedown: "PageDown", space: " ",
}
/** what Option types on the US layout. E, I, N, U and ` are dead keys: they type nothing by themselves */
const OPTION: Record<string, string> = {
  "å": "a", "∫": "b", "ç": "c", "∂": "d", "ƒ": "f", "©": "g", "˙": "h", "∆": "j", "˚": "k", "¬": "l", "µ": "m", "ø": "o", "π": "p",
  "œ": "q", "®": "r", "ß": "s", "†": "t", "√": "v", "∑": "w", "≈": "x", "¥": "y",
}
/** layouts that type those, by the names macOS gives them */
export const US_LIKE = new Set(["U.S.", "ABC", "British", "Australian"])
/** on a Mac these move: Option with an arrow arrives as Alt+B or Alt+F from many terminals, and ⌥N is a dead key */
const MOVED: Record<string, string> = { B: "P", F: "H", N: "X" }
const BACK = Object.fromEntries(Object.entries(MOVED).map(([from, to]) => [to.toLowerCase(), from.toLowerCase()]))

/** a text that names keys, with the names this keyboard has for them */
export function shown(text: string): string {
  if (!keyboard.mac) return text
  return text.replace(/Alt\+([A-Z])\b/g, (_, c: string) => `⌥${MOVED[c] ?? c}`).replace(/Shift\+Tab/g, "⇧Tab").replace(/Ctrl\+/g, "⌃")
}

/** the letter an Alt shortcut is known by, whatever it is on this keyboard */
export const shortcut = (key: string): string => {
  const c = key.toLowerCase()
  return (keyboard.mac && BACK[c]) || c
}

/** a symbol that Option typed, as the shortcut it was meant for. Some are letters that people write
 *  (ø, ß, ç): those are a shortcut only where nothing is being written (`writing`) */
export function optioned(e: Key, writing: boolean): Key {
  const c = keyboard.symbols && !e.ctrlKey ? OPTION[e.key] : undefined
  if (!c || (!e.altKey && writing && /\p{L}/u.test(e.key))) return e
  return { ...e, key: c, altKey: true, typed: e.altKey ? undefined : e.key }
}

/** a key from the terminal, as the app takes it; or what the window itself does; or null for nothing */
export function fromTerminal(k: RawKey): Key | "copy" | "paste" | null {
  const name = k.name ?? "", named = NAMES[name], alt = !!k.meta || !!k.option
  if (k.super) { // Command (or the Windows key), where a terminal passes it on
    if (named === "ArrowLeft") return { key: "Home" }
    if (named === "ArrowRight") return { key: "End" }
    if (named === "Backspace") return { key: "u", ctrlKey: true }
    if (name === "c") return "copy"
    if (name === "v") return "paste"
    if (name === "[" && keyboard.mac) return { key: "p", altKey: true }
    if (name === ".") return { key: "Escape" }
    return named && !/^.$/.test(named) ? { key: named, shiftKey: !!k.shift } : null // a letter is not typed by it
  }
  if (alt && !k.ctrl) { // by words
    if (named === "ArrowLeft" || named === "ArrowRight" || named === "Backspace" || named === "Delete") return { key: named, ctrlKey: true }
    if (keyboard.mac && (name === "b" || name === "f") && !k.shift) return { key: name === "b" ? "ArrowLeft" : "ArrowRight", ctrlKey: true }
  }
  const one = k.sequence && [...k.sequence].length === 1 && k.sequence >= " " ? k.sequence : ""
  // with Option held, the key's own letter counts, where the terminal says it, and not the symbol on it
  const base = alt && k.baseCode && k.baseCode > 32 && k.baseCode < 127 ? String.fromCharCode(k.baseCode) : ""
  const key = named ?? (base || one || ((k.ctrl || k.meta) && name.length === 1 ? name : ""))
  return key ? { key, ctrlKey: !!k.ctrl, altKey: alt, shiftKey: !!k.shift } : null
}

/** whether the keys are a Mac's: this machine is one, or the terminal at the other end of SSH says so.
 *  DAEX_KEYS decides where that is wrong: "mac", "mac-us" (Option's symbols count too) or "pc" */
export function macKeys(platform: string, env: Record<string, string | undefined>, layout: () => string): { mac: boolean; symbols: boolean } {
  const told = (env.DAEX_KEYS ?? "").toLowerCase()
  if (told === "pc") return { mac: false, symbols: false }
  if (told.startsWith("mac")) return { mac: true, symbols: told === "mac-us" }
  if (platform === "darwin") return { mac: true, symbols: US_LIKE.has(layout()) }
  return { mac: env.TERM_PROGRAM === "Apple_Terminal" || env.LC_TERMINAL === "iTerm2", symbols: false }
}
