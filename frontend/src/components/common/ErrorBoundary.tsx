import { useId, useState, type ReactNode } from "react";
import AppErrorBoundary from "../ErrorBoundary";

type Props = {
  children: ReactNode;
  resetKey?: string;
  onRetry?: () => void;
  onClose?: () => void;
};

function Fallback({ onClose, retry }: Pick<Props, "onClose"> & { retry: () => void }) {
  const id = useId();
  const title = onClose ? "attendance-error-title" : id;
  const description = onClose ? "attendance-error-description" : undefined;

  const card = (
    <div className="w-full max-w-md space-y-4 rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-6 text-center shadow-lg">
      <h2 id={title} className="text-xl font-bold text-[var(--text-main)]">
        Error loading component
      </h2>
      <p id={description} className="text-[var(--text-body)]">
        {onClose
          ? "Live attendance could not be displayed."
          : "This page could not be displayed. If the problem continues, reload the page."}
      </p>
      <div className="flex justify-center gap-3">
        <button
          type="button"
          className="rounded-xl bg-[var(--primary)] px-4 py-2 font-semibold text-[var(--text-on-primary)]"
          autoFocus={Boolean(onClose)}
          onClick={retry}
        >
          Try again
        </button>
        <button
          type="button"
          className="rounded-xl border border-[var(--border-color)] px-4 py-2 text-[var(--text-main)]"
          onClick={onClose ?? (() => window.location.reload())}
        >
          {onClose ? "Close" : "Reload page"}
        </button>
      </div>
    </div>
  );

  if (!onClose) {
    return <div role="alert" className="flex justify-center px-4 py-12">{card}</div>;
  }

  return (
    <div className="flex min-h-full items-center justify-center p-4">
      {card}
    </div>
  );
}

// Reuse the root boundary's sanitized reporting, but retry only this subtree.
export default function ErrorBoundary({ children, resetKey, onClose, onRetry }: Props) {
  const [attempt, setAttempt] = useState(0);
  const retry = () => {
    onRetry?.();
    setAttempt((value) => value + 1);
  };
  return (
    <AppErrorBoundary
      key={attempt}
      resetKey={resetKey}
      fallback={<Fallback onClose={onClose} retry={retry} />}
    >
      {children}
    </AppErrorBoundary>
  );
}
