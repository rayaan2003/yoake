import pytest

from yoake import Action, AuditLogger, Breaker, PolicyEngine, Rule, guard
from yoake.approval import AutoDenyHandler
from yoake.config import PolicyConfigError, policy_from_yaml_string
from yoake.guard import BlockedByPolicy
from yoake.stop import current_stop, resume, stop


def flaky(fail: bool = False, refuse: bool = False) -> str:
    if fail:
        raise RuntimeError("boom")
    return "ok"


REFUSE = Rule("flaky", Action.BLOCK, condition=lambda a: a.get("refuse", False), reason="no")


def _guarded(policy: PolicyEngine):
    policy.rules.insert(0, REFUSE)
    return guard(flaky, policy=policy, audit=AuditLogger(sink=lambda e: None))


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("yoake.breaker.time.monotonic", lambda: now[0])
    return now


def _trouble(call, times: int) -> None:
    for _ in range(times):
        with pytest.raises(BlockedByPolicy):
            call(refuse=True)


def test_trips_after_enough_blocked_calls_and_stays_tripped(clock):
    policy = PolicyEngine(breaker=Breaker(trip_after=3, within=600))
    call = _guarded(policy)

    _trouble(call, 2)
    assert current_stop() is None
    _trouble(call, 1)
    stopped = current_stop()
    assert stopped is not None
    assert (stopped.by, stopped.reason) == ("breaker", "3 blocked or denied calls in 10m")

    with pytest.raises(BlockedByPolicy, match="stopped: 3 blocked or denied calls"):
        call()
    assert current_stop() == stopped, "calls blocked by the stop mustn't trip it again"

    resume()
    assert call() == "ok"


def test_calls_that_ran_and_failed_dont_count(clock):
    """Failing and retrying is how an agent debugs."""
    call = _guarded(PolicyEngine(breaker=Breaker(trip_after=2, within=600)))
    for _ in range(5):
        with pytest.raises(RuntimeError, match="boom"):
            call(fail=True)
    assert current_stop() is None


def test_denied_calls_count_too(clock):
    policy = PolicyEngine(
        rules=[
            Rule("*", Action.BLOCK, condition=lambda a: a["fail"] == "block"),
            Rule("*", Action.APPROVE, condition=lambda a: a["fail"] == "ask"),
        ],
        breaker=Breaker(trip_after=2, within=600),
    )
    call = guard(
        flaky,
        policy=policy,
        audit=AuditLogger(sink=lambda e: None),
        approval_handler=AutoDenyHandler(),
    )
    for kind in ("block", "ask"):
        with pytest.raises(BlockedByPolicy):
            call(fail=kind)
    assert current_stop() is not None


def test_old_trouble_leaves_the_window(clock):
    policy = PolicyEngine(breaker=Breaker(trip_after=3, within=600))
    call = _guarded(policy)
    _trouble(call, 2)
    clock[0] += 601
    _trouble(call, 2)
    assert current_stop() is None


def test_counts_across_every_audit_logger_using_the_policy(clock):
    policy = PolicyEngine(breaker=Breaker(trip_after=2, within=600))
    first = _guarded(policy)
    second = _guarded(policy)
    _trouble(first, 1)
    _trouble(second, 1)
    assert current_stop() is not None


def test_a_manual_stop_isnt_replaced_by_the_breaker(clock):
    policy = PolicyEngine(breaker=Breaker(trip_after=1, within=600))
    call = _guarded(policy)
    stop("by hand", by="yoake stop", at=1.0)
    _trouble(call, 3)
    assert current_stop().reason == "by hand"


def test_shadow_mode_turns_the_breaker_off(clock):
    policy = PolicyEngine(breaker=Breaker(trip_after=1, within=600), shadow=True)
    call = _guarded(policy)
    for _ in range(3):
        assert call(refuse=True) == "ok"  # would_block, not enforced
    assert current_stop() is None


def test_a_stop_file_it_cant_write_is_logged_and_the_call_stays_blocked(
    clock, stop_file, caplog
):
    stop_file.parent.write_text("a file where the directory should be")
    policy = PolicyEngine(breaker=Breaker(trip_after=1, within=600))
    call = _guarded(policy)
    with pytest.raises(BlockedByPolicy, match="no"):
        call(refuse=True)
    assert "couldn't write the stop file" in caplog.text


def test_breaker_from_yaml():
    policy = policy_from_yaml_string("breaker:\n  trip_after: 5\n  within: 10m\n")
    assert policy.breaker is not None
    assert (policy.breaker.trip_after, policy.breaker.within) == (5, 600)
    assert policy_from_yaml_string("rules: []\n").breaker is None


@pytest.mark.parametrize(
    ("breaker", "error"),
    [
        ("within: 10m", "missing required field: 'trip_after'"),
        ("trip_after: 5", "missing required field: 'within'"),
        ("trip_after: 5\n  within: soon", "isn't a duration"),
        ("trip_after: 2.5\n  within: 10m", "whole number"),
        ("trip_after: 0\n  within: 10m", "trip_after >= 1"),
    ],
)
def test_bad_breakers_are_config_errors(breaker, error):
    with pytest.raises(PolicyConfigError, match=error):
        policy_from_yaml_string(f"breaker:\n  {breaker}\n")
