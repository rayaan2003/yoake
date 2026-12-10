"""`yoake hook claude-code`, fed the hook events Claude Code sends (fields
as in its hooks reference). Each call builds the policy afresh, as each hook
process does."""

import io
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from yoake import cli
from yoake.approval import AutoDenyHandler
from yoake.audit import AuditEvent, jsonl_sink
from yoake.audit_chain import verify_audit_log
from yoake.config import policy_from_yaml_string
from yoake.digest import read_events, summarize
from yoake.integrations.claude_code import handle_hook
from yoake.policy import PolicyEngine

BLOCK_RM = """
rules:
  - tool: Bash
    action: block
    reason: no rm -rf
    condition: {type: arg_matches_regex, arg: command, pattern: "rm -rf"}
  - tool: "mcp__github__merge_*"
    action: approve
    reason: merges need a person
"""


def common(hook: str, session: str) -> dict[str, Any]:
    return {
        "hook_event_name": hook,
        "session_id": session,
        "transcript_path": "/tmp/t.jsonl",
        "cwd": "/repo",
        "permission_mode": "default",
    }


def pre(tool: str, tool_input: dict[str, Any], call_id: str, session: str = "s1") -> dict[str, Any]:
    return {
        **common("PreToolUse", session),
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_use_id": call_id,
    }


def post(
    tool: str, tool_input: dict[str, Any], call_id: str, session: str = "s1"
) -> dict[str, Any]:
    return {
        **common("PostToolUse", session),
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_response": {"stdout": "", "stderr": "", "interrupted": False},
        "tool_use_id": call_id,
    }


def failure(tool: str, call_id: str, error: str, session: str = "s1") -> dict[str, Any]:
    return {
        **common("PostToolUseFailure", session),
        "tool_name": tool,
        "tool_input": {},
        "tool_use_id": call_id,
        "error": error,
    }


def session_end(session: str = "s1") -> dict[str, Any]:
    return {**common("SessionEnd", session), "reason": "prompt_input_exit"}


class Hooks:
    def __init__(self, tmp_path: Path) -> None:
        self.log = tmp_path / "audit.jsonl"
        self.state_dir = tmp_path / "state"
        self.policy_yaml = BLOCK_RM
        self.approval_handler: Any = None

    def __call__(self, event: dict[str, Any]) -> dict[str, Any]:
        return handle_hook(
            event,
            policy=policy_from_yaml_string(self.policy_yaml),
            sink=jsonl_sink(self.log),
            approval_handler=self.approval_handler,
            state_dir=self.state_dir,
        )

    def actions(self) -> list[tuple[str, str]]:
        return [(e["action"], e["call_id"]) for e in read_events(self.log)]


@pytest.fixture
def hooks(tmp_path) -> Hooks:
    return Hooks(tmp_path)


def decision(output: dict[str, Any]) -> tuple[str, str]:
    specific = output["hookSpecificOutput"]
    assert specific["hookEventName"] == "PreToolUse"
    return specific["permissionDecision"], specific["permissionDecisionReason"]


def test_allowed_call_gets_no_opinion_and_its_outcome_is_recorded(hooks):
    assert hooks(pre("Bash", {"command": "ls"}, "t1")) == {}
    assert hooks(post("Bash", {"command": "ls"}, "t1")) == {}

    events = read_events(hooks.log)
    assert [(e["action"], e["call_id"], e["session_id"]) for e in events] == [
        ("allowed", "t1", "s1"),
        ("completed", "t1", "s1"),
    ]
    assert events[0]["tool_name"] == "Bash"
    assert events[0]["args"] == {"command": "ls"}


def test_blocked_call_is_denied_with_the_reason(hooks):
    output = hooks(pre("Bash", {"command": "rm -rf /"}, "t1"))

    assert decision(output) == ("deny", "Blocked by yoake policy: no rm -rf")
    assert hooks.actions() == [("blocked", "t1")]


