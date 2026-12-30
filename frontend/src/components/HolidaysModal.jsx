import React, { useState, useEffect, useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";
import {
  X,
  Trash2,
  CalendarDays,
  Plus,
  Loader2,
  AlertCircle,
  Globe,
  ChevronDown,
  ChevronUp,
  Download,
} from "lucide-react";
import {
  getHolidays,
  addHoliday,
  deleteHoliday,
  getHolidayCalendarConfig,
  saveHolidayCalendarConfig,
  previewHolidayCalendar,
  importHolidayCalendar,
} from "../api/holidays";

/**
 * HolidaysModal
 *
 * A modal dialog that lets a teacher manage holidays (non-instructional days).
 * Holidays are stored in a dedicated `holidays` collection (per issue #315).
 *
 * Props:
 *   isOpen    (boolean)   – Whether the modal is visible
 *   onClose   (function)  – Called when the modal is closed
 */
export default function HolidaysModal({ isOpen, onClose }) {
  const { t } = useTranslation();

  // ─── State ──────────────────────────────────────────────────
  const [holidays, setHolidays] = useState([]);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [deletingId, setDeletingId] = useState(null);
  const [error, setError] = useState("");

  const [newDate, setNewDate] = useState("");
  const [newName, setNewName] = useState("");

  // Auto-import calendar configuration & preview state
  const [calendarOpen, setCalendarOpen] = useState(false);
  const [countryCode, setCountryCode] = useState("IN");
  const [regionCode, setRegionCode] = useState("");
  const [academicYear, setAcademicYear] = useState(String(new Date().getFullYear()));
  const [timezone, setTimezone] = useState(
    Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"
  );
  const [calendarEnabled, setCalendarEnabled] = useState(false);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [importing, setImporting] = useState(false);
  const [calendarError, setCalendarError] = useState("");
  const [calendarNotice, setCalendarNotice] = useState("");
  const [previewResult, setPreviewResult] = useState(null);
  const [selectedDates, setSelectedDates] = useState(() => new Set());

  const nameInputRef = useRef(null);

  // ─── Fetch holidays when modal opens ────────────────────────
  const fetchHolidays = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await getHolidays();
      const sorted = (res.holidays ?? []).sort(
        (a, b) => new Date(a.date) - new Date(b.date)
      );
      setHolidays(sorted);
    } catch (err) {
      const msg =
        err.response?.data?.detail ??
        t("manage_schedule.holidays_load_error", "Failed to load holidays. Please try again.");
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [t]);

  const fetchCalendarConfig = useCallback(async () => {
    try {
      const cfg = await getHolidayCalendarConfig();
      if (cfg && cfg.enabled) {
        if (cfg.country_code) setCountryCode(cfg.country_code);
        setRegionCode(cfg.region ?? "");
        if (cfg.academic_year) setAcademicYear(cfg.academic_year);
        if (cfg.timezone) setTimezone(cfg.timezone);
        setCalendarEnabled(true);
      }
    } catch {
      // Non-fatal: manual holiday management stays available.
    }
  }, []);

  useEffect(() => {
    if (isOpen) {
      fetchHolidays();
      fetchCalendarConfig();
      setNewDate("");
      setNewName("");
      setError("");
      setCalendarError("");
      setCalendarNotice("");
      setPreviewResult(null);
      setSelectedDates(new Set());
    }
  }, [isOpen, fetchHolidays, fetchCalendarConfig]);

  // ─── Close on Escape key ────────────────────────────────────
  useEffect(() => {
    const handleEsc = (e) => {
      if (e.key === "Escape" && isOpen) onClose();
    };
    document.addEventListener("keydown", handleEsc);
    return () => document.removeEventListener("keydown", handleEsc);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  // ─── Add holiday ────────────────────────────────────────────
  const handleAdd = async (e) => {
    e.preventDefault();
    if (!newDate || !newName.trim()) return;

    setSubmitting(true);
    setError("");
    try {
      const res = await addHoliday({
        date: newDate,
        name: newName.trim(),
      });
      setHolidays((prev) =>
        [...prev, res].sort((a, b) => new Date(a.date) - new Date(b.date))
      );
      setNewDate("");
      setNewName("");
      setPreviewResult(null);
      setSelectedDates(new Set());
      nameInputRef.current?.focus();
    } catch (err) {
      const msg =
        err.response?.data?.detail ??
        t("manage_schedule.holidays_add_error", "Failed to add holiday. Please try again.");
      setError(msg);
    } finally {
      setSubmitting(false);
    }
  };

  // ─── Delete holiday ─────────────────────────────────────────
  const handleDelete = async (id) => {
    setDeletingId(id);
    setError("");
    try {
      await deleteHoliday(id);
      setHolidays((prev) => prev.filter((h) => h.id !== id));
      setPreviewResult(null);
      setSelectedDates(new Set());
    } catch (err) {
      const msg =
        err.response?.data?.detail ??
        t("manage_schedule.holidays_delete_error", "Failed to delete holiday. Please try again.");
      setError(msg);
    } finally {
      setDeletingId(null);
    }
  };

  // ─── Preview & import holiday calendar ─────────────────────
  const handlePreviewCalendar = async () => {
    if (!countryCode.trim() || !academicYear.trim()) return;
    setPreviewLoading(true);
    setCalendarError("");
    setCalendarNotice("");
    try {
      const payload = {
        country_code: countryCode.trim().toUpperCase(),
        region: regionCode.trim().toUpperCase() || null,
        academic_year: academicYear.trim(),
        timezone: timezone.trim() || "UTC",
        enabled: calendarEnabled,
      };
      if (calendarEnabled) {
        await saveHolidayCalendarConfig(payload);
      }
      const res = await previewHolidayCalendar(payload);
      setPreviewResult(res);
      const defaults = new Set(
        (res.candidates ?? [])
          .filter((c) => c.status === "new")
          .map((c) => c.date)
      );
      setSelectedDates(defaults);
    } catch (err) {
      const msg =
        err.response?.data?.detail ??
        t(
          "manage_schedule.holidays_preview_error",
          "Failed to fetch holiday calendar preview. Existing holidays were not changed."
        );
      setCalendarError(typeof msg === "string" ? msg : JSON.stringify(msg));
    } finally {
      setPreviewLoading(false);
    }
  };

  const toggleCandidate = (dateKey) => {
    setSelectedDates((prev) => {
      const next = new Set(prev);
      if (next.has(dateKey)) next.delete(dateKey);
      else next.add(dateKey);
      return next;
    });
  };

  const handleImportSelected = async () => {
    if (!previewResult || selectedDates.size === 0) return;
    const chosen = (previewResult.candidates ?? [])
      .filter((c) => selectedDates.has(c.date) && c.status !== "duplicate_provider")
      .map((c) => ({
        date: c.date,
        name: c.name,
        overwrite: c.status === "override_conflict",
        expected_existing_name:
          c.status === "override_conflict" ? c.existing_name ?? null : null,
      }));
    if (chosen.length === 0) return;

    setImporting(true);
    setCalendarError("");
    setCalendarNotice("");
    try {
      const res = await importHolidayCalendar({
        country_code: previewResult.country_code,
        region: previewResult.region ?? null,
        academic_year: previewResult.academic_year,
        timezone: previewResult.timezone,
        provider: previewResult.provider,
        holidays: chosen,
      });
      setCalendarNotice(
        t("manage_schedule.holidays_import_summary", {
          defaultValue: "Imported {{imported}}, updated {{overwritten}}, skipped {{skipped}}.",
          imported: res.imported_count ?? 0,
          overwritten: res.overwritten_count ?? 0,
          skipped: res.skipped_count ?? 0,
        })
      );
      setPreviewResult(null);
      setSelectedDates(new Set());
      await fetchHolidays();
    } catch (err) {
      const msg =
        err.response?.data?.detail ??
        t(
          "manage_schedule.holidays_import_error",
          "Failed to import selected holidays. Please try again."
        );
      setCalendarError(typeof msg === "string" ? msg : JSON.stringify(msg));
    } finally {
      setImporting(false);
    }
  };

  // ─── Format date for display ────────────────────────────────
  const formatDate = (dateStr) => {
    try {
      return new Date(dateStr + "T00:00:00").toLocaleDateString("en-US", {
        weekday: "short",
        year: "numeric",
        month: "short",
        day: "numeric",
      });
    } catch {
      return dateStr;
    }
  };

  // ─── Don't render when closed ───────────────────────────────
  if (!isOpen) return null;

  return (
    /* Overlay */
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--overlay)] backdrop-blur-sm animate-in fade-in duration-200 p-4"
      onClick={() => onClose()}
      role="dialog"
      aria-modal="true"
      aria-label={t("manage_schedule.manage_holidays", "Manage Holidays")}
    >
      {/* Modal panel */}
      <div
        className="bg-[var(--bg-card)] border border-[var(--border-color)] w-full max-w-lg rounded-2xl shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* ── Header ─────────────────────────────────────────── */}
        <div className="flex items-center justify-between border-b border-[var(--border-color)] px-6 py-4">
          <div className="flex items-center gap-2">
            <CalendarDays size={20} className="text-[var(--primary)]" />
            <h3 className="text-xl font-bold text-[var(--text-main)]">
              {t("manage_schedule.manage_holidays", "Manage Holidays")}
            </h3>
          </div>
          <button
            onClick={() => onClose()}
            className="text-[var(--text-body)] hover:text-[var(--text-main)] transition"
            aria-label={t("common.close", "Close")}
          >
            <X size={20} />
          </button>
        </div>

        {/* ── Body ───────────────────────────────────────────── */}
        <div className="max-h-[65vh] overflow-y-auto px-6 py-4 space-y-5">
          {/* Error banner */}
          {error && (
            <div className="flex items-start gap-2 rounded-lg bg-[var(--danger)]/10 px-4 py-3 text-sm text-[var(--danger)]">
              <AlertCircle size={16} className="mt-0.5 flex-shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* ── Add‑holiday form ─────────────────────────────── */}
          <form onSubmit={handleAdd}>
            <p className="mb-2 text-sm font-medium text-[var(--text-main)]">
              {t("manage_schedule.add_holiday", "Add a new holiday")}
            </p>
            <div className="flex flex-col gap-3 sm:flex-row">
              <input
                ref={nameInputRef}
                type="text"
                placeholder={t("manage_schedule.holiday_name_placeholder", "Holiday name")}
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
                maxLength={100}
                required
                className="flex-1 bg-[var(--bg-primary)] border border-[var(--border-color)] rounded-lg px-3 py-2 text-sm text-[var(--text-main)] outline-none focus:ring-2 ring-[var(--primary)] placeholder:text-[var(--text-body)]"
              />
              <input
                type="date"
                value={newDate}
                onChange={(e) => setNewDate(e.target.value)}
                required
                className="bg-[var(--bg-primary)] border border-[var(--border-color)] rounded-lg px-3 py-2 text-sm text-[var(--text-main)] outline-none focus:ring-2 ring-[var(--primary)]"
              />
              <button
                type="submit"
                disabled={submitting || !newDate || !newName.trim()}
                className="inline-flex items-center justify-center gap-1.5 bg-[var(--primary)] text-[var(--text-on-primary)] px-4 py-2 rounded-lg text-sm font-medium hover:opacity-90 transition disabled:cursor-not-allowed disabled:opacity-50"
              >
                {submitting ? (
                  <Loader2 size={16} className="animate-spin" />
                ) : (
                  <Plus size={16} />
                )}
                {t("manage_schedule.add", "Add")}
              </button>
            </div>
          </form>

          {/* ── Auto-import calendar section (opt-in) ────────── */}
          <div className="border border-[var(--border-color)] rounded-xl overflow-hidden">
            <button
              type="button"
              onClick={() => setCalendarOpen((prev) => !prev)}
              className="w-full flex items-center justify-between px-4 py-3 text-left text-sm font-medium text-[var(--text-main)] hover:bg-[var(--bg-secondary)] transition"
              aria-expanded={calendarOpen}
            >
              <span className="inline-flex items-center gap-2">
                <Globe size={16} className="text-[var(--primary)]" />
                {t("manage_schedule.auto_import_holidays", "Auto-import public holidays")}
              </span>
              {calendarOpen ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
            </button>

            {calendarOpen && (
              <div className="border-t border-[var(--border-color)] px-4 py-3 space-y-3 bg-[var(--bg-primary)]/40">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  <input
                    type="text"
                    placeholder={t("manage_schedule.country_code_placeholder", "Country (e.g. IN, US, GB)")}
                    value={countryCode}
                    onChange={(e) => setCountryCode(e.target.value.toUpperCase())}
                    maxLength={2}
                    aria-label={t("manage_schedule.country_code_label", "Country code")}
                    className="bg-[var(--bg-primary)] border border-[var(--border-color)] rounded-lg px-3 py-2 text-sm text-[var(--text-main)] outline-none focus:ring-2 ring-[var(--primary)]"
                  />
                  <input
                    type="text"
                    placeholder={t("manage_schedule.region_placeholder", "Region optional (e.g. US-CA)")}
                    value={regionCode}
                    onChange={(e) => setRegionCode(e.target.value.toUpperCase())}
                    maxLength={6}
                    aria-label={t("manage_schedule.region_label", "Region code")}
                    className="bg-[var(--bg-primary)] border border-[var(--border-color)] rounded-lg px-3 py-2 text-sm text-[var(--text-main)] outline-none focus:ring-2 ring-[var(--primary)]"
                  />
                  <input
                    type="text"
                    placeholder={t("manage_schedule.academic_year_placeholder", "Academic year (e.g. 2026-2027)")}
                    value={academicYear}
                    onChange={(e) => setAcademicYear(e.target.value)}
                    maxLength={9}
                    aria-label={t("manage_schedule.academic_year_label", "Academic year")}
                    className="bg-[var(--bg-primary)] border border-[var(--border-color)] rounded-lg px-3 py-2 text-sm text-[var(--text-main)] outline-none focus:ring-2 ring-[var(--primary)]"
                  />
                  <input
                    type="text"
                    placeholder={t("manage_schedule.timezone_placeholder", "Timezone (e.g. Asia/Kolkata)")}
                    value={timezone}
                    onChange={(e) => setTimezone(e.target.value)}
                    aria-label={t("manage_schedule.timezone_label", "Timezone")}
                    className="bg-[var(--bg-primary)] border border-[var(--border-color)] rounded-lg px-3 py-2 text-sm text-[var(--text-main)] outline-none focus:ring-2 ring-[var(--primary)]"
                  />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label className="inline-flex items-center gap-2 text-xs text-[var(--text-body)] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={calendarEnabled}
                      onChange={(e) => setCalendarEnabled(e.target.checked)}
                    />
                    {t("manage_schedule.enable_auto_calendar", "Remember this calendar config")}
                  </label>
                  <button
                    type="button"
                    onClick={handlePreviewCalendar}
                    disabled={previewLoading || !countryCode.trim() || !academicYear.trim()}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-[var(--primary)] text-[var(--primary)] text-xs font-medium hover:bg-[var(--primary)]/10 transition disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {previewLoading && <Loader2 size={14} className="animate-spin" />}
                    {t("manage_schedule.preview_holidays", "Preview holidays")}
                  </button>
                </div>

                {calendarError && (
                  <div className="flex items-start gap-2 rounded-lg bg-[var(--danger)]/10 px-3 py-2 text-xs text-[var(--danger)]">
                    <AlertCircle size={14} className="mt-0.5 flex-shrink-0" />
                    <span>{calendarError}</span>
                  </div>
                )}

                {calendarNotice && (
                  <div className="rounded-lg bg-[var(--primary)]/10 px-3 py-2 text-xs text-[var(--primary)]">
                    {calendarNotice}
                  </div>
                )}

                {previewResult && (
                  <div className="space-y-2 pt-1">
                    {previewResult.candidates.length === 0 ? (
                      <p className="text-xs text-[var(--text-body)] text-center py-3">
                        {t("manage_schedule.no_preview_holidays", "No public holidays found for this region and year.")}
                      </p>
                    ) : (
                      <>
                        <div className="max-h-44 overflow-y-auto space-y-1.5 pr-1">
                          {previewResult.candidates.map((cand) => {
                            const disabled = cand.status === "duplicate_provider";
                            const checked = selectedDates.has(cand.date) && !disabled;
                            const badgeText =
                              cand.status === "new"
                                ? t("manage_schedule.holiday_status_new", "New")
                                : cand.status === "override_conflict"
                                ? t("manage_schedule.holiday_status_conflict", "Manual override")
                                : cand.status === "duplicate_existing"
                                ? t("manage_schedule.holiday_status_exists", "Already added")
                                : t("manage_schedule.holiday_status_dup", "Duplicate");
                            return (
                              <label
                                key={`${cand.date}-${cand.name}-${cand.status}`}
                                className={`flex items-center justify-between gap-2 rounded-lg border border-[var(--border-color)] px-3 py-2 text-xs ${
                                  disabled ? "opacity-50" : "cursor-pointer hover:bg-[var(--bg-secondary)]"
                                }`}
                              >
                                <span className="flex items-center gap-2 min-w-0">
                                  <input
                                    type="checkbox"
                                    checked={checked}
                                    disabled={disabled || importing}
                                    onChange={() => toggleCandidate(cand.date)}
                                  />
                                  <span className="min-w-0">
                                    <span className="font-medium text-[var(--text-main)] block truncate">
                                      {cand.name}
                                    </span>
                                    <span className="text-[var(--text-body)]">
                                      {formatDate(cand.date)}
                                      {cand.existing_name ? ` (existing: ${cand.existing_name})` : ""}
                                    </span>
                                  </span>
                                </span>
                                <span className="flex-shrink-0 rounded-full border border-[var(--border-color)] px-2 py-0.5 text-[10px] font-medium text-[var(--text-body)]">
                                  {badgeText}
                                </span>
                              </label>
                            );
                          })}
                        </div>
                        <button
                          type="button"
                          onClick={handleImportSelected}
                          disabled={importing || selectedDates.size === 0}
                          className="w-full inline-flex items-center justify-center gap-1.5 bg-[var(--primary)] text-[var(--text-on-primary)] px-3 py-2 rounded-lg text-xs font-medium hover:opacity-90 transition disabled:opacity-50 disabled:cursor-not-allowed"
                        >
                          {importing ? (
                            <Loader2 size={14} className="animate-spin" />
                          ) : (
                            <Download size={14} />
                          )}
                          {t("manage_schedule.import_selected_holidays", {
                            defaultValue: "Import selected ({{count}})",
                            count: selectedDates.size,
                          })}
                        </button>
                      </>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* ── Holiday list ─────────────────────────────────── */}
          <div>
            <p className="mb-2 text-sm font-medium text-[var(--text-main)]">
              {t("manage_schedule.scheduled_holidays", "Scheduled holidays")}
              {!loading && (
                <span className="ml-1 text-[var(--text-body)]">({holidays.length})</span>
              )}
            </p>

            {loading ? (
              <div className="flex items-center justify-center py-8">
                <Loader2 size={24} className="animate-spin text-[var(--primary)]" />
              </div>
            ) : holidays.length === 0 ? (
              <div className="border-2 border-dashed border-[var(--border-color)] rounded-xl py-8 text-center text-sm text-[var(--text-body)]">
                {t("manage_schedule.no_holidays", "No holidays added yet.")}
              </div>
            ) : (
              <div className="space-y-2">
                {holidays.map((h) => (
                  <div
                    key={h.id}
                    className="flex items-center justify-between border border-[var(--border-color)] rounded-lg px-4 py-3 hover:bg-[var(--bg-secondary)] transition"
                  >
                    <div className="min-w-0">
                      <p className="text-sm font-bold text-[var(--text-main)] truncate">
                        {h.name}
                        {h.source === "imported" && (
                          <span className="ml-2 inline-block align-middle rounded-full bg-[var(--primary)]/10 px-2 py-0.5 text-[10px] font-medium text-[var(--primary)]">
                            {h.region || t("manage_schedule.holiday_imported", "Imported")}
                          </span>
                        )}
                      </p>
                      <p className="text-xs text-[var(--text-body)]">
                        {formatDate(h.date)}
                      </p>
                    </div>
                    <button
                      onClick={() => handleDelete(h.id)}
                      disabled={deletingId === h.id}
                      className="ml-3 flex-shrink-0 p-1.5 text-[var(--text-body)] hover:text-[var(--danger)] hover:bg-[var(--danger)]/10 rounded-md transition disabled:opacity-50"
                      aria-label={t("manage_schedule.delete_holiday", "Delete") + ` ${h.name}`}
                    >
                      {deletingId === h.id ? (
                        <Loader2 size={16} className="animate-spin" />
                      ) : (
                        <Trash2 size={16} />
                      )}
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>

        {/* ── Footer ─────────────────────────────────────────── */}
        <div className="border-t border-[var(--border-color)] px-6 py-3">
          <button
            onClick={() => onClose()}
            className="w-full py-2 border border-[var(--border-color)] rounded-lg text-sm font-medium text-[var(--text-main)] hover:bg-[var(--bg-secondary)] transition"
          >
            {t("common.close", "Close")}
          </button>
        </div>
      </div>
    </div>
  );
}