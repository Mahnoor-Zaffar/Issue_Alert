import { useEffect } from "react";

export default function BountyPopup({ issue, onClose, onOpen }) {
  useEffect(() => {
    const t = setTimeout(onClose, 8000);
    return () => clearTimeout(t);
  }, [onClose]);

  const amount = issue.bounty_amount
    ? `$${Number(issue.bounty_amount).toLocaleString()}`
    : "Bounty";

  return (
    <div className="w-[340px] rounded-lg border border-hairline bg-surface-1 shadow-pop overflow-hidden rise-in">
      <div className="px-4 pt-3 flex items-center justify-between gap-3">
        <span className="text-[11px] text-success tracking-wide">
          New bounty · {amount}
        </span>
        <button
          onClick={onClose}
          className="panel-close -mr-1.5 -mt-0.5"
        >
          ✕
        </button>
      </div>
      <div className="px-4 pb-3.5">
        <div className="text-[11px] text-ink-tertiary mb-1">{issue.repo_full_name}</div>
        <div className="text-[13px] font-medium text-ink leading-snug line-clamp-2 mb-3">
          {issue.title}
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={onOpen}
            className="btn-solid flex-1 text-xs px-3 py-[6px] rounded-md"
          >
            Open issue
          </button>
          <button
            onClick={onClose}
            className="btn-quiet text-xs px-3 py-[6px] rounded-md"
          >
            Dismiss
          </button>
        </div>
      </div>
    </div>
  );
}
