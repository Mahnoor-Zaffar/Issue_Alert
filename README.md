# Issue Alert

**GitHub Issue & PR Triage System**

A local-first tool that finds open GitHub issues, checks whether each one is still claimable, and drafts triage reports with an LLM. The system continuously monitors a configurable corpus of repositories and organizations, extracts repository context, and generates AI-assisted triage reports and PR reviews — delivered through a real-time single-page application with a REST + SSE surface.

[![Deploy GitHub Pages](https://github.com/Mahnoor-Zaffar/Issue_Alert/actions/workflows/pages.yml/badge.svg)](https://github.com/Mahnoor-Zaffar/Issue_Alert/actions/workflows/pages.yml)

---

## Table of Contents

- [Overview](#overview)
- [Service topology](#service-topology)
- [Claimability engine](#claimability-engine)
- [Failure handling](#failure-handling)
- [Security and reliability decisions](#security-and-reliability-decisions)
- [Features](#features)
- [Tech Stack](#tech-stack)
- [Prerequisites](#prerequisites)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Project Structure](#project-structure)
- [API Reference](#api-reference)
- [Testing](#testing)
- [Performance](#performance)
- [Operations](#operations)
- [Troubleshooting](#troubleshooting)
- [License](#license)

---

## Overview

### Service topology

The platform is architected as **two cooperating services** that communicate through a shared SQLite datastore running in WAL mode:

| Service | Responsibility |
|---------|----------------|
| **Daemon** | Dedicated background worker that polls the GitHub Search/Pulls API, deduplicates incoming work, extracts repository context, invokes a configurable LLM for triage and PR review, and persists results. |
| **API + Dashboard** | FastAPI backend serving a React 19 / Tailwind CSS v4 SPA. Exposes a versioned REST surface plus a Server-Sent Events (SSE) stream for live updates. |

```mermaid
flowchart TB
    GitHub["GitHub<br/>GraphQL, REST, webhooks"]
    LLM["OpenAI-compatible LLM"]

    subgraph Daemon["Daemon process"]
        Poller["Poller<br/>dedupe, target filters"]
        Engine["Claimability engine<br/>deterministic policy"]
        Triage["Triage and PR review workers"]
        Notify["Notifier"]
        Poller --> Engine
        Engine -->|eligible| Triage
        Engine -->|fresh and eligible| Notify
    end

    subgraph API["API process, loopback only"]
        Routes["FastAPI<br/>REST, SSE, webhook receiver"]
        PanelEngine["Claimability engine"]
        Routes --> PanelEngine
    end

    DB[("SQLite, WAL mode<br/>issues, decisions, events, queues")]

    Browser["React dashboard"] <-->|REST and SSE| Routes
    GitHub -->|signed webhook| Routes
    GitHub --> PanelEngine
    GitHub --> Poller
    GitHub --> Engine
    Triage <--> LLM
    API <--> DB
    Daemon <--> DB
```

The processes share no memory. Either one can restart without losing queued work, because queues and decisions live in SQLite.

### Ingestion Pipeline

Each issue passes through a deterministic pipeline with one persisted claimability decision:

1. **Discovery** — Enumerates open issues from tracked repositories/organizations plus a curated search query (labels, min stars, language), bounded by a configurable discovery window.
2. **Claimability** — One verified decision per issue covers state, comments, linked pull requests, labels, targets and freshness. Failures, incomplete data and stale results are `uncertain`, never `eligible`.
3. **Context Extraction** — Retrieves the relevant file tree and source files to ground analysis in the actual codebase.
4. **Evaluation** — An LLM synthesizes a triage report: architecture context, problem breakdown, and a concrete action plan with file-level references.
5. **Notification** — Desktop notifications dispatched for priority findings with a fresh eligible decision, after cutover.
6. **Delivery** — Results stream to the dashboard in real time over SSE.

### PR Review Pipeline

Open pull requests are scanned separately and can be reviewed by the LLM:

1. **Discovery** — Monitors open PRs in priority and general repositories, with a per-repo cap.
2. **Queue** — Users request a review from the dashboard (manual), or the daemon auto-queues fresh, never-reviewed PRs.
3. **Review** — The LLM reads the diff, CI check status, and changed files to produce a grounded review comment.
4. **Delivery** — Ready reviews stream back; users can copy them or **post directly to GitHub** as a public comment.

**Guardrails:**

- **Archived / read-only repositories are skipped** at every ingress point (scan, poll, webhook) and rejected in the reviewer before any LLM call or rate-limit spend.
- **Daily auto-review cap** (default 20/day, 5/cycle) prevents runaway background spend; manual queueing is never limited.

## Claimability engine

Polling, webhooks, panel reads, notification dispatch and claim comment preparation all call one decision service. A single GraphQL query fetches issue state, comments, timeline events and linked pull requests. REST fills gaps and handles errors, but GraphQL wins disagreements. Each decision is stored with a fingerprint of the GitHub state, reason codes, a verification time and an expiry.

```mermaid
flowchart TD
    A["Poll, webhook, panel read or Verify now"] --> B["Claimability service"]
    B --> C["GraphQL snapshot"]
    B -.->|gaps or errors| D["REST fallback"]
    C --> E["Policy and freshness checks"]
    D -.->|fills missing fields| E
    E --> F{"Eligible, fresh and quota available?"}
    F -->|yes| G["Store eligible result and fingerprint"]
    F -->|no| H["Store rejected or uncertain with reason codes"]
    G --> I["Detail panel"]
    H --> I
    G --> J{"Cutover enabled?"}
    J -->|no| K["Shadow mode: log mismatch, suppress alerts"]
    J -->|yes| L["Force fresh check, dedupe by fingerprint and channel"]
    L --> M["Pending, sent or failed event"]
```

A stable fingerprint reuses a fresh cached result on the next poll. A changed fingerprint or an explicit Verify now request forces a new check, with refresh limited to one forced check per issue per 60 seconds. Claim comments use a dedicated endpoint that forces a fresh check and returns text only when the result is eligible and fresh. Alerts are deduplicated by issue, fingerprint and channel, so a return to an older fingerprint can notify again. The engine is authoritative in both modes: with cutover off the legacy check still runs for comparison, mismatches are logged, and alerts stay suppressed. The language model is not involved in eligibility, and the engine never writes to a third party repository. Posting a review or opening a draft pull request is a separate action that a user starts.

### One verification

```mermaid
sequenceDiagram
    participant C as Caller
    participant E as Engine
    participant D as SQLite
    participant G as GitHub
    C->>E: verify(issue)
    E->>E: take this issue's lock
    E->>D: read stored decision
    alt still fresh
        E-->>C: cached decision
    else stale, forced or missing
        E->>E: check quota reserve
        loop up to 3 attempts
            E->>G: GraphQL snapshot, REST for gaps
        end
        alt complete snapshot
            E->>E: apply policy
        else failed or incomplete
            E->>E: mark uncertain
        end
        E->>D: save decision and event in one transaction
        E-->>C: decision with reason codes
    end
```

---

## Failure handling

The engine has one rule: **if it can't prove an issue is claimable, it says `uncertain`**. An uncertain issue never triggers an alert or a claim comment.

| Failure | What the system does | Test |
| --- | --- | --- |
| GitHub times out or returns an error | Up to 3 attempts with backoff and jitter, then `uncertain` | `test_failed_verification_is_uncertain` |
| GraphQL answers with gaps | REST fills the missing fields. If that fails too, the result is `uncertain` | `test_rest_failure_after_graphql_gap_is_uncertain` |
| Token rejected or secondary rate limit hit | Stops at once instead of retrying into a longer block | |
| Quota falls to the 30% reserve | Returns `uncertain` without calling GitHub | `test_reserve_exhaustion_is_uncertain_without_a_github_call` |
| Stored decision expires | It reads as stale, and the claim comment is hidden | `test_stale_detail_shows_warning_and_hides_prepared_comment` |
| Two callers check the same issue | A lock per issue lets the second reuse the first result, within one process | |
| Issue changes just before an alert | A fresh check runs immediately before sending | `test_dispatch_forces_fresh_check_and_dedupes_by_fingerprint` |
| One alert channel fails | The failure is recorded, and that channel can retry without repeating the others | `test_failed_channel_can_retry_after_another_channel_succeeds` |
| LLM is rate limited or unreachable | Up to 3 tries, then the issue is marked `error` and retried later, at most 3 times | |
| The review model fails | Eligibility is unaffected, because no model takes part in it | `test_degraded_review_model_does_not_change_eligibility` |

**Example: GitHub is unreachable**

```json
{
  "status": "uncertain",
  "reason_codes": ["VERIFICATION_FAILED"],
  "prepared_claim_comment": null
}
```

The cost is a missed opportunity. The alternative is commenting on an issue someone else already took.

---

## Security and reliability decisions

| Decision | Why | Trade-off |
| --- | --- | --- |
| Deterministic policy, no LLM in eligibility | The same GitHub state always gives the same answer, with reason codes | New rules need code |
| Cutover flag, off by default | The engine runs beside the old check and logs mismatches before it can send alerts | Two code paths until cutover |
| SQLite in WAL mode, 5 s busy timeout | Two local processes can share it with no server to run | One writer at a time, one machine |
| Decision and audit event saved in one transaction | History can't disagree with the current state | Each decision costs two writes |
| 30% of every GitHub quota pool kept in reserve | Discovery can't starve verification | Checks pause earlier than GitHub requires |
| API binds to `127.0.0.1` | It has no login, so it must not face a network | Remote access needs your own authenticated proxy |
| Webhooks verified with HMAC-SHA256 | Forged events are rejected with a constant-time comparison | Only enforced when `GITHUB_WEBHOOK_SECRET` is set, so always set it |
| Issue and comment text kept out of decision evidence and logs | Third-party text isn't copied into the audit trail | Debugging needs a look at GitHub |

**Known limits**

- The local API has no authentication. Don't expose port 8090, and use a token with the least access you need.
- LLM calls use the SDK's default timeout, so a stalled provider can hold up the triage queue.
- `open-pr` can append suggested code when it doesn't match the file. Review and test every draft before asking a maintainer to look at it.

---

## Features

**Triage & Discovery**
- **Authoritative claimability** — One verified decision for state, comments, linked pull requests, labels, targets and freshness, with failures and stale results treated as uncertain.
- **Multi-level priority tracking** — Watch individual repositories or entire organizations; issues surface in a dedicated priority section.
- **Priority scoring** — Issues are ranked by tracked repos/orgs with scoring baked into runtime ordering.
- **Configurable discovery** — Language, label, difficulty, and minimum-stars constraints adjustable at runtime without restarts.
- **LLM-agnostic triage** — Works with OpenAI, OpenRouter, or any OpenAI-compatible endpoint.
- **Selective triage** — Batch triage, difficulty assignment, and re-triage with contextual feedback.

**Pull Request Reviews**
- Per-PR LLM review with diff + CI-aware context.
- **Copy review** or **post directly to GitHub** as a public comment.
- Live review panel that polls and surfaces ready reviews without a refresh.

**Delivery & UX**
- **Real-time delivery** — New issues appear live via SSE; no page refresh required.
- **Full issue lifecycle** — Bookmark, dismiss (with undo), view reports, track triage status.
- **Draft PR generation** — Auto-create draft pull requests for triaged issues with extracted patch candidates.
- **Priority alerts** — Desktop notifications, Web Audio chime, and toast fallback.
- **Persisted state** — Filters, search, and sort preferences survive reloads via URL query parameters.

**Robustness & Operations**
- **Rate-limit awareness** — Exponential backoff, retry state tracking, and a dashboard-visible indicator.
- **Webhook ingestion** — Optional GitHub webhook receiver surfaces new issues/PRs instantly.
- **Operational tooling** — Daemon log viewer, poll-now trigger, status/stop scripts, and a data reset utility.

---

## Tech Stack

| Layer | Technology |
|-------|------------|
| Backend | Python 3.14+, FastAPI, uvicorn |
| Persistence | SQLite (WAL mode) |
| GitHub | GraphQL API, Search API, Pulls API, Contents API, webhooks |
| AI | OpenAI / OpenRouter (`gpt-4o-mini` default) |
| Frontend | React 19, Vite 8, Tailwind CSS 4 |
| Real-time | Server-Sent Events |
| Notifications | Web Audio API + desktop notification bridge |
| CI / Pages | GitHub Actions |

---

## Prerequisites

- **Python 3.14+** with `venv`
- **Node.js 20+** with npm
- **GitHub Personal Access Token** with `public_repo` scope (or equivalent read access)
- **LLM API key** — [OpenRouter](https://openrouter.ai/) recommended

---

## Quick Start

```bash
git clone https://github.com/Mahnoor-Zaffar/Issue_Alert.git
cd Issue_Alert

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # add GITHUB_TOKEN and LLM_API_KEY

cd react-app
npm install
npm run build                 # emits to ../static/react-dist/
cd ..
```

Run the full stack (daemon + API):

```bash
chmod +x start.sh
./start.sh
```

Open **http://localhost:8090**.

> **Note:** `start.sh` preserves `viewed_at` by default. Pass `--reset-viewed` only when you want previously seen issues to reappear.

### Development Mode

Run daemon and API in separate terminals:

```bash
# Terminal 1 — daemon
source .venv/bin/activate
python -m daemon.main

# Terminal 2 — API server
source .venv/bin/activate
uvicorn api.main:app --host 127.0.0.1 --port 8090
```

For frontend development, start the Vite dev server from `react-app/` — it proxies `/api` to `localhost:8090`:

```bash
cd react-app
npm run dev
```

---

## Configuration

Environment-driven configuration via `.env` (see `.env.example`):

| Variable | Required | Default | Description |
|----------|----------|---------|-------------|
| `GITHUB_TOKEN` | Yes | — | GitHub PAT for Search + Pulls + Contents API |
| `LLM_API_KEY` | Yes | — | LLM provider key (OpenRouter or OpenAI) |
| `LLM_MODEL` | No | `gpt-4o-mini` | Triage / review model |
| `LLM_BASE_URL` | No | `https://openrouter.ai/api/v1` | OpenAI-compatible base URL |
| `POLL_INTERVAL_SECONDS` | No | `1800` | Poll cadence |
| `ISSUE_DISCOVERY_WINDOW_MINUTES` | No | `4320` | Discovery window for GitHub created issues (72 hours). `.env.example` sets `1440` |
| `ISSUE_LONG_WINDOW_MINUTES` | No | `1440` | Long window target setting, now the same 24 hour rule |
| `SEARCH_LOOKBACK_MINUTES` | No | `1440` | Search lookback window (24 hours) |
| `MAX_ISSUE_COMMENTS` | No | `3` | Legacy discovery prefilter. Claimability uses a zero comment threshold |
| `MIN_REPO_STARS` | No | `1000` | Star threshold for candidate repos |
| `DATABASE_PATH` | No | `./data/triage.db` | SQLite location |
| `API_HOST` / `API_PORT` | No | `127.0.0.1` / `8090` | Bind address. The dashboard binds only to loopback; a reverse proxy is out of scope. |
| `CLAIMABILITY_ENGINE_ENABLED` | No | `false` | Cutover switch. The engine decides eligibility in both modes. With `false`, the legacy check runs only for comparison, mismatches are logged, and alerts stay suppressed. Set `true` to enable alert dispatch. |
| `CLAIMABILITY_FRESHNESS_MINUTES` | No | `15` | Result lifetime used by dispatch, claim comments and the UI. |
| `CLAIMABILITY_VERIFY_BUDGET_PERCENT` | No | `30` | Share of each GitHub quota pool kept for verification. |
| `CLAIMABILITY_MAX_CONCURRENCY` | No | `4` | Parallel live checks, from 1 to 16. |
| `CLAIMABILITY_CLAIM_PATTERNS` | No | built in | JSON list of case-insensitive claim regexes. |
| `CLAIMABILITY_CLAIM_COMMENT_TEMPLATE` | No | built in | Template for the prepared, never posted, claim comment. |

Discovery preferences are also editable from the **Preferences** panel at runtime. Repository scope is split into **priority repos** (tracked first) and **general repos** (secondary breadth).

---

## Project Structure

```
Issue_Alert/
├── daemon/                    # Background worker (poller, triage, review)
│   ├── main.py                # Entry point; orchestration loop, daily-cap logic
│   ├── poller.py              # GitHub Search + issue normalization
│   ├── pr_discovery.py        # PR scanning + webhook ingestion + archived-repo guard
│   ├── reviewer.py            # LLM PR review engine (ArchivedRepoError guard)
│   ├── archived.py            # Payload helpers for archived/read-only detection
│   ├── triage.py              # LLM triage engine
│   ├── context_extractor.py   # Source-tree extraction
│   ├── rate_limiter.py        # Rate-limit tracking
│   └── notifier.py            # Desktop notifications
├── api/
│   ├── main.py                # App factory, mounting, lifespan
│   └── routes.py              # REST + SSE endpoints
├── claimability/
│   ├── service.py             # Verification orchestration, cache and dispatch gating
│   ├── policy.py              # Deterministic eligibility rules and reason codes
│   └── snapshot.py            # GraphQL snapshot with REST fallback
├── db/
│   └── store.py               # Schema, migrations, data-access layer
├── config/
│   └── settings.py            # Pydantic settings
├── react-app/                 # React 19 + Vite + Tailwind SPA
│   └── src/
│       ├── App.jsx            # Orchestrator (SSE, filters, search, sort)
│       ├── api.js             # API client
│       ├── useSSE.js          # SSE hook with exponential reconnect
│       ├── utils.js           # Formatting helpers
│       └── components/        # IssueCard, PrCard, PrReviewPanel, TriagePanel, …
├── static/                    # Served static assets (react-dist/, favicon)
├── data/                      # Runtime data (gitignored)
├── docs/                      # GitHub Pages build output
├── scripts/
│   ├── benchmark.py           # Offline performance benchmark
│   ├── build_pages.sh
│   └── reset_db.py
├── start.sh / stop.sh / status.sh
└── docker-compose.yml
```

---

## API Reference

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/api/issues` | GET | List issues; filter by language, status, label, difficulty, bookmark, priority, bounty |
| `/api/issues/{id}` | GET | Single issue incl. triage report and claimability panel |
| `/api/issues/{id}/verify` | POST | Force a fresh claimability check, at most once per 60 seconds |
| `/api/issues/{id}/claim-comment` | POST | Force a fresh check and return the prepared claim comment only when eligible and fresh |
| `/api/issues/{id}/bookmark` | POST | Toggle bookmark |
| `/api/issues/{id}/dismiss` | POST | Dismiss / restore |
| `/api/issues/{id}/view` | POST | Mark viewed (removes from feed) |
| `/api/issues/{id}/difficulty` | POST | Assign difficulty |
| `/api/issues/{id}/re-triage` | POST | Re-run triage with optional feedback |
| `/api/issues/{id}/open-pr` | POST | Create draft PR from triage action plan |
| `/api/issues/batch-triage` | POST | Queue multiple issues for triage |
| `/api/prs` | GET | List open PRs (fresh/needing-review first) |
| `/api/prs/{pull_id}` | GET | Single PR incl. latest review + status |
| `/api/prs/{pull_id}/reviews` | POST | Queue (or regenerate) an LLM review |
| `/api/prs/{pull_id}/reviews/{review_id}/post` | POST | Post a ready review to GitHub as a comment |
| `/api/prs/{pull_id}/review-log` | GET | Latest review error detail for a PR |
| `/api/pr-details` | GET | PR details (files, checks, status) |
| `/api/priority-repos` | GET / POST | List / add tracked repos & orgs |
| `/api/priority-repos/{id}` | DELETE | Remove a tracked repo |
| `/api/general-repos` | GET / POST | List / add general (broad-scope) repos |
| `/api/general-repos/{id}` | DELETE | Remove a general repo |
| `/api/preferences` | GET / PUT | Discovery preferences |
| `/api/trigger-poll` | POST | Request an immediate poll cycle |
| `/api/rate-limit` | GET | GitHub rate-limit state |
| `/api/daemon-log` | GET | Recent daemon log lines |
| `/api/stats/history` | GET | Per-day stats history |
| `/api/stats/personal` | GET | Personal contribution summary |
| `/api/stats/resume` | GET | Resume-style activity summary |
| `/api/health` | GET | Health, poll statistics and claimability budget state |
| `/api/events` | GET | SSE stream |
| `/api/webhooks/github` | POST | GitHub webhook receiver (issue + pull_request) |

---

## Triage Model

Triage reports are structured to be immediately actionable:

- **Architecture context** — what the affected subsystem does
- **Issue breakdown** — the behavior deviation, grounded in evidence
- **Action plan** — step-by-step remediation with file/line references
- **Difficulty estimate** — easy / medium / hard
- **Claim comment** — a prepared GitHub comment to signal intent

Reports are grounded in the extracted repository context; the system refuses to speculate where evidence is insufficient.

---

## Testing

Results from a clean checkout on 31 December 2026, using Python 3.14.

| Check | Command | Result |
| --- | --- | --- |
| Test suite | `python -m pytest -q` | 90 passed |
| Lint | `ruff check .` | No issues |

```bash
GITHUB_TOKEN=test LLM_API_KEY=test python -m pytest -q
```

The tests use temporary databases and fake GitHub and LLM clients, so dummy keys are enough. If you have a `.env` file, move it aside first: its values override the defaults that some tests check.

| Area | Test files |
| --- | --- |
| Eligibility rules and reason codes | `test_claimability_policy.py` |
| Retries, quota, caching, alerts | `test_claimability_service.py` |
| GraphQL and REST merging | `test_claimability_snapshot.py` |
| Localhost-only endpoints, stale results | `test_claimability_api.py` |
| Migrations | `test_claimability_migration.py` |
| Discovery, queues, notifications | the remaining files in `tests/` |

---

## Performance

These numbers measure the engine and database only. GitHub and LLM calls are replaced by an instant fake, so **network time is not included** and will dominate in practice.

| Workload | p50 | p95 | p99 |
| --- | ---: | ---: | ---: |
| Policy decision | 0.050 ms | 0.079 ms | 0.092 ms |
| Verify, new decision stored | 3.69 ms | 4.17 ms | 4.60 ms |
| Verify, fresh result reused | 0.403 ms | 0.504 ms | 0.552 ms |
| Feed page of 50 from 5,000 issues | 4.51 ms | 4.78 ms | 5.13 ms |

Second of three runs on 31 December 2026: 2 vCPU at 2.6 GHz, Python 3.14, SQLite in a temporary directory. Samples per row: 5,000, 500, 500 and 200.

- **The policy itself is almost free.** Nearly all of a new decision's cost is reading and writing SQLite.
- **Reusing a fresh result is about 9 times faster** than storing a new one, and it saves a GitHub call.

Reproduce it with [`scripts/benchmark.py`](scripts/benchmark.py). It needs no token, makes no network calls and never touches `./data`:

```bash
python -m scripts.benchmark              # JSON output, --help for options
```

---

## Operations

### Restart

`start.sh` stops any existing processes, clears stale bytecode, and restarts both services while preserving `viewed_at`:

```bash
./start.sh
```

To re-show previously seen issues, opt in explicitly:

```bash
./start.sh --reset-viewed
```

### Reset local data

```bash
source .venv/bin/activate
python scripts/reset_db.py
```

Restart the daemon or trigger **Poll Now** afterwards.

### Stop / status / rebuild

```bash
./stop.sh
./status.sh

cd react-app && npm run build
```

### Maintenance

- **Archived repos** are auto-purged (PRs + reviews) when detected; no manual cleanup required.
- **Rate limits**: monitor via the dashboard indicator or `/api/rate-limit`; backoff is automatic.

---

## Troubleshooting

| Symptom | Likely cause | Resolution |
|---------|--------------|------------|
| `command not found: python` | venv not activated | `source .venv/bin/activate` |
| `address already in use :8090` | Stale API process | `./stop.sh` then restart |
| `0 fetched, 0 new` | Overly restrictive discovery query | Lower min stars / broaden labels |
| Triage status `error` | Invalid or expired LLM key | Verify `LLM_API_KEY` |
| Claimability shows `uncertain` | Verification failed, data incomplete, result stale or reserve exhausted | Check the reason codes, quota indicator and `GITHUB_TOKEN`, then use Verify now |
| Missing desktop notifications | Backend notification bridge unavailable or cutover off | Non-fatal. Issues still process; claimability alerts need `CLAIMABILITY_ENGINE_ENABLED=true` |
| Blank dashboard | Frontend not built | `cd react-app && npm run build` |
| PR shows "No review generated" | Review still queued or auto-cap reached | Wait for the poll cycle; manual queueing always works |

---

## License

Open source. See the repository for license details.

---

## Author

**Mahnoor Zaffar** — [GitHub](https://github.com/Mahnoor-Zaffar)
