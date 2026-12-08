import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from yoake import cli, mcp_proxy
from yoake.approval import ApprovalHandler, AutoDenyHandler
from yoake.approval.slack import SlackApprovalHandler
from yoake.audit import AuditLogger
from yoake.dashboard import DashboardApprovalHandler


@pytest.fixture
def start_proxy(monkeypatch, tmp_path) -> Callable[..., ApprovalHandler]:
    """Runs `yoake mcp-proxy` with the given flags up to the point it
    would start the server, and returns the approval handler it built."""
    started: dict[str, Any] = {}

    async def fake_run_proxy(server: list[str], **kwargs: Any) -> int:
        started.update(kwargs, server=server)
        return 0

    monkeypatch.setattr(mcp_proxy, "run_proxy", fake_run_proxy)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    monkeypatch.setenv("YOAKE_DASHBOARD_API_KEY", "key")
    policy = tmp_path / "policy.yaml"
    policy.write_text("default_action: allow\n")

    def start(*flags: str) -> ApprovalHandler:
        argv = ["mcp-proxy", "--policy", str(policy), "--audit-log", str(tmp_path / "a.jsonl")]
        assert cli.main([*argv, *flags, "--", "server", "--arg"]) == 0
        assert started["server"] == ["server", "--arg"]
        handler: ApprovalHandler = started["approval_handler"]
        return handler

    return start


def test_approvals_deny_by_default(start_proxy):
    assert isinstance(start_proxy(), AutoDenyHandler)


def test_slack_approvals_show_raw_args_unless_asked(start_proxy):
    pytest.importorskip("slack_sdk")
    handler = start_proxy("--approval", "slack", "--slack-channel", "#a")
    assert isinstance(handler, SlackApprovalHandler)
    assert handler.redact_args is False


def test_redact_approval_args_reaches_slack(start_proxy):
    pytest.importorskip("slack_sdk")
    handler = start_proxy(
        "--approval", "slack", "--slack-channel", "#a", "--redact-approval-args"
    )
    assert isinstance(handler, SlackApprovalHandler)
    assert handler.redact_args is True


def test_redact_approval_args_reaches_the_dashboard(start_proxy):
    handler = start_proxy(
        "--approval", "dashboard",
        "--dashboard-url", "http://127.0.0.1:1",
        "--redact-approval-args",
    )
    assert isinstance(handler, DashboardApprovalHandler)
    assert handler.redact_args is True


def _chained_log(path: Path, n: int) -> Path:
    audit = AuditLogger(log_path=str(path))
    for _ in range(n):
        audit.record("t", {}, "allowed", "")
    return path


def test_verify_audit_passes_an_untouched_log(tmp_path, capsys):
    log = _chained_log(tmp_path / "audit.jsonl", 3)
    assert cli.main(["verify-audit", str(log)]) == 0
    assert capsys.readouterr().out == "no problems in 3 events across 1 chain\n"


def test_verify_audit_fails_and_names_the_line(tmp_path, capsys):
    log = _chained_log(tmp_path / "audit.jsonl", 3)
    lines = log.read_text().splitlines(keepends=True)
    log.write_text(lines[0] + lines[2])
    chain_id = json.loads(lines[0])["chain_id"]

    assert cli.main(["verify-audit", str(log)]) == 1
    assert capsys.readouterr().out == (
        f"line 2 (chain {chain_id}): event 1 is missing before seq 2\n"
        "1 problem in 2 events across 1 chain\n"
    )


def test_verify_audit_rejects_a_missing_file(tmp_path, capsys):
    with pytest.raises(SystemExit) as exit_info:
        cli.main(["verify-audit", str(tmp_path / "nope.jsonl")])
    assert exit_info.value.code == 2
    assert "nope.jsonl" in capsys.readouterr().err


def test_verify_audit_against_the_dashboard(tmp_path, capsys, monkeypatch):
    from yoake import dashboard

    log = _chained_log(tmp_path / "audit.jsonl", 3)
    lines = log.read_text().splitlines(keepends=True)
    chain_id = json.loads(lines[0])["chain_id"]
    log.write_text(lines[0])  # cut seqs 1-2 off the end
    fetched: list[tuple[str, str, str]] = []

    def fake_fetch(base_url: str, api_key: str, chain: str) -> dict[int, str]:
        fetched.append((base_url, api_key, chain))
        return {0: json.loads(lines[0])["hash"], 1: "h1", 2: "h2"}

    monkeypatch.setattr(dashboard, "fetch_chain_hashes", fake_fetch)
    monkeypatch.setenv("YOAKE_DASHBOARD_API_KEY", "key")

    assert cli.main(["verify-audit", str(log), "--dashboard-url", "http://dash"]) == 1
    assert fetched == [("http://dash", "key", chain_id)]
    assert capsys.readouterr().out == (
        f"line 1 (chain {chain_id}): the log ends at seq 0 but the dashboard has events "
        "up to seq 2: events were cut from the end\n"
        "1 problem in 1 event across 1 chain\n"
    )


def test_verify_audit_warnings_dont_fail(tmp_path, capsys, monkeypatch):
    from yoake import dashboard

    log = _chained_log(tmp_path / "audit.jsonl", 1)
    chain_id = json.loads(log.read_text())["chain_id"]
    monkeypatch.setattr(dashboard, "fetch_chain_hashes", lambda *_: {})
    monkeypatch.setenv("YOAKE_DASHBOARD_API_KEY", "key")

    assert cli.main(["verify-audit", str(log), "--dashboard-url", "http://dash"]) == 0
    assert capsys.readouterr().out == (
        f"warning: line 1 (chain {chain_id}): the dashboard has no events from this chain\n"
        "no problems in 1 event across 1 chain\n"
    )


