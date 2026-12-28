import React, { useState } from "react";
import { X, Upload, CheckCircle, AlertCircle, Loader2, FileSpreadsheet } from "lucide-react";
import { previewCalendarImport, confirmCalendarImport } from "../api/schedule";

export default function CalendarImportModal({ isOpen, onClose, onImported }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isConfirming, setIsConfirming] = useState(false);
  const [error, setError] = useState("");
  const [successMsg, setSuccessMsg] = useState("");

  if (!isOpen) return null;

  const resetState = () => {
    setFile(null);
    setPreview(null);
    setError("");
    setSuccessMsg("");
    setIsLoading(false);
    setIsConfirming(false);
  };

  const handleClose = () => {
    resetState();
    onClose();
  };

  const handleFileChange = (e) => {
    const selected = e.target.files?.[0] || null;
    setFile(selected);
    setPreview(null);
    setError("");
    setSuccessMsg("");
  };

  const handlePreview = async () => {
    if (!file) {
      setError("Please select a .csv, .xlsx, or .pdf file first.");
      return;
    }
    setIsLoading(true);
    setError("");
    setSuccessMsg("");
    try {
      const data = await previewCalendarImport(file);
      setPreview(data);
    } catch (err) {
      setError(err?.response?.data?.detail || "Failed to preview calendar file.");
    } finally {
      setIsLoading(false);
    }
  };

  const handleConfirm = async () => {
    if (!preview) return;
    setIsConfirming(true);
    setError("");
    try {
      const res = await confirmCalendarImport({
        timetable: preview.timetable || [],
        holidays: preview.holidays || [],
        exams: preview.exams || [],
      });
      const imp = res?.imported || {};
      setSuccessMsg(
        `Imported ${imp.timetable || 0} timetable slots, ${imp.holidays || 0} holidays, and ${imp.exams || 0} exams.`
      );
      if (onImported) onImported();
    } catch (err) {
      setError(err?.response?.data?.detail || "Failed to confirm import.");
    } finally {
      setIsConfirming(false);
    }
  };

  const summary = preview?.summary || {};
  const errors = preview?.errors || [];

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div className="w-full max-w-xl rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 shadow-xl">
        <div className="flex items-center justify-between border-b border-[var(--border-color)] pb-3">
          <div className="flex items-center gap-2">
            <FileSpreadsheet className="h-5 w-5" />
            <h2 className="text-lg font-semibold">Import Calendar</h2>
          </div>
          <button
            type="button"
            onClick={handleClose}
            className="rounded-lg p-1 hover:bg-[var(--bg-secondary)]"
            aria-label="Close modal"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        <div className="mt-4 space-y-4">
          <p className="text-sm opacity-80">
            Upload a <code>.csv</code>, <code>.xlsx</code>, or <code>.pdf</code> file to preview and validate timetable slots, holidays, and exam dates before saving.
          </p>

          <label className="flex cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed border-[var(--border-color)] bg-[var(--bg-secondary)]/40 p-5 text-center hover:bg-[var(--bg-secondary)]/70 transition">
            <Upload className="mb-2 h-6 w-6 opacity-75" />
            <span className="text-sm font-medium">
              {file ? file.name : "Choose a .csv, .xlsx, or .pdf file"}
            </span>
            <input
              type="file"
              accept=".csv,.xlsx,.pdf"
              onChange={handleFileChange}
              className="hidden"
            />
          </label>

          {error && (
            <div className="flex items-start gap-2 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-sm text-red-400">
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {successMsg && (
            <div className="flex items-start gap-2 rounded-lg border border-green-500/40 bg-green-500/10 p-3 text-sm text-green-400">
              <CheckCircle className="mt-0.5 h-4 w-4 shrink-0" />
              <span>{successMsg}</span>
            </div>
          )}

          {preview && (
            <div className="space-y-3 rounded-lg border border-[var(--border-color)] bg-[var(--bg-secondary)]/30 p-3 text-sm">
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="rounded-lg bg-[var(--bg-card)] p-2">
                  <div className="text-xs opacity-70">Timetable</div>
                  <div className="text-base font-semibold">{summary.timetable_count ?? 0}</div>
                </div>
                <div className="rounded-lg bg-[var(--bg-card)] p-2">
                  <div className="text-xs opacity-70">Holidays</div>
                  <div className="text-base font-semibold">{summary.holiday_count ?? 0}</div>
                </div>
                <div className="rounded-lg bg-[var(--bg-card)] p-2">
                  <div className="text-xs opacity-70">Exams</div>
                  <div className="text-base font-semibold">{summary.exam_count ?? 0}</div>
                </div>
              </div>

              {errors.length > 0 && (
                <div className="max-h-32 overflow-y-auto rounded-lg border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-300">
                  <div className="mb-1 font-semibold">Validation issues ({errors.length}):</div>
                  <ul className="list-disc pl-4 space-y-0.5">
{errors.map((item, idx) => (
                      <li key={idx}>
                        {item.row ? `Row ${item.row}: ` : ""}
                        {item.message || item.detail || item.type}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="mt-5 flex justify-end gap-2 border-t border-[var(--border-color)] pt-3">
          <button
            type="button"
            onClick={handleClose}
            className="rounded-lg border border-[var(--border-color)] px-4 py-2 text-sm hover:bg-[var(--bg-secondary)]"
          >
            Close
          </button>

          {!preview || !summary.can_confirm ? (
            <button
              type="button"
              onClick={handlePreview}
              disabled={!file || isLoading}
              className="flex items-center gap-2 rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:opacity-50"
            >
              {isLoading && <Loader2 className="h-4 w-4 animate-spin" />}
              Preview
            </button>
          ) : (
            <button
              type="button"
              onClick={handleConfirm}
              disabled={isConfirming || Boolean(successMsg)}
              className="flex items-center gap-2 rounded-lg bg-green-600 px-4 py-2 text-sm font-medium text-white hover:bg-green-700 disabled:opacity-50"
            >
              {isConfirming && <Loader2 className="h-4 w-4 animate-spin" />}
              Confirm Import
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
