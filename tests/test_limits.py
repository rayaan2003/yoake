import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from yoake import Action, AuditLogger, Limit, PolicyEngine, Rule, guard
from yoake.approval import ApprovalDecision, ApprovalHandler, AutoDenyHandler
from yoake.audit import AuditEvent
from yoake.config import PolicyConfigError, policy_from_yaml_string
from yoake.guard import BlockedByPolicy
from yoake.limits import duration_text, parse_duration, reserve

HOUR = 3600.0


class Approver(ApprovalHandler):
    def __init__(self, approve: bool) -> None:
        self.approve = approve
        self.asked = 0

    def request_approval(self, request):
        self.asked += 1
        return ApprovalDecision(approved=self.approve, approver="test")


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("yoake.limits._clock", lambda: now[0])
    return now


def refund(amount=0):
    return "ok"


def _guarded(policy: PolicyEngine, approver: ApprovalHandler | None = None):
    events: list[AuditEvent] = []
    audit = AuditLogger(sink=events.append)
    wrapped = guard(
        refund, policy=policy, audit=audit, approval_handler=approver or AutoDenyHandler()
    )
    return wrapped, events


def _decisions(events: list[AuditEvent]) -> list[tuple[str, str]]:
    return [(e.action, e.reason) for e in events if e.action not in ("completed", "failed")]


def test_calls_past_the_cap_are_blocked_until_the_window_moves(clock):
    policy = PolicyEngine(limits=[Limit("refund", max=2, per=HOUR)])
    call, events = _guarded(policy)

    call()
    clock[0] += 10
    call()
    with pytest.raises(BlockedByPolicy, match="limit: 2 refund calls per 1h"):
        call()
    assert _decisions(events)[-1] == ("blocked", "limit: 2 refund calls per 1h")

    clock[0] += HOUR - 10
    call()  # the first call has left the window
    with pytest.raises(BlockedByPolicy):
        call()


def test_a_blocked_call_uses_no_budget(clock):
    policy = PolicyEngine(
        rules=[Rule("refund", Action.BLOCK, condition=lambda a: a["amount"] < 0)],
        limits=[Limit("refund", max=1, per=HOUR)],
    )
    call, _ = _guarded(policy)
    for _ in range(3):
        with pytest.raises(BlockedByPolicy):
            call(amount=-1)
    call(amount=5)


def test_sum_arg_adds_up_the_amounts(clock):
    policy = PolicyEngine(limits=[Limit("refund", max=500, per=24 * HOUR, sum_arg="amount")])
    call, _ = _guarded(policy)

    call(amount=300)
    call(amount="200")
    with pytest.raises(BlockedByPolicy, match="limit: 500 amount per 1d across refund calls"):
        call(amount=1)


@pytest.mark.parametrize("amount", [None, "lots", float("nan"), float("inf")])
def test_an_amount_that_cant_be_counted_is_over_the_limit(clock, amount):
    policy = PolicyEngine(limits=[Limit("refund", max=500, per=HOUR, sum_arg="amount")])
    call, _ = _guarded(policy)
    with pytest.raises(BlockedByPolicy, match="amount isn't a number"):
        call(amount=amount)


def test_a_negative_amount_cant_free_up_budget(clock):
    policy = PolicyEngine(limits=[Limit("refund", max=500, per=HOUR, sum_arg="amount")])
    call, _ = _guarded(policy)
    call(amount=-400)
    with pytest.raises(BlockedByPolicy):
        call(amount=200)


def test_over_an_approve_limit_asks_and_approved_calls_count(clock):
    policy = PolicyEngine(limits=[Limit("refund", max=1, per=HOUR, action=Action.APPROVE)])
    approver = Approver(approve=True)
    call, events = _guarded(policy, approver)

    call()
    call()
    call()
    assert approver.asked == 2
    assert [a for a, _ in _decisions(events)] == ["allowed", "approved", "approved"]


def test_a_denied_call_gives_its_budget_back(clock):
    limit = Limit("refund", max=100, per=HOUR, sum_arg="amount", action=Action.APPROVE)
    denier = Approver(approve=False)
    call, _ = _guarded(PolicyEngine(limits=[limit]), denier)

    call(amount=60)
    with pytest.raises(BlockedByPolicy):
        call(amount=60)
    call(amount=40)  # 60 + 40 fits because the denied 60 was returned
    assert denier.asked == 1


def test_a_rule_approval_denied_gives_its_budget_back(clock):
    policy = PolicyEngine(
        rules=[Rule("refund", Action.APPROVE, condition=lambda a: a["amount"] > 50)],
        limits=[Limit("refund", max=1, per=HOUR)],
    )
    call, _ = _guarded(policy, Approver(approve=False))
    with pytest.raises(BlockedByPolicy):
        call(amount=99)
    call(amount=1)


def test_the_strictest_limit_wins(clock):
    policy = PolicyEngine(
        limits=[
            Limit("refund", max=0, per=HOUR, action=Action.APPROVE),
            Limit("*", max=0, per=HOUR, reason="nothing runs"),
        ]
    )
    approver = Approver(approve=True)
    call, _ = _guarded(policy, approver)
    with pytest.raises(BlockedByPolicy, match="nothing runs"):
        call()
    assert approver.asked == 0


