"""The README's Slack example, run end to end against a stand-in for Slack:
a listed reviewer approves, rejects, or nobody who may decide answers."""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from yoake import AuditLogger, guard
from yoake.approval.slack import SlackApprovalHandler
from yoake.config import policy_from_yaml_string
from yoake.guard import BlockedByPolicy

EXAMPLE = Path(__file__).parent.parent / "examples" / "slack_approval.py"
REVIEWER = "U024BE7LH"


class FakeSlack:
    """Stands in for slack_sdk.WebClient. `reactions` holds, for each message
    in the order they're posted, its reactions as {emoji: [user ids]}."""

    def __init__(self, reactions: list[dict[str, list[str]]]) -> None:
        self.reactions = reactions
        self.posted: list[str] = []

    def chat_postMessage(self, channel: str, text: str) -> dict[str, Any]:
        self.posted.append(text)
        return {"ok": True, "channel": "C0123ABC", "ts": str(len(self.posted))}

    def reactions_get(self, channel: str, timestamp: str, full: bool = False) -> dict[str, Any]:
        reactions = self.reactions[int(timestamp) - 1]
        return {
            "message": {
                "reactions": [{"name": name, "users": users} for name, users in reactions.items()]
            }
        }


def handler(slack: FakeSlack) -> SlackApprovalHandler:
    return SlackApprovalHandler(
        "xoxb-fake", "#approvals", approvers=[REVIEWER], timeout=0.05, poll_interval=0.01,
        client=slack,
    )


def actions(log: Path) -> list[tuple[str, str]]:
    return [
        (event["action"], event["approver"])
        for event in map(json.loads, log.read_text().splitlines())
    ]


def test_the_example_approves_rejects_and_times_out(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("slack_approval_example", EXAMPLE)
    assert spec is not None and spec.loader is not None
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)
    slack = FakeSlack([
        {"white_check_mark": [REVIEWER]},
        {"x": [REVIEWER]},
        # Someone not on the list approving must not count.
        {"white_check_mark": ["U0OUTSIDER"]},
    ])
    log = tmp_path / "audit.jsonl"

    outcomes = example.run(handler(slack), log)

    assert outcomes == ["sent", "not sent", "not sent"]
    out = capsys.readouterr().out
    assert out.count("[mock] sent") == 1
    assert actions(log) == [
        ("approved", f"slack:{REVIEWER}"),
        ("completed", ""),
        ("denied", f"slack:{REVIEWER}"),
        ("denied", ""),
    ]
    assert f"Only <@{REVIEWER}> can decide." in slack.posted[0]
    assert "no answer" in out


def test_approval_and_what_happened_next_are_separate_entries(tmp_path):
    """Approved, then the tool raised: the log says both."""

    def send_email(to: str) -> str:
        raise ConnectionError("smtp down")

    log = tmp_path / "audit.jsonl"
    policy = policy_from_yaml_string("rules: [{tool: send_email, action: approve}]")
    send = guard(
        send_email,
        policy=policy,
        audit=AuditLogger(log_path=str(log)),
        approval_handler=handler(FakeSlack([{"white_check_mark": [REVIEWER]}])),
    )

    with pytest.raises(ConnectionError):
        send(to="ana@example.com")

    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(e["action"], e["approver"]) for e in events] == [
        ("approved", f"slack:{REVIEWER}"),
        ("failed", ""),
    ]
    assert events[1]["reason"] == "ConnectionError: smtp down"
    assert events[0]["call_id"] == events[1]["call_id"]


def test_a_rejected_call_never_reaches_the_tool(tmp_path):
    calls: list[str] = []

    def send_email(to: str) -> str:
        calls.append(to)
        return "sent"

    policy = policy_from_yaml_string("rules: [{tool: send_email, action: approve}]")
    send = guard(
        send_email,
        policy=policy,
        audit=AuditLogger(log_path=str(tmp_path / "audit.jsonl")),
        approval_handler=handler(FakeSlack([{"x": [REVIEWER], "white_check_mark": [REVIEWER]}])),
    )

    with pytest.raises(BlockedByPolicy, match="approval denied"):
        send(to="ana@example.com")
    assert calls == []
