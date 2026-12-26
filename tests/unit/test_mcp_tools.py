"""End-to-end check that the MCP tools actually return mail.

MailCTL ships an MCP server (`mailctl mcp serve`): a small program that speaks
JSON-RPC over stdin and stdout, and that an AI app such as Claude Desktop
starts and talks to. Each of its tools runs one `mailctl` command and hands
back the command's JSON.

Nothing tested the tools by calling them, so when the server began sending an
argv shape the commands could not parse, every tool that reads mail returned
argparse usage text with exit code 2 and the suite stayed green. These tests
call the tools the way the app does and assert they return mail.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from mailctl.mcp.jsonrpc import INVALID_PARAMS

# Tools that read the store. `doctor` and `capabilities` run client side and
# probe the Capability Host, so they are not part of this check.
DATA_TOOLS = {
    "mailctl_accounts": {},
    "mailctl_mailboxes": {},
    "mailctl_inbox": {"limit": 3},
    "mailctl_categories": {},
    "mailctl_search": {"query": "a", "limit": 3},
    "mailctl_recent": {"limit": 3},
    "mailctl_unread": {"limit": 3},
    "mailctl_flagged": {"limit": 3},
    "mailctl_urgent": {"limit": 3},
    "mailctl_follow_up": {"limit": 3},
    "mailctl_remind_me": {"limit": 3},
    "mailctl_drafts": {"limit": 3},
    "mailctl_stats": {},
    "mailctl_thread": {"id": "1"},
    "mailctl_show": {"id": "1"},
    "mailctl_info": {"id": "1"},
    "mailctl_body": {"id": "1"},
    "mailctl_attachments": {"id": "1"},
    "mailctl_unsubscribe_info": {"id": "1"},
    "mailctl_summaries": {"id": "1"},
}


class McpSession:
    """One live `mailctl mcp serve` process, driven over stdio."""

    def __init__(self, env: dict[str, str]):
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "mailctl", "mcp", "serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=env, bufsize=1,
        )
        self._id = 0
        self.request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "mailctl-tests", "version": "1"},
        })
        self.notify("notifications/initialized", {})

    def _write(self, message: dict) -> None:
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def notify(self, method: str, params: dict) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict) -> dict:
        self._id += 1
        self._write({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
        line = self.proc.stdout.readline()
        assert line, "the MCP server closed stdout"
        return json.loads(line)

    def call_tool(self, name: str, arguments: dict) -> dict:
        """Return the tool's result envelope: exitCode, stdout, stderr."""
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        content = (response.get("result") or {}).get("content") or []
        assert content, f"{name} returned no content: {response}"
        return json.loads(content[0]["text"])

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


@pytest.fixture
def mcp(mail_env):
    env = dict(os.environ)
    # The tool surface is what is under test, not the Capability Host transport,
    # so run the engine in the server's own process.
    env["MAILCTL_CAPABILITY_HOST"] = "direct"
    session = McpSession(env)
    yield session
    session.close()


def test_tool_list_is_complete(mcp):
    tools = mcp.request("tools/list", {})["result"]["tools"]
    names = {tool["name"] for tool in tools}
    missing = set(DATA_TOOLS) - names
    assert not missing, f"tools missing from the catalog: {sorted(missing)}"
    assert "mailctl_run" in names
    # Keep the argument map above honest: every argument this file sends must
    # be one the tool actually accepts, or a rename would silently skip tools.
    schemas = {tool["name"]: tool.get("inputSchema") or {} for tool in tools}
    for name, arguments in DATA_TOOLS.items():
        allowed = set((schemas[name].get("properties") or {}))
        unknown = set(arguments) - allowed
        assert not unknown, f"{name} does not accept {sorted(unknown)}; it accepts {sorted(allowed)}"


def test_every_data_tool_returns_data(mcp):
    """The regression test for the dead tools: exit 0 and parseable JSON."""
    broken = {}
    for name, arguments in DATA_TOOLS.items():
        result = mcp.call_tool(name, arguments)
        exit_code = result.get("exitCode", result.get("exit_code"))
        stderr = result.get("stderr") or ""
        assert not stderr.lstrip().startswith("usage:"), name
        assert "Traceback (most recent call last)" not in stderr, name
        if exit_code != 0:
            broken[name] = f"exit {exit_code}: {stderr.strip()[:120]}"
            continue
        # A successful tool hands back the command's parsed JSON under "result".
        payload = result.get("result")
        if payload is None:
            stdout = result.get("stdout") or ""
            if not stdout.strip():
                broken[name] = "exit 0 but no payload"
                continue
            try:
                payload = json.loads(stdout)
            except json.JSONDecodeError:
                broken[name] = f"stdout is not JSON: {stdout[:80]!r}"
                continue
        if not isinstance(payload, dict):
            broken[name] = f"payload is {type(payload).__name__}, not an object"
        elif payload.get("status") not in {"ok", "partial"}:
            broken[name] = f"status {payload.get('status')!r}"
    assert broken == {}, "MCP tools that do not return data: " + json.dumps(broken, indent=2)