def test_a_rule_approval_isnt_skipped_by_a_looser_limit(clock):
    policy = PolicyEngine(
        rules=[Rule("refund", Action.APPROVE, reason="refunds need a human")],
        limits=[Limit("refund", max=0, per=HOUR, action=Action.APPROVE)],
    )
    approver = Approver(approve=True)
    call, events = _guarded(policy, approver)
    call()
    assert _decisions(events) == [("approved", "refunds need a human")]


def test_a_shadow_limit_is_audited_not_enforced(clock):
    policy = PolicyEngine(limits=[Limit("refund", max=1, per=HOUR, shadow=True)])
    call, events = _guarded(policy)
    call()
    call()
    assert _decisions(events) == [
        ("allowed", "no matching rule — default allow"),
        ("would_block", "limit: 1 refund call per 1h"),
        ("allowed", "no matching rule — default allow"),
    ]


def test_shadow_mode_enforces_no_limits(clock):
    policy = PolicyEngine(limits=[Limit("refund", max=0, per=HOUR)], shadow=True)
    call, events = _guarded(policy)
    call()
    assert [a for a, _ in _decisions(events)] == ["would_block", "allowed"]


def test_parallel_calls_cant_all_fit_under_the_cap():
    policy = PolicyEngine(limits=[Limit("refund", max=5, per=HOUR)])
    call, _ = _guarded(policy)

    def attempt(_: int) -> bool:
        try:
            call()
        except BlockedByPolicy:
            return False
        return True

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(attempt, range(64)))
    assert results.count(True) == 5


def test_limits_from_yaml(clock):
    policy = policy_from_yaml_string(
        """
limits:
  - name: email-rate
    tool: "send_*"
    max_calls: 20
    per: 1h
  - tool: refund
    sum_arg: amount
    max: 500
    per: 24h
    action: approve
    reason: refunds over 500 a day need a human
    shadow: true
"""
    )
    email, refunds = policy.limits
    assert (email.tool_pattern, email.max, email.per, email.sum_arg) == ("send_*", 20, HOUR, None)
    assert email.action == Action.BLOCK
    assert email.describe() == "limit email-rate: 20 send_* calls per 1h"
    assert (refunds.sum_arg, refunds.max, refunds.per) == ("amount", 500, 24 * HOUR)
    assert (refunds.action, refunds.shadow) == (Action.APPROVE, True)
    assert refunds.describe() == "refunds over 500 a day need a human"


@pytest.mark.parametrize(
    ("limit", "error"),
    [
        ("tool: x\n    per: 1h", "either max_calls, or sum_arg and max"),
        ("tool: x\n    per: 1h\n    max_calls: 1\n    sum_arg: a", "either max_calls"),
        ("tool: x\n    per: 1h\n    sum_arg: a", "missing required field: 'max'"),
        ("max_calls: 1\n    per: 1h", "missing required field: 'tool'"),
        ("tool: x\n    max_calls: 1\n    per: hourly", "isn't a duration"),
        ("tool: x\n    max_calls: lots\n    per: 1h", "max must be a number"),
        ("tool: x\n    max_calls: 1\n    per: 1h\n    action: allow", "block or approve"),
        ("tool: x\n    max_calls: -1\n    per: 1h", "max >= 0"),
    ],
)
def test_bad_limits_are_config_errors(limit, error):
    with pytest.raises(PolicyConfigError, match=error):
        policy_from_yaml_string(f"limits:\n  - {limit}\n")


def test_durations():
    assert parse_duration("90m") == 5400
    assert parse_duration("1.5h") == 5400
    for bad in ["0h", "-1h", "nanh", "1w", "h", ""]:
        with pytest.raises(ValueError):
            parse_duration(bad)
    assert [duration_text(s) for s in (60, 5400, HOUR, 86400, 172800, 30)] == [
        "1m", "90m", "1h", "1d", "2d", "30s",
    ]


def test_limits_apply_to_async_tools(clock):
    async def send_email(to: str) -> str:
        return "sent"

    policy = PolicyEngine(limits=[Limit("send_email", max=1, per=HOUR)])
    call = guard(send_email, policy=policy, audit=AuditLogger(sink=lambda e: None))

    async def run() -> None:
        await call("a@x.com")
        with pytest.raises(BlockedByPolicy, match="limit: 1 send_email call per 1h"):
            await call("b@x.com")

    asyncio.run(run())


def test_saved_usage_outlives_a_reboot(clock, monkeypatch):
    """Saved with wall-clock times: the monotonic clock starts again from
    zero at boot, and the usage has to carry on from where it was."""
    wall = [50_000.0]
    monkeypatch.setattr("yoake.limits.time.time", lambda: wall[0])
    limit = Limit("send", max=1, per=HOUR)
    reserve([limit], "send", {})
    saved = limit.saved_usage()

    clock[0] = 5.0
    wall[0] += 60
    after_reboot = Limit("send", max=1, per=HOUR)
    after_reboot.restore_usage(saved)
    assert reserve([after_reboot], "send", {}).exceeded is not None

    clock[0] += HOUR
    wall[0] += HOUR
    assert reserve([after_reboot], "send", {}).exceeded is None
