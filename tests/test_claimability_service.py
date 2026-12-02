import asyncio
import json
import logging
from pathlib import Path

import pytest

from claimability import service as service_module
from claimability.service import ClaimabilityService, VerificationBudget
from claimability.snapshot import SnapshotError
from config.settings import settings
from db.store import get_connection, get_eligibility, get_eligibility_history, init_db, insert_issue
from tests.claimability_helpers import make_issue, make_snapshot


@pytest.fixture
def engine_db(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "database_path", tmp_path / "triage.db")
    monkeypatch.setattr(
        service_module,
        "read_rate_limit",
        lambda: {"pools": {"core": {"limit": 5000, "remaining": 4000, "reset_epoch": None}}},
    )
    init_db()
    insert_issue(make_issue())
    return settings.database_path


class FakeClient:
    def __init__(self, snapshot=None, error=None):
        self.snapshot = snapshot or make_snapshot()
        self.error = error
        self.calls = 0

    async def fetch(self, issue, *, previous_evidence=None):
        self.calls += 1
        if self.error:
            raise self.error
        return self.snapshot, {"pools": {"core": {"limit": 5000, "remaining": 4000, "reset_epoch": None}}}

    async def close(self):
        return None


class SlowClient:
    def __init__(self):
        self.active = 0
        self.max_active = 0

    async def fetch(self, issue, *, previous_evidence=None):
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(0)
        self.active -= 1
        return make_snapshot(), {"pools": {}}

    async def close(self):
        return None


def make_service(client=None, budget=None):
    return ClaimabilityService(
        client=client or FakeClient(),
        budget=budget or VerificationBudget(reserve_percent=30, max_concurrency=2),
    )


async def test_verify_writes_one_result_and_event(engine_db):
    engine = make_service()
    result = await engine.verify(101, force=True, source="test")
    stored = get_eligibility(101)

    assert result["status"] == "eligible"
    assert stored is not None
    assert stored["state_fingerprint"] == result["state_fingerprint"]
    assert stored["prepared_claim_comment"]
    await engine.close()


async def test_cached_result_is_reused_without_another_fetch(engine_db):
    client = FakeClient()
    engine = make_service(client)
    await engine.verify(101, force=True, source="test")
    await engine.verify(101, source="panel")
    assert client.calls == 1
    await engine.close()


async def test_failed_verification_is_uncertain(engine_db, monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(service_module.asyncio, "sleep", no_sleep)
    client = FakeClient(error=SnapshotError("graphql_error", "bad response"))
    engine = make_service(client)

    result = await engine.verify(101, force=True, source="test")
    assert result["status"] == "uncertain"
    assert result["reason_codes"] == ["VERIFICATION_FAILED"]
    assert result["prepared_claim_comment"] is None
    assert client.calls == 3
    await engine.close()


async def test_reserve_exhaustion_is_uncertain_without_a_github_call(engine_db, monkeypatch):
    monkeypatch.setattr(
        service_module,
        "read_rate_limit",
        lambda: {"pools": {"core": {"limit": 100, "remaining": 30, "reset_epoch": None}}},
    )
    client = FakeClient()
    engine = make_service(client, VerificationBudget())

    result = await engine.verify(101, force=True, source="test")
    assert result["status"] == "uncertain"
    assert result["reason_codes"] == ["RATE_LIMIT_EXHAUSTED"]
    assert client.calls == 0
    await engine.close()


async def test_dispatch_forces_fresh_check_and_dedupes_by_fingerprint(engine_db, monkeypatch):
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)
    sent: list[str] = []

    async def sender(issue):
        sent.append(issue["title"])

    engine = make_service()
    first = await engine.dispatch(101, senders={"macos": sender})
    second = await engine.dispatch(101, senders={"macos": sender})

    assert first["sent"] == ["dashboard", "macos"]
    assert second["sent"] == []
    assert second["skipped"] == ["dashboard", "macos"]
    assert second["reason"] == "already_alerted"
    assert get_eligibility(101)["status"] == "eligible"
    assert sent == ["A good first issue"]
    await engine.close()


async def test_dispatch_dedupe_does_not_mark_issue_rejected(engine_db, monkeypatch):
    """Alert dedupe must not flip a claimable issue to rejected."""
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)
    engine = make_service()

    await engine.dispatch(101, channels=("dashboard", "macos"), senders={})

    stored = get_eligibility(101)
    assert stored["status"] == "eligible"
    assert stored["reason_codes"] == []
    panel = await engine.panel(101)
    assert panel["status"] == "eligible"
    assert panel["stale"] is False
    await engine.close()


