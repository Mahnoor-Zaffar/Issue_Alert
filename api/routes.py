import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from claimability.service import get_engine
from config.settings import settings
from daemon.pr_discovery import pull_from_webhook_is_new
from daemon.reviewer import post_review_comment
from db.rate_limit_store import read_rate_limit
from db.store import (
    add_general_repo,
    add_priority_repo,
    clear_all_data,
    dismiss_repo_issues,
    enqueue_triage,
    enqueue_webhook,
    generate_pr_description,
    get_general_repos,
    get_issue,
    get_issues_updated_since,
    get_personal_stats,
    get_pr_stats,
    get_preferences,
    get_priority_repos,
    get_pull,
    get_resume_summary,
    get_stats,
    get_stats_history,
    get_top_picks,
    get_triage_candidates,
    has_posted_review,
    list_issues,
    list_open_prs,
    mark_issue_viewed,
    mark_review_posted,
    mark_review_queued,
    remove_general_repo,
    remove_priority_repo,
    request_poll,
    save_pr_info,
    save_preferences,
    set_issue_difficulty,
    set_issue_flag,
    update_issue_status,
)

logger = logging.getLogger(__name__)
router = APIRouter()

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class PreferencesBody(BaseModel):
    languages: list[str] | None = None
    labels: list[str] | None = None
    min_stars: int | None = None
    show_dismissed: bool | None = None


class FlagBody(BaseModel):
    value: bool = True


class RepoBody(BaseModel):
    full_name: str


class TriageQueueBody(BaseModel):
    limit: int = 10


class VerifyBody(BaseModel):
    force: bool = False


_LOCAL_HOSTS = {"127.0.0.1", "::1", "testclient"}


