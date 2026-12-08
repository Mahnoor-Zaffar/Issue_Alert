import asyncio
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from claimability import policy
from claimability.service import ClaimabilityService, get_engine
from config.settings import settings
from daemon.context_extractor import extract_repo_context
from daemon.notifier import notify_issue_digest, notify_new_issue, notify_pr_review
from daemon.poller import (
    GitHubPoller,
    matches_label_preference,
    matches_language_preference,
    passes_claim_verification,
)
from daemon.pr_discovery import PRDiscovery
from daemon.reviewer import ArchivedRepoError, PRReviewer
from daemon.triage import TriageEngine
from db.store import (
    append_eligibility_event,
    count_auto_reviews_today,
    delete_pull,
    dequeue_triage,
    enqueue_triage,
    fetch_pending_webhooks,
    get_eligibility,
    get_errored_issues_for_retry,
    get_fresh_pulls_for_auto_review,
    get_general_repos,
    get_issue,
    get_issue_by_github_id,
    get_pending_triage_requests,
    get_preferences,
    get_priority_repos,
    get_prs_pending_checks,
    get_pulls_needing_review,
    get_triage_candidates,
    has_notification_for_state,
    increment_retry_count,
    init_db,
    insert_issue,
    insert_triage_report,
    is_issue_seen,
    is_poll_requested,
    mark_issue_seen,
    mark_review_error,
    mark_webhook_processed,
    parse_difficulty,
    purge_stale_issues,
    purge_untracked_repo_issues,
    record_daily_stats,
    replace_general_repos,
    replace_priority_repos,
    reset_retry_count,
    resync_issue_priority_flags,
    save_pr_review,
    set_general_repo_flags,
    set_last_notified_fingerprint,
    set_priority_repo_flags,
    update_issue_status,
    update_poll_state,
    update_pr_status,
)

LOG_FILE = Path(__file__).resolve().parent.parent / "data" / "daemon.log"
LOG_FILE.parent.mkdir(parents=True, exist_ok=True)

# Curated tracking set — no small-target overrides.
_SMALL_TARGET_REPOS = ()

# Number of fresh (never-reviewed) open PRs auto-reviewed each time the PR
# review worker runs. Store-only: generated reviews are saved locally and never
# auto-posted to GitHub; the user decides when (or if) to post.
_AUTO_REVIEW_PER_CYCLE = 5

# Hard daily budget for auto-generated reviews so background auto-review can't
# grind through the whole open-PR backlog in one sitting.
_AUTO_REVIEW_DAILY_CAP = 20

# No general-feed repos — only the curated priority tracking set.
_LONG_WINDOW_REPOS = ()


_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _webhook_url() -> str | None:
    """Return a publicly reachable webhook URL, or None when not configured."""
    base = settings.webhook_base_url.strip().rstrip("/")
    if not base:
        return None
    parsed = urlparse(base)
    if parsed.scheme != "https" or parsed.hostname in _LOOPBACK_HOSTS:
        return None
    return f"{base}/api/webhooks/github"


async def _ensure_repo_webhooks() -> None:
    """Register GitHub webhooks for tracked repos (org-level targets skipped)."""
    webhook_url = _webhook_url()
    if not webhook_url:
        logger.info("Webhook registration disabled: set WEBHOOK_BASE_URL to a public HTTPS URL to enable it")
        return

    events = ["issues", "issue_comment", "pull_request"]
    headers = {
        "Authorization": f"Bearer {settings.github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(
        base_url="https://api.github.com",
        headers=headers,
        timeout=15,
        follow_redirects=True,
    ) as client:
        # Org-level targets are bare logins (e.g. "OpenMS"), which are not
        # valid /repos/{owner}/{repo} paths. Polling covers them via search.
        tracked = {r["full_name"] for r in (*get_priority_repos(), *get_general_repos()) if not r.get("is_org")}
        for full_name in tracked:
            try:
                hooks = await client.get(f"/repos/{full_name}/hooks")
                if hooks.status_code in (403, 404):
                    logger.warning(
                        "Cannot manage GitHub webhooks (HTTP %d for %s) — token needs webhook write access "
                        "(admin:repo_hook or fine-grained Webhooks: write); skipping registration",
                        hooks.status_code,
                        full_name,
                    )
                    break
                if hooks.status_code != 200:
                    continue
                existing_urls = {h["config"]["url"] for h in hooks.json() if h["config"].get("url")}
                if webhook_url in existing_urls:
                    continue
                resp = await client.post(
                    f"/repos/{full_name}/hooks",
                    json={
                        "name": "web",
                        "active": True,
                        "events": events,
                        "config": {"url": webhook_url, "content_type": "json", "insecure_ssl": "0"},
                    },
                )
                if resp.status_code in (200, 201):
                    logger.info("Registered webhook for %s", full_name)
                else:
                    logger.warning("Failed to register webhook for %s: HTTP %d", full_name, resp.status_code)
            except Exception:
                logger.exception("Webhook registration error for %s", full_name)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        RotatingFileHandler(LOG_FILE, maxBytes=1024 * 512, backupCount=2),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)
