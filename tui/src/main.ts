// DAEX in a terminal, on OpenTUI: a chat with the agent, with Icarus falling beside it.
//
//   bun src/main.ts [folder]     a new session, about that folder (default: the one set up)
//     --continue                 go back to the latest session instead (/resume picks any)
//     --setup                    run setup again          --fresh   ignore the remembered window
//     --still                    no motion                --stats   timing and output in a corner
//
// Ctrl+C stops an answer, or leaves when there is none. Ctrl+Q always leaves.
import { FrameBufferRenderable, RGBA, createCliRenderer, createClipboard, createHostClipboard, createRendererClipboardAdapter, createTextAttributes } from "@opentui/core"
import { LinkProbe } from "./probe"
import { appendFileSync, readFileSync, readdirSync, statSync } from "node:fs"
import { execFileSync } from "node:child_process"
import { userInfo } from "node:os"
import { basename, join, resolve } from "node:path"
import MAPS from "../assets/maps.png" with { type: "file" }
import { AgentConnector, getUsage, listDevices, listSessions, locateAgent, portalHealth, portalPort, tryAgent } from "./agent"
import { complete, expand, findFolder } from "./folders"
import { CONFIG_FILE, WINDOW_FILE, folderHere, hasSecret, listedProjects, loadConfig, persist, readJson, resolveKey, saveColours, tilde, writeJson } from "./config"
import { detect, listModels } from "./detect"
import { createApp, type Config, type Machine, type Remembered } from "./engine/app"
import { bytesFor, link } from "./link"
import { readPng } from "./png"
import { fromTerminal, macKeys } from "./keys"

const USAGE = [
  "DAEX in a terminal, on OpenTUI: a chat with the agent, with Icarus falling beside it.",
  "",
  "  daex [folder]                a new session, about that folder (or none open yet)",
  "    --continue                 go back to the latest session instead (/resume picks any)",
  "    --setup                    run setup again          --fresh   ignore the remembered window",
  "    --still                    no motion                --stats   timing and output in a corner",
  "",
  "Ctrl+C stops an answer, or leaves when there is none. Ctrl+Q always leaves.",
].join("\n")

const argv = process.argv.slice(2), arg = (s: string) => argv.includes(s)
if (arg("--help") || arg("-h")) {
  console.log(USAGE)
  process.exit(0)
}
if (!process.stdout.isTTY || !process.stdin.isTTY) {
  console.error("daex-tui needs a terminal. For one question without one: python daex.py \"…\"")
  process.exit(1)
}

// ---------- what you chose, what this window remembers ----------
const L = link()
let cfg = arg("--setup") ? null : loadConfig()
const folderArg = argv.find((a) => !a.startsWith("-"))
// the folder this window's sessions start with: the one named, else where it was started. The
// config's is only opened when it is chosen, in setup or settings
let opened = folderArg ? resolve(folderArg) : folderHere(process.cwd(), listedProjects())
if (folderArg && !statSync(opened, { throwIfNoEntry: false })?.isDirectory()) {
  console.error(`${folderArg} is not a folder`)
  process.exit(1)
}
// a home folder is opened when you say that you trust it, or have before: not by naming it here
const named = folderArg ? findFolder(opened, opened) : null
if (named && "problem" in named) {
  console.error(named.problem)
  process.exit(1)
}
const opens = named?.home && !listedProjects().includes(opened) ? opened : ""
if (opens) opened = ""
const remembered = arg("--fresh") ? null : readJson<Remembered>(WINDOW_FILE)

// ---------- the terminal ----------
const map = readPng(Buffer.from(readFileSync(MAPS)))
/** the keyboard layout macOS has chosen, by its name; "" if it does not say */
function macLayout(): string {
  try {
    const said = execFileSync("defaults", ["read", "com.apple.HIToolbox", "AppleSelectedInputSources"], { encoding: "utf8", timeout: 1000, stdio: ["ignore", "pipe", "ignore"] })
    return /"KeyboardLayout Name"\s*=\s*"?([^";]+)"?;/.exec(said)?.[1]?.trim() ?? ""
  } catch {
    return ""
  }
}
const r = await createCliRenderer({
  exitOnCtrlC: false,
  backgroundColor: "#030304",
  targetFps: L.fps.live,
  maxFps: L.fps.live * 2,
  useMouse: true,
  enableMouseMovement: !L.remote, // pointer movement is input traffic on a remote link
  exitSignals: [],
})

