from daemon import poller


def test_build_label_query_watches_new_open_issues():
    from datetime import datetime, timezone

    query = poller.build_label_query("gsoc2027:pre", datetime(2026, 12, 10, tzinfo=timezone.utc))

    assert 'label:"gsoc2027:pre"' in query
    assert "is:issue" in query
    assert "is:open" in query
    assert "created:>=2026-12-10T00:00:00Z" in query
    from config.settings import settings

    assert f"comments:<={settings.max_issue_comments}" in query


def test_tracked_labels_cover_high_signal_research_and_architecture():
    assert {"rfc", "research", "architecture", "performance", "security", "reliability"} <= set(poller.TRACKED_LABELS)


def _issue_with_labels(*labels: str) -> dict:
    return {"labels": [{"name": label} for label in labels]}


def test_has_good_issue_label_accepts_namespaced_bug(monkeypatch):
    monkeypatch.setattr(
        poller,
        "get_preferences",
        lambda: {"labels": ["good first issue", "help wanted", "bug"]},
    )

    assert poller.has_good_issue_label(_issue_with_labels("type:bug"))
    assert poller.has_good_issue_label(_issue_with_labels("type: bug"))
    assert poller.has_good_issue_label(_issue_with_labels("Type:Bug"))


def test_has_good_issue_label_still_rejects_unrelated_labels(monkeypatch):
    monkeypatch.setattr(poller, "get_preferences", lambda: {"labels": ["bug"]})

    assert not poller.has_good_issue_label(_issue_with_labels("type:proposal"))
    assert not poller.has_good_issue_label(_issue_with_labels("track-a"))


def test_matches_label_preference_normalizes_namespaced_bug():
    prefs = {"labels": ["bug"]}

    assert poller.matches_label_preference(_issue_with_labels("type:bug"), prefs)
    assert poller.matches_label_preference({"labels": ["type: bug"]}, prefs)