DAEMON_LOCK = settings.database_path.parent / "daemon.pid"


def acquire_daemon_lock() -> None:
    """Ensure only one daemon process polls GitHub at a time."""
    DAEMON_LOCK.parent.mkdir(parents=True, exist_ok=True)
    if DAEMON_LOCK.exists():
        try:
            old_pid = int(DAEMON_LOCK.read_text().strip())
            os.kill(old_pid, 0)
            logger.error(
                "Another daemon is already running (PID %d). Stop it before starting a new one: pkill -f 'daemon.main'",
                old_pid,
            )
            sys.exit(1)
        except ValueError, OSError:
            pass
    DAEMON_LOCK.write_text(str(os.getpid()))


def release_daemon_lock() -> None:
    if not DAEMON_LOCK.exists():
        return
    try:
        if int(DAEMON_LOCK.read_text().strip()) == os.getpid():
            DAEMON_LOCK.unlink()
    except ValueError, OSError:
        pass


def _passes_quality_gate(issue: dict[str, Any]) -> bool:
    body = (issue.get("body") or "").strip()
    title = (issue.get("title") or "").strip()
    github_id = issue.get("github_id", "?")
    title_lower = title.lower()

    if not body and len(title) < 15:
        logger.info("Skipping issue %s — no body and short title: %r", github_id, title)
        return False

    if len(body) < 30:
        logger.info("Skipping issue %s — body too short (%d chars)", github_id, len(body))
        return False

    tracking_signals = [
        "[tracking]",
        "[tracker]",
        "[epic]",
        "[roadmap]",
        "[meta]",
        "tracking issue",
        "umbrella issue",
        "master issue",
        "parent issue",
    ]
    if any(s in title_lower for s in tracking_signals):
        logger.info("Skipping issue %s — tracking/epic/meta issue", github_id)
        return False

    vague_titles = {"update", "issue", "todo", "refactor", "cleanup", "misc", "changes", "stuff"}
    title_words = set(title_lower.split())
    if len(body) < 40 and len(title_words - vague_titles) <= 2:
        logger.info("Skipping issue %s — vague title + short body", github_id)
        return False

    spam_signals = ["http://", "https://", "buy ", "free ", "click here"]
    body_lower = body.lower()
    if any(signal in body_lower for signal in spam_signals) and len(body) < 100:
        logger.info("Skipping issue %s — looks like spam", github_id)
        return False

    body_no_code = body_lower
    for match in __import__("re").finditer(r"```[\s\S]*?```", body_lower):
        body_no_code = body_no_code.replace(match.group(), "")
    words = body_no_code.split()
    if len(words) < 8 and "?" not in title and "?" not in body_lower:
        logger.info("Skipping issue %s — body is mostly code with no explanation", github_id)
        return False

    return True


async def process_issue(
    issue_data: dict[str, Any],
    triage_engine: TriageEngine,
    *,
    engine: ClaimabilityService | None = None,
    notify: bool = True,
) -> bool:
    """One decision path for discovery, webhooks and manual polls."""
    github_id = issue_data["github_id"]
    was_seen = is_issue_seen(github_id)
    claimability = engine or get_engine()
    previous = get_eligibility(github_id)
    if was_seen and previous and previous["status"] == "eligible" and not policy.freshness_of(previous)["stale"]:
        return False

    result = await claimability.verify(
        github_id,
        force=bool(issue_data.get("webhook_event") or issue_data.get("refresh_requested")),
        issue=issue_data,
        source="webhook" if issue_data.get("webhook_event") else "poll",
    )
    legacy_ok = passes_claim_verification(
        issue_data,
        skip_created_check=bool(issue_data.get("is_small_target") or issue_data.get("is_long_window")),
    )
    if not settings.claimability_engine_enabled and result["status"] != "eligible" and legacy_ok:
        logger.info(
            "Claimability shadow mismatch for %s: legacy=eligible engine=%s reasons=%s",
            github_id,
            result["status"],
            result["reason_codes"],
        )
    authoritative_ok = result["status"] == "eligible" and not result["stale"]
    if not authoritative_ok:
        mark_issue_seen(github_id)
        logger.info("Skipping issue %s — claimability result %s", github_id, result["status"])
        return False

    existing = get_issue_by_github_id(github_id)
    issue_id = insert_issue(issue_data)
    mark_issue_seen(github_id)
    if not existing:
        logger.info("New issue #%d: %s", issue_id, issue_data["title"])
        update_issue_status(issue_id, "pending")

    if notify:
        await _dispatch_issue_notifications([issue_data], claimability)

    return True


