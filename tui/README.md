# DAEX TUI

A chat with the DAEX agent in the terminal, with Icarus falling beside it. Built on
[OpenTUI](https://github.com/sst/opentui) from the Icarus design draft (`Icarus/tui/app/`,
ADR-0005). Team views, projects and approvals are left out for now.

`daex` (the command at the repo root, installed by `./install.sh`) runs it from any folder and
opens the project or git checkout that folder is in, or else the folder itself; from your home
folder, no project. `daex update` builds it, and `daex doctor --tests` runs these tests. By hand:

```sh
bun install
bun src/main.ts              # first run: setup. After that: a new session
bun src/main.ts --continue   # go back to the latest session
bun src/main.ts ../Icarus    # with another folder open
bun run build                # dist/daex-tui, one binary with the map inside
bun test                     # the engine, driven without a terminal
```

Flags: `--setup` runs setup again, `--fresh` ignores the remembered window, `--still` turns
motion off (as does `REDUCE_MOTION=1`), `--stats` shows timing and output in a corner (F12
toggles it).

## Views

- **Startup, and after `/new`:** him whole, "I have you, NAME. I can read FOLDER, and nothing else.", and the prompt under him.
- **A conversation:** the chat, laid out like other terminal agents. Your messages are raised blocks with a bar; his replies are whole, with their steps inline and a line under each (model, time, steps); the prompt sits in a box. On windows 120 wide or more he keeps a 42-column side panel with the folder, context and model; narrower, he leaves.
- **Beside him:** Alt+F or `/view` puts the conversation back beside him at full size, as the first design had it; the latest reply shows up to 12 lines and older ones fold to 3. Alt+F again, a `N more lines` count, or Enter on an empty line returns to the chat. The choice is remembered.

## Keys

| Key | |
|---|---|
| Enter | send. On an empty line: at startup, shows the conversation again; beside him, opens the chat |
| Esc | close the trace, else stop the answer, else clear the line, else go back to the startup view |
| Ctrl+C | stop the answer, or leave when there is none. Ctrl+Q always leaves |
| Alt+F | the chat, or him with the conversation beside him |
| Alt+T | every step, unfiltered: each tool call with its output, and full replies. Clicking a step or a reply's line opens it there |
| PgUp PgDn, wheel | scroll the chat, or the trace when it is open |
| ↑ ↓ | earlier lines you sent |
| Alt+L | beside him: beside the text, or larger and behind it. Alt+C no colour, Alt+V raw |
| Alt+S | the sessions, on the right: those at work first, with what each is doing. Type to find, ↑ ↓ choose, Enter opens, Delete (or Alt+D) twice erases one for good, Esc goes back to the prompt, Alt+S again hides it. A chat and the agents started from it are kept together |
| Alt+B, or Esc on an empty line | in an agent's session: back to the chat it was started from (so does `/back`, and a click on its name at the top) |
| drag over text | chooses it and copies it when you let go; Ctrl+C copies it again. Shift+drag leaves it to your terminal |
| Ctrl+V, middle click | pastes, in the prompt and in settings; your terminal's own keys (Ctrl+Shift+V, Cmd+V) do too, and are the ones to use over SSH |
| click a link | opens it in your browser; over SSH it goes to the clipboard, if your terminal allows that |
| Alt+R | on a card that lists others like it: allow all that are listed |
| Shift+Tab | the permission mode: read only, asks first, auto. The prompt's box says which |
| `/` | the commands, as you type: ↑ ↓ choose, Tab completes, Enter runs. A known command is shown in his colour |

**On a Mac** (`src/keys.ts`) Alt is Option and is shown as ⌥. Three shortcuts are on another letter there:

