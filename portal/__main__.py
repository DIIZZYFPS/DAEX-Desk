"""python -m portal: serve, check, and manage which Tailscale devices may connect.

    python -m portal serve [--port N] [--local-only] [--model-port N]
    python -m portal status
    python -m portal devices                      # the records, and the tailnet's machines
    python -m portal devices add NODE [--name NAME] [--login USER] [--may chat,read,approve]
    python -m portal devices remove NAME
    python -m portal devices pending              # devices asking to connect (the TUI asks too)
    python -m portal projects                     # the projects a conversation can open
    python -m portal projects add FOLDER [--name NAME]
    python -m portal projects remove NAME
    python -m portal token                        # where the local token is kept
    python -m portal approvals [--limit N]        # who approved what, and the policy file
    python -m portal discord                      # the Discord bot: set it up, say where it answers
    python -m portal unit                         # a systemd user unit for this checkout
"""

import argparse
import asyncio
import json
import logging
import subprocess
import sys
import urllib.error
import urllib.request

import daexconfig

from . import server
from .config import REPO, DEFAULT_PORT, Device, load_devices, local_token, save_devices, token_file

# Install: python -m portal unit > ~/.config/systemd/user/daex-portal.service
#          systemctl --user daemon-reload && systemctl --user enable --now daex-portal
UNIT = """[Unit]
Description=DAEX Portal: the agent service the TUI and the phone connect to
# The Tailscale addresses are read at start: begin after tailscaled when it is there.
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={repo}
ExecStart={python} -m portal serve
Environment=PYTHONDONTWRITEBYTECODE=1
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
"""