// ---------- the clipboard ----------
const hostClipboard = createHostClipboard(), clipboard = createClipboard({ host: hostClipboard, terminal: createRendererClipboardAdapter(r) })
/** through the terminal where it can, so it is still there after DAEX closes; over SSH that is the only right one */
async function copy(text: string): Promise<boolean> {
  try {
    if (r.capabilities?.osc52_support === "supported" && r.copyToClipboardOSC52(text)) return true
    const did = await clipboard.writeText(text, { destination: L.remote ? "terminal-only" : "all-available" })
    return did.host.status === "written" || did.terminal.status === "attempted"
  } catch {
    return false
  }
}
/** Ctrl+V and the middle button: terminals that hand them to the program do not paste by themselves */
async function pasteFrom(selection: "clipboard" | "primary") {
  if (L.remote) return app.say("Paste with your terminal's own keys, such as Ctrl+Shift+V: the clipboard is on its side."), wake()
  const got = await hostClipboard.read({ preferredTypes: ["text/plain;charset=utf-8", "text/plain"], selection }).catch(() => null)
  if (got?.status === "read") app.paste(new TextDecoder().decode(got.representation.bytes))
  else if (selection === "clipboard") app.say(got?.status === "empty" ? "There is no text on the clipboard." : "The clipboard could not be read: try your terminal's own keys, such as Ctrl+Shift+V.")
  wake()
}

// over SSH the link is measured, and pacing follows what it can carry (see probe.ts). An explicit DAEX_TUI_KBPS wins
const probe = L.remote && !process.env.DAEX_TUI_KBPS
  ? new LinkProbe((s) => {
      try {
        return !!(r as any).nativeSession?.write(new TextEncoder().encode(s))
      } catch {
        return false
      }
    }, 64_000) // a slow start: a fast link proves itself within seconds, a slow one is never flooded
  : null
if (probe) r.prependInputHandler((seq) => probe.input(seq, performance.now()))
// once the link has answered, frames are limited by what it carries, not by a fixed guess
const MEASURED = { live: 30, rest: 30, blur: 2 }

let machine: Machine | null = null, detecting = false
let agent: AgentConnector | null = null
const startAgent = (c: Config, session: string | null = null) => {
  agent?.close()
  agent = new AgentConnector({ ...c, root: opened }, (e) => {
    app.onAgent(e)
    wake()
  }, session)
  agent.start()
}

