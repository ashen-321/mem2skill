"""Unit tests for episode segmentation (Stage 1)."""

import pytest

from mem2skills.core.episode import EpisodeBundle, ToolCallRecord, best_signal, is_success
from mem2skills.core.segmenter import SessionEvent, segment_session


def _ev(seq, kind, **kw):
    return SessionEvent(seq=seq, kind=kind, **kw)


def _make_episode_events(start_seq: int, intent: str, signal_text: str = "thanks!"):
    """Build a synthetic 3-tool-call episode with a clear success signal."""
    return [
        _ev(start_seq, "user", content=intent),
        _ev(start_seq + 1, "tool_use", tool_name="Bash", tool_args={"command": "ls"}),
        _ev(start_seq + 2, "tool_result", tool_name="Bash", exit_code=0, output="file1\nfile2"),
        _ev(start_seq + 3, "tool_use", tool_name="Read", tool_args={"path": "/x"}),
        _ev(start_seq + 4, "tool_result", tool_name="Read", exit_code=0, output="data"),
        _ev(start_seq + 5, "tool_use", tool_name="Edit", tool_args={"path": "/x"}),
        _ev(start_seq + 6, "tool_result", tool_name="Edit", exit_code=0, output="ok"),
        _ev(start_seq + 7, "assistant", content="Done."),
        _ev(start_seq + 8, "user", content=signal_text),
    ]


class TestSegmentation:
    def test_single_episode_detected(self):
        events = _make_episode_events(start_seq=0, intent="please bisect the regression")
        bundles = segment_session("sess-1", "proj", events)
        assert len(bundles) == 1
        b = bundles[0]
        assert b.session_id == "sess-1"
        assert "bisect" in b.task_intent
        assert b.success_signal == "user_thanks"
        assert len(b.tool_calls) == 3
        assert all(isinstance(tc, ToolCallRecord) for tc in b.tool_calls)

    def test_two_user_requests_split(self):
        a = _make_episode_events(start_seq=0, intent="first task: investigate the bug carefully")
        b = _make_episode_events(start_seq=100, intent="second task: refactor the parser thoroughly")
        bundles = segment_session("sess-2", "proj", a + b)
        assert len(bundles) == 2
        assert "first task" in bundles[0].task_intent
        assert "second task" in bundles[1].task_intent

    def test_short_episode_discarded(self):
        events = [
            _ev(0, "user", content="please run a simple test"),
            _ev(1, "tool_use", tool_name="Bash", tool_args={"command": "ls"}),
            _ev(2, "tool_result", tool_name="Bash", exit_code=0, output="ok"),
            _ev(3, "assistant", content="Done."),
        ]
        bundles = segment_session("sess-3", "proj", events, min_tool_calls=3)
        assert bundles == []

    def test_short_user_ack_does_not_split(self):
        events = _make_episode_events(start_seq=0, intent="long task description here")
        # inject a short ack mid-episode — should NOT be a boundary
        events.insert(4, _ev(seq=15, kind="user", content="ok"))
        bundles = segment_session("sess-4", "proj", events)
        assert len(bundles) == 1

    def test_compaction_boundary(self):
        a = _make_episode_events(start_seq=0, intent="first investigation")
        compaction = [_ev(50, "compaction")]
        b = _make_episode_events(start_seq=100, intent="second investigation")
        bundles = segment_session("sess-5", "proj", a + compaction + b)
        assert len(bundles) == 2

    def test_exit_zero_signal(self):
        # No user_thanks, no test pass — should fall back to exit_zero
        events = [
            _ev(0, "user", content="please verify and report"),
            _ev(1, "tool_use", tool_name="Bash", tool_args={"command": "ls"}),
            _ev(2, "tool_result", tool_name="Bash", exit_code=0, output="ok"),
            _ev(3, "tool_use", tool_name="Read", tool_args={"path": "/a"}),
            _ev(4, "tool_result", tool_name="Read", exit_code=0, output="x"),
            _ev(5, "tool_use", tool_name="Read", tool_args={"path": "/b"}),
            _ev(6, "tool_result", tool_name="Read", exit_code=0, output="y"),
            _ev(7, "assistant", content="finished"),
        ]
        bundles = segment_session("sess-6", "proj", events)
        assert len(bundles) == 1
        assert bundles[0].success_signal in ("exit_zero", "no_followup", "user_thanks")
        # Stronger signals should win — exit_zero beats no_followup
        assert bundles[0].success_signal == "exit_zero"

    def test_tests_passed_signal(self):
        events = _make_episode_events(start_seq=0, intent="run the test suite please")
        # replace one tool_result output with a "passed in" message
        events[2] = _ev(2, "tool_result", tool_name="Bash", exit_code=0, output="20 passed in 1.23s")
        # remove the user thanks so signal hierarchy matters
        events = [e for e in events if not (e.kind == "user" and e.seq == 8)]
        bundles = segment_session("sess-7", "proj", events)
        assert len(bundles) == 1
        assert bundles[0].success_signal == "tests_passed"

    def test_observable_outcome_includes_exit(self):
        events = _make_episode_events(start_seq=0, intent="do something measurable")
        bundles = segment_session("sess-8", "proj", events)
        assert bundles[0].observable_outcome
        # should contain at least one tool_name=exit_code pair
        assert "=0" in bundles[0].observable_outcome

    def test_round_trip(self):
        events = _make_episode_events(start_seq=0, intent="round-trip test fixture")
        bundles = segment_session("sess-9", "proj", events)
        d = bundles[0].to_dict()
        restored = EpisodeBundle.from_dict(d)
        assert restored.episode_id == bundles[0].episode_id
        assert len(restored.tool_calls) == len(bundles[0].tool_calls)


class TestSignalHelpers:
    def test_best_signal_priority(self):
        assert best_signal(["no_followup", "user_thanks"]) == "user_thanks"
        assert best_signal(["exit_zero", "tests_passed"]) == "tests_passed"
        assert best_signal([]) == "unknown"

    def test_is_success(self):
        b = EpisodeBundle("e", "s", "p", "i", "o", "user_thanks")
        assert is_success(b) is True
        b.success_signal = "no_followup"
        assert is_success(b) is False