def test_verify_audit_against_the_dashboard_needs_the_api_key(tmp_path, capsys, monkeypatch):
    log = _chained_log(tmp_path / "audit.jsonl", 1)
    monkeypatch.delenv("YOAKE_DASHBOARD_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["verify-audit", str(log), "--dashboard-url", "http://dash"])
    assert "YOAKE_DASHBOARD_API_KEY" in capsys.readouterr().err


def test_digest_prints_what_was_stopped(tmp_path, capsys):
    log = tmp_path / "audit.jsonl"
    audit = AuditLogger(log_path=str(log))
    audit.record("read_file", {}, "allowed", "")
    audit.record("drop_table", {"table": "users"}, "blocked", "never in prod")

    assert cli.main(["digest", str(log)]) == 0
    out = capsys.readouterr().out
    assert "Needs your attention (1)" in out
    assert "drop_table" in out
    assert "2 tool calls in 1 session" in out


def test_digest_since_leaves_out_older_events(tmp_path, capsys):
    log = tmp_path / "audit.jsonl"
    AuditLogger(log_path=str(log)).record("drop_table", {}, "blocked", "no")
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    lines[0]["timestamp"] -= 3 * 3600
    log.write_text(json.dumps(lines[0]) + "\n")

    assert cli.main(["digest", str(log), "--since", "2h"]) == 0
    assert "No tool calls in this period." in capsys.readouterr().out
    assert cli.main(["digest", str(log), "--since", "1d"]) == 0
    assert "drop_table" in capsys.readouterr().out


def test_digest_html_writes_a_page(tmp_path, capsys):
    log = tmp_path / "audit.jsonl"
    AuditLogger(log_path=str(log)).record("drop_table", {}, "blocked", "no")
    page = tmp_path / "report.html"

    assert cli.main(["digest", str(log), "--html", str(page)]) == 0
    assert capsys.readouterr().out == f"wrote {page}\n"
    assert "drop_table" in page.read_text()


@pytest.mark.parametrize("bad", ["soon", "10", "h", "5w"])
def test_digest_rejects_a_bad_since(tmp_path, capsys, bad):
    with pytest.raises(SystemExit):
        cli.main(["digest", str(tmp_path / "a.jsonl"), "--since", bad])
    assert "isn't a duration" in capsys.readouterr().err


def test_digest_of_a_missing_log_is_an_error(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["digest", str(tmp_path / "nope.jsonl")])
    assert "nope.jsonl" in capsys.readouterr().err


class FakeSlack:
    """Stands in for slack_sdk.WebClient: `WebClient(token=...)` returns this."""

    def __init__(self) -> None:
        self.posted: list[dict[str, Any]] = []
        self.error: str | None = None

    def client(self, token: str) -> "FakeSlack":
        assert token == "xoxb-fake"
        return self

    def chat_postMessage(self, **kwargs: Any) -> dict[str, Any]:
        if self.error:
            from slack_sdk.errors import SlackApiError

            raise SlackApiError("refused", {"ok": False, "error": self.error})
        self.posted.append(kwargs)
        return {"ok": True}


@pytest.fixture
def fake_slack(monkeypatch) -> FakeSlack:
    slack_sdk = pytest.importorskip("slack_sdk")
    fake = FakeSlack()
    monkeypatch.setattr(slack_sdk, "WebClient", fake.client)
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-fake")
    return fake


def test_digest_posts_to_slack(tmp_path, capsys, fake_slack):
    log = tmp_path / "audit.jsonl"
    AuditLogger(log_path=str(log)).record("drop_table", {"table": "users"}, "blocked", "no")

    assert cli.main(["digest", str(log), "--slack-channel", "C0123"]) == 0
    assert capsys.readouterr().out == "posted to C0123\n"
    [message] = fake_slack.posted
    assert message["channel"] == "C0123"
    assert message["text"] == "yoake digest: 1 tool call in 1 session, 1 to look at"
    assert any("drop_table" in json.dumps(block) for block in message["blocks"])


def test_digest_to_slack_needs_the_token(tmp_path, capsys, fake_slack, monkeypatch):
    log = tmp_path / "audit.jsonl"
    AuditLogger(log_path=str(log)).record("read_file", {}, "allowed", "")
    monkeypatch.delenv("SLACK_BOT_TOKEN")
    with pytest.raises(SystemExit):
        cli.main(["digest", str(log), "--slack-channel", "C0123"])
    assert "$SLACK_BOT_TOKEN isn't set" in capsys.readouterr().err


def test_digest_reports_what_slack_refused(tmp_path, capsys, fake_slack):
    log = tmp_path / "audit.jsonl"
    AuditLogger(log_path=str(log)).record("read_file", {}, "allowed", "")
    fake_slack.error = "not_in_channel"
    with pytest.raises(SystemExit):
        cli.main(["digest", str(log), "--slack-channel", "C0123"])
    assert "Slack didn't take the digest: not_in_channel" in capsys.readouterr().err


def test_digest_goes_to_one_place(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["digest", "--html", str(tmp_path / "r.html"), "--slack-channel", "C0123"])
    assert "not allowed with argument" in capsys.readouterr().err
