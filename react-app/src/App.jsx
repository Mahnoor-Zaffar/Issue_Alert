import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import Sidebar from "./components/Sidebar";
import IssueCard from "./components/IssueCard";
import TriagePanel from "./components/TriagePanel";
import Toast from "./components/Toast";
import BountyPopup from "./components/BountyPopup";
import { useSSE } from "./useSSE";
import { usePaginatedIssues, PAGE_SIZE } from "./usePaginatedIssues";
import { fetchIssue, fetchIssues, fetchStats, fetchStatsHistory, triggerPoll, setBookmark, dismissIssue, fetchTopPicks, fetchResume } from "./api";
import { githubAge } from "./utils";

const DIFFICULTY_OPTIONS = [
  { value: "", label: "All difficulties" },
  { value: "easy", label: "Easy" },
  { value: "medium", label: "Medium" },
  { value: "hard", label: "Hard" },
];

const STATUS_OPTIONS = [
  { value: "", label: "All statuses" },
  { value: "complete", label: "Complete" },
  { value: "triaging", label: "Triaging" },
  { value: "extracting", label: "Extracting" },
  { value: "error", label: "Error" },
  { value: "pending", label: "Pending" },
];

const LABEL_OPTIONS = [
  { value: "", label: "All labels" },
  { value: "help wanted", label: "help wanted" },
  { value: "good first issue", label: "good first issue" },
  { value: "open source", label: "open source" },
];

const LANG_OPTIONS = [
  { value: "", label: "All languages" },
  { value: "javascript", label: "JavaScript" },
  { value: "typescript", label: "TypeScript" },
  { value: "python", label: "Python" },
];

const SORT_OPTIONS = [
  { value: "newest", label: "Newest" },
  { value: "oldest", label: "Oldest" },
  { value: "stars_desc", label: "Most Stars" },
  { value: "stars_asc", label: "Least Stars" },
  { value: "repo", label: "Repo A-Z" },
  { value: "saved", label: "Similar to Saved" },
];

function readFilters() {
  const p = new URLSearchParams(location.search);
  return {
    filterLang: p.get("lang") || "",
    filterStatus: p.get("status") || "",
    filterDiff: p.get("diff") || "",
    filterLabel: p.get("label") || "",
    filterSaved: p.get("saved") === "1",
    filterPriority: p.get("priority") === "1",
    filterClaimed: p.get("claimed") === "1",
    filterBounty: p.get("bounty") === "1",
    searchQuery: p.get("q") || "",
    sortBy: p.get("sort") || "newest",
  };
}

function writeFilters(filters) {
  const p = new URLSearchParams();
  if (filters.filterLang) p.set("lang", filters.filterLang);
  if (filters.filterStatus) p.set("status", filters.filterStatus);
  if (filters.filterDiff) p.set("diff", filters.filterDiff);
  if (filters.filterLabel) p.set("label", filters.filterLabel);
  if (filters.filterSaved) p.set("saved", "1");
  if (filters.filterPriority) p.set("priority", "1");
  if (filters.filterClaimed) p.set("claimed", "1");
  if (filters.filterBounty) p.set("bounty", "1");
  if (filters.searchQuery) p.set("q", filters.searchQuery);
  if (filters.sortBy && filters.sortBy !== "newest") p.set("sort", filters.sortBy);
  const q = p.toString();
  const url = q ? `?${q}` : location.pathname;
  history.replaceState(null, "", url);
}

function sortIssues(list, sortBy) {
  const sorted = [...list];
  switch (sortBy) {
    case "oldest":
      sorted.sort((a, b) => new Date(githubAge(a)) - new Date(githubAge(b)));
      break;
    case "stars_desc":
      sorted.sort((a, b) => (b.repo_stars || 0) - (a.repo_stars || 0));
      break;
    case "stars_asc":
      sorted.sort((a, b) => (a.repo_stars || 0) - (b.repo_stars || 0));
      break;
    case "repo":
      sorted.sort((a, b) => (a.repo_full_name || "").localeCompare(b.repo_full_name || ""));
      break;
    default:
      sorted.sort((a, b) => new Date(githubAge(b)) - new Date(githubAge(a)));
  }
  return sorted;
}

