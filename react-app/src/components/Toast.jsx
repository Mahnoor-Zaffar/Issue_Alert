import { useEffect } from "react";

export default function Toast({ message, type = "info", action, onClose }) {
  useEffect(() => {
    if (!message) return;
    const t = setTimeout(onClose, action ? 6000 : 4000);
    return () => clearTimeout(t);
  }, [message, onClose, action]);

  if (!message) return null;

  const dot = type === "success" ? "bg-success" : type === "error" ? "bg-error" : "bg-primary";

  return (
    <div className="fixed bottom-6 left-1/2 -translate-x-1/2 z-[100] rise-in">
      <div className="flex items-center gap-2.5 px-3.5 py-2 rounded-lg text-[12.5px] text-ink bg-surface-1 border border-hairline shadow-pop">
        <span className={`w-[5px] h-[5px] rounded-full shrink-0 ${dot}`} />
        <span>{message}</span>
        {action && (
          <button
            onClick={() => { action.onClick(); onClose(); }}
            className="text-[11.5px] text-ink-muted hover:text-ink px-1.5 py-0.5 rounded transition-colors bg-transparent border-none cursor-pointer whitespace-nowrap"
          >
            {action.label}
          </button>
        )}
      </div>
    </div>
  );
}
