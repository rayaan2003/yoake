"""Ask named people in Slack before an agent's tool runs, and keep a record.

The tool here is a stand-in that "sends" email by printing it, so nothing
leaves your machine; put your own tool in its place and the yoake parts
stay the same. Slack setup is in the README ("Set up Slack").

    export SLACK_BOT_TOKEN=xoxb-...
    python examples/slack_approval.py --channel C0123ABC --approver U024BE7LH

It asks three times. React with ✅ to the first, ❌ to the second, and
leave the third alone until it times out. Then it prints what the audit
log recorded for each.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from yoake import AuditLogger, guard
from yoake.approval import ApprovalHandler
from yoake.approval.slack import SlackApprovalHandler
from yoake.config import policy_from_yaml_string
from yoake.guard import BlockedByPolicy

POLICY = """
rules:
  - tool: send_email
    action: approve
    reason: outbound email needs a person
"""

EMAILS = [
    ("1 of 3: react ✅ to approve it", {"to": "ana@example.com", "subject": "Your refund"}),
    ("2 of 3: react ❌ to reject it", {"to": "bo@example.com", "subject": "Account closed"}),
    ("3 of 3: don't react, let it time out", {"to": "cy@example.com", "subject": "Invoice"}),
]


def send_email(to: str, subject: str) -> str:
    print(f"  [mock] sent to {to}: {subject}")
    return "sent"


def run(approval_handler: ApprovalHandler, log_path: Path) -> list[str]:
    """Send each example email through yoake; returns "sent" or "not sent"
    for each, and prints what the audit log recorded."""
    audit = AuditLogger(log_path=str(log_path))
    send = guard(
        send_email,
        policy=policy_from_yaml_string(POLICY),
        audit=audit,
        approval_handler=approval_handler,
    )
    outcomes = []
    for hint, email in EMAILS:
        print(f"\nAsked Slack about email {hint}")
        try:
            send(**email)
            outcomes.append("sent")
        except BlockedByPolicy as e:
            print(f"  not sent: {e.reason}")
            outcomes.append("not sent")

    print("\nWhat the audit log recorded:")
    for line in log_path.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event["session_id"] != audit.session_id:
            continue
        who = event["approver"] or ("no answer" if event["action"] == "denied" else "")
        print(f"  call {event['call_id'][:8]}  {event['action']:<9}  {who}")
    return outcomes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--channel", required=True, help="Slack channel id, e.g. C0123ABC")
    parser.add_argument(
        "--approver",
        action="append",
        required=True,
        metavar="USER_ID",
        help="Slack member id allowed to decide; repeat for several",
    )
    parser.add_argument(
        "--timeout", type=float, default=60, help="seconds to wait for a decision (default 60)"
    )
    parser.add_argument("--log", type=Path, default=Path("slack_example_audit.jsonl"))
    args = parser.parse_args()

    token = os.environ.get("SLACK_BOT_TOKEN")
    if not token:
        print("Set SLACK_BOT_TOKEN to your bot's xoxb- token first.", file=sys.stderr)
        return 2
    handler = SlackApprovalHandler(
        token, args.channel, approvers=args.approver, timeout=args.timeout, poll_interval=2
    )
    run(handler, args.log)
    print(f"\nThe full log is in {args.log}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