async def _macos_sender(issue: dict[str, Any]) -> None:
    notify_new_issue(
        issue["title"],
        issue["repo_full_name"],
        issue["html_url"],
        priority=issue.get("is_priority", False),
    )


async def _dispatch_issue_notifications(
    issues: list[dict[str, Any]],
    engine: ClaimabilityService | None = None,
) -> None:
    """Force a fresh check before every send, with one cap for the whole cycle."""
    claimability = engine or get_engine()
    cap = max(0, settings.max_notifications_per_cycle)
    for issue in issues[:cap]:
        outcome = await claimability.dispatch(
            issue["github_id"],
            issue=issue,
            channels=("dashboard", "macos"),
            senders={"macos": _macos_sender},
        )
        logger.info("Notification dispatch for %s: %s", issue["github_id"], outcome)

    deferred = issues[cap:]
    if not deferred:
        return
    eligible_deferred = []
    for issue in deferred:
        result = await claimability.verify(issue["github_id"], force=True, issue=issue, source="digest")
        if result["status"] == "eligible" and not result["stale"]:
            eligible_deferred.append(issue)
    if not eligible_deferred:
        return
    for issue in eligible_deferred:
        await claimability.dispatch(
            issue["github_id"],
            issue=issue,
            channels=("dashboard",),
            senders={},
        )
    to_digest: list[dict[str, Any]] = []
    for issue in eligible_deferred:
        row = get_eligibility(issue["github_id"]) or {}
        fingerprint = row.get("state_fingerprint", "")
        already_sent = has_notification_for_state(
            issue["github_id"],
            fingerprint,
            "macos",
            row.get("last_notified_fingerprint"),
        )
        if already_sent:
            continue
        append_eligibility_event(
            {
                "github_id": issue["github_id"],
                "event_type": "notification_pending",
                "status": "eligible",
                "reason_codes": [],
                "state_fingerprint": fingerprint,
                "evidence": {
                    "channel": "macos",
                    "digest": True,
                    "dedupe": {
                        "github_id": issue["github_id"],
                        "state_fingerprint": fingerprint,
                        "channel": "macos",
                        "last_notified_fingerprint": fingerprint,
                    },
                },
                "source": "digest",
                "channel": "macos",
            }
        )
        to_digest.append(issue)
    if not to_digest:
        return
    try:
        notify_issue_digest(to_digest, priority=any(issue.get("is_priority") for issue in to_digest))
    except Exception as exc:
        logger.warning("Claimability digest delivery failed: %s", exc)
        for issue in to_digest:
            append_eligibility_event(
                {
                    "github_id": issue["github_id"],
                    "event_type": "notification_failed",
                    "status": "uncertain",
                    "reason_codes": ["VERIFICATION_FAILED"],
                    "state_fingerprint": (get_eligibility(issue["github_id"]) or {}).get("state_fingerprint", ""),
                    "evidence": {"channel": "macos", "digest": True, "error_class": type(exc).__name__},
                    "source": "digest",
                    "channel": "macos",
                }
            )
        return
    for issue in to_digest:
        fingerprint = (get_eligibility(issue["github_id"]) or {}).get("state_fingerprint", "")
        append_eligibility_event(
            {
                "github_id": issue["github_id"],
                "event_type": "notification_sent",
                "status": "eligible",
                "reason_codes": [],
                "state_fingerprint": fingerprint,
                "evidence": {
                    "channel": "macos",
                    "digest": True,
                    "dedupe": {
                        "github_id": issue["github_id"],
                        "state_fingerprint": fingerprint,
                        "channel": "macos",
                        "last_notified_fingerprint": fingerprint,
                    },
                },
                "source": "digest",
                "channel": "macos",
            }
        )
        set_last_notified_fingerprint(issue["github_id"], fingerprint)
    logger.info("Batched %d notification(s) into a digest", len(to_digest))


