#!/bin/sh
# DAEX's first install, from a clone:  ./install.sh  (any `daex update` flags pass through,
# e.g. ./install.sh --no-build). It installs nothing outside your home: what it cannot install
# itself (python, websockets, bun) it names, with the command, and stops.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
say() { printf '%s\n' "$*"; }
need() { say "✗ $1"; say "    $2"; missing=1; }
missing=0

say "DAEX: installing from $here"

# python 3.10+, with websockets
if ! command -v python3 >/dev/null 2>&1; then
  need "python3 is not installed" "install Python 3.10 or newer from your package manager"
elif ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  need "python3 is $(python3 -V 2>&1 | cut -d' ' -f2); DAEX needs 3.10 or newer" "install a newer Python from your package manager"
elif ! python3 -c 'import websockets' 2>/dev/null; then
  if command -v pacman >/dev/null 2>&1; then hint="sudo pacman -S python-websockets"
  elif command -v apt >/dev/null 2>&1; then hint="sudo apt install python3-websockets"
  elif command -v dnf >/dev/null 2>&1; then hint="sudo dnf install python3-websockets"
  elif command -v brew >/dev/null 2>&1; then hint="python3 -m pip install --user websockets"
  else hint="python3 -m pip install --user websockets"; fi
  need "python has no websockets (the Portal needs it)" "$hint"
fi

# bun, for the TUI: its installer is a script from the web, so you run it, not this
if ! command -v bun >/dev/null 2>&1 && [ ! -x "$HOME/.bun/bin/bun" ]; then
  need "bun is not installed (the TUI runs on it)" "curl -fsSL https://bun.sh/install | bash   (see https://bun.sh)"
fi

if [ "$missing" -ne 0 ]; then
  say ""
  say "Install what is missing above, then run ./install.sh again."
  exit 1
fi

# `daex` on the PATH: a link to this checkout, so it always runs what is here
python3 "$here/daexcli.py" install

# the rest: packages, tests, build, the Portal as a service
"$here/bin/daex" update "$@"

say ""
found=$(command -v daex 2>/dev/null || true)
if [ -n "$found" ] && [ "$(readlink -f "$found")" = "$(readlink -f "$here/bin/daex")" ]; then
  say "Done. Run: daex"
else
  say "Done. Open a new shell (or add ~/.local/bin to your PATH), then run: daex"
  say "Until then: $here/bin/daex"
fi
say "To hand work to Claude Code, Codex and the like: daex agent list (or pick one in setup)"
