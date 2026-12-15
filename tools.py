"""The two starter tools: read a file, and run a command after approval."""

import subprocess
from collections.abc import Callable
from pathlib import Path

from harness import Tool


def ask_user(command: str) -> bool:
    return input(f"run `{command}`? [y/N] ").strip().lower() == "y"


def read_file_tool(root: Path) -> Tool:
    root = root.resolve()

    def read_file(path: str, offset: int = 0) -> str:
        target = (root / path).resolve()
        # Reads run without approval, so they stay inside the project folder.
        if not target.is_relative_to(root):
            return f"Error: {path} is outside {root}"
        return target.read_text(errors="replace")[max(0, offset) :]

    return Tool(
        "read_file",
        "Read a text file. Paths are relative to the project folder.",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "description": "Characters to skip"},
            },
            "required": ["path"],
        },
        read_file,
    )


def run_command_tool(root: Path, approve: Callable[[str], bool] = ask_user) -> Tool:
    def run_command(command: str) -> str:
        if not approve(command):
            return "Error: the user did not approve this command"
        done = subprocess.run(
            command, shell=True, cwd=root, capture_output=True, text=True, timeout=30
        )
        return f"exit {done.returncode}\n{done.stdout}{done.stderr}"

    return Tool(
        "run_command",
        "Run a shell command in the project folder. The user must approve it.",
        {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
        run_command,
    )