def main() -> int:
    if sys.argv[1:2] == ["discord"]:
        from . import discord_setup
        return discord_setup.main(sys.argv[2:])
    parser = argparse.ArgumentParser(prog="python -m portal", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=None, help="default: the config's portal.port")
    serve.add_argument("--local-only", action="store_true", default=None,
                       help="do not listen on Tailscale (default: the config's portal.localOnly)")
    serve.add_argument("--model-port", type=int,
                       help="where paired devices use the desktop's model (default: the port after --port)")
    serve.add_argument("-v", "--verbose", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--port", type=int, default=None)
    devices = sub.add_parser("devices")
    dsub = devices.add_subparsers(dest="action")
    add = dsub.add_parser("add")
    add.add_argument("node", help="the device's machine name in the tailnet")
    add.add_argument("--name", help="what to call it (default: the node name)")
    add.add_argument("--login", help="also require this Tailscale user")
    add.add_argument("--may", default="chat,read", help="chat, read, approve (comma-separated)")
    remove = dsub.add_parser("remove")
    remove.add_argument("name")
    pending = dsub.add_parser("pending")
    pending.add_argument("--port", type=int, default=None)
    projects_ = sub.add_parser("projects")
    psub = projects_.add_subparsers(dest="action")
    padd = psub.add_parser("add")
    padd.add_argument("folder")
    padd.add_argument("--name")
    premove = psub.add_parser("remove")
    premove.add_argument("name")
    sub.add_parser("token")
    approvals = sub.add_parser("approvals")
    approvals.add_argument("--limit", type=int, default=30)
    sub.add_parser("discord", help="the Discord bot: set it up, say where it answers")
    sub.add_parser("unit")
    args = parser.parse_args()

    if args.cmd == "serve":
        logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
        # It logs every plain HTTP request (health, sessions) as a rejected WebSocket.
        logging.getLogger("websockets.server").setLevel(logging.WARNING)
        portal_cfg = daexconfig.load()["portal"]
        local_only = bool(portal_cfg.get("localOnly")) if args.local_only is None else args.local_only
        port = args.port or configured_port()
        asyncio.run(server.run(port, local_only, model_port=args.model_port, with_bot=port == configured_port()))
        return 0
    if args.cmd == "status":
        return status_(args.port or configured_port())
    if args.cmd == "token":
        local_token()
        print(token_file())
        return 0
    if args.cmd == "projects":
        return projects_cmd(args)
    if args.cmd == "approvals":
        return approvals_(args.limit)
    if args.cmd == "unit":
        print(UNIT.format(repo=REPO, python=sys.executable), end="")
        return 0
    return devices_(args)


def configured_port() -> int:
    return int(daexconfig.load()["portal"].get("port") or DEFAULT_PORT)


def approvals_(limit: int) -> int:
    from .config import approvals_file, state_dir
    from .log import Log
    rows = Log(state_dir() / "portal.db").approvals(limit)
    print(f"policy: {approvals_file()}" + ("" if approvals_file().exists() else " (none yet: ask for everything)"))
    if not rows:
        print("no approval requests yet")
    for r in rows:
        decided = r["decision"] or "waiting"
        by = f" by {r['by']}" if r["by"] else ""
        always = " (always)" if r["always"] else ""
        print(f"  {r['requested']}  {decided:9}{by}{always}  [{r['risk']}] {r['summary']}")
    return 0


def status_(port: int) -> int:
    base = f"http://127.0.0.1:{port}/v1"
    try:
        urllib.request.urlopen(f"{base}/health", timeout=3).read()
    except (urllib.error.URLError, OSError) as exc:
        print(f"the Portal is not running on port {port}: {exc}")
        return 1
    request = urllib.request.Request(f"{base}/sessions",
                                     headers={"Authorization": f"Bearer {local_token()}"})
    sessions = json.load(urllib.request.urlopen(request, timeout=3))["sessions"]
    print(f"the Portal is running on port {port}; {len(sessions)} sessions")
    for s in sessions:
        state = "running" if s["running"] else "idle"
        print(f"  {s['session']}  {s['surface']:6} {state:7} {s['followers']} following  "
              f"{s['last']} events  {s['root']}")
    return 0


def projects_cmd(args) -> int:
    import projects
    if args.action == "add":
        try:
            p = projects.add(args.folder, args.name)
        except ValueError as exc:
            print(exc)
            return 1
        print(f"{p.name}: {p.root}")
        return 0
    if args.action == "remove":
        if not projects.remove(args.name):
            print(f"no project called {args.name} in {projects.projects_file()}"
                  " (the setup's folder is always one: change it in the TUI's setup)")
            return 1
        print(f"{args.name} removed")
        return 0
    listed = projects.load()
    print("projects a conversation can open:" if listed else "no projects yet")
    for p in listed:
        print(f"  {p.name:20} {p.root}")
    return 0


def pending_(port: int) -> int:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/devices",
                                     headers={"Authorization": f"Bearer {local_token()}"})
    try:
        pending = json.load(urllib.request.urlopen(request, timeout=3))["pending"]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        print(f"cannot ask the Portal on port {port}: {exc}")
        return 1
    if not pending:
        print("no device is asking to connect")
    for k in pending:
        user = f", user {k['login']}" if k.get("login") else ""
        print(f"  {k['node']} ({k['address']}{user}) since {k['first']}\n"
              f"    let it in: python -m portal devices add {k['node']}"
              + (f" --login {k['login']}" if k.get("login") else ""))
    return 0


def devices_(args) -> int:
    if args.action == "pending":
        return pending_(args.port or configured_port())
    devices = load_devices()
    if args.action == "add":
        name = args.name or args.node
        may = [m.strip() for m in args.may.split(",") if m.strip()]
        unknown = set(may) - {"chat", "read", "approve"}
        if unknown:
            print(f"unknown permissions: {', '.join(sorted(unknown))}")
            return 2
        devices = [d for d in devices if d.name != name]
        devices.append(Device(name=name, node=args.node, login=args.login, may=may))
        save_devices(devices)
        print(f"{name} ({args.node}) may now connect: {', '.join(may)}")
        return 0
    if args.action == "remove":
        kept = [d for d in devices if d.name != args.name]
        if len(kept) == len(devices):
            print(f"no device called {args.name}")
            return 1
        save_devices(kept)
        print(f"{args.name} removed; it can no longer connect")
        return 0
    print("devices that may connect:" if devices else "no devices may connect yet")
    for d in devices:
        print(f"  {d.name:16} node {d.node:20} may {','.join(d.may)}" + (f"  user {d.login}" if d.login else ""))
    try:
        status = json.loads(subprocess.run(["tailscale", "status", "--json"], capture_output=True,
                                           text=True, timeout=5).stdout or "{}")
        peers = [p.get("HostName", "?") + ("" if p.get("Online") else " (offline)")
                 for p in (status.get("Peer") or {}).values()]
        if peers:
            print("machines in the tailnet: " + ", ".join(sorted(peers)))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
