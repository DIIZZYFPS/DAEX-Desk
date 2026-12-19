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
| Is it up? | `GET http://<address>:8795/v1/health`, no auth (below) |
| Sessions | `GET http://<address>:8795/v1/sessions` (same auth as the stream) |

The Portal listens on localhost and the desktop's Tailscale addresses only, so the phone must
be on the tailnet. Plain `ws://` is fine there: Tailscale encrypts the link. The port is the
config's `portal.port` (docs/config.md), 8795 unless changed.

`/v1/health` says nothing private: `{"ok": true, "v": 1, "commit": "e3351ee…", "dirty": true,
"code": "<hash of the code it runs>", "started": "…", "pid": 1234, "busy": 0, "approvals": 0,
"config": "<hash of the settings it applied>"}`. `busy` counts questions being answered and
`approvals` requests waiting: what a restart would cut. `daex update` waits for both to be 0.

**Auth from the phone is the Tailscale identity**: no token, no login. The Portal asks the
desktop's Tailscale daemon who owns the connecting address and looks for a device record.

**Pairing.** The first time, just connect. The Portal refuses with HTTP 403 and a JSON body
(`{"error": "pixel-8 is asking to connect: accept it in the DAEX TUI on the desktop, ..."}`),
and keeps the request: the TUI shows a card, "pixel-8 wants to connect", with its address and
Tailscale user. Alt+Y lets it chat and read, Alt+A also lets it answer approvals, Alt+N turns it
away (it is then refused with "was turned away" for an hour). Keep retrying every 15 seconds or
so while showing the 403's message: the next attempt after the user accepts gets in. A request
nobody repeats for 10 minutes is dropped. From the desktop's command line instead:

```sh
python -m portal devices pending          # who is asking, and the command to let each in
python -m portal devices add pixel-8      # its machine name; --may chat,read,approve
python -m portal devices                  # the records, and the tailnet's machines
```

A record accepted from the TUI names the Tailscale user too, so a machine of the same name on
someone else's shared tailnet is not let in by it. Local clients (the TUI) use the token in
`~/.config/daex/portal-token` instead, as `Authorization: Bearer` or `?token=`.

## A connection

Every message is one JSON object per WebSocket text frame.

1. **Send `hello` first.** The phone follows the desktop's conversation; it cannot name a
   folder or the agent's settings, but it can open any of the user's projects in it (below).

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
     session of this surface kind, or a new one with no project open if there is none yet.
     `/v1/sessions` gives each one's `title` (its first question; empty until one is asked),
     `project`, `active` and `mode`, to pick from, and what it is at whether or not anyone
     follows it: `busy` (questions being answered), `doing` (the latest step) and `waiting` (the
     approval it needs). Only the desktop can delete one; whoever follows it is closed with the
     reason "no session". `"since": 0` replays its past.
     A session with an `agent` belongs to another coding agent, started from the session
     `parent` ([agents.md](agents.md)); its surface kind is `"worker"`, so it is only followed by id.
   - `new`: `true` starts a session of its own instead. Each TUI window does, so the latest
     text session is usually the desktop's latest window. A session nobody follows rests after a
     minute (its agent ends; the next `hello` or question starts it again where it was), and one
     where nothing was ever asked is removed: if a stored id is refused, connect without it.

