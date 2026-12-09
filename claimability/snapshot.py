"""GitHub snapshot client for live claimability verification."""

import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from config.settings import settings
from db.rate_limit_store import save_rate_limit_pool

logger = logging.getLogger(__name__)

GRAPHQL_QUERY = """
query ClaimabilitySnapshot($owner: String!, $repo: String!, $number: Int!) {
  repository(owner: $owner, name: $repo) {
    isArchived
    isDisabled
    issue(number: $number) {
      id
      number
      title
      body
      state
      updatedAt
      authorAssociation
      author { login }
      assignees(first: 100) { nodes { id login } }
      labels(first: 100) { nodes { name } pageInfo { hasNextPage endCursor } }
      comments(first: 100) {
        nodes { id body createdAt authorAssociation author { login } editor { login } }
        pageInfo { hasNextPage endCursor }
      }
      closedByPullRequestsReferences(
        includeClosedPrs: true, excludeUserLinked: false, userLinkedOnly: false, first: 100
      ) {
        nodes { id number state url }
        pageInfo { hasNextPage endCursor }
      }
      timelineItems(first: 100, itemTypes: [
        ISSUE_COMMENT, CONNECTED_EVENT, DISCONNECTED_EVENT,
        CROSS_REFERENCED_EVENT, ASSIGNED_EVENT, LABELED_EVENT
      ]) {
        nodes {
          __typename
          ... on IssueComment { id createdAt author { login } }
          ... on ConnectedEvent {
            id createdAt
            source { ... on PullRequest { id } }
            subject { ... on Issue { id } }
          }
          ... on DisconnectedEvent {
            id createdAt
            source { ... on PullRequest { id } }
            subject { ... on Issue { id } }
          }
          ... on CrossReferencedEvent {
            id createdAt willCloseTarget
            source { ... on PullRequest { id number state url } }
          }
          ... on AssignedEvent { id createdAt actor { login } }
          ... on LabeledEvent { id createdAt label { name } }
        }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
  rateLimit { limit remaining resetAt }
}
"""

_NUMBER_FROM_URL_RE = re.compile(r"/issues/(\d+)")


class SnapshotError(Exception):
    def __init__(self, error_class: str, message: str, *, headers: httpx.Headers | None = None) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.headers = headers or httpx.Headers()


def issue_number(issue: dict[str, Any]) -> int | None:
    raw = issue.get("number")
    if raw is not None:
        try:
            return int(raw)
        except TypeError, ValueError:
            pass
    match = _NUMBER_FROM_URL_RE.search(str(issue.get("html_url") or ""))
    return int(match.group(1)) if match else None


def _body_hash(body: str | None) -> str:
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, str) and value:
        return value
    return None


def _error_class(response: httpx.Response) -> str:
    if response.status_code in (401, 403):
        if response.headers.get("Retry-After") or response.headers.get("X-RateLimit-Remaining") == "0":
            return "secondary_limit"
        return "auth"
    return f"http_{response.status_code}"


def _record_pool(headers: httpx.Headers, default_resource: str = "core") -> dict[str, Any]:
    resource = headers.get("X-RateLimit-Resource") or default_resource
    limit_raw = headers.get("X-RateLimit-Limit")
    remaining_raw = headers.get("X-RateLimit-Remaining")
    reset_raw = headers.get("X-RateLimit-Reset")
    limit = int(limit_raw) if limit_raw and limit_raw.isdigit() else None
    remaining = int(remaining_raw) if remaining_raw and remaining_raw.lstrip("-").isdigit() else None
    reset = int(reset_raw) if reset_raw and reset_raw.isdigit() else None
    if remaining is not None:
        save_rate_limit_pool(resource, limit, remaining, reset)
    return {"resource": resource, "limit": limit, "remaining": remaining, "reset_epoch": reset}


def _graphql_node_id(value: Any) -> str | None:
    if not isinstance(value, dict):
        return None
    node = value.get("node") or value
    if isinstance(node, dict):
        return node.get("id")
    return None


