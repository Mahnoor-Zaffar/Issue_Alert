"""Verification orchestrator and the single service every caller uses."""

import asyncio
import json
import logging
import random
import time
from logging.handlers import TimedRotatingFileHandler
from typing import Any, Awaitable, Callable

from config.settings import settings
from daemon.target_filters import filter_key_for_repo
from db.rate_limit_store import read_rate_limit
from db.store import (
    append_eligibility_event,
    get_connection,
    get_eligibility,
    get_eligibility_history,
    get_engine_health,
    get_issue_by_github_id,
    get_last_forced_refresh_at,
    get_priority_repos,
    get_uncertain_retry_candidates,
    has_notification_for_state,
    set_last_notified_fingerprint,
    upsert_eligibility,
)

from . import policy
from .snapshot import GitHubSnapshotClient, SnapshotError

logger = logging.getLogger(__name__)

Channels = tuple[str, ...]
Sender = Callable[[dict[str, Any]], Awaitable[None]]


def _decision_logger() -> logging.Logger:
    decision_logger = logging.getLogger("claimability.decision")
    decision_logger.setLevel(logging.INFO)
    decision_logger.propagate = False
    if not decision_logger.handlers:
        log_path = settings.database_path.parent / "daemon.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = TimedRotatingFileHandler(str(log_path), when="midnight", backupCount=90, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        decision_logger.addHandler(handler)
    return decision_logger


