// Where DAEX keeps things. Config is what you chose; state is what a window remembers.
import { existsSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { dirname, join } from "node:path"
import type { Config } from "./engine/setup"

const home = homedir()
export const CONFIG_DIR = join(process.env.XDG_CONFIG_HOME || join(home, ".config"), "daex")
export const STATE_DIR = join(process.env.XDG_STATE_HOME || join(home, ".local/state"), "daex")
export const CONFIG_FILE = join(CONFIG_DIR, "config.json")
export const WINDOW_FILE = join(STATE_DIR, "window.json")
export const TRANSCRIPT_FILE = join(STATE_DIR, "transcript.json")
export const MEMORY_FILE = join(STATE_DIR, "agent-memory.json")

export const tilde = (p: string) => (p === home || p.startsWith(home + "/") ? "~" + p.slice(home.length) : p)

export function readJson<T>(file: string): T | null {
  try {
    return JSON.parse(readFileSync(file, "utf8")) as T
  } catch {
    return null
  }
}

/** written whole or not at all, readable only by you */
export function writeJson(file: string, data: unknown) {
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 })
  const tmp = file + ".tmp"
  writeFileSync(tmp, JSON.stringify(data, null, 1), { mode: 0o600 })
  renameSync(tmp, file)
}

export function loadConfig(): Config | null {
  const c = readJson<Partial<Config>>(CONFIG_FILE)
  if (!c || !c.endpoint || !c.root || !c.you) return null
  return {
    you: c.you,
    endpoint: c.endpoint,
    model: c.model || "model",
    root: c.root,
    budget: c.budget ?? 0, // 0: sized from the model
    maxTurns: c.maxTurns || 15,
    hands: Array.isArray(c.hands) ? c.hands.filter((h) => ["read", "write", "run"].includes(h)) : ["read"],
    look: { scheme: "ash", space: "share", fall: 2, boxes: "focus", ...c.look },
  }
}

export const hasConfig = () => existsSync(CONFIG_FILE)
