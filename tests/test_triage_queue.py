import pytest

from config.settings import settings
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
