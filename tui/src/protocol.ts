// The DAEX event protocol, v1 (ADR-0003), as the TUI speaks it. The schema in
// ../../schema/v1/events.json is the source of truth; these types follow it by hand until
// they are generated from it. The engine never sees envelopes: toAgentEvent turns them into
// the engine's own AgentEvent, which is the adapter's job in ADR-0003.
import type { AgentEvent } from "./engine/app"

export const V = 1

export interface Envelope<D = Record<string, any>> {
  v: number
  id: number
  ts: string
  stream: string
  scope: { conversation: string; visibility: "private" | "shared" | "public" }
  actor: { kind: string; name: string }
  type: string
  data: D
}

export type Turn = number | null

export interface Project { name: string; root: string }
/** what answers: its provider's name in the config, and whether it runs here or is hosted */
export interface ModelInfo { provider?: string; kind?: string; model?: string; local?: boolean }
export interface Usage { input: number; cached: number; output: number }
export interface CoreHello { session: string; conversation: string; surface: string; root: string | null; project?: string | null; projects?: Project[]; restored: number; connection?: string; last?: number; endpoint?: string; model?: ModelInfo; budget?: number; max_turns?: number; hands?: string[]; mode?: Mode; turns?: number[]
  agent?: Who; agents?: AgentInfo[]; parent?: string; branch?: string }
/** another agent than Icarus, answering in a session of its own */
export interface Who { name: string; title: string; model?: string }
/** an agent a task can be handed to */
export interface AgentInfo { name: string; title: string; installed: boolean }
/** a worker was started, or not; its work landed, or not */
export interface WorkerStatus { session: string | null; agent: string; state: "working" | "failed" | "landed" | "paused" | "budget"; text: string; task?: string; branch?: string }
/** what changes and commands do: refused, asked about, or only the risky ones asked about */
export type Mode = "read" | "ask" | "auto"
/** a question taken by the session, sent to everyone following it */
export interface MessageUserEcho { turn: number; text: string; ref?: number | string | null; connection?: string | null }
export interface Status {
  turn: Turn
  kind: "thinking" | "tool" | "context" | "memory" | "approval" | "note"
  text: string
  tool?: { name: string; args: string; output: string; chars: number }
  context?: { tokens: number; budget: number; high: number; trims: number }
}
export interface MessageFinal { turn: Turn; text: string; done: boolean; reason: string; turns: number }
export type ErrorCode = "stopped" | "model" | "internal" | "protocol" | "unsupported" | "fatal" | "conflict"
/** an action waiting for a person; the first approval.decision from any client wins */
export interface ApprovalRequest { id: string; turn: Turn; tool: string; summary: string; detail: string; risk: "write" | "execute" | "sensitive"; project: string; expires: string; worker?: AskingWorker; kinds?: { ids: string[]; label: string } }
/** how far an approval goes beyond the one request: all of its kind, from this agent or every agent of the chat */
export type Scope = "agent" | "team"
/** set where an agent asks in the chat it was started from; its own session has the request itself */
export interface AskingWorker { session: string; name: string; title: string }
/** how a request ended, sent to every follower */
/** the project open in the conversation changed (null: none is open) */
export interface SessionProject { project: string | null; root: string | null; by: string; projects?: Project[] }
/** an unknown device on the tailnet asked to connect; this machine answers with device.decision */
export interface DeviceRequest { node: string; login?: string | null; address: string; first?: string }
export interface DeviceDecided { node: string; decision: "allowed" | "denied" | "gone"; by: string; may?: string[] }
export interface ApprovalDecided { id: string; turn: Turn; decision: "approved" | "denied" | "expired" | "cancelled"; by: string; connection?: string | null; always?: boolean; reason?: string; granted?: { scope: Scope; label: string } }
export interface ErrorData { turn: Turn; code: ErrorCode; message: string }

/** what this surface tells the core in its hello: plain text, no streaming, answers approvals */
export const TUI_HELLO: ClientHello = {
  surface: "text",
  caps: { markdown: false, streaming: "none", actions: false, audio: false, approvals: true },
}

/** a client's hello: its surface, and which session to follow (see the schema's client_hello) */
export interface ClientHello {
  surface: "text" | "voice" | "mobile"
  caps: Record<string, unknown>
  session?: string
  new?: boolean // a session of its own, rather than the latest
  root?: string
  since?: number
  agent?: { endpoint?: string; budget?: number; max_turns?: number; hands?: string[] }
}

export type ClientEvent =
  | { type: "hello"; data: ClientHello }
  | { type: "message.user"; data: { text: string; ref?: number | string } }
  | { type: "turn.control"; data: { action: "stop" | "pause" | "resume"; turn?: number } }
  | { type: "session.new"; data: Record<string, never> }
  | { type: "approval.decision"; data: { id: string; decision: "approve" | "deny"; always?: boolean; scope?: Scope; reason?: string } }
  | { type: "project.open"; data: { project: string | null } }
  | { type: "mode.set"; data: { mode: Mode } }
  | { type: "session.delete"; data: { session: string } }
  | { type: "session.rename"; data: { session: string; title: string } }
  | { type: "device.set"; data: { name: string; may?: string[]; remove?: true } }
  | { type: "worker.start"; data: { agent?: string; lead?: string; task: string; project?: string; mode?: Mode } }
  | { type: "worker.land"; data: Record<string, never> }
  | { type: "budget.set"; data: { limit?: string } }
  | { type: "team.open"; data: { open: boolean } }
  | { type: "team.say"; data: { to: string; text: string } }
  | { type: "device.decision"; data: { node: string; decision: "allow" | "deny"; approve?: boolean } }

