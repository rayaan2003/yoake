"""Claude Code integration: `yoake hook claude-code` is the command Claude
Code runs for its PreToolUse, PostToolUse, PostToolUseFailure and
SessionEnd hooks. `yoake install claude-code` adds them to its settings
(see yoake.integrations.claude_code_settings).

Claude Code starts a new process for every hook call, so what yoake keeps
in memory elsewhere (the audit hash chain's position, limit usage, the
breaker's count) lives in a state file per Claude Code session. Claude
Code runs the hooks of parallel tool calls at the same time, so each hook
holds the file's lock while it works. A call waiting on a Slack or
dashboard approval holds up the session's other hooks until it's answered.

Limits and the breaker count per session, as they count per process in
the other integrations.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from yoake.approval import ApprovalDecision, ApprovalHandler
from yoake.audit import AuditLogger, ChainTip, Sink
from yoake.file_lock import locked_file
from yoake.guard import evaluate_call, record_outcome
from yoake.limits import Limit
from yoake.policy import PolicyEngine

DEFAULT_STATE_DIR = Path.home() / ".yoake" / "claude-code"

# Approvals answered in Claude Code's own permission prompt.
_APPROVER = "claude-code"


def handle_hook(
    event: dict[str, Any],
    *,
    policy: PolicyEngine,
    sink: Sink,
    approval_handler: ApprovalHandler | None,
    state_dir: Path = DEFAULT_STATE_DIR,
) -> dict[str, Any]:
    """Handle one hook event from Claude Code and return the JSON output to
    answer it with.

    approval_handler: who decides `approve` rules. None hands them to
    Claude Code's permission prompt, which doesn't tell hooks the answer:
    the call is logged `asked`, then `approved` if it runs, or `denied`
    when the session ends without it having run.
    """
    hook = event["hook_event_name"]
    session_id = str(event["session_id"])
    # Hashed: the id comes from outside and ends up in a file name.
    path = state_dir / f"{hashlib.sha256(session_id.encode()).hexdigest()[:32]}.json"
    with locked_file(path) as f:
        state = _State.read(f)
        audit = AuditLogger(session_id=session_id, sink=sink, chain=state.chain)
        for limit in policy.limits:
            limit.restore_usage(state.limits.get(_limit_key(limit), []))
        if policy.breaker is not None:
            policy.breaker.restore_trouble(state.breaker)
            if not policy.shadow:
                audit.watch(policy.breaker.observe)
        try:
            output = _handle(hook, event, policy, audit, approval_handler, state)
        finally:
            state.chain = audit.chain_tip
            state.limits = {_limit_key(limit): limit.saved_usage() for limit in policy.limits}
            if policy.breaker is not None:
                state.breaker = policy.breaker.saved_trouble()
            state.write(f)
    if hook == "SessionEnd":
        path.unlink(missing_ok=True)
    return output


def deny(reason: str) -> dict[str, Any]:
    return _decision("deny", reason)


def _handle(
    hook: str,
    event: dict[str, Any],
    policy: PolicyEngine,
    audit: AuditLogger,
    approval_handler: ApprovalHandler | None,
    state: _State,
) -> dict[str, Any]:
    if hook == "PreToolUse":
        return _pre_tool_use(event, policy, audit, approval_handler, state)
    if hook in ("PostToolUse", "PostToolUseFailure"):
        tool_name, call_id = event["tool_name"], event["tool_use_id"]
        if (asked := state.asked.pop(call_id, None)) is not None:
            audit.record(
                tool_name,
                _args(event),
                "approved",
                asked["reason"],
                call_id=call_id,
                approver=_APPROVER,
            )
        error = (event.get("error") or "failed") if hook == "PostToolUseFailure" else None
        record_outcome(audit, tool_name, call_id, error)
    elif hook == "SessionEnd":
        # Said no to in the prompt, or refused by Claude Code where it can't
        # prompt (`claude -p`): either way, denied in Claude Code.
        for call_id, asked in state.asked.items():
            audit.record(
                asked["tool"], {}, "denied", asked["reason"], call_id=call_id, approver=_APPROVER
            )
        state.asked.clear()
    return {}


def _pre_tool_use(
    event: dict[str, Any],
    policy: PolicyEngine,
    audit: AuditLogger,
    approval_handler: ApprovalHandler | None,
    state: _State,
) -> dict[str, Any]:
    tool_name, call_id, args = event["tool_name"], event["tool_use_id"], _args(event)
    request, settle = evaluate_call(tool_name, args, policy=policy, audit=audit, call_id=call_id)
    answer: ApprovalDecision | None = None
    if request is not None:
        if approval_handler is None:
            audit.record(tool_name, args, "asked", request.reason, call_id=call_id)
            state.asked[call_id] = {"tool": tool_name, "reason": request.reason}
            return _decision("ask", f"yoake: {request.reason}")
        answer = approval_handler.request_approval(request)
    allowed, reason = settle(answer)
    if allowed:
        # No opinion rather than "allow", which would skip Claude Code's own
        # permission prompt.
        return {}
    return deny(f"Blocked by yoake policy: {reason}")


def _decision(decision: str, reason: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }


def _args(event: dict[str, Any]) -> dict[str, Any]:
    value = event.get("tool_input")
    return value if isinstance(value, dict) else {"input": value}


def _limit_key(limit: Limit) -> str:
    # Limits that match the same calls and count them the same way have the
    # same usage, so they can share one entry. Changing what a limit counts
    # starts its count over.
    return f"{limit.tool_pattern}|{limit.sum_arg or ''}|{limit.per:g}"


@dataclass
class _State:
    chain: ChainTip | None = None
    limits: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    breaker: list[float] = field(default_factory=list)
    # call_id -> {"tool", "reason"} for calls left to Claude Code's prompt.
    asked: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def read(cls, f: BinaryIO) -> _State:
        f.seek(0)
        raw = f.read()
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
            chain = data["chain"]
            return cls(
                chain=ChainTip(**chain) if chain is not None else None,
                limits={
                    key: [(float(when), float(amount)) for when, amount in usage]
                    for key, usage in data["limits"].items()
                },
                breaker=[float(when) for when in data["breaker"]],
                asked={
                    str(call_id): {"tool": str(a["tool"]), "reason": str(a["reason"])}
                    for call_id, a in data["asked"].items()
                },
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            # Left half-written by a hook that was killed. Starting over
            # begins a new hash chain and loses the session's limit and
            # breaker counts, but doesn't stop the session's tool calls.
            return cls()

    def write(self, f: BinaryIO) -> None:
        data = {
            "chain": asdict(self.chain) if self.chain is not None else None,
            "limits": self.limits,
            "breaker": self.breaker,
            "asked": self.asked,
        }
        f.seek(0)
        f.truncate()
        f.write(json.dumps(data).encode("utf-8"))
        f.flush()
