"""daex: the one command for DAEX on this machine.

    daex                         the TUI (any folder: it is launched from this checkout)
    daex ask "question"          one answer in the terminal, with the config's model
    daex config ...              show, get, set, edit the config, its providers and keys
    daex update [--pull]         rebuild, test and restart the Portal on this checkout's code
    daex agent ...               the agents Icarus hands work to: list, add, check, remove
    daex doctor [--fix] [--live] what is wrong, and how to fix it
    daex portal ...              the Portal's own commands (python -m portal ...)
    daex portal discord          the Discord bot: set it up, say where it answers and what it may do
    daex install                 put `daex` on your PATH (~/.local/bin)

It runs from the checkout it lives in, so a change you make there is what `daex update` applies.
"""

from __future__ import annotations

import argparse
import getpass
import json
import re
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent
WIN = sys.platform == "win32"
sys.path.insert(0, str(REPO))

import daexconfig  # noqa: E402

# ---------- output ----------
TTY = sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if TTY else text


def ok(text: str) -> None:
    print(f"  {_c('32', '✓')} {text}")


def warn(text: str, fix: str = "") -> None:
    print(f"  {_c('33', '!')} {text}" + (f"\n      {_c('2', fix)}" if fix else ""))


def bad(text: str, fix: str = "") -> None:
    print(f"  {_c('31', '✗')} {text}" + (f"\n      {_c('2', fix)}" if fix else ""))


def head(text: str) -> None:
    print(_c("1", text))


def die(text: str, code: int = 1) -> int:
    sys.stdout.flush()
    print(f"daex: {text}", file=sys.stderr)
    return code


# ---------- daex config ----------
PRESETS = {  # what `provider add` fills in when only a kind or a well-known name is given
    "anthropic": {"kind": "anthropic"},
    "chatgpt": {"kind": "chatgpt"},  # a ChatGPT plan: no key, `daex login chatgpt` signs in
    "gemini": {"kind": "openai", "url": "https://generativelanguage.googleapis.com/v1beta/openai"},
    "openai": {"kind": "openai", "url": "https://api.openai.com/v1"},
    "openrouter": {"kind": "openai", "url": "https://openrouter.ai/api/v1"},
    "groq": {"kind": "openai", "url": "https://api.groq.com/openai/v1"},
    "ollama": {"kind": "openai", "url": "http://127.0.0.1:11434/v1"},
    "llamacpp": {"kind": "openai", "url": "http://127.0.0.1:8080/v1"},
    "lmstudio": {"kind": "openai", "url": "http://127.0.0.1:1234/v1"},
}


def config_cmd(args) -> int:
    action = args.action or "show"
    if action == "models":
        return models_cmd(args)
    path = daexconfig.config_file()
    if action == "path":
        print(path)
        return 0
    cfg, problems = daexconfig.read()
    if action == "show":
        if getattr(args, "json", False):
            print(json.dumps(daexconfig.shown(cfg), indent=1))
            return 0
        _summary(cfg, path)
        for p in problems:
            bad(p)
        return 1 if problems else 0
    if action == "get":
        try:
            value = daexconfig.get_path(daexconfig.shown(cfg), args.key)
        except KeyError:
            return die(f"{args.key} is not set")
        print(value if isinstance(value, str) else json.dumps(value, indent=1))
        return 0
    if action in ("set", "unset"):
        as_json = getattr(args, "json", False)
        parts = args.key.split(".")
        if parts[0] == "version" or not all(parts):
            message = "the version is the program's to change (daex config migrate)" if parts[0] == "version" else f"{args.key} is not a setting's path"
            if as_json:
                print(json.dumps({"ok": False, "problems": [message]}))
                return 1
            return die(message)
        moved = None
        if action == "set":
            value = daexconfig.parse_value(args.value)
            # a key typed where a provider's key goes: into secrets.json, the config names it
            name = "tavily" if parts == ["web", "key"] else parts[1] if len(parts) == 3 and parts[0] == "providers" and parts[2] == "key" else ""
            if name and isinstance(value, str) and value and not daexconfig.is_reference(value):
                daexconfig.set_secret(name, value)
                value = moved = f"secret:{name}"
            daexconfig.set_path(cfg, args.key, value)
        else:
            daexconfig.unset_path(cfg, args.key)
        if as_json:
            problems = daexconfig.validate(cfg)
            if not problems:
                daexconfig.save(cfg)
            print(json.dumps({"ok": not problems, "problems": problems, "moved": moved}))
            return 1 if problems else 0
        if moved:
            ok(f"the key is kept in secrets.json; the config names it {moved}")
        return _save_checked(cfg)
    if action == "migrate":
        return migrate_config(verbose=True)
    if action == "edit":
        return edit_config()
    if action == "use":
        return use_model(cfg, args)
    if action == "provider":
        return provider_cmd(cfg, args)
    if action == "key":
        return key_cmd(args)
    return die(f"unknown config action {action}")


def _summary(cfg: dict, path: Path) -> None:
    head(f"config  {_tilde(path)}" + ("" if path.exists() else "  (not written yet: defaults)"))
    for role in daexconfig.ROLES:
        m = daexconfig.model_for(cfg, role)
        explicit = (cfg.get("models") or {}).get(role)
        if m is None:
            print(f"  {role:<7} {_c('2', 'none' if role != 'embed' else 'none: recall searches by keyword')}")
            continue
        where = m.get("url") or ""
        local = "this machine/network" if daexconfig.is_local(where) else _c("33", "hosted: the conversation is sent there")
        key = ""
        if m.get("keyRef"):
            key = f", key {m['keyRef']}" + ("" if m.get("key") else _c("31", " (missing)"))
        same = "  (= main)" if role in ("memory", "worker", "lead") and explicit is None else ""
        print(f"  {role:<7} {m.get('model') or '(the server’s)'} on {m['name']} ({m['kind']}, {where}{key}){same}  {_c('2', local)}")
    a = cfg["agent"]
    print(f"  agent   budget {a['budget'] or 'auto'}, {a['maxTurns']} turns, hands {', '.join(a['hands'])}, "
          f"temperature {a['temperature']}, compaction {a['compaction']}")
    p = cfg["portal"]
    print(f"  portal  port {p['port']}, lends its model: {p['lendModel']}" + (", local only" if p.get("localOnly") else ""))
    names = sorted((cfg.get("providers") or {}).keys())
    print(f"  providers: {', '.join(names) or 'none'}   (daex config provider list)")


def _save_checked(cfg: dict) -> int:
    problems = daexconfig.validate(cfg)
    if problems:
        for p in problems:
            bad(p)
        return die("not saved: the config would not be valid")
    daexconfig.save(cfg)
    ok(f"saved {_tilde(daexconfig.config_file())} (the Portal applies it within seconds)")
    return 0


def migrate_config(verbose: bool = False) -> int:
    path = daexconfig.config_file()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if verbose:
            ok("no config yet: setup in the TUI writes one")
        return 0
    except (OSError, ValueError) as exc:
        return die(f"{path} cannot be read: {exc}")
    cfg, changed = daexconfig.migrate(raw)
    if not changed or raw.get("version") == daexconfig.VERSION:
        if verbose:
            ok(f"the config is version {daexconfig.VERSION} already")
        if changed:  # only defaults were missing: no need to write them in
            pass
        return 0
    backup = path.with_name(f"config.v{raw.get('version', 1)}.json.bak")
    shutil.copy2(path, backup)
    os.chmod(backup, 0o600)
    daexconfig.save(cfg)
    ok(f"config moved to version {daexconfig.VERSION}; the old one is in {_tilde(backup)}")
    return 0


def edit_config() -> int:
    import shlex
    path = daexconfig.config_file()
    if not path.exists():
        daexconfig.save(daexconfig.load())
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ("notepad" if WIN else "nano")
    parts = [p.strip('"') for p in shlex.split(editor, posix=not WIN)] or (["notepad"] if WIN else ["nano"])
    while True:
        try:
            subprocess.call([*parts, str(path)])
        except FileNotFoundError:
            return die(f"editor {parts[0]!r} not found (set EDITOR or VISUAL)")
        cfg, problems = daexconfig.read()
        if not problems:
            ok("the config is valid; the Portal applies it within seconds")
            return 0
        for p in problems:
            bad(p)
        if not sys.stdin.isatty() or input("  edit again? [Y/n] ").strip().lower() == "n":
            return 1


def _models_of(cfg: dict, name: str) -> dict:
    """The models a provider offers, as it lists them; or why it does not."""
    import providers as prov

    p = cfg["providers"][name]
    out = {"provider": name, "kind": p.get("kind"), "models": [], "local": daexconfig.is_local(p.get("url"))}
    spec = {**p, "name": name, "key": daexconfig.resolve(p.get("key"))}
    if p.get("key") and not spec["key"]:
        return {**out, "problem": f"its key {p['key']} is not there"}
    try:
        return {**out, "models": [_plain(m) for m in prov.make(spec).models()]}
    except prov.ProviderError as exc:
        return {**out, "problem": str(exc)}