def test_failed_call_records_claude_codes_error(hooks):
    hooks(pre("Bash", {"command": "pytest -q"}, "t1"))
    hooks(failure("Bash", "t1", "Exit code 1\n3 failed"))

    failed = read_events(hooks.log)[-1]
    assert (failed["action"], failed["reason"]) == ("failed", "Exit code 1\n3 failed")
    attention = summarize(read_events(hooks.log), 0, 2e9).attention
    assert attention[0].args == {"command": "pytest -q"}


def test_one_hash_chain_per_session_across_hook_processes(hooks):
    for n in range(3):
        hooks(pre("Read", {"file_path": f"/f{n}"}, f"a{n}", session="s1"))
        hooks(pre("Read", {"file_path": f"/f{n}"}, f"b{n}", session="s2"))
        hooks(post("Read", {}, f"a{n}", session="s1"))

    report = verify_audit_log(hooks.log)
    assert report.breaks == []
    assert (report.events, report.chains) == (9, 2)


def test_limits_count_across_hook_calls(hooks):
    hooks.policy_yaml = "limits:\n  - {tool: Bash, max_calls: 2, per: 1h}\n"

    outputs = [hooks(pre("Bash", {"command": "ls"}, f"t{n}")) for n in range(3)]

    assert outputs[:2] == [{}, {}]
    assert decision(outputs[2])[0] == "deny"
    assert "limit" in decision(outputs[2])[1]


def test_limits_count_per_session(hooks):
    hooks.policy_yaml = "limits:\n  - {tool: Bash, max_calls: 1, per: 1h}\n"

    assert hooks(pre("Bash", {"command": "ls"}, "t1", session="s1")) == {}
    assert hooks(pre("Bash", {"command": "ls"}, "t2", session="s2")) == {}


def test_breaker_counts_blocked_calls_across_hook_calls(hooks, stop_file):
    hooks.policy_yaml = BLOCK_RM + "breaker: {trip_after: 2, within: 10m}\n"
    for n in range(2):
        hooks(pre("Bash", {"command": "pytest"}, f"f{n}"))
        hooks(failure("Bash", f"f{n}", "Exit code 1"))
    assert not stop_file.exists(), "failing tests while debugging mustn't trip it"

    for n in range(2):
        hooks(pre("Bash", {"command": "rm -rf /"}, f"t{n}"))

    assert stop_file.exists()
    output = hooks(pre("Read", {"file_path": "/f"}, "t9"))
    assert decision(output)[0] == "deny"
    assert "breaker" in decision(output)[1]


def test_stop_file_blocks_every_call(hooks, stop_file):
    stop_file.parent.mkdir(parents=True)
    stop_file.write_text('{"reason": "going to bed", "by": "yoake stop", "at": 0}')

    output = hooks(pre("Read", {"file_path": "/f"}, "t1"))

    reason = "Blocked by yoake policy: stopped: going to bed (yoake stop)"
    assert decision(output) == ("deny", reason)


def test_approve_rule_asks_in_claude_code_and_running_means_approved(hooks):
    args = {"pr": 7}
    output = hooks(pre("mcp__github__merge_pr", args, "t1"))

    assert decision(output) == ("ask", "yoake: merges need a person")
    hooks(post("mcp__github__merge_pr", args, "t1"))

    events = read_events(hooks.log)
    assert [(e["action"], e["approver"]) for e in events] == [
        ("asked", ""),
        ("approved", "claude-code"),
        ("completed", ""),
    ]
    digest = summarize(events, 0, 2e9)
    assert (digest.approved, digest.calls) == (1, 1)


def test_asked_call_that_never_ran_is_denied_at_session_end(hooks):
    hooks(pre("mcp__github__merge_pr", {"pr": 7}, "t1"))
    hooks(pre("Read", {"file_path": "/f"}, "t2"))
    hooks(session_end())

    denied = read_events(hooks.log)[-1]
    assert (denied["action"], denied["call_id"], denied["approver"]) == (
        "denied",
        "t1",
        "claude-code",
    )
    assert denied["reason"] == "merges need a person"
    incident = summarize(read_events(hooks.log), 0, 2e9).attention[0]
    assert incident.args == {"pr": 7}
    assert verify_audit_log(hooks.log).breaks == []
    assert list(hooks.state_dir.iterdir()) == []