const app = createApp(
  {
    map,
    size: () => [r.width, r.height],
    aspect: () => {
      const p = r.resolution
      return p?.width && p?.height ? p.height / r.height / (p.width / r.width) : 2
    },
    now: () => performance.now(),
    reduced: arg("--still") || !!process.env.REDUCE_MOTION,
    user: userInfo().username,
    quant: L.quant,
    link: L.remote ? `over ${L.remote}` : "",
    keys: macKeys(process.platform, process.env, macLayout),
    ask: (text) => agent?.ask(text),
    stop: () => agent?.stop(),
    forget: () => agent?.forget(),
    decide: (id, approve, always, scope) => agent?.decide(id, approve, always, scope),
    openProject: (name) => agent?.openProject(name),
    setMode: (mode) => agent?.setMode(mode) ?? false,
    openSession: (id, root) => {
      agent?.openSession(id, root)
      pollSessions(500)
    },
    deleteSession: (id) => {
      agent?.deleteSession(id)
      pollSessions(1_500)
    },
    startWorker: (name, task) => {
      agent?.startWorker(name, task)
      pollSessions(1_500)
    },
    startLead: (lead, task) => {
      agent?.startLead(lead, task)
      pollSessions(1_500)
    },
    setBudget: (limit) => {
      agent?.setBudget(limit)
      pollSessions(1_000)
    },
    land: () => agent?.land(),
    openTeam: (open) => {
      agent?.openTeam(open)
      pollSessions(0)
    },
    teamSay: (to, text) => {
      agent?.teamSay(to, text)
      pollSessions(1_500)
    },
    decideDevice: (node, allow, approve) => agent?.decideDevice(node, allow, approve),
    copy: (text) => copy(text).finally(() => wake()),
    // only http(s) addresses get here (links.ts). They come from a model, so never through a shell
    openLink: (url) => {
      const open = process.platform === "darwin" ? ["open", url] : process.platform === "win32" ? ["rundll32", "url.dll,FileProtocolHandler", url] : ["xdg-open", url]
      const screen = process.platform !== "linux" || process.env.DISPLAY || process.env.WAYLAND_DISPLAY
      if (!L.remote && screen)
        try {
          Bun.spawn(open, { stdin: "ignore", stdout: "ignore", stderr: "ignore" }).unref()
          return "opened"
        } catch {} // no opener here
      void copy(url)
      return "copied"
    },
    // a request waits for you: the bell marks the tab or window in most terminals, even when another one is in front
    bell: () => {
      try {
        ;(r as any).nativeSession?.write(new TextEncoder().encode("\x07")) ?? process.stdout.write("\x07")
      } catch {}
    },
    folder: () => opened,
    opens,
    menus: {
      models: async () => {
        const got = (await daexLines(["config", "models", "--json"], 45_000)).at(-1)
        wake()
        return got?.ok ? { providers: got.providers, roles: got.roles } : null
      },
      useModel: async (role, provider, model) => {
        const r = (await daexLines(["config", "use", provider, ...(model ? [model] : []), "--role", role, "--json"], 45_000)).at(-1)
        wake()
        return r?.ok ? "" : r?.problem || "it could not be written"
      },
      saveColours: (scheme, accent) => {
        try {
          saveColours(scheme, accent)
        } catch (e: any) {
          app.say(`The colours hold for this window only: ${e?.message ?? e}`)
        }
      },
      devices: () => listDevices().finally(() => wake()),
      setDevice: async (name, change) => (agent ? agent.setDevice(name, change).finally(() => wake()) : null),
      completeFolder: (typed, base) => complete(typed, base || process.cwd()),
      findFolder: (typed, base) => findFolder(typed, base || process.cwd()),
      leads: (root) => {
        try {
          return readdirSync(join(root, ".daex", "leads")).filter((f) => f.endsWith(".json")).map((f) => f.slice(0, -5))
        } catch {
          return []
        }
      },
      rename: async (id, title) => {
        const problem = agent ? await agent.rename(id, title) : "Not connected yet."
        pollSessions(0)
        setTimeout(wake, 0)
        return problem
      },
      usage: (session) => getUsage(session).finally(() => wake()),
      portal: async () => {
        const h = await portalHealth()
        wake()
        return h && { ...h, port: portalPort() }
      },
    },
    quit: () => quit(),
    save: (c) => {
      let kept = c
      try {
        kept = { ...c, key: persist(c).key, newKey: undefined }
      } catch {}
      const before = cfg
      cfg = kept
      // the Portal restarts the agent itself when the config's model or limits change; the
      // folder is this connection's own
      if (!before || before.root !== kept.root) (opened = kept.root), startAgent(kept)
    },
    setup: {
      machine: () => machine,
      detect: () => {
        if (detecting) return
        detecting = true
        detect().then((m) => {
          machine = m
          detecting = false
          wake()
        })
      },
      folder: (v) => {
        const p = expand(v, process.cwd())
        try {
          return statSync(p).isDirectory() ? p : null
        } catch {
          return null
        }
      },
      tilde,
      agents: {
        list: () => daexLines(["agent", "list", "--json"]).then((r) => r.at(-1)?.agents ?? []).finally(() => wake()),
        check: async (name, add) => {
          const r = (await daexLines(["agent", add ? "add" : "check", name, "--json"], add ? 1_800_000 : 90_000)).at(-1)
          wake()
          return { ok: !!r?.ok, text: r?.text ?? r?.problem ?? "it did not answer" }
        },
      },
      hasKey: (ref) => hasSecret(ref),
      config: {
        read: async () => {
          const out = await daexText(["config", "show", "--json"])
          try {
            return { ok: true, cfg: JSON.parse(out), path: tilde(CONFIG_FILE) }
          } catch {
            return { ok: false, problem: out.trim().split("\n").at(-1) || "daex config show gave nothing" }
          }
        },
        set: async (path, value) => {
          const r = (await daexLines(["config", value === null ? "unset" : "set", path, ...(value === null ? [] : [value]), "--json"])).at(-1)
          return { ok: !!r?.ok, problems: r?.problems ?? (r?.problem ? [r.problem] : []), moved: r?.moved }
        },
      },
      reload: () => {
        const c = loadConfig()
        if (c && cfg && c.root !== cfg.root) (opened = c.root), startAgent(c) // the folder is this window's own to send
        if (c) cfg = c
        return c
      },
      signIn: async (provider) => {
        // already signed in: its models; otherwise the browser signs in (daexcli.py login)
        try {
          const now = await daexLines(["login", provider, "--status", "--json"])
          const s = now.at(-1)
          if (s?.signedIn) return { ok: !s.problem, email: s.email, models: s.models ?? [], problem: s.problem }
          const done = await daexLogin(provider, 660_000)
          return done ? { ok: !!done.ok, email: done.email, models: done.models ?? [], problem: done.problem } : { ok: false, problem: "the sign-in ended without an answer" }
        } finally {
          wake()
        }
      },
      cancelSignIn: () => cancelLogin(),
      listModels: async (endpoint, kind, keyOrRef) => {
        const key = keyOrRef && (keyOrRef.startsWith("secret:") || keyOrRef.startsWith("env:")) ? resolveKey(keyOrRef) : keyOrRef
        if (!key) return []
        try {
          return await listModels(endpoint, 8000, { kind, key })
        } catch {
          return []
        } finally {
          wake()
        }
      },
      check: async (i, c) => {
        if (i === 0 && c.kind === "chatgpt") {
          const s = (await daexLines(["login", "chatgpt", "--status", "--json"])).at(-1)
          if (!s?.signedIn) return { ok: false, text: "Not signed in to ChatGPT.", detail: "choose it again to sign in, or: daex login chatgpt" }
          if (s.problem) return { ok: false, text: "ChatGPT did not answer.", detail: s.problem }
          if (s.models?.length && !s.models.includes(c.model)) return { ok: false, text: `${c.model} is not on this plan.`, detail: `it has ${s.models.slice(0, 4).join(", ")}` }
          return { ok: true, text: `signed in as ${s.email ?? "you"}, and ${c.model} is there` }
        }
        if (i === 0) {
          const local = c.kind === "openai" && !c.key
          const key = c.newKey ?? resolveKey(c.key)
          if (!local && !key) return { ok: false, text: "There is no key for it.", detail: `${c.key ?? "no key"} is empty: choose it again and paste the key` }
          try {
            // listing the models costs nothing, and says the key is accepted
            const models = await listModels(c.endpoint, local ? 4000 : 10000, local ? undefined : { kind: c.kind as "openai" | "anthropic", key })
            if (!local && models.length && !models.includes(c.model))
              return { ok: false, text: `${c.model} is not one this key can use.`, detail: `it can use ${models.slice(0, 4).join(", ")}${models.length > 4 ? "…" : ""}` }
            return { ok: true, text: local ? `the model answers${models[0] ? `: ${models[0]}` : ""}` : `the key works, and ${c.model} is there` }
          } catch (e: any) {
            return { ok: false, text: "The model did not answer.", detail: String(e?.message ?? e) }
          }
        }
        if (i === 1) {
          try {
            const kept = persist(c)
            Object.assign(c, { key: kept.key, newKey: undefined })
            return { ok: true, text: `wrote ${tilde(CONFIG_FILE)}` }
          } catch (e: any) {
            return { ok: false, text: "Could not write the config.", detail: String(e?.message ?? e) }
          }
        }
        const res = await tryAgent(c)
        if (!res.ok) return { ok: false, text: "The agent did not start.", detail: res.detail }
        cfg = { ...c }
        if (c.root) opened = c.root
        startAgent(cfg)
        return { ok: true, text: c.root ? `the agent starts, and can read ${basename(c.root)}` : "the agent starts" }
      },
    },
  },
  cfg,
)
if (cfg) {
  app.recall(remembered)
  const c = cfg
  if (arg("--continue")) listSessions(true).then((s) => startAgent(c, s.find((x) => !x.agent && !x.discord)?.id ?? null), () => startAgent(c))
  else startAgent(c)
}

