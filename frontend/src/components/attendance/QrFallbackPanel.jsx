import PropTypes from "prop-types";
import { useTranslation } from "react-i18next";
import { AlertTriangle, Info, Loader2, QrCode } from "lucide-react";

export default function QrFallbackPanel({
  enabled, busy, failure, identityIssue, onToggle, onOpen,
}) {
  const { t } = useTranslation();

  return (
    <section
      aria-label={t("mark_attendance.qr_fallback.title")}
      className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-3"
    >
      <label className="flex items-start gap-3 cursor-pointer">
        <input
          type="checkbox"
          checked={enabled}
          disabled={busy}
          onChange={(event) => onToggle(event.target.checked)}
          aria-describedby="qr-fallback-help"
          className="mt-1 h-4 w-4 accent-[var(--primary)]"
        />
        <span>
          <span className="block text-sm font-semibold text-[var(--text-main)]">
            {t("mark_attendance.qr_fallback.allow")}
          </span>
          <span id="qr-fallback-help" className="block text-xs text-[var(--text-body)] mt-0.5">
            {t("mark_attendance.qr_fallback.help")}
          </span>
        </span>
      </label>

      {failure && (
        <div
          role="alert"
          className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-3 rounded-lg bg-[var(--warning)]/10 border border-[var(--warning)]/25"
        >
          <p className="flex items-center gap-2 text-sm text-[var(--text-main)]">
            <AlertTriangle size={16} className="shrink-0 text-[var(--warning)]" />
            {t(`mark_attendance.qr_fallback.reasons.${failure}`)}
          </p>
          {enabled && (
            <button
              type="button"
              onClick={onOpen}
              disabled={busy}
              className="flex items-center justify-center gap-2 px-4 py-2 rounded-lg text-sm font-semibold bg-[var(--primary)] text-[var(--text-on-primary)] hover:bg-[var(--primary-hover)] disabled:opacity-60 cursor-pointer"
            >
              {busy ? <Loader2 size={16} className="animate-spin" /> : <QrCode size={16} />}
              {t("mark_attendance.qr_fallback.start")}
            </button>
          )}
        </div>
      )}

      {!failure && enabled && identityIssue && (
        <p role="status" className="flex items-center gap-2 text-xs text-[var(--text-body)]">
          <Info size={14} className="shrink-0" />
          {t(`mark_attendance.qr_fallback.${identityIssue}`)}
        </p>
      )}
    </section>
  );
}

QrFallbackPanel.propTypes = {
  enabled: PropTypes.bool.isRequired,
  busy: PropTypes.bool.isRequired,
  failure: PropTypes.string,
  identityIssue: PropTypes.oneOf(["spoof", "unknown"]),
  onToggle: PropTypes.func.isRequired,
  onOpen: PropTypes.func.isRequired,
};
