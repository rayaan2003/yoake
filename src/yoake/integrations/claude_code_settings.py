"""Adds yoake's hooks to a Claude Code settings file, and takes them out,
and writes the starter policy `yoake install claude-code` begins with.

Only hooks whose command runs `yoake hook claude-code` are touched; the
rest of the file, other hooks included, is kept as it was.
"""

from __future__ import annotations

import json
import os
from importlib import resources
from pathlib import Path
from typing import Any

_MARKER = "yoake hook claude-code"

_TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")


def settings_path(scope: str, project_dir: Path) -> Path:
    """user: every project (~/.claude/settings.json). local: this project,
    for you only (.claude/settings.local.json, which Claude Code keeps out
    of git)."""
    if scope == "user":
        return Path.home() / ".claude" / "settings.json"
    if scope == "local":
        return project_dir / ".claude" / "settings.local.json"
    raise ValueError(f"unknown scope {scope!r}")


def install(path: Path, command: str, timeout: int) -> None:
    """Point the hooks yoake needs at `command`, replacing any yoake hooks
    already there, so running it again doesn't add a second set.

    timeout: seconds Claude Code gives each tool hook, which has to cover
    an approval wait and the wait for the session's state file.
    """
    settings = _read(path)
    hooks = _without_yoake(settings.get("hooks", {}))
    handler: dict[str, Any] = {"type": "command", "command": command, "timeout": timeout}
    # By default Claude Code lets a call through when its hook fails or
    # times out; a policy check has to fail closed.
    hooks.setdefault("PreToolUse", []).append(
        {"matcher": "*", "hooks": [{**handler, "onFailure": "block"}]}
    )
    for event in _TOOL_EVENTS[1:]:
        hooks.setdefault(event, []).append({"matcher": "*", "hooks": [handler]})
    hooks.setdefault("SessionEnd", []).append(
        {"hooks": [{"type": "command", "command": command}]}
    )
    settings["hooks"] = hooks
    _write(path, settings)


def uninstall(path: Path) -> bool:
    """Remove yoake's hooks. Returns False if there were none."""
    if not path.exists():
        return False
    settings = _read(path)
    before = settings.get("hooks", {})
    after = _without_yoake(before)
    if after == before:
        return False
    if after:
        settings["hooks"] = after
    else:
        del settings["hooks"]
    _write(path, settings)
    return True


def _without_yoake(hooks: Any) -> dict[str, Any]:
    if not isinstance(hooks, dict):
        raise ValueError("its `hooks` isn't a JSON object")
    kept: dict[str, Any] = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            kept[event] = groups
            continue
        kept_groups = []
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list):
                kept_groups.append(group)
                continue
            others = [h for h in handlers if not _is_yoake(h)]
            if others:
                kept_groups.append({**group, "hooks": others})
            elif not handlers:
                kept_groups.append(group)
        if kept_groups:
            kept[event] = kept_groups
    return kept


def _is_yoake(handler: Any) -> bool:
    return isinstance(handler, dict) and _MARKER in str(handler.get("command", ""))


def _read(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        settings = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as e:
        raise ValueError(f"{path} isn't valid JSON ({e}); fix it first") from e
    if not isinstance(settings, dict):
        raise ValueError(f"{path} isn't a JSON object")
    return settings


def _write(path: Path, settings: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written whole, then renamed into place: Claude Code may be reading it.
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def write_starter_policy(path: Path) -> bool:
    """Write yoake's starter policy for Claude Code to `path`, unless there's
    already a file there. Returns whether it wrote one."""
    text = resources.files("yoake").joinpath("starter_policy.yaml").read_text(encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as f:
            f.write(text)
    except FileExistsError:
        return False
    return True