2. **The Portal answers with its own `hello`** (envelope `id` 0):
   `{"session", "conversation", "root", "project", "projects", "connection", "last", ...}`.
   Keep `connection`: it is how you recognise your own questions. `last` is the latest event id.
   `project` is the open project's name and `root` its folder, both `null` when none is open;
   `projects` is the list that may be opened, `[{"name", "root"}]`. `model` says what answers:
   `{"provider", "kind", "model", "local"}`; `local` false means a hosted model, so what is
   asked, and what the agent reads, go to that provider: say so in the app.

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
| `status` | `turn, kind, text`, and `tool` or `context` | Progress. `kind` `thinking`; `tool` with a readable `text` such as "reading harness.py" and `tool.name/args/output`; `context` with token use (`tokens, budget, high, trims`, and `usage`: the session's `input`, `cached` and `output` tokens so far); `memory` with a `text` such as "summarising earlier turns" or "recalled 2 earlier findings", and `approval` with a `text` such as "allowed by your rule: run `git status`" (show both like a tool line). Never final. |
| `message.final` | `turn, text, done, reason, turns` | The answer; ends the turn. `done` false: it ran out of turns or budget. |
| `error` | `turn, code, message` | With a `turn`, ends that turn: `stopped`, `model` (the model is unreachable), `internal`. Without one, a line you sent was refused (`protocol`, `unsupported`, or `conflict`: an approval already answered or no longer waiting). |
| `approval.request` | `id, turn, tool, summary, detail, risk, project, expires` | The agent waits for a person. See below. |
| `approval.decision` | `id, turn, decision, by, connection, always, reason?` | How a request ended: `approved`, `denied`, `expired`, `cancelled`. Close the prompt, whoever answered. |
| `team.report` | `turn, messages` | Agents that Icarus gave work to reported, and he is answering that as `turn`, with nobody having asked. Each message has `name, title, kind` (`done` or `blocked`) and `text`. The turn ends as any does. |
| `session.reset` | `conversation` | Someone started a new conversation. Clear the chat. |

Questions queue: a second question waits for the turn before it. To stop a turn (it is
forgotten, as if never asked):

```json
{"v": 1, "type": "turn.control", "data": {"action": "stop", "turn": 7}}
```

`{"v": 1, "type": "session.new", "data": {}}` forgets the conversation for everyone following.
Unknown event types and fields must be ignored: the schema grows within v1.

## Projects

A conversation is not tied to a folder. With no project open the agent talks about anything,
recalls and takes notes, but has no files. It opens one of the user's projects when asked, or
on its own when the talk turns to one, and its file tools then work in that folder; another
project, or none, can be opened at any time, and the conversation carries on.

```json
{"v": 1, "type": "project.open", "data": {"project": "daex-desk"}}
{"v": 1, "type": "project.open", "data": {"project": null}}
```

`project` is a name from the hello's `projects`, or `null` to put the open one away. It needs
the `chat` permission and waits for the turn before it, like a question. A name that is not
listed is refused with an `error` (code `protocol`, no turn). Whoever opens it, every follower
gets:

| Event | Data | Meaning |
|---|---|---|
| `session.project` | `project, root, by, turn, projects` | The open project changed. `by` is the device, `local`, or `agent` when the agent opened it mid-answer (then `turn` is that answer's). `projects` is the list as it is now. Show a line in the chat and update the header. |

The list is kept on the desktop (`python -m portal projects`, `projects add FOLDER`, `projects
remove NAME`; the folder chosen in the TUI's setup is always on it). A device can open listed
projects only, never a folder by its path.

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

  `always` allows exactly this command or this file in this folder from now on. Where the request has
  `kinds` (`ids`, and a `label` to show), `"scope": "agent"` or `"team"` allows all of that kind, from this
  agent or from every agent of its chat, until the mode is switched to `read` or `ask`; the
  `approval.decision` that follows then has `granted`. `reason` is
  told to the agent. The device needs the `approve` permission (`--may chat,read,approve`).
- The first answer from any client wins. Every follower then gets `approval.decision` with `by`
  (the device's name, `local` for this machine, `core` for an expiry or a stop): close the
  prompt on that, not on your own send. A late answer gets an `error` with code `conflict`.
- A request is stored. A client that connects while it waits gets it right after the `hello`,
  whatever its `since`, so a phone that was asleep finds it waiting. At `expires` (30 minutes by
  default) it ends as `expired`, which counts as no; stopping the turn ends it as `cancelled`.
- Every request and answer is kept on the desktop: `python -m portal approvals` lists them.

**Modes.** A session has a permission `mode`, in the core `hello`: `read` (changes and commands
are refused, without asking), `ask` (each one asks; every session starts so) or `auto` (what looks
harmless goes ahead, with a `status` line of kind `approval`; the risky ones ask, and `detail` ends
with why). Switch it at any moment, even during a turn:

```json
{"v": 1, "type": "mode.set", "data": {"mode": "auto"}}
```

It needs the `approve` permission. Every follower gets `session.mode` with `mode` and `by`; a
request already waiting is settled if the new mode leaves nothing to ask. Deny rules hold in every
mode, and `hands` is the limit: no mode gives the agent a tool the setup did not.

Declare `"approvals": true` in your `hello` caps when the app can answer them.

**From the desktop only.** `device.set` changes a paired device, `{"name": "phone", "may": ["read",
"chat", "approve"]}`, or removes it, `{"name": "phone", "remove": true}`. Either takes effect on
connections that are open: a removed device is closed with "this device was removed", and cannot
ask to pair again for an hour. `read` is always kept, as connecting at all is reading.
`GET /v1/usage?session=ID` (this machine only) adds up the tokens in the log: `today` and `week` for
Icarus and `daex` in every session kept, and the chat's own, its agents' and its budget.
`GET /v1/devices` gives each one's `connected`, how many connections it has now. `session.rename`,
`{"session": "s_…", "title": "…"}`, names a session. From a device, both are refused.

## The desktop's model, for the phone's own harness

Besides following the desktop's agent, a paired device can run its own conversation (its
tools, memory and documents) on the desktop's model. The Portal lends it on the port after its
own (8796), behind the same pairing: a device that may `chat` may use it. The config's
`portal.lendModel` decides what is lent: `local` (the default: only a main model on this
machine or network), `any` (a hosted OpenAI-compatible one too: the desktop adds its key on the
way out, so the phone never holds it, and the use is on the desktop's bill) or `off` (503).
Ask where first:

```
GET http://<address>:8795/v1/model
→ {"base": "http://<address>:8796/v1", "port": 8796, "path": "/v1", "api": "openai",
   "ready": true, "model": "/home/…/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf",
   "name": "Qwen4-35B-A3B-UD-Q4_K_XL", "n_ctx": 131072}
```

`base` uses the host name you asked with. `ready` false (with `error`) means the model server
is down. Then, at `base`, the OpenAI API as llama-server speaks it:

| | |
|---|---|
| `GET /v1/models` | the model |
| `POST /v1/chat/completions` | a completion; `"stream": true` streams server-sent events as they come; llama-server's own fields (`chat_template_kwargs`, `top_k`) pass through |
| `GET /props` | `{"default_generation_settings": {"n_ctx": …}}`, nothing else |

Nothing else of the model server is reachable. Requests are stateless (send the history each
time), need a `Content-Length` body, and are not logged beyond who used the model. Closing the
connection stops the generation. The desktop's model has one slot: a phone's request waits
for the agent's turn and takes over its cache, which the agent then recomputes. A refused
device gets the same 401/403 JSON as the stream, and an unknown one becomes a pairing request.

## Places on a chat platform

The Discord bot ([discord.md](discord.md)) is a client like any other, on this machine. It sends
`X-Daex-Client: discord` with the local token, and names in its `hello` the `place` it speaks for
(`discord:dm:USER`, `discord:server:SERVER:CHANNEL[:THREAD]`). The config says what a place gets, and
the Portal holds to it whatever else the client asks for: a place that may only read is given a session of
its own (`place` in `/v1/sessions`), whose events are the only ones marked `"visibility": "public"`. That
session refuses everything but questions, stops and `session.new`, from every client. When a place's
rules change, its connections are closed ("what this place may do changed") and it connects again.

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
