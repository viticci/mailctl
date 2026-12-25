"""Guided onboard: AI apps plus the optional Tailscale step."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mailctl import onboard
from mailctl.cli import build_parser, main


def _ready_host() -> dict:
    return {
        "available": True,
        "running": True,
        "installed": True,
        "permissions": {"fullDiskAccess": "authorized"},
        "error": None,
    }


def _run(
    monkeypatch,
    tmp_path: Path,
    *,
    answers: list[str],
    tailscale_view: dict,
    detected: list[str],
    installed: list[str] | None = None,
    extra_args: list[str] | None = None,
    interactive: bool = True,
):
    monkeypatch.setattr(onboard, "_setup_automation", lambda: {"automation": "authorized"})
    installs: list[str] = []
    parser = build_parser()
    args = parser.parse_args(["onboard", *(extra_args or [])])
    host = tmp_path / "MailCTLCapabilityHost"
    host.write_text("ok", encoding="utf-8")

    def fake_install(client, **kwargs):
        installs.append(client)
        if client == "tailscale":
            return {
                "client": "tailscale",
                "ok": True,
                "url": "https://mac.example.ts.net/mailctl",
                "snippetText": "claude mcp add ... TOKEN\n",
            }
        return {"client": client, "ok": True, "note": f"{client} note"}

    answer_iter = iter(answers)

    def prompt(message, *, default_yes):
        try:
            answer = next(answer_iter)
        except StopIteration:
            return False
        if answer == "":
            return default_yes
        return answer in {"y", "yes"}

    import mailctl.mcp.installers as installers
    import mailctl.mcp.tailscale as tailscale_mod

    monkeypatch.setattr(onboard, "host_executable_path", lambda: host)
    monkeypatch.setattr(onboard, "host_status", _ready_host)
    monkeypatch.setattr(onboard, "run_hosted", lambda *a, **k: {"count": 3, "messages": []})
    monkeypatch.setattr(
        onboard,
        "doctor_build",
        lambda for_agent=True: {"ok": True, "capabilityHost": {"running": True}},
    )
    monkeypatch.setattr(onboard, "run_doctor", lambda **kwargs: 0)
    monkeypatch.setattr(onboard, "_interactive", lambda: interactive)
    monkeypatch.setattr(onboard, "_prompt", prompt)
    monkeypatch.setattr(installers, "detected_ids", lambda: detected)
    monkeypatch.setattr(installers, "client_configured", lambda client: client in (installed or []))
    monkeypatch.setattr(installers, "install_client", fake_install)
    monkeypatch.setattr(tailscale_mod, "overview", lambda: dict(tailscale_view))

    from mailctl.onboard import run_onboard

    code = run_onboard(
        json_mode=bool(getattr(args, "json", False)),
        no_mcp=bool(getattr(args, "no_mcp", False)),
        no_tailscale=bool(getattr(args, "no_tailscale", False)),
        yes=bool(getattr(args, "yes", False)),
    )
    return code, installs


def test_install_sh_advertises_the_tailscale_next_step() -> None:
    text = Path(__file__).resolve().parents[2].joinpath("scripts/install_distribution.py").read_text(encoding="utf-8")
    assert "mcp install tailscale" in text
    assert "net.macstories.mailctl.mcp-http" in text


def test_parser_has_onboard_and_mcp_tailscale_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(["onboard", "--no-mcp", "--no-tailscale", "--yes"])
    assert args.no_mcp and args.no_tailscale and args.yes
    assert parser.parse_args(["mcp", "install", "tailscale"]).clients_pos == ["tailscale"]
    assert parser.parse_args(["mcp", "install", "--client", "tailscale"]).clients_flag == ["tailscale"]
    assert parser.parse_args(["mcp", "uninstall", "tailscale"]).clients_pos == ["tailscale"]
    assert parser.parse_args(["mcp", "config", "--for", "tailscale"]).for_client == "tailscale"
    assert parser.parse_args(["mcp", "config", "--format", "tailscale"]).snippet_format == "tailscale"
    assert parser.parse_args(["mcp", "token", "--rotate"]).rotate is True


def test_interactive_flow_asks_per_app_and_offers_tailscale(monkeypatch, tmp_path, capsys) -> None:
    ready = {
        "installed": True,
        "ready": True,
        "https": True,
        "configured": False,
        "hostname": "mac.example.ts.net",
    }
    code, installs = _run(
        monkeypatch,
        tmp_path,
        answers=["y", "y"],
        tailscale_view=ready,
        detected=["codex"],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert installs == ["codex", "tailscale"]
    assert "Connect your AI apps" in captured.out
    assert "Your other devices (Tailscale)" in captured.out
    assert "claude mcp add ... TOKEN" in captured.out


@pytest.mark.parametrize("on_path", [True, False])
def test_declining_everything_leaves_hints_that_work_when_typed(monkeypatch, tmp_path, capsys, on_path) -> None:
    command = tmp_path / "bin/mailctl"
    command.parent.mkdir()
    command.write_text("")
    monkeypatch.setenv("MAILCTL_BIN_DIR", str(command.parent))
    monkeypatch.setenv("PATH", f"/usr/bin:{command.parent}" if on_path else "/usr/bin")
    typed = "mailctl" if on_path else str(command)
    ready = {
        "installed": True,
        "ready": True,
        "https": True,
        "configured": False,
        "hostname": "mac.example.ts.net",
    }
    code, installs = _run(
        monkeypatch,
        tmp_path,
        answers=["n", "n"],
        tailscale_view=ready,
        detected=["codex"],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert installs == []
    assert f"Skipped Codex. Later: {typed} mcp install codex" in captured.out
    assert f"Skipped. Later: {typed} mcp install tailscale" in captured.out


def test_tailscale_step_is_hidden_without_tailscale(monkeypatch, tmp_path, capsys) -> None:
    code, installs = _run(
        monkeypatch,
        tmp_path,
        answers=[],
        tailscale_view={"installed": False},
        detected=[],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert installs == []
    assert "other devices" not in captured.out
    assert "No supported AI app was detected" in captured.out


def test_tailscale_explains_missing_https_and_already_serving(monkeypatch, tmp_path, capsys) -> None:
    code, _ = _run(
        monkeypatch,
        tmp_path,
        answers=[],
        tailscale_view={"installed": True, "ready": True, "https": False, "configured": False, "hostname": "m.ts.net"},
        detected=[],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "no HTTPS certificate" in captured.out

    code, _ = _run(
        monkeypatch,
        tmp_path,
        answers=[],
        tailscale_view={
            "installed": True,
            "ready": True,
            "https": True,
            "configured": True,
            "active": True,
            "url": "https://m.ts.net/mailctl",
        },
        detected=[],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert "Already serving at https://m.ts.net/mailctl" in captured.out


def test_no_tailscale_and_no_mcp_skip_those_steps(monkeypatch, tmp_path, capsys) -> None:
    ready = {
        "installed": True,
        "ready": True,
        "https": True,
        "configured": False,
        "hostname": "mac.example.ts.net",
    }
    code, installs = _run(
        monkeypatch,
        tmp_path,
        answers=[],
        tailscale_view=ready,
        detected=["codex"],
        extra_args=["--no-tailscale"],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "tailscale" not in installs
    assert "other devices" not in captured.out

    code, installs = _run(
        monkeypatch,
        tmp_path,
        answers=[],
        tailscale_view=ready,
        detected=["codex"],
        extra_args=["--no-mcp"],
        interactive=True,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert installs == []
    assert "Connect your AI apps" not in captured.out
    assert "other devices" not in captured.out


def test_http_serve_and_remote_config_require_tailscale_install(monkeypatch, tmp_path, capsys) -> None:
    monkeypatch.setenv("MAILCTL_CONFIG_DIR", str(tmp_path))
    assert main(["mcp", "serve", "--http"]) == 2
    assert "install tailscale" in capsys.readouterr().err
    assert main(["mcp", "config", "--for", "tailscale"]) == 2
    assert main(["mcp", "config", "--format", "tailscale", "--json"]) == 2
    assert main(["mcp", "token"]) == 2


def test_mcp_doctor_fails_when_the_endpoint_is_configured_but_not_serving(monkeypatch, capsys) -> None:
    from mailctl.mcp import cli as mcp_cli
    from mailctl.mcp import installers

    monkeypatch.setattr(
        installers,
        "status",
        lambda: {
            "title": "MailCTL",
            "server": "mailctl",
            "launcher": "/x/mailctl",
            "command": ["/x/mailctl", "mcp", "serve"],
            "clients": [],
            "tailscale": {"installed": True, "configured": True, "active": False, "agentRunning": False},
        },
    )
    assert mcp_cli.run_mcp_doctor(False) == 1
    assert "not serving" in capsys.readouterr().out


def test_failed_read_cannot_be_hidden_by_healthy_doctor(monkeypatch, tmp_path, capsys):
    executable = tmp_path / 'host'
    executable.touch()
    monkeypatch.setattr(onboard, 'host_executable_path', lambda: executable)
    monkeypatch.setattr(onboard, 'host_status', _ready_host)
    monkeypatch.setattr(onboard, 'doctor_build', lambda **kw: {'ok': True})
    def fail(*args, **kwargs):
        raise onboard.CapabilityHostError('read failed')
    monkeypatch.setattr(onboard, 'run_hosted', fail)
    assert onboard.run_onboard(json_mode=True, no_mcp=True) == 1
    assert 'read failed' in capsys.readouterr().out


def test_json_inspection_never_opens_permission_ui(monkeypatch, tmp_path):
    executable = tmp_path / 'host'
    executable.touch()
    monkeypatch.setattr(onboard, 'host_executable_path', lambda: executable)
    state = _ready_host()
    state['permissions']['fullDiskAccess'] = 'denied'
    monkeypatch.setattr(onboard, 'host_status', lambda: state)
    monkeypatch.setattr(onboard, 'doctor_build', lambda **kw: {'ok': False})
    monkeypatch.setattr(onboard, '_interactive', lambda: True)
    def forbidden(*args, **kwargs):
        raise AssertionError('inspection opened permission UI')
    monkeypatch.setattr(onboard, 'open_full_disk_access', forbidden)
    monkeypatch.setattr(onboard, 'restart_host', forbidden)
    assert onboard.run_onboard(json_mode=True, no_mcp=True) == 1


def test_existing_connections_skip_prompts_without_a_record(monkeypatch):
    from mailctl.mcp import installers

    monkeypatch.setattr(installers, "detected_ids", lambda: ["claude-code"])
    monkeypatch.setattr(installers, "client_configured", lambda client: True)
    def forbidden(*args, **kwargs):
        raise AssertionError("an existing connection was offered or replaced")
    monkeypatch.setattr(onboard, "_prompt", forbidden)
    monkeypatch.setattr(installers, "install_client", forbidden)
    result = onboard._connect_apps(json_mode=False, yes=False)
    assert result["clients"][0]["note"] == "already connected"


def test_setup_says_when_a_connected_app_has_mailctl_turned_off(monkeypatch, tmp_path, capsys) -> None:
    config = tmp_path / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"mcpServers": {"mailctl": {"command": "/bin/mailctl", "disabled": true}}}', encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    _, installs = _run(
        monkeypatch, tmp_path, answers=[], tailscale_view={"installed": False},
        detected=["codex", "antigravity"], installed=["codex", "antigravity"],
    )
    assert installs == []
    out = capsys.readouterr().out
    assert "Codex (already connected)\n" in out
    assert "Antigravity (already connected, but turned off)\n" in out


def _antigravity_turned_off(monkeypatch, tmp_path) -> None:
    config = tmp_path / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"mcpServers": {"mailctl": {"command": "/bin/mailctl", "disabled": true}}}', encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.mark.parametrize("flags", [["--json"], ["--json", "--yes"]])
def test_json_setup_says_when_a_connected_app_has_mailctl_turned_off(monkeypatch, tmp_path, capsys, flags) -> None:
    _antigravity_turned_off(monkeypatch, tmp_path)
    _run(
        monkeypatch, tmp_path, answers=[], tailscale_view={"installed": False}, extra_args=flags,
        detected=["codex", "antigravity"], installed=["codex", "antigravity"],
    )
    codex, antigravity = json.loads(capsys.readouterr().out)["mcp"]["clients"]
    assert "disabled" not in codex and antigravity["disabled"] is True


def _setup_without_apps(monkeypatch, tmp_path, capsys) -> str:
    """What `onboard --no-mcp`, the setup an upgrade runs, prints with the apps' settings under tmp_path."""
    for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "MAILCTL_CONFIG_DIR", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    _run(monkeypatch, tmp_path, answers=[], tailscale_view={}, detected=[], extra_args=["--no-mcp"])
    return capsys.readouterr().out


