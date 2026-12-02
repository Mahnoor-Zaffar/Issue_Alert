from fastapi.testclient import TestClient

import api.routes as routes
from claimability.service import _decorate
from config.settings import settings
from db.store import get_issue, init_db, insert_issue, update_issue_status
from tests.claimability_helpers import make_issue


class FakeEngine:
    async def verify(self, github_id, *, force=False, issue=None, source="api"):
        return {
            "github_id": github_id,
            "status": "eligible",
            "reason_codes": [],
            "state_fingerprint": "fp123",
            "verified_at": "2026-11-29T00:00:00.000000Z",
            "expires_at": "2026-11-29T00:15:00.000000Z",
            "prepared_claim_comment": "Prepared comment",
            "stale": False,
        }

    async def panel(self, github_id, *, force=False):
        result = await self.verify(github_id)
        result["verify_now_enabled"] = False
        result["verify_now_disabled_reason"] = "Result is still fresh"
        result["evidence_summary"] = {}
        return result

    async def claim_comment(self, github_id):
        return "Prepared comment"

    def health(self):
        return {
            "engine_status": "shadow",
            "last_decision_at": None,
            "uncertain_count": 0,
            "budget_state": {"reserved": {}, "available": {}},
            "queue_backlog": 0,
        }


def test_detail_verify_health_and_trigger_poll(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "api.db")
    init_db()
    insert_issue(make_issue())
    monkeypatch.setattr(routes, "get_engine", lambda: FakeEngine())

    from api.main import app

    with TestClient(app) as client:
        detail = client.get("/api/issues/1")
        assert detail.status_code == 200
        assert detail.json()["eligibility"]["status"] == "eligible"
        assert "stale_warning" in detail.json()["eligibility"]

        verified = client.post("/api/issues/1/verify", json={"force": True})
        assert verified.status_code == 200
        assert verified.json()["state_fingerprint"] == "fp123"

        comment = client.post("/api/issues/1/claim-comment", json={})
        assert comment.status_code == 200
        assert comment.json()["claim_comment"] == "Prepared comment"

        health = client.get("/api/health")
        assert health.json()["engine_status"] == "shadow"

        poll = client.post("/api/trigger-poll")
        assert poll.json()["queued"] is True
        assert poll.json()["request_id"]
        assert "reason" in poll.json()


class StalePanelEngine:
    async def verify(self, github_id, *, force=False, issue=None, source="api"):
        return await self.panel(github_id)

    async def panel(self, github_id, *, force=False):
        return _decorate(
            {
                "github_id": github_id,
                "status": "eligible",
                "reason_codes": [],
                "evidence": {},
                "state_fingerprint": "stale-fp",
                "verified_at": "2026-11-29T00:00:00.000000Z",
                "expires_at": "2026-11-29T00:05:00.000000Z",
                "prepared_claim_comment": "must stay hidden",
            }
        )

    def health(self):
        return {
            "engine_status": "shadow",
            "last_decision_at": None,
            "uncertain_count": 0,
            "budget_state": {"reserved": {}, "available": {}},
            "queue_backlog": 0,
        }


def test_stale_detail_shows_warning_and_hides_prepared_comment(tmp_path, monkeypatch):
    """covers: AC-3 and AC-11. A stale row cannot offer a claim comment."""
    monkeypatch.setattr(settings, "database_path", tmp_path / "stale-api.db")
    init_db()
    insert_issue(make_issue())
    monkeypatch.setattr(routes, "get_engine", lambda: StalePanelEngine())

    from api.main import app

    with TestClient(app) as client:
        detail = client.get("/api/issues/1")

    eligibility = detail.json()["eligibility"]
    assert detail.status_code == 200
    assert eligibility["status"] == "uncertain"
    assert eligibility["reason_codes"] == ["STALE_RESULT"]
    assert eligibility["stale"] is True
    assert eligibility["stale_warning"] == "This result is older than 15 minutes. Verify before acting."
    assert eligibility["verify_now_enabled"] is True
    assert eligibility["evidence_summary"]["comment_count"] == 0
    assert eligibility["prepared_claim_comment"] is None


def test_triage_request_marks_report_requested(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "triage-request.db")
    init_db()
    issue_id = insert_issue(make_issue())
    update_issue_status(issue_id, "complete")
    monkeypatch.setattr(routes, "get_engine", lambda: FakeEngine())

    from api.main import app

    with TestClient(app) as client:
        response = client.post(f"/api/issues/{issue_id}/triage")

    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    assert get_issue(issue_id)["report_requested"] is True


def test_claimability_endpoints_are_localhost_only(tmp_path, monkeypatch):
    """covers: AC-15. The API refuses non local clients."""
    monkeypatch.setattr(settings, "database_path", tmp_path / "localhost.db")
    init_db()
    insert_issue(make_issue())
    monkeypatch.setattr(routes, "get_engine", lambda: FakeEngine())

    from api.main import app

    with TestClient(app, client=("198.51.100.10", 4321)) as client:
        assert client.get("/api/issues/1").status_code == 403
        assert client.post("/api/issues/1/verify", json={"force": True}).status_code == 403
        assert client.get("/api/health").status_code == 403