async def process_webhooks(
    poller: GitHubPoller,
    triage_engine: TriageEngine,
    pr_discovery: PRDiscovery | None = None,
    engine: ClaimabilityService | None = None,
) -> list[dict[str, Any]]:
    """Drain queued webhooks and return the issues that were newly inserted."""
    processed = 0
    new_issues: list[dict[str, Any]] = []
    for entry in fetch_pending_webhooks():
        payload = entry["payload"]
        if isinstance(payload, str):
            import json

            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                mark_webhook_processed(entry["id"])
                continue
        mark_webhook_processed(entry["id"])
        if payload.get("pull_request"):
            if pr_discovery and await pr_discovery.ingest_webhook(payload):
                pr = payload.get("pull_request") or {}
                repo = payload.get("repository") or {}
                logger.info(
                    "Ingested PR webhook: %s#%s",
                    repo.get("full_name"),
                    pr.get("number"),
                )
            continue
        issue_data = poller.issue_from_webhook(payload)
        if issue_data and await process_issue(issue_data, triage_engine, engine=engine, notify=False):
            processed += 1
            new_issues.append(issue_data)
    if processed:
        logger.info("Processed %d webhook event(s)", processed)
    return new_issues


async def _review_single(
    pull: dict[str, Any], reviewer: PRReviewer, sem: asyncio.Semaphore, *, notify: bool = True, source: str = "manual"
) -> bool:
    """Generate a PR review and store it. Returns True if a review was produced."""
    pull_id = pull["id"]
    async with sem:
        try:
            review_markdown = await reviewer.review_pull(pull)
            save_pr_review(pull_id, review_markdown, status="ready", source=source)
            logger.info("PR review ready: %s#%s", pull["repo_full_name"], pull["number"])
            if notify:
                notify_pr_review(pull["repo_full_name"], pull["number"], pull["html_url"])
            return True
        except ArchivedRepoError:
            logger.info("Skipping %s#%s — repo is archived (read-only)", pull["repo_full_name"], pull["number"])
            delete_pull(pull["repo_full_name"], pull["number"])
            return False
        except Exception as exc:
            logger.exception("PR review failed for %s#%s", pull["repo_full_name"], pull["number"])
            mark_review_error(pull_id, str(exc)[:500])
            return False


async def process_pr_reviews(reviewer: PRReviewer) -> int:
    """Generate reviews for PRs the user explicitly queued, plus auto-review a
    bounded number of fresh PRs (store-only, never auto-posted) up to the daily
    cap. Returns count of new reviews."""
    sem = asyncio.Semaphore(2)
    done = 0

    # 1) User-queued PRs first (status 'reviewing' or 'error') — notify on completion.
    #    These are always processed regardless of the daily auto cap.
    pending = get_pulls_needing_review()
    for pull in pending:
        if await _review_single(pull, reviewer, sem, notify=True):
            done += 1

    # 2) Auto-review fresh PRs that have never been queued. Store-only (no notify)
    #    and capped to the remaining daily budget.
    remaining = _AUTO_REVIEW_DAILY_CAP - count_auto_reviews_today()
    if remaining > 0:
        fresh = get_fresh_pulls_for_auto_review(limit=min(_AUTO_REVIEW_PER_CYCLE, remaining))
        for pull in fresh:
            if await _review_single(pull, reviewer, sem, notify=False, source="auto"):
                done += 1

    if done:
        logger.info("Generated %d PR review(s)", done)
    return done