// what the other sessions are doing: often while it is looked at or something works, else now and then
let polling: Timer | null = null
function pollSessions(wait: number) {
  if (polling) clearTimeout(polling)
  const mine = (polling = setTimeout(async () => {
    const now = await listSessions().catch(() => null) // the Portal is away: the list stays as it was
    if (polling !== mine) return // asked again meanwhile: that one is newer
    if (now && app.config && !app.inSetup) {
      app.onSessions(now)
      if (app.watching) wake()
    }
    pollSessions(app.watching ? 1_500 : 5_000)
  }, wait))
  polling.unref()
}
pollSessions(1_000)

let signInProc: ReturnType<typeof Bun.spawn> | null = null
function cancelLogin() {
  if (!signInProc) return
  try {
    signInProc.kill()
  } catch {}
  signInProc = null
}

/** run `daex login PROVIDER --json` and return as soon as its final `{"ok": ...}` line arrives,
 *  without blocking on stdout EOF or dropping stderr if Python exits unexpectedly */
async function daexLogin(provider: string, ms = 660_000): Promise<any> {
  cancelLogin()
  const home = await locateAgent()
  if (!home.python || !home.dir) return { ok: false, problem: home.problem || "the agent's code was not found" }
  const p = Bun.spawn([home.python, join(home.dir, "daexcli.py"), "login", provider, "--json"], {
    stdout: "pipe", stderr: "pipe", stdin: "ignore",
  })
  signInProc = p
  const timer = setTimeout(() => {
    try { p.kill() } catch {}
  }, ms)
  const errPromise = new Response(p.stderr).text().catch(() => "")
  let buf = ""
  const reader = p.stdout.getReader()
  const dec = new TextDecoder()
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (value) buf += dec.decode(value, { stream: true })
      const parts = buf.split("\n")
      buf = done ? "" : parts.pop() ?? ""
      for (const line of parts) {
        const s = line.trim()
        if (!s) continue
        try {
          const j = JSON.parse(s)
          if (j && typeof j === "object" && "ok" in j) return j
        } catch {}
      }
      if (done) break
    }
    const err = (await errPromise).trim().split("\n").filter(Boolean).at(-1)
    return { ok: false, problem: err || "the sign-in ended without an answer" }
  } finally {
    clearTimeout(timer)
    reader.releaseLock()
    if (signInProc === p) signInProc = null
  }
}