def models_cmd(args) -> int:
    """What each provider offers, and which model each role runs on."""
    from concurrent.futures import ThreadPoolExecutor

    cfg, _ = daexconfig.read()
    roles = {r: m for r, m in (cfg.get("models") or {}).items() if isinstance(m, dict)}
    # a server that only makes embeddings has nothing to talk with
    only_embeds = {m.get("provider") for r, m in roles.items() if r == "embed"} - {m.get("provider") for r, m in roles.items() if r != "embed"}
    names = [n for n in cfg.get("providers") or {} if n not in only_embeds]
    with ThreadPoolExecutor(max_workers=8) as pool:
        listed = list(pool.map(lambda n: _models_of(cfg, n), names))
    if args.json:
        print(json.dumps({"ok": True, "providers": listed, "roles": {
            r: {"provider": m.get("provider"), "model": next((x for p in listed if p["provider"] == m.get("provider") for x in p["models"]
                                                             if _same_model(str(m.get("model") or ""), x)), m.get("model") or "")}
            for r, m in roles.items()}}))
        return 0
    for p in listed:
        head(p["provider"])
        if p.get("problem"):
            warn(p["problem"])
        for m in p["models"]:
            uses = [r for r, x in roles.items() if x.get("provider") == p["provider"] and _same_model(str(x.get("model") or ""), m)]
            print(f"  {m}" + (f"  ({', '.join(uses)})" if uses else ""))
    return 0


def _plain(model: str) -> str:
    """llama.cpp calls a model by its file: without the folder and the ending it reads as a name."""
    return re.sub(r"(-\d{5}-of-\d{5})?\.gguf$", "", re.split(r"[\\/]", model)[-1]) if model.endswith(".gguf") else model


def _same_model(configured: str, listed: str) -> bool:
    """The TUI's setup keeps no more than 30 characters of a local model's name, and no folder."""
    return _plain(configured) == listed or (len(configured) == 30 and listed.split("/")[-1].startswith(configured))


def use_model(cfg: dict, args) -> int:
    providers = cfg.get("providers") or {}
    role = args.role
    if args.json:  # the TUI's /model: nothing is written unless the provider answers and has it
        problem = ""
        if args.provider == "main" and role != "main":
            cfg["models"][role] = None
        elif args.provider not in providers:
            problem = f"no provider called {args.provider}"
        else:
            found = _models_of(cfg, args.provider)
            problem = found.get("problem") or (
                f"{args.provider} does not list {args.model}" if found["models"] and not any(_same_model(args.model or "", m) for m in found["models"]) else "")
            if not problem:
                cfg["models"][role] = _entry(cfg, role, args)
        problems = [problem] if problem else daexconfig.validate(cfg)
        if not problems:
            daexconfig.save(cfg)
        print(json.dumps({"ok": not problems, "problem": "; ".join(problems)}))
        return 1 if problems else 0
    if args.provider not in providers:
        return die(f"no provider called {args.provider} (daex config provider list)")
    cfg["models"][role] = _entry(cfg, role, args)
    return _save_checked(cfg)


def _entry(cfg: dict, role: str, args) -> dict:
    was = (cfg.get("models") or {}).get(role) or {}
    entry = {"provider": args.provider}
    same_server = was.get("provider") == args.provider and daexconfig.is_local(cfg["providers"][args.provider].get("url"))
    if was.get("provider") == args.provider and (same_server or args.model in (None, was.get("model"))):  # keep what it was told
        entry.update({k: v for k, v in was.items() if k in ("model", "context", "maxOutput")})
    if args.model:
        entry["model"] = args.model
    if args.context:
        entry["context"] = args.context
    return entry


def provider_cmd(cfg: dict, args) -> int:
    sub = args.paction or "list"
    providers = cfg.setdefault("providers", {})
    if sub == "list":
        if not providers:
            print("no providers: daex config provider add NAME")
        for name, p in sorted(providers.items()):
            key = p.get("key")
            state = ""
            if key:
                state = " key " + (key if daexconfig.is_reference(key) else "(written in the config)")
                state += "" if daexconfig.resolve(key) else _c("31", " missing")
            uses = [r for r in daexconfig.ROLES if ((cfg.get("models") or {}).get(r) or {}).get("provider") == name]
            default_url = daexconfig.CHATGPT_URL if p.get("kind") == "chatgpt" else daexconfig.ANTHROPIC_URL
            print(f"  {name:<12} {p.get('kind'):<9} {p.get('url') or default_url}{state}"
                  + (f"  ({', '.join(uses)})" if uses else ""))
        return 0
    if sub == "add":
        name = args.name
        preset = PRESETS.get(args.kind or name, {}) if not args.url or not args.kind else {}
        entry = {**providers.get(name, {}), **preset}
        if args.kind:
            entry["kind"] = args.kind
        if args.url:
            entry["url"] = args.url.rstrip("/")
        if not entry.get("kind"):
            return die(f"say what {name} is: --kind openai --url URL, or --kind anthropic "
                       f"(known names: {', '.join(PRESETS)})")
        if args.key_env:
            entry["key"] = f"env:{args.key_env}"
        elif args.key or ((entry["kind"] == "anthropic" or name == "gemini") and not entry.get("key")) or args.ask_key:
            value = args.key if args.key and args.key != "-" else _read_key(name)
            if value:
                daexconfig.set_secret(name, value)
                entry["key"] = f"secret:{name}"
        providers[name] = entry
        if entry["kind"] == "chatgpt":
            import chatgpt_auth
            if not chatgpt_auth.status()["signedIn"]:
                warn("not signed in to ChatGPT yet", "daex login chatgpt")
        if args.use:
            cfg["models"][args.use] = {"provider": name, **({"model": args.model} if args.model else {})}
        elif args.model:
            cfg["models"]["main"] = {"provider": name, "model": args.model}
        return _save_checked(cfg)
    if sub == "remove":
        if args.name not in providers:
            return die(f"no provider called {args.name}")
        users = [r for r in daexconfig.ROLES if ((cfg.get("models") or {}).get(r) or {}).get("provider") == args.name]
        if users and not args.force:
            return die(f"{args.name} runs {', '.join(users)}: choose another first (daex config use), or --force")
        for r in users:
            cfg["models"][r] = None
        ref = providers.pop(args.name).get("key")
        if ref and str(ref) == f"secret:{args.name}":
            daexconfig.set_secret(args.name, None)
        return _save_checked(cfg)
    if sub == "test":
        return provider_test(cfg, args.name, args.live, args.model)
    return die(f"unknown provider action {sub}")