async def _triage_single(issue_id: int, triage_engine: TriageEngine, sem: asyncio.Semaphore) -> bool:
    issue = get_issue(issue_id)
    if not issue or issue["status"] == "complete":
        dequeue_triage(issue_id)
        return False

    async with sem:
        logger.info("Processing queued triage for issue #%d: %s", issue_id, issue["title"])
        update_issue_status(issue_id, "extracting")
        file_context, file_paths = await asyncio.to_thread(extract_repo_context, issue["repo_clone_url"])

        update_issue_status(issue_id, "triaging")
        try:
            result = await triage_engine.triage(
                title=issue["title"],
                body=issue["body"],
                labels=issue["labels"],
                language=issue.get("language"),
                repo_url=issue["html_url"],
                file_context=file_context,
                file_paths=file_paths,
            )
            difficulty = parse_difficulty(result["action_plan"])
            insert_triage_report(
                issue_id=issue_id,
                architecture_context=result["architecture_context"],
                issue_breakdown=result["issue_breakdown"],
                action_plan=result["action_plan"],
                raw_response=result["raw_response"],
                difficulty=difficulty,
                claim_comment=result.get("claim_comment"),
            )
            update_issue_status(issue_id, "complete")
            logger.info("Queued triage complete for issue #%d", issue_id)
        except Exception as exc:
            logger.exception("Queued triage failed for issue #%d", issue_id)
            update_issue_status(issue_id, "error", str(exc))

        dequeue_triage(issue_id)
        return True


_TRIAGE_QUEUE_LOCK = asyncio.Lock()


async def process_triage_queue(triage_engine: TriageEngine) -> int:
    async with _TRIAGE_QUEUE_LOCK:
        issue_ids = get_pending_triage_requests()
        if not issue_ids:
            return 0
        sem = asyncio.Semaphore(3)
        results = await asyncio.gather(*[_triage_single(iid, triage_engine, sem) for iid in issue_ids])
        return sum(1 for r in results if r)


def _auto_queue_triage() -> int:
    """Optionally enqueue a capped number of pending issues each cycle."""
    limit = settings.auto_triage_per_cycle
    if limit <= 0:
        return 0
    ids = get_triage_candidates(limit)
    for issue_id in ids:
        enqueue_triage(issue_id)
    if ids:
        logger.info("Auto-queued %d issue(s) for triage", len(ids))
    return len(ids)


async def triage_queue_worker(triage_engine: TriageEngine) -> None:
    """Continuously drain the triage queue so clicks are processed immediately."""
    while True:
        processed = 0
        try:
            processed = await process_triage_queue(triage_engine)
        except Exception:
            logger.exception("Triage queue worker error")
        await asyncio.sleep(1 if processed else 3)


async def pr_review_worker(pr_reviewer: PRReviewer) -> None:
    """Continuously drain user-queued PR reviews so clicks are processed immediately."""
    while True:
        processed = 0
        try:
            processed = await process_pr_reviews(pr_reviewer)
        except Exception:
            logger.exception("PR review worker error")
        await asyncio.sleep(1 if processed else 5)


async def poll_cycle(
    poller: GitHubPoller,
    triage_engine: TriageEngine,
    pr_discovery: PRDiscovery | None = None,
    engine: ClaimabilityService | None = None,
) -> None:
    purged = purge_stale_issues()
    if purged:
        logger.info("Purged %d stale or viewed issue(s) from feed", purged)

    cycle_new_issues = await process_webhooks(poller, triage_engine, pr_discovery=pr_discovery, engine=engine)

    if pr_discovery:
        await pr_discovery.scan_priority_repos()
        await pr_discovery.scan_general_repos()

    all_priority = await poller.fetch_priority_issues()
    priority_new = 0

    for issue_data in all_priority:
        if not issue_data.get("is_high_priority"):
            continue
        if not matches_language_preference(issue_data, get_preferences()):
            mark_issue_seen(issue_data["github_id"])
            continue
        if not _passes_quality_gate(issue_data):
            mark_issue_seen(issue_data["github_id"])
            continue
        if await process_issue(issue_data, triage_engine, engine=engine, notify=False):
            priority_new += 1
            cycle_new_issues.append(issue_data)

    # One cap for the whole cycle (webhooks + polling), not one per source.
    await _dispatch_issue_notifications(cycle_new_issues, engine)

    issues, total_count, search_note = await poller.fetch_issues()
    new_count = 0
    skipped_seen = 0
    skipped_label = 0
    skipped_language = 0
    skipped_quality = 0
    skipped_claimed = 0

    for issue_data in issues:
        if not matches_label_preference(issue_data, get_preferences()):
            mark_issue_seen(issue_data["github_id"])
            skipped_label += 1
            continue
        if not matches_language_preference(issue_data, get_preferences()):
            mark_issue_seen(issue_data["github_id"])
            skipped_language += 1
            continue
        if not _passes_quality_gate(issue_data):
            mark_issue_seen(issue_data["github_id"])
            skipped_quality += 1
            continue
        if await process_issue(issue_data, triage_engine, engine=engine, notify=False):
            new_count += 1
        else:
            skipped_claimed += 1

    message = search_note or (
        f"No fresh issues in the last {settings.issue_discovery_window_minutes} minutes"
        if not issues and not new_count
        else None
    )

    update_poll_state(
        len(all_priority) + len(issues),
        priority_new + new_count,
        total_count,
        message,
        skip_label=skipped_label,
        skip_language=skipped_language,
        skip_quality=skipped_quality,
        skip_claimed=skipped_claimed,
        skip_seen=skipped_seen,
    )
    logger.info(
        "Poll cycle complete: %d priority fetched, %d priority new | "
        "%d general fetched, %d general new, %d skipped (%s)",
        len(all_priority),
        priority_new,
        len(issues),
        new_count,
        skipped_seen,
        f"total on GitHub: {total_count}" if total_count else "search skipped",
    )

    _auto_queue_triage()
    record_daily_stats()
    await retry_errored_issues()
    await check_pr_checks()


