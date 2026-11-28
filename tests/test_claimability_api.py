from fastapi.testclient import TestClient

import api.routes as routes
from config.settings import settings
from db.store import init_db, insert_issue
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

        health = client.get("/api/health")
        assert health.json()["engine_status"] == "shadow"

        poll = client.post("/api/trigger-poll")
        assert poll.json()["queued"] is True
        assert poll.json()["request_id"]
        assert "reason" in poll.json()
