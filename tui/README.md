# DAEX TUI

A chat with the DAEX agent in the terminal, with Icarus falling beside it. Built on
[OpenTUI](https://github.com/sst/opentui) from the Icarus design draft (`Icarus/tui/app/`,
ADR-0005). Team views, projects and approvals are left out for now.

```sh
bun install
bun src/main.ts              # first run: setup. After that: the chat
bun src/main.ts ../Icarus    # read another folder, this time only
bun run build                # dist/daex-tui, one binary with the map and the bridge inside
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
| `/` | the commands, as you type: ↑ ↓ choose, Tab completes, Enter runs. A known command is shown in his colour |

Commands: `/new` forgets this conversation, `/view` switches between the chat and him, `/settings`, `/setup`, `/help`, `/exit` (or `/quit`).

## How it fits together

```
src/main.ts         the terminal: OpenTUI, keys, pacing, leaving and coming back
src/agent.ts        runs ../agent_stdio.py and turns its JSON lines into events
src/detect.ts       what setup finds: models on :8080 and :11434, python and the agent, projects
src/link.ts         local or SSH, and so how many frames and bytes the terminal gets
src/config.ts       ~/.config/daex/config.json and ~/.local/state/daex/
src/engine/         the interface, with no idea what it is drawn on or who answers
  app.ts            layout, intro, keys, agent events
  art.ts            Icarus and the tracking layer      figure.ts  particles from assets/maps.png
  chat.ts           speech, the work line, the trace   setup.ts   setup and settings
  grid.ts           the shared cell grid               input.ts   the prompt line
```

`agent_stdio.py` (repo root) builds the same agent as `daex.py`, with the same read-only tools
and system prompt, and speaks JSON lines: `ask`/`new` in; `ready`, `infer`, `step`, `context`,
`reply`, `error`, `stopped`, `reset` out. A stop is SIGINT, which forgets the question as Ctrl-C
does in `daex.py`. Work lines ("reading harness.py") are written there from the tool's
arguments, never by the model.

The agent's modules are found in `DAEX_HOME`, then this checkout, then `~/Projects/DAEX-Desk`.
A compiled binary carries its own copy of the bridge and writes it to the state folder.

## What is kept between runs

- `~/.config/daex/config.json`: what setup chose. Written only at setup's last step. Deleting it undoes setup.
- `~/.local/state/daex/agent-memory.json` and `transcript.json`: the conversation, for the folder
  it was about. Opening the TUI again continues it; `/new` forgets it.
- `~/.local/state/daex/window.json`: the draft, scroll and sent lines. Back within 15 minutes
  you are where you left off; later, the intro plays and you arrive at rest.

## Over SSH

OpenTUI writes only cells that changed, but scattered braille dots change one cell at a time,
and each one costs 40 to 60 bytes. Locally the art sends about 0.8 MB/s at 160×45.

- Locally it draws 30 frames a second, and 2 when the window is not focused. `DAEX_TUI_FPS=60,60,2`
  sets moving, resting and unfocused rates.
- Over SSH (`SSH_CONNECTION`) frames drop to 12 a second while moving and 4 at rest, colours are
  quantised more coarsely so near-identical cells are not resent, and pointer motion is not tracked.
- Every frame's cost is estimated from the cells that changed, and the next frame waits until the
  link's budget allows it: 150 kB/s over SSH, no limit locally. Measured at 160×45: 127 kB/s
  over SSH, against 833 kB/s locally. On a fast LAN, raise it: `DAEX_TUI_KBPS=1000`.
- Crop is drawn as share over SSH: a crop frame is about 270 kB, a frame every two seconds on that budget.
- `--still`, or motion "still" in `/settings`, sends almost nothing.
- The agent runs as a child of the TUI. If the link drops, the question being answered is lost;
  the conversation up to the last answer is not. Run it in tmux to keep answers through a drop.

Setup reports the link and whether the locale is UTF-8: without it, the dots may not show.

## Not yet

- A persistent agent (the Portal, ADR-0003), so answers survive the window closing.
- Writing tools, which wait for approvals. Setup's "may" page says so.
- Not tested in tmux, other terminals than Kitty, or over a real SSH link (only with SSH set).
- `assets/maps.png` is the drawing from the Icarus draft. ADR-0005 notes its rights are
  unresolved: that blocks publishing it, not building with it.