/** run daexcli.py with --json, and its JSON lines (signing in waits for the browser) */
async function daexText(args: string[], ms = 30_000): Promise<string> {
  const home = await locateAgent()
  if (!home.python || !home.dir) return JSON.stringify({ ok: false, problem: home.problem || "the agent's code was not found" })
  const p = Bun.spawn([home.python, join(home.dir, "daexcli.py"), ...args], { stdout: "pipe", stderr: "pipe", stdin: "ignore" })
  const timer = setTimeout(() => p.kill(), ms)
  const out = await new Response(p.stdout).text()
  clearTimeout(timer)
  await p.exited
  return out
}

async function daexLines(args: string[], ms = 30_000): Promise<any[]> {
  const out = await daexText(args, ms)
  const lines = out.split("\n").flatMap((l) => {
    try {
      return l.trim() ? [JSON.parse(l)] : []
    } catch {
      return []
    }
  })
  return lines.length ? lines : [{ ok: false, problem: `no answer from daex ${args[0]}` }]
}

// ---------- drawing ----------
const fb = new FrameBufferRenderable(r, {
  id: "daex",
  width: r.width,
  height: r.height,
  onMouseDown: (e) => {
    if (e.button === 1) return void pasteFrom("primary") // as a middle click does elsewhere on Linux
    if (e.button !== 0) return
    app.grab(e.x, e.y)
    wake()
  },
  onMouseDrag: (e) => {
    app.drag(e.x, e.y)
    wake()
  },
  onMouseUp: (e) => {
    if (e.button !== 0) return
    app.drop(e.x, e.y)
    wake()
  },
  onMouseMove: (e) => app.point(e.x, e.y),
  onMouseScroll: (e) => {
    app.wheel(e.scroll?.direction === "up" ? -1 : 1)
    wake()
  },
})
r.root.add(fb)
const colours = new Map<number, RGBA>()
const col = (v: number) => {
  let c = colours.get(v)
  if (!c) {
    if (colours.size > 6000) colours.clear()
    colours.set(v, (c = RGBA.fromInts(v >> 16, (v >> 8) & 255, v & 255, 255)))
  }
  return c
}
const VOID = col(0x030304), DIMC = col(0x8a857c), PANEL = col(0x101012)
const glyphs = new Map<number, string>()
const chr = (c: number) => glyphs.get(c) ?? (glyphs.set(c, String.fromCharCode(c)), glyphs.get(c)!)