def _read_key(name: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(f"  {name} API key (kept in {_tilde(daexconfig.secrets_file())}): ").strip()
    return sys.stdin.readline().strip()


def key_cmd(args) -> int:
    if args.kaction == "set":
        value = _read_key(args.name)
        if not value:
            return die("no key given")
        daexconfig.set_secret(args.name, value)
        ok(f"kept as secret:{args.name} in {_tilde(daexconfig.secrets_file())}")
        return 0
    if args.kaction == "remove":
        daexconfig.set_secret(args.name, None)
        ok(f"secret:{args.name} removed")
        return 0
    for name in sorted(daexconfig.secrets()):
        print(f"  secret:{name}")
    return 0


def provider_test(cfg: dict, name: str | None, live: bool, model: str | None = None) -> int:
    """Reach a provider: list its models (free), and with --live ask one tiny question with a
    tool, as the agent does (a hosted provider charges for it)."""
    import providers as prov

    names = [name] if name else [m.get("provider") for m in (cfg.get("models") or {}).values() if m]
    failed = 0
    for n in dict.fromkeys(names):
        p = (cfg.get("providers") or {}).get(n)
        if p is None:
            bad(f"no provider called {n}")
            failed += 1
            continue
        role = next((r for r in daexconfig.ROLES if ((cfg.get("models") or {}).get(r) or {}).get("provider") == n), None)
        spec = daexconfig.model_for(cfg, role) if role else {**p, "name": n, "key": daexconfig.resolve(p.get("key"))}
        if model:
            spec["model"] = model
        failed += _test_one(prov, n, spec, live and role != "embed")
    return 1 if failed else 0


def _test_one(prov, name: str, spec: dict, live: bool) -> int:
    try:
        provider = prov.make(spec)
    except prov.ProviderError as exc:
        bad(f"{name}: {exc}")
        return 1
    if spec.get("keyRef") and not spec.get("key"):
        bad(f"{name}: its key {spec['keyRef']} is not there", f"daex config key set {name}")
        return 1
    try:
        listed = provider.models()
        ok(f"{name}: reachable, {len(listed)} model(s)" + (f", {provider.model} among them" if provider.model in listed else ""))
        if provider.model and listed and provider.model not in listed and not provider.local:
            warn(f"{name}: {provider.model} is not in its list", "check the name: daex config provider test --model NAME")
    except prov.ProviderError as exc:
        (warn if exc.kind not in ("auth",) else bad)(f"{name}: {exc}")
        if exc.kind == "auth":
            return 1
    if not live:
        return 0
    tool = {"type": "function", "function": {"name": "get_time", "description": "The time now.",
                                             "parameters": {"type": "object", "properties": {}}}}
    try:
        reply = provider.chat([{"role": "system", "content": "Call get_time, then say the time."},
                               {"role": "user", "content": "What time is it?"}], [tool],
                              temperature=None if provider.kind in ("anthropic", "chatgpt") else 0.2, max_tokens=256)
    except prov.ProviderError as exc:
        bad(f"{name}: a question failed: {exc}")
        return 1
    if reply.tool_calls:
        ok(f"{name}: answered and called a tool ({reply.prompt_tokens} tokens in, {reply.completion_tokens} out)")
    else:
        warn(f"{name}: answered but did not call the tool: the agent needs tool calling",
             "pick a model that supports tools (function calling)")
    return 0


def _tilde(p: Path | str) -> str:
    s, home = str(p), str(Path.home())
    if WIN:
        ns, nh = os.path.normcase(s), os.path.normcase(home)
        return "~" + s[len(home):] if ns == nh or ns.startswith(nh + "\\") or ns.startswith(nh + "/") else s
    return "~" + s[len(home):] if s == home or s.startswith(home + "/") else s


# ---------- the parser ----------
def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="daex", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")

    cfg = sub.add_parser("config", help="show and change the config")
    csub = cfg.add_subparsers(dest="action")
    show = csub.add_parser("show")
    show.add_argument("--json", action="store_true", help="the whole config (keys hidden)")
    csub.add_parser("path")
    get = csub.add_parser("get")
    get.add_argument("key", help="a dotted path, like agent.maxTurns")
    st = csub.add_parser("set")
    st.add_argument("key")
    st.add_argument("value", help="JSON (3, true, null, [..], {..}) or text")
    st.add_argument("--json", action="store_true", help="answer in JSON (for the TUI)")
    un = csub.add_parser("unset")
    un.add_argument("key")
    un.add_argument("--json", action="store_true", help="answer in JSON (for the TUI)")
    csub.add_parser("edit", help="open it in $EDITOR, and check it")
    csub.add_parser("migrate", help="write an older config as version 2 (a backup is kept)")
    ml = csub.add_parser("models", help="the models your providers offer")
    ml.add_argument("--json", action="store_true", help="answer in JSON (for the TUI)")
    use = csub.add_parser("use", help="run a role on a provider's model")
    use.add_argument("provider")
    use.add_argument("model", nargs="?")
    use.add_argument("--role", choices=daexconfig.ROLES, default="main")
    use.add_argument("--json", action="store_true", help="answer in JSON, and write nothing unless the provider has the model (for the TUI)")
    use.add_argument("--context", type=int, help="the model's context in tokens, if the server does not say")
    prov = csub.add_parser("provider", help="the model servers")
    psub = prov.add_subparsers(dest="paction")
    psub.add_parser("list")
    add = psub.add_parser("add", help=f"add or change one; known names: {', '.join(PRESETS)}")
    add.add_argument("name")
    add.add_argument("--kind", choices=daexconfig.KINDS)
    add.add_argument("--url")
    add.add_argument("--key", help="the key; '-' or nothing reads it without echoing (kept in secrets.json)")
    add.add_argument("--ask-key", action="store_true", help="ask for a key")
    add.add_argument("--key-env", help="read the key from this environment variable instead")
    add.add_argument("--model", help="make it the main model, with this model")
    add.add_argument("--use", choices=daexconfig.ROLES, help="run this role on it")
    rm = psub.add_parser("remove")
    rm.add_argument("name")
    rm.add_argument("--force", action="store_true")
    test = psub.add_parser("test", help="reach it; --live also asks one tiny question (costs tokens)")
    test.add_argument("name", nargs="?")
    test.add_argument("--live", action="store_true")
    test.add_argument("--model")
    key = csub.add_parser("key", help="keys in secrets.json")
    ksub = key.add_subparsers(dest="kaction")
    ksub.add_parser("list")
    kset = ksub.add_parser("set")
    kset.add_argument("name")
    krm = ksub.add_parser("remove")
    krm.add_argument("name")
    up = sub.add_parser("update", help="pull upstream when safe, check, rebuild, restart the Portal")
    up.add_argument("--no-pull", action="store_true", help="apply the checkout as it is, without asking upstream")
    up.add_argument("--tests", action="store_true", help="run both test suites before restarting (as daex doctor --tests)")
    up.add_argument("--no-build", action="store_true", help="leave the TUI binary as it is")
    up.add_argument("--wait", type=int, default=120,
                    help="seconds to wait for a running answer or approval before restarting")
    up.add_argument("--force", action="store_true", help="restart even if an answer is running")
    up.add_argument("--no-unit", action="store_true", help="do not install the systemd unit")

    doc = sub.add_parser("doctor", help="check everything; say how to fix what is wrong")
    doc.add_argument("--fix", action="store_true", help="fix what is safe to fix")
    doc.add_argument("--tests", action="store_true", help="run both test suites too, with their progress (about 2 minutes)")
    doc.add_argument("--live", action="store_true",
                     help="ask hosted models one tiny question too (costs tokens); local ones are always asked")

    li = sub.add_parser("login", help="sign in to a provider (chatgpt plan, or gemini API key)")
    li.add_argument("provider", choices=["chatgpt", "gemini"])
    li.add_argument("--no-browser", action="store_true", help="print the address instead of opening it (chatgpt)")
    li.add_argument("--status", action="store_true", help="say whether signed in, and change nothing")
    li.add_argument("--json", action="store_true", help="for programs (the TUI): one JSON object per line")
    li.add_argument("--port", type=int, default=0, help="the callback's port on 127.0.0.1 (default 1455, chatgpt)")
    li.add_argument("--key", help="API key (use - to read from stdin, gemini)")
    li.add_argument("--key-env", help="read the API key from this environment variable (gemini)")
    lo = sub.add_parser("logout", help="sign out, or remove a saved provider key (chatgpt, gemini)")
    lo.add_argument("provider", choices=["chatgpt", "gemini"])

    ag = sub.add_parser("agent", help="the agents Icarus hands work to")
    asub = ag.add_subparsers(dest="agent_cmd", required=True)
    for name, what in (("list", "which there are, and what each needs"), ("add", "install an agent's adapter, in DAEX's own folder"),
                       ("check", "start it and see that it is signed in (asks its model nothing)"), ("remove", "take the adapter away again")):
        one = asub.add_parser(name, help=what)
        if name != "list":
            one.add_argument("name")
        one.add_argument("--json", action="store_true", help="for programs (the TUI)")

    sub.add_parser("install", help="put daex on your PATH (~/.local/bin/daex)")
    sub.add_parser("restart", help="restart the Portal (after any running answer)")
    sub.add_parser("status", help="the Portal: running, its code, its sessions")
    return ap


# ---------- the Portal: where, what it runs, starting and stopping ----------
UNIT_NAME = "daex-portal.service"


def portal_port() -> int:
    if os.environ.get("DAEX_PORTAL_PORT"):
        return int(os.environ["DAEX_PORTAL_PORT"])
    return int(daexconfig.load()["portal"].get("port") or 8795)


def health(port: int | None = None, timeout: float = 2.0) -> dict | None:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port or portal_port()}/v1/health", timeout=timeout) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def checkout_code() -> str:
    """The same hash the Portal reports for the code it started from (portal.server.code_hash)."""
    import hashlib
    h = hashlib.sha256()
    for path in sorted([*REPO.glob("*.py"), *(REPO / "portal").glob("*.py"), REPO / "schema/v1/events.json"]):
        try:
            h.update(path.name.encode() + b"\0" + path.read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:16]


