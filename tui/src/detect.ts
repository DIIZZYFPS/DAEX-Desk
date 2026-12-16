// What is already on this machine. Looks, and changes nothing: no tokens read, no project
// opened, only localhost asked.
import { existsSync, readdirSync, statSync } from "node:fs"
import { homedir } from "node:os"
import { join } from "node:path"
import { CONFIG_FILE, tilde } from "./config"
import type { Machine, Mind } from "./engine/setup"
import { locateAgent } from "./agent"
import { link } from "./link"

const run = async (...a: string[]) => {
  try {
    const p = Bun.spawn(a, { stdout: "pipe", stderr: "pipe", stdin: "ignore" })
    const timer = setTimeout(() => p.kill(), 1500)
    const [out, err] = await Promise.all([new Response(p.stdout).text(), new Response(p.stderr).text()])
    clearTimeout(timer)
    return (await p.exited) === 0 ? (out + err).trim() || "ok" : ""
  } catch {
    return ""
  }
}

/** models an OpenAI-compatible server lists; llama.cpp and Ollama both answer /v1/models */
export async function listModels(endpoint: string, ms = 900): Promise<string[]> {
  const r = await fetch(`${endpoint}/models`, { signal: AbortSignal.timeout(ms) })
  if (!r.ok) throw new Error(`${endpoint}/models answered ${r.status}`)
  const j: any = await r.json()
  return (j.data ?? j.models ?? []).map((m: any) =>
    String(m.id ?? m.name ?? m.model ?? "model")
      .split("/")
      .pop()!
      .replace(/\.gguf$/, "")
      .replace(/-\d{5}-of-\d{5}$/, "")
      .slice(0, 30),
  )
}

const local = async (name: string, port: number): Promise<Mind[]> => {
  const endpoint = `http://127.0.0.1:${port}/v1`
  try {
    return (await listModels(endpoint)).slice(0, 2).map((m) => ({ name: m, where: `${name} on :${port}`, endpoint }))
  } catch {
    return []
  }
}

const mtime = (p: string) => {
  try {
    return statSync(existsSync(join(p, ".git")) ? join(p, ".git") : p).mtimeMs
  } catch {
    return 0
  }
}

export async function detect(): Promise<Machine> {
  const home = homedir()
  const [llama, ollama, agent] = await Promise.all([local("llama.cpp", 8080), local("Ollama", 11434), locateAgent()])
  const minds = [...llama, ...ollama].slice(0, 4)
  const pyVersion = agent.python ? await run(agent.python, "--version") : ""

  // projects: git folders you touched most recently, and where you started this from
  const dirs: [string, string][] = []
  for (const root of [join(home, "Projects"), join(home, "src"), join(home, "code"), home]) {
    if (!existsSync(root)) continue
    try {
      for (const e of readdirSync(root, { withFileTypes: true })) {
        if (!e.isDirectory() || e.name.startsWith(".")) continue
        const p = join(root, e.name)
        if (existsSync(join(p, ".git")) && !dirs.some((d) => d[0] === p)) dirs.push([p, "git"])
      }
    } catch {}
  }
  const here = process.cwd()
  const sorted = dirs.map((d) => [d, mtime(d[0])] as const).sort((a, b) => b[1] - a[1]).map((d) => d[0]).slice(0, 8)
  if (here !== home && !sorted.some((d) => d[0] === here)) sorted.unshift([here, existsSync(join(here, ".git")) ? "git, you are here" : "you are here"])

  const L = link()
  const found: Machine["found"] = [
    ["model", minds[0] ? `${minds[0].name}, ${minds[0].where}` : "nothing answering on :8080 or :11434", minds.length ? 1 : 0],
    ["agent", agent.problem || `${pyVersion || "python"}, ${tilde(agent.dir!)}`, agent.problem ? 0 : 1],
    ["terminal", `${L.term}${L.truecolor ? ", true colour" : ", limited colour"}${L.utf8 ? "" : ", no UTF-8 locale so the dots may not show"}`, L.truecolor && L.utf8 ? 1 : 2],
    ["link", L.remote ? `over ${L.remote}, so it draws less often` : L.mux ? `local, inside ${L.mux}` : "local", L.remote ? 2 : 1],
  ]
  return { minds, dirs: sorted.map(([path, kind]) => ({ path, shown: tilde(path), kind })), found, configPath: tilde(CONFIG_FILE) }
}