// Every cell is written every frame: OpenTUI already sends only what changed, and a second
// memory of the screen here goes stale when a resize meets a focus change. `seen` only counts
// changes, to estimate what the frame costs on the wire.
const UNDERLINE = createTextAttributes({ underline: true })
let seen = { ch: new Uint16Array(0), fg: new Uint32Array(0) }
let ms = 0, worst = 0, fps = 0, frames = 0, tFps = 0, bytesAvg = 0, focused = true, timer: Timer | null = null, stopped = false
let stats = arg("--stats")

let drawErrors = 0
function draw() {
  timer = null
  if (stopped) return
  // the link is known to be behind: draw nothing until it has caught up, since another frame would only wait in line
  if (probe?.behind(performance.now())) {
    probe.tick(performance.now())
    timer = setTimeout(draw, 15)
    return
  }
  try {
    paint()
  } catch (e) {
    // one bad frame must not stop the drawing for good: note it, and keep going
    if (drawErrors++ < 3 && process.env.DAEX_TUI_LOG) appendFileSync(process.env.DAEX_TUI_LOG, JSON.stringify({ error: String((e as Error)?.stack ?? e) }) + "\n")
    next(performance.now(), 0)
  }
}
function paint(artDue = true) {
  const t0 = performance.now(), b = fb.frameBuffer
  if (r.width < 60 || r.height < 18) {
    b.clear(VOID)
    b.drawText("DAEX needs at least 60 × 18", 1, 1, DIMC)
    b.drawText(`this window is ${r.width} × ${r.height}`, 1, 2, DIMC)
    r.requestRender()
    return next(t0, 0)
  }
  if (b.width !== r.width || b.height !== r.height) {
    fb.width = r.width
    fb.height = r.height
  }
  const o = app.frame(t0, artDue), N = o.w * o.h, W = Math.min(o.w, b.width), H = Math.min(o.h, b.height)
  if (seen.ch.length !== N) seen = { ch: new Uint16Array(N), fg: new Uint32Array(N) }
  let changed = 0
  for (let y = 0; y < H; y++)
    for (let x = 0; x < W; x++) {
      const i = y * o.w + x, c = o.ch[i]!, f = o.fg[i]!
      if (c !== seen.ch[i] || (c !== 32 && f !== seen.fg[i])) changed++
      b.setCell(x, y, chr(c), col(f), o.bg[i] === 0x030304 ? VOID : col(o.bg[i]!), o.lk[i] ? UNDERLINE : 0)
    }
  seen.ch.set(o.ch)
  seen.fg.set(o.fg)
  const bytes = bytesFor(changed, L.truecolor)
  bytesAvg += (bytes - bytesAvg) * 0.2
  const d = performance.now() - t0
  ms += (d - ms) * 0.1
  worst = Math.max(worst * 0.995, d)
  frames++
  if (t0 - tFps > 1000) {
    fps = (frames * 1000) / (t0 - tFps)
    frames = 0
    tFps = t0
    if (probe) probe.usage = bytesAvg * fps
    if (process.env.DAEX_TUI_LOG) appendFileSync(process.env.DAEX_TUI_LOG, JSON.stringify({ fps: +fps.toFixed(1), ms: +ms.toFixed(1), worst: +worst.toFixed(1), kBps: +((bytesAvg * fps) / 1000).toFixed(1), w: o.w, h: o.h, ...(probe && { lag: Math.round(probe.lag), base: Math.round(probe.base), budget: Math.round(probe.budget / 1000), answered: probe.answered }) }) + "\n")
  }
  if (stats) overlay([`${o.w}×${o.h}  ${fps.toFixed(0)} fps  ${ms.toFixed(1)} ms  worst ${worst.toFixed(0)}  ~${((bytesAvg * fps) / 1000).toFixed(0)} kB/s${L.remote ? "  " + L.remote : ""}${probe?.answered ? `  lag ${probe.lag.toFixed(0)}/${probe.base.toFixed(0)} ms  budget ${(probe.budget / 1000).toFixed(0)} kB/s` : probe ? "  unmeasured" : ""}`], o.h - 1, o.w)
  r.requestRender()
  probe?.tick(performance.now())
  if (artDue) next(t0, bytes)
}
function overlay(lines: string[], y: number, w: number) {
  lines.forEach((s, j) => {
    for (let i = 0; i < s.length + 2; i++) {
      const x = w - s.length - 3 + i
      if (x >= 0) fb.frameBuffer.setCell(x, y + j, s[i - 1] ?? " ", DIMC, PANEL)
    }
  })
}
// moving or resting: 30 a second; not looked at: 2 (less over SSH; see link.ts). A frame that would send
// more than the link's budget delays the next one, so a slow link gets fewer, whole frames.
const next = (t0: number, bytes: number) => {
  const measured = probe?.answered, F = measured ? MEASURED : L.fps, budget = probe ? probe.budget : L.budget
  const f = !focused ? F.blur : app.pace() === "live" ? F.live : F.rest
  const wait = Math.max(1000 / f, (bytes / budget) * 1000) - (performance.now() - t0)
  if (!timer) timer = setTimeout(draw, Math.max(1, wait))
}
// over a remote link a key or an answer draws only the words, at once; the art keeps its own pace (see app.frame)
let textTimer: Timer | null = null
const wake = () => {
  if (L.remote) {
    if (!textTimer && !stopped)
      textTimer = setTimeout(() => {
        textTimer = null
        if (stopped) return
        try {
          paint(false)
        } catch {}
      }, 0)
    return
  }
  if (timer) clearTimeout(timer)
  timer = setTimeout(draw, 0)
}

