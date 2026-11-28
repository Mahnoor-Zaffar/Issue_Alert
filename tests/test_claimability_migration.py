import sqlite3

import pytest

from config.settings import settings
from db.store import (
    CLAIMABILITY_MIGRATION_VERSION,
    _validate_claimability_schema,
    add_priority_repo,
    get_connection,
    init_db,
    mark_issue_viewed,
)


def test_migration_is_additive_idempotent_and_preserves_state(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "triage.db")
    init_db()

    issue = {
        "github_id": 4242,
        "title": "Existing issue",
        "html_url": "https://github.com/owner/repo/issues/1",
        "repo_full_name": "owner/repo",
        "repo_clone_url": "https://github.com/owner/repo.git",
    }
    from db.store import insert_issue

    insert_issue(issue)
    with get_connection() as conn:
        issue_row = conn.execute("SELECT id FROM issues WHERE github_id = 4242").fetchone()
    mark_issue_viewed(issue_row["id"])
    add_priority_repo("user/added", is_high_priority=True, is_user_added=True)
    add_priority_repo("bare-org", is_high_priority=True, is_user_added=True)

    with get_connection() as conn:
        before = conn.execute("SELECT viewed_at FROM issues WHERE github_id = 4242").fetchone()["viewed_at"]
        _validate_claimability_schema(conn)
        rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'idx_%eligibility%'"
            )
        }

    init_db()
    with get_connection() as conn:
        after = conn.execute("SELECT viewed_at FROM issues WHERE github_id = 4242").fetchone()["viewed_at"]
        repos = conn.execute(
            "SELECT full_name, is_user_added FROM priority_repos WHERE full_name = 'user/added'"
        ).fetchall()
        orgs = conn.execute(
            "SELECT full_name, is_org, is_user_added FROM priority_repos WHERE full_name = 'bare-org'"
        ).fetchall()
        versions = [row[0] for row in conn.execute("SELECT version FROM schema_migrations")]

    assert before and before == after
    assert repos and repos[0]["is_user_added"] == 1
    assert orgs and orgs[0]["is_org"] == 1 and orgs[0]["is_user_added"] == 1
    assert CLAIMABILITY_MIGRATION_VERSION == rows[0][0]
    assert versions.count(CLAIMABILITY_MIGRATION_VERSION) == 1
    assert {
        "idx_issue_eligibility_status_expires",
        "idx_eligibility_events_github_id_created",
        "idx_eligibility_events_fingerprint",
    } <= indexes


def test_validation_fails_when_an_index_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_path", tmp_path / "broken.db")
    init_db()
    with get_connection() as conn:
        conn.execute("DROP INDEX idx_eligibility_events_fingerprint")
    with pytest.raises(RuntimeError):
        with sqlite3.connect(str(settings.database_path)) as raw:
            _validate_claimability_schema(raw)