class GitHubSnapshotClient:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={
                "Authorization": f"Bearer {settings.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=10.0,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def fetch(
        self,
        issue: dict[str, Any],
        *,
        previous_evidence: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Fetch one live issue snapshot. GraphQL wins; REST fills gaps only."""
        full_name = str(issue.get("repo_full_name") or "")
        if "/" not in full_name:
            raise SnapshotError("incomplete_snapshot", "Issue has no owner/repo pair")
        owner, repo = full_name.split("/", 1)
        number = issue_number(issue)
        if number is None:
            raise SnapshotError("incomplete_snapshot", "Issue has no GitHub number")

        quota: dict[str, Any] = {"pools": {}}
        graphql = None
        try:
            graphql = await self._graphql(owner, repo, number)
            pool = graphql.get("quota") or {}
            if pool.get("resource"):
                quota["pools"][pool["resource"]] = pool
        except SnapshotError as exc:
            if exc.error_class in {"auth", "secondary_limit"}:
                raise
            logger.warning("GraphQL snapshot failed (%s): %s", exc.error_class, exc)

        snapshot = (
            self._from_graphql(graphql, owner, repo, number) if graphql else self._empty_snapshot(owner, repo, number)
        )
        if not self._graphql_complete(snapshot) or graphql is None:
            # Cached evidence from before the author check has no association; force
            # a full REST response instead of a 304 that would keep it missing.
            fresh_needed = ((previous_evidence or {}).get("issue") or {}).get("author_association") is None
            rest_snapshot, rest_quota, _ = await self._rest(
                owner,
                repo,
                number,
                previous_evidence=previous_evidence,
                etag=None if fresh_needed else (previous_evidence or {}).get("rest_etag"),
                last_modified=None if fresh_needed else (previous_evidence or {}).get("rest_last_modified"),
            )
            quota["pools"].update(rest_quota.get("pools", {}))
            if rest_quota.get("cache_headers"):
                quota["cache_headers"] = rest_quota["cache_headers"]
            self._merge_rest_gaps(snapshot, rest_snapshot)
        snapshot["observed_at"] = _iso(datetime.now(timezone.utc))
        return snapshot, quota

    async def _graphql(self, owner: str, repo: str, number: int) -> dict[str, Any]:
        try:
            response = await self._client.post(
                "/graphql",
                json={"query": GRAPHQL_QUERY, "variables": {"owner": owner, "repo": repo, "number": number}},
            )
        except httpx.TimeoutException as exc:
            raise SnapshotError("timeout", "GraphQL request timed out") from exc
        except httpx.HTTPError as exc:
            raise SnapshotError("network", "GraphQL request failed") from exc
        quota = _record_pool(response.headers)
        if response.status_code in (401, 403):
            raise SnapshotError(_error_class(response), "GitHub rejected the token", headers=response.headers)
        if response.status_code >= 500:
            raise SnapshotError("network", "GitHub GraphQL unavailable", headers=response.headers)
        try:
            payload = response.json()
        except ValueError as exc:
            raise SnapshotError("graphql_error", "GraphQL response was not JSON") from exc
        if payload.get("errors"):
            messages = [str(error.get("message")) for error in payload["errors"]]
            raise SnapshotError("graphql_error", "GraphQL errors: " + "; ".join(messages[:2]))
        data = payload.get("data") or {}
        if not data.get("repository") or not data["repository"].get("issue"):
            raise SnapshotError("incomplete_snapshot", "GraphQL repository or issue missing")
        rate = data.get("rateLimit") or {}
        if rate:
            quota = {
                "resource": "graphql",
                "limit": rate.get("limit"),
                "remaining": rate.get("remaining"),
                "reset_epoch": _reset_epoch(rate.get("resetAt")),
            }
            save_rate_limit_pool(quota["resource"], quota["limit"], quota["remaining"], quota["reset_epoch"])
        return {"data": data, "quota": quota}

    def _from_graphql(self, payload: dict[str, Any], owner: str, repo: str, number: int) -> dict[str, Any]:
        repository = payload["data"]["repository"]
        issue = repository["issue"]
        assignees_connection = issue.get("assignees")
        labels_connection = issue.get("labels")
        comments_connection = issue.get("comments")
        pr_connection = issue.get("closedByPullRequestsReferences")
        timeline_connection = issue.get("timelineItems")
        assignees = (assignees_connection or {}).get("nodes") or []
        labels = (labels_connection or {}).get("nodes") or []
        comment_nodes = (comments_connection or {}).get("nodes") or []
        pr_nodes = (pr_connection or {}).get("nodes") or []
        timeline_nodes = (timeline_connection or {}).get("nodes") or []
        truncated = []
        for key, connection in (
            ("comments", comments_connection),
            ("labels", labels_connection),
            ("linked_prs", pr_connection),
            ("timeline", timeline_connection),
        ):
            if (connection or {}).get("pageInfo", {}).get("hasNextPage"):
                truncated.append(key)

        comments = (
            [
                {
                    "id": node.get("id"),
                    "author_login": (node.get("author") or {}).get("login"),
                    "author_association": node.get("authorAssociation"),
                    "body": node.get("body"),
                    "body_hash": _body_hash(node.get("body")),
                    "created_at": _iso(node.get("createdAt")),
                    "edited": bool(node.get("editor")),
                }
                for node in comment_nodes
            ]
            if comments_connection is not None
            else None
        )
        linked_prs = (
            [
                {
                    "id": node.get("id"),
                    "node_id": node.get("id"),
                    "number": node.get("number"),
                    "state": str(node.get("state") or "").lower(),
                    "url": node.get("url"),
                    "link_source": "linked_pull_request",
                }
                for node in pr_nodes
            ]
            if pr_connection is not None
            else None
        )
        timeline = None
        if timeline_connection is not None:
            timeline = []
            for node in timeline_nodes:
                kind = node.get("__typename") or ""
                source_id = _graphql_node_id(node.get("source"))
                if kind in {"CROSS_REFERENCED_EVENT"} and node.get("source"):
                    source = node["source"].get("node") or node["source"]
                    source_id = source.get("id") if isinstance(source, dict) else source_id
                timeline.append(
                    {
                        "id": node.get("id"),
                        "event_type": kind,
                        "actor": (node.get("actor") or {}).get("login") or (node.get("author") or {}).get("login"),
                        "created_at": _iso(node.get("createdAt")),
                        "source_id": source_id,
                        "target_id": _graphql_node_id(node.get("subject")),
                        "will_close_target": bool(node.get("willCloseTarget")),
                        "label": (node.get("label") or {}).get("name"),
                    }
                )
        return {
            "repository": {
                "full_name": f"{owner}/{repo}",
                "archived": repository.get("isArchived"),
                "disabled": repository.get("isDisabled"),
                "source": "graphql",
            },
            "issue": {
                "node_id": issue.get("id"),
                "number": issue.get("number") or number,
                "title": issue.get("title"),
                "body": issue.get("body"),
                "state": issue.get("state"),
                "updated_at": _iso(issue.get("updatedAt")),
                "author_login": (issue.get("author") or {}).get("login"),
                "author_association": issue.get("authorAssociation"),
                "assignee_ids": (
                    [node.get("id") for node in assignees if node.get("id")]
                    if assignees_connection is not None
                    else None
                ),
                "labels": (
                    [node.get("name") for node in labels if node.get("name")] if labels_connection is not None else None
                ),
                "is_pull_request": False,
                "source": "graphql",
            },
            "comments": comments,
            "timeline": timeline,
            "linked_prs": linked_prs,
            "pagination": {"complete": not truncated, "truncated": truncated},
            "observed_at": None,
        }

    def _empty_snapshot(self, owner: str, repo: str, number: int) -> dict[str, Any]:
        return {
            "repository": {"full_name": f"{owner}/{repo}", "archived": None, "disabled": None, "source": None},
            "issue": {
                "node_id": None,
                "number": number,
                "title": None,
                "body": None,
                "state": None,
                "updated_at": None,
                "author_login": None,
                "author_association": None,
                "assignee_ids": None,
                "labels": None,
                "is_pull_request": None,
                "source": None,
            },
            "comments": None,
            "timeline": None,
            "linked_prs": None,
            "pagination": {"complete": False, "truncated": ["graphql"]},
            "observed_at": None,
        }

    def _graphql_complete(self, snapshot: dict[str, Any]) -> bool:
        issue = snapshot.get("issue") or {}
        repository = snapshot.get("repository") or {}
        return (
            all(
                value is not None
                for value in (
                    issue.get("state"),
                    issue.get("title"),
                    issue.get("author_association"),
                    issue.get("assignee_ids"),
                    issue.get("labels"),
                    repository.get("archived"),
                    repository.get("disabled"),
                )
            )
            and snapshot.get("comments") is not None
            and snapshot.get("timeline") is not None
            and snapshot.get("linked_prs") is not None
        )

    async def _rest(
        self,
        owner: str,
        repo: str,
        number: int,
        *,
        previous_evidence: dict[str, Any] | None,
        etag: str | None,
        last_modified: str | None,
    ) -> tuple[dict[str, Any], dict[str, Any], bool]:
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        paths = {
            "issue": f"/repos/{owner}/{repo}/issues/{number}",
            "comments": f"/repos/{owner}/{repo}/issues/{number}/comments",
            "timeline": f"/repos/{owner}/{repo}/issues/{number}/timeline",
            "repository": f"/repos/{owner}/{repo}",
        }
        values: dict[str, Any] = {}
        quota: dict[str, Any] = {"pools": {}, "cache_headers": {}}
        truncated: list[str] = []
        cached_sections: set[str] = set()
        cached = self._from_previous_evidence(previous_evidence, owner, repo, number) if previous_evidence else None
        for name, path in paths.items():
            try:
                response = await self._client.get(path, headers=headers)
            except httpx.TimeoutException as exc:
                raise SnapshotError("timeout", f"REST {name} timed out") from exc
            except httpx.HTTPError as exc:
                raise SnapshotError("network", f"REST {name} failed") from exc
            pool = _record_pool(response.headers)
            if pool.get("resource"):
                quota["pools"][pool["resource"]] = pool
            if name == "issue" and response.status_code != 304:
                etag = response.headers.get("ETag")
                last_modified = response.headers.get("Last-Modified")
                if etag:
                    quota["cache_headers"]["etag"] = etag
                if last_modified:
                    quota["cache_headers"]["last_modified"] = last_modified
            if response.status_code == 304:
                cached_sections.add(name)
                continue
            if response.status_code in (401, 403):
                raise SnapshotError(_error_class(response), "GitHub rejected the token", headers=response.headers)
            if response.status_code == 404:
                raise SnapshotError("incomplete_snapshot", f"REST {name} not found")
            if response.status_code >= 500:
                raise SnapshotError("network", f"REST {name} unavailable")
            try:
                values[name] = response.json()
            except ValueError as exc:
                raise SnapshotError("incomplete_snapshot", f"REST {name} was not JSON") from exc
            if name in {"comments", "timeline"}:
                link = response.headers.get("Link", "")
                if 'rel="next"' in link:
                    truncated.append(name)
        if cached:
            for name in cached_sections:
                if name == "issue":
                    values.setdefault("issue", cached["issue"])
                elif name == "repository":
                    values.setdefault("repository", cached["repository"])
                else:
                    values.setdefault(name, cached.get(name) or [])

        issue = values.get("issue") or {}
        repository = values.get("repository") or {}
        comments = [
            {
                "id": node.get("id"),
                "author_login": (node.get("user") or {}).get("login"),
                "author_association": node.get("author_association"),
                "body": node.get("body"),
                "body_hash": node.get("body_hash") or _body_hash(node.get("body")),
                "created_at": _iso(node.get("created_at")),
                "edited": bool(
                    node.get("updated_at") and node.get("created_at") and node["updated_at"] != node["created_at"]
                ),
            }
            for node in (values.get("comments") or [])
        ]
        timeline = [
            {
                "id": node.get("id"),
                "event_type": str(node.get("event") or "").upper(),
                "actor": (node.get("actor") or {}).get("login"),
                "created_at": _iso(node.get("created_at")),
                "source_id": str((node.get("source") or {}).get("id") or "") or None,
                "target_id": str((node.get("subject") or {}).get("id") or "") or None,
                "will_close_target": bool(node.get("will_close_target")),
                "label": node.get("label"),
            }
            for node in (values.get("timeline") or [])
        ]
        assignee = issue.get("assignee")
        if assignee:
            assignees = [assignee.get("id")]
        elif issue.get("assignee_ids") is not None:
            assignees = list(issue.get("assignee_ids") or [])
        else:
            assignees = []
        snapshot = {
            "repository": {
                "full_name": f"{owner}/{repo}",
                "archived": repository.get("archived"),
                "disabled": repository.get("disabled"),
                "source": "rest",
            },
            "issue": {
                "node_id": issue.get("node_id") or issue.get("id"),
                "number": issue.get("number") or number,
                "title": issue.get("title"),
                "body": issue.get("body"),
                "state": issue.get("state"),
                "updated_at": _iso(issue.get("updated_at")),
                "author_login": (issue.get("user") or {}).get("login"),
                "author_association": issue.get("author_association"),
                "assignee_ids": assignees,
                "labels": [
                    label.get("name") if isinstance(label, dict) else label
                    for label in (issue.get("labels") or [])
                    if (label.get("name") if isinstance(label, dict) else label)
                ],
                "is_pull_request": "pull_request" in issue,
                "source": "rest",
            },
            "comments": comments,
            "timeline": timeline,
            "linked_prs": (cached or {}).get("linked_prs") or [],
            "pagination": {"complete": not truncated, "truncated": truncated},
            "observed_at": None,
        }
        return snapshot, quota, bool(cached_sections)

    def _merge_rest_gaps(self, snapshot: dict[str, Any], rest: dict[str, Any]) -> None:
        """GraphQL wins; REST only fills fields GraphQL left missing."""
        for section in ("issue", "repository"):
            for key, value in (rest.get(section) or {}).items():
                current = (snapshot.get(section) or {}).get(key)
                if current is None:
                    snapshot[section][key] = value
        for key in ("comments", "timeline", "linked_prs"):
            if snapshot.get(key) is None:
                snapshot[key] = rest.get(key) or []
        if not (snapshot.get("pagination") or {}).get("truncated"):
            snapshot["pagination"] = rest.get("pagination") or snapshot.get("pagination")
        if snapshot.get("issue", {}).get("is_pull_request") is None:
            snapshot["issue"]["is_pull_request"] = rest.get("issue", {}).get("is_pull_request")

    def _from_previous_evidence(self, evidence: dict[str, Any], owner: str, repo: str, number: int) -> dict[str, Any]:
        repository = evidence.get("repository") or {}
        issue = evidence.get("issue") or {}
        return {
            "repository": {
                "full_name": f"{owner}/{repo}",
                "archived": repository.get("archived"),
                "disabled": repository.get("disabled"),
                "source": "rest_cache",
            },
            "issue": {
                "node_id": issue.get("node_id"),
                "number": issue.get("number") or number,
                "title": issue.get("title"),
                "body": issue.get("body"),
                "state": issue.get("state"),
                "updated_at": issue.get("updated_at"),
                "author_login": issue.get("author_login"),
                "author_association": issue.get("author_association"),
                "assignee_ids": issue.get("assignee_ids"),
                "labels": issue.get("labels"),
                "is_pull_request": issue.get("is_pull_request", False),
                "source": "rest_cache",
            },
            "comments": evidence.get("comments") or [],
            "timeline": [
                {
                    **event,
                    "will_close_target": event.get("will_close_target", False),
                    "label": event.get("label"),
                }
                for event in (evidence.get("timeline") or [])
            ],
            "linked_prs": [
                {
                    **(pr or {}),
                    "node_id": (pr or {}).get("node_id") or (pr or {}).get("id"),
                }
                for pr in (evidence.get("linked_prs") or [])
            ],
            "pagination": evidence.get("pagination") or {"complete": True, "truncated": []},
            "observed_at": evidence.get("observed_at"),
        }


def _reset_epoch(value: Any) -> int | None:
    if not value:
        return None
    moment = parse_reset(value)
    return int(moment.timestamp()) if moment else None


def parse_reset(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except TypeError, ValueError:
        return None
