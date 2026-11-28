import daemon.main as main


def test_webhook_url_requires_public_https(monkeypatch):
    monkeypatch.setattr(main.settings, "webhook_base_url", "")
    assert main._webhook_url() is None

    monkeypatch.setattr(main.settings, "webhook_base_url", "http://example.com")
    assert main._webhook_url() is None

    monkeypatch.setattr(main.settings, "webhook_base_url", "https://localhost")
    assert main._webhook_url() is None

    monkeypatch.setattr(main.settings, "webhook_base_url", "https://hooks.example.com/")
    assert main._webhook_url() == "https://hooks.example.com/api/webhooks/github"
