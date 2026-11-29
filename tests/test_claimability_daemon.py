from daemon import main
from tests.claimability_helpers import make_issue


class FakeEngine:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def verify(self, github_id, *, force, issue, source):
        self.calls.append((github_id, force, source))
        return self.results.pop(0)


async def test_poll_reconsiders_a_seen_rejected_issue(monkeypatch):
    monkeypatch.setattr(main.settings, "claimability_engine_enabled", True)
    current = {"seen": False, "eligibility": None}
    monkeypatch.setattr(main, "is_issue_seen", lambda github_id: current["seen"])
    monkeypatch.setattr(main, "get_eligibility", lambda github_id: current["eligibility"])
    monkeypatch.setattr(main, "get_issue_by_github_id", lambda github_id: None)
    monkeypatch.setattr(main, "insert_issue", lambda issue: 1)
    monkeypatch.setattr(main, "update_issue_status", lambda *args: None)
    monkeypatch.setattr(main, "mark_issue_seen", lambda github_id: current.update(seen=True))
    monkeypatch.setattr(main, "passes_claim_verification", lambda *args, **kwargs: False)

    engine = FakeEngine(
        [
            {"status": "rejected", "stale": False, "reason_codes": ["HAS_ASSIGNEE"]},
            {"status": "eligible", "stale": False, "reason_codes": []},
        ]
    )

    rejected = await main.process_issue(make_issue(), None, engine=engine, notify=False)
    current["eligibility"] = {
        "status": "rejected",
        "verified_at": "2026-01-01T00:00:00Z",
        "expires_at": "2026-01-01T00:15:00Z",
        "reason_codes": ["HAS_ASSIGNEE"],
    }
    eligible = await main.process_issue(make_issue(), None, engine=engine, notify=False)

    assert rejected is False
    assert eligible is True
    assert engine.calls == [(101, False, "poll"), (101, False, "poll")]


async def test_webhook_replay_forces_a_fresh_engine_check(monkeypatch):
    """covers: AC-2 and AC-8. A GitHub event bypasses the result cache."""
    monkeypatch.setattr(main.settings, "claimability_engine_enabled", True)
    monkeypatch.setattr(main, "is_issue_seen", lambda github_id: False)
    monkeypatch.setattr(main, "get_eligibility", lambda github_id: None)
    monkeypatch.setattr(main, "get_issue_by_github_id", lambda github_id: None)
    monkeypatch.setattr(main, "insert_issue", lambda issue: 1)
    monkeypatch.setattr(main, "update_issue_status", lambda *args: None)
    monkeypatch.setattr(main, "mark_issue_seen", lambda github_id: None)
    monkeypatch.setattr(main, "passes_claim_verification", lambda *args, **kwargs: True)

    engine = FakeEngine([{"status": "eligible", "stale": False, "reason_codes": []}])
    issue = make_issue()
    issue["webhook_event"] = {"action": "opened"}

    accepted = await main.process_issue(issue, None, engine=engine, notify=False)

    assert accepted is True
    assert engine.calls == [(101, True, "webhook")]


async def test_shadow_mode_never_promotes_a_legacy_result(monkeypatch):
    """covers: AC-2. Old checks may run in shadow mode, but they write no alert."""
    monkeypatch.setattr(main.settings, "claimability_engine_enabled", False)
    monkeypatch.setattr(main, "is_issue_seen", lambda github_id: False)
    monkeypatch.setattr(main, "get_eligibility", lambda github_id: None)
    monkeypatch.setattr(main, "get_issue_by_github_id", lambda github_id: None)
    monkeypatch.setattr(main, "insert_issue", lambda issue: 1)
    monkeypatch.setattr(main, "update_issue_status", lambda *args: None)
    monkeypatch.setattr(main, "mark_issue_seen", lambda github_id: None)
    monkeypatch.setattr(main, "passes_claim_verification", lambda *args, **kwargs: True)
    dispatched: list[dict] = []

    async def fake_dispatch(issues, engine=None):
        dispatched.extend(issues)

    monkeypatch.setattr(main, "_dispatch_issue_notifications", fake_dispatch)
    engine = FakeEngine([{"status": "uncertain", "stale": False, "reason_codes": ["INCOMPLETE_SNAPSHOT"]}])

    accepted = await main.process_issue(make_issue(), None, engine=engine, notify=True)

    assert accepted is False
    assert dispatched == []
    assert engine.calls == [(101, False, "poll")]
