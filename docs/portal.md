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
| `status` | `turn, kind, text`, and `tool` or `context` | Progress. `kind` `thinking`; `tool` with a readable `text` such as "reading harness.py" and `tool.name/args/output`; `context` with token use; `memory` with a `text` such as "summarising earlier turns" or "recalled 2 earlier findings", and `approval` with a `text` such as "allowed by your rule: run `git status`" (show both like a tool line). Never final. |
| `message.final` | `turn, text, done, reason, turns` | The answer; ends the turn. `done` false: it ran out of turns or budget. |
| `error` | `turn, code, message` | With a `turn`, ends that turn: `stopped`, `model` (the model is unreachable), `internal`. Without one, a line you sent was refused (`protocol`, `unsupported`, or `conflict`: an approval already answered or no longer waiting). |
| `approval.request` | `id, turn, tool, summary, detail, risk, project, expires` | The agent waits for a person. See below. |
| `approval.decision` | `id, turn, decision, by, connection, always, reason?` | How a request ended: `approved`, `denied`, `expired`, `cancelled`. Close the prompt, whoever answered. |
| `session.reset` | `conversation` | Someone started a new conversation. Clear the chat. |

Questions queue: a second question waits for the turn before it. To stop a turn (it is
forgotten, as if never asked):

```json
{"v": 1, "type": "turn.control", "data": {"action": "stop", "turn": 7}}
```

`{"v": 1, "type": "session.new", "data": {}}` forgets the conversation for everyone following.
Unknown event types and fields must be ignored: the schema grows within v1.

## Approvals

When the desktop's setup gives the agent more than reading (the core `hello` lists them in
`hands`: `write` for `write_file` and `edit_file`, `run` for `run_command`), each such call
waits for a person, unless the user's policy (`~/.config/daex/approvals.json`) already allows or
forbids it.

```json
{"v": 1, "id": 41, "type": "approval.request", "data": {
  "id": "a_3f9c", "turn": 7, "tool": "edit_file", "summary": "edit portal/config.py",
  "detail": "--- a/portal/config.py\n+++ b/portal/config.py\n@@ ...", "risk": "write",
  "project": "/home/me/proj", "expires": "2026-12-17T10:30:00Z"}}
```

- Show `summary` as the question and `detail` (a unified diff, the new file, or `$ command`;
  at most about 4,000 characters) behind it. `risk` is `write`, `execute` or `sensitive`
  (secret-looking paths, `.git`, deleting, `sudo`, `git push`, piping a download into a shell):
  mark sensitive ones, and do not offer "always" for them.
- Answer with a control event; it reaches the waiting turn at once, even mid-turn:

```json
{"v": 1, "type": "approval.decision", "data": {"id": "a_3f9c", "decision": "approve"}}
{"v": 1, "type": "approval.decision", "data": {"id": "a_3f9c", "decision": "deny", "reason": "not that file"}}
{"v": 1, "type": "approval.decision", "data": {"id": "a_3f9c", "decision": "approve", "always": true}}
```

  `always` allows exactly this command or this file in this folder from now on. `reason` is
  told to the agent. The device needs the `approve` permission (`--may chat,read,approve`).
- The first answer from any client wins. Every follower then gets `approval.decision` with `by`
  (the device's name, `local` for this machine, `core` for an expiry or a stop): close the
  prompt on that, not on your own send. A late answer gets an `error` with code `conflict`.
- A request is stored. A client that connects while it waits gets it right after the `hello`,
  whatever its `since`, so a phone that was asleep finds it waiting. At `expires` (30 minutes by
  default) it ends as `expired`, which counts as no; stopping the turn ends it as `cancelled`.
- Every request and answer is kept on the desktop: `python -m portal approvals` lists them.

Declare `"approvals": true` in your `hello` caps when the app can answer them.

## Dropped connections

The agent keeps working while the phone is away, and every event is logged on the desktop.
Reconnect with `hello` and `since` set to your stored id: you get what you missed, then live
events. Answers finished while the phone was asleep are waiting. The log keeps the latest 5,000
events per session.

## Not yet

- Notifications while the app is closed (ADR-0003, section 12): the phone has to stay connected.
- `message.delta` (streamed text): answers arrive whole.
- Notifications for approval requests while the app is closed: the same as above.
- The Portal reads its Tailscale addresses at start; if Tailscale comes up later, restart it.
