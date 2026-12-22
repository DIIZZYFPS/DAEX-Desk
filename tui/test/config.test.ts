// The TUI's view of DAEX's one config: it reads version 1 and 2, writes version 2, keeps what
// it does not know, and agrees with daexconfig.py (the Portal's reader) about all of it.
import { afterAll, describe, expect, test } from "bun:test"
import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, resolve } from "node:path"
import { hasSecret, loadConfig, merged, migrate, persist, resolveKey, saveConfig, saveSecret, viewOf } from "../src/config"
import type { Config } from "../src/engine/setup"
import { listModels } from "../src/detect"

const REPO = resolve(import.meta.dir, "../..")
const dir = mkdtempSync(join(tmpdir(), "daex-config-"))
afterAll(() => rmSync(dir, { recursive: true, force: true }))

const V1 = {
  you: "diizzy", endpoint: "http://127.0.0.1:8080/v1", model: "Qwen4-35B-A3B-UD-Q4_K_XL",
  root: "/home/diizzy/Projects/DAEX-Desk", budget: 0, maxTurns: 15, hands: ["read", "write", "run"],
  look: { scheme: "rose", space: "crop", fall: 2, boxes: "focus" },
}

const WIN = process.platform === "win32"
const PYTHON = (["python3", "python"].map((n) => Bun.which(n)).find((p) => {
  if (!p) return false
  try { return Bun.spawnSync([p, "-c", "import sys"]).exitCode === 0 } catch { return false }
})) ?? "python3"

/** what daexconfig.py makes of a file: (migrated and completed config, problems) */
function python(file: string): { cfg: any; problems: string[] } {
  const code = `import json,sys; sys.path.insert(0, ${JSON.stringify(REPO)}); import daexconfig
from pathlib import Path
cfg, problems = daexconfig.read(Path(sys.argv[1])); print(json.dumps({"cfg": cfg, "problems": problems}))`
  const out = Bun.spawnSync([PYTHON, "-c", code, file])
  if (out.exitCode !== 0) throw new Error(out.stderr.toString())
  return JSON.parse(out.stdout.toString())
}

