// Where DAEX keeps things. Config is what you chose; state is what a window remembers.
// config.json is DAEX's one config (version 2, schema/v1/config.json, daexconfig.py): the
// Portal, its agents and the daex command read it too. The TUI shows a flat view of it (Config)
// and writes back only what that view holds, keeping everything else in the file as it was.
import { existsSync, mkdirSync, readFileSync, realpathSync, renameSync, writeFileSync } from "node:fs"
import { homedir } from "node:os"
import { dirname, join, resolve, sep } from "node:path"
import type { Config } from "./engine/setup"

const home = homedir()
/** where the config and state are now: XDG_* read each time, for whatever set them after start */
export const configDir = () => join(process.env.XDG_CONFIG_HOME || join(home, ".config"), "daex")
export const stateDir = () => join(process.env.XDG_STATE_HOME || join(home, ".local/state"), "daex")
export const CONFIG_DIR = configDir()
export const STATE_DIR = stateDir()
export const CONFIG_FILE = join(CONFIG_DIR, "config.json")
export const SECRETS_FILE = join(CONFIG_DIR, "secrets.json")
export const WINDOW_FILE = join(STATE_DIR, "window.json")
export const MEMORY_FILE = join(STATE_DIR, "agent-memory.json")
export const ANTHROPIC_URL = "https://api.anthropic.com"
export const CHATGPT_URL = "https://api.openai.com/v1" // a ChatGPT plan, signed in: no key

export const tilde = (p: string) => {
  if (!p) return p
  if (sep === "\\") {
    const lp = p.toLowerCase(), lh = home.toLowerCase()
    if (lp === lh || lp.startsWith(lh + "\\") || lp.startsWith(lh + "/")) return "~" + p.slice(home.length)
    return p
  }
  return p === home || p.startsWith(home + "/") ? "~" + p.slice(home.length) : p
}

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

type Raw = Record<string, any>
const HANDS = ["read", "write", "run"]

/** version 2 from what is on disk, as daexconfig.migrate does it (tests check they agree) */
export function migrate(raw: Raw): Raw {
  if (raw.version === 2) return raw
  const { endpoint, model, budget, maxTurns, hands, look, embedder, temperature, version, ...rest } = raw
  const providers: Raw = {}
  const models: Raw = { main: null, memory: null, embed: null }
  if (endpoint) {
    providers.local = { kind: "openai", url: String(endpoint).replace(/\/+$/, "") }
    models.main = { provider: "local", model: String(model || ""), context: 0 }
  }
  const embed = embedder !== undefined ? embedder : endpoint ? "http://127.0.0.1:8090/v1" : null
  if (embed) {
    providers.embed = { kind: "openai", url: String(embed).replace(/\/+$/, "") }
    models.embed = { provider: "embed" }
  }
  const agent: Raw = {}
  if (budget !== undefined) agent.budget = Number(budget) || 0
  if (maxTurns) agent.maxTurns = Number(maxTurns)
  if (Array.isArray(hands)) agent.hands = hands.filter((h: string) => HANDS.includes(h))
  if (temperature !== undefined) agent.temperature = Number(temperature)
  return { ...rest, version: 2, providers, models, agent, ...(look && typeof look === "object" ? { tui: { look } } : {}) }
}

/** the flat view of a version 2 config the TUI works with; null until setup has been finished */
export function viewOf(raw: Raw): Config | null {
  const c = migrate(raw)
  const main = c.models?.main
  const p = main ? c.providers?.[main.provider] : null
  if (!c.you || !p || !main) return null
  const kind = p.kind === "anthropic" || p.kind === "chatgpt" ? p.kind : "openai"
  const endpoint = kind === "anthropic" ? String(p.url || ANTHROPIC_URL) : kind === "chatgpt" ? String(p.url || CHATGPT_URL) : String(p.url || "")
  if (!endpoint) return null
  const agent = c.agent ?? {}
  return {
    you: c.you,
    endpoint,
    model: main.model || "model",
    provider: String(main.provider),
    kind,
    key: p.key ? String(p.key) : undefined,
    root: String(c.root || ""),
    budget: agent.budget ?? 0, // 0: sized from the model
    maxTurns: agent.maxTurns || 15,
    hands: Array.isArray(agent.hands) ? agent.hands.filter((h: string) => HANDS.includes(h)) : ["read"],
    ...(c.workers?.prefer ? { prefer: String(c.workers.prefer) } : {}),
    look: { scheme: "ash", space: "share", fall: 2, boxes: "focus", ...c.tui?.look },
  }
}

export function loadConfig(file = CONFIG_FILE): Config | null {
  const raw = readJson<Raw>(file)
  return raw && typeof raw === "object" ? viewOf(raw) : null
}

