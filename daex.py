"""Talk to the agent from the terminal, with read-only access to one project folder.

    python daex.py                      # chat about the current folder
    python daex.py --root ../Icarus     # chat about another folder
    python daex.py "where is the config loaded?"   # one question, then exit

In a chat, /new starts a fresh conversation and /exit (or Ctrl-D) quits. Ctrl-C stops
the current answer and forgets that question.
"""

import argparse
import json
import sys
from pathlib import Path

import daexconfig
import providers
from harness import Agent, Memory, Result, ToolCall
from tools import read_only_tools

SYSTEM_PROMPT = (
    "You are an agent helping with the project in the folder {root}. {can} "
    "Look things up instead of assuming. Old tool results get removed to save space, so "
    "as soon as you read a fact you will need later, record it with save_note. Never "
    "state a value you cannot see in a result, a note or one of your own earlier answers: "
    "read it again. Your earlier answers stay reliable after the tool calls behind them "
    "are removed. When you have the answer, reply with it and no tool call."
)

READ_ONLY = ("You can read it but not change it: list folders, find files, search their "
             "contents, read files.")


HOME_PROMPT = (
    "You are Icarus, the user's assistant on their own computer. No project is open, so there "
    "are no files to look at: talk about whatever they bring up. {projects}{tools}Never state a value "
    "you cannot see in a result, a note or one of your own earlier answers. Save facts worth "
    "keeping with save_note."
)


def system_prompt(root, hands=("read",), projects: list[str] | None = None) -> str:
    """The prompt for an agent with these hands (tools.HANDS): what it can do is said plainly,
    so a model given write or run tools does not believe it is read-only, and the reverse.

    With `projects` (their names) the agent can open another one, or none: `root` None is a
    conversation with no project open. Without, the prompt is the single-folder one it was."""
    if root is None:
        listed = (f"Their projects are {', '.join(projects)}: when they ask about one, open it "
                  "with open_project first, then look things up instead of assuming. "
                  if projects else "")
        does = ["read its files"] + (["change them"] if "write" in hands else []) + (
            ["run commands there"] if "run" in hands else [])
        does = does[0] if len(does) == 1 else ", ".join(does[:-1]) + " and " + does[-1]
        # Without this a model asked to write a file here says, and notes, that it never can.
        tools = (f"Opening a project gives you the tools to {does}; until then they are only "
                 "not here yet, so open the project instead of saying you cannot. " if projects else "")
        return HOME_PROMPT.format(projects=listed, tools=tools)
    switch = (" If the talk moves to another of the user's projects, open it with open_project; "
              "if it moves away from projects altogether, answer anyway." if projects else "")
    return _project_prompt(root, hands) + switch


def _project_prompt(root, hands) -> str:
    if not {"write", "run"} & set(hands):
        return SYSTEM_PROMPT.format(root=root, can=READ_ONLY)
    can = ["You can list folders, find files, search their contents and read files"]
    if "write" in hands:
        can.append("change files with write_file and edit_file (edit_file for part of a file)")
    if "run" in hands:
        can.append("run shell commands in the folder with run_command")
    listed = can[0] + "".join(f", {c}" for c in can[1:-1]) + f", and {can[-1]}"
    return SYSTEM_PROMPT.format(root=root, can=listed + ". " + (
        "Call these tools directly instead of asking in words first: the user's approval is "
        "asked for you when it is needed. If they say no, do not try another way to do the same "
        "thing; say what you wanted to do and why. The tools you have are the ones given to you "
        "now, even if a note or an earlier answer says one is missing."))


DIM, RESET = ("\033[2m", "\033[0m") if sys.stdout.isatty() else ("", "")


def show_tool(call: ToolCall, output: str) -> None:
    try:
        args = ", ".join(f"{k}={v!r}" for k, v in json.loads(call.arguments or "{}").items())
    except json.JSONDecodeError:
        args = call.arguments
    first = output.splitlines()[0][:80] if output else ""
    print(f"{DIM}  · {call.name}({args}) → {first}{RESET}", flush=True)


def make_agent(root: Path, args: argparse.Namespace) -> Agent:
    model = args.model_provider
    temperature = None if model.kind in ("anthropic", "chatgpt") else args.temperature

    def send(messages, tools):
        return model.chat(messages, tools, temperature=temperature, max_tokens=model.max_output or 4096)

    return Agent(
        send,
        tools=read_only_tools(root),
        max_turns=args.max_turns,
        system=system_prompt(root),
        memory=Memory(max_tokens=args.budget),
        on_tool=show_tool,
    )


def ask(agent: Agent, question: str) -> Result | None:
    """Run one question. On Ctrl-C or a server error the conversation is left as it was."""
    saved = list(agent.memory.messages)
    try:
        result = agent.run(question)
    except KeyboardInterrupt:
        agent.memory.messages = saved
        print("\n[stopped; that question was forgotten]")
        return None
    except ConnectionError as exc:
        agent.memory.messages = saved
        print(f"[error] {exc}")
        return None
    print(result.reply or "(no answer)")
    if not result.done:
        explain = {
            "max_turns": f"it used all {agent.max_turns} turns; ask it to continue",
            "length": "the reply was cut off at the token limit",
            "over_budget": "the conversation is over its budget; /new starts a fresh one",
            "empty": "the model replied with nothing",
        }
        print(f"[unfinished: {explain.get(result.reason, result.reason)}]")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("question", nargs="*", help="ask this once and exit")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="project folder (default: here)")
    parser.add_argument("--endpoint", help="an OpenAI-compatible base URL (default: the config's main model)")
    parser.add_argument("--budget", type=int, default=16_000, help="context budget in tokens")
    parser.add_argument("--max-turns", type=int, default=15, help="model calls per question")
    parser.add_argument("--temperature", type=float, help="default: the config's")
    args = parser.parse_args()
    cfg = daexconfig.load()
    if args.temperature is None:
        args.temperature = float(cfg["agent"].get("temperature", 0.7))
    try:
        args.model_provider = (providers.from_endpoint(args.endpoint.rstrip("/")) if args.endpoint
                               else providers.make(daexconfig.model_for(cfg, "main")))
    except providers.ProviderError as exc:
        parser.error(str(exc))

    root = args.root.resolve()
    if not root.is_dir():
        parser.error(f"{root} is not a folder")
    agent = make_agent(root, args)

    if args.question:
        result = ask(agent, " ".join(args.question))
        return 0 if result and result.done else 1

    print(f"{DIM}reading {root} · /new for a fresh conversation · /exit to quit{RESET}")
    while True:
        try:
            question = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if question in ("/exit", "/quit"):
            return 0
        if question == "/new":
            agent = make_agent(root, args)
            print("[new conversation]")
            continue
        if question:
            ask(agent, question)


if __name__ == "__main__":
    sys.exit(main())
