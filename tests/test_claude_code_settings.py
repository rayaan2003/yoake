import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from yoake import cli
from yoake.integrations.claude_code_settings import install, uninstall

COMMAND = "/venv/bin/python -m yoake hook claude-code"

THEIRS = {"type": "command", "command": "~/bin/lint.sh"}


def read(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(path.read_text())
    return result


def yoake_handlers(settings: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for event, groups in settings.get("hooks", {}).items():
        for group in groups:
            for handler in group["hooks"]:
                if "yoake hook claude-code" in handler["command"]:
                    found.setdefault(event, []).append({**group, "hooks": [handler]})
    return found


def test_install_adds_the_hooks_yoake_needs(tmp_path):
    path = tmp_path / "settings.json"
    install(path, COMMAND, 30)

    hooks = yoake_handlers(read(path))
    assert sorted(hooks) == ["PostToolUse", "PostToolUseFailure", "PreToolUse", "SessionEnd"]
    [pre] = hooks["PreToolUse"]
    assert pre["matcher"] == "*"
    assert pre["hooks"] == [
        {"type": "command", "command": COMMAND, "timeout": 30, "onFailure": "block"}
    ]
    assert "onFailure" not in hooks["PostToolUse"][0]["hooks"][0]
    assert "matcher" not in hooks["SessionEnd"][0]


def test_install_keeps_everything_else_and_replaces_its_own(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(
        json.dumps(
            {
                "model": "opus",
                "hooks": {
                    "PreToolUse": [{"matcher": "Bash", "hooks": [THEIRS]}],
                    "Stop": [{"hooks": [THEIRS]}],
                },
            }
        )
    )

    install(path, COMMAND, 30)
    install(path, COMMAND + " --approval deny", 600)

    settings = read(path)
    assert settings["model"] == "opus"
    assert settings["hooks"]["PreToolUse"][0] == {"matcher": "Bash", "hooks": [THEIRS]}
    assert settings["hooks"]["Stop"] == [{"hooks": [THEIRS]}]
    hooks = yoake_handlers(settings)
    assert all(len(groups) == 1 for groups in hooks.values())
    assert hooks["PreToolUse"][0]["hooks"][0]["timeout"] == 600
    assert hooks["PreToolUse"][0]["hooks"][0]["command"].endswith("--approval deny")


def test_uninstall_removes_only_yoake(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [THEIRS]}]}}))
    install(path, COMMAND, 30)

    assert uninstall(path) is True
    assert read(path) == {"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [THEIRS]}]}}
    assert uninstall(path) is False


def test_uninstall_drops_hooks_left_empty(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"model": "opus"}')
    install(path, COMMAND, 30)

    uninstall(path)

    assert read(path) == {"model": "opus"}


def test_uninstall_without_a_settings_file(tmp_path):
    assert uninstall(tmp_path / "settings.json") is False
    assert not (tmp_path / "settings.json").exists()


@pytest.mark.parametrize("text", ["{not json", "[]", '{"hooks": []}'])
def test_install_refuses_settings_it_cant_read(tmp_path, text):
    path = tmp_path / "settings.json"
    path.write_text(text)

    with pytest.raises(ValueError):
        install(path, COMMAND, 30)
    assert path.read_text() == text


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    return tmp_path / "home"


def installed_command(path: Path) -> str:
    command: str = yoake_handlers(read(path))["PreToolUse"][0]["hooks"][0]["command"]
    return command


def test_cli_install_user_scope(home, capsys):
    assert cli.main(["install", "claude-code"]) == 0

    path = home / ".claude" / "settings.json"
    assert shlex.split(installed_command(path)) == [
        sys.executable, "-m", "yoake", "hook", "claude-code"
    ]
    assert str(path) in capsys.readouterr().out


def test_cli_install_local_scope_with_options(home, tmp_path):
    (tmp_path / "p.yaml").write_text("default_action: allow\n")

    cli.main([
        "install", "claude-code", "--scope", "local", "--policy", "p.yaml",
        "--approval", "slack", "--slack-channel", "#agents", "--slack-approver", "U1",
    ])

    path = tmp_path / ".claude" / "settings.local.json"
    assert shlex.split(installed_command(path))[5:] == [
        "--policy", str((tmp_path / "p.yaml").resolve()),
        "--approval", "slack", "--slack-channel", "#agents", "--slack-approver", "U1",
    ]
    assert yoake_handlers(read(path))["PreToolUse"][0]["hooks"][0]["timeout"] == 600


@pytest.mark.parametrize(
    "flags",
    [["--approval", "slack"], ["--approval", "dashboard"], ["--policy", "missing.yaml"]],
)
def test_cli_install_checks_its_options(home, flags):
    with pytest.raises(SystemExit):
        cli.main(["install", "claude-code", *flags])
    assert not (home / ".claude" / "settings.json").exists()


def test_cli_uninstall(home, capsys):
    cli.main(["install", "claude-code"])
    cli.main(["uninstall", "claude-code"])

    assert yoake_handlers(read(home / ".claude" / "settings.json")) == {}
    assert "Removed" in capsys.readouterr().out


def test_installed_command_runs(home, tmp_path):
    """The command as written to the settings, run through a shell the way
    Claude Code runs it."""
    cli.main(["install", "claude-code", "--audit-log", "a.jsonl"])
    command = installed_command(home / ".claude" / "settings.json")
    event = {
        "hook_event_name": "PreToolUse",
        "session_id": "s1",
        "tool_name": "Read",
        "tool_input": {"file_path": "/f"},
        "tool_use_id": "t1",
    }

    result = subprocess.run(
        command,
        shell=True,
        input=json.dumps(event),
        capture_output=True,
        text=True,
        env={**os.environ, "HOME": str(home), "YOAKE_STOP_FILE": str(tmp_path / "STOP")},
        check=True,
    )

    assert result.stdout.strip() == "{}"
    assert '"allowed"' in (tmp_path / "a.jsonl").read_text()
