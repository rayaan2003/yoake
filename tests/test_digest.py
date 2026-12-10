from pathlib import Path
from typing import Any

import pytest

from yoake.audit import AuditLogger
from yoake.audit_chain import ChainFinding, ChainReport, verify_audit_log
from yoake.digest import read_events, summarize
from yoake.digest_render import render_html, render_slack, render_text
from yoake.stop import Stop

INTACT = ChainReport(events=4, chains=1, unchained=0, breaks=[])


def event(action: str, at: float, **fields: Any) -> dict[str, Any]:
    return {
        "timestamp": at,
        "action": action,
        "session_id": "s1",
        "tool_name": "refund",
        "args": {},
        "reason": "",
        "call_id": f"call-{at}",
        "approver": "",
        **fields,
    }


def test_counts_each_decision_and_outcome():
    digest = summarize(
        [
            event("allowed", 1),
            event("completed", 2),
            event("blocked", 3),
            event("approved", 4, approver="slack:U1"),
            event("denied", 5, approver="slack:U1"),
            event("denied", 6),
            event("failed", 7),
        ],
        since=0,
        until=10,
    )
    assert (digest.allowed, digest.blocked, digest.approved, digest.denied) == (1, 1, 1, 2)
    assert digest.calls == 5
    assert digest.unanswered == 1
    assert digest.failed == 1


def test_only_events_inside_the_window_count():
    digest = summarize(
        [event("blocked", 5), event("blocked", 10), event("blocked", 20)], since=10, until=20
    )
    assert digest.blocked == 1
    assert [i.timestamp for i in digest.attention] == [10]


def test_attention_lists_blocked_denied_and_failed_oldest_first():
    digest = summarize(
        [
            event("failed", 3, tool_name="deploy", reason="boom"),
            event("allowed", 2),
            event("blocked", 1, tool_name="delete_customer", reason="irreversible"),
        ],
        since=0,
        until=10,
    )
    assert [(i.action, i.tool_name) for i in digest.attention] == [
        ("blocked", "delete_customer"),
        ("failed", "deploy"),
    ]


def test_a_failed_call_shows_the_args_from_its_decision():
    digest = summarize(
        [
            event("allowed", 1, call_id="c", args={"env": "prod"}),
            event("failed", 2, call_id="c", reason="boom"),
        ],
        since=2,
        until=10,
    )
    assert digest.attention[0].args == {"env": "prod"}


def test_shadow_events_are_listed_apart_from_real_stops():
    digest = summarize(
        [event("would_block", 1, call_id="c"), event("allowed", 1, call_id="c")],
        since=0,
        until=10,
    )
    assert [i.action for i in digest.shadow] == ["would_block"]
    assert digest.attention == []
    assert digest.calls == 1


def test_tools_are_ranked_by_calls_not_events():
    digest = summarize(
        [
            event("allowed", 1, tool_name="read"),
            event("completed", 2, tool_name="read"),
            event("allowed", 3, tool_name="write"),
            event("allowed", 4, tool_name="write"),
        ],
        since=0,
        until=10,
    )
    assert digest.tools == [("write", 2), ("read", 1)]


def test_sessions_are_summarised_separately():
    digest = summarize(
        [
            event("allowed", 1, session_id="a"),
            event("blocked", 2, session_id="b"),
            event("failed", 3, session_id="b"),
        ],
        since=0,
        until=10,
    )
    sessions = {s.session_id: s for s in digest.sessions}
    assert (sessions["a"].calls, sessions["a"].stopped) == (1, 0)
    assert (sessions["b"].calls, sessions["b"].stopped, sessions["b"].failed) == (1, 1, 1)
    assert (sessions["b"].first, sessions["b"].last) == (2, 3)


def test_read_events_skips_lines_that_are_not_events(tmp_path: Path):
    log = tmp_path / "audit.jsonl"
    AuditLogger(log_path=str(log)).record("refund", {}, "allowed", "")
    with log.open("a") as f:
        f.write("not json\n\n[1, 2]\n{\"action\": \"allowed\"}\n")
    assert [e["tool_name"] for e in read_events(log)] == ["refund"]