async def _retry_single_issue(issue_row: dict[str, Any], sem: asyncio.Semaphore) -> None:
    issue_id = issue_row["id"]
    async with sem:
        logger.info("Retrying triage for issue #%d (attempt %d)", issue_id, issue_row.get("retry_count", 0) + 1)
        increment_retry_count(issue_id)
        issue_data = {
            "title": issue_row["title"],
            "body": issue_row.get("body", ""),
            "html_url": issue_row["html_url"],
            "repo_full_name": issue_row["repo_full_name"],
            "repo_clone_url": issue_row["repo_clone_url"],
            "labels": issue_row.get("labels", []),
            "language": issue_row.get("language"),
            "github_id": issue_row.get("github_id"),
        }
        if isinstance(issue_data["labels"], str):
            import json

            issue_data["labels"] = json.loads(issue_data["labels"])
        if issue_data["github_id"] is None:
            return
        from daemon.triage import TriageEngine

        triage_engine = TriageEngine()
        try:
            update_issue_status(issue_id, "extracting")
            file_context, file_paths = await asyncio.to_thread(extract_repo_context, issue_row["repo_clone_url"])
            update_issue_status(issue_id, "triaging")
            result = await triage_engine.triage(
                title=issue_data["title"],
                body=issue_data.get("body", ""),
                labels=issue_data["labels"],
                language=issue_data.get("language"),
                repo_url=issue_data["html_url"],
                file_context=file_context,
                file_paths=file_paths,
            )
            difficulty = parse_difficulty(result["action_plan"])
            insert_triage_report(
                issue_id=issue_id,
                architecture_context=result["architecture_context"],
                issue_breakdown=result["issue_breakdown"],
                action_plan=result["action_plan"],
                raw_response=result["raw_response"],
                difficulty=difficulty,
                claim_comment=result.get("claim_comment"),
            )
            update_issue_status(issue_id, "complete")
            reset_retry_count(issue_id)
            logger.info("Retry triage succeeded for issue #%d", issue_id)
        except Exception as exc:
            logger.exception("Retry triage failed for issue #%d", issue_id)
            update_issue_status(issue_id, "error", str(exc))


async def retry_errored_issues() -> None:
    errored = get_errored_issues_for_retry()
    if not errored:
        return
    sem = asyncio.Semaphore(3)
    tasks = [_retry_single_issue(row, sem) for row in errored]
    await asyncio.gather(*tasks)


