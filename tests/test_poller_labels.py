from daemon import poller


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