def test_setup_that_skips_ai_apps_says_when_none_is_connected(monkeypatch, tmp_path, capsys) -> None:
    """Installing again after a setup that never reached the AI apps skipped them without a word (issue #2)."""
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "config.toml").write_text('# [mcp_servers.mailctl]\n# command = "/x/mailctl"\n')
    out = _setup_without_apps(monkeypatch, tmp_path, capsys)
    assert "MailCTL found no connected AI apps." in out and out.endswith("mailctl mcp install\n")


@pytest.mark.parametrize("path, text", [
    (".claude.json", '{"mcpServers": {"mailctl": {"command": "/x/mailctl"}}}'),
    (".codex/config.toml", '[mcp_servers.mailctl]\ncommand = "/x/mailctl"\n'),
    (".codex/config.toml", '[mcp_servers."mailctl"]\ncommand = "/x/mailctl"\n'),
    ("Library/Application Support/Claude/claude_desktop_config.json", '{"mcpServers": {"mailctl": {}}}'),
    (".cursor/mcp.json", '{"mcpServers": {"mailctl": {}}}'),
    (".gemini/config/mcp_config.json", '{"mcpServers": {"mailctl": {"disabled": true}}}'),
    (".config/mailctl/mcp-http.json", '{"token": "t", "tailscale": {"hostname": "mac.example.ts.net"}}'),
])
def test_setup_that_skips_ai_apps_says_nothing_when_one_is_connected(monkeypatch, tmp_path, capsys, path, text) -> None:
    config = tmp_path / path
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(text, encoding="utf-8")
    config.chmod(0o600)
    assert "connected AI apps" not in _setup_without_apps(monkeypatch, tmp_path, capsys)
