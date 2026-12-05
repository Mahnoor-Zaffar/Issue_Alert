# Handoff Prompt — GitHub Issue & PR Triage System

You are taking over an existing, mostly complete local-first GitHub issue/PR triage app. This file is the context you need before making changes. Read `README.md` too — it already documents the architecture, API surface, and project structure in detail.

## 1. Ground rules

- Repo: `/Users/mac/Documents/Software_Folder/Github_Issuue_alert`
- Remote: `https://github.com/Mahnoor-Zaffar/Issue_Alert.git`
- Branch: `main`; at the cutover commit the working tree was clean and pushed.
- HEAD: use `git log -1`; the latest sequence ends with the Temporalio target, 24-hour age fix and claimability cutover.
- Recent commits:
  - `7f1c50a` add Temporalio org triage target
  - `c38d553` fix 24-hour GitHub-age discovery and dashboard visibility
  - authoritative claimability engine, shadow verification, claim-comment endpoint and cutover
  - earlier: `0b8a002` bulk triage/webhook/script hardening, `e0630fb` notification and persistence hardening
- Python env: `.venv/bin/python`, `.venv/bin/uvicorn`, `.venv/bin/pytest`.
- `.env` is gitignored and contains real `GITHUB_TOKEN` / `LLM_API_KEY`. Never print or commit it.
- Do **not** reset `viewed_at` unless the user explicitly asks. `start.sh` now makes that opt-in via `./start.sh --reset-viewed`.

## 2. What the product does

A FastAPI + React dashboard backed by a SQLite (WAL) datastore and a background daemon:

1. Daemon polls GitHub Search/REST for tracked repos and orgs, bounded to GitHub created issues in the last 24 hours.
2. Issues are deduplicated and passed through per-target keyword filters. One claimability service decides whether an issue is eligible, rejected or uncertain from state, comments, linked pull requests, labels, targets and freshness. Failures and incomplete data are never eligible.
3. Repository context is extracted, then an LLM (OpenRouter by default) produces a triage report: architecture context, issue breakdown and action plan. The language model has no role in eligibility.
4. Results and PR reviews are persisted to `data/triage.db`. Claimability decisions and evidence are stored in `issue_eligibility` and `eligibility_events`.
5. UI shows feeds over REST + SSE. Claim comments are prepared by the claimability service through a force fresh endpoint and are hidden unless the result is eligible and fresh.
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
| `claimability/` | Deterministic policy, GitHub snapshot client, verification service and rate budget. |
| `db/store.py` | All SQLite access, migrations, triage queue, target add/replace, purge logic. |
| `db/schema.sql` | Schema including `is_user_added` on `priority_repos` and `general_repos`. |
| `api/routes.py` | REST + webhook endpoints; includes new `queue-pending-triage` endpoint. |
| `api/main.py` | FastAPI app wiring. |
| `static/`, `static/react-dist/` | React 19 / Tailwind dashboard. |
| `start.sh`, `stop.sh`, `status.sh` | Service orchestration. |
| `tests/` | 74 pytest tests (filters, persistence, notification cap, webhook config, triage queue, claimability policy and API). |

## 4. Targets currently tracked

The daemon's curated set in `daemon/main.py::run()` contains **20 priority targets**, all `is_high_priority=1`. Bare names are **org-level targets** (`is_org=1`, searched via `org:<login>` and covering every repo in the org). `git/git` and the `owner/repo` entries are normal repos.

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
| `temporalio` | org | Durable execution and workflow SDKs |
| `GenAI-Security-Project` | org | GenAI security tooling and research projects |

The **general feed is empty** (`general_repos = []`). All surfaced issues are priority.

User-added targets from the UI/API are stored with `is_user_added=1` and survive daemon restarts. There are currently **0** such rows.

## 5. Per-target filters

Defined in `daemon/target_filters.py`. Applied to both polled issues and webhook issues. Unlisted targets pass through unchanged. Matching is case-insensitive against title, body, labels, repo name.

- `blender`: broad include list (blender, bpy, addon, python, render, shader, geometry, animation, viewport, node, script, plugin, mesh, material, camera, compositor, simulation).
- `deepchem`: exclude only `bioinformatics`, `genomics`, `sequence alignment`, `patient data`, `clinical trial`. Chemistry/ML issues pass.
- `ML4SCI`: `{}` — no include gate.
- `numfocus`: broad scientific/numerical Python includes; excludes `conference`, `diversity`, `fundraising`, `grant proposal`, `jobs board`, `website`.
- `OpenMS`: includes algorithmic/ML terms; excludes `bioinformatics`, `proteomics`, `metabolomics`, `pathway analysis`.
- `OWASP`: no keyword gate — the org itself is dedicated to application security, and the eligible-label plus claimability rules already gate relevance. An include list here was dropping clean `bug` issues in projects such as Nest (e.g. a Django timezone bug) that did not mention a listed security term.
- `sugarlabs`: includes Sugar/activity/education/children/Python/GTK/game terms.

