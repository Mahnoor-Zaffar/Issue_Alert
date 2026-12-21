"""Pure claimability policy. No network, database, or language model access."""

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from config.settings import settings
from daemon.target_filters import passes_target_filter

SNAPSHOT_VERSION = 2
FINGERPRINT_VERSION = 2

REASON_CODES = (
    "NOT_OPEN",
    "IS_PULL_REQUEST",
    "HAS_ASSIGNEE",
    "HAS_COMMENTS",
    "MAINTAINER_CLAIM_PHRASE",
    "LINKED_PR_OPEN",
    "LINKED_PR_CLOSED",
    "LINKED_PR_MERGED",
    "NO_ELIGIBLE_LABEL",
    "AUTHOR_NOT_MAINTAINER",
    "TOPIC_FILTER_REJECT",
    "REPO_ARCHIVED",
    "CONTRIBUTOR_WORK",
    "ALREADY_REJECTED_SAME_STATE",
    "STALE_RESULT",
    "VERIFICATION_FAILED",
    "INCOMPLETE_SNAPSHOT",
    "RATE_LIMIT_EXHAUSTED",
)

MAINTAINER_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
ELIGIBLE_LABELS = frozenset(
    {
        "good first issue",
        "help wanted",
        "bug",
        "enhancement",
        "gsoc2027:pre",
        "research",
        "investigation",
        "spike",
        "rfc",
        "proposal",
        "design",
        "architecture",
        "security",
        "performance",
        "reliability",
        "resilience",
        "critical",
        "high priority",
        "breaking change",
        "privacy",
        "compliance",
        "infrastructure",
        "platform",
        "database",
        "migration",
        "epic",
        "initiative",
        "core",
        "internals",
        "api design",
        "concurrency",
        "distributed systems",
        "accessibility",
        "developer experience",
        "tooling",
        "observability",
        "technical debt",
        "refactor",
        "documentation",
    }
)
LABEL_ALIASES = {
    "good-first-issue": "good first issue",
    "type:good first issue": "good first issue",
    "help-wanted": "help wanted",
    "type:bug": "bug",
    "issue:bug": "bug",
    "kind:bug": "bug",
    "area:bug": "bug",
    "c:bug": "bug",
    "bug:confirmed": "bug",
    "confirmed": "bug",
    "type:enhancement": "enhancement",
    "issue:enhancement": "enhancement",
    "kind:enhancement": "enhancement",
    "c:enhancement": "enhancement",
    "rfc / proposal": "rfc",
    "feature request": "enhancement",
    "kind:feature": "enhancement",
    "type:feature": "enhancement",
    "kind:documentation": "documentation",
    "type:documentation": "documentation",
    "docs": "documentation",
    "kind:refactor": "refactor",
    "tech-debt": "technical debt",
    "tech debt": "technical debt",
    "dx": "developer experience",
    "a11y": "accessibility",
    "perf": "performance",
    "arch": "architecture",
    "sec": "security",
}
WORK_LABELS = frozenset({"claimed", "in progress", "assigned", "wip"})

_TOPIC_FILTER_VERSION = "target-filters-1"
_LABEL_CONFIG_VERSION = "eligible-labels-4"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        text = value.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except TypeError, ValueError:
        return None


def body_hash(body: str | None) -> str:
    text = body or ""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_label_name(name: str) -> str:
    """Normalize case and spacing around the namespace separator.

    GitHub labels use both ``type: bug`` and ``type:bug``; treat them as the
    same label so eligibility does not depend on whitespace style.
    """
    return re.sub(r"\s*:\s*", ":", name.strip().lower())


def canonical_labels(labels: list[Any]) -> list[str]:
    names: list[str] = []
    for label in labels or []:
        name = label.get("name") if isinstance(label, dict) else label
        if not isinstance(name, str):
            continue
        lowered = _normalize_label_name(name)
        resolved = LABEL_ALIASES.get(lowered, lowered)
        if resolved not in names:
            names.append(resolved)
    return sorted(names)