async def test_rejected_issue_is_reconsidered_after_assignee_removed(engine_db):
    client = FakeClient(make_snapshot(issue={"assignee_ids": ["U1"]}))
    engine = make_service(client)

    rejected = await engine.verify(101, source="poll")
    assert rejected["status"] == "rejected"
    assert "HAS_ASSIGNEE" in rejected["reason_codes"]

    client.snapshot = make_snapshot()
    eligible = await engine.verify(101, force=True, source="poll")
    assert eligible["status"] == "eligible"
    assert eligible["reason_codes"] == []
    assert client.calls == 2
    await engine.close()


async def test_explicit_api_refresh_is_throttled_for_sixty_seconds(engine_db):
    client = FakeClient()
    engine = make_service(client)

    first = await engine.verify(101, force=True, source="api")
    second = await engine.verify(101, force=True, source="api")

    assert first["status"] == "eligible"
    assert second["verify_now_enabled"] is False
    assert second["verify_now_disabled_reason"] == "Refresh already requested in the last 60 seconds"
    assert client.calls == 1
    await engine.close()


async def test_dispatch_writes_pending_and_sent_events_per_channel(engine_db, monkeypatch):
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)
    engine = make_service()

    await engine.dispatch(101, channels=("dashboard", "macos"), senders={})
    events = [event["event_type"] for event in get_eligibility_history(101)]

    assert events.count("notification_pending") == 2
    assert events.count("notification_sent") == 2
    await engine.close()


async def test_failed_notification_writes_failed_event(engine_db, monkeypatch):
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)

    async def broken_sender(issue):
        raise RuntimeError("delivery unavailable")

    engine = make_service()
    outcome = await engine.dispatch(
        101,
        channels=("macos",),
        senders={"macos": broken_sender},
    )
    events = [event["event_type"] for event in get_eligibility_history(101)]

    assert outcome["skipped"] == ["macos"]
    assert events.count("notification_pending") == 1
    assert events.count("notification_failed") == 1
    assert events.count("notification_sent") == 0
    await engine.close()


async def test_failed_channel_can_retry_after_another_channel_succeeds(engine_db, monkeypatch):
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)

    async def broken_sender(issue):
        raise RuntimeError("macos unavailable")

    sent: list[str] = []
    engine = make_service()

    async def working_sender(issue):
        sent.append(issue["title"])

    first = await engine.dispatch(
        101,
        channels=("dashboard", "macos"),
        senders={"macos": broken_sender},
    )
    retry = await engine.dispatch(101, channels=("macos",), senders={"macos": working_sender})

    assert first["sent"] == ["dashboard"]
    assert first["skipped"] == ["macos"]
    assert retry["sent"] == ["macos"]
    assert sent == ["A good first issue"]
    await engine.close()


async def test_returning_fingerprint_produces_a_new_notification(engine_db, monkeypatch):
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)
    client = FakeClient()
    engine = make_service(client)
    sent: list[str] = []

    async def sender(issue):
        sent.append(issue["title"])

    first = await engine.dispatch(101, channels=("macos",), senders={"macos": sender})
    client.snapshot = make_snapshot(issue={"labels": ["bug"]})
    second = await engine.dispatch(101, channels=("macos",), senders={"macos": sender})
    client.snapshot = make_snapshot()
    third = await engine.dispatch(101, channels=("macos",), senders={"macos": sender})

    assert first["sent"] == ["macos"]
    assert second["sent"] == ["macos"]
    assert third["sent"] == ["macos"]
    assert len(sent) == 3
    await engine.close()


async def test_budget_limits_parallel_verifications(engine_db):
    for github_id in (102, 103, 104):
        insert_issue(make_issue(github_id=github_id))
    client = SlowClient()
    engine = make_service(client, VerificationBudget(max_concurrency=2))

    await asyncio.gather(*(engine.verify(github_id, force=True, source="poll") for github_id in (101, 102, 103, 104)))

    assert client.max_active == 2
    await engine.close()


async def test_claim_comment_forces_fresh_check_and_hides_incomplete_result(engine_db):
    """covers: AC-3 and AC-4. Claim preparation never reuses a partial snapshot."""
    client = FakeClient(make_snapshot(pagination={"complete": False, "truncated": ["comments"]}))
    engine = make_service(client)

    comment = await engine.claim_comment(101)

    assert comment is None
    assert client.calls == 1
    await engine.close()


async def test_shadow_dispatch_blocks_alerts(engine_db, monkeypatch):
    """covers: AC-2. Shadow mode writes no alerts and makes no eligibility decision."""
    monkeypatch.setattr(settings, "claimability_engine_enabled", False)
    client = FakeClient()
    engine = make_service(client)

    async def sender(issue):
        raise AssertionError("shadow mode must not send")

    outcome = await engine.dispatch(101, channels=("macos",), senders={"macos": sender})

    assert outcome == {"sent": [], "skipped": "engine_disabled", "reason": "shadow mode blocks alerts"}
    assert client.calls == 0
    await engine.close()


