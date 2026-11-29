import { useState, useCallback, useEffect } from "react";
import { reTriage, openPR, fetchPRDetails, setClaimed, verifyEligibility } from "../api";

function Section({ title, children }) {
  return (
    <div className="mb-4 last:mb-0">
      <h3 className="text-[10px] font-semibold uppercase tracking-[0.12em] text-primary-hover mb-2 pb-1.5 border-b border-hairline">
        {title}
      </h3>
      {children}
    </div>
  );
}

const PR_STATUS_LABELS = {
  open: "Open",
  pending: "CI Running…",
  success: "CI Passing",
  failure: "CI Failing",
  merged: "Merged",
  closed: "Closed",
  error: "CI Error",
};

export default function TriagePanel({ issue, onClose, showToast }) {
  const [prDetails, setPRDetails] = useState(null);
  const [prLoading, setPRLoading] = useState(false);
  const [prOpening, setPROpening] = useState(false);
  const [retriaging, setRetriaging] = useState(false);
  const [retriageMsg, setRetriageMsg] = useState("");
  const [claiming, setClaiming] = useState(false);
  const [copied, setCopied] = useState(false);
  const [variantIx, setVariantIx] = useState(0);
  const [eligibility, setEligibility] = useState(issue?.eligibility || null);
  const [verifying, setVerifying] = useState(false);

  useEffect(() => {
    setEligibility(issue?.eligibility || null);
  }, [issue?.id, issue?.eligibility]);

  const t = issue?.triage;
  const prUrl = t?.pr_url;
  const prStatus = t?.pr_status;
  const triageComment = t?.claim_comment || "";
  const claimVariants = t?.claim_variants?.length ? t.claim_variants : triageComment ? [triageComment] : [];
  const engineCommentOk = !eligibility || (eligibility.status === "eligible" && !eligibility.stale);
  const engineComment = engineCommentOk ? eligibility?.prepared_claim_comment || "" : "";
  const safeVariantIx = claimVariants.length ? variantIx % claimVariants.length : 0;
  const claimComment = claimVariants[safeVariantIx] || triageComment || engineComment;
  const hasMultiple = claimVariants.length > 1;

  const cycleVariant = useCallback(() => {
    setVariantIx((prev) => (prev + 1) % claimVariants.length);
  }, [claimVariants.length]);

  const handleReTriage = useCallback(async () => {
    setRetriaging(true);
    setRetriageMsg("");
    try {
      const data = await reTriage(issue.id);
      setRetriageMsg(data?.message || "Re-triage queued");
      showToast?.("Re-triage queued", "success");
    } catch (e) {
      setRetriageMsg(e?.message || "Re-triage failed");
      showToast?.(e?.message || "Re-triage failed", "error");
    }
    setRetriaging(false);
  }, [issue.id, showToast]);

  const handleOpenPR = useCallback(async () => {
    setPROpening(true);
    try {
      const data = await openPR(issue.id);
      if (data.pr_url) {
        window.open(data.pr_url, "_blank");
        showToast?.("Draft PR opened in new tab", "success");
      } else if (data.fallback) {
        await navigator.clipboard.writeText(data.pr_body);
        window.open(data.compare_url, "_blank");
        showToast?.("PR description copied — paste it on the compare page", "success");
      }
    } catch (e) {
      showToast?.(e?.message || "Failed to open PR", "error");
    }
    setPROpening(false);
  }, [issue.id, showToast]);

  const handleLoadPRDetails = useCallback(async () => {
    if (prDetails || !prUrl) return;
    setPRLoading(true);
    try {
      const data = await fetchPRDetails(prUrl);
      setPRDetails(data);
    } catch {
      showToast?.("Failed to load PR details", "error");
    }
    setPRLoading(false);
  }, [prUrl, prDetails, showToast]);

  const handleCopyAndOpen = useCallback(() => {
    if (!claimComment) return;
    navigator.clipboard.writeText(claimComment).then(() => {
      window.open(issue.html_url, "_blank");
      showToast?.("Copied & opened — paste your comment on GitHub", "success");
    }).catch(() => {
      showToast?.("Failed to copy", "error");
    });
  }, [claimComment, issue.html_url, showToast]);

  const handleClaimToggle = useCallback(async () => {
    setClaiming(true);
    try {
      await setClaimed(issue.id, !issue.claimed);
      if (!issue.claimed && claimComment) {
        navigator.clipboard.writeText(claimComment).catch(() => {});
      }
      showToast?.(issue.claimed ? "Unclaimed" : "Claimed! Comment copied", "success");
    } catch {
      showToast?.("Failed to update claim", "error");
    }
    setClaiming(false);
  }, [issue.id, issue.claimed, claimComment, showToast]);

  const handleCopy = useCallback(() => {
    if (!claimComment) return;
    navigator.clipboard.writeText(claimComment).then(() => {
      setCopied(true);
      showToast?.("Copied to clipboard", "success");
      setTimeout(() => setCopied(false), 2000);
    });
  }, [claimComment, showToast]);

  const handleVerifyNow = useCallback(async () => {
    setVerifying(true);
    try {
      const data = await verifyEligibility(issue.id, true);
      setEligibility(data);
      showToast?.(`Claimability: ${data.status}`, data.status === "eligible" ? "success" : "info");
    } catch (e) {
      showToast?.(e?.message || "Verify now failed", "error");
    }
    setVerifying(false);
  }, [issue?.id, showToast]);

  if (!issue) return null;

  const renderMD = (text) => {
    if (!text) return null;
    const html = text
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/```(\w*)\n([\s\S]*?)```/g, '<pre class="bg-canvas border border-hairline rounded-md p-[10px] my-[6px] overflow-x-auto text-[12px] text-ink-muted"><code>$2</code></pre>')
      .replace(/`([^`]+)`/g, '<code class="bg-surface-2 text-primary-hover px-[4px] rounded-[3px] text-[12px] font-mono">$1</code>')
      .replace(/\*\*(.*?)\*\*/g, "<strong>$1</strong>")
      .replace(/\n/g, "<br />");
    return <div className="text-[13px] text-ink-muted leading-normal" dangerouslySetInnerHTML={{ __html: html }} />;
  };

  return (
    <>
      <div className="fixed inset-0 bg-black/60 z-50" onClick={onClose} />
      <div className="fixed top-0 right-0 w-[540px] max-w-[92vw] h-full bg-surface-1 border-l border-hairline z-50 flex flex-col shadow-2xl panel-in">
        {/* Header */}
        <div className="flex items-start justify-between gap-3 px-5 py-4 border-b border-hairline shrink-0">
          <div className="min-w-0">
            <h2 className="text-[14px] font-medium tracking-[-0.01em] leading-snug">{issue.title}</h2>
            <span className="text-[12px] text-ink-subtle mt-[2px] block">{issue.repo_full_name}</span>
          </div>
          <button
            onClick={onClose}
            className="panel-close shrink-0"
          >
            ✕
          </button>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          {eligibility && (
            <Section title="Claimability">
              <div className="bg-surface-2 border border-hairline rounded-md p-3 text-[12px] text-ink-muted space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-ink">Status: {eligibility.status}</span>
                  <button
                    onClick={handleVerifyNow}
                    disabled={verifying || !eligibility.verify_now_enabled}
                    title={eligibility.verify_now_disabled_reason || "Run a fresh verification"}
                    className="text-xs font-medium px-[10px] py-[4px] rounded-md bg-surface-1 text-ink border border-hairline hover:bg-surface-3 transition-colors cursor-pointer disabled:opacity-40"
                  >
                    {verifying ? "Verifying…" : "Verify now"}
                  </button>
                </div>
                {eligibility.stale && (
                  <p className="text-warning">
                    {eligibility.stale_warning || "This result is older than 15 minutes. Verify before acting."}
                  </p>
                )}
                <div>Verified: {eligibility.verified_at || "not yet verified"}</div>
                <div>Fingerprint: <span className="font-mono">{eligibility.state_fingerprint?.slice(0, 12) || "none"}</span></div>
                {eligibility.reason_codes?.length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {eligibility.reason_codes.map((code) => (
                      <span key={code} className="px-[6px] py-[2px] rounded-full bg-surface-3 text-ink-subtle">
                        {code}
                      </span>
                    ))}
                  </div>
                )}
                {eligibility.evidence_summary && (
                  <details className="text-[11px]">
                    <summary className="cursor-pointer text-ink-subtle">Evidence summary</summary>
                    <pre className="mt-1 whitespace-pre-wrap break-words text-ink-subtle">
                      {JSON.stringify(eligibility.evidence_summary, null, 2)}
                    </pre>
                  </details>
                )}
                {!eligibility.verify_now_enabled && eligibility.verify_now_disabled_reason && (
                  <p className="text-ink-tertiary">{eligibility.verify_now_disabled_reason}</p>
                )}
              </div>
            </Section>
          )}

          {t && (
          <>
          <Section title="What is wrong">
            {renderMD(t.issue_breakdown)}
          </Section>

          <Section title="Plan to fix">
            {renderMD(t.action_plan)}
          </Section>

          {claimComment && (
            <Section title="Comment to get assigned">
              <div className="bg-success/5 border border-success/20 rounded-md p-3">
                <p className="text-[13px] text-ink-muted leading-relaxed mb-2">{claimComment}</p>
                <div className="flex gap-2 flex-wrap">
                  <button
                    onClick={handleCopy}
                    className="text-xs font-medium px-[10px] py-[4px] rounded-lg bg-primary text-white hover:bg-primary-hover transition-colors cursor-pointer border-none"
                  >
                    {copied ? "Copied" : "Copy"}
                  </button>
                  <button
                    onClick={handleCopyAndOpen}
                    className="text-xs font-medium px-[10px] py-[4px] rounded-lg bg-primary text-white hover:bg-primary-hover transition-colors cursor-pointer border-none"
                  >
                    Copy &amp; Open
                  </button>
                  {hasMultiple && (
                    <button
                      onClick={cycleVariant}
                      className="text-xs font-medium px-[10px] py-[4px] rounded-lg bg-surface-1 text-ink border border-hairline hover:bg-surface-2 transition-colors cursor-pointer"
                    >
                      Try another ({variantIx + 1}/{claimVariants.length})
                    </button>
                  )}
                </div>
              </div>
            </Section>
          )}

          {/* PR section */}
          {prUrl && (
            <Section title="Pull Request">
              <div className="bg-surface-2 border border-hairline rounded-md p-3">
                <div className="text-xs font-semibold text-ink-muted mb-1">
                  PR: {PR_STATUS_LABELS[prStatus] || prStatus}
                </div>
                <a href={prUrl} target="_blank" rel="noopener" className="text-[12px] text-primary hover:text-primary-hover break-all">
                  {prUrl}
                </a>
                <button
                  onClick={handleLoadPRDetails}
                  disabled={prLoading || prDetails}
                  className="block mt-2 text-xs font-medium px-[10px] py-[4px] rounded-md bg-surface-1 text-ink border border-hairline hover:bg-surface-3 transition-colors cursor-pointer disabled:opacity-40"
                >
                  {prLoading ? "Loading…" : prDetails ? "Loaded" : "Show Details"}
                </button>
                {prDetails && (
                  <div className="mt-3 pt-3 border-t border-hairline space-y-2">
                    <div className="flex items-center justify-between">
                      <strong className="text-[12px]">{prDetails.title}</strong>
                      <span className="text-[10px] px-[5px] py-[1px] rounded-full bg-surface-3 text-ink-muted">
                        {prDetails.draft ? "Draft" : prDetails.merged ? "Merged" : prDetails.state}
                      </span>
                    </div>
                    {prDetails.body && (
                      <p className="text-[12px] text-ink-subtle line-clamp-3">{prDetails.body}</p>
                    )}
                    {prDetails.files?.length > 0 && (
                      <div>
                        <div className="text-[11px] font-semibold text-ink-muted mb-1">Files ({prDetails.files.length})</div>
                        {prDetails.files.slice(0, 8).map((f) => (
                          <div key={f.filename} className="flex justify-between text-[11px] text-ink-subtle py-[1px]">
                            <span className="truncate">{f.filename}</span>
                            <span className="shrink-0 ml-2 text-success">+{f.additions}</span>
                            <span className="shrink-0 text-error">-{f.deletions}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {prDetails.checks?.length > 0 && (
                      <div>
                        <div className="text-[11px] font-semibold text-ink-muted mb-1">Checks</div>
                        {prDetails.checks.map((c) => (
                          <div key={c.name} className="text-[11px] text-ink-subtle py-[1px]">
                            <span>
                              {c.conclusion === "success" ? "✓" : c.conclusion === "failure" ? "✗" : "○"}
                              {" "}{c.name}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            </Section>
          )}

          {/* Action buttons */}
          <div className="flex gap-2 pt-2 flex-wrap">
            {!prUrl && (
              <button
                onClick={handleOpenPR}
                disabled={prOpening}
                className="text-xs font-semibold px-[12px] py-[7px] rounded-lg bg-success text-white hover:bg-success/90 transition-colors cursor-pointer border-none disabled:opacity-40"
              >
                {prOpening ? "Opening…" : "Open Draft PR"}
              </button>
            )}
            <button
              onClick={handleClaimToggle}
              disabled={claiming}
              className={`text-xs font-medium px-[12px] py-[7px] rounded-lg transition-colors cursor-pointer border-none disabled:opacity-40 ${
                issue.claimed
                  ? "bg-warning/15 text-warning"
                  : "bg-primary text-white hover:bg-primary-hover"
              }`}
            >
              {claiming ? "..." : issue.claimed ? "✓ Claimed" : "Claim Issue"}
            </button>
            <button
              onClick={handleReTriage}
              disabled={retriaging}
              className="text-xs font-medium px-[12px] py-[7px] rounded-lg bg-surface-1 text-ink border border-hairline hover:bg-surface-2 transition-colors cursor-pointer disabled:opacity-40"
            >
              {retriaging ? "Re-triaging…" : "Re-triage"}
            </button>
          </div>
          {retriageMsg && (
            <p className="text-xs text-ink-muted mt-2 italic">{retriageMsg}</p>
          )}
          </>
          )}
        </div>
      </div>
    </>
  );
}
