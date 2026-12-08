import { useState, useEffect, useCallback, useRef } from "react";
import {
  fetchPreferences,
  savePreferences,
  fetchPriorityRepos,
  addPriorityRepo,
  removePriorityRepo,
  fetchGeneralRepos,
  addGeneralRepo,
  removeGeneralRepo,
  fetchRateLimit,
  fetchDaemonLog,
} from "../api";

export default function Sidebar({ stats, connected, onPollNow, onRefresh, showToast }) {
  const [polling, setPolling] = useState(false);
  const [prefs, setPrefs] = useState(null);
  const [priorityRepos, setPriorityRepos] = useState([]);
  const [repoInput, setRepoInput] = useState("");
  const [generalRepos, setGeneralRepos] = useState([]);
  const [generalInput, setGeneralInput] = useState("");
  const [rateLimit, setRateLimit] = useState(null);
  const [logLines, setLogLines] = useState([]);
  const [logExpanded, setLogExpanded] = useState(false);
  const logRef = useRef(null);

  useEffect(() => {
    fetchPreferences().then(setPrefs).catch(() => {});
    fetchPriorityRepos().then((d) => setPriorityRepos(d.repos || [])).catch(() => {});
    fetchGeneralRepos().then((d) => setGeneralRepos(d.repos || [])).catch(() => {});
    const loadRL = () => fetchRateLimit().then(setRateLimit).catch(() => {});
    loadRL();
    const iv = setInterval(loadRL, 30000);
    return () => clearInterval(iv);
  }, []);

  useEffect(() => {
    const load = () => fetchDaemonLog(40).then((d) => setLogLines(d.lines || [])).catch(() => {});
    load();
    const iv = setInterval(load, 4000);
    return () => clearInterval(iv);
  }, []);

  useEffect(() => {
    if (logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [logLines, logExpanded]);

  const handlePollNow = useCallback(async () => {
    setPolling(true);
    try {
      await onPollNow();
    } finally {
      setPolling(false);
    }
  }, [onPollNow]);

  const handleSavePrefs = useCallback(async () => {
    if (!prefs) return;
    try {
      await savePreferences(prefs);
      showToast("Preferences saved", "success");
    } catch {
      showToast("Failed to save preferences", "error");
    }
  }, [prefs, showToast]);

  const handleAddRepo = useCallback(async () => {
    const name = repoInput.trim();
    if (!name) return;
    try {
      const result = await addPriorityRepo(name);
      setPriorityRepos((prev) => [...prev, result]);
      setRepoInput("");
      showToast(`Added ${name}`, "success");
    } catch {
      showToast("Failed to add repo", "error");
    }
  }, [repoInput, showToast]);

  const handleRemoveRepo = useCallback(async (id) => {
    try {
      await removePriorityRepo(id);
      setPriorityRepos((prev) => prev.filter((r) => r.id !== id));
    } catch {
      showToast("Failed to remove repo", "error");
    }
  }, [showToast]);

  const handleAddGeneral = useCallback(async () => {
    const name = generalInput.trim();
    if (!name) return;
    try {
      const result = await addGeneralRepo(name);
      setGeneralRepos((prev) => [...prev, result]);
      setGeneralInput("");
      showToast(`Added ${name} to feed`, "success");
    } catch {
      showToast("Failed to add repo", "error");
    }
  }, [generalInput, showToast]);

  const handleRemoveGeneral = useCallback(async (id) => {
    try {
      await removeGeneralRepo(id);
      setGeneralRepos((prev) => prev.filter((r) => r.id !== id));
    } catch {
      showToast("Failed to remove repo", "error");
    }
  }, [showToast]);

  const ratePool = rateLimit?.pools?.graphql || rateLimit?.pools?.core || null;
  const remaining = ratePool?.remaining ?? rateLimit?.remaining;
  const rateLimitTotal = ratePool?.limit ?? 5000;
  const ratePct = remaining != null ? Math.round((remaining / rateLimitTotal) * 100) : null;

  return (
    <aside className="w-[244px] shrink-0 h-screen sticky top-0 flex flex-col px-5 py-6 border-r border-hairline overflow-y-auto gap-5">
      {/* Brand */}
      <div className="flex items-center gap-2.5">
        <span className="w-7 h-7 rounded-md bg-surface-2 text-ink-subtle flex items-center justify-center shrink-0">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor">
            <path d="M12 0C5.37 0 0 5.37 0 12c0 5.31 3.435 9.795 8.205 11.385.6.105.825-.255.825-.57 0-.285-.015-1.23-.015-2.235-3.015.555-3.795-.735-4.035-1.41-.135-.345-.72-1.41-1.23-1.695-.42-.225-1.02-.78-.015-.795.945-.015 1.62.87 1.845 1.23 1.08 1.815 2.805 1.305 3.495.99.105-.78.42-1.305.765-1.605-2.67-.3-5.46-1.335-5.46-5.925 0-1.305.465-2.385 1.23-3.225-.12-.3-.54-1.53.12-3.18 0 0 1.005-.315 3.3 1.23.96-.27 1.98-.405 3-.405s2.04.135 3 .405c2.295-1.56 3.3-1.23 3.3-1.23.66 1.65.24 2.88.12 3.18.765.84 1.23 1.905 1.23 3.225 0 4.605-2.805 5.625-5.475 5.925.435.375.81 1.095.81 2.22 0 1.605-.015 2.895-.015 3.3 0 .315.225.69.825.57A12.02 12.02 0 0024 12c0-6.63-5.37-12-12-12z"/>
          </svg>
        </span>
        <div className="min-w-0">
          <div className="text-[13px] font-semibold tracking-[-0.01em] leading-none">Issue Console</div>
          <div className="text-[10.5px] text-ink-tertiary mt-[4px]">triage · watch</div>
        </div>
      </div>

      {/* Actions */}
      <div className="flex gap-2">
        <button
          onClick={handlePollNow}
          disabled={polling}
          className="btn-solid flex-1 text-[12px] px-3 py-[7px] rounded-md"
        >
          {polling ? "Polling…" : "Poll now"}
        </button>
        <button
          onClick={onRefresh}
          className="btn-quiet text-[12px] px-3 py-[7px] rounded-md"
        >
          Refresh
        </button>
      </div>

      {/* Stats */}
      <div className="rounded-md border border-hairline grid grid-cols-3 divide-x divide-hairline">
        <StatCell label="Total" value={stats?.total ?? 0} />
        <StatCell label="Triaged" value={stats?.complete ?? 0} />
        <StatCell label="Pending" value={stats?.pending ?? 0} />
      </div>

      {/* Connection */}
      <div className="flex items-center gap-2 text-[11px] text-ink-subtle">
        <span className={`w-[6px] h-[6px] rounded-full ${connected ? "bg-success live-dot" : "bg-error"}`} />
        {connected ? "Daemon connected" : "Daemon disconnected"}
      </div>

      {/* API rate */}
      {(rateLimit && remaining != null) && (
        <div>
          <div className="flex items-center justify-between mb-1.5">
            <span className="text-[10.5px] uppercase tracking-[0.08em] text-ink-tertiary">API rate</span>
            <span className={`text-[11px] tabular-nums ${ratePct <= 20 ? "text-error" : "text-ink-subtle"}`}>
              {remaining}<span className="text-ink-tertiary">/{rateLimitTotal}</span>
            </span>
          </div>
          <div className="h-[3px] rounded-full bg-surface-3 overflow-hidden">
            <div
              className={`h-full rounded-full transition-all duration-500 ${ratePct > 20 ? "bg-primary" : "bg-error"}`}
              style={{ width: `${ratePct}%` }}
            />
          </div>
          {stats?.last_poll_message && (
            <div className="mt-2 text-[10.5px] text-ink-tertiary leading-snug line-clamp-2">
              {stats.last_poll_message}
              {stats?.last_poll_fetched != null && (
                <span> · {stats.last_poll_fetched} fetched{stats.last_poll_new ? `, ${stats.last_poll_new} new` : ""}</span>
              )}
            </div>
          )}
        </div>
      )}

      <div className="mt-auto flex flex-col gap-1.5">
        {/* Daemon log */}
        <details className="group">
          <Summary label="Daemon log" meta={logLines.length} />
          <div className="mt-1.5">
            <button
              onClick={() => setLogExpanded((v) => !v)}
              className="text-[10.5px] text-ink-tertiary hover:text-ink-muted transition-colors bg-transparent border-none cursor-pointer px-1"
            >
              {logExpanded ? "Hide output" : "Show output"}
            </button>
            {logExpanded && (
              <div ref={logRef} className="mt-1.5 max-h-[180px] overflow-y-auto rounded-md border border-hairline px-2.5 py-2 text-[10px] text-ink-subtle leading-[1.6] font-mono bg-surface-1/40">
                {logLines.length === 0 ? (
                  <span className="text-ink-tertiary">Awaiting daemon activity…</span>
                ) : (
                  logLines.map((line, i) => (
                    <div key={i} className="truncate hover:text-ink-muted transition-colors">
                      {line}
                    </div>
                  ))
                )}
              </div>
            )}
          </div>
        </details>

        {/* Priority repos */}
        <details className="group">
          <Summary label="Priority repos" meta={priorityRepos.length} />
          <div className="mt-2 space-y-1.5">
            <div className="flex gap-1.5">
              <input
                value={repoInput}
                onChange={(e) => setRepoInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleAddRepo()}
                placeholder="owner/repo"
                className="flex-1 min-w-0 bg-surface-1 border border-hairline rounded-md px-2 py-[5px] text-[11px] text-ink outline-none focus:border-hairline-strong placeholder:text-ink-tertiary"
              />
              <button onClick={handleAddRepo} className="btn-quiet shrink-0 w-[26px] rounded-md text-[13px] leading-none">
                +
              </button>
            </div>
            <div className="max-h-[120px] overflow-y-auto space-y-[3px]">
              {priorityRepos.length === 0 ? (
                <span className="text-[11px] text-ink-tertiary">None</span>
              ) : (
                priorityRepos.map((r) => (
                  <RepoRow key={r.id} name={r.full_name} onRemove={() => handleRemoveRepo(r.id)} />
                ))
              )}
            </div>
          </div>
        </details>

        {/* Feed repos */}
        <details className="group">
          <Summary label="Feed repos" meta={generalRepos.length} />
          <div className="mt-2 space-y-1.5">
            <div className="flex gap-1.5">
              <input
                value={generalInput}
                onChange={(e) => setGeneralInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleAddGeneral()}
                placeholder="owner/repo"
                className="flex-1 min-w-0 bg-surface-1 border border-hairline rounded-md px-2 py-[5px] text-[11px] text-ink outline-none focus:border-hairline-strong placeholder:text-ink-tertiary"
              />
              <button onClick={handleAddGeneral} className="btn-quiet shrink-0 w-[26px] rounded-md text-[13px] leading-none">
                +
              </button>
            </div>
            <div className="max-h-[140px] overflow-y-auto space-y-[3px]">
              {generalRepos.length === 0 ? (
                <span className="text-[11px] text-ink-tertiary">None</span>
              ) : (
                generalRepos.map((r) => (
                  <RepoRow key={r.id} name={r.full_name} onRemove={() => handleRemoveGeneral(r.id)} />
                ))
              )}
            </div>
          </div>
        </details>

        {/* Preferences */}
        <details className="group">
          <Summary label="Preferences" />
          <div className="mt-2 space-y-2">
            <label className="block text-[11px] text-ink-subtle">
              Languages
              <input
                value={prefs?.languages?.join(",") || ""}
                onChange={(e) => setPrefs((p) => ({ ...p, languages: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) }))}
                className="mt-1 w-full bg-surface-1 border border-hairline rounded-md px-2 py-[5px] text-[11px] text-ink outline-none focus:border-hairline-strong"
              />
            </label>
            <label className="block text-[11px] text-ink-subtle">
              Labels
              <input
                value={prefs?.labels?.join(",") || ""}
                onChange={(e) => setPrefs((p) => ({ ...p, labels: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) }))}
                className="mt-1 w-full bg-surface-1 border border-hairline rounded-md px-2 py-[5px] text-[11px] text-ink outline-none focus:border-hairline-strong"
              />
            </label>
            <label className="flex items-center gap-1.5 text-[11px] text-ink-subtle cursor-pointer">
              <input
                type="checkbox"
                checked={prefs?.show_dismissed ?? false}
                onChange={(e) => setPrefs((p) => ({ ...p, show_dismissed: e.target.checked }))}
                className="accent-primary"
              />
              Show dismissed
            </label>
            <button onClick={handleSavePrefs} className="btn-quiet w-full text-[11.5px] px-3 py-[6px] rounded-md">
              Save preferences
            </button>
          </div>
        </details>
      </div>
    </aside>
  );
}

