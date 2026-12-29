import asyncio
import logging
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from claimability.policy import MAINTAINER_ASSOCIATIONS
from config.settings import settings
from daemon.rate_limiter import GitHubRateLimiter
from daemon.target_filters import filter_key_for_repo, passes_target_filter
from db.store import get_general_repos, get_last_poll_time, get_preferences, get_priority_repos, is_priority_repo

logger = logging.getLogger(__name__)

_LINKED_PR_BODY_RE = re.compile(
    r"github\.com/[\w.-]+/[\w.-]+/pull/\d+",
    re.IGNORECASE,
)
_CLAIMED_BODY_RE = re.compile(
    r"\b(i['\u2019]ll\s+(take|work\s+on|implement|fix)|i\s+(claim|want\s+this)|claim\s+this\s+(bounty|issue))\b",
    re.IGNORECASE,
)

_GOOD_ISSUE_LABELS = frozenset(
    {
        "good first issue",
        "good-first-issue",
        "help wanted",
        "help-wanted",
        "bug",
        "enhancement",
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

# High-signal labels watched across every repository, not only curated targets.
# This is discovery only; claimability still gates every issue before display.
TRACKED_LABELS = (
    "gsoc2027:pre",
    "rfc",
    "research",
    "architecture",
    "proposal",
    "design",
    "performance",
    "reliability",
    "security",
    "investigation",
    "spike",
    "observability",
    "concurrency",
    "accessibility",
)

# Canonical aliases for common label variants used by large repos.
# Maps variant → canonical preferred label so repos like Twenty, SigNoz,
# and Strapi surface issues that would otherwise be filtered out.
_LABEL_ALIASES: dict[str, str] = {
    "type:bug": "bug",
    "issue:bug": "bug",
    "type:enhancement": "enhancement",
    "issue:enhancement": "enhancement",
    "type:feature": "feature",
    "type:fix": "fix",
    "type:improvement": "improvement",
    "type:good first issue": "good first issue",
    "good-first-issue": "good first issue",
    "help-wanted": "help wanted",
    "kind:bug": "bug",
    "kind:enhancement": "enhancement",
    "kind:feature": "feature",
    "area:bug": "bug",
    "c:bug": "bug",
    "c:enhancement": "enhancement",
    "c:feature": "feature",
    "bug:confirmed": "bug",
    "confirmed": "bug",
}


def _label_name(label: Any) -> str:
    name = label.get("name") if isinstance(label, dict) else label
    return name if isinstance(name, str) else ""


def _normalize_label(name: str) -> str:
    return re.sub(r"\s*:\s*", ":", name.strip().lower())


_BOUNTY_LABELS = frozenset(
    {
        "bounty",
        "\U0001f48e",
        "$",
        "reward",
        "paid",
        "funded",
        "incentive",
        "sponsor",
        "algora",
        "gitcoin",
        "issuehunt",
        "bountysource",
        "has:bounty",
    }
)

_DOLLAR_RE = re.compile(
    r"\$\s*([\d,]+(?:\.\d{1,2})?)"
    r"|(?:bounty|reward|prize)\s*[:=]?\s*\$?\s*([\d,]+(?:\.\d{1,2})?)"
    r"|([\d,]+(?:\.\d{1,2})?)\s*(?:USD|USDC|USDT)",
    re.IGNORECASE,
)


def freshness_cutoff_utc(
    window_minutes: int | None = None,
) -> datetime:
    """UTC timestamp for the start of the discovery window."""
    minutes = window_minutes or settings.issue_discovery_window_minutes
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def format_created_filter(cutoff: datetime) -> str:
    """GitHub Search API ``created:>=`` qualifier in UTC ISO-8601 form."""
    return f"created:>={cutoff.strftime('%Y-%m-%dT%H:%M:%SZ')}"


def progressive_cutoff_utc() -> datetime:
    last_poll = get_last_poll_time()
    if last_poll is None:
        return freshness_cutoff_utc()
    lookback = timedelta(minutes=settings.search_lookback_minutes)
    return max(freshness_cutoff_utc(), last_poll - lookback)


def build_search_query(
    prefs: dict[str, Any] | None = None,
    cutoff: datetime | None = None,
) -> str:
    """Build GitHub issue search query for pristine, unclaimed recent issues.

    Note: ``label:`` and ``language:`` qualifiers return zero results when
    OR-combined in issue search, so both are filtered post-fetch using repo
    metadata instead of in the query.
    """
    prefs = prefs or get_preferences()
    min_stars = prefs.get("min_stars", settings.min_repo_stars)
    cutoff = cutoff or freshness_cutoff_utc()

    parts = [
        "is:issue",
        "is:open",
        format_created_filter(cutoff),
    ]
    if settings.max_issue_comments == 0:
        parts.append("comments:0")
    if min_stars > 0:
        parts.append(f"stars:>{min_stars}")

    for prio in get_priority_repos():
        if prio.get("is_org"):
            parts.append(f"-org:{prio['owner']}")
        else:
            parts.append(f"-repo:{prio['full_name']}")

    langs = prefs.get("languages") or []
    for lang in langs:
        parts.append(f"language:{lang.lower()}")

    return " ".join(parts)


def build_priority_query(full_name: str, cutoff: datetime | None = None, *, include_created: bool = True) -> str:
    cutoff = cutoff or freshness_cutoff_utc()
    parts = [
        "is:issue",
        "is:open",
        f"repo:{full_name}",
    ]
    if include_created:
        parts.append(format_created_filter(cutoff))
    if settings.max_issue_comments == 0:
        parts.append("comments:0")
    return " ".join(parts)


def build_org_query(org: str, cutoff: datetime | None = None) -> str:
    cutoff = cutoff or freshness_cutoff_utc()
    parts = [
        "is:issue",
        "is:open",
        format_created_filter(cutoff),
        f"org:{org}",
    ]
    if settings.max_issue_comments == 0:
        parts.append("comments:0")
    return " ".join(parts)


def build_label_query(label: str, cutoff: datetime | None = None) -> str:
    cutoff = cutoff or freshness_cutoff_utc()
    comments = "comments:0" if settings.max_issue_comments == 0 else f"comments:<={settings.max_issue_comments}"
    return f'is:issue is:open label:"{label}" {comments} {format_created_filter(cutoff)}'


def detect_bounty(item: dict[str, Any]) -> dict[str, Any]:
    labels = [label["name"].lower() for label in item.get("labels", [])]
    title = item.get("title", "")
    body = item.get("body") or ""
    text = f"{title}\n{body}"

    is_bounty = bool(_BOUNTY_LABELS & set(labels))
    amount = None

    if not is_bounty:
        is_bounty = any(kw in text.lower() for kw in ("bounty", "reward", "prize"))

    m = _DOLLAR_RE.search(text)
    if m:
        raw = m.group(1) or m.group(2) or m.group(3)
        if raw and raw.strip():
            try:
                amount = float(raw.replace(",", ""))
            except ValueError:
                pass

    return {"is_bounty": is_bounty, "bounty_amount": amount}


def has_good_issue_label(item: dict[str, Any]) -> bool:
    """Require at least one preferred label (good first issue / help wanted / bug / enhancement)."""
    prefs = get_preferences()
    preferred = {label.lower() for label in (prefs.get("labels") or [])}
    if not preferred:
        preferred = set(_GOOD_ISSUE_LABELS)
    labels = [_normalize_label(_label_name(label)) for label in item.get("labels", [])]
    canonical = {_LABEL_ALIASES.get(lb, lb) for lb in labels}
    return bool(preferred & canonical)


def passes_claim_verification(
    item: dict[str, Any],
    cutoff: datetime | None = None,
    *,
    is_priority: bool = False,
    skip_created_check: bool = False,
) -> bool:
    cutoff = cutoff or freshness_cutoff_utc()

    if item.get("state") != "open":
        return False

    if "pull_request" in item:
        return False

    if not is_priority:
        if item.get("comments", 0) > settings.max_issue_comments:
            return False

    assignees = item.get("assignees") or []
    if assignees or item.get("assignee"):
        return False

    body = item.get("body") or ""
    if _LINKED_PR_BODY_RE.search(body):
        return False
    if not is_priority and _CLAIMED_BODY_RE.search(body):
        return False

    created_at = item.get("created_at")
    if created_at and not skip_created_check:
        created = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        if created < cutoff:
            return False

    return True


def matches_language_preference(issue: dict[str, Any], prefs: dict[str, Any] | None = None) -> bool:
    prefs = prefs or get_preferences()
    preferred = {lang.lower() for lang in (prefs.get("languages") or [])}
    if not preferred:
        return True
    language = (issue.get("language") or "").lower()
    if not language:
        return True
    return language in preferred


def matches_label_preference(issue: dict[str, Any], prefs: dict[str, Any] | None = None) -> bool:
    prefs = prefs or get_preferences()
    preferred = {label.lower() for label in (prefs.get("labels") or [])}
    if not preferred:
        return True
    issue_labels = {_normalize_label(_label_name(label)) for label in (issue.get("labels") or [])}
    canonical = {_LABEL_ALIASES.get(lb, lb) for lb in issue_labels}
    return bool(preferred & canonical)


# Unicode blocks that indicate non-English text
_NON_ENGLISH_RANGES = [
    (0x0600, 0x06FF),  # Arabic
    (0x0400, 0x04FF),  # Cyrillic
    (0x4E00, 0x9FFF),  # CJK Unified
    (0x3040, 0x309F),  # Hiragana
    (0x30A0, 0x30FF),  # Katakana
    (0xAC00, 0xD7AF),  # Hangul
    (0x0E00, 0x0E7F),  # Thai
    (0x0900, 0x097F),  # Devanagari
    (0x0590, 0x05FF),  # Hebrew
    (0x1F600, 0x1F64F),  # Emoticons (not language, but often used non-English)
]


def is_mostly_english(text: str | None, threshold: float = 0.15) -> bool:
    """Return False if > threshold fraction of chars are from non-English scripts."""
    if not text:
        return True
    total = 0
    non_english = 0
    for ch in text:
        cat = unicodedata.category(ch)
        if cat.startswith("L") or cat.startswith("N") or cat in ("Po", "Pd", "Ps", "Pe", "Pi", "Pf"):
            total += 1
            cp = ord(ch)
            if any(lo <= cp <= hi for lo, hi in _NON_ENGLISH_RANGES):
                non_english += 1
    if total == 0:
        return True
    return (non_english / total) < threshold


# Hardcoded language map for known repos to avoid API calls
_KNOWN_REPOS: dict[str, str] = {
    "python/cpython": "python",
    "numpy/numpy": "python",
    "numpy/numtype": "python",
    "scipy/scipy": "python",
    "scipy/scipy-stubs": "python",
    "pandas-dev/pandas": "python",
    "mne-tools/mne-python": "python",
    "napari/napari": "python",
    "napari/docs": "python",
    "statsmodels/statsmodels": "python",
    "sktime/sktime": "python",
    "pgmpy/pgmpy": "python",
    "tensorflow/quantum": "python",
    "microsoft/onnxscript": "python",
    "AcademySoftwareFoundation/OpenCue": "python",
    "data-8/datascience": "python",
    "nodejs/node": "javascript",
    "denoland/deno": "typescript",
    "uwdata/arquero": "javascript",
    "simple-statistics/simple-statistics": "javascript",
    "tensorflow/tfjs": "typescript",
    "xenova/transformers.js": "typescript",
    "BrainJS/brain.js": "javascript",
    "ml5js/ml5-nextgen": "javascript",
    "d3/d3": "javascript",
    "pixijs/pixijs": "typescript",
    "mrdoob/three.js": "javascript",
    "facebook/react": "javascript",
    "vuejs/core": "typescript",
    "vercel/next.js": "typescript",
    "angular/angular": "typescript",
    "sveltejs/svelte": "typescript",
    "jestjs/jest": "javascript",
    "expressjs/express": "javascript",
    "axios/axios": "javascript",
    "lodash/lodash": "javascript",
    "nuxt/nuxt": "typescript",
    "reduxjs/redux": "typescript",
    "chartjs/Chart.js": "javascript",
    "sass/sass": "typescript",
    "microsoft/TypeScript": "typescript",
    "microsoft/onnxruntime": "c",
    "duckdb/duckdb-wasm": "typescript",
    "microsoft/vscode": "typescript",
    "home-assistant/core": "python",
    "ansible/ansible": "python",
    "scikit-learn/scikit-learn": "python",
    "keras-team/keras": "python",
    "pytorch/pytorch": "python",
    "apache/airflow": "python",
    "django/django": "python",
    "psf/requests": "python",
    "certifi/python-certifi": "python",
    "fastapi/fastapi": "python",
    "tiangolo/fastapi": "python",
    "pallets/flask": "python",
    "getsentry/sentry": "python",
    "bokeh/bokeh": "python",
    "jupyter/notebook": "python",
    "jupyterlab/jupyterlab": "typescript",
    "ipython/ipython": "python",
    "pre-commit/pre-commit": "python",
    "tailwindlabs/tailwindcss": "javascript",
    "prettier/prettier": "javascript",
    "eslint/eslint": "javascript",
    "webpack/webpack": "javascript",
    "babel/babel": "javascript",
    "gulpjs/gulp": "javascript",
    "parcel-bundler/parcel": "javascript",
    "rollup/rollup": "javascript",
    "mochajs/mocha": "javascript",
    "jasmine/jasmine": "javascript",
    "cypress-io/cypress": "typescript",
    "storybookjs/storybook": "typescript",
    "immerjs/immer": "typescript",
    "mobxjs/mobx": "typescript",
    "solidjs/solid": "typescript",
    "gatsbyjs/gatsby": "javascript",
    "remix-run/remix": "typescript",
    "TanStack/query": "typescript",
    "TanStack/router": "typescript",
    "trpc/trpc": "typescript",
    "pmndrs/zustand": "typescript",
    "vercel/swr": "typescript",
    "npm/cli": "javascript",
    "yarnpkg/berry": "typescript",
    "oven-sh/bun": "javascript",
    "biomejs/biome": "rust",
}


class GitHubPoller:
    def __init__(self) -> None:
        self._rate_limiter = GitHubRateLimiter()
        self._repo_cache: dict[str, dict[str, Any]] = {}
        self._client = httpx.AsyncClient(
            base_url="https://api.github.com",
            headers={
                "Authorization": f"Bearer {settings.github_token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30.0,
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def fetch_issues(self) -> tuple[list[dict[str, Any]], int, str | None]:
        cutoff = progressive_cutoff_utc()
        repos = get_general_repos()
        if not repos:
            logger.warning("No general-feed repos configured — skipping general fetch")
            return [], 0, "No general-feed repos configured"

        batch = self._general_batch(repos)

        all_issues: list[dict[str, Any]] = []
        total_count = 0

        for r in batch:
            full_name = r["full_name"]
            if is_priority_repo(full_name):
                logger.debug("Skipping %s in general fetch — already in priority scope", full_name)
                continue
            if (await self._fetch_repo_info(full_name)).get("archived"):
                logger.info("Skipping %s — repo is archived (read-only)", full_name)
                continue
            is_long = bool(r.get("is_long_window"))
            repo_cutoff = freshness_cutoff_utc(window_minutes=settings.issue_long_window_minutes) if is_long else cutoff
            repo_issues, ok = await self._fetch_repo_issues_rest(full_name, repo_cutoff, max_pages=2)
            if not ok:
                logger.warning("Fetch unavailable for %s — skipping this cycle", full_name)
                continue
            total_count += len(repo_issues)

            for item in repo_issues:
                if not passes_claim_verification(item, repo_cutoff):
                    continue
                if not has_good_issue_label(item):
                    continue
                issue = await self._normalize_issue(item, is_priority=False)
                if is_mostly_english(issue.get("title")) and is_mostly_english(issue.get("body")):
                    issue["is_priority"] = False
                    issue["is_high_priority"] = False
                    issue["is_long_window"] = is_long
                    all_issues.append(issue)

        return all_issues, total_count, None

    def _general_batch(self, repos: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Round-robin slice of general repos to poll this cycle.

        Uses a rolling index so every repo is eventually polled, but the
        per-cycle search request count stays small enough to avoid GitHub's
        secondary rate limits.
        """
        if not hasattr(self, "_general_batch_idx"):
            self._general_batch_idx = 0
        n = len(repos)
        per_cycle = max(2, min(self._general_batch_size, n))
        start = self._general_batch_idx
        batch = repos[start : start + per_cycle]
        # Wrap around when we reach the end.
        self._general_batch_idx = (start + per_cycle) % n
        if n and len(batch) < per_cycle:
            batch = repos + batch[: per_cycle - len(batch)]
        return batch

    async def _fetch_repo_issues_rest(
        self,
        full_name: str,
        cutoff: datetime,
        max_pages: int = 2,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Fetch open issues from a single repo via the REST API.

        Uses ``GET /repos/{owner}/{repo}/issues`` which returns issues sorted
        by creation date (newest first), without the interaction-sorting
        quirks or rate limits of the search API.
        """
        all_items: list[dict[str, Any]] = []
        any_success = False

        for page in range(1, max_pages + 1):
            items, ok = await self._fetch_repo_issues_page(full_name, page)
            if ok:
                any_success = True
            if not items:
                break
            all_items.extend(items)
            if len(items) < settings.search_per_page:
                break

        # Client-side date filter since REST API doesn't support created:>=
        filtered = [
            it
            for it in all_items
            if not it.get("created_at") or datetime.fromisoformat(it["created_at"].replace("Z", "+00:00")) >= cutoff
        ]
        return filtered, any_success

    async def _fetch_repo_issues_page(self, full_name: str, page: int) -> tuple[list[dict[str, Any]], bool]:
        """Fetch a single page of issues from ``GET /repos/{owner}/{repo}/issues``."""
        await self._rate_limiter.wait_if_needed()

        params = {
            "state": "open",
            "sort": "created",
            "direction": "desc",
            "per_page": settings.search_per_page,
            "page": page,
        }

        for attempt in range(4):
            try:
                response = await self._client.get(f"/repos/{full_name}/issues", params=params)
                self._rate_limiter.update_from_headers(response.headers)

                if response.status_code in (403, 429):
                    await self._rate_limiter.backoff(attempt, response.headers)
                    continue

                response.raise_for_status()
                data = response.json()
                self._rate_limiter.mark_search_complete()

                # REST API returns both issues and PRs; filter out PRs
                items = [it for it in data if "pull_request" not in it]
                return items, True

            except httpx.HTTPStatusError:
                logger.exception("GitHub API HTTP error fetching %s page %d", full_name, page)
                return [], False
            except httpx.RequestError:
                logger.exception("GitHub API request failed fetching %s page %d", full_name, page)
                return [], False

        logger.error("GitHub fetch page %d for %s failed after retries", page, full_name)
        return [], False

    async def _fetch_repo_issues(
        self,
        full_name: str,
        cutoff: datetime,
        max_pages: int,
        is_priority: bool,
        *,
        query: str | None = None,
        is_small_target: bool = False,
        target_key: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch issues for a priority repo.

        For individual repos uses the REST API directly. For org-scoped
        queries (query provided) falls back to the search API.
        """
        if query is not None:
            # Org query — search API; sort by creation so fresh issues are not
            # buried under older high-interaction ones.
            items, _, ok = await self._search_pages(query, max_pages=max_pages, sort="created")
        else:
            items, ok = await self._fetch_repo_issues_rest(full_name, cutoff, max_pages=max_pages)
        if not ok:
            return []
        results: list[dict[str, Any]] = []
        for item in items:
            passed = passes_claim_verification(
                item,
                cutoff,
                is_priority=is_priority,
                skip_created_check=is_small_target,
            )
            if not passed:
                continue
            if not has_good_issue_label(item):
                continue
            issue = await self._normalize_issue(item, is_priority=True)
            if not passes_target_filter(issue, target_key):
                continue
            if is_mostly_english(issue.get("title")) and is_mostly_english(issue.get("body")):
                issue["is_priority"] = True
                issue["is_high_priority"] = is_priority
                issue["is_small_target"] = is_small_target
                results.append(issue)
        return results

    _BATCH_SIZE = 20

    # Max general-feed search requests per cycle; round-robin across all repos.
    _general_batch_size = 22

    async def _fetch_label_issues(self, cutoff: datetime) -> list[dict[str, Any]]:
        """Watch high-signal labels across every repo, no matter the org."""
        candidates: list[tuple[dict[str, Any], str]] = []
        seen: set[int] = set()
        for label in TRACKED_LABELS:
            items, _, ok = await self._search_pages(build_label_query(label, cutoff), max_pages=1, sort="created")
            if not ok:
                continue
            for item in items:
                if item["id"] in seen:
                    continue
                if not passes_claim_verification(item, cutoff, is_priority=True):
                    continue
                if not has_good_issue_label(item):
                    continue
                association = str(item.get("author_association") or "").upper()
                # Without a maintainer comment there can be no endorsement, so
                # non-maintainer authors cannot pass claimability.
                if association not in MAINTAINER_ASSOCIATIONS and not item.get("comments"):
                    continue
                seen.add(item["id"])
                candidates.append((item, label))

        repos = {
            item["repository_url"].rsplit("/", 2)[-2] + "/" + item["repository_url"].rsplit("/", 1)[-1]
            for item, _ in candidates
        }
        if repos:
            semaphore = asyncio.Semaphore(10)

            async def warm(repo: str) -> None:
                async with semaphore:
                    await self._fetch_repo_info(repo)

            await asyncio.gather(*(warm(repo) for repo in repos), return_exceptions=True)

        prefs = get_preferences()
        min_stars = prefs.get("min_stars", settings.min_repo_stars)
        results: list[dict[str, Any]] = []
        for item, label in candidates:
            issue = await self._normalize_issue(item, is_priority=True)
            if issue["repo_stars"] < min_stars or not matches_language_preference(issue, prefs):
                continue
            if not is_mostly_english(issue.get("title")) or not is_mostly_english(issue.get("body")):
                continue
            issue["is_priority"] = True
            issue["is_high_priority"] = True
            issue["is_small_target"] = False
            issue["tracked_label"] = label
            results.append(issue)
        if results:
            logger.info("Found %d tracked-label issue(s)", len(results))
        return results

    async def fetch_priority_issues(self) -> list[dict[str, Any]]:
        cutoff = freshness_cutoff_utc()
        repos = get_priority_repos()
        if not hasattr(self, "_batch_idx"):
            self._batch_idx = 0
        # High-priority (resume) repos are always polled every cycle.
        high_prio = [r for r in repos if r.get("is_high_priority")]
        rotating = [r for r in repos if not r.get("is_high_priority")]
        # Sort: individual repos first, then orgs — repo issues are verified
        # on the same cycle they are fetched, so cover them before broad org searches.

        def _sort_key(r: dict[str, Any]) -> tuple[bool, str]:
            return (bool(r.get("is_org")), r.get("full_name", ""))

        high_prio.sort(key=_sort_key)
        rotating.sort(key=_sort_key)
        batch_start = self._batch_idx % max(len(rotating), 1)
        batch_repos = high_prio + rotating[batch_start : batch_start + self._BATCH_SIZE]
        self._batch_idx = (self._batch_idx + len(rotating[batch_start : batch_start + self._BATCH_SIZE])) % max(
            len(rotating), 1
        )

        cooldown_seconds = settings.poll_interval_seconds * 3
        now = time.monotonic()
        all_issues: list[dict[str, Any]] = await self._fetch_label_issues(cutoff)
        if not hasattr(self, "_last_priority_poll"):
            self._last_priority_poll: dict[str, float] = {}
        for r in batch_repos:
            is_high = bool(r.get("is_high_priority"))
            is_org = bool(r.get("is_org"))
            is_small = bool(r.get("is_small_target"))
            if not is_high:
                last = self._last_priority_poll.get(r["full_name"], 0)
                if now - last < cooldown_seconds:
                    continue
            self._last_priority_poll[r["full_name"]] = now
            if is_org:
                query = build_org_query(r["owner"], cutoff)
                repo_issues = await self._fetch_repo_issues(
                    r["full_name"],
                    cutoff,
                    max_pages=2,
                    is_priority=True,
                    query=query,
                    target_key=r["full_name"],
                )
            else:
                if (await self._fetch_repo_info(r["full_name"])).get("archived"):
                    logger.info("Skipping %s — repo is archived (read-only)", r["full_name"])
                    continue
                repo_issues = await self._fetch_repo_issues(
                    r["full_name"],
                    cutoff,
                    max_pages=2 if is_small else 1,
                    is_priority=is_high,
                    is_small_target=is_small,
                    target_key=r["full_name"],
                )
            all_issues.extend(repo_issues)
        unique: dict[int, dict[str, Any]] = {}
        for issue in all_issues:
            unique.setdefault(issue["github_id"], issue)
        if unique:
            logger.info("Found %d priority issue(s)", len(unique))
        return list(unique.values())

    async def _search_pages(
        self, query: str, max_pages: int | None = None, *, sort: str = "interactions"
    ) -> tuple[list[dict[str, Any]], int, bool]:
        pages = max_pages or settings.search_max_pages
        all_items: list[dict[str, Any]] = []
        total_count = 0
        any_success = False

        for page in range(1, pages + 1):
            items, page_total, page_ok = await self._fetch_page(query, page, sort=sort)
            if page_ok:
                any_success = True
            if page == 1:
                total_count = page_total
            if not items:
                break
            all_items.extend(items)
            if len(items) < settings.search_per_page:
                break

        return all_items, total_count, any_success

    async def _fetch_page(
        self, query: str, page: int, *, sort: str = "interactions"
    ) -> tuple[list[dict[str, Any]], int, bool]:
        await self._rate_limiter.wait_if_needed()

        params = {
            "q": query,
            "sort": sort,
            "order": "desc",
            "per_page": settings.search_per_page,
            "page": page,
        }

        for attempt in range(4):
            try:
                response = await self._client.get("/search/issues", params=params)
                self._rate_limiter.update_from_headers(response.headers)

                if response.status_code in (403, 429):
                    await self._rate_limiter.backoff(attempt, response.headers)
                    continue

                response.raise_for_status()
                data = response.json()
                self._rate_limiter.mark_search_complete()

                if data.get("incomplete_results"):
                    logger.warning("GitHub search returned incomplete results (page %d)", page)

                return data.get("items", []), data.get("total_count", 0), True

            except httpx.HTTPStatusError:
                logger.exception("GitHub API HTTP error on page %d", page)
                return [], 0, False
            except httpx.RequestError:
                logger.exception("GitHub API request failed on page %d", page)
                return [], 0, False

        logger.error("GitHub search page %d failed after retries", page)
        return [], 0, False

    async def _fetch_repo_info(self, repo_full_name: str) -> dict[str, Any]:
        if repo_full_name in self._repo_cache:
            return self._repo_cache[repo_full_name]

        try:
            # Core API (5000/hr), not the 30/min search API — no search spacing needed.
            response = await self._client.get(f"/repos/{repo_full_name}")
            self._rate_limiter.update_from_headers(response.headers)
            if response.status_code == 200:
                data = response.json()
                info = {
                    "language": (data.get("language") or "").lower() or None,
                    "stars": data.get("stargazers_count", 0),
                    "archived": bool(data.get("archived")),
                }
            else:
                info = {"language": None, "stars": 0, "archived": False}
        except httpx.HTTPError, KeyError:
            logger.warning("Failed to fetch repo info for %s", repo_full_name)
            info = {"language": None, "stars": 0}

        self._repo_cache[repo_full_name] = info
        return info

    async def _normalize_issue(self, item: dict[str, Any], is_priority: bool = False) -> dict[str, Any]:
        repo_url = item["repository_url"]
        repo_full_name = repo_url.rsplit("/", 2)[-2] + "/" + repo_url.rsplit("/", 1)[-1]

        repo = item.get("repository") or {}

        labels = [label["name"] for label in item.get("labels", [])]
        language = repo.get("language")

        if not language:
            language = _KNOWN_REPOS.get(repo_full_name)
        if not language:
            language = self._detect_language_from_text(labels, item.get("title", ""))

        stars = repo.get("stargazers_count", 0)
        if not stars:
            repo_info = await self._fetch_repo_info(repo_full_name)
            if not language:
                language = repo_info.get("language")
            stars = repo_info.get("stars", 0)

        return {
            "github_id": item["id"],
            "title": item["title"],
            "body": item.get("body") or "",
            "html_url": item["html_url"],
            "repo_full_name": repo_full_name,
            "repo_clone_url": f"https://github.com/{repo_full_name}.git",
            "labels": labels,
            "language": language,
            "repo_stars": stars,
            "state": item.get("state", "open"),
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
            "comments": item.get("comments", 0),
            "assignees": item.get("assignees") or [],
            "assignee": item.get("assignee"),
            **detect_bounty(item),
        }

    def _detect_language_from_text(self, labels: list[str], title: str) -> str | None:
        combined = " ".join(labels + [title]).lower()
        if "typescript" in combined or "ts" in combined.replace("typescript-stubs", "").split():
            return "typescript"
        if "javascript" in combined or "js" in combined.split():
            return "javascript"
        if "python" in combined or "py" in combined.split():
            return "python"
        return None

    def issue_from_webhook(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        issue = payload.get("issue")
        if not issue:
            return None

        if not passes_claim_verification(issue):
            logger.debug(
                "Webhook issue %s rejected by claim verification",
                issue.get("id"),
            )
            return None

        repo = payload.get("repository", {})
        repo_full_name = repo.get("full_name")
        if not repo_full_name:
            return None

        if repo.get("archived"):
            logger.info("Webhook issue skipped for archived repo %s", repo_full_name)
            return None

        labels = [label["name"] for label in issue.get("labels", [])]
        data = {
            "github_id": issue["id"],
            "title": issue["title"],
            "body": issue.get("body") or "",
            "html_url": issue["html_url"],
            "repo_full_name": repo_full_name,
            "repo_clone_url": repo.get("clone_url") or f"https://github.com/{repo_full_name}.git",
            "labels": labels,
            "language": (repo.get("language") or "").lower() or None,
            "repo_stars": repo.get("stargazers_count", 0),
            "state": issue.get("state", "open"),
            "created_at": issue.get("created_at"),
            "updated_at": issue.get("updated_at"),
            "comments": issue.get("comments", 0),
            "assignees": issue.get("assignees") or [],
            "assignee": issue.get("assignee"),
            "is_priority": is_priority_repo(repo_full_name),
        }
        target_key = filter_key_for_repo(repo_full_name, get_priority_repos())
        if not passes_target_filter(data, target_key):
            logger.debug("Webhook issue %s filtered out by target %s", data["github_id"], target_key)
            return None
        return data