describe("config", () => {
  test("version 1 is read as it always was", () => {
    const c = viewOf(V1)!
    expect(c).toMatchObject({ you: "diizzy", endpoint: "http://127.0.0.1:8080/v1", model: "Qwen4-35B-A3B-UD-Q4_K_XL",
      provider: "local", kind: "openai", root: "/home/diizzy/Projects/DAEX-Desk", budget: 0, maxTurns: 15,
      hands: ["read", "write", "run"] })
    expect(c.look.scheme).toBe("rose")
  })

  test("the TypeScript and Python migrations agree", () => {
    const file = join(dir, "v1.json")
    writeFileSync(file, JSON.stringify(V1))
    const fromV1 = python(file)
    writeFileSync(file, JSON.stringify(migrate(structuredClone(V1))))
    const fromTs = python(file)
    expect(fromTs.problems).toEqual([])
    expect(fromTs.cfg).toEqual(fromV1.cfg)
  })

  test("saving writes version 2, privately, and keeps what the TUI does not know", () => {
    const file = join(dir, "keep.json")
    writeFileSync(file, JSON.stringify({ ...migrate(structuredClone(V1)), portal: { lendModel: "off" }, extra: 1,
      providers: { ...migrate(structuredClone(V1)).providers, anthropic: { kind: "anthropic", key: "secret:anthropic" } } }))
    const c = loadConfig(file)!
    saveConfig({ ...c, maxTurns: 9, look: { ...c.look, scheme: "ash" } }, file)
    const raw = JSON.parse(readFileSync(file, "utf8"))
    if (!WIN) expect(statSync(file).mode & 0o777).toBe(0o600)
    expect(raw.version).toBe(2)
    expect(raw.agent.maxTurns).toBe(9)
    expect(raw.tui.look.scheme).toBe("ash")
    expect(raw.portal).toEqual({ lendModel: "off" })
    expect(raw.extra).toBe(1)
    expect(raw.providers.anthropic).toEqual({ kind: "anthropic", key: "secret:anthropic" })
    expect(raw.providers.embed.url).toBe("http://127.0.0.1:8090/v1")
    expect(python(file).problems).toEqual([])
  })

  test("a hosted model: the provider, the model and a reference to its key", () => {
    const file = join(dir, "hosted.json")
    const secrets = join(dir, "secrets.json")
    const c = viewOf(V1)!
    const key = saveSecret("anthropic", "sk-ant-test", secrets)
    expect(key).toBe("secret:anthropic")
    if (!WIN) expect(statSync(secrets).mode & 0o777).toBe(0o600)
    expect(hasSecret(key, secrets)).toBe(true)
    expect(hasSecret("secret:none", secrets)).toBe(false)
    const hosted: Config = { ...c, provider: "anthropic", kind: "anthropic", endpoint: "https://api.anthropic.com",
      model: "claude-sonnet-5-5", key }
    writeFileSync(file, JSON.stringify(V1))
    saveConfig(hosted, file)
    const raw = JSON.parse(readFileSync(file, "utf8"))
    expect(raw.providers.anthropic).toEqual({ kind: "anthropic", key: "secret:anthropic" })
    expect(raw.providers.local.url).toBe("http://127.0.0.1:8080/v1") // the local one stays, for later
    expect(raw.models.main).toEqual({ context: 0, provider: "anthropic", model: "claude-sonnet-5-5" })
    expect(JSON.stringify(raw)).not.toContain("sk-ant-test")
    expect(loadConfig(file)).toMatchObject({ provider: "anthropic", kind: "anthropic", model: "claude-sonnet-5-5",
      endpoint: "https://api.anthropic.com", key: "secret:anthropic" })
    expect(python(file).problems).toEqual([])
    // and back to the local server: the main model moves, the hosted provider is kept
    saveConfig({ ...hosted, provider: "local", kind: "openai", endpoint: "http://127.0.0.1:8080/v1", model: "qwen", key: undefined }, file)
    const back = JSON.parse(readFileSync(file, "utf8"))
    expect(back.models.main.provider).toBe("local")
    expect(back.providers.anthropic.key).toBe("secret:anthropic")
  })

  test("a key typed in setup goes to secrets.json; the Python side finds it there", () => {
    const xdg = join(dir, "xdg"), file = join(xdg, "daex/config.json"), secrets = join(xdg, "daex/secrets.json")
    const c: Config = { you: "me", endpoint: "https://api.anthropic.com", model: "claude-haiku-5-5", provider: "anthropic", kind: "anthropic",
      key: "secret:anthropic", newKey: "sk-ant-typed-0000", root: dir, budget: 0, maxTurns: 15, hands: ["read"],
      look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" } }
    const kept = persist(c, file, secrets)
    expect(kept.newKey).toBeUndefined()
    expect(kept.key).toBe("secret:anthropic")
    expect(readFileSync(file, "utf8")).not.toContain("sk-ant-typed")
    if (!WIN) expect(statSync(secrets).mode & 0o777).toBe(0o600)
    expect(resolveKey("secret:anthropic", secrets)).toBe("sk-ant-typed-0000")
    const raw = JSON.parse(readFileSync(file, "utf8"))
    expect(raw.providers.anthropic).toEqual({ kind: "anthropic", key: "secret:anthropic" }) // the default URL is not written
    // daexconfig.py, reading the same folder, gives the main model the same key
    const code = `import json,sys; sys.path.insert(0, ${JSON.stringify(REPO)}); import daexconfig
cfg, problems = daexconfig.read(); spec = daexconfig.model_for(cfg, "main")
print(json.dumps({"problems": problems, "kind": spec["kind"], "model": spec["model"], "url": spec.get("url"), "found": spec.get("key") == "sk-ant-typed-0000"}))`
    const out = Bun.spawnSync([PYTHON, "-c", code], { env: { ...process.env, XDG_CONFIG_HOME: xdg } })
    if (out.exitCode !== 0) throw new Error(out.stderr.toString())
    expect(JSON.parse(out.stdout.toString())).toEqual({ problems: [], kind: "anthropic", model: "claude-haiku-5-5", url: "https://api.anthropic.com", found: true })
  })

  test("a ChatGPT plan is saved with no key and no address, and Python reads it the same", () => {
    const xdg = join(dir, "xdg-chatgpt"), file = join(xdg, "daex/config.json")
    const c: Config = { you: "me", endpoint: "https://api.openai.com/v1", model: "gpt-6.2-sol", provider: "chatgpt", kind: "chatgpt",
      root: dir, budget: 0, maxTurns: 15, hands: ["read"], look: { scheme: "ash", space: "share", fall: 2, boxes: "focus" } }
    persist(c, file, join(xdg, "daex/secrets.json"))
    const raw = JSON.parse(readFileSync(file, "utf8"))
    expect(raw.providers.chatgpt).toEqual({ kind: "chatgpt" })
    expect(viewOf(raw)).toMatchObject({ provider: "chatgpt", kind: "chatgpt", endpoint: "https://api.openai.com/v1", model: "gpt-6.2-sol" })
    const code = `import json,sys; sys.path.insert(0, ${JSON.stringify(REPO)}); import daexconfig
cfg, problems = daexconfig.read(); spec = daexconfig.model_for(cfg, "main")
print(json.dumps({"problems": problems, "kind": spec["kind"], "url": spec["url"], "key": spec.get("key")}))`
    const out = Bun.spawnSync([PYTHON, "-c", code], { env: { ...process.env, XDG_CONFIG_HOME: xdg } })
    if (out.exitCode !== 0) throw new Error(out.stderr.toString())
    expect(JSON.parse(out.stdout.toString())).toEqual({ problems: [], kind: "chatgpt", url: "https://api.openai.com/v1", key: null })
  })

  test("an unfinished setup is no config", () => {
    expect(viewOf({ you: "me" })).toBeNull()
    expect(viewOf({ version: 2, you: "me", root: "/x", providers: {}, models: { main: null } })).toBeNull()
    expect(merged(null, viewOf(V1)!).version).toBe(2)
  })
})

describe("asking a hosted server for its models", () => {
  test("each kind gets its key in its own header, at its own path, and a refused key says so", async () => {
    const seen: { path: string; auth: string | null; xkey: string | null; version: string | null }[] = []
    const server = Bun.serve({
      port: 0,
      fetch(req) {
        const u = new URL(req.url), h = req.headers
        seen.push({ path: u.pathname + u.search, auth: h.get("authorization"), xkey: h.get("x-api-key"), version: h.get("anthropic-version") })
        if (h.get("x-api-key") === "bad" || h.get("authorization") === "Bearer bad") return new Response("{}", { status: 401 })
        return Response.json({ data: [{ id: "claude-haiku-5-5" }, { id: "vendor/model-x" }] })
      },
    })
    try {
      const base = `http://127.0.0.1:${server.port}`
      expect(await listModels(base, 2000, { kind: "anthropic", key: "k1" })).toEqual(["claude-haiku-5-5", "vendor/model-x"])
      expect(seen.at(-1)).toEqual({ path: "/v1/models?limit=1000", auth: null, xkey: "k1", version: "2023-06-01" })
      expect(await listModels(`${base}/api/v1`, 2000, { kind: "openai", key: "k2" })).toContain("vendor/model-x") // ids kept whole
      expect(seen.at(-1)).toEqual({ path: "/api/v1/models", auth: "Bearer k2", xkey: null, version: null })
      await listModels(`${base}/v1`, 2000) // a local server: no key at all
      expect(seen.at(-1)).toMatchObject({ auth: null, xkey: null })
      expect(listModels(base, 2000, { kind: "anthropic", key: "bad" })).rejects.toThrow("the key was refused")
    } finally {
      server.stop(true)
    }
  })
})