function ToggleChip({ checked, onChange, label, live = false }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      onClick={() => onChange(!checked)}
      className={`cursor-pointer select-none shrink-0 inline-flex items-center gap-[6px] text-xs px-2.5 py-[6px] rounded-md border transition-colors ${
        checked
          ? "text-ink border-hairline-strong bg-surface-2"
          : "text-ink-subtle border-transparent hover:text-ink hover:bg-surface-2"
      }`}
    >
      <span
        className={`w-[5px] h-[5px] rounded-full transition-colors ${
          checked ? (live ? "bg-success live-dot" : "bg-primary") : "bg-ink-tertiary"
        }`}
      />
      {label}
    </button>
  );
}

export default function App() {
  const initial = readFilters();
  const [issues, setIssues] = useState([]);
  const [priorityIssues, setPriorityIssues] = useState([]);
  const [stats, setStats] = useState(null);
  const [statsHistory, setStatsHistory] = useState([]);
  const [connected, setConnected] = useState(false);
  const [panelIssue, setPanelIssue] = useState(null);
  const [toast, setToast] = useState({ message: "", type: "info", action: null });

  const [filterLang, setFilterLang] = useState(initial.filterLang);
  const [filterStatus, setFilterStatus] = useState(initial.filterStatus);
  const [filterDiff, setFilterDiff] = useState(initial.filterDiff);
  const [filterLabel, setFilterLabel] = useState(initial.filterLabel);
  const [filterSaved, setFilterSaved] = useState(initial.filterSaved);
  const [filterClaimed, setFilterClaimed] = useState(initial.filterClaimed);
  const [filterBounty, setFilterBounty] = useState(initial.filterBounty);
  const [autoRefresh, setAutoRefresh] = useState(() => {
    try {
      const saved = localStorage.getItem("liveFeed");
      return saved === null ? true : saved === "1";
    } catch {
      return true;
    }
  });
  const [desktopNotif, setDesktopNotif] = useState(false);
  const [filterPriority, setFilterPriority] = useState(initial.filterPriority);
  const [searchQuery, setSearchQuery] = useState(initial.searchQuery);
  const [sortBy, setSortBy] = useState(initial.sortBy);
  const [topPicks, setTopPicks] = useState([]);
  const [resumeMd, setResumeMd] = useState("");
  const [showResume, setShowResume] = useState(false);
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [bountyPopups, setBountyPopups] = useState([]);
  const [selectMode, setSelectMode] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [savedSearches, setSavedSearches] = useState(() => {
    try { return JSON.parse(localStorage.getItem("savedSearches") || "[]"); } catch { return []; }
  });

  const knownIds = useRef(new Set());

  const showToast = useCallback((message, type = "info", action = null) => {
    setToast({ message, type, action });
  }, []);

  const requestNotifPerm = useCallback(async () => {
    if (!("Notification" in window)) { showToast("Desktop notifications not supported", "error"); return; }
    const perm = await Notification.requestPermission();
    if (perm === "granted") { setDesktopNotif(true); showToast("Notifications enabled", "success"); }
    else { showToast("Notification permission denied", "error"); }
  }, [showToast]);

  const sendDesktopNotif = useCallback((title, body, url) => {
    if (!desktopNotif || !("Notification" in window) || Notification.permission !== "granted") return;
    try {
      const n = new Notification(title, { body, icon: "/favicon.ico" });
      if (url) n.onclick = () => window.open(url, "_blank");
    } catch {}
  }, [desktopNotif]);

  const handleExportMarkdown = useCallback(async () => {
    try {
      const data = await fetchIssues({ bookmarked_only: "true", limit: 200 });
      const items = data.issues || [];
      if (!items.length) { showToast("No bookmarked issues to export", "error"); return; }
      let md = `# Saved Issues (${new Date().toISOString().slice(0, 10)})\n\n`;
      for (const issue of items) {
        md += `- [${issue.title}](${issue.html_url}) — ${issue.repo_full_name}`;
        if (issue.language) md += ` (${issue.language})`;
        if (issue.difficulty) md += ` [${issue.difficulty}]`;
        md += "\n";
      }
      const blob = new Blob([md], { type: "text/markdown" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `saved-issues-${Date.now()}.md`;
      a.click();
      URL.revokeObjectURL(a.href);
      showToast("Exported as markdown", "success");
    } catch { showToast("Export failed", "error"); }
  }, [showToast]);

  const handleSaveSearch = useCallback(() => {
    const name = prompt("Name this search preset:");
    if (!name) return;
    const preset = {
      name,
      filterLang, filterStatus, filterDiff, filterLabel,
      filterSaved, filterPriority, filterClaimed, filterBounty, searchQuery, sortBy,
    };
    const updated = [...savedSearches, preset];
    setSavedSearches(updated);
    localStorage.setItem("savedSearches", JSON.stringify(updated));
    showToast(`Saved "${name}"`, "success");
  }, [filterLang, filterStatus, filterDiff, filterLabel, filterSaved, filterPriority, filterClaimed, filterBounty, searchQuery, sortBy, savedSearches, showToast]);

  const handleLoadSearch = useCallback((preset) => {
    setFilterLang(preset.filterLang || "");
    setFilterStatus(preset.filterStatus || "");
    setFilterDiff(preset.filterDiff || "");
    setFilterLabel(preset.filterLabel || "");
    setFilterSaved(preset.filterSaved || false);
    setFilterPriority(preset.filterPriority || false);
    setFilterClaimed(preset.filterClaimed || false);
    setFilterBounty(preset.filterBounty || false);
    setSearchQuery(preset.searchQuery || "");
    setSortBy(preset.sortBy || "newest");
    showToast(`Loaded "${preset.name}"`, "success");
  }, [showToast]);

  const handleDeleteSearch = useCallback((idx) => {
    const updated = savedSearches.filter((_, i) => i !== idx);
    setSavedSearches(updated);
    localStorage.setItem("savedSearches", JSON.stringify(updated));
  }, [savedSearches]);

  const handleBatchTriage = useCallback(async () => {
    const ids = [...selectedIds];
    if (!ids.length) { showToast("No issues selected", "error"); return; }
    try {
      const res = await fetch("/api/issues/batch-triage", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      });
      const data = await res.json();
      showToast(data?.message || `${ids.length} queued`, "success");
      setSelectedIds(new Set());
      setSelectMode(false);
    } catch { showToast("Batch triage failed", "error"); }
  }, [selectedIds, showToast]);

  const toggleSelect = useCallback((id) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }, []);

  useEffect(() => {
    writeFilters({ filterLang, filterStatus, filterDiff, filterLabel, filterSaved, filterPriority, filterClaimed, filterBounty, searchQuery, sortBy });
  }, [filterLang, filterStatus, filterDiff, filterLabel, filterSaved, filterPriority, filterClaimed, filterBounty, searchQuery, sortBy]);

  const {
    data: priorityData,
    issues: priorityPageIssues,
    page: priorityPage,
    setPage: setPriorityPage,
    hasNextPage: priorityHasNextPage,
    isFetchingPage: priorityFetchingPage,
    refetch: refetchPriority,
  } = usePaginatedIssues({
    filterLang,
    filterStatus,
    filterDiff,
    filterLabel,
    filterSaved,
    filterClaimed,
    filterBounty,
  }, true);

  const {
    data: generalData,
    issues: generalPageIssues,
    page: generalPage,
    setPage: setGeneralPage,
    hasNextPage: generalHasNextPage,
    isFetchingPage: generalFetchingPage,
    refetch: refetchGeneral,
  } = usePaginatedIssues({
    filterLang,
    filterStatus,
    filterDiff,
    filterLabel,
    filterSaved,
    filterClaimed,
    filterBounty,
  }, false);

  const filterKey = [
    filterLang, filterStatus, filterDiff, filterLabel, filterSaved, filterPriority, filterClaimed, filterBounty,
  ].join("|");
  const lastFilterKey = useRef(filterKey);

  useEffect(() => {
    const pList = priorityPageIssues || [];
    const gList = generalPageIssues || [];
    if (!priorityData && !generalData) return;
    const isNewFilter = lastFilterKey.current !== filterKey;
    lastFilterKey.current = filterKey;
    if (isNewFilter) {
      setPriorityIssues(pList);
      setIssues(gList);
    } else {
      setPriorityIssues(pList);
      setIssues(gList);
    }
    pList.forEach((i) => knownIds.current.add(i.id));
    gList.forEach((i) => knownIds.current.add(i.id));
  }, [priorityData, generalData, priorityPageIssues, generalPageIssues, filterKey]);

  const loadStats = useCallback(async () => {
    try {
      const data = await fetchStats();
      setStats(data);
    } catch {}
  }, []);

  useEffect(() => {
    fetchStatsHistory().then((d) => setStatsHistory(d.history || [])).catch(() => {});
  }, []);

  useEffect(() => {
    fetchTopPicks(3).then((d) => setTopPicks(d.top_picks || [])).catch(() => {});
  }, [issues.length]);

  useSSE({
    onIssueUpdate: useCallback((updated) => {
      const isNew = !knownIds.current.has(updated.id);
      knownIds.current.add(updated.id);

      if (isNew && updated.is_priority) {
        showToast(`New in ${updated.repo_full_name}: ${updated.title.slice(0, 60)}`, "info");
        sendDesktopNotif("New priority issue", `${updated.repo_full_name} — ${updated.title.slice(0, 80)}`, window.location.origin);
      }

      if (isNew && updated.is_bounty) {
        const id = Date.now();
        setBountyPopups((prev) => [...prev, { id, issue: updated }]);
        sendDesktopNotif(
          `New bounty issue${updated.bounty_amount ? ` — $${updated.bounty_amount.toLocaleString()}` : ""}`,
          `${updated.repo_full_name} — ${updated.title.slice(0, 80)}`,
          updated.html_url
        );
      }

      if (autoRefresh) {
        setIssues((prev) => {
          const idx = prev.findIndex((i) => i.id === updated.id);
          if (idx >= 0) {
            const next = [...prev];
            next[idx] = updated;
            return next;
          }
          if (isNew && !updated.is_priority) {
            return [updated, ...prev];
          }
          return prev;
        });
        setPriorityIssues((prev) => {
          const idx = prev.findIndex((i) => i.id === updated.id);
          if (idx >= 0) {
            const next = [...prev];
            next[idx] = updated;
            return next;
          }
          if (isNew && updated.is_priority) {
            return [updated, ...prev];
          }
          return prev;
        });
        if (isNew) {
          refetchPriority();
          refetchGeneral();
        }
      } else {
        setIssues((prev) => {
          const idx = prev.findIndex((i) => i.id === updated.id);
          if (idx >= 0) {
            const next = [...prev];
            next[idx] = updated;
            return next;
          }
          return prev;
        });
        setPriorityIssues((prev) => {
          const idx = prev.findIndex((i) => i.id === updated.id);
          if (idx >= 0) {
            const next = [...prev];
            next[idx] = updated;
            return next;
          }
          return prev;
        });
      }
    }, [autoRefresh, showToast, sendDesktopNotif, refetchPriority, refetchGeneral]),
    onStatsUpdate: useCallback((s) => setStats(s), []),
    onConnected: useCallback((c) => setConnected(c), []),
  });

  useEffect(() => {
    loadStats();
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem("liveFeed", autoRefresh ? "1" : "0");
    } catch {}
  }, [autoRefresh]);

  useEffect(() => {
    refetchPriority();
    refetchGeneral();
  }, [filterKey]);

  const handleRefresh = useCallback(() => {
    refetchPriority();
    refetchGeneral();
    loadStats();
    showToast("Refreshed", "success");
  }, [refetchPriority, refetchGeneral, loadStats, showToast]);

  const handlePollNow = useCallback(async () => {
    try {
      await triggerPoll();
      showToast("Poll requested — daemon will check shortly", "success");
    } catch {
      showToast("Poll request failed", "error");
    }
  }, [showToast]);

  const handleTriageClick = useCallback(async (issue) => {
    setPanelIssue(issue);
    try {
      setPanelIssue(await fetchIssue(issue.id));
    } catch {
      // Keep the list row if the detail call fails; the panel shows a warning.
    }
  }, []);

  const [lastDismissed, setLastDismissed] = useState(null);
  const handleDismiss = useCallback((issue) => {
    setLastDismissed(issue);
    showToast("Dismissed", "success", {
      label: "Undo",
      onClick: () => {
        setLastDismissed(null);
        fetch(`/api/issues/${issue.id}/dismiss`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ value: false }),
        }).then(() => {
          showToast("Undone", "success");
          refetchPriority();
          refetchGeneral();
        }).catch(() => {
          showToast("Undo failed", "error");
        });
      },
    });
  }, [showToast, refetchPriority, refetchGeneral]);

  useEffect(() => {
    const handler = (e) => {
      if (e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA" || e.target.tagName === "SELECT") return;
      if (e.key === "p") handlePollNow();
      if (e.key === "r") handleRefresh();
      if (e.key === "Escape") setPanelIssue(null);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [handlePollNow, handleRefresh]);

  // Frontend search + sort
  const filterBySearch = (list) => {
    if (!searchQuery) return list;
    const q = searchQuery.toLowerCase();
    return list.filter(
      (i) =>
        (i.title || "").toLowerCase().includes(q) ||
        (i.body || "").toLowerCase().includes(q) ||
        (i.repo_full_name || "").toLowerCase().includes(q)
    );
  };

  const savedRepos = useMemo(() => {
    const repos = new Set();
    for (const i of issues) { if (i.bookmarked || i.claimed) repos.add(i.repo_full_name); }
    for (const i of priorityIssues) { if (i.bookmarked || i.claimed) repos.add(i.repo_full_name); }
    return repos;
  }, [issues, priorityIssues]);

  const savedLanguages = useMemo(() => {
    const langs = new Set();
    for (const i of issues) { if (i.bookmarked || i.claimed && i.language) langs.add(i.language); }
    for (const i of priorityIssues) { if (i.bookmarked || i.claimed && i.language) langs.add(i.language); }
    return langs;
  }, [issues, priorityIssues]);

  const sortIssuesWithSaved = (list, sortBy) => {
    if (sortBy !== "saved") return sortIssues(list, sortBy);
    const saved = list.filter((i) => savedRepos.has(i.repo_full_name));
    const sameLang = list.filter((i) => !savedRepos.has(i.repo_full_name) && savedLanguages.has(i.language));
    const rest = list.filter((i) => !savedRepos.has(i.repo_full_name) && !savedLanguages.has(i.language));
    return [...sortIssues(saved, "newest"), ...sortIssues(sameLang, "newest"), ...sortIssues(rest, "newest")];
  };

  const displayPriority = sortIssuesWithSaved(filterBySearch(priorityIssues), sortBy);
  const displayIssues = sortIssuesWithSaved(filterBySearch(issues), sortBy);

  const activeFilterCount = [
    filterLang, filterStatus, filterDiff, filterLabel,
    filterSaved, filterPriority, filterClaimed, filterBounty,
  ].filter(Boolean).length;

  return (
    <div className="flex min-h-screen">
      <Sidebar
        stats={stats}
        statsHistory={statsHistory}
        connected={connected}
        onPollNow={handlePollNow}
        onRefresh={handleRefresh}
        showToast={showToast}
      />

      <main className="flex-1 min-w-0 px-8 py-10">
        <div className="mx-auto max-w-[820px]">
          <header className="mb-7">
            <div className="flex items-baseline justify-between gap-4">
              <h1 className="text-[22px] font-semibold tracking-[-0.02em]">Issues</h1>
              <span className="inline-flex items-center gap-2 text-[12px] text-ink-subtle">
                <span className={`w-[6px] h-[6px] rounded-full ${connected ? "bg-success live-dot" : "bg-error"}`} />
                {connected ? "Live" : "Offline"}
              </span>
            </div>
            <p className="text-[13px] text-ink-subtle mt-1">
              Unclaimed issues from tracked repos, last 24 hours.
            </p>
          </header>

          {/* Toolbar */}
          <div className="mb-6">
            <div className="flex items-center gap-2">
              <div className="relative flex-1">
                <svg className="absolute left-2.5 top-1/2 -translate-y-1/2 w-[14px] h-[14px] text-ink-tertiary pointer-events-none" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth="2">
                  <circle cx="11" cy="11" r="8" /><path d="m21 21-4.35-4.35" strokeLinecap="round" />
                </svg>
                <input
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="Search issues…"
                  className="w-full bg-surface-1 border border-hairline rounded-md pl-8 pr-3 py-[8px] text-[13px] text-ink outline-none focus:border-hairline-strong placeholder:text-ink-tertiary transition-colors"
                />
              </div>

              <button
                onClick={() => setFiltersOpen((v) => !v)}
                className={`toolbar-btn border shrink-0 ${filtersOpen || activeFilterCount ? "border-hairline-strong text-ink bg-surface-2" : "border-hairline"}`}
              >
                Filters{activeFilterCount ? ` · ${activeFilterCount}` : ""}
              </button>

              <details className="relative shrink-0">
                <summary className="toolbar-btn border border-hairline select-none">More</summary>
                <div className="absolute right-0 top-[calc(100%+6px)] z-40 w-[200px] rounded-lg border border-hairline bg-surface-1 p-1 shadow-pop">
                  <MenuItem onClick={requestNotifPerm}>
                    {desktopNotif ? "Notifications on" : "Enable notifications"}
                  </MenuItem>
                  <MenuItem onClick={() => { setSelectMode((v) => !v); setSelectedIds(new Set()); }}>
                    {selectMode ? "Exit select mode" : "Select issues"}
                  </MenuItem>
                  <MenuItem onClick={handleSaveSearch}>Save current view</MenuItem>
                  <MenuItem onClick={handleExportMarkdown}>Export saved</MenuItem>
                  <MenuItem onClick={() => {
                    const pool = [...displayIssues, ...displayPriority];
                    if (!pool.length) { showToast("No issues to pick from", "error"); return; }
                    const pick = pool[Math.floor(Math.random() * pool.length)];
                    window.open(pick.html_url, "_blank");
                  }}>Random issue</MenuItem>
                  <MenuItem onClick={async () => {
                    try {
                      const d = await fetchResume(7);
                      setResumeMd(d.markdown || "");
                      setShowResume(true);
                      navigator.clipboard.writeText(d.markdown || "").then(() => showToast("Resume copied", "success"));
                    } catch { showToast("Failed to generate resume", "error"); }
                  }}>Generate resume</MenuItem>
                </div>
              </details>
            </div>

            {filtersOpen && (
              <div className="mt-3 rounded-lg border border-hairline bg-surface-1/60 p-3">
                <div className="flex flex-wrap gap-2">
                  <select value={filterLang} onChange={(e) => setFilterLang(e.target.value)} className="select-mini">
                    {LANG_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{o.label}</option>
                    ))}
                  </select>
                  <select value={filterStatus} onChange={(e) => setFilterStatus(e.target.value)} className="select-mini">
                    {STATUS_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{o.label}</option>
                    ))}
                  </select>
                  <select value={filterDiff} onChange={(e) => setFilterDiff(e.target.value)} className="select-mini">
                    {DIFFICULTY_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{o.label}</option>
                    ))}
                  </select>
                  <select value={filterLabel} onChange={(e) => setFilterLabel(e.target.value)} className="select-mini">
                    {LABEL_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{o.label}</option>
                    ))}
                  </select>
                  <select value={sortBy} onChange={(e) => setSortBy(e.target.value)} className="select-mini">
                    {SORT_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{o.label}</option>
                    ))}
                  </select>
                </div>

                <div className="mt-3 flex flex-wrap items-center gap-1">
                  <ToggleChip checked={filterSaved} onChange={setFilterSaved} label="Saved" />
                  <ToggleChip checked={filterPriority} onChange={setFilterPriority} label="Priority" />
                  <ToggleChip checked={filterClaimed} onChange={setFilterClaimed} label="Claimed" />
                  <ToggleChip checked={filterBounty} onChange={setFilterBounty} label="Bounty" />
                  <ToggleChip checked={autoRefresh} onChange={setAutoRefresh} label="Live" live />
                  {savedSearches.length > 0 && (
                    <select
                      onChange={(e) => {
                        const idx = parseInt(e.target.value);
                        if (idx >= 0) handleLoadSearch(savedSearches[idx]);
                      }}
                      defaultValue=""
                      className="select-mini ml-auto"
                    >
                      <option value="" disabled>Load preset</option>
                      {savedSearches.map((s, i) => (
                        <option key={i} value={i}>{s.name}</option>
                      ))}
                    </select>
                  )}
                  {selectMode && selectedIds.size > 0 && (
                    <button onClick={handleBatchTriage} className="btn-solid text-xs px-2.5 py-[6px] rounded-md ml-auto">
                      Triage {selectedIds.size}
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>

          {topPicks.length > 0 && (
            <details className="mb-7 group">
              <summary className="inline-flex items-center gap-1.5 cursor-pointer text-[13px] font-medium text-ink-muted hover:text-ink transition-colors select-none">
                <svg width="10" height="10" viewBox="0 0 12 12" className="text-ink-tertiary transition-transform group-open:rotate-90">
                  <path d="M4 2l4 4-4 4" stroke="currentColor" strokeWidth="1.5" fill="none" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
                Top picks
                <span className="text-ink-tertiary font-normal tabular-nums">{topPicks.length}</span>
              </summary>
              <div className="mt-3 flex flex-col gap-2">
                {topPicks.map((issue) => (
                  <IssueCard key={`pick-${issue.id}`} issue={issue} onTriageClick={handleTriageClick} showToast={showToast} onDismiss={handleDismiss} selectMode={false} selected={false} onToggleSelect={() => {}} />
                ))}
              </div>
            </details>
          )}

          {displayPriority.length > 0 && (
            <section className="mb-8">
              <div className="flex items-center justify-between mb-3">
                <h2 className="text-[13px] font-medium text-ink-muted">Priority</h2>
                <span className="text-[11px] text-ink-tertiary tabular-nums">{displayPriority.length}</span>
              </div>
              <div className="flex flex-col gap-2">
                {displayPriority.map((issue) => (
                  <IssueCard key={issue.id} issue={issue} onTriageClick={handleTriageClick} showToast={showToast} onDismiss={handleDismiss} selectMode={selectMode} selected={selectedIds.has(issue.id)} onToggleSelect={toggleSelect} />
                ))}
              </div>
              <div className={`flex items-center justify-center gap-5 py-5 text-[12px] text-ink-tertiary ${priorityFetchingPage ? "opacity-60" : ""}`}>
                <button
                  onClick={() => setPriorityPage((p) => Math.max(0, p - 1))}
                  disabled={priorityPage === 0 || priorityFetchingPage}
                  className="hover:text-ink disabled:opacity-30 disabled:hover:text-ink-tertiary transition-colors cursor-pointer bg-transparent border-none"
                >
                  Previous
                </button>
                <span className="tabular-nums">
                  {priorityPage + 1}{priorityFetchingPage ? " · loading" : ""}
                </span>
                <button
                  onClick={() => setPriorityPage((p) => p + 1)}
                  disabled={!priorityHasNextPage || priorityFetchingPage}
                  className="hover:text-ink disabled:opacity-30 disabled:hover:text-ink-tertiary transition-colors cursor-pointer bg-transparent border-none"
                >
                  Next
                </button>
              </div>
            </section>
          )}

          <section>
            <div className="flex items-center justify-between mb-3">
              <h2 className="text-[13px] font-medium text-ink-muted">General</h2>
              <span className="text-[11px] text-ink-tertiary tabular-nums">{displayIssues.length}</span>
            </div>

            <div className="flex flex-col gap-2">
              {displayIssues.length === 0 ? (
                <div className="text-center py-16 text-ink-subtle border border-dashed border-hairline rounded-lg">
                  <p className="text-[13px]">No issues match your filters</p>
                  <span className="text-[12px] text-ink-tertiary">Try adjusting the search or filters.</span>
                </div>
              ) : (
                displayIssues.map((issue) => (
                  <IssueCard key={issue.id} issue={issue} onTriageClick={handleTriageClick} showToast={showToast} onDismiss={handleDismiss} selectMode={selectMode} selected={selectedIds.has(issue.id)} onToggleSelect={toggleSelect} />
                ))
              )}
            </div>

            <div className={`flex items-center justify-center gap-5 py-6 text-[12px] text-ink-tertiary ${generalFetchingPage ? "opacity-60" : ""}`}>
              <button
                onClick={() => setGeneralPage((p) => Math.max(0, p - 1))}
                disabled={generalPage === 0 || generalFetchingPage}
                className="hover:text-ink disabled:opacity-30 disabled:hover:text-ink-tertiary transition-colors cursor-pointer bg-transparent border-none"
              >
                Previous
              </button>
              <span className="tabular-nums">
                {generalPage + 1}{generalFetchingPage ? " · loading" : ""}
              </span>
              <button
                onClick={() => setGeneralPage((p) => p + 1)}
                disabled={!generalHasNextPage || generalFetchingPage}
                className="hover:text-ink disabled:opacity-30 disabled:hover:text-ink-tertiary transition-colors cursor-pointer bg-transparent border-none"
              >
                Next
              </button>
            </div>
          </section>
        </div>
      </main>

      {panelIssue && (
        <TriagePanel issue={panelIssue} onClose={() => setPanelIssue(null)} showToast={showToast} />
      )}

      {showResume && (
        <div className="fixed inset-0 bg-black/50 z-50" onClick={() => setShowResume(false)} />
      )}
      {showResume && (
        <div className="fixed top-0 right-0 w-[600px] max-w-[90vw] h-full bg-surface-1 border-l border-hairline z-50 flex flex-col shadow-pop panel-in">
          <div className="flex items-center justify-between px-5 py-4 border-b border-hairline shrink-0">
            <h2 className="text-[14px] font-medium">Resume — last 7 days</h2>
            <button onClick={() => setShowResume(false)} className="panel-close">✕</button>
          </div>
          <pre className="flex-1 overflow-y-auto p-5 text-[12px] text-ink-muted leading-relaxed whitespace-pre-wrap font-mono bg-canvas">{resumeMd}</pre>
          <div className="px-5 py-3 border-t border-hairline shrink-0">
            <button
              onClick={() => { navigator.clipboard.writeText(resumeMd); showToast("Resume copied", "success"); }}
              className="btn-solid text-xs px-3 py-[7px] rounded-md"
            >
              Copy markdown
            </button>
          </div>
        </div>
      )}

      <Toast message={toast.message} type={toast.type} action={toast.action} onClose={() => setToast({ message: "", type: "info", action: null })} />

      <div className="fixed top-5 right-5 z-[100] flex flex-col gap-3">
        {bountyPopups.map(({ id, issue }) => (
          <BountyPopup
            key={id}
            issue={issue}
            onClose={() => setBountyPopups((prev) => prev.filter((p) => p.id !== id))}
            onOpen={() => {
              setBountyPopups((prev) => prev.filter((p) => p.id !== id));
              window.open(issue.html_url, "_blank");
            }}
          />
        ))}
      </div>
    </div>
  );
}

function MenuItem({ children, onClick }) {
  return (
    <button
      onClick={onClick}
      className="w-full text-left text-[12px] text-ink-muted hover:text-ink hover:bg-surface-2 rounded-md px-2.5 py-[6px] transition-colors bg-transparent border-none cursor-pointer"
    >
      {children}
    </button>
  );
}