class VerificationBudget:
    """Reserve a share of every GitHub quota pool for live verification."""

    def __init__(self, *, reserve_percent: int | None = None, max_concurrency: int | None = None) -> None:
        self.reserve_percent = reserve_percent or settings.claimability_verify_budget_percent
        self.max_concurrency = max_concurrency or settings.claimability_max_concurrency
        self.pools: dict[str, dict[str, Any]] = {}
        self._semaphore: asyncio.Semaphore | None = None
        self.refresh()

    def refresh(self) -> None:
        state = read_rate_limit()
        self.pools = dict(state.get("pools") or {})
        if "core" not in self.pools and state.get("remaining") is not None:
            self.pools["core"] = {
                "limit": None,
                "remaining": state.get("remaining"),
                "reset_epoch": state.get("reset_epoch"),
            }

    def update(self, quota: dict[str, Any] | None) -> None:
        if not quota:
            return
        for name, value in (quota.get("pools") or {}).items():
            if isinstance(value, dict):
                self.pools[name] = value

    def snapshot(self) -> dict[str, Any]:
        reserved: dict[str, int] = {}
        available: dict[str, int] = {}
        for name, pool in self.pools.items():
            limit = pool.get("limit")
            remaining = pool.get("remaining")
            if limit is None or remaining is None:
                reserved[name] = 0
                available[name] = max(0, int(remaining or 0))
                continue
            reserve = max(1, int(limit) * self.reserve_percent // 100)
            reserved[name] = reserve
            available[name] = max(0, int(remaining) - reserve)
        return {
            "reserved": reserved,
            "available": available,
            "max_concurrency": self.max_concurrency,
            "in_flight": self.in_flight,
        }

    @property
    def in_flight(self) -> int:
        if self._semaphore is None:
            return 0
        return self.max_concurrency - self._semaphore._value  # type: ignore[attr-defined]

    def can_spend(self) -> bool:
        if not self.pools:
            return False
        for pool in self.pools.values():
            limit = pool.get("limit")
            remaining = pool.get("remaining")
            if limit is None or remaining is None:
                continue
            reserve = max(1, int(limit) * self.reserve_percent // 100)
            if int(remaining) <= reserve:
                return False
        return True

    def semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.max_concurrency)
        return self._semaphore


def _evidence_summary(evidence: dict[str, Any] | None) -> dict[str, Any]:
    evidence = evidence or {}
    checks = evidence.get("checks") or {}
    return {
        "repository": evidence.get("repository"),
        "issue": evidence.get("issue"),
        "failed_checks": [code for code, check in checks.items() if not check.get("ok")],
        "pagination": evidence.get("pagination"),
        "comment_count": len(evidence.get("comments") or []),
        "linked_pr_count": len(evidence.get("linked_prs") or []),
        "history_count": len(evidence.get("history") or []),
    }


def _assignee_ids(issue: dict[str, Any]) -> set[str] | None:
    if "assignee" not in issue and "assignees" not in issue:
        return None
    raw = []
    if issue.get("assignee"):
        raw.append(issue["assignee"])
    raw.extend(issue.get("assignees") or [])
    ids: set[str] = set()
    for item in raw:
        value = item.get("node_id") or item.get("id") if isinstance(item, dict) else item
        if value is not None:
            ids.add(str(value))
    return ids


def _poll_state_matches(stored: dict[str, Any], issue: dict[str, Any] | None) -> bool:
    """A poll payload can prove a rejected result still matches GitHub state."""
    if not issue:
        return False
    evidence = stored.get("evidence") or {}
    stored_issue = evidence.get("issue") or {}
    accepted = True
    if issue.get("updated_at") is not None:
        accepted = accepted and str(issue["updated_at"]) == str(stored.get("github_updated_at") or "")
    if issue.get("state") is not None:
        accepted = accepted and str(issue["state"]).lower() == str(stored_issue.get("state") or "").lower()
    if issue.get("comments") is not None:
        accepted = accepted and int(issue["comments"] or 0) == len(evidence.get("comments") or [])
    if "labels" in issue:
        accepted = accepted and policy.canonical_labels(issue.get("labels") or []) == list(
            stored_issue.get("labels") or []
        )
    incoming_assignees = _assignee_ids(issue)
    if incoming_assignees is not None:
        stored_assignees = {str(value) for value in stored_issue.get("assignee_ids") or []}
        accepted = accepted and incoming_assignees == stored_assignees
    return accepted


def _decorate(row: dict[str, Any] | None, *, now: Any = None) -> dict[str, Any]:
    freshness = policy.freshness_of(row, now=now)
    result = {
        "github_id": row.get("github_id") if row else None,
        "status": freshness["status"],
        "reason_codes": freshness["reason_codes"],
        "already_alerted": bool(row.get("already_alerted")) if row else False,
        "evidence": row.get("evidence") or {} if row else {},
        "state_fingerprint": row.get("state_fingerprint") or "" if row else "",
        "verified_at": row.get("verified_at") if row else None,
        "expires_at": row.get("expires_at") if row else None,
        "prepared_claim_comment": row.get("prepared_claim_comment") if row else None,
        "stale": freshness["stale"],
        "verify_now_enabled": freshness["verify_now_enabled"],
        "verify_now_disabled_reason": freshness["verify_now_disabled_reason"],
        "source": "cache" if row else "none",
    }
    usable = result["status"] == "eligible" and not result["stale"] and bool(result["prepared_claim_comment"])
    if not usable:
        result["prepared_claim_comment"] = None
    result["evidence_summary"] = _evidence_summary(result["evidence"])
    return result


class ClaimabilityService:
    def __init__(
        self,
        *,
        client: GitHubSnapshotClient | None = None,
        budget: VerificationBudget | None = None,
    ) -> None:
        self._client = client or GitHubSnapshotClient()
        self.budget = budget or VerificationBudget()
        self._locks: dict[int, asyncio.Lock] = {}
        self._queue: asyncio.Queue[int] = asyncio.Queue()
        self._log = _decision_logger()

    async def close(self) -> None:
        await self._client.close()

    def _lock_for(self, github_id: int) -> asyncio.Lock:
        if github_id not in self._locks:
            self._locks[github_id] = asyncio.Lock()
        return self._locks[github_id]

    def _log_decision(
        self,
        result: dict[str, Any],
        *,
        duration_ms: int,
        error_class: str | None,
        attempts: int,
        remaining_quota: dict[str, Any],
    ) -> None:
        self._log.info(
            json.dumps(
                {
                    "event": "claimability_decision",
                    "github_id": result.get("github_id"),
                    "status": result.get("status"),
                    "reason_codes": result.get("reason_codes"),
                    "state_fingerprint": result.get("state_fingerprint"),
                    "duration_ms": duration_ms,
                    "remaining_quota": remaining_quota,
                    "error_class": error_class,
                    "attempts": attempts,
                    "source": result.get("source"),
                },
                sort_keys=True,
            )
        )

    async def verify(
        self,
        github_id: int,
        *,
        force: bool = False,
        issue: dict[str, Any] | None = None,
        source: str = "api",
        allow_cache: bool = False,
        notification_channels: Channels | None = None,
    ) -> dict[str, Any]:
        """Verify one issue. Every caller gets the same structured answer."""
        async with self._lock_for(github_id):
            started = time.monotonic()
            stored = get_eligibility(github_id)
            if force and source == "api" and stored and get_last_forced_refresh_at(github_id):
                cached = _decorate(stored)
                cached["verify_now_enabled"] = False
                cached["verify_now_disabled_reason"] = "Refresh already requested in the last 60 seconds"
                return cached
            if not force and allow_cache and stored:
                cached = _decorate(stored)
                age = policy.parse_iso(stored.get("verified_at"))
                max_age = settings.claimability_freshness_minutes * 60
                if age and not cached["stale"] and (policy.utc_now() - age).total_seconds() < max_age:
                    return cached
            if not force and stored and not policy.freshness_of(stored)["stale"]:
                cached = _decorate(stored)
                may_reuse = cached["status"] != "rejected" or _poll_state_matches(stored, issue)
                if may_reuse:
                    cached["source"] = "cache"
                    return cached

            attempts = 0
            error_class: str | None = None
            quota: dict[str, Any] = {}
            result: dict[str, Any] | None = None
            issue_data = issue or get_issue_by_github_id(github_id)
            if not issue_data:
                result = policy.uncertain_result(github_id, "INCOMPLETE_SNAPSHOT")
                error_class = "incomplete_snapshot"
            else:
                previous_evidence = dict(stored.get("evidence") or {}) if stored else {}
                previous_evidence["rest_etag"] = stored.get("rest_etag") if stored else None
                previous_evidence["rest_last_modified"] = stored.get("rest_last_modified") if stored else None
                async with self.budget.semaphore():
                    for attempts in range(1, 4):
                        error_class = None
                        if not self.budget.can_spend():
                            error_class = "secondary_limit"
                            result = policy.uncertain_result(github_id, "RATE_LIMIT_EXHAUSTED")
                            break
                        try:
                            snapshot, quota = await self._client.fetch(issue_data, previous_evidence=previous_evidence)
                            self.budget.update(quota)
                            history = get_eligibility_history(github_id)
                            target_key = filter_key_for_repo(
                                str(issue_data.get("repo_full_name") or ""),
                                get_priority_repos(),
                            )
                            result = policy.evaluate_snapshot(
                                snapshot,
                                github_id=github_id,
                                history=history,
                                target_key=target_key,
                                last_notified_fingerprint=(stored or {}).get("last_notified_fingerprint"),
                                notification_channels=notification_channels,
                            )
                            cache_headers = quota.get("cache_headers") or {}
                            result["github_updated_at"] = (snapshot.get("issue") or {}).get("updated_at")
                            result["rest_etag"] = cache_headers.get("etag") or previous_evidence.get("rest_etag")
                            result["rest_last_modified"] = cache_headers.get("last_modified") or previous_evidence.get(
                                "rest_last_modified"
                            )
                            break
                        except SnapshotError as exc:
                            error_class = exc.error_class
                            self.budget.update(
                                {
                                    "pools": {
                                        exc.headers.get("X-RateLimit-Resource", "core"): {
                                            "limit": _header_int(exc.headers, "X-RateLimit-Limit"),
                                            "remaining": _header_int(exc.headers, "X-RateLimit-Remaining"),
                                            "reset_epoch": _header_int(exc.headers, "X-RateLimit-Reset"),
                                        }
                                    }
                                }
                            )
                            if exc.error_class in {"auth", "secondary_limit"}:
                                break
                            if attempts < 3:
                                await asyncio.sleep(min(2**attempts, 8) + random.uniform(0, 1))
                        except Exception:
                            logger.exception("Unexpected claimability verification error for %s", github_id)
                            error_class = "incomplete_snapshot"
                            if attempts < 3:
                                await asyncio.sleep(min(2**attempts, 8) + random.uniform(0, 1))
                    if result is None:
                        result = policy.uncertain_result(github_id, "VERIFICATION_FAILED")
                        result["evidence"]["attempts"] = attempts
                if result["status"] == "uncertain":
                    await self._queue.put(github_id)

            result["source"] = source
            result["authoritative"] = settings.claimability_engine_enabled
            result["force"] = force
            result["attempts"] = attempts
            result["duration_ms"] = int((time.monotonic() - started) * 1000)
            result["error_class"] = error_class
            result["remaining_quota"] = self.budget.snapshot()["available"]
            self._persist(result, source=source, error_class=error_class, force=force)
            self._log_decision(
                result,
                duration_ms=result["duration_ms"],
                error_class=error_class,
                attempts=attempts,
                remaining_quota=result["remaining_quota"],
            )
            return _decorate(
                {
                    **result,
                    "prepared_claim_comment": result.get("prepared_claim_comment"),
                }
            )

    def _persist(
        self,
        result: dict[str, Any],
        *,
        source: str,
        error_class: str | None,
        force: bool = False,
    ) -> None:
        event_type = "decision" if result["status"] != "uncertain" or error_class else "verification_uncertain"
        if error_class and result["status"] == "uncertain":
            event_type = "verification_failed"
        evidence = dict(result.get("evidence") or {})
        evidence["attempts"] = result.get("attempts", 0)
        evidence["error_class"] = error_class
        evidence["force"] = bool(force)
        with get_connection() as conn:
            upsert_eligibility(result, conn=conn)
            append_eligibility_event(
                {
                    "github_id": result["github_id"],
                    "event_type": event_type,
                    "status": result["status"],
                    "reason_codes": result.get("reason_codes") or [],
                    "state_fingerprint": result["state_fingerprint"],
                    "evidence": evidence,
                    "source": source,
                },
                conn=conn,
            )

    async def panel(self, github_id: int, *, force: bool = False, max_age_minutes: int = 15) -> dict[str, Any]:
        """Panel reads may reuse a recent cached result."""
        result = await self.verify(github_id, force=force, allow_cache=True, source="panel")
        if result["verify_now_enabled"] and not self.budget.can_spend():
            result["verify_now_enabled"] = False
            result["verify_now_disabled_reason"] = "GitHub quota reserve exhausted"
        return result

    async def claim_comment(self, github_id: int) -> str | None:
        """Prepared claim comments always force a fresh check."""
        result = await self.verify(github_id, force=True, source="claim_comment")
        if result["status"] != "eligible" or result["stale"]:
            return None
        return result.get("prepared_claim_comment")

    async def dispatch(
        self,
        github_id: int,
        *,
        channels: Channels = ("dashboard", "macos"),
        senders: dict[str, Sender] | None = None,
        issue: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Force a fresh check immediately before any notification send."""
        if not settings.claimability_engine_enabled:
            return {"sent": [], "skipped": "engine_disabled", "reason": "shadow mode blocks alerts"}
        result = await self.verify(
            github_id,
            force=True,
            source="dispatch",
            issue=issue,
            notification_channels=channels,
        )
        if result["status"] != "eligible" or result["stale"]:
            return {"sent": [], "skipped": "not_eligible", "reason_codes": result["reason_codes"]}
        if result.get("already_alerted"):
            return {"sent": [], "skipped": list(channels), "reason": "already_alerted"}
        fingerprint = result["state_fingerprint"]
        stored = get_eligibility(github_id) or {}
        issue_data = issue or get_issue_by_github_id(github_id) or {}
        sent: list[str] = []
        skipped: list[str] = []
        for channel in channels:
            already_sent = has_notification_for_state(
                github_id,
                fingerprint,
                channel,
                stored.get("last_notified_fingerprint"),
            )
            if already_sent:
                skipped.append(channel)
                continue
            append_eligibility_event(
                {
                    "github_id": github_id,
                    "event_type": "notification_pending",
                    "status": result["status"],
                    "reason_codes": result["reason_codes"],
                    "state_fingerprint": fingerprint,
                    "evidence": {
                        "dedupe": {
                            "github_id": github_id,
                            "state_fingerprint": fingerprint,
                            "channel": channel,
                            "last_notified_fingerprint": fingerprint,
                        }
                    },
                    "source": "dispatch",
                    "channel": channel,
                }
            )
            try:
                sender = (senders or {}).get(channel)
                if sender is not None:
                    await sender(issue_data)
                append_eligibility_event(
                    {
                        "github_id": github_id,
                        "event_type": "notification_sent",
                        "status": result["status"],
                        "reason_codes": result["reason_codes"],
                        "state_fingerprint": fingerprint,
                        "evidence": {
                            "dedupe": {
                                "github_id": github_id,
                                "state_fingerprint": fingerprint,
                                "channel": channel,
                                "last_notified_fingerprint": fingerprint,
                            }
                        },
                        "source": "dispatch",
                        "channel": channel,
                    }
                )
                set_last_notified_fingerprint(github_id, fingerprint)
                sent.append(channel)
            except Exception as exc:
                logger.warning("Claimability notification failed on %s for %s: %s", channel, github_id, exc)
                append_eligibility_event(
                    {
                        "github_id": github_id,
                        "event_type": "notification_failed",
                        "status": "uncertain",
                        "reason_codes": ["VERIFICATION_FAILED"],
                        "state_fingerprint": fingerprint,
                        "evidence": {"error_class": type(exc).__name__},
                        "source": "dispatch",
                        "channel": channel,
                    }
                )
                skipped.append(channel)
        return {"sent": sent, "skipped": skipped}

    async def retry_uncertain(self, limit: int = 10) -> int:
        retried = 0
        for github_id in get_uncertain_retry_candidates(limit):
            while not self._queue.empty():
                self._queue.get_nowait()
            await self.verify(github_id, force=True, source="retry")
            retried += 1
        return retried

    def health(self) -> dict[str, Any]:
        state = get_engine_health()
        budget = self.budget.snapshot()
        if not settings.claimability_engine_enabled:
            engine_status = "shadow" if state["last_decision_at"] else "disabled"
        elif self.budget.can_spend():
            engine_status = "enabled"
        else:
            engine_status = "degraded"
        return {
            "engine_status": engine_status,
            "last_decision_at": state["last_decision_at"],
            "uncertain_count": state["uncertain_count"],
            "budget_state": budget,
            "queue_backlog": self._queue.qsize(),
        }


_engine: ClaimabilityService | None = None


def get_engine() -> ClaimabilityService:
    global _engine
    if _engine is None:
        _engine = ClaimabilityService()
        _engine.budget.refresh()
    return _engine


def reset_engine_for_tests() -> None:
    global _engine
    _engine = None


def _header_int(headers: Any, name: str) -> int | None:
    raw = headers.get(name)
    return int(raw) if raw and raw.lstrip("-").isdigit() else None