async def test_failed_verification_never_dispatches(engine_db, monkeypatch):
    """covers: AC-4 and AC-16. A GitHub failure cannot become a notification."""

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(service_module.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(settings, "claimability_engine_enabled", True)
    client = FakeClient(error=SnapshotError("network", "connection reset"))
    engine = make_service(client)
    sent: list[str] = []

    async def sender(issue):
        sent.append(issue["title"])

    outcome = await engine.dispatch(101, channels=("macos",), senders={"macos": sender})
    events = get_eligibility_history(101)

    assert outcome["sent"] == []
    assert outcome["skipped"] == "not_eligible"
    assert outcome["reason_codes"] == ["VERIFICATION_FAILED"]
    assert sent == []
    assert not any(event["event_type"].startswith("notification_") for event in events)
    await engine.close()


async def test_unforced_recheck_when_fingerprint_changes(engine_db):
    """covers: AC-8. A rejected issue is reconsidered when GitHub state changes."""
    client = FakeClient(make_snapshot(issue={"assignee_ids": ["U1"]}))
    engine = make_service(client)

    first = await engine.verify(101, source="poll")
    assert first["status"] == "rejected"

    client.snapshot = make_snapshot()
    second = await engine.verify(101, source="poll")

    assert client.calls == 2
    assert second["status"] == "eligible"
    assert second["reason_codes"] == []
    await engine.close()


async def test_stable_rejected_poll_reuses_cached_result(engine_db):
    """covers: AC-8. A stable rejected state does not trigger a new GitHub check."""
    poll_issue = make_issue()
    poll_issue.update(
        {
            "state": "open",
            "updated_at": "2026-11-29T00:00:00.000000Z",
            "comments": 0,
            "assignee": {"node_id": "U1", "id": 1},
            "assignees": [{"node_id": "U1", "id": 1}],
        }
    )
    client = FakeClient(make_snapshot(issue={"assignee_ids": ["U1"]}))
    engine = make_service(client)

    first = await engine.verify(101, issue=poll_issue, source="poll")
    second = await engine.verify(101, issue=poll_issue, source="poll")

    assert first["status"] == "rejected"
    assert second["status"] == "rejected"
    assert second["source"] == "cache"
    assert client.calls == 1
    await engine.close()


async def test_forced_refresh_appends_event_and_preserves_history(engine_db):
    """covers: AC-8. An explicit refresh after the throttle window writes a new event."""
    client = FakeClient()
    engine = make_service(client)

    await engine.verify(101, force=True, source="api")
    first_events = get_eligibility_history(101)
    assert len(first_events) == 1

    with get_connection() as conn:
        conn.execute(
            "UPDATE eligibility_events SET created_at = ? WHERE github_id = 101",
            ("2026-01-01 00:00:00",),
        )

    await engine.verify(101, force=True, source="api")
    events = get_eligibility_history(101)

    assert client.calls == 2
    assert len(events) == 2
    assert {event["id"] for event in first_events} <= {event["id"] for event in events}
    assert sum(1 for event in events if event["event_type"] == "decision") == 2
    await engine.close()


async def test_reserve_applies_to_every_quota_pool(engine_db, monkeypatch):
    """covers: AC-13. One exhausted pool stops verification before any GitHub call."""
    monkeypatch.setattr(
        service_module,
        "read_rate_limit",
        lambda: {
            "pools": {
                "core": {"limit": 5000, "remaining": 4000, "reset_epoch": None},
                "graphql": {"limit": 5000, "remaining": 1500, "reset_epoch": None},
            }
        },
    )
    client = FakeClient()
    engine = ClaimabilityService(client=client, budget=VerificationBudget())

    result = await engine.verify(101, force=True, source="test")

    assert result["status"] == "uncertain"
    assert result["reason_codes"] == ["RATE_LIMIT_EXHAUSTED"]
    assert client.calls == 0
    await engine.close()


async def test_decision_log_has_required_fields_and_no_bodies(engine_db):
    """covers: AC-14. Decision summaries are structured and contain no raw bodies."""
    engine = make_service()
    issue = make_issue()
    issue["body"] = "SECRET_ISSUE_BODY"

    await engine.verify(101, force=True, issue=issue, source="test")

    handler = next(item for item in engine._log.handlers if isinstance(item, logging.FileHandler))
    text = Path(handler.baseFilename).read_text(encoding="utf-8")
    entry = json.loads(text.strip().splitlines()[-1])
    required = {
        "event",
        "github_id",
        "status",
        "reason_codes",
        "state_fingerprint",
        "duration_ms",
        "remaining_quota",
        "error_class",
        "attempts",
        "source",
    }

    assert required <= set(entry)
    assert entry["event"] == "claimability_decision"
    assert entry["status"] == "eligible"
    assert "SECRET_ISSUE_BODY" not in text
    await engine.close()