Coverage check already done: `blender`, `numfocus`, `pyOpenSci` have **0** fresh issues on GitHub; `deepchem` 2, `ML4SCI` 2, `OpenMS` 9, but no fresh `good first issue`/`help wanted` labels. `OWASP` and `sugarlabs` are the orgs actually producing feed items. This is a supply problem, not a filter bug. If broader sourcing is wanted, relax label requirements or widen the discovery window for org targets.

## 6. Work completed

### Targets and filtering (`28c977e`)
- Added the curated target set above.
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

### Authoritative claimability and cutover
- Implemented spec `0001-authoritative-claimability-engine`: one deterministic service for polling, manual polling, webhook replay, panel reads, notification dispatch and claim comment preparation. GraphQL is authoritative; REST fills gaps and handles fallback. Failures, incomplete snapshots and stale results are `uncertain`, never `eligible`.
- Added `issue_eligibility` and `eligibility_events` with additive migration `claimability_0001`; `viewed_at`, UI-added targets and bare org logins are preserved.
- Default settings are freshness `15` minutes, verification reserve `30` percent and max concurrency `4`. `.env.example` still defaults `CLAIMABILITY_ENGINE_ENABLED=false`; local `.env` was switched to `true` after a clean 24-hour shadow window.
- Shadow evidence: about 26.4 hours of events, 24 mismatches, all explained by policy reason codes and none `uncertain`, `INCOMPLETE_SNAPSHOT`, `VERIFICATION_FAILED` or rate-limit exhaustion.
- Formal verification found a real claim-comment gap. Fixed with `POST /api/issues/{id}/claim-comment`, which forces a fresh check. The detail panel now shows the triage assignment note as report content and a separate engine claim comment only for eligible, fresh results; rejected and stale issues show neither comment section. Copy and Claim use the engine comment.
- Post-fix verification passed AC-1 through AC-18 with residual items blocked by configuration: webhook replay has no public `WEBHOOK_BASE_URL`, live stale/quota states are covered by tests rather than reproducible on demand, and there were no UI-added rows to observe live.

## 7. Current runtime state (as of the 2026-11-30 cutover check)

- API: `uvicorn api.main:app --host 127.0.0.1 --port 8090`; use `./status.sh` for live PIDs.
- Daemon: `python -m daemon.main`; restarted after cutover, polling every 1800s with a last 1440 minutes (24 hours) discovery window.
- Health: `http://localhost:8090/api/health` → `status: ok`, `engine_status: enabled`, `uncertain_count: 0`, `queue_backlog: 0`, `errors: 0`.
- DB: `data/triage.db`
  - 20 priority targets (including `temporalio` and `GenAI-Security-Project`), 0 general targets, 0 user-added.
  - 103 issues at the cutover check: **72 complete, 31 pending**.
  - 72 triage reports.
  - Eligibility events: 620 poll, 143 digest, 10 retry, 8 claim-comment, 3 panel, 2 api; 30 `notification_pending` and 30 `notification_sent`, all `channel=macos`.
  - PR stats: ~21.8k open PRs scanned, 391 reviews ready, 2 posted.
- Tests: **74 passed** (`./.venv/bin/python -m pytest -q`); `ruff check .`, `ruff format --check .` and `git diff --check` pass; React production build passes.
- Git: clean and pushed at the cutover commit.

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
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8090` | Loopback bind; `start.sh` and `status.sh` read these |
| `POLL_INTERVAL_SECONDS` | `1800` | 30-minute poll cycle |
| `ISSUE_DISCOVERY_WINDOW_MINUTES` | `1440` | Discovery window for GitHub created issues (24 hours) |
| `ISSUE_LONG_WINDOW_MINUTES` | `1440` | Long window target setting, now the same 24 hour rule |
| `SEARCH_LOOKBACK_MINUTES` | `1440` | Search lookback window (24 hours) |
| `MAX_ISSUE_COMMENTS` | `10` (local override; default `3`) | Legacy discovery prefilter only; claimability uses a zero comment threshold |
| `MIN_REPO_STARS` | `1000` | General-feed quality gate |
| `MAX_NOTIFICATIONS_PER_CYCLE` | `5` | Rest become one digest |
| `AUTO_TRIAGE_PER_CYCLE` | `0` | Auto-triage off by default |
| `WEBHOOK_BASE_URL` | empty | Webhook registration disabled until set to a public HTTPS URL |
| `CLAIMABILITY_ENGINE_ENABLED` | `true` locally; `false` in `.env.example` | Cutover is on locally; new installs stay in shadow mode by default |
| `CLAIMABILITY_FRESHNESS_MINUTES` | `15` | Decision lifetime used by dispatch, claim comments and UI |
| `CLAIMABILITY_VERIFY_BUDGET_PERCENT` | `30` | Share of each GitHub quota pool reserved for verification |
| `CLAIMABILITY_MAX_CONCURRENCY` | `4` | Max parallel live checks |

`localhost` is the user's own machine. Uvicorn binds `127.0.0.1`, so the UI is reachable at `http://localhost:8090` locally only. A reverse proxy is out of scope. GitHub webhooks require a public HTTPS URL or tunnel.

