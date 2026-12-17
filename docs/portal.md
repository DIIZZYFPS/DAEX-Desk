# Connecting to the Portal

For anyone writing a client, the Android app first. The Portal is the desktop agent as a
service (ADR-0003): a client follows a session and sees everything the agent does in it, as if
the desktop were a model in the cloud. The agent, its folder, tools and memory stay on the
desktop; the phone only sends questions and shows events.

The event schema is `schema/v1/events.json`; this page is how to use it.

## Reaching it

| | |
|---|---|
| Live events | `ws://<desktop's Tailscale address>:8795/v1/stream` (WebSocket) |
| Is it up? | `GET http://<address>:8795/v1/health` → `{"ok": true, "v": 1}`, no auth |
| Sessions | `GET http://<address>:8795/v1/sessions` (same auth as the stream) |

The Portal listens on localhost and the desktop's Tailscale addresses only, so the phone must
be on the tailnet. Plain `ws://` is fine there: Tailscale encrypts the link.

**Auth from the phone is the Tailscale identity**: no token, no login. The Portal asks the
desktop's Tailscale daemon who owns the connecting address and looks for a device record. Add
the phone once, on the desktop:

```sh
python -m portal devices                  # lists the tailnet's machines
python -m portal devices add pixel-8      # its machine name; --may chat,read,approve
```

An unknown device gets HTTP 403 with a JSON body saying the command to run. Local clients
(the TUI) use the token in `~/.config/daex/portal-token` instead, as `Authorization: Bearer`
or `?token=`.

## A connection

Every message is one JSON object per WebSocket text frame.

1. **Send `hello` first.** The phone follows the desktop's session; it cannot choose a folder
   or the agent's settings.

   ```json
   {"v": 1, "type": "hello", "data": {
     "surface": "text",
     "caps": {"markdown": true, "streaming": "none", "approvals": false},
     "since": 1234}}
   ```

   - `surface`: `"text"` to follow the same session as the TUI (the chat view). Different surface
     kinds get different sessions (ADR-0003, section 2).
   - `since`: the last event id you stored. Omit on first connect.
   - `session`: a session id from `/v1/sessions`, to follow that one. Without it: the latest
     session of this surface kind.

2. **The Portal answers with its own `hello`** (envelope `id` 0):
   `{"session", "conversation", "root", "connection", "last", ...}`. Keep `connection`: it is how
   you recognise your own questions. `last` is the latest event id.

3. **Then the events after `since`, then everything live**, in id order. Every event is an
   envelope:

   ```json
   {"v": 1, "id": 42, "ts": "2026-12-16T15:36:07.437Z", "stream": "session:s_0b9c6ffa",
    "scope": {"conversation": "c_1f3a", "visibility": "private"},
    "actor": {"kind": "icarus", "name": "Icarus"}, "type": "status", "data": {...}}
   ```

   Store the highest `id` you have handled and drop any you have seen (delivery is at least
   once). `id` 0 means "for this connection only": never stored, never de-duplicated.

## Asking, and what comes back

```json
{"v": 1, "type": "message.user", "data": {"text": "what changed today?", "ref": "q-17"}}
```

`ref` is yours. The session numbers the question and sends it to everyone following:

| Event | Data | Meaning |
|---|---|---|
| `message.user` | `turn, text, ref, connection` | A question was taken. If `connection` is yours and `ref` matches, `turn` is your question's number. Otherwise someone else (the TUI) asked it: show it too. |
| `status` | `turn, kind, text`, and `tool` or `context` | Progress. `kind` `thinking`; `tool` with a readable `text` such as "reading harness.py" and `tool.name/args/output`; `context` with token use; `memory` with a `text` such as "summarising earlier turns" or "recalled 2 earlier findings" (show it like a tool line). Never final. |
| `message.final` | `turn, text, done, reason, turns` | The answer; ends the turn. `done` false: it ran out of turns or budget. |
| `error` | `turn, code, message` | With a `turn`, ends that turn: `stopped`, `model` (the model is unreachable), `internal`. Without one, a line you sent was refused (`protocol`, `unsupported`). |
| `session.reset` | `conversation` | Someone started a new conversation. Clear the chat. |

Questions queue: a second question waits for the turn before it. To stop a turn (it is
forgotten, as if never asked):

```json
{"v": 1, "type": "turn.control", "data": {"action": "stop", "turn": 7}}
```

`{"v": 1, "type": "session.new", "data": {}}` forgets the conversation for everyone following.
Unknown event types and fields must be ignored: the schema grows within v1.

## Dropped connections

The agent keeps working while the phone is away, and every event is logged on the desktop.
Reconnect with `hello` and `since` set to your stored id: you get what you missed, then live
events. Answers finished while the phone was asleep are waiting. The log keeps the latest 5,000
events per session.

## Not yet

- Notifications while the app is closed (ADR-0003, section 12): the phone has to stay connected.
- `message.delta` (streamed text): answers arrive whole.
- Approvals (`approval.request`, `approval.decision`): the agent is read-only until gating lands.
- The Portal reads its Tailscale addresses at start; if Tailscale comes up later, restart it.