/** the file with the view's values written in; everything else in it is kept */
export function merged(raw: Raw | null, c: Config): Raw {
  const out = migrate(structuredClone(raw ?? {}))
  const name = c.provider || (c.kind === "anthropic" ? "anthropic" : "local")
  const was = out.providers?.[name] ?? {}
  const provider: Raw =
    c.kind === "chatgpt" ? { ...was, kind: "chatgpt" } // its address is OpenAI's; the sign-in is its key
    : c.kind === "anthropic"
      ? { ...was, kind: "anthropic", ...(c.endpoint && c.endpoint !== ANTHROPIC_URL ? { url: c.endpoint } : {}) }
      : { ...was, kind: "openai", url: c.endpoint.replace(/\/+$/, "") }
  if (c.kind === "anthropic" && (!c.endpoint || c.endpoint === ANTHROPIC_URL)) delete provider.url
  if (c.key) provider.key = c.key
  const main = out.models?.main ?? {}
  return {
    ...out,
    version: 2,
    you: c.you,
    root: c.root,
    providers: { ...out.providers, [name]: provider },
    models: { ...out.models, main: { ...(main.provider === name ? main : { context: 0 }), provider: name, model: c.model } },
    agent: { ...out.agent, budget: c.budget, maxTurns: c.maxTurns, hands: c.hands },
    ...(c.prefer ? { workers: { ...out.workers, prefer: c.prefer } } : {}),
    tui: { ...out.tui, look: c.look },
  }
}

export function saveConfig(c: Config, file = CONFIG_FILE) {
  writeJson(file, merged(readJson<Raw>(file), c))
}

/** only the colours, so that nothing this window remembers of the rest is written over it */
export function saveColours(scheme: string, accent?: string, file = CONFIG_FILE) {
  const raw = migrate(readJson<Raw>(file) ?? {}), { accent: _, ...look } = raw.tui?.look ?? {}
  writeJson(file, { ...raw, tui: { ...raw.tui, look: { ...look, scheme, ...(accent && { accent }) } } })
}

/** keep a key in secrets.json (0600), returning the reference the config holds */
export function saveSecret(name: string, value: string, file = SECRETS_FILE): string {
  const saved = readJson<{ keys?: Record<string, string> }>(file) ?? {}
  writeJson(file, { ...saved, keys: { ...saved.keys, [name]: value } })
  return `secret:${name}`
}

/** the key a reference names, for this process's own requests; it is never shown or written */
export function resolveKey(ref: string | undefined, file = SECRETS_FILE): string | undefined {
  if (!ref) return undefined
  if (ref.startsWith("secret:")) return readJson<{ keys?: Record<string, string> }>(file)?.keys?.[ref.slice(7)]
  if (ref.startsWith("env:")) return process.env[ref.slice(4)]
  return ref
}

/** write the view, and a key typed in setup to secrets.json first: config.json only names it */
export function persist(c: Config, file = CONFIG_FILE, secrets = SECRETS_FILE): Config {
  const kept = { ...c }
  if (kept.newKey) {
    kept.key = saveSecret(kept.provider, kept.newKey, secrets)
    delete kept.newKey
  }
  saveConfig(kept, file)
  return kept
}

export function hasSecret(ref: string | undefined, file = SECRETS_FILE): boolean {
  if (!ref) return false
  if (ref.startsWith("secret:")) return !!readJson<{ keys?: Record<string, string> }>(file)?.keys?.[ref.slice(7)]
  if (ref.startsWith("env:")) return !!process.env[ref.slice(4)]
  return true
}

export const hasConfig = () => existsSync(CONFIG_FILE)

/** The folder a window opened in `cwd` starts with: the listed project or git checkout it is in
 *  (the innermost), else `cwd` itself. "" at home or above it, which is no project. */
export function folderHere(cwd: string, listed: string[] = [], home = homedir()): string {
  const real = (p: string) => { try { return realpathSync(p) } catch { return resolve(p) } }
  const here = real(cwd), stop = new Set<string>()
  for (let d = real(home); ; d = dirname(d)) {
    stop.add(d)
    if (dirname(d) === d) break
  }
  const projects = new Set(listed.map(real))
  for (let d = here; !stop.has(d) && dirname(d) !== d; d = dirname(d))
    if (projects.has(d) || existsSync(join(d, ".git"))) return d
  return stop.has(here) || dirname(here) === here ? "" : here
}

/** the folders of the projects list (projects.py) */
export const listedProjects = (): string[] =>
  (readJson<{ projects?: { root?: string }[] }>(join(configDir(), "projects.json"))?.projects ?? []).map((p) => p?.root).filter((r): r is string => !!r)
