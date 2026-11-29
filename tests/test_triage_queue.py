import json
import logging

import pytest

from config.settings import settings
from daemon.triage import SYSTEM_PROMPT, TriageEngine
from db import store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "test.db")
    store.init_db()
    return tmp_path / "test.db"


def _issue(github_id: int, score: float) -> int:
    return store.insert_issue(
        {
            "github_id": github_id,
            "title": f"issue {github_id}",
            "html_url": f"https://github.com/o/r/issues/{github_id}",
            "repo_full_name": "o/r",
            "repo_clone_url": "https://github.com/o/r.git",
            "score": score,
        }
    )


def test_triage_candidates_skip_queued_and_completed_and_order_by_score(db):
    first = _issue(1, 10.0)
    second = _issue(2, 30.0)
    third = _issue(3, 20.0)
    fourth = _issue(4, 5.0)

    store.update_issue_status(first, "complete")
    store.enqueue_triage(second)

    assert store.get_triage_candidates(10) == [third, fourth]


def test_triage_candidates_respect_limit(db):
    _issue(1, 30.0)
    _issue(2, 20.0)
    _issue(3, 10.0)
    assert store.get_triage_candidates(2) == [1, 2]


def test_enqueue_triage_marks_only_requested_reports(db):
    automatic = _issue(10, 1.0)
    requested = _issue(11, 1.0)

    store.enqueue_triage(automatic)
    store.enqueue_triage(requested, report_requested=True)

    assert store.get_issue(automatic)["report_requested"] is False
    assert store.get_issue(requested)["report_requested"] is True


SUMMARY_PLAIN_REPORT = (
    "What is wrong\n"
    "The loader is expected to keep the first successful result. Instead it overwrites it with an empty result "
    "after a failed refresh. The cache key is reused for both states, so the failure replaces the good value.\n"
    "\n"
    "Plan to fix\n"
    "Keep the successful result until a refresh returns a valid value. Add a separate cache entry for refresh "
    "failures. Cover the failure path in the existing loader test.\n"
    "\n"
    "Assignment comment\n"
    "I can take this. The fix looks like a small change to the cache write path plus a regression test for a "
    "failed refresh. If no one is currently working on this, I'd be happy to take a look and put together a fix.\n"
)

SUMMARY_MARKDOWN_REPORT = (
    "## What is wrong\n"
    "The loader is expected to keep the first successful result. Instead it overwrites it with an empty result "
    "after a failed refresh.\n"
    "\n"
    "Plan to fix\n"
    "Keep the successful result until a refresh returns a valid value. Cover the failure path in the existing "
    "loader test.\n"
    "\n"
    "## Assignment comment\n"
    "I can take this. If no one is currently working on this, I'd be happy to take a look and put together a fix.\n"
)


def _parse(raw: str) -> dict[str, object]:
    return TriageEngine.__new__(TriageEngine)._parse_response(raw)


def test_prompt_requests_summary_sections():
    for heading in ("What is wrong", "Plan to fix", "Assignment comment"):
        assert heading in SYSTEM_PROMPT


def test_parse_response_accepts_plain_summary_headings(caplog):
    with caplog.at_level(logging.WARNING):
        parsed = _parse(SUMMARY_PLAIN_REPORT)

    assert "Could not parse" not in caplog.text
    assert parsed["architecture_context"] == ""
    assert parsed["issue_breakdown"] == (
        "The loader is expected to keep the first successful result. Instead it overwrites it with an empty result "
        "after a failed refresh. The cache key is reused for both states, so the failure replaces the good value."
    )
    assert parsed["action_plan"] == (
        "Keep the successful result until a refresh returns a valid value. Add a separate cache entry for refresh "
        "failures. Cover the failure path in the existing loader test."
    )
    assert parsed["claim_comment"] == (
        "I can take this. The fix looks like a small change to the cache write path plus a regression test for a "
        "failed refresh. If no one is currently working on this, I'd be happy to take a look and put together a fix."
    )
    assert parsed["claim_variants"] == [parsed["claim_comment"]]


def test_parse_response_accepts_markdown_summary_headings():
    parsed = _parse(SUMMARY_MARKDOWN_REPORT)

    assert parsed["architecture_context"] == ""
    assert parsed["issue_breakdown"] == (
        "The loader is expected to keep the first successful result. Instead it overwrites it with an empty result "
        "after a failed refresh."
    )
    assert parsed["action_plan"] == (
        "Keep the successful result until a refresh returns a valid value. Cover the failure path in the existing "
        "loader test."
    )
    assert parsed["claim_comment"] == (
        "I can take this. If no one is currently working on this, I'd be happy to take a look and put together a fix."
    )


def test_parse_response_keeps_raw_reply_when_summary_headings_are_missing(caplog):
    raw = "Hey! Thanks for reporting this.\nNo summary headings here."
    with caplog.at_level(logging.WARNING):
        parsed = _parse(raw)

    assert "Could not parse" in caplog.text
    assert parsed["issue_breakdown"] == ""
    assert parsed["action_plan"] == ""
    assert parsed["claim_comment"] == json.dumps([raw])
    assert parsed["claim_variants"] == [raw]
