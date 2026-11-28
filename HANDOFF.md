# Handoff Prompt — GitHub Issue & PR Triage System

You are taking over an existing, mostly complete local-first GitHub issue/PR triage app. This file is the context you need before making changes. Read `README.md` too — it already documents the architecture, API surface, and project structure in detail.

## 1. Ground rules

- Repo: `/Users/mac/Documents/Software_Folder/Github_Issuue_alert`
- Remote: `https://github.com/Mahnoor-Zaffar/Issue_Alert.git`
- Branch: `main`, currently clean and pushed.
- HEAD: `0b8a002` — *Add bulk triage, harden webhooks and service scripts*
- Recent commits:
  - `0b8a002` bulk triage, webhook/script hardening
  - `e0630fb` notification cap/digest, UI-added target persistence, org purge fix, filter tuning
  - `28c977e` scientific-ML targets, per-target filters, org webhook skip, token validation
  - `c48fd19` README rewrite (PR review pipeline, guardrails, API)
- Python env: `.venv/bin/python`, `.venv/bin/uvicorn`, `.venv/bin/pytest`.
- `.env` is gitignored and contains real `GITHUB_TOKEN` / `LLM_API_KEY`. Never print or commit it.
- Do **not** reset `viewed_at` unless the user explicitly asks. `start.sh` now makes that opt-in via `./start.sh --reset-viewed`.

## 2. What the product does

A FastAPI + React dashboard backed by a SQLite (WAL) datastore and a background daemon:

1. Daemon polls GitHub Search/REST for tracked repos and orgs.
2. Issues are deduplicated, claim-checked (assigned/commented/linked PR filtered), and passed through per-target keyword filters.
3. Repository context is extracted, then an LLM (OpenRouter by default) produces a triage report: architecture context, issue breakdown, action plan, difficulty, claim comment.
4. Results and PR reviews are persisted to `data/triage.db`.
5. UI shows feeds over REST + SSE; desktop notifications alert on new priority issues.
6. A separate PR-discovery/review pipeline auto-reviews a capped number of fresh PRs daily.

## 3. Key files

| File | Role |
|---|---|
| `README.md` | Full architecture, API reference, operations, troubleshooting. Read first. |
| `config/settings.py` | All settings, including new `max_notifications_per_cycle`, `auto_triage_per_cycle`, `webhook_base_url`. |
| `daemon/main.py` | Daemon entrypoint: curated target list, poll cycle, webhooks, triage queue, PR review workers, notification dispatch, token validation. |
| `daemon/poller.py` | GitHub search/REST fetching, org queries, claim verification, webhook issue normalization, filter application. |
| `daemon/target_filters.py` | Per-target include/exclude rules. Central place to tune targeting. |
| `daemon/notifier.py` | macOS `osascript` notifications (individual + digest), AppleScript escaping. |
| `daemon/triage.py` | LLM triage engine, prompts, response parsing. |
| `daemon/pr_discovery.py`, `daemon/reviewer.py` | PR discovery and review generation/posting. |
| `db/store.py` | All SQLite access, migrations, triage queue, target add/replace, purge logic. |
| `db/schema.sql` | Schema including `is_user_added` on `priority_repos` and `general_repos`. |
| `api/routes.py` | REST + webhook endpoints; includes new `queue-pending-triage` endpoint. |
| `api/main.py` | FastAPI app wiring. |
| `static/`, `static/react-dist/` | React 19 / Tailwind dashboard. |
| `start.sh`, `stop.sh`, `status.sh` | Service orchestration. |
| `tests/` | 15 pytest tests (filters, persistence, notification cap, webhook config, triage candidates). |

## 4. Targets currently tracked

The daemon's curated set in `daemon/main.py::run()` contains **18 priority targets**, all `is_high_priority=1`. Bare names are **org-level targets** (`is_org=1`, searched via `org:<login>` and covering every repo in the org). `git/git` and the `owner/repo` entries are normal repos.

| Target | Type | Intent / notes |
|---|---|---|
| `vllm-project/vllm` | repo | Existing core ML target |
| `BerriAI/litellm` | repo | Existing core ML target |
| `OpenHands/OpenHands` | repo | Existing core ML target |
| `run-llama/llama_index` | repo | Existing core ML target |
| `stanfordnlp/dspy` | repo | Existing core ML target |
| `huggingface/transformers` | repo | Existing core ML target |
| `huggingface/datasets` | repo | Existing core ML target |
| `pgmpy` | org | Existing probabilistic-graph ML target |
| `napari` | org | Existing scientific imaging target |
| `pyOpenSci` | org | Existing open-source-science target |
| `blender` | org | Blender / Python / addon / rendering work |
| `deepchem` | org | Scientific ML/chemistry; **exclude bioinformatics** |
| `git/git` | repo | Git itself (bare `git` maps to `git/git`) |
| `ML4SCI` | org | ML for science; no keyword gate because the org itself is the filter |
| `numfocus` | org | Numerical/scientific Python (numpy, scipy, etc.) |
| `OpenMS` | org | Only ML/algorithmic work; **exclude bioinformatics/proteomics** |
| `OWASP` | org | Security tooling, scanners, auth, dependencies |
| `sugarlabs` | org | Education / Sugar activities / Python / GTK |