| Elsewhere | Mac | Why |
|---|---|---|
| Alt+N, don't | ⌥X (⌥N too, if Option is Meta) | ⌥N waits for a letter to put `~` on |
| Alt+B, back | ⌥P, or ⌘[ | ⌥← arrives as Alt+B from many terminals |
| Alt+F, the chat or him | ⌥H | ⌥→ arrives as Alt+F |

- ⌥← ⌥→ move by word and ⌥⌫ deletes one. ⌘← ⌘→ ⌘⌫ ⌘C ⌘V work where the terminal passes Command on
  (Kitty's keyboard protocol); most others paste and copy by themselves.
- Option's symbols (`¥` for ⌥Y) count as the shortcut on the U.S., ABC, British and Australian layouts.
  Those that are letters (å, ø, ß, ç) do so only on an empty line. On other layouts, let Option be
  Meta: Terminal, Profiles, Keyboard, "Use Option as Meta key"; iTerm2, Profiles, Keys, "Esc+";
  Ghostty, `macos-option-as-alt = true`.
- Over SSH, Terminal and iTerm2 are recognised if their variables come along. `DAEX_KEYS` says it
  otherwise: `mac`, `mac-us` (the symbols count too) or `pc`.

Not tried on a Mac yet: the tests use the bytes terminals are known to send.

## Commands

Type `/` for the list. It leaves out what is of no use where you are (`/land` outside an agent's
session), says how things stand, and forgives a wrong letter (`/thmee`). Those marked … open a list when
typed alone: ↑ ↓ move, typing finds, Enter chooses, Esc leaves. While a list is open it has the keys, so
a request for approval waits under it.

| | |
|---|---|
| `/new`, `/resume [words]` | another session with the same project open; the sessions panel |
| `/rename [name]`, `/copy`, `/stop`, `/back` | name this session; copy the last answer; end the one under way; from an agent to its chat |
| `/team`, `/agent …`, `/lead …`, `/budget`, `/land` | the agents ([docs/agents.md](../docs/agents.md)) |
| `/project …`, `/project ~/any/folder` | open a project by name, or any folder by its path (Tab completes); it is then on the list. Your home folder (also `daex ~`) is opened once you say that you trust him with it; folders above it are refused |
| `/model …`, `/model opus`, `/model worker …` | what he, DAEX's worker and leads think with, in every session ([docs/config.md](../docs/config.md)) |
| `/mode …` | read, ask or auto |
| `/devices` | paired devices: who is connected, `c` chat, `a` answer requests, `x` twice removes; `y`, `a` or `n` answers one that asks to connect |
| `/theme …`, `/theme gold`, `/theme #7fd4ff` | the colours, shown as you move; a colour of your own is the accent |
| `/usage` | tokens: this chat, each of its agents, and what Icarus and DAEX's worker used today and in the last 7 days. What a subscription has left is not known here |
| `/status`, `/help`, `/view`, `/settings`, `/setup`, `/exit` | how things are; every command and key; the chat or him |

Icarus can also open a folder that is not on the list, if you name it to him. That always asks you, in
every mode, and only this machine can allow it.

## How it fits together

```
src/main.ts         the terminal: OpenTUI, keys, pacing, leaving and coming back
src/agent.ts        follows a session on the Portal, starting the Portal if it is not running
src/protocol.ts     the protocol's types, and its events as the engine's
src/detect.ts       what setup finds: models on :8080 and :11434, which hosted providers' key
                    variables are set (never their values), python and the agent, projects
src/link.ts         local or SSH, and so how many frames and bytes the terminal gets
src/config.ts       ~/.config/daex/config.json (version 2, as daexconfig.py reads it), secrets.json,
                    and ~/.local/state/daex/
src/folders.ts      folders typed after /project: found, and completed
src/engine/         the interface, with no idea what it is drawn on or who answers
  app.ts            layout, intro, keys, agent events
  art.ts            Icarus and the tracking layer      figure.ts  particles from assets/maps.png
  chat.ts           speech, the work line, the trace   setup.ts   setup and settings
  menus.ts          what the commands open             picker.ts  the list they open it in
  grid.ts           the shared cell grid               input.ts   the prompt line
```

The agent runs in the Portal (`portal/` at the repo root, ADR-0003), not in this window: the
TUI follows a session there over a WebSocket, in the DAEX event protocol (`src/protocol.ts` here,
`events.py` and `schema/v1/events.json` at the root). If the Portal is not running, the TUI starts
it: with its systemd unit when one is installed (`python -m portal unit`), otherwise as a process
of its own that outlives the window, logging to `~/.local/state/daex/portal.log`. Each
window starts a session of its own. Closing it ends the session's agent once any answer being
worked on is done (it shows under "Active agents" in the side panel meanwhile); the session is kept, and `/resume` or `--continue` shows it whole again from the
Portal's log, that answer included.

The TUI says `hello` (a text surface without Markdown, which picks the short-reply prompt, plus
the folder), asks with `message.user`, stops with `turn.control`, and
switches the permission mode with `mode.set`. It gets back the session's events: questions (its own, and those from
another device following the same session, which it shows too), `status` (thinking, each tool
step, context), `message.final`, `error` and `session.reset`. A stop skips the queue and reaches
the agent mid-request; the question is forgotten as Ctrl-C does in `daex.py`. Work lines
("reading harness.py") are written by the agent from the tool's arguments, never by the model.

The agent's modules are found in `DAEX_HOME`, then this checkout, then `~/Projects/DAEX-Desk`.
A compiled binary finds the Portal and the agent there too.

## What is kept between runs

- `~/.config/daex/config.json`: what setup chose, in the shared config (docs/config.md). Written only at
  setup's last step, keeping whatever else is in it (other providers, roles, the Portal's settings).
  The Portal applies a change within seconds: settings never restart the window's connection.
  Deleting it undoes setup.
