import json
from datetime import datetime, timedelta, timezone

from claimability import policy
from tests.claimability_helpers import make_snapshot


def test_happy_path_is_eligible_with_ordered_empty_reasons():
    result = policy.evaluate_snapshot(make_snapshot(), github_id=101)

    assert result["status"] == "eligible"
    assert result["reason_codes"] == []
    assert result["prepared_claim_comment"]
    assert result["evidence"]["pagination"]["complete"] is True


def test_maintainer_comment_is_ignored_but_phrase_rejects():
    snapshot = make_snapshot(
        comments=[
            {
                "id": "c1",
                "author_login": "maintainer",
                "author_association": "OWNER",
                "body": "Thanks for opening this",
                "body_hash": policy.body_hash("Thanks for opening this"),
                "created_at": "2026-11-29T00:01:00Z",
                "edited": False,
            }
        ]
    )
    ignored = policy.evaluate_snapshot(snapshot, github_id=101)
    assert ignored["status"] == "eligible"

    snapshot["comments"][0]["body"] = "I will take this one"
    snapshot["comments"][0]["body_hash"] = policy.body_hash("I will take this one")
    claimed = policy.evaluate_snapshot(snapshot, github_id=101)
    assert claimed["status"] == "rejected"
    assert "MAINTAINER_CLAIM_PHRASE" in claimed["reason_codes"]
    assert claimed["reason_codes"] == policy._ordered(claimed["reason_codes"])


def test_linked_pr_rules_and_disconnected_history():
    pr = {
        "id": "PR_1",
        "node_id": "PR_1",
        "number": 9,
        "state": "CLOSED",
        "url": "https://github.com/owner/repo/pull/9",
        "link_source": "linked_pull_request",
    }
    rejected = policy.evaluate_snapshot(make_snapshot(linked_prs=[pr]), github_id=101)
    assert "LINKED_PR_CLOSED" in rejected["reason_codes"]

    cross_ref = {
        "id": "E1",
        "event_type": "CROSS_REFERENCED_EVENT",
        "created_at": "2026-11-29T00:02:00Z",
        "source_id": None,
        "target_id": "ISSUE_1",
        "will_close_target": False,
    }
    bare = policy.evaluate_snapshot(make_snapshot(timeline=[cross_ref]), github_id=101)
    assert bare["status"] == "eligible"

    connect = {
        "id": "E2",
        "event_type": "CONNECTED_EVENT",
        "created_at": "2026-11-29T00:02:30Z",
        "source_id": "PR_1",
        "target_id": "ISSUE_1",
    }
    disconnect = {
        "id": "E3",
        "event_type": "DISCONNECTED_EVENT",
        "created_at": "2026-11-29T00:03:00Z",
        "source_id": "PR_1",
        "target_id": "ISSUE_1",
        "will_close_target": False,
    }
    disconnected = policy.evaluate_snapshot(
        make_snapshot(linked_prs=[pr], timeline=[connect, disconnect]),
        github_id=101,
    )
    assert disconnected["status"] == "eligible"
    assert disconnected["evidence"]["linked_prs"][0]["active"] is False
    assert "CONTRIBUTOR_WORK" not in disconnected["reason_codes"]


def test_incomplete_snapshot_is_uncertain():
    result = policy.evaluate_snapshot(
        make_snapshot(pagination={"complete": False, "truncated": ["comments"]}),
        github_id=101,
    )
    assert result["status"] == "uncertain"
    assert result["reason_codes"] == ["INCOMPLETE_SNAPSHOT"]
    assert result["prepared_claim_comment"] is None


def test_work_signal_label_rejects():
    result = policy.evaluate_snapshot(make_snapshot(issue={"labels": ["bug", "wip"]}), github_id=101)
    assert "CONTRIBUTOR_WORK" in result["reason_codes"]
    assert result["status"] == "rejected"


