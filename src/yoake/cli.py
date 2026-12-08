"""The `yoake` command."""

from __future__ import annotations

import argparse
import asyncio
import functools
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from yoake.approval import ApprovalHandler, AutoDenyHandler
from yoake.audit import AuditLogger
from yoake.audit_chain import ChainFinding, verify_audit_log
from yoake.config import PolicyConfigError, load_policy_from_yaml
from yoake.policy import PolicyEngine

DEFAULT_AUDIT_LOG = Path.home() / ".yoake" / "audit.jsonl"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="yoake")
    commands = parser.add_subparsers(dest="command", required=True)
    proxy = commands.add_parser(
        "mcp-proxy",
        help="enforce a policy on an MCP server's tool calls",
        description=(
            "Start an MCP server and relay between it and the MCP client on "
            "stdin/stdout, checking every tools/call against the policy."
        ),
        epilog="example: yoake mcp-proxy --policy policy.yaml -- npx -y some-mcp-server",
    )
    proxy.add_argument("--policy", type=Path, help="YAML policy file")
    proxy.add_argument(
        "--audit-log",
        type=Path,
        default=DEFAULT_AUDIT_LOG,
        help="JSONL audit log (default: ~/.yoake/audit.jsonl)",
    )
    proxy.add_argument(
        "--dashboard-url",
        help=(
            "send audit events to this dashboard instead of --audit-log, and load the "
            "policy from it when --policy is omitted. API key: $YOAKE_DASHBOARD_API_KEY"
        ),
    )
    proxy.add_argument(
        "--approval",
        choices=["deny", "slack", "dashboard"],
        default="deny",
        help=(
            "who decides `approve` rules (default: deny them). The terminal can't "
            "prompt here: stdin is the MCP connection."
        ),
    )
    proxy.add_argument("--slack-channel", help="channel for --approval slack ($SLACK_BOT_TOKEN)")
    proxy.add_argument(
        "--slack-approver",
        action="append",
        metavar="USER_ID",
        help="Slack user id allowed to decide; repeat for several (default: anyone)",
    )
    proxy.add_argument(
        "--redact-approval-args",
        action="store_true",
        help="mask PII/secrets in the args shown to Slack or dashboard reviewers",
    )
    proxy.add_argument("server", nargs=argparse.REMAINDER, help="-- then the MCP server command")

    verify = commands.add_parser(
        "verify-audit",
        help="check a JSONL audit log's hash chains for edited or missing events",
        description=(
            "Exit 1 if any event was edited, removed or reordered. Events cut "
            "from the end of a chain, or rewritten with their hashes recomputed, "
            "are only caught with --dashboard-url."
        ),
    )
    verify.add_argument(
        "log",
        type=Path,
        nargs="?",
        default=DEFAULT_AUDIT_LOG,
        help="audit log (default: ~/.yoake/audit.jsonl)",
    )
    verify.add_argument(
        "--dashboard-url",
        help=(
            "also compare with the dashboard's copy of each chain, which catches "
            "rewritten events and a cut-off end. API key: $YOAKE_DASHBOARD_API_KEY"
        ),
    )

    digest = commands.add_parser(
        "digest",
        help="what the agents behind an audit log did, and what was stopped",
        description=(
            "Summarise an audit log: blocked, denied and failed calls first, then "
            "the totals. It reports what was recorded at each tool call, not what "
            "the agent says it did."
        ),
    )
    digest.add_argument(
        "log",
        type=Path,
        nargs="?",
        default=DEFAULT_AUDIT_LOG,
        help="audit log (default: ~/.yoake/audit.jsonl)",
    )
    digest.add_argument(
        "--since",
        type=_duration,
        default="24h",
        metavar="AGE",
        help="how far back to look, e.g. 30m, 8h, 2d (default: 24h)",
    )
    output = digest.add_mutually_exclusive_group()
    output.add_argument(
        "--html",
        type=Path,
        metavar="FILE",
        help="write a self-contained HTML page here instead of printing",
    )
    output.add_argument(
        "--slack-channel",
        metavar="CHANNEL",
        help="post to this Slack channel instead of printing ($SLACK_BOT_TOKEN)",
    )

    stop = commands.add_parser(
        "stop",
        help="block every tool call yoake guards on this machine, until `yoake resume`",
        description=(
            "Write the stop file ($YOAKE_STOP_FILE, default ~/.yoake/STOP). While it "
            "exists every agent and MCP proxy using yoake blocks every tool call, "
            "giving the reason. The agents keep running; they just can't act."
        ),
    )
    stop.add_argument("reason", nargs="?", default="", help="shown with every blocked call")
    commands.add_parser(
        "resume",
        help="let tool calls run again after `yoake stop` or the breaker",
        description="Remove the stop file.",
    )

    args = parser.parse_args(argv)
    if args.command == "stop":
        return _stop(parser, args.reason)
    if args.command == "resume":
        return _resume(parser)
    if args.command == "verify-audit":
        return _verify_audit(parser, args.log, args.dashboard_url)
    if args.command == "digest":
        return _digest(parser, args.log, args.since, args.html, args.slack_channel)

    server = args.server[1:] if args.server[:1] == ["--"] else args.server
    if not server:
        parser.error("give the MCP server command after --")

    try:
        policy = _policy(args)
        audit = _audit(args)
        handler = _approval_handler(args)
    except (PolicyConfigError, OSError, ValueError, ImportError) as e:
        parser.error(str(e))

    from yoake.mcp_proxy import run_proxy

    return asyncio.run(run_proxy(server, policy=policy, audit=audit, approval_handler=handler))


