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

export interface CoreHello { session: string; conversation: string; surface: string; root: string; restored: number; connection?: string; last?: number; endpoint?: string; budget?: number; max_turns?: number }
/** a question taken by the session, sent to everyone following it */
export interface MessageUserEcho { turn: number; text: string; ref?: number | string | null; connection?: string | null }
export interface Status {
  turn: Turn
  kind: "thinking" | "tool" | "context" | "memory"
  text: string
  tool?: { name: string; args: string; output: string; chars: number }
  context?: { tokens: number; budget: number; high: number; trims: number }
}
export interface MessageFinal { turn: Turn; text: string; done: boolean; reason: string; turns: number }
export type ErrorCode = "stopped" | "model" | "internal" | "protocol" | "unsupported" | "fatal"
export interface ErrorData { turn: Turn; code: ErrorCode; message: string }

/** what this surface tells the core in its hello: plain text, no streaming, no approvals yet */
export const TUI_HELLO: ClientHello = {
  surface: "text",
  caps: { markdown: false, streaming: "none", actions: false, audio: false, approvals: false },
}

/** a client's hello: its surface, and which session to follow (see the schema's client_hello) */
export interface ClientHello {
  surface: "text" | "voice" | "mobile"
  caps: Record<string, unknown>
  session?: string
  root?: string
  since?: number
  agent?: { endpoint?: string; budget?: number; max_turns?: number }
}

export type ClientEvent =
  | { type: "hello"; data: ClientHello }
  | { type: "message.user"; data: { text: string; ref?: number | string } }
  | { type: "turn.control"; data: { action: "stop" | "pause" | "resume"; turn?: number } }
  | { type: "session.new"; data: Record<string, never> }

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

export type Translated =
  | { event: AgentEvent; ends?: boolean } // ends: the running turn is over
  | { fatal: string } // the bridge cannot run; it exits after this
  | { ignored: string } // nothing for the engine: unknown, or an error outside any turn

/** an envelope as the engine's event. Unknown types are ignored, so the schema can grow. */
export function toAgentEvent(e: Envelope): Translated {
  const d = e.data as any
  switch (e.type) {
    case "hello":
      return { event: { type: "ready", restored: Number((d as CoreHello).restored) || 0, budget: Number((d as CoreHello).budget) || undefined } }
    case "status": {
      const s = d as Status
      if (s.kind === "thinking") return { event: { type: "infer" } }
      if (s.kind === "tool" && s.tool)
        return { event: { type: "step", name: s.tool.name, args: s.tool.args, phrase: s.text, output: s.tool.output, chars: s.tool.chars } }
      if (s.kind === "context" && s.context) return { event: { type: "context", ...s.context } }
      // memory at work (summarising, recalling) shows as a step of the turn
      if (s.kind === "memory") return { event: { type: "step", name: "memory", args: "", phrase: s.text, output: "", chars: 0 } }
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
    default:
      return { ignored: e.type }
  }
}