def compiled_claim_patterns(patterns: list[str] | None = None) -> list[tuple[str, re.Pattern[str]]]:
    source = patterns if patterns is not None else settings.claimability_claim_patterns
    return [
        (f"claim-{index}", re.compile(pattern, re.IGNORECASE | re.MULTILINE)) for index, pattern in enumerate(source)
    ]


def first_claim_pattern(body: str | None, patterns: list[tuple[str, re.Pattern[str]]]) -> str | None:
    text = body or ""
    for pattern_id, pattern in patterns:
        if pattern.search(text):
            return pattern_id
    return None


def _ordered(codes: list[str]) -> list[str]:
    present = set(codes)
    return [code for code in REASON_CODES if code in present]


def _history_summary(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Compact history for evidence storage.

    Storing the full previous evidence made each decision recursively embed the
    prior 20 decisions, which grew the database by hundreds of megabytes per
    event. Keep only the fields the policy and UI actually read.
    """
    summary: list[dict[str, Any]] = []
    for event in (history or [])[:20]:
        entry = {
            "id": event.get("id"),
            "event_type": event.get("event_type"),
            "status": event.get("status"),
            "reason_codes": event.get("reason_codes") or [],
            "state_fingerprint": event.get("state_fingerprint"),
            "created_at": event.get("created_at"),
            "channel": event.get("channel"),
        }
        event_evidence = event.get("evidence")
        if isinstance(event_evidence, dict):
            dedupe = event_evidence.get("dedupe")
            if dedupe:
                entry["evidence"] = {"dedupe": dedupe}
        summary.append(entry)
    return summary


def build_state_fingerprint(snapshot: dict[str, Any]) -> str:
    """Versioned SHA-256 over the named canonical GitHub inputs."""
    issue = snapshot.get("issue") or {}
    repository = snapshot.get("repository") or {}
    pagination = snapshot.get("pagination") or {}
    comments = []
    for comment in snapshot.get("comments") or []:
        comments.append(
            {
                "id": comment.get("id"),
                "body_hash": comment.get("body_hash") or body_hash(comment.get("body")),
                "author_association": comment.get("author_association"),
            }
        )
    timeline_ids = sorted(str(event.get("id")) for event in (snapshot.get("timeline") or []))
    linked = sorted(
        {f"{pr.get('id')}:{str(pr.get('state') or '').lower()}" for pr in (snapshot.get("linked_prs") or [])}
    )
    payload = {
        "version": FINGERPRINT_VERSION,
        "issue_state": str(issue.get("state") or "").lower(),
        "author_association": str(issue.get("author_association") or "").upper(),
        "assignee_ids": sorted(str(value) for value in (issue.get("assignee_ids") or [])),
        "labels": canonical_labels(issue.get("labels") or []),
        "comments": comments,
        "timeline_event_ids": timeline_ids,
        "linked_prs": linked,
        "repository_archived": bool(repository.get("archived")),
        "repository_disabled": bool(repository.get("disabled")),
        "topic_filter_version": _TOPIC_FILTER_VERSION,
        "eligible_label_config_version": _LABEL_CONFIG_VERSION,
        "claim_pattern_config_version": hashlib.sha256(
            json.dumps(settings.claimability_claim_patterns, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        "pagination_complete": bool(pagination.get("complete")),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def snapshot_is_complete(snapshot: dict[str, Any]) -> bool:
    pagination = snapshot.get("pagination") or {}
    if not pagination.get("complete") or pagination.get("truncated"):
        return False
    issue = snapshot.get("issue") or {}
    repository = snapshot.get("repository") or {}
    required_issue = ("state", "number", "title", "author_association")
    if any(issue.get(field) is None for field in required_issue):
        return False
    if repository.get("full_name") is None or repository.get("archived") is None:
        return False
    if snapshot.get("comments") is None or snapshot.get("timeline") is None or snapshot.get("linked_prs") is None:
        return False
    if not snapshot.get("observed_at"):
        return False
    return True


def _active_linked_prs(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve links from GraphQL PRs plus timeline connect/disconnect events."""
    issue_node_id = (snapshot.get("issue") or {}).get("node_id")
    prs = {str(pr.get("node_id") or pr.get("id")): dict(pr) for pr in (snapshot.get("linked_prs") or [])}
    active: dict[str, str] = {key: "linked_pull_request" for key, pr in prs.items() if not pr.get("disconnected")}
    events = sorted(
        snapshot.get("timeline") or [],
        key=lambda event: (str(event.get("created_at") or ""), str(event.get("id") or "")),
    )
    for event in events:
        event_type = str(event.get("event_type") or "").upper()
        source_id = str(event.get("source_id") or "")
        subject_id = str(event.get("target_id") or "")
        if subject_id and issue_node_id and subject_id != str(issue_node_id):
            continue
        if event_type == "CONNECTED_EVENT":
            active[source_id] = "connected_event"
        elif event_type == "DISCONNECTED_EVENT":
            active.pop(source_id, None)
        elif event_type == "CROSS_REFERENCED_EVENT" and event.get("will_close_target"):
            active[source_id] = "cross_referenced_event"
    result = []
    for key, source in active.items():
        pr = dict(prs.get(key) or {})
        if not pr:
            pr = {"id": key, "number": None, "state": None, "url": None}
        pr["link_source"] = source
        pr["active"] = True
        result.append(pr)
    return result


def _evidence_checks(
    *,
    issue: dict[str, Any],
    repository: dict[str, Any],
    counted_comments: list[dict[str, Any]],
    effective_labels: list[str],
    topic_ok: bool,
    author_ok: bool,
    endorsed: bool,
    active_links: list[dict[str, Any]],
    contributor_work: list[str],
    claim_hits: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        "NOT_OPEN": {
            "ok": str(issue.get("state") or "").lower() == "open",
            "observed": issue.get("state"),
            "source": "graphql_or_rest",
        },
        "IS_PULL_REQUEST": {
            "ok": not bool(issue.get("is_pull_request")),
            "observed": bool(issue.get("is_pull_request")),
            "source": "graphql_or_rest",
        },
        "HAS_ASSIGNEE": {
            "ok": not bool(issue.get("assignee_ids")),
            "observed": issue.get("assignee_ids") or [],
            "source": "graphql_or_rest",
        },
        "HAS_COMMENTS": {"ok": not counted_comments, "observed": len(counted_comments), "source": "comments"},
        "MAINTAINER_CLAIM_PHRASE": {
            "ok": not claim_hits,
            "observed": [hit["matched_pattern_id"] for hit in claim_hits],
            "source": "comment_patterns",
        },
        "LINKED_PR_OPEN": {
            "ok": not any(str(pr.get("state") or "").lower() == "open" for pr in active_links),
            "observed": [pr.get("id") for pr in active_links if str(pr.get("state") or "").lower() == "open"],
            "source": "linked_pull_requests_and_timeline",
        },
        "LINKED_PR_CLOSED": {
            "ok": not any(str(pr.get("state") or "").lower() == "closed" for pr in active_links),
            "observed": [pr.get("id") for pr in active_links if str(pr.get("state") or "").lower() == "closed"],
            "source": "linked_pull_requests_and_timeline",
        },
        "LINKED_PR_MERGED": {
            "ok": not any(str(pr.get("state") or "").lower() == "merged" for pr in active_links),
            "observed": [pr.get("id") for pr in active_links if str(pr.get("state") or "").lower() == "merged"],
            "source": "linked_pull_requests_and_timeline",
        },
        "NO_ELIGIBLE_LABEL": {
            "ok": bool(ELIGIBLE_LABELS & set(effective_labels)),
            "observed": effective_labels,
            "source": "issue_labels",
        },
        "AUTHOR_NOT_MAINTAINER": {
            "ok": author_ok,
            "observed": {
                "author_login": issue.get("author_login"),
                "author_association": issue.get("author_association"),
                "maintainer_endorsement": endorsed,
            },
            "source": "graphql_or_rest",
        },
        "TOPIC_FILTER_REJECT": {"ok": topic_ok, "observed": topic_ok, "source": "target_filters"},
        "REPO_ARCHIVED": {
            "ok": not bool(repository.get("archived") or repository.get("disabled")),
            "observed": {"archived": repository.get("archived"), "disabled": repository.get("disabled")},
            "source": "repository",
        },
        "CONTRIBUTOR_WORK": {
            "ok": not contributor_work,
            "observed": contributor_work,
            "source": "labels_timeline_and_comments",
        },
    }


def _notification_sent_for_state(
    history: list[dict[str, Any]],
    fingerprint: str,
    last_notified_fingerprint: str | None,
    channels: tuple[str, ...] | list[str] | None,
) -> bool:
    if not channels:
        return False
    sent_channels: set[str] = set()
    for event in history:
        if event.get("event_type") != "notification_sent" or event.get("state_fingerprint") != fingerprint:
            continue
        dedupe = (event.get("evidence") or {}).get("dedupe") or {}
        if isinstance(dedupe, dict):
            sentinel = dedupe.get("last_notified_fingerprint")
            channel = dedupe.get("channel") or event.get("channel")
        elif isinstance(dedupe, list) and len(dedupe) >= 4:
            sentinel = dedupe[3]
            channel = dedupe[2] or event.get("channel")
        else:
            sentinel = None
            channel = event.get("channel")
        if sentinel is None and isinstance(dedupe, list) and len(dedupe) >= 4:
            sentinel = fingerprint
        if sentinel == last_notified_fingerprint and channel:
            sent_channels.add(str(channel))
    return set(channels) <= sent_channels


def evaluate_snapshot(
    snapshot: dict[str, Any],
    *,
    github_id: int,
    history: list[dict[str, Any]] | None = None,
    patterns: list[str] | None = None,
    target_key: str | None = None,
    last_notified_fingerprint: str | None = None,
    notification_channels: tuple[str, ...] | list[str] | None = ("dashboard", "macos"),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply the policy to a live snapshot. Never reads GitHub or the database."""
    now = now or utc_now()
    history = history or []
    issue = snapshot.get("issue") or {}
    repository = snapshot.get("repository") or {}
    pagination = snapshot.get("pagination") or {}
    observed_at = snapshot.get("observed_at") or to_iso(now)
    fingerprint = build_state_fingerprint(snapshot)

    if not snapshot_is_complete(snapshot):
        return {
            "github_id": github_id,
            "status": "uncertain",
            "reason_codes": ["INCOMPLETE_SNAPSHOT"],
            "evidence": {
                "snapshot_version": SNAPSHOT_VERSION,
                "observed_at": observed_at,
                "repository": repository,
                "issue": issue,
                "checks": {},
                "comments": [],
                "timeline": [],
                "linked_prs": [],
                "pagination": pagination,
                "history": _history_summary(history),
            },
            "state_fingerprint": fingerprint,
            "verified_at": to_iso(now),
            "expires_at": to_iso(now + timedelta(minutes=settings.claimability_freshness_minutes)),
            "prepared_claim_comment": None,
        }

    compiled = compiled_claim_patterns(patterns)
    comment_evidence = []
    counted_comments = []
    maintainer_comments = []
    for comment in snapshot.get("comments") or []:
        association = str(comment.get("author_association") or "").upper()
        ignored = association in MAINTAINER_ASSOCIATIONS
        pattern_id = first_claim_pattern(comment.get("body"), compiled)
        entry = {
            "id": comment.get("id"),
            "author_login": comment.get("author_login"),
            "author_association": association,
            "body_hash": comment.get("body_hash") or body_hash(comment.get("body")),
            "ignored": ignored,
            "matched_pattern_id": pattern_id,
        }
        comment_evidence.append(entry)
        if ignored:
            maintainer_comments.append(entry)
        else:
            counted_comments.append(entry)

    claim_hits = [entry for entry in comment_evidence if entry["matched_pattern_id"]]
    author_association = str(issue.get("author_association") or "").upper()
    endorsed = bool(maintainer_comments)
    author_ok = author_association in MAINTAINER_ASSOCIATIONS or endorsed
    active_links = _active_linked_prs(snapshot)
    link_evidence = []
    for pr in snapshot.get("linked_prs") or []:
        active = any(str(item.get("id")) == str(pr.get("id")) for item in active_links)
        link_evidence.append(
            {
                "id": pr.get("id"),
                "number": pr.get("number"),
                "state": pr.get("state"),
                "url": pr.get("url"),
                "link_source": pr.get("link_source") or ("linked_pull_request" if active else "history"),
                "active": active,
            }
        )
    for item in active_links:
        if not any(str(entry["id"]) == str(item.get("id")) for entry in link_evidence):
            link_evidence.append(
                {
                    "id": item.get("id"),
                    "number": item.get("number"),
                    "state": item.get("state"),
                    "url": item.get("url"),
                    "link_source": item.get("link_source"),
                    "active": True,
                }
            )

    effective_labels = canonical_labels(issue.get("labels") or [])
    issue_for_filter = {
        "title": issue.get("title"),
        "body": issue.get("body"),
        "repo_full_name": repository.get("full_name"),
        "labels": effective_labels,
    }
    topic_ok = passes_target_filter(issue_for_filter, target_key)

    contributor_work: list[str] = []
    if sorted(set(effective_labels) & WORK_LABELS):
        contributor_work.append("label")
    if any(
        str(event.get("event_type") or "").upper() == "ASSIGNED_EVENT" for event in (snapshot.get("timeline") or [])
    ):
        contributor_work.append("timeline")
    if any(
        str(event.get("event_type") or "").upper() == "LABELED_EVENT"
        and bool(set(canonical_labels([event.get("label") or {}])) & WORK_LABELS)
        for event in (snapshot.get("timeline") or [])
    ):
        contributor_work.append("label_timeline")
    if counted_comments:
        contributor_work.append("comment")
    if active_links:
        contributor_work.append("linked_pr")
    if claim_hits:
        contributor_work.append("claim_phrase")
    if issue.get("assignee_ids"):
        contributor_work.append("assignee")

    codes: list[str] = []
    if str(issue.get("state") or "").lower() != "open":
        codes.append("NOT_OPEN")
    if issue.get("is_pull_request"):
        codes.append("IS_PULL_REQUEST")
    if issue.get("assignee_ids"):
        codes.append("HAS_ASSIGNEE")
    if counted_comments:
        codes.append("HAS_COMMENTS")
    if claim_hits:
        codes.append("MAINTAINER_CLAIM_PHRASE")
    for pr in active_links:
        state = str(pr.get("state") or "").lower()
        if state == "open":
            codes.append("LINKED_PR_OPEN")
        elif state == "closed":
            codes.append("LINKED_PR_CLOSED")
        elif state == "merged":
            codes.append("LINKED_PR_MERGED")
    if not ELIGIBLE_LABELS & set(effective_labels):
        codes.append("NO_ELIGIBLE_LABEL")
    if not author_ok:
        codes.append("AUTHOR_NOT_MAINTAINER")
    if not topic_ok:
        codes.append("TOPIC_FILTER_REJECT")
    if repository.get("archived") or repository.get("disabled"):
        codes.append("REPO_ARCHIVED")
    if contributor_work:
        codes.append("CONTRIBUTOR_WORK")

    # Notification dedupe is not a claimability failure. An issue that was
    # alerted for this state stays eligible (see the state transitions in the
    # spec); the dispatcher uses this flag to avoid sending twice.
    already_alerted = _notification_sent_for_state(
        history, fingerprint, last_notified_fingerprint, notification_channels
    )
    if codes and any(
        event.get("event_type") == "decision"
        and event.get("status") == "rejected"
        and event.get("state_fingerprint") == fingerprint
        for event in history
    ):
        codes.append("ALREADY_REJECTED_SAME_STATE")

    ordered_codes = _ordered(codes)
    status = "rejected" if ordered_codes else "eligible"
    verified_at = to_iso(now)
    expires_at = to_iso(now + timedelta(minutes=settings.claimability_freshness_minutes))
    prepared_comment = None
    if status == "eligible":
        prepared_comment = settings.claimability_claim_comment_template.format(
            issue_title=issue.get("title") or "",
            repo_name=repository.get("full_name") or "",
            verified_at=verified_at,
        )

    evidence = {
        "snapshot_version": SNAPSHOT_VERSION,
        "observed_at": observed_at,
        "repository": {
            "full_name": repository.get("full_name"),
            "archived": bool(repository.get("archived")),
            "disabled": bool(repository.get("disabled")),
            "source": repository.get("source"),
        },
        "issue": {
            "node_id": issue.get("node_id"),
            "state": issue.get("state"),
            "number": issue.get("number"),
            "author_login": issue.get("author_login"),
            "author_association": author_association,
            "assignee_ids": issue.get("assignee_ids") or [],
            "labels": effective_labels,
            "source": issue.get("source"),
        },
        "checks": _evidence_checks(
            issue=issue,
            repository=repository,
            counted_comments=counted_comments,
            effective_labels=effective_labels,
            topic_ok=topic_ok,
            author_ok=author_ok,
            endorsed=endorsed,
            active_links=active_links,
            contributor_work=contributor_work,
            claim_hits=claim_hits,
        ),
        "comments": comment_evidence,
        "timeline": [
            {
                "id": event.get("id"),
                "event_type": event.get("event_type"),
                "actor": event.get("actor"),
                "created_at": event.get("created_at"),
                "source_id": event.get("source_id"),
                "target_id": event.get("target_id"),
                "will_close_target": event.get("will_close_target"),
                "label": event.get("label"),
            }
            for event in (snapshot.get("timeline") or [])
        ],
        "linked_prs": link_evidence,
        "pagination": pagination,
        "history": _history_summary(history),
    }

    return {
        "github_id": github_id,
        "status": status,
        "reason_codes": ordered_codes,
        "already_alerted": already_alerted,
        "evidence": evidence,
        "state_fingerprint": fingerprint,
        "verified_at": verified_at,
        "expires_at": expires_at,
        "prepared_claim_comment": prepared_comment,
    }


def uncertain_result(
    github_id: int,
    reason_code: str,
    *,
    fingerprint: str = "",
    now: datetime | None = None,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = now or utc_now()
    code = reason_code if reason_code in REASON_CODES else "VERIFICATION_FAILED"
    return {
        "github_id": github_id,
        "status": "uncertain",
        "reason_codes": [code],
        "evidence": evidence
        or {
            "snapshot_version": SNAPSHOT_VERSION,
            "observed_at": to_iso(now),
            "repository": {},
            "issue": {},
            "checks": {code: {"ok": False, "observed": None, "source": "verifier"}},
            "comments": [],
            "timeline": [],
            "linked_prs": [],
            "pagination": {"complete": False, "truncated": []},
            "history": [],
        },
        "state_fingerprint": fingerprint or f"uncertain:{github_id}",
        "verified_at": to_iso(now),
        "expires_at": to_iso(now + timedelta(minutes=settings.claimability_freshness_minutes)),
        "prepared_claim_comment": None,
    }


def freshness_of(
    row: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    max_age_minutes: int | None = None,
) -> dict[str, Any]:
    """Return the effective status of a stored result without mutating it."""
    now = now or utc_now()
    if not row:
        return {
            "status": "uncertain",
            "reason_codes": ["INCOMPLETE_SNAPSHOT"],
            "stale": True,
            "verify_now_enabled": False,
            "verify_now_disabled_reason": "No verification result yet",
        }
    verified_at = parse_iso(row.get("verified_at"))
    expires_at = parse_iso(row.get("expires_at"))
    stale = False
    reason: list[str] = []
    if verified_at is None or expires_at is None:
        stale = True
        reason = ["STALE_RESULT"]
    elif verified_at > now + timedelta(seconds=60):
        stale = True
        reason = ["STALE_RESULT"]
    else:
        age_limit = max_age_minutes if max_age_minutes is not None else settings.claimability_freshness_minutes
        if expires_at <= now or (age_limit is not None and verified_at < now - timedelta(minutes=age_limit)):
            stale = True
            reason = ["STALE_RESULT"]

    status = "uncertain" if stale or row.get("status") not in {"eligible", "rejected", "uncertain"} else row["status"]
    if stale:
        codes = _ordered(list(row.get("reason_codes") or []) + reason)
    else:
        codes = list(row.get("reason_codes") or [])
    return {
        "status": status,
        "reason_codes": codes,
        "stale": stale,
        "verify_now_enabled": stale,
        "verify_now_disabled_reason": None if stale else "Result is still fresh",
    }
