from datetime import datetime, timedelta, timezone

import pytest

from config.settings import settings
from db import store


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "test.db")
    store.init_db()
    return tmp_path / "test.db"


def _issue(github_id: int, created_at: str, **flags: bool) -> dict:
    return {
        "github_id": github_id,
        "title": f"issue {github_id}",
        "html_url": f"https://github.com/owner/repo/issues/{github_id}",
        "repo_full_name": "owner/repo",
        "repo_clone_url": "https://github.com/owner/repo.git",
        "created_at": created_at,
        **flags,
    }


def test_list_issues_hides_github_issues_older_than_the_window(db, monkeypatch):
    monkeypatch.setattr(settings, "issue_discovery_window_minutes", 1440)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    store.insert_issue(_issue(1, old))
    store.insert_issue(_issue(2, old, is_small_target=True))
    store.insert_issue(_issue(3, old, is_long_window=True))
    store.insert_issue(_issue(4, fresh))

    visible_github_ids = {row["github_id"] for row in store.list_issues(limit=50)}

    assert visible_github_ids == {4}


def test_list_issues_hides_issues_rejected_by_claimability(db):
    now = datetime.now(timezone.utc)
    fresh = (now - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expires = (now + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ")

    store.insert_issue(_issue(10, fresh))
    store.insert_issue(_issue(11, fresh))
    store.upsert_eligibility(
        {
            "github_id": 11,
            "status": "rejected",
            "reason_codes": ["AUTHOR_NOT_MAINTAINER"],
            "evidence": {},
            "state_fingerprint": "fp",
            "verified_at": stamp,
            "expires_at": expires,
        }
    )

    visible_github_ids = {row["github_id"] for row in store.list_issues(limit=50)}

    assert visible_github_ids == {10}
