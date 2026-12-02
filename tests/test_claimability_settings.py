import pytest
from pydantic import ValidationError

from config.settings import Settings


def base_values():
    # Ignore the local .env so tests assert code defaults, not runtime overrides.
    return {
        "_env_file": None,
        "github_token": "read-only-token",
        "llm_api_key": "unused-in-policy",
    }


def test_environment_overrides_claimability_defaults(monkeypatch):
    monkeypatch.setenv("CLAIMABILITY_FRESHNESS_MINUTES", "7")
    monkeypatch.setenv("CLAIMABILITY_VERIFY_BUDGET_PERCENT", "41")
    monkeypatch.setenv("CLAIMABILITY_MAX_CONCURRENCY", "6")

    settings = Settings(**base_values())

    assert settings.claimability_freshness_minutes == 7
    assert settings.claimability_verify_budget_percent == 41
    assert settings.claimability_max_concurrency == 6


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("claimability_claim_patterns", ["["]),
        ("claimability_verify_budget_percent", 0),
        ("claimability_verify_budget_percent", 101),
        ("claimability_max_concurrency", 0),
        ("claimability_max_concurrency", 17),
    ],
)
def test_invalid_claimability_settings_fail_closed(field, value):
    with pytest.raises(ValidationError):
        Settings(**base_values(), **{field: value})


def test_claimability_defaults_keep_shadow_mode_and_spec_budgets():
    """covers: AC-12 and AC-13. Defaults match the accepted spec."""
    config = Settings(**base_values())

    assert config.claimability_engine_enabled is False
    assert config.claimability_freshness_minutes == 15
    assert config.claimability_verify_budget_percent == 30
    assert config.claimability_max_concurrency == 4
    assert len(config.claimability_claim_patterns) == 8
    assert config.api_host == "127.0.0.1"
    assert config.api_port == 8090


def test_discovery_defaults_are_one_day():
    config = Settings(**base_values())

    assert config.issue_discovery_window_minutes == 1440
    assert config.issue_long_window_minutes == 1440
    assert config.search_lookback_minutes == 1440