def test_approval_handler_decides_instead_of_claude_code(hooks):
    hooks.approval_handler = AutoDenyHandler()

    output = hooks(pre("mcp__github__merge_pr", {"pr": 7}, "t1"))

    assert decision(output)[0] == "deny"
    assert hooks.actions() == [("denied", "t1")]


def test_half_written_state_starts_a_new_chain(hooks):
    hooks(pre("Read", {"file_path": "/f"}, "t1"))
    [state] = hooks.state_dir.iterdir()
    state.write_text('{"chain": {"chain_id"')

    assert hooks(pre("Read", {"file_path": "/f"}, "t2")) == {}
    report = verify_audit_log(hooks.log)
    assert (report.breaks, report.chains) == ([], 2)


def test_non_dict_tool_input_is_still_recorded(hooks):
    hooks(pre("Weird", "raw", "t1"))  # type: ignore[arg-type]

    assert read_events(hooks.log)[0]["args"] == {"input": "raw"}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def run_cli(monkeypatch, capsys, event: Any, *flags: str) -> tuple[int, str, str]:
    stdin = event if isinstance(event, str) else json.dumps(event)
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = cli.main(["hook", "claude-code", *flags])
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_hook_answers_in_json(home, monkeypatch, capsys):
    policy = home / "p.yaml"
    policy.write_text(BLOCK_RM)
    log = home / "a.jsonl"

    code, out, _ = run_cli(
        monkeypatch, capsys, pre("Bash", {"command": "rm -rf /"}, "t1"),
        "--policy", str(policy), "--audit-log", str(log),
    )

    assert code == 0
    assert decision(json.loads(out))[0] == "deny"
    assert read_events(log)[0]["action"] == "blocked"
    assert len(list((home / ".yoake" / "claude-code").iterdir())) == 1


def test_cli_hook_uses_the_default_policy_or_none(home, monkeypatch, capsys):
    log = home / "a.jsonl"
    flags = ("--audit-log", str(log))
    event = pre("Bash", {"command": "rm -rf /"}, "t1")

    assert run_cli(monkeypatch, capsys, event, *flags)[1].strip() == "{}"

    (home / ".yoake" / "policy.yaml").write_text(BLOCK_RM)
    _, out, _ = run_cli(monkeypatch, capsys, event, *flags)
    assert decision(json.loads(out))[0] == "deny"


def test_cli_hook_blocks_when_it_cant_check(home, monkeypatch, capsys):
    bad = home / "p.yaml"
    bad.write_text("rules: [{tool: Bash, action: explode}]")
    flags = ("--policy", str(bad), "--audit-log", str(home / "a.jsonl"))

    code, out, _ = run_cli(monkeypatch, capsys, pre("Read", {}, "t1"), *flags)
    assert code == 0
    verdict, reason = decision(json.loads(out))
    assert verdict == "deny"
    assert "couldn't check" in reason and "explode" in reason

    code, out, err = run_cli(monkeypatch, capsys, post("Read", {}, "t1"), *flags)
    assert (code, out) == (1, "")
    assert "explode" in err


def test_cli_hook_exits_2_on_unreadable_input(home, monkeypatch, capsys):
    assert run_cli(monkeypatch, capsys, "not json")[0] == 2
    assert run_cli(monkeypatch, capsys, "[1]")[0] == 2


def test_parallel_hooks_keep_one_intact_chain(tmp_path):
    """Claude Code runs the hooks of parallel tool calls at once. A slow sink
    widens the window in which two of them would read the same chain tip."""
    log = tmp_path / "a.jsonl"
    write = jsonl_sink(log)

    def slow_sink(event: AuditEvent) -> None:
        time.sleep(0.02)
        write(event)

    def hook(n: int) -> dict[str, Any]:
        return handle_hook(
            pre("Read", {"file_path": f"/f{n}"}, f"t{n}"),
            policy=PolicyEngine(),
            sink=slow_sink,
            approval_handler=None,
            state_dir=tmp_path / "state",
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        outputs = list(pool.map(hook, range(8)))

    assert outputs == [{}] * 8
    report = verify_audit_log(log)
    assert (report.breaks, report.events, report.chains) == ([], 8, 1)
