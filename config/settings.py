import re
from pathlib import Path
from typing import Any

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CLAIM_PATTERNS = [
    r"i\s+will\s+take\s+this",
    r"i'?ll\s+take\s+this",
    r"working\s+on\s+it",
    r"taking\s+this",
    r"assigned\s+to\s+me",
    r"i\s+can\s+do\s+this",
    r"i\s+will\s+fix\s+this",
    r"i'?ll\s+fix\s+this",
]

DEFAULT_CLAIM_COMMENT_TEMPLATE = (
    "I would like to work on {issue_title} in {repo_name}. "
    "I reviewed the issue details and the current GitHub state at {verified_at}."
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    github_token: str
    llm_api_key: str
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str = "https://openrouter.ai/api/v1"
    database_path: Path = Path("./data/triage.db")
    poll_interval_seconds: int = 1800
    issue_discovery_window_minutes: int = 7200
    issue_long_window_minutes: int = 43200
    max_issue_comments: int = 3
    max_file_bytes: int = 20000
    api_host: str = "127.0.0.1"
    api_port: int = 8090
    min_repo_stars: int = 1000
    github_webhook_secret: str = ""
    search_per_page: int = 100
    search_max_pages: int = 3
    search_lookback_minutes: int = 7200
    max_notifications_per_cycle: int = 5
    auto_triage_per_cycle: int = 0
    webhook_base_url: str = ""

    claimability_engine_enabled: bool = False
    claimability_freshness_minutes: int = 15
    claimability_verify_budget_percent: int = 30
    claimability_max_concurrency: int = 4
    claimability_claim_patterns: list[str] = DEFAULT_CLAIM_PATTERNS
    claimability_claim_comment_template: str = DEFAULT_CLAIM_COMMENT_TEMPLATE

    @field_validator("claimability_freshness_minutes", mode="after")
    @classmethod
    def _positive_freshness(cls, value: int) -> int:
        if value < 1:
            raise ValueError("CLAIMABILITY_FRESHNESS_MINUTES must be at least 1")
        return value

    @field_validator("claimability_verify_budget_percent", mode="after")
    @classmethod
    def _budget_percent(cls, value: int) -> int:
        if not 1 <= value <= 100:
            raise ValueError("CLAIMABILITY_VERIFY_BUDGET_PERCENT must be between 1 and 100")
        return value

    @field_validator("claimability_max_concurrency", mode="after")
    @classmethod
    def _max_concurrency(cls, value: int) -> int:
        if not 1 <= value <= 16:
            raise ValueError("CLAIMABILITY_MAX_CONCURRENCY must be between 1 and 16")
        return value

    @field_validator("claimability_claim_patterns", mode="after")
    @classmethod
    def _claim_patterns(cls, value: Any) -> list[str]:
        patterns = value if isinstance(value, list) else []
        if not patterns:
            raise ValueError("CLAIMABILITY_CLAIM_PATTERNS must be a non-empty JSON list of regex patterns")
        for pattern in patterns:
            if not isinstance(pattern, str) or not pattern:
                raise ValueError("CLAIMABILITY_CLAIM_PATTERNS entries must be non-empty strings")
            try:
                re.compile(pattern, re.IGNORECASE | re.MULTILINE)
            except re.error as exc:
                raise ValueError(f"Invalid claim pattern {pattern!r}: {exc}") from exc
        return list(patterns)

    @field_validator("claimability_claim_comment_template", mode="after")
    @classmethod
    def _claim_template(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("CLAIMABILITY_CLAIM_COMMENT_TEMPLATE must not be empty")
        return value

    def claimability_public(self) -> dict[str, Any]:
        """Settings safe to surface in logs and health responses."""
        return {
            "engine_enabled": self.claimability_engine_enabled,
            "freshness_minutes": self.claimability_freshness_minutes,
            "verify_budget_percent": self.claimability_verify_budget_percent,
            "max_concurrency": self.claimability_max_concurrency,
            "claim_pattern_count": len(self.claimability_claim_patterns),
        }


settings = Settings()
