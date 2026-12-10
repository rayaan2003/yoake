"""The `yoake` command."""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
import os
import shlex
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from yoake.approval import ApprovalHandler, AutoDenyHandler
from yoake.audit import AuditLogger, Sink, jsonl_sink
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
    _add_enforcement_options(
        proxy,
        policy_help="YAML policy file",
        approvals=["deny", "slack", "dashboard"],
        default_approval="deny",
        approval_help=(
            "who decides `approve` rules (default: deny them). The terminal can't "
            "prompt here: stdin is the MCP connection."
        ),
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

    hook = commands.add_parser(
        "hook",
        help="handle one hook event from an agent (`yoake install` sets this up)",
        description=(
            "Read a hook event on stdin, check or record the tool call, and answer "
            "on stdout. Claude Code runs this; you don't need to."
        ),
    )
    hook.add_argument("agent", choices=["claude-code"])
    _add_enforcement_options(hook, **_HOOK_OPTIONS)

    install = commands.add_parser(
        "install",
        help="put every tool call an agent makes through yoake",
        description=(
            "Add yoake to Claude Code's hooks, so every tool call (Bash, file edits, "
            "MCP tools, ...) is checked against the policy and recorded. Running it "
            "again replaces yoake's hooks with the new options."
        ),
        epilog="example: yoake install claude-code --policy ~/.yoake/policy.yaml",
    )
    install.add_argument("agent", choices=["claude-code"])
    install.add_argument("--scope", **_SCOPE)
    _add_enforcement_options(install, **_HOOK_OPTIONS)

    uninstall = commands.add_parser(
        "uninstall",
        help="take yoake back out of an agent's hooks",
        description="Remove yoake's hooks from Claude Code's settings, and nothing else.",
    )
    uninstall.add_argument("agent", choices=["claude-code"])
    uninstall.add_argument("--scope", **_SCOPE)

    args = parser.parse_args(argv)
    if args.command == "hook":
        return _hook(args)
    if args.command == "install":
        return _install(parser, args)
    if args.command == "uninstall":
        return _uninstall(parser, args.scope)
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
        audit = AuditLogger(sink=_sink(args))
        handler = _approval_handler(args)
    except (PolicyConfigError, OSError, ValueError, ImportError) as e:
        parser.error(str(e))

    from yoake.mcp_proxy import run_proxy

    return asyncio.run(run_proxy(server, policy=policy, audit=audit, approval_handler=handler))


_HOOK_OPTIONS: dict[str, Any] = {
    "policy_help": (
        "YAML policy file (default: ~/.yoake/policy.yaml if there is one; with no "
        "policy every call is allowed and recorded)"
    ),
    "approvals": ["ask", "deny", "slack", "dashboard"],
    "default_approval": "ask",
    "approval_help": "who decides `approve` rules (default: ask in Claude Code's own prompt)",
}

_SCOPE: dict[str, Any] = {
    "choices": ["user", "local"],
    "default": "user",
    "help": (
        "user: every project, in ~/.claude/settings.json (default). local: this "
        "project, for you only, in .claude/settings.local.json"
    ),
}


def _add_enforcement_options(
    parser: argparse.ArgumentParser,
    *,
    policy_help: str,
    approvals: list[str],
    default_approval: str,
    approval_help: str,
) -> None:
    parser.add_argument("--policy", type=Path, help=policy_help)
    parser.add_argument(
        "--audit-log",
        type=Path,
        default=DEFAULT_AUDIT_LOG,
        help="JSONL audit log (default: ~/.yoake/audit.jsonl)",
    )
    parser.add_argument(
        "--dashboard-url",
        help=(
            "send audit events to this dashboard instead of --audit-log, and load the "
            "policy from it when --policy is omitted. API key: $YOAKE_DASHBOARD_API_KEY"
        ),
    )
    parser.add_argument(
        "--approval", choices=approvals, default=default_approval, help=approval_help
    )
    parser.add_argument("--slack-channel", help="channel for --approval slack ($SLACK_BOT_TOKEN)")
    parser.add_argument(
        "--slack-approver",
        action="append",
        metavar="USER_ID",
        help="Slack user id allowed to decide; repeat for several (default: anyone)",
    )
    parser.add_argument(
        "--redact-approval-args",
        action="store_true",
        help="mask PII/secrets in the args shown to Slack or dashboard reviewers",
    )


def _hook(args: argparse.Namespace) -> int:
    from yoake.integrations.claude_code import deny, handle_hook

    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            raise ValueError("not a JSON object")
    except ValueError as e:
        # Exit 2 is how a hook blocks a tool call without answering in JSON.
        print(f"yoake: can't read the hook event: {e}", file=sys.stderr)
        return 2
    try:
        output = handle_hook(
            event,
            policy=_policy(args, fall_back=True),
            sink=_sink(args),
            approval_handler=None if args.approval == "ask" else _approval_handler(args),
            state_dir=Path.home() / ".yoake" / "claude-code",
        )
    # Whatever went wrong, a tool call yoake couldn't check mustn't run.
    except Exception as e:
        if event.get("hook_event_name") != "PreToolUse":
            print(f"yoake: {type(e).__name__}: {e}", file=sys.stderr)
            return 1
        output = deny(f"yoake couldn't check this call, so it's blocked: {e}")
    print(json.dumps(output))
    return 0


def _install(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    from yoake.integrations.claude_code_settings import (
        install,
        settings_path,
        write_starter_policy,
    )

    default = _default_policy()
    try:
        _check_approval_options(args)
        if args.policy:
            load_policy_from_yaml(args.policy)
        path = settings_path(args.scope, Path.cwd())
        # Long enough for a Slack or dashboard reviewer, who has 5 minutes
        # by default; otherwise short, so a stuck hook doesn't stall the session.
        timeout = 600 if args.approval in ("slack", "dashboard") else 30
        install(path, shlex.join(_hook_argv(args)), timeout)
        wrote_starter = not (args.policy or args.dashboard_url) and write_starter_policy(default)
    except (PolicyConfigError, OSError, ValueError) as e:
        parser.error(str(e))

    print(f"Added yoake's hooks to {path}.")
    print("Every tool call in new Claude Code sessions now goes through yoake.")
    if wrote_starter:
        print(f"Wrote a starter policy to {default}:")
        print("  blocks:  force-pushes to main/master, rm -rf on / or your home folder")
        print("  watches: secrets files, curl | sh, publishes and deploys")
        print("           (logged as what it would have done; edit the file to enforce)")
    elif args.dashboard_url:
        print(f"  policy:    {args.policy or 'from the dashboard'}")
    else:
        print(f"  policy:    {args.policy or default}")
    print(f"  audit log: {args.dashboard_url or args.audit_log}")
    print("See what happened with `yoake digest`; undo with `yoake uninstall claude-code`.")
    return 0


def _hook_argv(args: argparse.Namespace) -> list[str]:
    # The interpreter yoake is installed in, so the hook doesn't depend on
    # which `yoake` is first on Claude Code's PATH, or on any being there.
    argv = [sys.executable, "-m", "yoake", "hook", "claude-code"]
    if args.policy:
        argv += ["--policy", str(args.policy.resolve())]
    if args.audit_log != DEFAULT_AUDIT_LOG:
        argv += ["--audit-log", str(args.audit_log.resolve())]
    if args.dashboard_url:
        argv += ["--dashboard-url", args.dashboard_url]
    if args.approval != "ask":
        argv += ["--approval", args.approval]
    if args.slack_channel:
        argv += ["--slack-channel", args.slack_channel]
    for user in args.slack_approver or []:
        argv += ["--slack-approver", user]
    if args.redact_approval_args:
        argv.append("--redact-approval-args")
    return argv


def _uninstall(parser: argparse.ArgumentParser, scope: str) -> int:
    from yoake.integrations.claude_code_settings import settings_path, uninstall

    path = settings_path(scope, Path.cwd())
    try:
        removed = uninstall(path)
    except (OSError, ValueError) as e:
        parser.error(str(e))
    print(f"Removed yoake's hooks from {path}." if removed else f"No yoake hooks in {path}.")
    return 0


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
    from yoake.stop import current_stop

    now = time.time()
    stopped = current_stop()
    try:
        digest = summarize(read_events(log), now - since, now)
        integrity = verify_audit_log(log)
        if html:
            html.write_text(render_html(digest, integrity, stopped), encoding="utf-8")
        if slack_channel:
            _post_to_slack(slack_channel, render_slack(digest, integrity, stopped))
    except (OSError, ValueError, ImportError) as e:
        parser.error(str(e))
    if html:
        print(f"wrote {html}")
    elif slack_channel:
        print(f"posted to {slack_channel}")
    else:
        print(render_text(digest, integrity, stopped), end="")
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


def _policy(args: argparse.Namespace, *, fall_back: bool = False) -> PolicyEngine:
    if args.policy:
        return load_policy_from_yaml(args.policy)
    if args.dashboard_url:
        from yoake.dashboard import load_policy_from_dashboard

        return load_policy_from_dashboard(args.dashboard_url, _env("YOAKE_DASHBOARD_API_KEY"))
    if fall_back:
        default = _default_policy()
        return load_policy_from_yaml(default) if default.exists() else PolicyEngine()
    raise ValueError("give a policy: --policy FILE, or --dashboard-url to use the dashboard's")


def _default_policy() -> Path:
    return Path.home() / ".yoake" / "policy.yaml"


def _sink(args: argparse.Namespace) -> Sink:
    if args.dashboard_url:
        from yoake.dashboard import dashboard_audit_sink

        return dashboard_audit_sink(args.dashboard_url, _env("YOAKE_DASHBOARD_API_KEY"))
    args.audit_log.parent.mkdir(parents=True, exist_ok=True)
    return jsonl_sink(args.audit_log)


def _check_approval_options(args: argparse.Namespace) -> None:
    if args.approval == "slack" and not args.slack_channel:
        raise ValueError("--approval slack needs --slack-channel")
    if args.approval == "dashboard" and not args.dashboard_url:
        raise ValueError("--approval dashboard needs --dashboard-url")


def _approval_handler(args: argparse.Namespace) -> ApprovalHandler:
    _check_approval_options(args)
    if args.approval == "slack":
        from yoake.approval.slack import SlackApprovalHandler

        return SlackApprovalHandler(
            _env("SLACK_BOT_TOKEN"),
            args.slack_channel,
            approvers=args.slack_approver,
            redact_args=args.redact_approval_args,
        )
    if args.approval == "dashboard":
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

