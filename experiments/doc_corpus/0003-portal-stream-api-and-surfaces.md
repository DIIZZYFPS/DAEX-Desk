---
status: proposed
date: 2026-11-25
deciders: Damarrion Morgan-Harper (DIIZZY)
scope: the Portal, the event schema, surface adapters, client authentication
parent: 0001-federated-daex-cluster-architecture.md
---

# ADR-0003: The Portal, event schema and surfaces

ADR-0001 introduced the Portal as the process that connects every communication point to the core. This ADR defines it: how clients connect, what they exchange, how replies differ per surface, and who is allowed in. It is the contract that Phase 1 builds against.

## Context

Today each surface has its own path into Icarus:

- **Voice and avatar:** `/ws/desktop` (`backend/routes/desktop.py`). One daemon at a time (`desktop_session.set_active` closes the previous connection), localhost only, one shared token. Messages: `hello`, `utterance`, `cancel`, `listening`, `spoken`, `ping` from the daemon; `ready`, `status`, `say`, `reply`, `error`, `action`, `ambient`, `pong` from the server. Replies are written to be spoken and arrive sentence by sentence.
- **Discord:** `IcarusBot` in `backend/agent/discord_bot.py`, calling `process_message` directly.
- **Dashboard:** read-only HTTP and WebSocket feeds (`/api/*`, `/ws/activity`, `/ws/telemetry`).
- **TUI proof of concept:** reuses `/ws/desktop`, which is why running it displaced the avatar daemon.

There is no way for two clients to chat at once, no way to watch a project, and no approval flow a phone can answer. The Android app will need all three.

Hermes's gateway (`~/.hermes/hermes-agent/gateway/`) solves the same problem and offers three lessons worth taking:

1. **Control messages must bypass the busy queue.** While a turn runs, inbound messages queue, but approve, deny and stop must reach the runner immediately. Hermes needed two guards (adapter and runner) and both must let control messages through.
2. **Streaming frames must be prefix-stable.** Each draft frame is a string prefix of the next, and the consumer declares the final text explicitly. Anything else produces duplicated or stacked messages. (The TUI proof of concept hit a variant of this bug.)
3. **Interim output is not the final.** Commentary and status messages must be marked so they never seal or replace the real reply.

## Decision drivers

- Several clients, several surfaces, one core.
- Reply style per surface, not one style for all.
- Approvals from the phone that survive a dropped connection.
- Schema-first, so Python, TypeScript and Kotlin cannot drift.
- Phase 1 needs a small first slice, not the whole system.
- Privacy scoping (ADR-0001) must hold across surfaces.

## Decisions

### 1. Structure

The Portal is one process with three parts:

- **Adapters**, one per surface kind (TUI, voice, Discord, mobile). An adapter authenticates a connection, turns surface input into inbound events, and renders outbound events for that surface.
- **Session router.** Maps connections to sessions, enforces turn rules, and routes events.
- **Event log.** A durable, append-only record per stream, so any client can reconnect and catch up.

### 2. Conversation, session, and surface

Three distinct things:

- A **conversation** is a privacy scope (an extension of today's `conversation_context.py`). Memory and transcript recall are per conversation.
- A **session** is one live prompt context, with its own system prompt and cached prefix. A session belongs to one conversation and one surface *kind*.
- A **connection** is one client attached to a session.

Several connections of the same surface kind can attach to one session. For example, a TUI and the phone's text view are both text surfaces and can follow the same session. Voice is its own session kind. **Different surface kinds never share one context window.** They share the conversation's memory and transcript, and they share project streams, but each has its own session and prompt prefix. This keeps spoken-style and written-style prompts from fragmenting each other's cache.

### 3. Surface declaration and reply style

A client sends a `hello` declaring its surface kind and capabilities:

```json
{ "type": "hello", "v": 1, "surface": "text|voice|mobile",
  "caps": { "markdown": true, "streaming": "delta|sentence|none",
            "actions": false, "audio": false, "approvals": true,
            "max_message_chars": 4000 } }
```

The core builds each session's prompt from a small per-surface fragment, chosen once when the session starts. Replies are written for the surface directly, never rewritten afterwards. Voice replies are spoken-style, with no markdown, short sentences, and streamed per sentence. Text and mobile surfaces get readable replies with markdown where `caps.markdown` is true.

### 4. Event schema

Every message is an envelope:

```json
{ "v": 1, "id": 4812, "ts": "2026-11-25T20:11:07Z",
  "stream": "session:s_1f3a" ,
  "scope": { "conversation": "c_9a2", "visibility": "private" },
  "actor": { "kind": "project_lead|feature_lead|worker|icarus|user|system", "name": "ARGUS" },
  "type": "message.delta", "data": { } }
```

`id` is a monotonic integer per stream. Clients may reconnect with `since=<id>` and the Portal replays everything after it. Delivery is at-least-once, and clients de-duplicate by `id`.

Event types in v1:

| Type | Direction | Purpose |
|---|---|---|
| `message.user` | client to core | A user message or transcript. |
| `message.delta` | core to client | Append-only text chunk. Frames are prefix-stable. |
| `message.say` | core to client | One finished spoken sentence (voice surfaces). |
| `message.final` | core to client | The complete reply. Clients replace their accumulated text with it. |
| `status` | core to client | Interim progress text. Never final. |
| `approval.request` | core to client | An action awaiting a decision: id, project, summary, risk tier, expiry. |
| `approval.decision` | client to core | Approve or deny, answered once; first answer wins. |
| `turn.control` | client to core | `stop`, `pause`, `resume`. |
| `action.request` / `action.result` | core / client | The core asks a client to run a local action (the desktop daemon's `action`). |
| `notice` | core to client | Notification, ambient state, or lifecycle event. |
| `error` | core to client | A failed turn or rejected request. |

Cluster event types (`handoff`, `team.message`, `gate.blocked`, worker status) are reserved here and defined in ADR-0002. Unknown types must be ignored by clients so the schema can grow.

### 5. Turn rules

- One active turn per session.
- **Voice:** a new utterance supersedes a running turn (today's behaviour).
- **Text and mobile:** new messages queue behind the running turn.
- **Control events bypass the queue.** `approval.decision` and `turn.control` are handled the moment they arrive, even mid-turn. The router handles them inline, not through the normal queue.
- `status` is interim. `message.final` is the only event that ends a turn's reply.

### 6. Approvals

An `approval.request` is stored, not just sent. It survives a client disconnect and is replayed on reconnect, so a request raised while the phone was offline is waiting when it returns. Any authorised client may answer. The first answer wins and later answers are rejected. Each decision records which device answered and when, which is the audit trail. Requests expire according to policy (ADR-0004), and an expired request counts as a denial.

### 7. Project streams

Beyond sessions, clients can subscribe to a project stream (`project:<id>`) to see its leads and workers in real time, and to send a message to a lead or an approval to a gate. This is what the Android Projects view reads. REST endpoints serve history (`GET /v1/projects/{id}/history?since=`) and one-off actions. WebSocket is the live transport. Payloads for team events come from ADR-0002.

### 8. Transport

One WebSocket endpoint (`/v1/stream`) for live traffic, plus REST for history, listing and one-shot actions. WebSocket is chosen over server-sent events because voice, actions and approvals need two-way traffic on the same connection.

### 9. Authentication

Two paths:

- **Local clients** (TUI, voice daemon, Discord adapter) connect over localhost and present a local token stored in the profile, as the avatar daemon does today.
- **Remote clients** (the Android app over Tailscale) connect to the tailnet address. The Portal verifies the caller by asking the local Tailscale daemon who owns the connecting address (`tailscale whois`) and maps the returned identity and tags to a device record in the profile. Each device record sets what that device may do: chat, read project streams, answer approvals. Removing a device record revokes it.

Tailscale identity is accepted as the authentication basis, with these conditions: bind to the tailnet interface and localhost only, never to all interfaces; use Tailscale ACL tags if the tailnet ever includes shared or other people's devices; and do not put a reverse proxy in front, because that hides the real caller address.

### 10. Privacy scoping across surfaces

Every event carries the conversation scope and a visibility (`private`, `shared`, `public`). Each adapter has a trust level. An event is delivered to an adapter only if the adapter's trust level permits that visibility. A Discord server channel is a public surface, so `private` events are never delivered there, even if the same user is in it.

### 11. Adapters in Phase 1 and after

| Adapter | When | Notes |
|---|---|---|
| TUI | Phase 1 | Native schema. The proof of concept becomes the real client. |
| Voice and avatar | Phase 2 | A compatibility adapter speaks the existing `/ws/desktop` protocol and translates to events, so the daemon needs little change at first. |
| Discord | Phase 2 | Ported from `IcarusBot` as an adapter. |
| Mobile | Phase 4 | The Android Host Link. |

### 12. Notifications when the phone app is closed

A device on the tailnet is always reachable, so no third-party push service is needed. Two complementary paths, both keyed by event id so an approval can be answered on either and the first answer wins:

- **Existing channels (first, dependable).** The core relays `approval.request` and important `notice` events through Icarus to the operator's existing channels, such as a Discord DM, exactly as it relays notifications today. This ships with the Discord adapter in Phase 2 and needs nothing on the phone.
- **On-device listener (native, Phase 4).** The Android app runs a foreground service that holds a WebSocket to the Portal over the tailnet and turns `approval.request` and `notice` events into local notifications. No push service sees the traffic.

Caveats for the on-device listener, to verify in Phase 4: it only works while the Tailscale VPN is connected on the phone; Android's battery management can drop idle sockets, so it needs keepalives and a visible foreground-service notification; and Play Store policy for foreground-service types must be checked. Lock-screen notifications should show a minimal summary (project and action type), not the full request.

### 13. Schema source of truth

The event schema is authored as language-neutral **JSON Schema** files in the repository. Python, TypeScript and Kotlin types are generated from them, and a CI check fails if the generated code is out of date. The schema is versioned by the envelope's `v` field. Additive changes are allowed within a version, and clients ignore unknown event types and fields.

## Options considered

- **Keep one endpoint per client type** (rejected): that is today's shape, and it is why surfaces cannot share anything.
- **Server-sent events plus REST only** (rejected): not enough for voice, actions and approvals on one connection.
- **One shared context window for all surfaces** (rejected): spoken and written prompts would fragment the cache and force one reply style on both.
- **Adopt an existing agent-client protocol such as ACP** (deferred): Hermes ships an ACP server, but I have not evaluated whether it covers surfaces, approvals and project streams. It can be revisited as an additional adapter.

## Consequences

Positive: any number of clients can attach at once, reconnects are lossless, approvals work from a phone, and the avatar daemon keeps working through a compatibility adapter during the move.

Negative and risks:
- An event log needs a retention policy and storage budget.
- At-least-once delivery means every client must de-duplicate.
- Keeping the compatibility adapter adds code that is retired later.
- Tailscale-identity auth depends on the local Tailscale daemon being healthy.

## Phase 1 slice

Only this is required to unblock Phase 1:

- The envelope, `hello` with surface and capabilities, and these event types: `message.user`, `message.delta`, `message.final`, `status`, `approval.request`, `approval.decision`, `turn.control`, `error`.
- A durable event log with `since` replay.
- The JSON Schema files for the envelope and the v1 events, with generated Python and TypeScript types and the CI freshness check.
- The TUI adapter and local-token authentication.
- Turn rules and the control-event bypass.

Deferred to later phases: Tailscale-identity authentication, project streams, the voice and Discord adapters, `action.*`, `notice`, and visibility filtering beyond a single private conversation.

## Open questions

- **Android listener behaviour.** The foreground-service listener (Decision 12) needs real-device testing for battery use, dropped sockets, and Play Store foreground-service rules.
- **Event retention.** How long and how large the log may grow.
- **Voice from the phone.** The original plan sends only text transcripts and a target. Confirm that this fits the surface model above.