def _require_localhost(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in _LOCAL_HOSTS:
        raise HTTPException(status_code=403, detail="Localhost only")


@router.get("/")
async def serve_index():
    react_index = STATIC_DIR / "react-dist" / "index.html"
    if react_index.exists():
        return FileResponse(react_index)
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/favicon.ico")
async def serve_favicon():
    favicon = STATIC_DIR / "favicon.ico"
    if favicon.exists():
        return FileResponse(favicon, media_type="image/x-icon")
    return Response(status_code=204)


@router.get("/api/issues")
async def api_list_issues(
    limit: int = 50,
    offset: int = 0,
    language: str | None = None,
    status: str | None = None,
    label: str | None = None,
    show_dismissed: bool = False,
    bookmarked_only: bool = False,
    claimed_only: bool = False,
    is_priority: bool | None = None,
    difficulty: str | None = None,
    bounty_only: bool = False,
    hide_old_unclaimed: bool = False,
):
    return {
        "issues": list_issues(
            limit=limit,
            offset=offset,
            language=language,
            status=status,
            label=label,
            show_dismissed=show_dismissed,
            bookmarked_only=bookmarked_only,
            claimed_only=claimed_only,
            is_priority=is_priority,
            difficulty=difficulty,
            bounty_only=bounty_only,
            hide_old_unclaimed=hide_old_unclaimed,
        )
    }


@router.get("/api/priority-issues")
async def api_list_priority_issues(
    limit: int = 50,
    offset: int = 0,
    language: str | None = None,
    status: str | None = None,
    label: str | None = None,
    show_dismissed: bool = False,
    bookmarked_only: bool = False,
    claimed_only: bool = False,
    difficulty: str | None = None,
    bounty_only: bool = False,
    hide_old_unclaimed: bool = False,
):
    return {
        "issues": list_issues(
            limit=limit,
            offset=offset,
            language=language,
            status=status,
            label=label,
            show_dismissed=show_dismissed,
            bookmarked_only=bookmarked_only,
            claimed_only=claimed_only,
            is_priority=True,
            difficulty=difficulty,
            bounty_only=bounty_only,
            hide_old_unclaimed=hide_old_unclaimed,
        )
    }


@router.get("/api/general-issues")
async def api_list_general_issues(
    limit: int = 50,
    offset: int = 0,
    language: str | None = None,
    status: str | None = None,
    label: str | None = None,
    show_dismissed: bool = False,
    bookmarked_only: bool = False,
    claimed_only: bool = False,
    difficulty: str | None = None,
    bounty_only: bool = False,
    hide_old_unclaimed: bool = False,
):
    return {
        "issues": list_issues(
            limit=limit,
            offset=offset,
            language=language,
            status=status,
            label=label,
            show_dismissed=show_dismissed,
            bookmarked_only=bookmarked_only,
            claimed_only=claimed_only,
            is_priority=False,
            difficulty=difficulty,
            bounty_only=bounty_only,
            hide_old_unclaimed=hide_old_unclaimed,
        )
    }


@router.get("/api/issues/top-picks")
async def api_top_picks(limit: int = 3):
    return {"top_picks": get_top_picks(limit)}


@router.post("/api/issues/{issue_id}/verify")
async def api_verify_issue(issue_id: int, request: Request, body: VerifyBody | None = None):
    _require_localhost(request)
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    force = bool(body.force) if body else False
    try:
        return await get_engine().verify(issue["github_id"], force=force, issue=issue, source="api")
    except Exception as exc:
        logger.exception("Claimability verifier unavailable for issue %s", issue_id)
        raise HTTPException(status_code=503, detail=f"Verifier unavailable: {type(exc).__name__}") from exc


@router.post("/api/issues/{issue_id}/claim-comment")
async def api_claim_comment(issue_id: int, request: Request):
    _require_localhost(request)
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    try:
        comment = await get_engine().claim_comment(issue["github_id"])
    except Exception as exc:
        logger.exception("Claimability claim comment unavailable for issue %s", issue_id)
        raise HTTPException(status_code=503, detail=f"Claim comment unavailable: {type(exc).__name__}") from exc
    return {"claim_comment": comment}


@router.get("/api/issues/{issue_id}")
async def api_get_issue(issue_id: int, request: Request):
    _require_localhost(request)
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    eligibility = await get_engine().panel(issue["github_id"], force=False)
    eligibility["stale_warning"] = (
        "This result is older than 15 minutes. Verify before acting." if eligibility.get("stale") else None
    )
    return {**issue, "eligibility": eligibility}


@router.post("/api/issues/{issue_id}/bookmark")
async def api_bookmark_issue(issue_id: int, body: FlagBody):
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    set_issue_flag(issue_id, "bookmarked", body.value)
    if body.value and issue.get("status") != "complete":
        enqueue_triage(issue_id, report_requested=True)
        request_poll()
    return get_issue(issue_id)


@router.post("/api/issues/{issue_id}/view")
async def api_mark_issue_viewed(issue_id: int):
    if not mark_issue_viewed(issue_id):
        raise HTTPException(status_code=404, detail="Issue not found")
    return {"id": issue_id, "removed": True}


@router.post("/api/issues/{issue_id}/dismiss")
async def api_dismiss_issue(issue_id: int, body: FlagBody):
    if not get_issue(issue_id):
        raise HTTPException(status_code=404, detail="Issue not found")
    if body.value:
        mark_issue_viewed(issue_id)
        return {"id": issue_id, "removed": True}
    set_issue_flag(issue_id, "dismissed", False)
    return get_issue(issue_id)


@router.post("/api/issues/{issue_id}/claim")
async def api_claim_issue(issue_id: int, body: FlagBody):
    if not get_issue(issue_id):
        raise HTTPException(status_code=404, detail="Issue not found")
    set_issue_flag(issue_id, "claimed", body.value)
    return get_issue(issue_id)


@router.get("/api/health")
async def api_health(request: Request):
    _require_localhost(request)
    stats = get_stats()
    return {
        "status": "ok",
        "pr_stats": get_pr_stats(),
        **stats,
        **get_engine().health(),
    }


@router.get("/api/rate-limit")
async def api_rate_limit():
    return read_rate_limit()


@router.get("/api/daemon-log")
async def api_daemon_log(lines: int = 50):
    log_file = Path(__file__).resolve().parent.parent / "data" / "daemon.log"
    if not log_file.exists():
        return {"lines": []}
    try:
        text = log_file.read_text(encoding="utf-8", errors="replace")
        all_lines = text.splitlines()
        return {"lines": all_lines[-lines:]}
    except OSError:
        return {"lines": []}


@router.get("/api/stats/personal")
async def api_personal_stats():
    return get_personal_stats()


@router.post("/api/issues/dismiss-repo")
async def api_dismiss_repo(body: dict):
    repo = body.get("repo_full_name")
    if not repo:
        raise HTTPException(status_code=400, detail="repo_full_name required")
    count = dismiss_repo_issues(repo)
    return {"dismissed": count, "message": f"Dismissed {count} issue(s) from {repo}"}


@router.get("/api/stats/history")
async def api_stats_history(days: int = 14):
    return {"history": get_stats_history(days)}


class OpenPRBody(BaseModel):
    issue_id: int


@router.post("/api/issues/{issue_id}/open-pr")
async def api_open_pr(issue_id: int):
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    if not issue.get("triage"):
        raise HTTPException(status_code=400, detail="Issue not triaged yet")

    desc = generate_pr_description(issue_id)
    pr_body = desc["pr_body"] if desc else None

    try:
        url = await asyncio.to_thread(_do_open_pr, issue, pr_body)
        return {"pr_url": url}
    except ValueError as e:
        if str(e) == "no_code_blocks" and desc:
            return {"fallback": True, "pr_body": desc["pr_body"], "compare_url": desc["compare_url"]}
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception("Failed to open PR for issue #%d", issue_id)
        raise HTTPException(status_code=500, detail=str(e))


class DifficultyBody(BaseModel):
    difficulty: str | None = None


@router.post("/api/issues/{issue_id}/difficulty")
async def api_set_difficulty(issue_id: int, body: DifficultyBody):
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    if not set_issue_difficulty(issue_id, body.difficulty):
        raise HTTPException(status_code=400, detail="Invalid difficulty (use: easy, medium, hard)")
    return get_issue(issue_id)


@router.post("/api/issues/batch-triage")
async def api_batch_triage(body: dict):
    ids = body.get("ids", [])
    if not ids:
        raise HTTPException(status_code=400, detail="No issue IDs provided")
    queued = 0
    for issue_id in ids:
        issue = get_issue(issue_id)
        if not issue or issue.get("status") == "complete" or issue.get("status") in ("extracting", "triaging"):
            continue
        update_issue_status(issue_id, "pending")
        enqueue_triage(issue_id, report_requested=True)
        queued += 1
    if queued:
        request_poll()
    return {"status": "queued", "queued": queued, "message": f"{queued} issue(s) queued for triage"}


@router.post("/api/issues/queue-pending-triage")
async def api_queue_pending_triage(body: TriageQueueBody | None = None):
    """Queue the highest-scoring pending issues for triage (capped per call)."""
    limit = max(1, min(body.limit if body else 10, 50))
    ids = get_triage_candidates(limit)
    for issue_id in ids:
        enqueue_triage(issue_id, report_requested=True)
    if ids:
        request_poll()
    return {"status": "queued", "queued": len(ids), "ids": ids}


@router.post("/api/issues/{issue_id}/triage")
async def api_triage_issue(issue_id: int):
    issue = get_issue(issue_id)
    if not issue:
        raise HTTPException(status_code=404, detail="Issue not found")
    if issue.get("status") in ("extracting", "triaging"):
        raise HTTPException(status_code=400, detail="Triage already in progress")
    update_issue_status(issue_id, "pending")
    enqueue_triage(issue_id, report_requested=True)
    request_poll()
    return {"status": "queued", "message": "Triage queued — check back in a moment"}


@router.get("/api/pr-details")
async def api_pr_details(pr_url: str):
    # Parse owner/repo/number from URL like https://github.com/owner/repo/pull/123
    m = re.search(r"github\.com/([^/]+/[^/]+)/pull/(\d+)", pr_url)
    if not m:
        raise HTTPException(status_code=400, detail="Invalid PR URL")
    repo, pr_number = m.group(1), m.group(2)
    headers = {
        "Authorization": f"Bearer {settings.github_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(headers=headers, timeout=15.0) as client:
        pr_resp = await client.get(f"https://api.github.com/repos/{repo}/pulls/{pr_number}")
        if pr_resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Failed to fetch PR from GitHub")
        pr_data = pr_resp.json()

        files_resp = await client.get(
            f"https://api.github.com/repos/{repo}/pulls/{pr_number}/files",
            params={"per_page": 20},
        )
        files = files_resp.json() if files_resp.status_code == 200 else []

        checks_resp = await client.get(
            f"https://api.github.com/repos/{repo}/commits/{pr_data['head']['sha']}/check-runs",
        )
        checks = checks_resp.json().get("check_runs", []) if checks_resp.status_code == 200 else []

    return {
        "title": pr_data.get("title", ""),
        "body": pr_data.get("body", ""),
        "state": pr_data.get("state", ""),
        "draft": pr_data.get("draft", False),
        "merged": pr_data.get("merged", False),
        "created_at": pr_data.get("created_at", ""),
        "html_url": pr_data.get("html_url", ""),
        "files": [
            {
                "filename": f["filename"],
                "status": f.get("status", ""),
                "additions": f.get("additions", 0),
                "deletions": f.get("deletions", 0),
                "changes": f.get("changes", 0),
            }
            for f in files
        ],
        "checks": [
            {
                "name": c.get("name", ""),
                "status": c.get("status", ""),
                "conclusion": c.get("conclusion"),
                "html_url": c.get("html_url", ""),
            }
            for c in checks
        ],
    }


@router.get("/api/prs")
async def api_list_prs(limit: int = 100, repo: str | None = None):
    prs = list_open_prs(limit=limit)
    if repo:
        prs = [p for p in prs if p.get("repo_full_name", "").lower() == repo.lower()]
    return {"prs": prs}


@router.get("/api/prs/{pull_id}")
async def api_get_pr(pull_id: int):
    pull = get_pull(pull_id)
    if not pull:
        raise HTTPException(status_code=404, detail="PR not found")
    return pull


@router.post("/api/prs/{pull_id}/reviews")
async def api_review_pr(pull_id: int):
    """Queue (or regenerate) an LLM review for a PR."""
    pull = get_pull(pull_id)
    if not pull:
        raise HTTPException(status_code=404, detail="PR not found")
    mark_review_queued(pull_id)
    request_poll()
    return {"status": "queued", "message": "Review queued — check back in a moment"}


@router.post("/api/prs/{pull_id}/reviews/{review_id}/post")
async def api_post_pr_review(pull_id: int, review_id: int):
    """Review-then-post: push a generated review to GitHub as a COMMENT review."""
    pull = get_pull(pull_id)
    if not pull:
        raise HTTPException(status_code=404, detail="PR not found")
    if pull.get("review_id") != review_id:
        raise HTTPException(status_code=404, detail="Review not found for this PR")
    if has_posted_review(pull_id):
        raise HTTPException(status_code=400, detail="Review already posted to GitHub")
    review_markdown = pull.get("review_markdown")
    if not review_markdown:
        raise HTTPException(status_code=400, detail="No review generated yet — queue a review first")

    try:
        github_review_id = await post_review_comment(
            pull["repo_full_name"],
            pull["number"],
            review_markdown,
        )
    except httpx.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.exception("Failed to post PR review to GitHub")
        raise HTTPException(
            status_code=502,
            detail=(
                f"GitHub rejected the review and the comment fallback: {exc} "
                f"(HTTP {status}). Check that {pull['repo_full_name']} is public "
                "and has issues enabled."
            ),
        ) from exc

    mark_review_posted(pull_id, github_review_id)
    return {"status": "posted", "github_review_id": github_review_id}


@router.get("/api/prs/{pull_id}/review-log")
async def api_pr_review_error(pull_id: int):
    pull = get_pull(pull_id)
    if not pull:
        raise HTTPException(status_code=404, detail="PR not found")
    return {"error": pull.get("review_error")}


def _do_open_pr(issue: dict[str, Any], pr_body: str | None = None) -> str:
    action_plan = issue["triage"]["action_plan"]
    repo = issue["repo_full_name"]
    title = issue["title"]
    html_url = issue["html_url"]
    token = settings.github_token

    # Parse file paths from the 📁 Files section
    files_section = re.search(r"📁 Files[\s\S]*?(?=📝 Step|💡 One|$)", action_plan)
    file_path = None
    if files_section:
        file_match = re.search(r"`([^`]+\.[a-zA-Z0-9]+)`", files_section.group(0))
        if file_match:
            file_path = file_match.group(1)

    # Fallback: look for "Open `path`" in step-by-step section
    if not file_path:
        open_match = re.search(r"Open\s+`([^`]+)`", action_plan)
        if open_match:
            file_path = open_match.group(1)

    # Last resort: first backtick with a file extension in the whole plan
    if not file_path:
        ext_match = re.search(r"`([^`]+\.[a-zA-Z0-9]+)`", action_plan)
        if ext_match:
            file_path = ext_match.group(1)

    if not file_path:
        raise ValueError("no_code_blocks")

    # Parse paired ❌ (before) and ✅ (after) code blocks
    # Each pair: a code block with ❌ followed by a code block with ✅
    blocks = re.findall(r"```\w*\n(.*?)\n\s*```", action_plan, re.DOTALL)
    before_blocks = []
    after_blocks = []
    i = 0
    while i < len(blocks):
        if "❌" in blocks[i] and i + 1 < len(blocks) and "✅" in blocks[i + 1]:
            before_blocks.append(blocks[i])
            after_blocks.append(blocks[i + 1])
            i += 2
        elif "✅" in blocks[i]:
            after_blocks.append(blocks[i])
            i += 1
        else:
            i += 1

    if not after_blocks:
        raise ValueError("no_code_blocks")

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    client = httpx.Client(headers=headers, timeout=30.0)

    owner, repo_name = repo.split("/")

    # Fork the repo (retry if still processing)
    fork_full = None
    for attempt in range(6):
        fork_resp = client.post(f"https://api.github.com/repos/{repo}/forks")
        if fork_resp.status_code in (200, 202):
            fork_data = fork_resp.json()
            fork_full = fork_data["full_name"]
            break
        time.sleep(5)
    if not fork_full:
        raise ValueError("Failed to fork repo after 6 attempts")
    fork_owner = fork_full.split("/")[0]

    # Get default branch SHA from the fork
    default_branch = fork_data.get("default_branch", "main")
    resp = client.get(f"https://api.github.com/repos/{fork_full}/git/ref/heads/{default_branch}")
    if resp.status_code != 200:
        resp = client.get(f"https://api.github.com/repos/{fork_full}/git/refs/heads/main")
    if resp.status_code != 200:
        raise ValueError("Could not get default branch SHA from fork")
    base_sha = resp.json()["object"]["sha"]

    branch = f"fix-issue-{issue['id']}-{int(datetime.now(timezone.utc).timestamp())}"
    client.post(
        f"https://api.github.com/repos/{fork_full}/git/refs",
        json={
            "ref": f"refs/heads/{branch}",
            "sha": base_sha,
        },
    )

    # Try to get file from the fork's new branch
    content_resp = client.get(
        f"https://api.github.com/repos/{fork_full}/contents/{file_path}",
        params={"ref": branch},
    )
    if content_resp.status_code != 200:
        # Fallback: search the original repo's git tree for a matching filename
        basename = file_path.rsplit("/", 1)[-1]
        tree_resp = client.get(
            f"https://api.github.com/repos/{repo}/git/trees/{default_branch}?recursive=1",
        )
        if tree_resp.status_code == 200:
            tree = tree_resp.json().get("tree", [])
            match = next(
                (e["path"] for e in tree if e["type"] == "blob" and e["path"].endswith(basename)),
                None,
            )
            if match:
                file_path = match
                content_resp = client.get(
                    f"https://api.github.com/repos/{fork_full}/contents/{file_path}",
                    params={"ref": branch},
                )

    if content_resp.status_code != 200:
        raise ValueError(
            f"File `{file_path}` not found in {fork_full} on branch `{branch}`. "
            f"The triage report may reference a file that doesn't exist or has a wrong path. "
            f"Open the issue on GitHub to find the correct file, then manually apply the fix."
        )
    content_data = content_resp.json()
    current_content = base64.b64decode(content_data["content"]).decode("utf-8", errors="replace")
    sha = content_data["sha"]

    # Apply search-and-replace for each ❌→✅ pair
    new_content = current_content
    applied_any = False
    for old_block, new_block in zip(before_blocks, after_blocks):
        # Strip the trailing ❌ wrong / ✅ correct labels
        old_code = re.sub(r"\s*❌.*", "", old_block).strip()
        new_code = re.sub(r"\s*✅.*", "", new_block).strip()
        if old_code and old_code in new_content:
            new_content = new_content.replace(old_code, new_code, 1)
            applied_any = True
            logger.info("Replaced ❌ code in %s", file_path)

    if not applied_any:
        # Fallback: append all ✅ code blocks
        additions = [re.sub(r"\s*✅.*", "", b).strip() for b in after_blocks]
        new_content = current_content + "\n\n" + "\n\n".join(additions)
        logger.info("No ❌ match found — appending ✅ code to %s", file_path)

    client.put(
        f"https://api.github.com/repos/{fork_full}/contents/{file_path}",
        json={
            "message": f"fix: {title[:60]}",
            "content": base64.b64encode(new_content.encode()).decode(),
            "sha": sha,
            "branch": branch,
        },
    )

    pr_resp = client.post(
        f"https://api.github.com/repos/{repo}/pulls",
        json={
            "title": f"[Auto-fix] {title[:80]}",
            "body": pr_body
            or (
                f"🤖 Auto-generated fix from triage report\n\n"
                f"Issue: {html_url}\n\n"
                f"This PR was automatically generated by the Issue Triage system."
            ),
            "head": f"{fork_owner}:{branch}",
            "base": fork_data.get("default_branch", "main"),
            "draft": True,
        },
    )
    if pr_resp.status_code not in (201, 200):
        raise ValueError(f"Failed to create PR: HTTP {pr_resp.status_code}")

    pr_data = pr_resp.json()
    pr_url = pr_data.get("html_url", "")
    head_sha = pr_data.get("head", {}).get("sha", "")
    save_pr_info(issue["id"], pr_url, head_sha)
    logger.info("Opened draft PR: %s", pr_url)
    return pr_url


@router.get("/api/preferences")
async def api_get_preferences():
    return get_preferences()


@router.put("/api/preferences")
async def api_save_preferences(body: PreferencesBody):
    current = get_preferences()
    updated = {
        "languages": body.languages if body.languages is not None else current["languages"],
        "labels": body.labels if body.labels is not None else current["labels"],
        "min_stars": body.min_stars if body.min_stars is not None else current["min_stars"],
        "show_dismissed": (body.show_dismissed if body.show_dismissed is not None else current["show_dismissed"]),
    }
    return save_preferences(updated)


@router.post("/api/trigger-poll")
async def api_trigger_poll(request: Request):
    _require_localhost(request)
    request_poll()
    return {
        "request_id": secrets.token_hex(8),
        "queued": True,
        "reason": "Poll requested by API client; daemon checks within about one second",
    }


@router.post("/api/admin/clear-data")
async def api_clear_data():
    clear_all_data()
    return {"status": "cleared"}


@router.get("/api/priority-repos")
async def api_get_priority_repos():
    return {"repos": get_priority_repos()}


@router.post("/api/priority-repos")
async def api_add_priority_repo(body: RepoBody):
    result = add_priority_repo(body.full_name, is_user_added=True)
    if result is None:
        raise HTTPException(status_code=400, detail="Invalid or duplicate target (format: owner/repo or org login)")
    request_poll()
    return result


@router.delete("/api/priority-repos/{repo_id}")
async def api_remove_priority_repo(repo_id: int):
    if not remove_priority_repo(repo_id):
        raise HTTPException(status_code=404, detail="Repo not found")
    return {"removed": True}


@router.get("/api/general-repos")
async def api_get_general_repos():
    return {"repos": get_general_repos()}


@router.post("/api/general-repos")
async def api_add_general_repo(body: RepoBody):
    result = add_general_repo(body.full_name, is_user_added=True)
    if result is None:
        raise HTTPException(status_code=400, detail="Invalid or duplicate repo (format: owner/repo)")
    request_poll()
    return result


@router.delete("/api/general-repos/{repo_id}")
async def api_remove_general_repo(repo_id: int):
    if not remove_general_repo(repo_id):
        raise HTTPException(status_code=404, detail="Repo not found")
    return {"removed": True}


@router.post("/api/webhooks/github")
async def api_github_webhook(request: Request):
    body = await request.body()
    if settings.github_webhook_secret:
        signature = request.headers.get("X-Hub-Signature-256", "")
        expected = (
            "sha256="
            + hmac.new(
                settings.github_webhook_secret.encode(),
                body,
                hashlib.sha256,
            ).hexdigest()
        )
        if not hmac.compare_digest(signature, expected):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")

    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON") from exc

    action = payload.get("action", "")
    if payload.get("issue") and action in ("opened", "labeled", "reopened"):
        webhook_id = enqueue_webhook(payload)
        request_poll()
        return {"status": "queued", "webhook_id": webhook_id}

    if payload.get("pull_request") and action in ("opened", "reopened", "ready_for_review", "synchronize"):
        if pull_from_webhook_is_new(payload):
            webhook_id = enqueue_webhook(payload)
            request_poll()
            return {"status": "queued", "webhook_id": webhook_id, "kind": "pr"}

    return {"status": "ignored", "action": action}


@router.get("/api/stats/resume")
async def api_resume(days: int = 7):
    return get_resume_summary(days)


@router.get("/api/events")
async def api_events(request: Request):
    async def event_generator():
        since = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        yield {
            "event": "connected",
            "data": json.dumps({"message": "SSE connected"}),
        }

        while True:
            if await request.is_disconnected():
                break

            try:
                updates = get_issues_updated_since(since)
                for issue in updates:
                    since = issue["updated_at"]
                    yield {
                        "event": "issue_update",
                        "data": json.dumps(issue, default=str),
                    }

                stats = get_stats()
                yield {
                    "event": "stats_update",
                    "data": json.dumps(stats, default=str),
                }
            except Exception:
                logger.exception("SSE poll error")

            await asyncio.sleep(2)

    return EventSourceResponse(event_generator())
