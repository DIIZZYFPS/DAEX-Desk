# Icarus on Discord

```sh
daex portal discord            # sets it up; after that, says how it stands
```

Setup takes you through making the bot and its token, letting it into a server, what your direct messages get,
and the channels it answers in. Then it adds `daex-discord.service` to systemd, which starts, stops and
restarts with the Portal. Where the Portal is not a systemd unit (macOS, Windows, some Linux systems), the
Portal runs the bot itself.

## Who gets what

Nobody is answered anywhere until you say so. Each place has one of three levels:

| | `full` | `read` |
|---|---|---|
| Who is answered | only you (`discord.owner`) | anyone there, or the users and roles you name |
| Memory | yours, as in the TUI | a database of its own: what was said and noted there |
| Projects | all of yours | none, or the one you name |
| Changes, commands, agents | yes, with approvals as buttons | never |
| Web | yes | yes, unless you turn it off |
| Commands | all of them (below) | `/new`, `/stop`, `/status`, `/help` |

`off` answers nobody. Direct messages are only ever yours: other people's get no answer.

`daex portal discord channels` lists the channels of every server the bot is in, with the ones he answers in ticked:
arrows to move, Space to tick, typing to search, Enter to save. Unticking a channel forgets the rules it had. The rest is
set per channel:

```sh
daex portal discord allow LINK                     # answer in this channel, read only, when mentioned
daex portal discord allow LINK --project website   # and let people ask about one project
daex portal discord allow LINK --respond all       # answer every message (turn on Message Content Intent)
daex portal discord allow LINK --memory channel    # share nothing with the server's other channels
daex portal discord allow LINK --role ID --web no
daex portal discord allow LINK --access full       # your own Icarus there, answering only you
daex portal discord deny LINK
daex portal discord dm full | read | off
```

Run it again to change a channel: what you leave out stays as it was. Changes hold within seconds. Threads
follow their channel's rules, and each is a conversation of its own.

In the config this is (ids are text, in quotes):

```json
"discord": {
  "token": "secret:discord", "owner": "1001", "dm": "full",
  "servers": {"5001": {"name": "The Club", "web": false, "channels": {
    "6001": {"name": "general"},
    "6002": {"name": "website", "project": "website", "respond": "all"}}}}
}
```

Rules given for a server hold for its channels unless they say otherwise. The channel `"*"` is every channel not
listed, private ones that the bot can see included.

## How a server is kept apart

The Portal enforces this, not the bot and not the prompt (`portal/places.py`):

- The session of a `read` place has no tool that writes, runs, opens a project or starts an agent, and no
  client can give it one, the TUI included.
- It uses `~/.local/state/daex/discord/server-ID.db` and never your `memory.db`. Nothing learned in a server
  reaches you either, so nobody there can plant something in your memory.
- It is not told your name, your projects, your other sessions or your devices. Errors are shown without their details.
- In the project you give it, files that look like they hold keys (`.env`, `*.pem`, `*token*`...) are closed, and a
  home folder is refused. Everything else in that project can be read out by whoever asks.
- A place that goes from `full` to `read` starts a new session, with nothing of the old one.

Within a server, each channel has its own conversation, and notes meant for every conversation are shared by
its channels. If one of them is private, give it `--memory channel`.

What to keep in mind:

- With `dm full`, whoever gets into your Discord account can have commands approved on this machine. Use two-factor
  sign-in there, or `dm read`.
- Direct messages are not end-to-end encrypted: Discord can read what he answers, code and diffs included.
- People in a server use your model and your web search key. There is no limit per person yet.

## Commands

With full access, the TUI's commands work as slash commands: `/new`, `/resume`, `/rename`, `/back`, `/stop`, `/team`,
`/agent`, `/lead`, `/budget`, `/land`, `/project`, `/model`, `/mode`, `/devices`, `/status`, `/usage`, `/help`. One that
opens a list in the TUI gives a menu when its option is left out. `/theme`, `/view`, `/copy`, `/settings`, `/setup` and
`/exit` are about the terminal and stay there.

Differences from the TUI: `/project` opens listed projects only, and a folder that is not yet a project can only be
approved on the machine itself. In a server, `/new` is for moderators (Manage Messages), and people can only stop their
own question.

Attachments are not read: he is told their names.

## When it does not answer

`daex portal discord status` says what each place gets and whether the service runs; `journalctl --user -u daex-discord`
has its log (`~/.local/state/daex/discord.log` without systemd). A message from somebody it does not know is logged
with their id, which is how to find yours if the owner is wrong.

Tested on Linux, against a pretend Discord (`tests/test_discord.py`). macOS and Windows have not been tried.