## 9. Known limitations / open items

1. **Webhooks are disabled.** Current GitHub token returns 403/404 even for valid repos such as `vllm-project/vllm`, so it lacks webhook write permission. To enable: set `WEBHOOK_BASE_URL=https://<public-host>` and grant token `admin:repo_hook` or fine-grained *Webhooks: write*. Polling covers all targets meanwhile.
2. **Bulk triage has no UI button yet.** The endpoint exists; today it is called via `curl` or can be wired into the React UI.
3. **Auto-triage is opt-in.** Set `AUTO_TRIAGE_PER_CYCLE=5` (or higher) in `.env` and restart if recurring triage is desired; be mindful of LLM cost.
4. **Webhook replay is test-covered, not live-exercised.** It needs a public `WEBHOOK_BASE_URL`; the engine replay path is covered by `test_webhook_replay_forces_a_fresh_engine_check`.
5. **Live stale and quota-exhausted UI states are test-covered.** Normal panel reads auto-refresh stale rows while quota is available, and current quota is above reserve. The exact warning/disabled text is asserted in tests.
6. **Claim-comment timing can differ by one forced check.** The panel's claimability block may show the decision observed on open while the claim-comment endpoint has forced a newer check; both are fresh and share the same fingerprint when GitHub state is unchanged.
7. **GitHub search rate limits.** Manual exploratory scripts can exhaust the 30/min search quota; the daemon has rate-limit backoff. Prefer waiting or using the daemon's logs over ad-hoc search bursts.
5. **Science orgs yield few fresh labelled issues.** See coverage note in section 5.
6. **PR review pipeline is present but not the recent focus.** It auto-reviews a small daily cap and stores reviews locally; posting to GitHub is a separate explicit action.

## 10. How complete is the project?

Roughly **90–92% complete** relative to the original objective ("track curated GitHub orgs/repos for good first issue alerts, with topic filters, sane notifications, and persistent UI-added targets").

| Area | Status |
|---|---|
| Issue discovery / polling / dedupe / 24-hour visibility | 100% |
| Authoritative claimability + shadow verification + cutover | 100% |
| Curated target list + org handling | 100% |
| Per-topic keyword filters | 100% |
| Notification cap + digest + escaping | 100% |
| LLM triage pipeline + bulk queue | 100% |
| Persistence of UI-added targets + org purge fix | 100% |
| Service scripts + status/health | 100% |
| Tests | 74 passing, including claimability policy, service and API integration coverage |
| UI/dashboard | ~95% (bulk triage button not wired) |
| Webhooks | ~40% (code ready; blocked by public URL + token scope) |
| Docs | Current after claimability cutover; `DESIGN.md` is a design-token reference only |

The remaining work is mostly operational/configuration and optional UX, not missing core functionality.

## 11. Suggested next tasks for the incoming agent

1. Wire a **“Triage all pending (capped)”** button in the React UI to `POST /api/issues/queue-pending-triage`.
2. If the user provides a public HTTPS host/tunnel, set `WEBHOOK_BASE_URL` and upgrade the GitHub token scope, then verify webhook registration logs `Registered webhook for ...`.
3. Decide whether to enable `AUTO_TRIAGE_PER_CYCLE` and at what cost cap.
4. If more issues are wanted from `deepchem`, `ML4SCI`, `numfocus`, `OpenMS`, etc., relax the good-first-label requirement for org targets or widen the org discovery window — do **not** loosen the bioinformatics exclusions the user explicitly requested.
5. Extend API integration tests (FastAPI `TestClient`) if more repo persistence routes need coverage; claimability detail, verify, claim-comment, health and localhost-only tests already exist.
6. Keep macOS notification behavior intact: max 5 individual alerts per cycle, one digest for the rest, AppleScript-safe text.

## 12. Final instruction

Preserve the user's stated intent: **scientific ML focus, not bioinformatics**; DeepChem is primary but not bioinformatics; ML4SCI is the alternative; NumFOCUS is numerical/scientific Python; OpenMS is ML/algorithmic only. Keep org targets as bare GitHub logins. Never bulk-clear `viewed_at` without explicit permission. Commit and push to `origin/main` after changes, and run `.venv/bin/python -m pytest -q` plus the pre-commit hooks first.