async def check_pr_checks() -> None:
    pending = get_prs_pending_checks()
    if not pending:
        return
    headers = {
        "Authorization": f"Bearer {settings.github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(headers=headers, timeout=15.0) as client:
        for pr in pending:
            try:
                owner_repo = pr["repo_full_name"]
                sha = pr["pr_head_sha"]
                resp = await client.get(
                    f"https://api.github.com/repos/{owner_repo}/commits/{sha}/check-runs",
                )
                if resp.status_code != 200:
                    continue
                data = resp.json()
                check_runs = data.get("check_runs", [])
                if not check_runs:
                    continue
                concluded = [c for c in check_runs if c.get("status") == "completed"]
                if not concluded:
                    update_pr_status(pr["issue_id"], "pending")
                    continue
                all_success = all(c.get("conclusion") == "success" for c in concluded)
                update_pr_status(
                    pr["issue_id"],
                    "success" if all_success else "failure",
                )
                logger.info(
                    "PR check status for issue #%d: %s",
                    pr["issue_id"],
                    "success" if all_success else "failure",
                )
            except Exception:
                logger.exception("Failed to check PR checks for issue #%d", pr["issue_id"])


async def interruptible_sleep(seconds: int) -> bool:
    for _ in range(seconds):
        if is_poll_requested():
            logger.info("Poll requested — running early")
            return True
        await asyncio.sleep(1)
    return False


async def _validate_github_token() -> bool:
    """Return True if the configured GitHub token authenticates successfully."""
    headers = {
        "Authorization": f"Bearer {settings.github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        async with httpx.AsyncClient(base_url="https://api.github.com", headers=headers, timeout=15) as client:
            resp = await client.get("/user")
            return resp.status_code == 200
    except httpx.HTTPError:
        return False


async def run() -> None:
    acquire_daemon_lock()
    init_db()

    if not await _validate_github_token():
        logger.error(
            "GitHub token is invalid or expired (HTTP 401). "
            "Update GITHUB_TOKEN in .env with a valid token and restart the daemon."
        )
        release_daemon_lock()
        return

    # Priority scope: curated tracking set only. All are high priority
    # (polled every cycle, notified, relaxed claim checks).
    priority_repos = [
        "vllm-project/vllm",
        "BerriAI/litellm",
        "OpenHands/OpenHands",
        "run-llama/llama_index",
        "stanfordnlp/dspy",
        "huggingface/transformers",
        "huggingface/datasets",
        "pgmpy",
        "napari",
        "pyOpenSci",
        # Scientific ML / numerical-science targets (org-level where noted).
        "blender",
        "deepchem",
        "git/git",
        "ML4SCI",
        "numfocus",
        "OpenMS",
        "OWASP",
        "sugarlabs",
        "temporalio",
        "GenAI-Security-Project",
        # GSoC 2026 orgs with fast maintainer response and recent merges.
        "ohcnetwork/care_fe",
        "meshery/meshery",
        "webpack/webpack",
        "internetarchive/openlibrary",
        "laurent22/joplin",
        "google-gemini/gemini-cli",
        "CircuitVerse/CircuitVerse",
        "sympy/sympy",
    ]
    resume_repos = set(priority_repos)
    replace_priority_repos(priority_repos, high_priority=resume_repos)
    for small in _SMALL_TARGET_REPOS:
        set_priority_repo_flags(small, is_small_target=True)

    # No general feed — only the curated priority tracking set above.
    general_repos = []
    replace_general_repos(general_repos)
    for long_win in _LONG_WINDOW_REPOS:
        set_general_repo_flags(long_win, is_long_window=True)
    resync_issue_priority_flags()
    purged_untracked = purge_untracked_repo_issues()
    if purged_untracked:
        logger.info("Purged %d issue(s) from repos no longer in the feed scope", purged_untracked)

    poller = GitHubPoller()
    triage_engine = TriageEngine()
    pr_discovery = PRDiscovery()
    pr_reviewer = PRReviewer()
    claimability_engine = get_engine()
    claimability_engine.budget.refresh()

    # Register webhooks for all tracked repos (idempotent — skips if already present).
    await _ensure_repo_webhooks()

    logger.info(
        "Daemon started — polling every %ds (discovery window: last %d minutes) — db=%s token=%s",
        settings.poll_interval_seconds,
        settings.issue_discovery_window_minutes,
        str(settings.database_path.resolve()),
        "present" if settings.github_token else "MISSING",
    )

    triage_task = asyncio.create_task(triage_queue_worker(triage_engine))
    pr_review_task = asyncio.create_task(pr_review_worker(pr_reviewer))

    try:
        retried = await claimability_engine.retry_uncertain(limit=10)
        if retried:
            logger.info("Replayed %d uncertain verification(s) after restart", retried)
        while True:
            try:
                await poll_cycle(
                    poller,
                    triage_engine,
                    pr_discovery=pr_discovery,
                    engine=claimability_engine,
                )
            except Exception:
                logger.exception("Poll cycle failed")
                update_poll_state(
                    0,
                    0,
                    0,
                    "Poll cycle failed — check daemon logs and GitHub token",
                )

            await interruptible_sleep(settings.poll_interval_seconds)
    finally:
        triage_task.cancel()
        pr_review_task.cancel()
        await poller.close()
        await claimability_engine.close()
        await pr_discovery.close()
        await pr_reviewer.close()
        release_daemon_lock()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