/** one line to send: the client's events carry no id, the core numbers only its own */
export function encode(e: ClientEvent): string {
  return JSON.stringify({ v: V, ts: new Date().toISOString(), type: e.type, data: e.data })
}

/** one line received, or null if it is not a v1 envelope */
export function decode(line: string): Envelope | null {
  let m: any
  try {
    m = JSON.parse(line)
  } catch {
    return null
  }
  if (!m || typeof m !== "object" || m.v !== V || typeof m.type !== "string" || typeof m.id !== "number") return null
  if (!m.data || typeof m.data !== "object") return null
  return m as Envelope
}

const party = (p: any) => ({ name: String(p?.name ?? ""), session: p?.session ? String(p.session) : null })

export type Translated =
  | { event: AgentEvent; ends?: boolean } // ends: the running turn is over
  | { fatal: string } // the bridge cannot run; it exits after this
  | { ignored: string } // nothing for the engine: unknown, or an error outside any turn

/** an envelope as the engine's event. Unknown types are ignored, so the schema can grow. */
export function toAgentEvent(e: Envelope): Translated {
  const d = e.data as any
  switch (e.type) {
    case "hello":
      return { event: { type: "ready", restored: Number((d as CoreHello).restored) || 0, budget: Number((d as CoreHello).budget) || undefined,
        ...((d as CoreHello).model && { model: (d as CoreHello).model }),
        ...((d as CoreHello).session && { session: (d as CoreHello).session }),
        ...((d as CoreHello).mode && { mode: (d as CoreHello).mode }),
        ...((d as CoreHello).agent && { who: (d as CoreHello).agent, parent: (d as CoreHello).parent }),
        ...((d as CoreHello).hands && { hands: (d as CoreHello).hands }),
        ...((d as CoreHello).agents && { agents: (d as CoreHello).agents }),
        ...("project" in d && { project: (d as CoreHello).project ?? null, root: (d as CoreHello).root ?? null, projects: (d as CoreHello).projects ?? [] }) } }
    case "status": {
      const s = d as Status
      if (s.kind === "thinking") return { event: { type: "infer" } }
      if (s.kind === "tool" && s.tool)
        return { event: { type: "step", name: s.tool.name, args: s.tool.args, phrase: s.text, output: s.tool.output, chars: s.tool.chars } }
      if (s.kind === "context" && s.context) return { event: { type: "context", ...s.context } }
      // memory at work (summarising, recalling), and a worker's words on the way, show as steps of the turn
      if (s.kind === "memory" || s.kind === "approval" || s.kind === "note") return { event: { type: "step", name: s.kind, args: "", phrase: s.text, output: "", chars: 0 } }
      return { ignored: `status ${s.kind}` }
    }
    case "message.final": {
      const f = d as MessageFinal
      return { event: { type: "reply", text: f.text, done: f.done, reason: f.reason, turns: f.turns }, ends: true }
    }
    case "error": {
      const x = d as ErrorData
      if (x.code === "fatal") return { fatal: x.message }
      if (x.turn === null || x.turn === undefined) return { ignored: `${x.code}: ${x.message}` }
      if (x.code === "stopped") return { event: { type: "stopped" }, ends: true }
      return { event: { type: "error", message: x.message }, ends: true }
    }
    case "session.reset":
      return { event: { type: "reset" } }
    case "session.project": {
      const x = d as SessionProject
      return { event: { type: "project", name: x.project, root: x.root, by: x.by, projects: x.projects } }
    }
    case "session.mode":
      return { event: { type: "mode", mode: d.mode, by: String(d.by ?? "local") } }
    case "worker.status":
      return { event: { type: "worker", session: d.session ?? null, state: (d as WorkerStatus).state, text: String(d.text ?? "") } }
    case "team.report":
      return { event: { type: "report", from: ((d.messages ?? []) as any[]).map((m) => ({ title: String(m.title), name: String(m.name), kind: String(m.kind), text: String(m.text ?? "") })) } }
    case "team.channel":
      return { event: { type: "channel", root: String(d.root ?? "") } }
    case "team.message":
      return { event: { type: "said", line: { id: e.id, at: Date.parse(e.ts), kind: String(d.kind), from: party(d.from), to: party(d.to), text: String(d.text ?? ""), files: Number(d.changes?.files?.length ?? 0), approval: !!d.approval } } }
    case "device.request": {
      const x = d as DeviceRequest
      return { event: { type: "device", node: x.node, login: x.login ?? null, address: x.address } }
    }
    case "device.decision": {
      const x = d as DeviceDecided
      return { event: { type: "deviceDecided", node: x.node, decision: x.decision, by: x.by } }
    }
    case "approval.request": {
      const r = d as ApprovalRequest
      return { event: { type: "approval", id: r.id, tool: r.tool, summary: r.summary, detail: r.detail, risk: r.risk, expires: r.expires, ...(r.worker && { worker: r.worker }), ...(r.kinds?.label && { kinds: r.kinds.label }) } }
    }
    case "approval.decision": {
      const x = d as ApprovalDecided
      return { event: { type: "decided", id: x.id, decision: x.decision, by: x.by, always: !!x.always, ...(x.granted && { granted: x.granted }) } }
    }
    default:
      return { ignored: e.type }
  }
}
