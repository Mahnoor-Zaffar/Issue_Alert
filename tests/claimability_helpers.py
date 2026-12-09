from typing import Any


def make_snapshot(**overrides: Any) -> dict[str, Any]:
    snapshot: dict[str, Any] = {
        "repository": {
            "full_name": "owner/repo",
            "archived": False,
            "disabled": False,
            "source": "graphql",
        },
        "issue": {
            "node_id": "ISSUE_1",
            "number": 7,
            "title": "A good first issue",
            "body": "Details",
            "state": "OPEN",
            "updated_at": "2026-11-29T00:00:00.000000Z",
            "author_login": "maintainer",
            "author_association": "MEMBER",
            "assignee_ids": [],
            "labels": ["good first issue"],
            "is_pull_request": False,
            "source": "graphql",
        },
        "comments": [],
        "timeline": [],
        "linked_prs": [],
        "pagination": {"complete": True, "truncated": []},
        "observed_at": "2026-11-29T00:00:00.000000Z",
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(snapshot.get(key), dict):
            snapshot[key] = {**snapshot[key], **value}
        else:
            snapshot[key] = value
    return snapshot


def make_issue(github_id: int = 101) -> dict[str, Any]:
    return {
        "github_id": github_id,
        "title": "A good first issue",
        "body": "Details",
        "html_url": "https://github.com/owner/repo/issues/7",
        "repo_full_name": "owner/repo",
        "repo_clone_url": "https://github.com/owner/repo.git",
        "labels": [{"name": "good first issue"}],
        "state": "open",
        "is_priority": True,
    }
