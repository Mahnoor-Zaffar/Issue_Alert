import daemon.main as main
import daemon.notifier as notifier


class FakeEngine:
    async def dispatch(self, github_id, *, issue, channels, senders=None, **kwargs):
        sender = (senders or {}).get("macos")
        if sender:
            await sender(issue)
        return {"sent": list(channels), "skipped": []}

    async def verify(self, github_id, *, force=False, issue=None, source="test"):
        return {"status": "eligible", "stale": False, "reason_codes": []}


async def test_notifications_are_capped_and_remaining_issues_digested(monkeypatch):
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(main.settings, "max_notifications_per_cycle", 2)
    monkeypatch.setattr(
        main,
        "notify_new_issue",
        lambda title, repo, url, priority=False: calls.append(("single", title)),
    )
    monkeypatch.setattr(
        main,
        "notify_issue_digest",
        lambda issues, priority=False: calls.append(("digest", len(issues))),
    )
    monkeypatch.setattr(main, "get_eligibility", lambda github_id: {"state_fingerprint": "fp"})
    monkeypatch.setattr(main, "append_eligibility_event", lambda event: 1)
    monkeypatch.setattr(main, "has_notification_for_state", lambda *args, **kwargs: False)
    monkeypatch.setattr(main, "set_last_notified_fingerprint", lambda *args, **kwargs: None)

    issues = [
        {
            "github_id": i + 1,
            "title": f"issue {i}",
            "repo_full_name": "owner/repo",
            "html_url": f"https://example.com/{i}",
        }
        for i in range(5)
    ]
    await main._dispatch_issue_notifications(issues, FakeEngine())

    assert calls == [("single", "issue 0"), ("single", "issue 1"), ("digest", 3)]


def test_notification_text_is_escaped_for_applescript(monkeypatch):
    captured: dict[str, str] = {}

    def fake_run(args, **kwargs):
        captured["script"] = args[2]

    monkeypatch.setattr(notifier.subprocess, "run", fake_run)

    notifier.notify_new_issue('Fix "quoted" title\nwith newline', "owner/repo", "https://example.com")

    script = captured["script"]
    assert '\\"quoted\\"' in script
    assert "\n" not in script