def _no_window() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if WIN else {}


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30, **_no_window()).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def systemd() -> dict:
    """The Portal's user unit: whether systemd runs here, the unit is installed, and its process."""
    state = {"systemd": False, "installed": False, "active": False, "pid": None,
             "path": Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user" / UNIT_NAME}
    if not shutil.which("systemctl"):
        return state
    try:
        out = subprocess.run(["systemctl", "--user", "show", UNIT_NAME, "-p", "LoadState,ActiveState,MainPID"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return state
    if out.returncode != 0:
        return state
    props = dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)
    state["systemd"] = True
    state["installed"] = props.get("LoadState") == "loaded"
    state["active"] = props.get("ActiveState") == "active"
    state["pid"] = int(props.get("MainPID") or 0) or None
    return state


def unit_text() -> str:
    from portal.__main__ import UNIT
    return UNIT.format(repo=REPO, python=sys.executable)


def install_unit() -> bool:
    unit = systemd()
    if not unit["systemd"]:
        warn("systemd is not here: the Portal runs as a process of its own", "it is started by daex or the TUI when needed")
        return False
    path = unit["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(unit_text())
    for cmd in (["daemon-reload"], ["enable", UNIT_NAME]):
        subprocess.run(["systemctl", "--user", *cmd], capture_output=True, timeout=30)
    ok(f"the Portal is a systemd user unit now ({_tilde(path)}): it starts at login, and restarts if it fails")
    return True


def _wait_for(test, seconds: float) -> bool:
    import time
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return True
        time.sleep(0.25)
    return test()


def listener_pid(port: int) -> int | None:
    """The process listening on this port on 127.0.0.1: for a Portal too old to say its pid."""
    if WIN:
        _, out = _run(["netstat", "-ano"])
        target = str(port)
        for line in out.splitlines():
            parts = line.split()
            if (len(parts) >= 5 and parts[0].upper() == "TCP"
                    and parts[1].rsplit(":", 1)[-1] == target
                    and (parts[2] in ("0.0.0.0:0", "[::]:0") or parts[3].upper() == "LISTENING")
                    and parts[4].isdigit()):
                return int(parts[4])
        return None
    try:
        inodes = set()
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            for line in Path(table).read_text().splitlines()[1:]:
                parts = line.split()
                if parts[3] == "0A" and int(parts[1].rsplit(":", 1)[1], 16) == port:  # LISTEN
                    inodes.add(parts[9])
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                for fd in (proc / "fd").iterdir():
                    link = os.readlink(fd)
                    if link.startswith("socket:[") and link[8:-1] in inodes:
                        return int(proc.name)
            except OSError:
                continue
    except OSError:
        pass
    out = _run(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"])[1].split()
    return int(out[0]) if out and out[0].isdigit() else None


def stop_pid(pid: int) -> None:
    import signal
    if WIN:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        if not _wait_for(lambda: not _alive(pid), 5):
            _run(["taskkill", "/T", "/F", "/PID", str(pid)])
            _wait_for(lambda: not _alive(pid), 5)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    if not _wait_for(lambda: not _alive(pid), 10):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _alive(pid: int) -> bool:
    if WIN:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: alive, another user
        try:
            code = ctypes.c_ulong()
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


_started: list = []  # Portals started here: they outlive this command, on purpose


def start_portal(port: int) -> bool:
    """Start the Portal: through its unit when it has one, else as a process of its own."""
    unit = systemd()
    if unit["installed"] and not os.environ.get("DAEX_PORTAL_PORT"):
        subprocess.run(["systemctl", "--user", "restart", UNIT_NAME], capture_output=True, timeout=30)
    else:
        from portal.config import state_dir
        state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
        detach = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
                  if WIN else {"start_new_session": True})
        with open(state_dir() / "portal.log", "a", encoding="utf-8") as log:  # the Portal keeps its own copy
            _started.append(subprocess.Popen(
                [sys.executable, "-m", "portal", "serve", "--port", str(port)], cwd=REPO,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log, **detach,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}))
    return _wait_for(lambda: health(port) is not None, 20)


def wait_idle(port: int, wait: int, force: bool) -> bool:
    """Wait for answers and approvals in progress to finish: a restart would cut them."""
    import time
    h = health(port)
    if not h or force or (not h.get("busy") and not h.get("approvals")):
        return True
    print(f"  … the Portal is answering ({h.get('busy', 0)} turn(s), {h.get('approvals', 0)} approval(s) waiting); "
          f"waiting up to {wait}s")
    end = time.time() + wait
    while time.time() < end:
        time.sleep(1)
        h = health(port)
        if not h or (not h.get("busy") and not h.get("approvals")):
            return True
    if sys.stdin.isatty() and input("  still busy: restart anyway, cutting it short? [y/N] ").strip().lower() == "y":
        return True
    return False


def restart_portal(port: int, wait: int = 120, force: bool = False) -> int:
    """Restart the Portal on this checkout's code, after anything running, and check it did."""
    before = health(port)
    if before and not wait_idle(port, wait, force):
        return die("not restarted: an answer is still running (--force to cut it, --wait N to wait longer)")
    unit = systemd()
    old_pid = (before.get("pid") or listener_pid(port)) if before else None
    if old_pid and (not unit["installed"] or old_pid != unit["pid"]):
        stop_pid(int(old_pid))  # a Portal the unit did not start: it would hold the port
        if not _wait_for(lambda: (h := health(port)) is None or h.get("pid") != old_pid, 10):
            return die(f"the old Portal (pid {old_pid}) did not stop")
    if (health(port) is None or unit["installed"]) and not start_portal(port):
        from portal.config import state_dir
        hint = "" if WIN else f" or journalctl --user -u {UNIT_NAME}"
        return die(f"the Portal did not come back on port {port}; see {_tilde(state_dir() / 'portal.log')}{hint}")
    after = health(port) or {}
    if old_pid and after.get("pid") == old_pid:
        return die("the Portal did not restart (the same process answers)")
    if after.get("code") != checkout_code():
        warn("the Portal answers, but not with this checkout's code", "daex doctor says more")
        return 1
    ok(f"the Portal runs this checkout now (pid {after.get('pid')}, {(after.get('commit') or '')[:7]}"
       + (" with uncommitted changes" if after.get("dirty") else "") + ")")
    return 0


# ---------- daex update ----------
def bun() -> str | None:
    local = Path.home() / ".bun/bin" / ("bun.exe" if WIN else "bun")
    return shutil.which("bun") or (str(local) if local.exists() else None)


def tui_binary() -> Path:
    return REPO / "tui/dist" / ("daex-tui.exe" if WIN else "daex-tui")


def _step(name: str) -> None:
    print(_c("1", f"\n{name}"))


def _run(cmd: list[str], cwd: Path | None = None, quiet: bool = False, timeout: int = 900) -> tuple[int, str]:
    try:  # cwd: the checkout as it is now (REPO is read when called, not when defined)
        out = subprocess.run(cmd, cwd=cwd or REPO, capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, **_no_window(),
                             env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    except subprocess.TimeoutExpired:
        return 1, f"{' '.join(cmd)} took longer than {timeout}s"
    except OSError as exc:
        return 1, str(exc)
    return out.returncode, (out.stdout + out.stderr)


def _stamp_file() -> Path:
    from portal.config import state_dir
    return state_dir() / "update.json"


def update_cmd(args) -> int:
    """Bring the checkout up to its upstream when that is safe, check the new code, and restart
    the Portal on it; if the new code does not load or the Portal does not come back, go back
    to the commit it was on and restart that."""
    import hashlib
    import time
    started = time.time()
    port = portal_port()
    head(f"daex update  {_tilde(REPO)}")
    before = git("rev-parse", "HEAD")

    pulled = False
    if not args.no_pull:
        _step("upstream")
        pulled = pull_upstream()
        if pulled is None:
            return 1

    def fail(message: str) -> int:
        if pulled and before:
            rollback(before, port, restarted=False)
        return die(message + ("" if not pulled else "; the checkout is back where it was"))

    _step("config")
    if migrate_config():
        return fail("the config could not be migrated")
    cfg, problems = daexconfig.read()
    for p in problems:
        bad(p)
    if problems:
        return fail("fix the config first (daex config edit), then update again")
    ok("the config is valid" if daexconfig.config_file().exists() else "no config yet: the TUI's setup writes one (run daex)")

    _step("dependencies")
    try:
        import websockets  # noqa: F401
        ok("python: websockets is there")
    except ImportError:
        return fail(f"python needs websockets: {sys.executable} -m pip install --user websockets")
    b = bun()
    tui = REPO / "tui"
    stamps = {}
    try:
        stamps = json.loads(_stamp_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    lock = hashlib.sha256(b"".join((tui / f).read_bytes() for f in ("package.json", "bun.lock") if (tui / f).exists())).hexdigest()
    if not b:
        warn("bun is not installed: the TUI cannot be built or run", "https://bun.sh")
    elif lock != stamps.get("lock") or not (tui / "node_modules").exists():
        print("  … installing the TUI's packages", flush=True)
        code, out = _run([b, "install"], cwd=tui)
        if code:
            return fail(f"bun install failed:\n{out}")
        ok("the TUI's packages installed")
    else:
        ok("the TUI's packages are current")

    import agents
    for spec in agents.load(cfg):
        if spec.outdated:
            print(f"  … bringing {spec.title}'s adapter to {spec.package.rpartition('@')[2]}", flush=True)
            try:
                ok(agents.add(spec))
            except agents.InstallError as exc:
                warn(f"{spec.title}'s adapter stays at {spec.version()}: {exc}")

    _step("check")
    problem = smoke_check()
    if problem:
        return fail(f"the new code does not load: {problem}")
    ok("the agent and the Portal load")
    if b and not args.no_build:
        print("  … building the TUI", flush=True)
        code, out = _run([b, "run", "build"], cwd=tui)
        if code:
            print(out[-3000:])
            return fail("the TUI did not build")
        ok(f"the TUI builds ({_tilde(tui_binary())})")

    if args.tests:
        _step("tests")
        if not run_tests():
            return fail("tests failed: nothing was restarted")

    _step("Portal")
    unit = systemd()
    if unit["systemd"] and not unit["installed"] and not args.no_unit and not os.environ.get("DAEX_PORTAL_PORT"):
        install_unit()
    elif unit["installed"] and unit["path"].exists() and unit["path"].read_text() != unit_text():
        unit["path"].write_text(unit_text())  # the checkout or python moved
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True, timeout=30)
        ok("the unit points at this checkout again")
    from portal import discord_setup
    if discord_setup.refresh_unit():
        ok("the Discord bot's unit does too")
    h = health(port)
    if h and h.get("code") == checkout_code() and not args.force and (not unit["installed"] or h.get("pid") == unit["pid"]):
        ok(f"the Portal already runs this code (pid {h.get('pid')}): not restarted")
        code = 0
    else:
        code = restart_portal(port, args.wait, args.force)
        if code and pulled and before and health(port) is None:
            rollback(before, port, restarted=True)
            return die("the Portal did not come back on the new code; the checkout is back where it was, "
                       "and the Portal runs that")
    _stamp_file().parent.mkdir(parents=True, exist_ok=True)
    _stamp_file().write_text(json.dumps({"lock": lock, "commit": git("rev-parse", "HEAD"), "previous": before,
                                         "code": checkout_code(), "at": time.strftime("%Y-%m-%dT%H:%M:%S")}) + "\n", encoding="utf-8")
    print(f"\n{'done' if not code else 'finished with problems'} in {time.time() - started:.0f}s")
    if not code and not args.tests:
        print(_c("2", "the test suites are not run here: daex doctor --tests runs them"))
    return code


def pull_upstream() -> bool | None:
    """Fast-forward to the upstream branch, only when nothing here could be lost: no local
    changes, and no local commits it lacks. True if it moved; False if it stayed (and why is
    said); None if pulling failed in a way that should stop the update."""
    if not (REPO / ".git").exists():
        warn("not a git checkout: nothing to pull")
        return False
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    upstream = git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    if branch in ("", "HEAD") or not upstream:
        warn(f"{'no branch is checked out' if branch in ('', 'HEAD') else f'{branch} has no upstream branch'}: nothing to pull",
             "applying the checkout as it is")
        return False
    print(f"  … asking {upstream.split('/')[0]} what is new", flush=True)
    code, out = _run(["git", "fetch", "--quiet"], timeout=90)
    if code:
        warn(f"could not reach {upstream.split('/')[0]}: {out.strip().splitlines()[-1] if out.strip() else 'no answer'}",
             "applying the checkout as it is")
        return False
    counts = git("rev-list", "--left-right", "--count", f"HEAD...{upstream}").split()
    ahead, behind = (int(counts[0]), int(counts[1])) if len(counts) == 2 else (0, 0)
    if not behind:
        ok(f"up to date with {upstream}" + (f" ({ahead} local commit(s) not pushed)" if ahead else ""))
        return False
    incoming = git("log", "--oneline", "--no-decorate", f"HEAD..{upstream}").splitlines()
    if git("status", "--porcelain", "--untracked-files=no"):
        warn(f"{upstream} has {behind} new commit(s), but this checkout has uncommitted changes: not pulling over them",
             "commit or stash them, then update again; until then the checkout is applied as it is")
        return False
    if ahead:
        warn(f"{branch} and {upstream} have both moved ({ahead} here, {behind} there): not pulling",
             f"merge or rebase yourself (git pull --rebase), then update again")
        return False
    print(f"  {behind} new commit(s) on {upstream}:")
    for line in incoming[:10]:
        print(_c("2", f"    {line}"))
    if len(incoming) > 10:
        print(_c("2", f"    … and {len(incoming) - 10} more"))
    code, out = _run(["git", "merge", "--ff-only", "--quiet", upstream])
    if code:
        bad(f"the fast-forward failed: {out.strip()[-400:]}", "nothing was changed; see git status")
        return None
    ok(f"moved to {git('rev-parse', '--short', 'HEAD')}")
    return True


def rollback(commit: str, port: int, restarted: bool) -> None:
    """Back to the commit the update started from (the tree was clean, so nothing is lost)."""
    code, out = _run(["git", "reset", "--keep", commit])
    if code:
        bad(f"could not go back to {commit[:7]}: {out.strip()[-300:]}", f"git reset --keep {commit[:7]}")
        return
    ok(f"back at {commit[:7]}")
    b = bun()
    if b and (REPO / "tui/node_modules").exists():
        _run([b, "run", "build"], cwd=REPO / "tui")
    if restarted:
        start_portal(port)


SMOKE_MODULES = ["daexconfig", "providers", "harness", "tools", "gate", "sandbox", "budget", "leads", "projects", "events", "memory_store",
                 "chatgpt_auth", "agent_stdio", "portal.server", "portal.sessions", "portal.model", "portal.__main__", "portal.places", "portal.discord_bot", "portal.discord_commands", "portal.discord_setup"]


def smoke_check() -> str | None:
    """The new code loads (every module the agent and the Portal run), in a process of its own."""
    probe = ("import importlib, json, sys\n"
             f"for m in {SMOKE_MODULES!r}:\n"
             "    importlib.import_module(m)\n"
             "json.load(open('schema/v1/events.json')); json.load(open('schema/v1/config.json'))\n")
    code, out = _run([sys.executable, "-c", probe], timeout=60)
    if code:
        lines = [l for l in out.strip().splitlines() if l.strip()]
        where = next((l.strip() for l in reversed(lines) if l.strip().startswith("File ")), "")
        found = re.search(r'File "([^"]+)", line (\d+)', where)
        place = f" ({_tilde(found.group(1))}:{found.group(2)})" if found else ""
        return (lines[-1] + place) if lines else "it exited with an error"
    return None


# ---------- the test suites, with their progress shown ----------
def run_tests() -> bool:
    """Both suites, as they run: the agent's test by test, the TUI's file by file."""
    import re
    import time

    tty = sys.stdout.isatty()
    passed_all = True

    def line(text: str) -> None:  # one line that keeps changing, on a terminal
        if tty:
            width = shutil.get_terminal_size((100, 20)).columns - 1
            sys.stdout.write("\r\033[K" + text[:width])
            sys.stdout.flush()

    def done_line() -> None:
        if tty:
            sys.stdout.write("\r\033[K")

    # the agent's
    try:
        import jsonschema  # noqa: F401
    except ImportError:
        bad("the agent's tests need jsonschema", f"{sys.executable} -m pip install --user jsonschema")
        return False
    code, out = _run([sys.executable, "-c", "import unittest; print(unittest.defaultTestLoader.discover('tests').countTestCases())"], timeout=60)
    total = int(out.strip().splitlines()[-1]) if code == 0 and out.strip().splitlines()[-1].isdigit() else 0
    print(f"  agent: {total or 'its'} tests" + ("" if tty else ", one line per module"), flush=True)
    t0 = time.time()
    proc = subprocess.Popen([sys.executable, "-u", "-m", "unittest", "discover", "-s", "tests", "-v"], cwd=REPO,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    n = failed = 0
    module, report = "", []
    result = re.compile(r"\(([\w.]+)\)")
    for raw in proc.stdout:
        report.append(raw)
        text = raw.rstrip("\n")
        name = result.search(text)
        if name and " ... " in text:
            mod = name.group(1).split(".")[1] if name.group(1).startswith("tests.") else name.group(1).split(".")[0]
            if mod != module:
                module = mod
                if not tty:
                    print(_c("2", f"    {mod}"), flush=True)
        bare = text.strip()  # a test that prints leaves its result on a line of its own
        if text.endswith(" ... ok") or bare == "ok" or " ... skipped" in text:
            n += 1
        elif text.endswith((" ... FAIL", " ... ERROR")) or bare in ("FAIL", "ERROR"):
            n += 1
            failed += 1
            done_line()
            bad(f"{text.split(' ... ')[0].split(' (')[0]} ({module})")
        line(f"  agent  {n}/{total or '?'}  {module}  {time.time() - t0:.0f}s" + (f"  {failed} failed" if failed else ""))
    proc.wait()
    done_line()
    if proc.returncode:
        passed_all = False
        text = "".join(report)
        detail = text[text.find("=" * 70):] if "=" * 70 in text else text[-3000:]
        print(_c("2", detail[:6000]))
        bad(f"agent: {failed} of {n} failed ({time.time() - t0:.0f}s)")
    else:
        ok(f"agent: {n} passed ({time.time() - t0:.0f}s)")

    # the TUI's, a file at a time
    b = bun()
    if not b:
        warn("the TUI's tests need bun", "https://bun.sh")
        return passed_all
    files = sorted((REPO / "tui/test").glob("*.test.ts"))
    print(f"  TUI: {len(files)} test files", flush=True)
    for f in files:
        t1 = time.time()
        line(f"  TUI  {f.name}  …")
        if not tty:
            print(_c("2", f"    {f.name}"), flush=True)
        proc = subprocess.Popen([b, "test", str(f.relative_to(REPO / "tui"))], cwd=REPO / "tui",
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out_lines = []
        for raw in proc.stdout:
            out_lines.append(raw)
            if raw.startswith("(fail)"):
                done_line()
                bad(raw.strip()[7:].rsplit(" [", 1)[0])
            line(f"  TUI  {f.name}  {time.time() - t1:.0f}s")
        proc.wait()
        done_line()
        out = "".join(out_lines)
        npass = re.search(r"(\d+) pass", out)
        nfail = re.search(r"(\d+) fail", out)
        if proc.returncode:
            passed_all = False
            print(_c("2", out[-3000:]))
            bad(f"TUI {f.name}: {nfail.group(1) if nfail else '?'} failed ({time.time() - t1:.0f}s)")
        else:
            ok(f"TUI {f.name}: {npass.group(1) if npass else '?'} passed ({time.time() - t1:.0f}s)")
    return passed_all


# ---------- daex doctor ----------
class Doctor:
    def __init__(self, fix: bool, live: bool):
        self.fix, self.live = fix, live
        self.bad = self.warned = 0

    def ok(self, text):
        ok(text)

    def warn(self, text, fix=""):
        self.warned += 1
        warn(text, fix)

    def bad_(self, text, fix=""):
        self.bad += 1
        bad(text, fix)

    def run(self) -> int:
        self.code()
        cfg = self.config()
        if cfg is not None:
            self.models(cfg)
            self.agents(cfg)
        self.portal()
        self.devices()
        self.leftovers()
        print()
        if self.bad:
            print(_c("31", f"{self.bad} problem(s)") + (f", {self.warned} warning(s)" if self.warned else ""))
            if not self.fix:
                print(_c("2", "daex doctor --fix fixes what is safe to fix"))
            return 1
        print(_c("32", "all good") + (f", {self.warned} warning(s)" if self.warned else ""))
        return 0

    # -- the code and what it needs --
    def code(self):
        head("code")
        v = sys.version_info
        (self.ok if v >= (3, 10) else self.bad_)(f"python {v.major}.{v.minor} ({sys.executable})")
        try:
            import websockets
            self.ok(f"websockets {getattr(websockets, '__version__', '')}".strip())
        except ImportError:
            self.bad_("python has no websockets: the Portal cannot run", f"{sys.executable} -m pip install --user websockets")
        commit = git("rev-parse", "--short", "HEAD")
        dirty = git("status", "--porcelain", "--untracked-files=no")
        self.ok(f"checkout {_tilde(REPO)} at {commit or '?'}" + (" with uncommitted changes" if dirty else ""))
        b = bun()
        if not b:
            self.warn("bun is not installed: the TUI cannot run", "https://bun.sh")
        elif not (REPO / "tui/node_modules").exists():
            if self.fix and _run([b, "install"], cwd=REPO / "tui")[0] == 0:
                self.ok("the TUI's packages installed")
            else:
                self.bad_("the TUI's packages are not installed", "daex update (or: cd tui && bun install)")
        else:
            self.ok(f"bun, and the TUI's packages ({_run([b, '--version'])[1].strip()})")
        on_path = shutil.which("daex")
        if not on_path:
            self.warn("daex is not on your PATH", f"{'python' if WIN else 'python3'} daexcli.py install")

    # -- who does the work --
    def agents(self, cfg: dict):
        import agents
        head("\nagents")
        specs = agents.load(cfg)
        for s in specs:
            if s.installed and s.outdated:
                self.warn(f"{s.title}'s adapter is {s.version()}, and DAEX was tried with {s.package.rpartition('@')[2]}", f"daex agent add {s.name}")
            elif s.installed:
                self.ok(f"{s.name}: {s.title}")
        wanted = str((cfg.get("workers") or {}).get("prefer") or "")
        usual = agents.find(wanted, specs)
        if usual is None or not usual.installed:
            instead = agents.preferred(specs, cfg)
            self.warn(f"{wanted or 'nobody'} should get the work, but " + (f"{usual.title} {usual.missing}" if usual else "there is no such agent"),
                      f"until then it goes to {instead.title}" if instead else "until then Icarus keeps the hands setup gave him")
        print(_c("2", "      whether one is signed in: daex agent check NAME"))

    # -- the config --
    def config(self) -> dict | None:
        head("\nconfig")
        path = daexconfig.config_file()
        if not path.exists():
            self.bad_(f"no config at {_tilde(path)}", "run daex (the TUI) to set up, or daex config provider add")
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.bad_(f"{_tilde(path)} cannot be read: {exc}", "daex config edit")
            return None
        if raw.get("version") != daexconfig.VERSION:
            if self.fix and migrate_config() == 0:
                pass
            else:
                self.bad_(f"the config is version {raw.get('version', 1)}", "daex config migrate (a backup is kept)")
        cfg, problems = daexconfig.read()
        for p in problems:
            self.bad_(p, "daex config edit")
        if not problems:
            self.ok(f"{_tilde(path)} is valid")
        self._private(daexconfig.config_dir(), 0o700)
        self._private(path, 0o600)
        if daexconfig.secrets_file().exists():
            self._private(daexconfig.secrets_file(), 0o600)
        written = [n for n, p in (cfg.get("providers") or {}).items() if p.get("key") and not daexconfig.is_reference(p["key"])]
        for name in written:
            if self.fix:
                daexconfig.set_secret(name, cfg["providers"][name]["key"])
                cfg["providers"][name]["key"] = f"secret:{name}"
                daexconfig.save(cfg)
                self.ok(f"{name}'s key moved to secrets.json")
            else:
                self.warn(f"{name}'s key is written in config.json", "daex doctor --fix moves it to secrets.json")
        unit = systemd()
        for name, p in (cfg.get("providers") or {}).items():
            ref = str(p.get("key") or "")
            if ref.startswith("env:") and unit["installed"]:
                env = _run(["systemctl", "--user", "show-environment"])[1]
                if f"{ref[4:]}=" not in env:
                    self.warn(f"{name}'s key is read from ${ref[4:]}, which the Portal's unit does not see",
                              f"daex config provider add {name} --ask-key (keeps it in secrets.json)")
        if cfg.get("root") and not Path(cfg["root"]).is_dir():
            self.warn(f"the setup's folder {cfg['root']} is gone", "pick another in the TUI's /settings")
        return cfg

    def _private(self, path: Path, mode: int):
        if WIN:
            return  # POSIX mode bits do not apply on Windows
        actual = path.stat().st_mode & 0o777
        if actual & ~mode:
            if self.fix:
                os.chmod(path, mode)
                self.ok(f"{_tilde(path)} made private ({oct(mode)[2:]})")
            else:
                self.bad_(f"{_tilde(path)} can be read by others ({oct(actual)[2:]})", f"chmod {oct(mode)[2:]} {path}")

    # -- the models --
    def models(self, cfg: dict):
        import providers as prov
        head("\nmodels")
        hands = cfg["agent"].get("hands") or []
        tested = set()
        for role in daexconfig.ROLES:
            spec = daexconfig.model_for(cfg, role)
            if spec is None:
                if role == "main":
                    self.bad_("no main model", "daex config provider add NAME --model MODEL")
                elif role == "embed":
                    self.ok("embed: none (recall searches by keyword)")
                continue
            if role in ("memory", "worker") and (cfg.get("models") or {}).get(role) is None:
                continue  # it is main's
            label = f"{role}: {spec.get('model') or '(the server’s)'} on {spec['name']}"
            key = (spec["name"], spec.get("model"), role == "embed")
            if key in tested:
                self.ok(f"{label} (as above)")
                continue
            tested.add(key)
            if spec.get("keyRef") and not spec.get("key"):
                self.bad_(f"{label}: its key ({spec['keyRef']}) is not there", f"daex config key set {spec['name']}")
                continue
            try:
                provider = prov.make(spec)
            except prov.ProviderError as exc:
                self.bad_(f"{label}: {exc}")
                continue
            if role == "embed":
                self._embed(label, spec, provider)
                continue
            try:
                listed = provider.models()
            except prov.ProviderError as exc:
                (self.bad_ if exc.kind == "auth" or provider.local else self.warn)(f"{label}: {exc}",
                    "is the server running?" if provider.local else "daex login chatgpt" if provider.kind == "chatgpt" else "check the key: daex config provider test")
                continue
            if provider.model and listed and provider.model not in listed and not provider.local:
                self.warn(f"{label}: {provider.model} is not among its models", f"daex config provider test {spec['name']}")
            n_ctx = provider.context_size()
            where = "on this machine/network" if provider.local else "hosted: conversations are sent there"
            if not provider.local and ({"write", "run"} & set(hands)):
                where += "; it may ask to change files and run commands (approvals still apply)"
            self.ok(f"{label} answers ({where})" + (f", context {n_ctx:,}" if n_ctx else ""))
            if provider.local or self.live:
                if _test_one(prov, spec["name"], spec, True):
                    self.bad += 1
            elif role == "main":
                print(_c("2", "      not asked a question: daex doctor --live does (it costs a few tokens)"))

    def _embed(self, label: str, spec: dict, provider):
        if not provider.local and not self.live:
            self.ok(f"{label} (hosted: daex doctor --live tries it)")
            return
        from memory_store import Embedder
        e = Embedder(spec.get("url"), spec.get("key"), spec.get("model"))
        if e.embed("a test", timeout=10) is not None:
            self.ok(f"{label} answers")
        else:
            self.warn(f"{label} does not answer: recall falls back to keywords", "start the embedding server, or daex config set models.embed null")

    # -- the Portal --
    def portal(self):
        head("\nPortal")
        port = portal_port()
        unit = systemd()
        h = health(port)
        if h is None:
            if self.fix and start_portal(port):
                self.ok(f"the Portal was not running; started on port {port}")
                h = health(port)
            else:
                self.bad_(f"the Portal is not running on port {port}", "daex restart (or it starts with the TUI)")
        if h is not None:
            code = h.get("code")
            if code is None:
                self.bad_("the Portal runs code from before daex update existed", "daex update")
            elif code != checkout_code():
                if self.fix and not h.get("busy") and restart_portal(port, 0) == 0:
                    pass
                else:
                    self.bad_(f"the Portal runs older code than the checkout (started {h.get('started', '?')})", "daex update")
            else:
                self.ok(f"the Portal runs this checkout's code (pid {h.get('pid')}, since {h.get('started')})")
            try:
                from portal.config import Settings
                if h.get("config") and h["config"] != Settings.load().signature:
                    self.warn("the Portal has not applied the latest config yet", "it does within seconds; else daex restart")
            except Exception:
                pass
            if h.get("busy") or h.get("approvals"):
                self.ok(f"busy: {h.get('busy', 0)} turn(s) answering, {h.get('approvals', 0)} approval(s) waiting")
        self.discord()
        if not unit["systemd"]:
            self.ok("no systemd here: the Portal runs as a process of its own")
        elif not unit["installed"]:
            if self.fix:
                install_unit()
            else:
                self.warn("the Portal is not a systemd unit: it stops when you log out, and is not restarted if it fails",
                          "daex update installs it (or daex doctor --fix)")
        elif h and unit["pid"] != h.get("pid"):
            self.warn(f"a Portal the unit did not start is serving (pid {h.get('pid')})", "daex restart hands it to the unit")
        else:
            self.ok(f"the systemd unit runs it ({UNIT_NAME})")
        from portal.config import token_file
        if token_file().exists():
            self._private(token_file(), 0o600)

    def discord(self):
        from portal import discord_setup
        if not daexconfig.load()["discord"]["token"]:
            return
        state = discord_setup.unit_state()
        if state == "active":
            self.ok(f"the Discord bot runs with it ({discord_setup.UNIT_NAME})")
        elif state == "none":
            self.ok("the Discord bot has no unit: the Portal runs it")
        else:
            self.warn(f"the Discord bot's service is {state}", f"journalctl --user -u {discord_setup.UNIT_NAME}; daex portal discord status")

    # -- devices --
    def devices(self):
        from portal.config import load_devices
        devices = load_devices()
        if not devices:
            return
        head("\ndevices")
        cfg = daexconfig.load()
        if cfg["portal"].get("localOnly"):
            self.warn(f"{len(devices)} device(s) may connect, but the Portal listens on this machine only",
                      "daex config set portal.localOnly false")
        if not shutil.which("tailscale"):
            self.bad_("devices are paired, but tailscale is not installed")
            return
        try:
            status = json.loads(_run(["tailscale", "status", "--json"])[1] or "{}")
        except ValueError:
            status = {}
        if status.get("BackendState") == "Running":
            peers = {p.get("HostName", "").lower(): p.get("Online") for p in (status.get("Peer") or {}).values()}
            for d in devices:
                state = "online" if peers.get(d.node.lower()) else "offline" if d.node.lower() in peers else "not in the tailnet"
                (self.ok if state != "not in the tailnet" else self.warn)(f"{d.name}: {state}, may {', '.join(d.may)}")
        else:
            self.warn(f"tailscale is {status.get('BackendState') or 'not running'}: paired devices cannot reach the Portal",
                      "sudo tailscale up")

    # -- what earlier versions left --
    def leftovers(self):
        from portal.config import state_dir
        stale = state_dir() / "agent_stdio.py"
        notes = []
        if stale.exists():
            if self.fix:
                stale.unlink()
                notes.append(("ok", f"removed {_tilde(stale)}, a copy of the agent from before the Portal"))
            else:
                notes.append(("warn", f"{_tilde(stale)} is a copy of the agent from before the Portal; nothing uses it"))
        before = state_dir() / "agent-memory.json.before-portal"
        if before.exists():
            notes.append(("ok", f"{_tilde(before)} keeps the conversation from before the Portal (kept on purpose)"))
        binary = tui_binary()
        if binary.exists():
            newest = max((p.stat().st_mtime for p in (REPO / "tui/src").rglob("*.ts")), default=0)
            if newest > binary.stat().st_mtime:
                notes.append(("warn", "the built TUI is older than its source (daex runs the source; daex update rebuilds it)"))
        if not notes:
            return
        head("\nleftovers")
        for kind, text in notes:
            (self.ok if kind == "ok" else lambda t: self.warn(t, "daex doctor --fix removes it" if "copy" in t else ""))(text)


def doctor_cmd(args) -> int:
    head(f"daex doctor  {_tilde(REPO)}\n")
    code = Doctor(args.fix, args.live).run()
    if getattr(args, "tests", False):
        head("\ntests  (about 2 minutes; Ctrl-C stops them)")
        if not run_tests():
            print(_c("31", "tests failed"))
            return 1
        print(_c("32", "tests passed"))
    return code


# ---------- daex login ----------
def _login_gemini(args, emit) -> int:
    """Configure Google's Gemini API (OpenAI-compatible endpoint) with an API key."""
    import providers as prov

    cfg, problems = daexconfig.read()
    cur = (cfg.get("providers") or {}).get("gemini") or {}
    url = str(cur.get("url") or PRESETS["gemini"]["url"]).rstrip("/")
    ref = cur.get("key") or ("secret:gemini" if daexconfig.resolve("secret:gemini") else ("env:GEMINI_API_KEY" if os.environ.get("GEMINI_API_KEY") else None))
    resolved = daexconfig.resolve(ref) if ref else None
    if args.status:
        signed_in = bool(resolved)
        models: list[str] = []
        problem = ""
        if signed_in and args.json:
            try:
                models = prov.OpenAIProvider(url=url, key=resolved, name="gemini").models()
            except prov.ProviderError as exc:
                problem = str(exc)
        if emit:
            emit(signedIn=signed_in, keyRef=ref, models=models, **({"problem": problem} if problem else {}))
        else:
            (ok if signed_in else warn)(f"Gemini: configured ({ref})" if signed_in else "Gemini: no API key configured",
                                        "" if signed_in else "daex login gemini")
        return 0 if signed_in else 1

    if args.key_env:
        key_ref = f"env:{args.key_env}"
        key_val = os.environ.get(args.key_env)
        if not key_val:
            msg = f"${args.key_env} is not set"
            if emit:
                emit(ok=False, problem=msg)
                return 1
            return die(msg)
    else:
        key_val = args.key if args.key and args.key != "-" else _read_key("gemini")
        if not key_val:
            msg = "no Gemini API key given"
            if emit:
                emit(ok=False, problem=msg)
                return 1
            return die(msg)
        daexconfig.set_secret("gemini", key_val)
        key_ref = "secret:gemini"

    if not problems:
        entry = {**PRESETS["gemini"], **cur, "key": key_ref}
        cfg.setdefault("providers", {})["gemini"] = entry
        daexconfig.save(cfg)
    models = []
    try:
        models = prov.OpenAIProvider(url=url, key=key_val, name="gemini").models()
    except prov.ProviderError as exc:
        if exc.kind == "auth":
            if emit:
                emit(ok=False, problem=str(exc))
                return 1
            return die(str(exc))
        if not emit:
            warn(f"saved Gemini's key, but its models could not be listed: {exc}")
    if emit:
        emit(ok=True, keyRef=key_ref, models=models)
        return 0
    ok(f"Gemini API key saved ({key_ref})")
    if models:
        shown_models = [m for m in models if "gemini" in m.lower()] or models
        print(f"  models: {', '.join(shown_models[:8])}{' …' if len(shown_models) > 8 else ''}")
        print(_c("2", f"  use one: daex config use gemini {shown_models[0]}   (or pick it in the TUI's settings)"))
    return 0


def login_cmd(args) -> int:
    """Sign in with ChatGPT (browser OAuth) or configure Gemini (API key). The provider is added
    to the config if it is not there (not made the main model: `daex config use ...` does that)."""
    emit = (lambda **kw: print(json.dumps(kw), flush=True)) if args.json else None
    if args.provider == "gemini":
        return _login_gemini(args, emit)

    import chatgpt_auth
    import providers as prov

    if args.status:
        s = chatgpt_auth.status()
        models: list[str] = []
        if s["signedIn"] and args.json:
            try:
                models = prov.ChatGPTProvider(url="").models()
            except prov.ProviderError as exc:
                s["problem"] = str(exc)
        if emit:
            emit(**s, models=models)
        else:
            (ok if s["signedIn"] else warn)(f"ChatGPT: signed in as {s['email']}" if s["signedIn"] else "ChatGPT: not signed in",
                                            "" if s["signedIn"] else "daex login chatgpt")
        return 0 if s["signedIn"] else 1

    def show(url: str) -> None:
        if emit:
            emit(url=url)
        else:
            print(f"Sign in with ChatGPT{'' if args.no_browser else ' (a browser opens)'}:\n  {url}\n")
            if os.environ.get("SSH_CONNECTION"):
                print(_c("2", f"  Over SSH, the browser's machine must reach this one's port {args.port or chatgpt_auth.PORT}:\n"
                              f"  ssh -L {args.port or chatgpt_auth.PORT}:127.0.0.1:{args.port or chatgpt_auth.PORT} THIS-HOST, then open it there."))
            print("Waiting for the sign-in…", flush=True)

    try:
        s = chatgpt_auth.login(open_browser=not args.no_browser and not os.environ.get("SSH_CONNECTION"),
                               port=args.port or chatgpt_auth.PORT, on_url=show)
    except chatgpt_auth.AuthError as exc:
        if emit:
            emit(ok=False, problem=str(exc))
            return 1
        return die(str(exc))
    except Exception as exc:
        if emit:
            emit(ok=False, problem=str(exc))
            return 1
        raise
    cfg, problems = daexconfig.read()
    if not problems and "chatgpt" not in (cfg.get("providers") or {}):
        cfg.setdefault("providers", {})["chatgpt"] = {"kind": "chatgpt"}
        daexconfig.save(cfg)
    models = []
    try:
        models = prov.ChatGPTProvider(url="").models()
    except prov.ProviderError as exc:
        if not emit:
            warn(f"signed in, but its models could not be listed: {exc}")
    if emit:
        emit(ok=True, email=s.get("email"), models=models)
        return 0
    ok(f"signed in to ChatGPT as {s.get('email') or 'you'}; usage counts against that plan")
    if models:
        print(f"  models: {', '.join(models[:8])}{' …' if len(models) > 8 else ''}")
        print(_c("2", f"  use one: daex config use chatgpt {models[0]}   (or pick it in the TUI's settings)"))
    return 0


# ---------- daex agent ----------
def agent_cmd(args) -> int:
    """Other programs to hand work to (agents.py). Signing in to one is the user's to do, with
    the agent's own command: DAEX neither offers nor sees it."""
    import agents

    cfg = daexconfig.load()
    specs = agents.load(cfg)
    prefer = agents.preferred(specs, cfg)
    if args.agent_cmd == "list":
        if args.json:
            print(json.dumps({"ok": True, "agents": [
                {"name": s.name, "title": s.title, "ready": s.installed, "missing": s.missing, "builtin": s.builtin,
                 "add": bool(s.package), "size": s.size, "prefer": s is prefer} for s in specs]}))
            return 0
        for s in specs:
            text = f"{s.name:<12} {s.title}" + (f", adapter {s.version()}" if s.version() else "") + ("   (gets work you name nobody for)" if s is prefer else "")
            if s.installed:
                warn(text, f"a newer adapter was tried with DAEX: daex agent add {s.name}") if s.outdated else ok(text)
            else:
                print(_c("2", f"· {s.name:<12} {s.title} {s.missing}"))
        print(_c("2", "daex agent check NAME starts one and sees that it is signed in; daex config set workers.prefer NAME makes it the usual one"))
        return 0

    def answer(good: bool, text: str) -> int:
        if args.json:
            print(json.dumps({"ok": good, "text": text}))
        else:
            (ok if good else bad)(text)
        return 0 if good else 1
    spec = agents.find(args.name, specs)
    if spec is None:
        return answer(False, f"there is no agent called {args.name}: {', '.join(s.name for s in specs)}")
    if args.agent_cmd == "remove":
        return answer(*((True, f"{spec.title}'s adapter is gone; {spec.title} itself and its sign-in are as they were") if agents.remove(spec)
                        else (False, f"DAEX did not install {spec.title}")))
    if args.agent_cmd == "add":
        if not args.json:
            print(f"  … installing {spec.package} (about {spec.size})" if spec.package else "", flush=True)
        try:
            done = agents.add(spec)
        except agents.InstallError as exc:
            return answer(False, str(exc))
        if not args.json:
            ok(done)
    if spec.missing:
        return answer(False, f"{spec.title} {spec.missing}")
    if spec.builtin:
        return answer(True, f"{spec.title}: your own model, {daexconfig.model_for(cfg, 'worker').get('model') or 'whatever the server has'}")
    import asyncio

    import acp_worker
    good, text = asyncio.run(acp_worker.check(spec))
    return answer(good, f"{spec.title}: {text}")


# ---------- daex install, daex (the TUI), daex ask, daex portal ----------
def _on_path(bindir: Path) -> bool:
    want = os.path.normcase(os.path.normpath(str(bindir)))
    return any(os.path.normcase(os.path.normpath(p)) == want for p in os.environ.get("PATH", "").split(os.pathsep) if p)


def _exec(cmd: list[str], cwd: Path | None = None) -> int:
    if WIN:
        return subprocess.call(cmd, cwd=cwd)
    if cwd:
        os.chdir(cwd)
    os.execv(cmd[0], cmd)


def install_cmd() -> int:
    bindir = Path.home() / ".local/bin"
    bindir.mkdir(parents=True, exist_ok=True)
    if WIN:
        target = bindir / "daex.cmd"
        cli = REPO / "daexcli.py"
        wrapper = f'@echo off\n"{sys.executable}" "{cli}" %*\n'
        if target.exists():
            existing = target.read_text(errors="replace")
            if existing == wrapper:
                ok(f"{_tilde(target)} is already this checkout's daex")
            elif str(cli).lower() in existing.lower():
                target.write_text(wrapper)
                ok(f"{_tilde(target)} updated for this checkout")
            else:
                return die(f"{target} is something else: move it away first")
        else:
            target.write_text(wrapper)
            ok(f"{_tilde(target)} → {_tilde(cli)}")
        if not _on_path(bindir):
            warn(f"{_tilde(bindir)} is not on your PATH",
                 f'add it to your user PATH (PowerShell: [Environment]::SetEnvironmentVariable("Path", "$env:Path;{bindir}", "User"))')
    else:
        target = bindir / "daex"
        launcher = REPO / "bin/daex"
        if target.is_symlink() or target.exists():
            if target.resolve() == launcher.resolve():
                ok(f"{_tilde(target)} is already this checkout's daex")
            else:
                return die(f"{target} is something else: move it away first")
        else:
            target.symlink_to(launcher)
            ok(f"{_tilde(target)} → {_tilde(launcher)}")
        if not _on_path(bindir):
            warn(f"{_tilde(bindir)} is not on your PATH", f"add it in your shell's config (fish: fish_add_path {bindir})")
    print(_c("2", "next: daex update (installs the Portal as a service and checks everything), then daex doctor"))
    return 0


def tui_cmd(argv: list[str]) -> int:
    b = bun()
    tui = REPO / "tui"
    if b:
        if not (tui / "node_modules").exists():
            print("installing the TUI's packages first…")
            if subprocess.call([b, "install"], cwd=tui):
                return die("bun install failed")
        return _exec([b, str(tui / "src/main.ts"), *argv])
    binary = tui_binary()
    if binary.exists():
        return _exec([str(binary), *argv])
    return die(f"the TUI needs bun (https://bun.sh), or a built {_tilde(binary)}")


COMMANDS = {"agent", "login", "logout", "config", "update", "doctor", "install", "restart", "status", "ask", "portal", "tui", "help"}


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    first = argv[0] if argv else ""
    if first in ("-h", "--help", "help"):
        parser().print_help()
        return 0
    if first not in COMMANDS:  # daex, daex FOLDER, daex --setup: the TUI
        if first and not first.startswith("-") and not Path(first).expanduser().is_dir():
            near = [c for c in sorted(COMMANDS) if c[:2] == first[:2]]
            return die(f"{first} is neither a command nor a folder"
                       + (f" (did you mean {' or '.join(near)}?)" if near else "; daex help lists the commands"))
        return tui_cmd(argv)
    if first == "tui":
        return tui_cmd(argv[1:])
    if first == "ask":
        return _exec([sys.executable, str(REPO / "daex.py"), *argv[1:]])
    if first == "portal":
        return _exec([sys.executable, "-m", "portal", *argv[1:]], cwd=REPO)
    args = parser().parse_args(argv)
    if args.cmd == "config":
        return config_cmd(args)
    if args.cmd == "update":
        return update_cmd(args)
    if args.cmd == "doctor":
        return doctor_cmd(args)
    if args.cmd == "install":
        return install_cmd()
    if args.cmd == "agent":
        return agent_cmd(args)
    if args.cmd == "login":
        return login_cmd(args)
    if args.cmd == "logout":
        if args.provider == "gemini":
            daexconfig.set_secret("gemini", None)
            ok("removed Gemini's API key from secrets.json")
            return 0
        import chatgpt_auth
        revoked = chatgpt_auth.logout()
        ok("signed out of ChatGPT" + (", and the sign-in revoked at OpenAI" if revoked else " here (OpenAI could not be told)"))
        return 0
    if args.cmd == "restart":
        return restart_portal(portal_port())
    if args.cmd == "status":
        h = health()
        if h is None:
            return die(f"the Portal is not running on port {portal_port()}")
        same = h.get("code") == checkout_code()
        print(f"the Portal runs on port {portal_port()}, pid {h.get('pid')}, since {h.get('started')}")
        print(f"  code: {(h.get('commit') or '?')[:7]}{' with changes' if h.get('dirty') else ''}, "
              + ("this checkout's" if same else _c("33", "older than the checkout: daex update")))
        print(f"  busy: {h.get('busy', 0)} turn(s), {h.get('approvals', 0)} approval(s) waiting")
        sys.stdout.flush()
        return subprocess.call([sys.executable, "-m", "portal", "status", "--port", str(portal_port())], cwd=REPO)
    return die(f"unknown command {first}")


if __name__ == "__main__":
    sys.exit(main())
