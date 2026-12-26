"""Absolute mailctl launcher used in every MCP client config."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from typing import Any

from . import SERVER_NAME

LAUNCHER_ENV = "MAILCTL_MCP_LAUNCHER"
_SHELL_SAFE = re.compile(r"^[A-Za-z0-9_./:@%+=,-]+$")


def launcher_path() -> Path:
    override = os.environ.get(LAUNCHER_ENV, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    from ..paths import cli_path

    installed = cli_path()
    if installed.is_file() and os.access(installed, os.X_OK):
        return installed
    if sys.argv and sys.argv[0]:
        candidate = Path(sys.argv[0]).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = candidate
        if resolved.name in {"mailctl", "mctl", "mail"} and resolved.is_file():
            return resolved
    found = shutil.which("mailctl")
    if found:
        return Path(found)
    return installed


def same_command(command: str, launcher: Path) -> bool:
    """Whether an app's entry runs this install: by its path, or by the old one.

    Before 1.2.0 the command was ~/bin/mailctl, which is a link to it now."""
    if command == str(launcher):
        return True
    try:
        return Path(command).expanduser().samefile(launcher)
    except OSError:
        return False


def serve_argv(launcher: Path | None = None) -> list[str]:
    path = launcher or launcher_path()
    return [str(path), "mcp", "serve"]


def quote(value: str) -> str:
    if _SHELL_SAFE.match(value):
        return value
    return "'" + value.replace("'", "'\"'\"'") + "'"


def claude_add_argv(launcher: Path) -> list[str]:
    return [
        "claude",
        "mcp",
        "add",
        "--scope",
        "user",
        "--transport",
        "stdio",
        SERVER_NAME,
        "--",
        str(launcher),
        "mcp",
        "serve",
    ]


def claude_remove_argv() -> list[str]:
    """The same scope `claude_add_argv` adds to. Without one, Claude Code can
    remove an entry from a project's `.mcp.json` in the current folder."""
    return ["claude", "mcp", "remove", "--scope", "user", SERVER_NAME]


def codex_add_argv(launcher: Path) -> list[str]:
    return ["codex", "mcp", "add", SERVER_NAME, "--", str(launcher), "mcp", "serve"]


def claude_desktop_entry(launcher: Path) -> dict[str, Any]:
    return {"command": str(launcher), "args": ["mcp", "serve"]}
