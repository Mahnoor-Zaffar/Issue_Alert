import httpx
import pytest

from claimability import snapshot as snapshot_module
from claimability.snapshot import GitHubSnapshotClient, SnapshotError
from tests.claimability_helpers import make_issue


class FakeAsyncClient:
    def __init__(self, graphql_response, rest_responses):
        self.graphql_response = graphql_response
        self.rest_responses = rest_responses
        self.paths: list[str] = []

    async def post(self, url, **kwargs):
        self.paths.append(url)
        return self.graphql_response

    async def get(self, path, **kwargs):
        self.paths.append(path)
        return self.rest_responses[path]

    async def aclose(self):
        return None


def graphql_response(*, archived=None, timeline=True, linked_prs=True):
    issue = {
        "id": "ISSUE_1",
        "number": 7,
        "title": "GraphQL title",
        "body": "GraphQL body",
        "state": "OPEN",
        "updatedAt": "2026-11-29T00:00:00Z",
        "authorAssociation": "MEMBER",
        "author": {"login": "maintainer"},
        "assignees": {"nodes": []},
        "labels": {"nodes": [{"name": "good first issue"}], "pageInfo": {"hasNextPage": False}},
        "comments": {"nodes": [], "pageInfo": {"hasNextPage": False}},
    }
    if linked_prs:
        issue["closedByPullRequestsReferences"] = {
            "nodes": [],
            "pageInfo": {"hasNextPage": False},
        }
    if timeline:
        issue["timelineItems"] = {"nodes": [], "pageInfo": {"hasNextPage": False}}
    return httpx.Response(
        200,
        json={
            "data": {
                "repository": {
                    "isArchived": archived,
                    "isDisabled": False,
                    "issue": issue,
                },
                "rateLimit": {
                    "limit": 5000,
                    "remaining": 4000,
                    "resetAt": "2026-11-29T01:00:00Z",
                },
            }
        },
    )


def rest_responses(*, issue_status=200, issue_state="CLOSED"):
    headers = {"ETag": '"issue-7"', "Last-Modified": "Sun, 29 Nov 2026 00:00:00 GMT"}
    return {
        "/repos/owner/repo/issues/7": httpx.Response(
            issue_status,
            json={
                "number": 7,
                "state": issue_state,
                "title": "REST title",
                "body": "REST body",
                "user": {"login": "maintainer"},
                "author_association": "MEMBER",
                "assignee": None,
                "labels": [{"name": "help wanted"}],
            },
            headers=headers,
        ),
        "/repos/owner/repo/issues/7/comments": httpx.Response(200, json=[]),
        "/repos/owner/repo/issues/7/timeline": httpx.Response(200, json=[]),
        "/repos/owner/repo": httpx.Response(200, json={"archived": False}),
    }


async def test_graphql_wins_over_rest_and_rest_validators_are_stored(monkeypatch):
    monkeypatch.setattr(snapshot_module, "save_rate_limit_pool", lambda *args, **kwargs: None)
    client = GitHubSnapshotClient(FakeAsyncClient(graphql_response(archived=None), rest_responses()))

    snapshot, quota = await client.fetch(make_issue())

    assert snapshot["issue"]["state"] == "OPEN"
    assert snapshot["issue"]["title"] == "GraphQL title"
    assert snapshot["issue"]["labels"] == ["good first issue"]
    assert snapshot["issue"]["author_association"] == "MEMBER"
    assert snapshot["issue"]["author_login"] == "maintainer"
    assert snapshot["issue"]["source"] == "graphql"
    assert snapshot["repository"]["archived"] is False
    assert quota["cache_headers"]["etag"] == '"issue-7"'
    await client.close()


async def test_graphql_uses_supported_rate_limit_fields(monkeypatch):
    rate_fields = snapshot_module.GRAPHQL_QUERY.split("rateLimit", 1)[1].split("}", 1)[0]
    assert "resource" not in rate_fields

    saved: list[tuple] = []
    monkeypatch.setattr(snapshot_module, "save_rate_limit_pool", lambda *args: saved.append(args))
    client = GitHubSnapshotClient(FakeAsyncClient(graphql_response(), rest_responses()))

    snapshot, quota = await client.fetch(make_issue())

    assert snapshot["issue"]["source"] == "graphql"
    assert quota["pools"]["graphql"]["resource"] == "graphql"
    assert saved[0][:3] == ("graphql", 5000, 4000)
    await client.close()


def rest_not_modified_responses():
    headers = {"ETag": '"issue-7"', "Last-Modified": "Sun, 29 Nov 2026 00:00:00 GMT"}
    return {
        "/repos/owner/repo/issues/7": httpx.Response(304, headers=headers),
        "/repos/owner/repo/issues/7/comments": httpx.Response(304, headers=headers),
        "/repos/owner/repo/issues/7/timeline": httpx.Response(304, headers=headers),
        "/repos/owner/repo": httpx.Response(304, headers=headers),
    }


async def test_not_modified_rest_preserves_graphql_and_reuses_cached_evidence(monkeypatch):
    monkeypatch.setattr(snapshot_module, "save_rate_limit_pool", lambda *args, **kwargs: None)
    previous_evidence = {
        "observed_at": "2026-11-29T00:00:00.000000Z",
        "repository": {"full_name": "owner/repo", "archived": False, "disabled": False},
        "issue": {
            "node_id": "ISSUE_1",
            "number": 7,
            "title": "Cached title",
            "state": "OPEN",
            "assignee_ids": [],
            "labels": ["good first issue"],
            "is_pull_request": False,
        },
        "comments": [],
        "timeline": [
            {
                "id": "E1",
                "event_type": "CROSS_REFERENCED_EVENT",
                "created_at": "2026-11-29T00:02:00Z",
                "source_id": "PR_1",
                "target_id": "ISSUE_1",
                "will_close_target": True,
            }
        ],
        "linked_prs": [{"id": "PR_1", "state": "OPEN", "number": 1, "url": "https://github.com/o/r/pull/1"}],
        "pagination": {"complete": True, "truncated": []},
    }
    client = GitHubSnapshotClient(
        FakeAsyncClient(
            graphql_response(archived=None, timeline=False, linked_prs=False), rest_not_modified_responses()
        )
    )

    snapshot, _ = await client.fetch(make_issue(), previous_evidence=previous_evidence)

    assert snapshot["issue"]["title"] == "GraphQL title"
    assert snapshot["issue"]["state"] == "OPEN"
    assert snapshot["issue"]["source"] == "graphql"
    assert snapshot["repository"]["archived"] is False
    assert snapshot["timeline"][0]["will_close_target"] is True
    assert snapshot["linked_prs"][0]["id"] == "PR_1"
    await client.close()


async def test_rest_failure_after_graphql_gap_is_uncertain(monkeypatch):
    monkeypatch.setattr(snapshot_module, "save_rate_limit_pool", lambda *args, **kwargs: None)
    responses = rest_responses(issue_status=500)
    client = GitHubSnapshotClient(FakeAsyncClient(graphql_response(archived=None), responses))

    with pytest.raises(SnapshotError) as excinfo:
        await client.fetch(make_issue())

    assert excinfo.value.error_class == "network"
    await client.close()