def test_run_tool_refuses_a_reserved_write(mcp):
    """A reserved write is refused before it reaches the engine."""
    response = mcp.request("tools/call", {"name": "mailctl_run", "arguments": {"args": ["trash", "1"]}})
    assert response.get("error"), f"mailctl_run allowed a reserved write: {response}"


def test_run_tool_refuses_index_build(mcp):
    """`mailctl_run` must not be a way to start a long write job."""
    response = mcp.request("tools/call", {"name": "mailctl_run", "arguments": {"args": ["index", "build"]}})
    assert response.get("error") == {
        "code": INVALID_PARAMS,
        "message": "mailctl_run refuses `mailctl index build|update|drop`",
    }, f"mailctl_run did not refuse `index build`: {response}"


def test_search_accepts_a_leading_negation(mcp):
    result = mcp.call_tool("mailctl_search", {"query": "-subject:Widget", "limit": 2})
    assert result["succeeded"]
    assert result["result"]["messages"]
    assert all("widget" not in m["subject"].lower() for m in result["result"]["messages"])


def test_stdio_answers_malformed_messages_and_keeps_reading():
    """A 4,400-digit number used to stop the server; `{}`, `"id": null` and an array id got no answer or a wrong one."""
    import io

    from mailctl.mcp.server import Dispatcher
    from mailctl.mcp.transport_stdio import serve_stdio

    lines = [
        '{"jsonrpc":"2.0","id":1,"method":"ping","params":{"n":' + "9" * 4400 + "}}",
        "{}",
        '{"jsonrpc":"2.0","id":null,"method":"ping"}',
        '{"jsonrpc":"2.0","id":[1],"method":"ping"}',
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        '{"jsonrpc":"2.0","id":2,"method":"ping"}',
    ]
    out = io.StringIO()
    dispatcher = Dispatcher()
    try:
        assert serve_stdio(dispatcher, stdin=io.StringIO("\n".join(lines) + "\n"), stdout=out) == 0
    finally:
        dispatcher.executor.close()
    # Requests run on several threads, so replies can come in any order: errors first, then the ping.
    replies = sorted(map(json.loads, out.getvalue().splitlines()), key=lambda r: r.get("error", {}).get("code", 0))
    assert [reply.get("error", {}).get("code") for reply in replies] == [-32700, -32600, -32600, -32600, None]
    assert [reply["id"] for reply in replies] == [None, None, None, None, 2]
    assert replies[-1]["result"] == {}


def test_debug_lines_never_land_in_a_tool_calls_stderr(monkeypatch):
    """A tool call swaps sys.stderr for its own buffer, and a request on another thread logged into it.

    That buffer must hold one JSON error. With MAILCTL_MCP_DEBUG on it held a
    `[mailctl mcp] request 2 ping` line as well, and no longer parsed.
    """
    import contextlib
    import io

    from mailctl.mcp import server

    process = io.StringIO()
    monkeypatch.setattr(server, "_DEBUG", True)
    monkeypatch.setattr(sys, "__stderr__", process)
    tool_stderr = io.StringIO()
    with contextlib.redirect_stderr(tool_stderr):
        server.debug("request 2 ping")
    assert tool_stderr.getvalue() == ""
    assert process.getvalue() == "[mailctl mcp] request 2 ping\n"


def test_isolate_starts_this_copy_of_mailctl_the_way_the_launcher_does(monkeypatch, tmp_path):
    """`-m mailctl` failed under the installed launcher, whose -I -S Python cannot find the package."""
    from pathlib import Path

    import mailctl
    from mailctl.mcp import executor as executor_mod

    seen: list[list[str]] = []
    real_run = subprocess.run

    def run(argv, **kwargs):
        seen.append(list(argv))
        return real_run(argv, cwd=tmp_path, **kwargs)

    monkeypatch.setattr(executor_mod.subprocess, "run", run)
    code, out, _err = executor_mod.Executor(isolate=True)._invoke(["version"])
    assert code == 0 and json.loads(out)["name"] == "mailctl"
    argv = seen[0]
    assert "-m" not in argv and "-c" in argv
    assert argv[argv.index("-c") + 2] == str(Path(mailctl.__file__).resolve().parent.parent)


def test_a_server_loads_every_module_before_it_serves(tmp_path):
    """An upgrade replaces the files under a running server. A module it first
    imported afterwards would be the new version's, inside the old process."""
    import subprocess
    import sys

    script = (
        "import argparse, sys\n"
        "from mailctl.mcp.cli import run_serve\n"
        "run_serve(argparse.Namespace(http=False, isolate=False))\n"
        "late = ['mailctl.writes', 'mailctl.drafts', 'mailctl.broker', 'mailctl.doctor',\n"
        "        'mailctl.engine.commands_reads', 'mailctl.templates']\n"
        # The server keeps stdout for JSON-RPC, so the answer goes to a file.
        "open(sys.argv[1], 'w').write(repr([name for name in late if name not in sys.modules]))\n"
    )
    answer = tmp_path / "late.txt"
    done = subprocess.run(
        [sys.executable, "-c", script, str(answer)],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert answer.read_text() == "[]"
