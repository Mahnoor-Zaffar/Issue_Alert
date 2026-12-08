import { useState, useCallback, useEffect } from "react";
import { setDifficulty, setBookmark, dismissIssue, setClaimed, triggerTriage } from "../api";

async function dismissRepo(repo) {
  const res = await fetch("/api/issues/dismiss-repo", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ repo_full_name: repo }),
  });
  return res.json();
}
import { githubAge, timeAgo } from "../utils";

const DIFFICULTY_LABELS = { easy: "Easy", medium: "Medium", hard: "Hard" };
const STATUS_LABELS = {
  notified: "Notified",
  extracting: "Extracting",
  triaging: "Triaging",
  complete: "Complete",
  error: "Error",
};

export default function IssueCard({ issue, onTriageClick, showToast, onDismiss, selectMode, selected, onToggleSelect }) {
  const [saving, setSaving] = useState(false);
  const [triaging, setTriaging] = useState(false);
  const [queued, setQueued] = useState(false);

  const handleTriage = useCallback(async (e) => {
    e.stopPropagation();
    if (queued) return;
    setTriaging(true);
    try {
      const data = await triggerTriage(issue.id);
      setQueued(true);
      showToast?.(data?.message || "Triage queued", "success");
    } catch {
      showToast?.("Failed to queue triage", "error");
    }
    setTriaging(false);
  }, [issue.id, queued, showToast]);

  const handleCycleDifficulty = useCallback(
    async (e) => {
      e.stopPropagation();
      const order = ["easy", "medium", "hard"];
      const next = order[(order.indexOf(issue.difficulty) + 1) % order.length];
      try {
        await setDifficulty(issue.id, next);
        showToast?.("Difficulty updated", "success");
      } catch {
        showToast?.("Failed to update difficulty", "error");
      }
    },
    [issue.id, issue.difficulty, showToast]
  );

  const handleBookmark = useCallback(
    async (e) => {
      e.stopPropagation();
      setSaving(true);
      try {
        await setBookmark(issue.id, !issue.bookmarked);
        showToast?.(issue.bookmarked ? "Bookmark removed" : "Bookmarked", "success");
      } catch {
        showToast?.("Failed to bookmark", "error");
      }
      setSaving(false);
    },
    [issue.id, issue.bookmarked, showToast]
  );

  const handleClaim = useCallback(
    async (e) => {
      e.stopPropagation();
      try {
        const updated = await setClaimed(issue.id, !issue.claimed);
        if (updated && updated.claimed !== undefined) {
          issue.claimed = updated.claimed;
        }
        showToast?.(issue.claimed ? "Unclaimed" : "Claimed", "success");
      } catch {
        showToast?.("Failed to update claim", "error");
      }
    },
    [issue.id, issue.claimed, showToast]
  );

  const handleDismiss = useCallback(
    async (e) => {
      e.stopPropagation();
      try {
        await dismissIssue(issue.id);
        onDismiss?.(issue);
      } catch {
        showToast?.("Failed to dismiss", "error");
      }
    },
    [issue.id, onDismiss, showToast]
  );

  useEffect(() => {
    if (issue.status !== "pending") setQueued(false);
  }, [issue.status]);

  const [bodyExpanded, setBodyExpanded] = useState(false);
  const bodyLong = issue.body && issue.body.length > 120;
  const labels = (Array.isArray(issue.labels) ? issue.labels : []).slice(0, 3);
  const hasPR = !!issue.triage?.pr_url;

  return (
    <article className="group relative rounded-lg border border-hairline bg-surface-1 px-4 py-3.5 transition-colors hover:border-hairline-strong">
      {selectMode && (
        <input
          type="checkbox"
          checked={!!selected}
          onChange={() => onToggleSelect(issue.id)}
          onClick={(e) => e.stopPropagation()}
          aria-label={`Select ${issue.title}`}
          className="absolute left-1.5 top-4 accent-primary w-[14px] h-[14px] cursor-pointer"
        />
      )}

      <div className={selectMode ? "pl-4" : ""}>
        {/* Meta */}
        <div className="flex items-center gap-1.5 text-[11px] text-ink-tertiary mb-1.5 min-w-0">
          <span className="truncate text-ink-subtle">{issue.repo_full_name}</span>
          {issue.number != null && (
            <>
              <span aria-hidden>·</span>
              <span className="shrink-0 tabular-nums">#{issue.number}</span>
            </>
          )}
          <span aria-hidden>·</span>
          <span className="shrink-0">{timeAgo(githubAge(issue))}</span>
          {issue.is_priority && (
            <span className="shrink-0 inline-flex items-center gap-1 text-ink-tertiary">
              <span aria-hidden>·</span> priority
            </span>
          )}
          {issue.is_bounty && (
            <span className="shrink-0 text-success">
              <span aria-hidden className="text-ink-tertiary">· </span>
              {issue.bounty_amount ? `$${issue.bounty_amount.toLocaleString()}` : "bounty"}
            </span>
          )}
          <button
            onClick={async (e) => {
              e.stopPropagation();
              const res = await dismissRepo(issue.repo_full_name);
              showToast?.(res?.message || `Dismissed ${issue.repo_full_name}`, "success");
            }}
            className="ml-auto shrink-0 text-[10.5px] text-ink-tertiary opacity-0 group-hover:opacity-100 hover:text-error transition-all bg-transparent border-none cursor-pointer"
            title="Dismiss all issues from this repo"
          >
            dismiss repo
          </button>
        </div>

        {/* Title */}
        <h3 className="text-[14px] font-medium leading-snug tracking-[-0.01em]">
          <a
            href={issue.html_url}
            target="_blank"
            rel="noopener"
            className="text-ink hover:underline decoration-hairline-strong underline-offset-2"
          >
            {issue.title}
          </a>
        </h3>

        {/* Excerpt */}
        {issue.body && (
          <div>
            <p className={`mt-1 text-[12px] text-ink-subtle leading-relaxed ${bodyExpanded ? "" : "line-clamp-1"}`}>
              {issue.body}
            </p>
            {bodyLong && (
              <button
                onClick={(e) => { e.stopPropagation(); setBodyExpanded((v) => !v); }}
                className="mt-0.5 text-[11px] text-ink-tertiary hover:text-ink-muted transition-colors bg-transparent border-none cursor-pointer"
              >
                {bodyExpanded ? "less" : "more"}
              </button>
            )}
          </div>
        )}

        {/* Footer: labels + state + actions */}
        <div className="flex items-center gap-2 mt-2.5 min-h-[22px]">
          <div className="flex items-center gap-1.5 flex-wrap min-w-0">
            {issue.language && <span className="text-[10.5px] text-ink-tertiary">{issue.language}</span>}
            {issue.repo_stars > 0 && (
              <span className="text-[10.5px] text-ink-tertiary tabular-nums">
                ★ {issue.repo_stars >= 1000 ? `${(issue.repo_stars / 1000).toFixed(1)}k` : issue.repo_stars}
              </span>
            )}
            {labels.map((lbl) => (
              <span key={lbl} className="text-[10.5px] text-ink-subtle border border-hairline rounded px-1.5 py-[1px]">
                {lbl}
              </span>
            ))}
            {issue.claimed && <span className="text-[10.5px] text-warning">Claimed</span>}
            {hasPR && <span className="text-[10.5px] text-ink-tertiary">PR open</span>}
            {issue.difficulty && (
              <button
                onClick={handleCycleDifficulty}
                title="Click to cycle difficulty"
                className="text-[10.5px] text-ink-tertiary hover:text-ink-muted transition-colors bg-transparent border-none cursor-pointer"
              >
                {DIFFICULTY_LABELS[issue.difficulty]}
              </button>
            )}
            {issue.status !== "pending" && STATUS_LABELS[issue.status] && (
              <span className={`text-[10.5px] ${issue.status === "error" ? "text-error" : issue.status === "complete" ? "text-success" : "text-ink-tertiary"}`}>
                {STATUS_LABELS[issue.status]}
              </span>
            )}
          </div>

          <div className="ml-auto flex items-center gap-0.5 opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 transition-opacity">
            <button
              onClick={handleBookmark}
              disabled={saving}
              className={`text-[11.5px] px-2 py-[3px] rounded transition-colors bg-transparent border-none cursor-pointer ${issue.bookmarked ? "text-warning" : "text-ink-tertiary hover:text-ink"}`}
            >
              {issue.bookmarked ? "Saved" : "Save"}
            </button>

            <button
              onClick={handleClaim}
              className={`text-[11.5px] px-2 py-[3px] rounded transition-colors bg-transparent border-none cursor-pointer ${issue.claimed ? "text-warning" : "text-ink-tertiary hover:text-ink"}`}
            >
              {issue.claimed ? "Claimed" : "Claim"}
            </button>

            {issue.status === "pending" && !queued && (
              <button
                onClick={handleTriage}
                disabled={triaging}
                className="text-[11.5px] px-2 py-[3px] rounded text-ink-muted hover:text-ink transition-colors bg-transparent border-none cursor-pointer disabled:opacity-40"
              >
                {triaging ? "…" : "Triage"}
              </button>
            )}
            {issue.status === "pending" && queued && (
              <span className="text-[11.5px] px-2 py-[3px] text-success">Queued</span>
            )}

            {issue.status === "complete" && issue.triage && issue.report_requested && (
              <button
                onClick={(e) => { e.stopPropagation(); onTriageClick?.(issue); }}
                className="text-[11.5px] px-2 py-[3px] rounded text-ink-muted hover:text-ink transition-colors bg-transparent border-none cursor-pointer"
              >
                Report
              </button>
            )}
            {issue.status === "complete" && !issue.report_requested && (
              <button
                onClick={handleTriage}
                disabled={triaging}
                className="text-[11.5px] px-2 py-[3px] rounded text-ink-muted hover:text-ink transition-colors bg-transparent border-none cursor-pointer disabled:opacity-40"
              >
                {triaging ? "…" : "Get report"}
              </button>
            )}
            {issue.status === "error" && (
              <button
                onClick={(e) => { e.stopPropagation(); onTriageClick?.(issue); }}
                className="text-[11.5px] px-2 py-[3px] rounded text-error/90 hover:text-error transition-colors bg-transparent border-none cursor-pointer"
              >
                Error
              </button>
            )}
            {(issue.status === "extracting" || issue.status === "triaging") && (
              <span className="text-[11.5px] px-2 py-[3px] text-ink-tertiary">
                {issue.status === "extracting" ? "Extracting…" : "Triaging…"}
              </span>
            )}
            {issue.triage && issue.report_requested && (
              <button
                onClick={(e) => { e.stopPropagation(); onTriageClick?.(issue, true); }}
                className="text-[11.5px] px-2 py-[3px] rounded text-ink-tertiary hover:text-ink transition-colors bg-transparent border-none cursor-pointer"
              >
                Retriage
              </button>
            )}

            <button
              onClick={handleDismiss}
              className="w-[22px] h-[22px] flex items-center justify-center rounded text-ink-tertiary hover:text-error transition-colors bg-transparent border-none cursor-pointer text-[12px]"
              title="Dismiss"
            >
              ✕
            </button>
          </div>
        </div>
      </div>
    </article>
  );
}
