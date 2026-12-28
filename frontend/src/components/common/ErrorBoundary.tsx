import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import AppErrorBoundary from "../ErrorBoundary";

type Props = {
  children: ReactNode;
  resetKey?: string;
  onClose?: () => void;
};

function Fallback({ onClose, retry }: Pick<Props, "onClose"> & { retry: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const description = useId();

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    element.showModal();
    return () => element.close();
  }, []);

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
    <dialog
      ref={dialog}
      aria-modal="true"
      aria-labelledby={title}
      aria-describedby={description}
      className="m-auto w-full max-w-lg bg-transparent p-4 backdrop:bg-[var(--overlay)]"
      onCancel={onClose}
    >
      {card}
    </dialog>
  );
}

// Reuse the root boundary's sanitized reporting, but retry only this subtree.
export default function ErrorBoundary({ children, resetKey, onClose }: Props) {
  const [attempt, setAttempt] = useState(0);
  return (
    <AppErrorBoundary
      key={attempt}
      resetKey={resetKey}
      fallback={<Fallback onClose={onClose} retry={() => setAttempt((value) => value + 1)} />}
    >
      {children}
    </AppErrorBoundary>
  );
}