def _verify_audit(parser: argparse.ArgumentParser, log: Path, dashboard_url: str | None) -> int:
    against = None
    try:
        if dashboard_url:
            from yoake.dashboard import fetch_chain_hashes

            api_key = _env("YOAKE_DASHBOARD_API_KEY")
            against = functools.partial(fetch_chain_hashes, dashboard_url, api_key)
        report = verify_audit_log(log, against)
    except (OSError, ValueError) as e:
        parser.error(str(e))
    for finding in report.breaks:
        print(_finding(finding))
    for finding in report.warnings:
        print(f"warning: {_finding(finding)}")
    problems = _count(len(report.breaks), "problem").replace("0 problems", "no problems")
    print(
        f"{problems} in {_count(report.events, 'event')} "
        f"across {_count(report.chains, 'chain')}"
    )
    if report.unchained:
        print(
            f"{_count(report.unchained, 'event')} with no hash "
            "(written before yoake chained events)"
        )
    return 1 if report.breaks else 0


def _duration(text: str) -> float:
    from yoake.limits import parse_duration

    try:
        return parse_duration(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _digest(
    parser: argparse.ArgumentParser,
    log: Path,
    since: float,
    html: Path | None,
    slack_channel: str | None,
) -> int:
    from yoake.digest import read_events, summarize
    from yoake.digest_render import render_html, render_slack, render_text

    now = time.time()
    try:
        digest = summarize(read_events(log), now - since, now)
        integrity = verify_audit_log(log)
        if html:
            html.write_text(render_html(digest, integrity), encoding="utf-8")
        if slack_channel:
            _post_to_slack(slack_channel, render_slack(digest, integrity))
    except (OSError, ValueError, ImportError) as e:
        parser.error(str(e))
    if html:
        print(f"wrote {html}")
    elif slack_channel:
        print(f"posted to {slack_channel}")
    else:
        print(render_text(digest, integrity), end="")
    return 0


def _post_to_slack(channel: str, message: dict[str, Any]) -> None:
    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError
    except ImportError as e:
        raise ImportError("--slack-channel needs slack_sdk: pip install yoake[slack]") from e
    client = WebClient(token=_env("SLACK_BOT_TOKEN"))
    try:
        client.chat_postMessage(channel=channel, **message)
    except SlackApiError as e:
        raise ValueError(f"Slack didn't take the digest: {e.response['error']}") from e


def _stop(parser: argparse.ArgumentParser, reason: str) -> int:
    from yoake.stop import current_stop, stop

    if (already := current_stop()) is not None:
        print(f"already {already.describe()}")
        return 0
    try:
        stopped = stop(reason, by="yoake stop", at=time.time())
    except OSError as e:
        parser.error(str(e))
    print(f"{stopped.describe()}. Every tool call yoake guards is blocked until `yoake resume`.")
    return 0


def _resume(parser: argparse.ArgumentParser) -> int:
    from yoake.stop import resume

    try:
        previous = resume()
    except OSError as e:
        parser.error(str(e))
    print(f"resumed; was {previous.describe()}" if previous else "wasn't stopped")
    return 0


def _finding(finding: ChainFinding) -> str:
    chain = f" (chain {finding.chain_id})" if finding.chain_id else ""
    return f"line {finding.line}{chain}: {finding.problem}"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _policy(args: argparse.Namespace) -> PolicyEngine:
    if args.policy:
        return load_policy_from_yaml(args.policy)
    if args.dashboard_url:
        from yoake.dashboard import load_policy_from_dashboard

        return load_policy_from_dashboard(args.dashboard_url, _env("YOAKE_DASHBOARD_API_KEY"))
    raise ValueError("give a policy: --policy FILE, or --dashboard-url to use the dashboard's")


def _audit(args: argparse.Namespace) -> AuditLogger:
    if args.dashboard_url:
        from yoake.dashboard import dashboard_audit_sink

        sink = dashboard_audit_sink(args.dashboard_url, _env("YOAKE_DASHBOARD_API_KEY"))
        return AuditLogger(sink=sink)
    args.audit_log.parent.mkdir(parents=True, exist_ok=True)
    return AuditLogger(log_path=str(args.audit_log))


def _approval_handler(args: argparse.Namespace) -> ApprovalHandler:
    if args.approval == "slack":
        if not args.slack_channel:
            raise ValueError("--approval slack needs --slack-channel")
        from yoake.approval.slack import SlackApprovalHandler

        return SlackApprovalHandler(
            _env("SLACK_BOT_TOKEN"),
            args.slack_channel,
            approvers=args.slack_approver,
            redact_args=args.redact_approval_args,
        )
    if args.approval == "dashboard":
        if not args.dashboard_url:
            raise ValueError("--approval dashboard needs --dashboard-url")
        from yoake.dashboard import DashboardApprovalHandler

        return DashboardApprovalHandler(
            args.dashboard_url,
            _env("YOAKE_DASHBOARD_API_KEY"),
            redact_args=args.redact_approval_args,
        )
    return AutoDenyHandler()


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"${name} isn't set")
    return value

