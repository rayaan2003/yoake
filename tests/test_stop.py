import json

import pytest

from yoake import Action, AuditLogger, Limit, PolicyEngine, Rule, cli, guard
from yoake.audit import AuditEvent
from yoake.guard import BlockedByPolicy
from yoake.stop import current_stop, resume, stop

AT = 1765180920.0  # a fixed time keeps the reasons below exact


def send(to: str = "") -> str:
    return "sent"


def _guarded(policy: PolicyEngine):
    events: list[AuditEvent] = []
    return guard(send, policy=policy, audit=AuditLogger(sink=events.append)), events


def test_no_stop_file_means_running(stop_file):
    assert not stop_file.exists()
    assert current_stop() is None
    assert resume() is None


def test_stop_blocks_every_call_until_resumed(stop_file):
    call, events = _guarded(PolicyEngine())
    stopped = stop("refunds look wrong", by="yoake stop", at=AT)
    assert stopped.describe().startswith("stopped: refunds look wrong (yoake stop, ")
    assert current_stop() == stopped

    with pytest.raises(BlockedByPolicy, match="stopped: refunds look wrong"):
        call()
    assert [(e.action, e.reason) for e in events] == [("blocked", stopped.describe())]

    assert resume() == stopped
    assert not stop_file.exists()
    assert call() == "sent"


def test_stop_beats_allow_rules_limits_and_shadow_mode(stop_file):
    policy = PolicyEngine(
        rules=[Rule("*", Action.ALLOW)],
        limits=[Limit("*", max=100, per=60)],
        shadow=True,
    )
    call, events = _guarded(policy)
    stop("", by="yoake stop", at=AT)
    with pytest.raises(BlockedByPolicy):
        call()
    assert [e.action for e in events] == ["blocked"]


def test_a_stop_file_that_isnt_ours_still_stops(stop_file):
    stop_file.parent.mkdir(parents=True)
    stop_file.write_text("")  # `touch ~/.yoake/STOP`
    assert current_stop().describe() == f"stopped ({stop_file})"
    stop_file.write_text(json.dumps(["not", "a", "stop"]))
    assert current_stop() is not None


def test_an_unreadable_stop_file_still_stops(stop_file):
    stop_file.mkdir(parents=True)  # exists, but reading it fails
    assert current_stop().describe() == f"stopped (unreadable {stop_file})"


def test_cli_stop_says_when_it_cant_write_the_file(stop_file, capsys):
    stop_file.parent.write_text("a file where the directory should be")
    assert current_stop() is None
    with pytest.raises(SystemExit):
        cli.main(["stop"])
    assert "yoake-stop" in capsys.readouterr().err


def test_cli_stop_and_resume(stop_file, capsys):
    assert cli.main(["resume"]) == 0
    assert capsys.readouterr().out == "wasn't stopped\n"

    assert cli.main(["stop", "going home"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("stopped: going home (yoake stop, ")
    assert "blocked until `yoake resume`" in out
    assert json.loads(stop_file.read_text())["reason"] == "going home"

    assert cli.main(["stop", "again"]) == 0
    assert capsys.readouterr().out.startswith("already stopped: going home")

    assert cli.main(["resume"]) == 0
    assert capsys.readouterr().out.startswith("resumed; was stopped: going home")
    assert not stop_file.exists()