def test_text_puts_integrity_and_attention_before_the_totals():
    digest = summarize(
        [
            event("allowed", 1),
            event("blocked", 2, tool_name="delete_customer", reason="irreversible",
                  args={"id": 4}),
            event("denied", 3, tool_name="wire", reason="over limit"),
        ],
        since=0,
        until=10,
    )
    text = render_text(digest, INTACT)
    assert "hash chains intact (4 events, 1 chain)" in text
    assert 'delete_customer  {"id": 4}' in text
    assert "irreversible" in text
    assert "over limit (nobody answered)" in text
    assert "3 tool calls in 1 session" in text
    assert "1 allowed, 1 blocked, 0 approved, 1 denied (1 with no answer)" in text
    assert (
        text.index("Status  running · log: hash chains intact")
        < text.index("Needs your attention (2)")
        < text.index("3 tool calls")
    )


def test_text_keeps_a_long_error_under_its_call():
    error = "Exit code 1\n2 failed, 41 passed\nline 3\nline 4\nline 5"
    digest = summarize([event("failed", 1, tool_name="Bash", reason=error)], since=0, until=10)

    lines = render_text(digest, INTACT).splitlines()

    start = lines.index(" " * 16 + "Exit code 1")
    assert lines[start + 1 : start + 5] == [
        " " * 16 + "2 failed, 41 passed",
        " " * 16 + "line 3",
        " " * 16 + "line 4",
        " " * 16 + "…",
    ]


def test_text_says_so_when_nothing_needed_attention_or_happened():
    quiet = render_text(summarize([event("allowed", 1)], since=0, until=10), INTACT)
    assert "nothing was blocked, denied or failed" in quiet
    empty = render_text(summarize([], since=0, until=10), INTACT)
    assert "Calls   none in this period" in empty
    assert "Needs your attention" not in empty


def test_a_broken_chain_is_reported_not_called_intact():
    broken = ChainReport(
        events=4, chains=1, unchained=0, breaks=[ChainFinding(2, "c", "seq 1 was edited")]
    )
    digest = summarize([event("allowed", 1)], since=0, until=10)
    assert "1 problem found. Run `yoake verify-audit`." in render_text(digest, broken)
    assert "intact" not in render_text(digest, broken)
    assert "card bad" in render_html(digest, broken)


def test_long_args_are_cut_short():
    digest = summarize([event("blocked", 1, args={"body": "x" * 500})], since=0, until=10)
    line = next(ln for ln in render_text(digest, INTACT).splitlines() if "refund" in ln)
    assert line.endswith("…")
    assert len(line) < 160


def test_html_escapes_what_the_agent_sent():
    digest = summarize(
        [event("blocked", 1, tool_name="<script>", reason="<b>no</b>", args={"q": "<img>"})],
        since=0,
        until=10,
    )
    page = render_html(digest, INTACT)
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "&lt;b&gt;no&lt;/b&gt;" in page
    assert "<img>" not in page


def test_digest_of_a_real_log_end_to_end(tmp_path: Path):
    log = tmp_path / "audit.jsonl"
    audit = AuditLogger(log_path=str(log), session_id="night-run")
    audit.record("read_file", {"path": "a.txt"}, "allowed", "")
    audit.record("drop_table", {"table": "users"}, "blocked", "never in prod")

    events = read_events(log)
    digest = summarize(events, since=events[0]["timestamp"], until=events[-1]["timestamp"] + 1)
    text = render_text(digest, verify_audit_log(log))
    assert "hash chains intact (2 events, 1 chain)" in text
    assert "drop_table" in text
    assert "never in prod" in text


def slack_text(message: dict[str, Any]) -> str:
    parts = []
    for block in message["blocks"]:
        if block["type"] == "context":
            parts += [e["text"] for e in block["elements"]]
        else:
            parts.append(block["text"]["text"])
    return "\n".join(parts)


def assert_slack_accepts(message: dict[str, Any]) -> None:
    blocks = pytest.importorskip("slack_sdk.models.blocks")
    assert len(message["blocks"]) <= 50
    for block in message["blocks"]:
        blocks.Block.parse(block).validate_json()