def test_namespaced_bug_label_is_eligible():
    for label in ("type:bug", "type: bug", "Type:Bug"):
        result = policy.evaluate_snapshot(make_snapshot(issue={"labels": [label]}), github_id=101)
        assert result["status"] == "eligible"
        assert "NO_ELIGIBLE_LABEL" not in result["reason_codes"]

    assert policy.canonical_labels(["type:bug", "type: bug"]) == ["bug"]


def test_enhancement_label_is_eligible():
    for label in ("enhancement", "type:enhancement"):
        result = policy.evaluate_snapshot(make_snapshot(issue={"labels": [label]}), github_id=101)
        assert result["status"] == "eligible"
        assert "NO_ELIGIBLE_LABEL" not in result["reason_codes"]

    assert policy.canonical_labels(["type: enhancement"]) == ["enhancement"]


def test_fingerprint_changes_with_github_state():
    first = policy.build_state_fingerprint(make_snapshot())
    changed = policy.build_state_fingerprint(make_snapshot(issue={"state": "CLOSED"}))
    assert first != changed
    assert policy.build_state_fingerprint(make_snapshot()) == first


def test_freshness_rejects_expired_and_future_results():
    now = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
    row = {
        "github_id": 101,
        "status": "eligible",
        "reason_codes": [],
        "verified_at": policy.to_iso(now - timedelta(minutes=16)),
        "expires_at": policy.to_iso(now - timedelta(minutes=1)),
        "prepared_claim_comment": "old comment",
    }
    expired = policy.freshness_of(row, now=now)
    assert expired["status"] == "uncertain"
    assert expired["stale"] is True

    row["verified_at"] = policy.to_iso(now + timedelta(minutes=2))
    row["expires_at"] = policy.to_iso(now + timedelta(minutes=17))
    assert policy.freshness_of(row, now=now)["status"] == "uncertain"

    rolled_back_now = now - timedelta(minutes=5)
    row["verified_at"] = policy.to_iso(now)
    row["expires_at"] = policy.to_iso(now + timedelta(minutes=15))
    rolled_back = policy.freshness_of(row, now=rolled_back_now)
    assert rolled_back["status"] == "uncertain"
    assert rolled_back["reason_codes"] == ["STALE_RESULT"]


def test_maintainer_work_label_edit_rejects():
    snapshot = make_snapshot(
        timeline=[
            {
                "id": "L1",
                "event_type": "LABELED_EVENT",
                "actor": "maintainer",
                "created_at": "2026-11-29T00:04:00Z",
                "label": "wip",
            }
        ]
    )
    result = policy.evaluate_snapshot(snapshot, github_id=101)
    assert result["status"] == "rejected"
    assert "CONTRIBUTOR_WORK" in result["reason_codes"]


def test_evidence_history_is_compact_and_not_recursive():
    snapshot = make_snapshot()
    nested_history = [{"event_type": "decision", "status": "eligible", "evidence": {"history": ["x" * 200000]}}]

    result = policy.evaluate_snapshot(snapshot, github_id=101, history=nested_history)

    stored = result["evidence"]["history"]
    assert len(stored) == 1
    assert stored[0]["event_type"] == "decision"
    assert "history" not in stored[0].get("evidence", {})
    assert len(json.dumps(stored)) < 5000


def test_returning_fingerprint_can_be_eligible_again():
    snapshot = make_snapshot()
    fingerprint = policy.build_state_fingerprint(snapshot)
    history = [
        {
            "event_type": "notification_sent",
            "state_fingerprint": fingerprint,
            "evidence": {
                "dedupe": {
                    "github_id": 101,
                    "state_fingerprint": fingerprint,
                    "channel": "macos",
                    "last_notified_fingerprint": fingerprint,
                }
            },
        }
    ]

    current = policy.evaluate_snapshot(
        snapshot,
        github_id=101,
        history=history,
        last_notified_fingerprint="newer-fingerprint",
        notification_channels=("macos",),
    )
    assert current["status"] == "eligible"

    repeated = policy.evaluate_snapshot(
        snapshot,
        github_id=101,
        history=history,
        last_notified_fingerprint=fingerprint,
        notification_channels=("macos",),
    )
    assert repeated["status"] == "eligible"
    assert repeated["reason_codes"] == []
    assert repeated["already_alerted"] is True