function Summary({ label, meta }) {
  return (
    <summary className="flex items-center justify-between cursor-pointer text-[11.5px] text-ink-subtle hover:text-ink px-1 py-1 select-none transition-colors">
      <span>{label}</span>
      <span className="flex items-center gap-1.5">
        {meta != null && <span className="text-[10.5px] text-ink-tertiary tabular-nums">{meta}</span>}
        <svg width="9" height="9" viewBox="0 0 12 12" className="text-ink-tertiary transition-transform group-open:rotate-180">
          <path d="M3 5l3 3 3-3" stroke="currentColor" strokeWidth="1.5" fill="none" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </span>
    </summary>
  );
}

function RepoRow({ name, onRemove }) {
  return (
    <div className="flex items-center justify-between gap-2 text-[11px] text-ink-subtle">
      <span className="truncate">{name}</span>
      <button
        onClick={onRemove}
        className="shrink-0 text-ink-tertiary hover:text-error transition-colors bg-transparent border-none cursor-pointer text-[11px] leading-none px-[2px]"
        title={`Remove ${name}`}
      >
        ✕
      </button>
    </div>
  );
}

function StatCell({ label, value }) {
  return (
    <div className="px-2 py-2.5 text-center">
      <div className="text-[15px] font-medium tracking-[-0.02em] leading-none tabular-nums text-ink">
        {value ?? 0}
      </div>
      <div className="text-[9.5px] text-ink-tertiary uppercase tracking-[0.06em] mt-[5px]">
        {label}
      </div>
    </div>
  );
}