def test_slack_puts_attention_first_and_leaves_args_out():
    digest = summarize(
        [
            event("allowed", 1),
            event("blocked", 2, tool_name="drop_table", reason="never in prod",
                  args={"table": "users"}),
            event("would_block", 3, tool_name="wire", reason="shadow: over 500"),
        ],
        since=0,
        until=10,
    )
    message = render_slack(digest, INTACT)
    assert_slack_accepts(message)
    text = slack_text(message)
    assert "*Status*  :white_check_mark: running · log: hash chains intact" in text
    assert "*blocked*  `drop_table`" in text
    assert "never in prod" in text
    assert "*would block*  `wire`" in text
    assert "users" not in text
    assert (
        text.index("Needs your attention (1)")
        < text.index("Shadow rules")
        < text.index("2 tool calls in 1 session")
    )
    assert message["text"] == "yoake digest: 2 tool calls in 1 session, 1 to look at"


def test_slack_says_so_when_nothing_happened():
    quiet = render_slack(summarize([event("allowed", 1)], since=0, until=10), INTACT)
    assert "Nothing was blocked, denied or failed." in slack_text(quiet)
    assert "more." not in slack_text(quiet)
    empty = render_slack(summarize([], since=0, until=10), INTACT)
    assert "*Calls*  none in this period" in slack_text(empty)
    assert empty["text"] == "yoake digest: no tool calls"


def test_slack_flags_a_broken_chain_even_with_no_calls():
    broken = ChainReport(
        events=2, chains=1, unchained=0, breaks=[ChainFinding(2, "c1", "hash mismatch")]
    )
    message = render_slack(summarize([], since=0, until=10), broken)
    assert ":warning: running · log: 1 problem found." in slack_text(message)
    assert message["text"] == "yoake digest: no tool calls, 1 log problem"


def test_slack_escapes_what_the_agent_sent():
    digest = summarize(
        [event("failed", 1, tool_name="run`sh", reason="<!channel> see <https://x|here> & go")],
        since=0,
        until=10,
    )
    text = slack_text(render_slack(digest, INTACT))
    assert "&lt;!channel&gt; see &lt;https://x|here&gt; &amp; go" in text
    assert "<!channel>" not in text
    assert "`run'sh`" in text


def test_slack_caps_a_long_night_within_slacks_limits():
    digest = summarize(
        [event("blocked", t, tool_name="t" * 300, reason="&" * 5000) for t in range(25)]
        + [event("would_block", 100 + t, tool_name=f"tool{t}") for t in range(25)],
        since=0,
        until=200,
    )
    message = render_slack(digest, INTACT)
    assert_slack_accepts(message)
    text = slack_text(message)
    assert text.count("*blocked*") == 10
    assert text.count("*would block*") == 10
    assert text.count("…and 15 more. `yoake digest` lists them all.") == 2


def card(text: str) -> list[str]:
    """The card's lines: from the first after the heading to the blank one."""
    lines = text.splitlines()
    return lines[2 : lines.index("", 2)] if "" in lines[2:] else lines[2:]


def flat(lines: list[str]) -> str:
    """Wrapped card lines as one string, so a test doesn't depend on where
    the terminal width breaks them."""
    return " ".join(" ".join(lines).split())


def test_card_sums_up_the_period():
    digest = summarize(
        [
            event("allowed", 1, session_id="a"),
            event("failed", 2, session_id="a"),
            event("blocked", 3, session_id="b", reason="no"),
            event("would_block", 4, session_id="b", reason="secrets"),
        ],
        since=0,
        until=10,
    )

    lines = card(render_text(digest, INTACT))

    assert lines[0] == "Calls   2 in 2 sessions · 1 failed · 1 blocked · 1 would have been stopped"
    assert lines[1].startswith("Status  running · log: hash chains intact")