- `~/.config/daex/secrets.json` (0600): a key typed in setup. The config names it (`secret:anthropic`),
  and the key is never drawn: only its last four characters show while it is typed.
- The conversation lives in the Portal (`~/.local/state/daex/portal.db` and `sessions/`), one per
  session. A session where nothing was asked is not kept. A pre-Portal `agent-memory.json` is taken over once.
- `~/.local/state/daex/window.json`: the draft, scroll and sent lines. Back within 15 minutes
  you are where you left off; later, the intro plays and you arrive at rest.

## Models

Setup's "What should it think with?" lists the servers found on this machine, then Claude,
a ChatGPT plan (signed in in the browser, by `daex login chatgpt`: the plan's own models are
then listed), OpenAI and OpenRouter, then any address. A hosted one asks for its key (unless
`$ANTHROPIC_API_KEY` and the like are set, or `secrets.json` has one), then which model. The
last step checks the key by listing the provider's models, which costs nothing. Setup, settings
and the side panel all say when the model is hosted, and so who sees what is asked and read.
The side panel also counts the tokens this session has used (cached input apart). More roles
(a smaller model for summaries, the embedder), and everything else in the config, are set in
`/settings` › config: every setting by name, each change checked as `daex config set` checks it.

## Over SSH

OpenTUI writes only cells that changed, but scattered braille dots change one cell at a time,
and each one costs 40 to 60 bytes. Locally the art sends about 0.8 MB/s at 160×45.

- Locally it draws 30 frames a second, and 2 when the window is not focused. `DAEX_TUI_FPS=60,60,2`
  sets moving, resting and unfocused rates.
- Over SSH (`SSH_CONNECTION`) the link is measured, not guessed. About four times a second the TUI
  asks the terminal for its status (`ESC[5n`). The answer comes back only once everything written
  before it has been shown, so its delay is the round trip plus whatever is queued on the way
  (sshd, TCP, a relay). The least delay lately is the round trip alone; more than that is a queue.
  The byte budget grows while there is none and is cut when one forms, and while the link is known
  to be behind, no frames are drawn. The screen stays current instead of running seconds late.
  It starts at 64 kB/s and finds the link's rate within a few seconds; F12 shows the delay and
  budget. On an emulated 50 kB/s link this took the screen from 6.8 s behind to 0.13 s, and on a
  200 kB/s link from 6 frames a second to 24.
- A terminal that never answers keeps the old pacing: 12 frames a second moving, 4 at rest,
  within 150 kB/s. `DAEX_TUI_KBPS` sets a fixed budget and turns the measuring off.
- Over SSH the words come first. A key or an answer draws only the text, at once, over the art as
  it was last drawn; the art moves on its own schedule with what the link has left. Typing shows
  within a round trip even while he waits for bandwidth.
- Over SSH he only moves where he is small. Drawn large (at startup, beside the conversation, in
  setup) he holds his pose: his motion clock stops and nothing about him is sent. As the figure in
  the chat's side panel he is calm: no plunges or the limb wave after them, gentler wing flutter and
  bob, embers only while he works or the context is nearly full, 4 loose feathers, no air streaks.
- Over SSH transitions jump to where they end: no intro, no slide into the panel, no dissolve.
- Measured at 209×57 (cells changed): startup 1,773 a frame locally, 0 over SSH; beside him 2,109
  and 0; the chat with the panel figure 201 and 85. Switching into the chat costs 15,208 cells
  locally and 6,830 over SSH, Alt+F 26,318 and 5,661. On an emulated 50 kB/s link with a 20 ms
  round trip: 23 frames a second, the screen at most 51 ms behind, keys on screen in 27 ms.
- Over SSH colours are quantised more coarsely, and pointer motion is not tracked.
- Crop is drawn as share over SSH: a crop frame is about 270 kB, a frame every two seconds on that budget.
- `--still`, or motion "still" in `/settings`, sends almost nothing.
- The agent runs in the Portal, not as a child of the TUI: if the link drops, the answer is still
  worked on, and the TUI catches up when it reconnects.

Setup reports the link and whether the locale is UTF-8: without it, the dots may not show.

## Not yet

- Writing tools, which wait for approvals. Setup's "may" page says so.
- Not tested in tmux, other terminals than Kitty, or over a real SSH link (only with SSH set).
- `assets/maps.png` is the drawing from the Icarus draft. ADR-0005 notes its rights are
  unresolved: that blocks publishing it, not building with it.