// ---------- leaving: put the terminal back, and remember the window ----------
const save = () => {
  if (!app.config || app.inSetup) return
  try {
    writeJson(WINDOW_FILE, app.remember())
  } catch {}
}
function quit() {
  if (stopped) return
  stopped = true
  if (timer) clearTimeout(timer)
  cancelLogin()
  save()
  agent?.close()
  r.destroy()
  setTimeout(() => process.exit(0), 300) // leave time for the terminal to be put back
}

// ---------- keys ----------
r.keyInput.on("keypress", (k: any) => {
  if (k.ctrl && k.name === "q") return quit()
  if (k.ctrl && !k.shift && k.name === "v") return void pasteFrom("clipboard")
  if (k.ctrl && k.name === "c") {
    if (app.copyAgain()) return wake() // text is chosen: this means copy, not leave
    if (app.busy) {
      agent?.stop()
      return wake()
    }
    return quit()
  }
  if (k.name === "f12") {
    stats = !stats
    return wake()
  }
  const key = fromTerminal(k)
  if (key === "paste") return void pasteFrom("clipboard")
  if (key === "copy") app.copyAgain()
  else if (key) app.press(key)
  wake()
})
r.keyInput.on("paste", (e: any) => {
  app.paste(e.text ?? new TextDecoder().decode(e.bytes ?? new Uint8Array()))
  wake()
})
r.on("resize", (w: number, h: number) => {
  fb.width = w
  fb.height = h
  app.resize()
  wake()
})
r.on("focus", () => {
  focused = true
  wake()
})
r.on("blur", () => (focused = false))
for (const s of ["SIGTERM", "SIGHUP", "SIGINT"] as const) process.on(s, quit) // SIGHUP: the SSH link dropped
setInterval(save, 20_000).unref()

draw()
setTimeout(() => {
  app.resize()
  wake()
}, 400) // the terminal answers with its pixel size a moment after start