def test_evidence_never_contains_raw_issue_or_comment_bodies():
    """covers: AC-14 and the evidence schema. Evidence keeps hashes, not bodies."""
    issue_body = "SECRET_ISSUE_BODY"
    comment_body = "SECRET_COMMENT_BODY"
    snapshot = make_snapshot(
        comments=[
            {
                "id": "c1",
                "author_login": "commenter",
                "author_association": "NONE",
                "body": comment_body,
                "body_hash": policy.body_hash(comment_body),
                "created_at": "2026-11-29T00:01:00Z",
                "edited": False,
            }
        ]
    )
    snapshot["issue"]["body"] = issue_body

    result = policy.evaluate_snapshot(snapshot, github_id=101)
    payload = json.dumps(result["evidence"])

    assert issue_body not in payload
    assert comment_body not in payload
    assert all("body" not in entry for entry in result["evidence"]["comments"])
    assert result["evidence"]["comments"][0]["body_hash"] == policy.body_hash(comment_body)


def test_non_maintainer_author_without_endorsement_rejects():
    result = policy.evaluate_snapshot(make_snapshot(issue={"author_association": "NONE"}), github_id=101)
    assert result["status"] == "rejected"
    assert "AUTHOR_NOT_MAINTAINER" in result["reason_codes"]


def test_maintainer_endorsement_allows_non_maintainer_author():
    snapshot = make_snapshot(
        issue={"author_association": "NONE"},
        comments=[
            {
                "id": "c1",
                "author_login": "maintainer",
                "author_association": "OWNER",
                "body": "Yes, please fix this",
                "body_hash": policy.body_hash("Yes, please fix this"),
                "created_at": "2026-11-29T00:01:00Z",
                "edited": False,
            }
        ],
    )
    result = policy.evaluate_snapshot(snapshot, github_id=101)
    assert result["status"] == "eligible"
    assert result["evidence"]["checks"]["AUTHOR_NOT_MAINTAINER"]["ok"] is True


def test_missing_author_association_is_uncertain():
    result = policy.evaluate_snapshot(make_snapshot(issue={"author_association": None}), github_id=101)
    assert result["status"] == "uncertain"
    assert result["reason_codes"] == ["INCOMPLETE_SNAPSHOT"]


def test_gsoc2027_pre_label_is_eligible():
    result = policy.evaluate_snapshot(make_snapshot(issue={"labels": ["gsoc2027:pre"]}), github_id=101)
    assert result["status"] == "eligible"
    assert result["reason_codes"] == []


def test_reason_codes_follow_fixed_vocabulary_and_order():
    """covers: AC-1. Multiple failures still emit one deterministic sequence."""
    result = policy.evaluate_snapshot(
        make_snapshot(
            issue={
                "state": "CLOSED",
                "is_pull_request": True,
                "author_association": "NONE",
                "assignee_ids": ["U1"],
                "labels": [],
            },
            comments=[
                {
                    "id": "c1",
                    "author_login": "commenter",
                    "author_association": "NONE",
                    "body": "A counted comment",
                    "created_at": "2026-11-29T00:01:00Z",
                    "edited": False,
                }
            ],
            repository={"archived": True},
        ),
        github_id=101,
    )

    codes = result["reason_codes"]
    assert set(codes) <= set(policy.REASON_CODES)
    assert codes == [code for code in policy.REASON_CODES if code in codes]
    assert "NOT_OPEN" in codes
    assert "IS_PULL_REQUEST" in codes
    assert "HAS_ASSIGNEE" in codes
    assert "HAS_COMMENTS" in codes
    assert "AUTHOR_NOT_MAINTAINER" in codes
    assert "REPO_ARCHIVED" in codes
