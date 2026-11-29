CREATE TABLE IF NOT EXISTS seen_issues (
    github_id   INTEGER PRIMARY KEY,
    first_seen_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS issues (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    github_id       INTEGER NOT NULL UNIQUE,
    title           TEXT NOT NULL,
    body            TEXT,
    html_url        TEXT NOT NULL,
    repo_full_name  TEXT NOT NULL,
    repo_clone_url  TEXT NOT NULL,
    labels          TEXT NOT NULL DEFAULT '[]',
    language        TEXT,
    repo_stars      INTEGER NOT NULL DEFAULT 0,
    score           REAL NOT NULL DEFAULT 0,
    bookmarked      INTEGER NOT NULL DEFAULT 0,
    dismissed       INTEGER NOT NULL DEFAULT 0,
    viewed_at       TEXT,
    github_created_at TEXT,
    comments        INTEGER NOT NULL DEFAULT 0,
    state           TEXT NOT NULL DEFAULT 'open',
    status          TEXT NOT NULL DEFAULT 'pending',
    error_message   TEXT,
    is_bounty       INTEGER NOT NULL DEFAULT 0,
    bounty_amount   REAL,
    report_requested INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS triage_reports (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id             INTEGER NOT NULL UNIQUE REFERENCES issues(id) ON DELETE CASCADE,
    architecture_context TEXT,
    issue_breakdown      TEXT,
    action_plan          TEXT,
    raw_response         TEXT,
    difficulty           TEXT,
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS triage_requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id    INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS daily_stats (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    date        TEXT NOT NULL UNIQUE,
    triaged     INTEGER NOT NULL DEFAULT 0,
    bookmarked  INTEGER NOT NULL DEFAULT 0,
    polled      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS daemon_state (
    id                  INTEGER PRIMARY KEY CHECK (id = 1),
    last_poll_at        TEXT,
    last_poll_fetched   INTEGER NOT NULL DEFAULT 0,
    last_poll_new       INTEGER NOT NULL DEFAULT 0,
    last_poll_total_count INTEGER NOT NULL DEFAULT 0,
    last_poll_message   TEXT,
    poll_requested      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS user_preferences (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    languages       TEXT NOT NULL DEFAULT '["javascript","python"]',
    labels          TEXT NOT NULL DEFAULT '["bug","feature","enhancement","help wanted","good first issue","task","improvement","fix","bugfix","feature request","todo"]',
    min_stars       INTEGER NOT NULL DEFAULT 500,
    show_dismissed  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS webhook_queue (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    payload     TEXT NOT NULL,
    processed   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_issues_status ON issues(status);
CREATE INDEX IF NOT EXISTS idx_issues_updated_at ON issues(updated_at);
CREATE INDEX IF NOT EXISTS idx_issues_github_id ON issues(github_id);
CREATE INDEX IF NOT EXISTS idx_webhook_queue_processed ON webhook_queue(processed);

CREATE TABLE IF NOT EXISTS priority_repos (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    owner            TEXT NOT NULL,
    repo             TEXT,
    full_name        TEXT NOT NULL UNIQUE,
    added_at         TEXT NOT NULL DEFAULT (datetime('now')),
    is_high_priority INTEGER NOT NULL DEFAULT 0,
    is_org           INTEGER NOT NULL DEFAULT 0,
    is_small_target  INTEGER NOT NULL DEFAULT 0,
    is_user_added    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS pulls (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_full_name    TEXT NOT NULL,
    number            INTEGER NOT NULL,
    title             TEXT NOT NULL,
    body              TEXT,
    html_url          TEXT NOT NULL,
    head_sha          TEXT,
    base_sha          TEXT,
    base_ref          TEXT,
    author            TEXT,
    state             TEXT NOT NULL DEFAULT 'open',
    labels            TEXT NOT NULL DEFAULT '[]',
    head_label        TEXT,
    is_priority       INTEGER NOT NULL DEFAULT 0,
    ingested_via      TEXT NOT NULL DEFAULT 'scan',
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at        TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (repo_full_name, number)
);

CREATE TABLE IF NOT EXISTS pr_reviews (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    pull_id          INTEGER NOT NULL REFERENCES pulls(id) ON DELETE CASCADE,
    status           TEXT NOT NULL DEFAULT 'reviewing',
    review_markdown  TEXT,
    posted_to_github INTEGER NOT NULL DEFAULT 0,
    github_review_id INTEGER,
    error_message    TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_pulls_state ON pulls(state);
CREATE INDEX IF NOT EXISTS idx_pulls_updated_at ON pulls(updated_at);
CREATE INDEX IF NOT EXISTS idx_pr_reviews_pull_id ON pr_reviews(pull_id);

CREATE TABLE IF NOT EXISTS general_repos (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    owner            TEXT NOT NULL,
    repo             TEXT,
    full_name        TEXT NOT NULL UNIQUE,
    added_at         TEXT NOT NULL DEFAULT (datetime('now')),
    is_user_added    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version          TEXT PRIMARY KEY,
    applied_at       TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS issue_eligibility (
    github_id               INTEGER PRIMARY KEY,
    status                  TEXT NOT NULL,
    reason_codes            TEXT NOT NULL DEFAULT '[]',
    evidence                TEXT NOT NULL DEFAULT '{}',
    state_fingerprint       TEXT NOT NULL,
    verified_at             TEXT NOT NULL,
    expires_at              TEXT NOT NULL,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    github_updated_at       TEXT,
    prepared_claim_comment  TEXT,
    rest_etag               TEXT,
    rest_last_modified      TEXT,
    last_notified_fingerprint TEXT
);

CREATE TABLE IF NOT EXISTS eligibility_events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    github_id           INTEGER NOT NULL,
    event_type          TEXT NOT NULL,
    status              TEXT NOT NULL,
    reason_codes        TEXT NOT NULL DEFAULT '[]',
    state_fingerprint   TEXT NOT NULL,
    evidence            TEXT NOT NULL DEFAULT '{}',
    source              TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    channel             TEXT
);

CREATE INDEX IF NOT EXISTS idx_issue_eligibility_status_expires ON issue_eligibility(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_eligibility_events_github_id_created ON eligibility_events(github_id, created_at);
CREATE INDEX IF NOT EXISTS idx_eligibility_events_fingerprint
    ON eligibility_events(github_id, state_fingerprint, event_type, channel);

INSERT OR IGNORE INTO daemon_state (id) VALUES (1);
INSERT OR IGNORE INTO user_preferences (id) VALUES (1);
