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