def test_card_leads_with_a_stop_in_force():
    stopped = Stop("going to bed", "yoake stop", 0)
    digest = summarize([event("allowed", 1)], since=0, until=10)

    status = card(render_text(digest, INTACT, stopped))[1]

    assert status.startswith("Status  stopped: going to bed (yoake stop), until `yoake resume`")
    assert "card bad" in render_html(digest, INTACT, stopped)
    message = render_slack(digest, INTACT, stopped)
    assert ":warning: stopped: going to bed" in slack_text(message)
    assert message["text"].startswith("yoake digest: STOPPED, ")


def test_a_call_failing_again_and_again_is_flagged():
    events = [
        event("allowed", n, call_id=f"c{n}", session_id="0123456789ab", tool_name="Bash",
              args={"command": "pytest -q"})
        for n in range(4)
    ] + [
        event("failed", n + 0.5, call_id=f"c{n}", session_id="0123456789ab", tool_name="Bash")
        for n in range(4)
    ]
    digest = summarize(events, since=0, until=10)

    assert [(loop.tool_name, loop.args, loop.failures) for loop in digest.loops] == [
        ("Bash", {"command": "pytest -q"}, 4)
    ]
    assert flat(card(render_text(digest, INTACT))[2:]) == (
        "Try - Bash `pytest -q` failed 4 times in session 01234567: a `breaker:` in the "
        "policy stops a loop like this"
    )


def test_two_failures_are_not_a_loop():
    events = [event("failed", n, tool_name="Bash", args={"command": "make"}) for n in range(2)]
    assert summarize(events, since=0, until=10).loops == []


def test_tips_for_unanswered_approvals_and_watching_rules():
    digest = summarize(
        [
            event("denied", 1, reason="refunds need a person"),
            event("would_block", 2, reason="touches .env"),
            event("would_block", 3, reason="touches .env"),
        ],
        since=0,
        until=10,
    )

    tips = card(render_text(digest, INTACT))[2:]

    assert tips[0].startswith("Try     - 1 approval got no answer")
    assert flat(tips) == (
        "Try - 1 approval got no answer: for runs nobody watches, use `--approval slack` "
        "- A watching rule would have stopped 2 calls (touches .env): delete its "
        "`shadow: true` to enforce it, or narrow it if they were fine"
    )
    assert all(len(line) <= 88 for line in tips)


def test_record_only_is_pointed_out():
    default = "no matching rule — default allow"
    recorded = summarize([event("allowed", n, reason=default) for n in range(3)], 0, 10)
    by_rule = summarize([event("allowed", 1, reason="matched rule 'reads'")], 0, 10)
    blocked_by_default = event("blocked", 1, reason="no matching rule — default block")
    by_default_block = summarize([blocked_by_default], 0, 10)

    assert recorded.only_recorded
    assert "No rule matched any call" in render_text(recorded, INTACT)
    assert not by_rule.only_recorded
    assert not by_default_block.only_recorded


def test_no_try_line_when_theres_nothing_to_suggest():
    digest = summarize([event("allowed", 1, reason="matched rule 'reads'")], 0, 10)
    assert not any(line.startswith("Try") for line in render_text(digest, INTACT).splitlines())


def test_at_most_three_tips():
    events = [event("would_block", n, reason=f"rule {n}") for n in range(5)]
    lines = card(render_text(summarize(events, 0, 10), INTACT))
    assert len([ln for ln in lines if "- A watching rule" in ln]) == 3


def test_slack_tips_escape_what_the_agent_sent():
    events = [
        event("failed", n, tool_name="Bash", args={"command": "echo <!channel> `x`"})
        for n in range(3)
    ]
    message = render_slack(summarize(events, 0, 10), INTACT)

    assert_slack_accepts(message)
    text = slack_text(message)
    assert "<!channel>" not in text
    assert "• Bash `echo &lt;!channel&gt; 'x'` failed 3 times" in text


def test_html_card_shows_code_spans_and_escapes():
    events = [
        event("failed", n, tool_name="Bash", args={"command": "echo '<b>'"}) for n in range(3)
    ]
    html = render_html(summarize(events, 0, 10), INTACT)

    assert "Bash <code>echo &#x27;&lt;b&gt;&#x27;</code> failed 3 times" in html
    assert "<b>" not in html