The **general feed is empty** (`general_repos = []`). All surfaced issues are priority.

User-added targets from the UI/API are stored with `is_user_added=1` and survive daemon restarts. There are currently **0** such rows.

## 5. Per-target filters

Defined in `daemon/target_filters.py`. Applied to both polled issues and webhook issues. Unlisted targets pass through unchanged. Matching is case-insensitive against title, body, labels, repo name.

- `blender`: broad include list (blender, bpy, addon, python, render, shader, geometry, animation, viewport, node, script, plugin, mesh, material, camera, compositor, simulation).
- `deepchem`: exclude only `bioinformatics`, `genomics`, `sequence alignment`, `patient data`, `clinical trial`. Chemistry/ML issues pass.
- `ML4SCI`: `{}` — no include gate.
- `numfocus`: broad scientific/numerical Python includes; excludes `conference`, `diversity`, `fundraising`, `grant proposal`, `jobs board`, `website`.
- `OpenMS`: includes algorithmic/ML terms; excludes `bioinformatics`, `proteomics`, `metabolomics`, `pathway analysis`.
- `OWASP`: includes security/scanner/auth/dependency/API/Python terms.
- `sugarlabs`: includes Sugar/activity/education/children/Python/GTK/game terms.

Coverage check already done: `blender`, `numfocus`, `pyOpenSci` have **0** fresh issues on GitHub; `deepchem` 2, `ML4SCI` 2, `OpenMS` 9, but no fresh `good first issue`/`help wanted` labels. `OWASP` and `sugarlabs` are the orgs actually producing feed items. This is a supply problem, not a filter bug. If broader sourcing is wanted, relax label requirements or widen the discovery window for org targets.

## 6. Work completed

### Targets and filtering (`28c977e`)
- Added the 18-target curated set above.
- Skipped org entries during webhook registration (`/repos/{org}/hooks` 404s gone).
- Added `daemon/target_filters.py` and wired it into poller + webhook path.
- Added startup GitHub token validation; invalid token stops the daemon with a clear log.

### Notification and persistence hardening (`e0630fb`)
- `MAX_NOTIFICATIONS_PER_CYCLE=5`; overflow is collapsed into one digest notification. One cap applies across webhooks + polling, not one per source.
- Fixed AppleScript string escaping in `daemon/notifier.py` (quotes/newlines in titles no longer break notifications).
- API-added priority/general repos are tagged `is_user_added=1` and preserved when the daemon replaces its curated set.
- Fixed `purge_untracked_repo_issues()` so org issues like `OpenMS/OpenMS-benchmarking` are not deleted against bare `OpenMS`.
- Loosened filters: `ML4SCI` ungated, broader `blender`/`numfocus`, fewer `deepchem` exclusions.

### Triage, webhooks, scripts (`0b8a002`)
- Added `POST /api/issues/queue-pending-triage` with body `{"limit": 10}` (default 10, max 50). It queues highest-scoring pending issues not already queued.
- Added optional `AUTO_TRIAGE_PER_CYCLE` setting (default `0` = off).
- Webhook registration now requires `WEBHOOK_BASE_URL` to be a public HTTPS URL; otherwise it logs once and skips. On 403/404 from GitHub hooks API it logs the required token scope and stops retrying.
- `start.sh` no longer resets `viewed_at`; opt-in `--reset-viewed`. It reads the port from settings, logs to `data/`, and polls health before reporting ready.
- `status.sh` uses PID files instead of `pgrep -f "daemon.main"` (old version could match its own shell).
- Local `.env` `API_PORT` corrected from `8000` to `8090`; `.env.example` documents new settings.

## 7. Current runtime state (as of 2026-11-28)

- API: PID `25540`, `uvicorn api.main:app --host 0.0.0.0 --port 8090`.
- Daemon: PID `25539`, `python -m daemon.main`.
- Health: `http://localhost:8090/api/health` → `status: ok`.
- DB: `data/triage.db`
  - 18 priority targets, 0 general targets, 0 user-added.
  - 64 issues total: **63 complete, 1 pending** (a new issue arrived after the bulk triage).
  - 63 triage reports, 0 triage failures.
  - PR stats: ~21k open PRs scanned, 349 reviews ready, 2 posted.
- Tests: **15 passed** (`./.venv/bin/python -m pytest -q`).
- Git: working tree clean, `HEAD == origin/main == 0b8a002`.

Useful commands:

```bash
./status.sh
curl -s http://localhost:8090/api/health
sqlite3 data/triage.db "SELECT status, COUNT(*) FROM issues GROUP BY status;"
.venv/bin/python -m pytest -q
```

## 8. Configuration notes

Settings in `config/settings.py` / `.env`:

| Setting | Current value | Meaning |
|---|---|---|
| `API_HOST` | `127.0.0.1` | Used only for webhook URL derivation (now superseded by `WEBHOOK_BASE_URL`) |
| `API_PORT` | `8090` | Actual API port; `start.sh` and `status.sh` read this |
| `POLL_INTERVAL_SECONDS` | `1800` | 30-minute poll cycle |
| `ISSUE_DISCOVERY_WINDOW_MINUTES` | `7200` | Freshness window for issues |
| `MAX_ISSUE_COMMENTS` | `3` | Issues with more comments are treated as claimed/discussed |
| `MIN_REPO_STARS` | `1000` | General-feed quality gate |
| `MAX_NOTIFICATIONS_PER_CYCLE` | `5` | Rest become one digest |
| `AUTO_TRIAGE_PER_CYCLE` | `0` | Auto-triage off by default |
| `WEBHOOK_BASE_URL` | empty | Webhook registration disabled until set to a public HTTPS URL |

`localhost` is the user's own machine. Uvicorn binds `0.0.0.0`, so the UI is reachable at `http://localhost:8090` locally and via the machine's LAN IP from other devices. GitHub webhooks require a public HTTPS URL or tunnel.

## 9. Known limitations / open items

1. **Webhooks are disabled.** Current GitHub token returns 403/404 even for valid repos such as `vllm-project/vllm`, so it lacks webhook write permission. To enable: set `WEBHOOK_BASE_URL=https://<public-host>` and grant token `admin:repo_hook` or fine-grained *Webhooks: write*. Polling covers all targets meanwhile.
2. **Bulk triage has no UI button yet.** The endpoint exists; today it is called via `curl` or can be wired into the React UI.
3. **Auto-triage is opt-in.** Set `AUTO_TRIAGE_PER_CYCLE=5` (or higher) in `.env` and restart if recurring triage is desired; be mindful of LLM cost.
4. **GitHub search rate limits.** Manual exploratory scripts can exhaust the 30/min search quota; the daemon has rate-limit backoff. Prefer waiting or using the daemon's logs over ad-hoc search bursts.
5. **Science orgs yield few fresh labelled issues.** See coverage note in section 5.
6. **PR review pipeline is present but not the recent focus.** It auto-reviews a small daily cap and stores reviews locally; posting to GitHub is a separate explicit action.

## 10. How complete is the project?

Roughly **90–92% complete** relative to the original objective ("track curated GitHub orgs/repos for good first issue alerts, with topic filters, sane notifications, and persistent UI-added targets").

| Area | Status |
|---|---|
| Issue discovery / polling / dedupe / claim checks | 100% |
| Curated target list + org handling | 100% |
| Per-topic keyword filters | 100% |
| Notification cap + digest + escaping | 100% |
| LLM triage pipeline + bulk queue | 100% |
| Persistence of UI-added targets + org purge fix | 100% |
| Service scripts + status/health | 100% |
| Tests | ~95% (15 unit tests; no API integration suite) |
| UI/dashboard | ~95% (bulk triage button not wired) |
| Webhooks | ~40% (code ready; blocked by public URL + token scope) |
| Docs | ~80% (README thorough; this handoff is new) |

The remaining work is mostly operational/configuration and optional UX, not missing core functionality.

## 11. Suggested next tasks for the incoming agent

1. Wire a **“Triage all pending (capped)”** button in the React UI to `POST /api/issues/queue-pending-triage`.
2. If the user provides a public HTTPS host/tunnel, set `WEBHOOK_BASE_URL` and upgrade the GitHub token scope, then verify webhook registration logs `Registered webhook for ...`.
3. Decide whether to enable `AUTO_TRIAGE_PER_CYCLE` and at what cost cap.
4. If more issues are wanted from `deepchem`, `ML4SCI`, `numfocus`, `OpenMS`, etc., relax the good-first-label requirement for org targets or widen the org discovery window — do **not** loosen the bioinformatics exclusions the user explicitly requested.
5. Add API integration tests (FastAPI `TestClient`) for the new triage endpoint and repo persistence routes.
6. Keep macOS notification behavior intact: max 5 individual alerts per cycle, one digest for the rest, AppleScript-safe text.

## 12. Final instruction

Preserve the user's stated intent: **scientific ML focus, not bioinformatics**; DeepChem is primary but not bioinformatics; ML4SCI is the alternative; NumFOCUS is numerical/scientific Python; OpenMS is ML/algorithmic only. Keep org targets as bare GitHub logins. Never bulk-clear `viewed_at` without explicit permission. Commit and push to `origin/main` after changes, and run `.venv/bin/python -m pytest -q` plus the pre-commit hooks first.
