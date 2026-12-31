import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
// import RotatingQR from "./RotatingQR";
import LiveAttendanceModal from "./LiveAttendanceModal";
import ErrorBoundary from "../common/ErrorBoundary";
import { X, MapPin, Loader2 } from "lucide-react";
import PropTypes from 'prop-types';
import toast from 'react-hot-toast';

export default function StartAttendanceModal({ sessionId, subjectId, onClose, onSaved, ...fallback }) {
  // The Generate QR button is gone by the time the live view can fail.
  useEffect(() => {
    const opener = document.activeElement;
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);

  const [showQR, setShowQR] = useState(false);
  const [loadingLocation, setLoadingLocation] = useState(false);
  const [teacherLocation, setTeacherLocation] = useState(null);
  const [locationError, setLocationError] = useState(null);
  
  // Use the provided sessionId or generate a fallback (using useState to ensure purity)
  const [fallbackSessionId] = useState(() => "session-" + Date.now());
  const actualSessionId = sessionId || fallbackSessionId;

  const sessionKey = JSON.stringify([actualSessionId, subjectId]);

  const handleStartSession = () => {
    if (!navigator.geolocation) {
        toast.error("Geolocation is not supported.");
        // Allow skip if really needed, but warn
        setLocationError("Geolocation not supported by this browser.");
        return;
    }

    setLoadingLocation(true);
    setLocationError(null);
    
    navigator.geolocation.getCurrentPosition(
        (position) => {
            setTeacherLocation({
                latitude: position.coords.latitude,
                longitude: position.coords.longitude
            });
            setLoadingLocation(false);
            setShowQR(true);
        },
        (error) => {
            console.error("Location error:", error);
            let msg = "Could not get location. ";
            if (error.code === error.PERMISSION_DENIED) msg = "Location permission denied. Please allow location access.";
            else if (error.code === error.POSITION_UNAVAILABLE) msg = "Position unavailable. Please try again.";
            else if (error.code === error.TIMEOUT) msg = "Request timed out. Please try again.";
            
            // Fallback to low accuracy if high accuracy times out
            if (error.code === error.TIMEOUT) {
                navigator.geolocation.getCurrentPosition(
                    (pos) => {
                        setTeacherLocation({
                            latitude: pos.coords.latitude,
                            longitude: pos.coords.longitude
                        });
                        setLoadingLocation(false);
                        setShowQR(true);
                    },
                    () => {
                        toast.error(msg);
                        setLoadingLocation(false);
                        setLocationError(msg);
                    },
                    { enableHighAccuracy: false, timeout: 10000, maximumAge: 60000 }
                );
                return;
            }

            toast.error(msg);
            setLoadingLocation(false);
            setLocationError(msg);
        },
        { enableHighAccuracy: true, timeout: 10000, maximumAge: 10000 }
    );
  };
  
  const handleSkipLocation = () => {
      if (confirm("Without location, proxy detection will be disabled. Are you sure?")) {
          setShowQR(true);
      }
  };

  if (showQR && subjectId) {
    return (
      <AttendanceSession
        key={sessionKey}
        sessionId={actualSessionId}
        subjectId={subjectId}
        onClose={onClose}
        onSaved={onSaved}
        initialLocation={teacherLocation}
        {...fallback}
      />
    );
  }

  return (
    <div className="fixed inset-0 bg-[var(--overlay)] flex items-center justify-center z-50 backdrop-blur-sm">
      <div className="bg-[var(--bg-card)] rounded-2xl p-6 w-full max-w-md relative shadow-xl border border-[var(--border-color)] animate-in fade-in zoom-in duration-200">
        <button
          onClick={onClose}
          className="absolute top-4 right-4 text-[var(--text-body)]/80 hover:text-[var(--text-body)] cursor-pointer"
        >
          <X size={24} />
        </button>

        <h2 className="text-xl font-bold mb-4 text-[var(--text-main)]">Start Attendance</h2>

        <div className="flex flex-col gap-4">
          <p className="text-[var(--text-body)]">
            Values privacy? We only use location to verify students are within range.
            Click below to generate a rotating QR code.
          </p>
          
          <div className="p-3 bg-[var(--bg-secondary)] rounded-lg text-sm text-[var(--text-body)] flex gap-2 items-start">
             <MapPin size={16} className="mt-0.5 shrink-0 text-[var(--primary)]" />
             <span>Location access is required for smart proxy detection.</span>
          </div>

          {locationError && (
              <div className="p-3 bg-red-500/10 border border-red-500/20 rounded-lg text-sm text-red-500 flex gap-2 items-start">
                 <StartAttendanceModalIconError />
                 <span>{locationError}</span>
              </div>
          )}

          {!subjectId && <p role="alert">Select a subject on the attendance page to start.</p>}
          <button
            onClick={handleStartSession}
            disabled={loadingLocation || !subjectId}
            className="w-full py-3 bg-[var(--primary)] text-[var(--text-on-primary)] rounded-xl hover:bg-[var(--primary-hover)] transition font-medium shadow-md cursor-pointer flex justify-center items-center gap-2"
          >
            {loadingLocation ? (
                <>
                    <Loader2 size={20} className="animate-spin" />
                    Finding Location...
                </>
            ) : (
                locationError ? "Retry Location" : "Generate QR"
            )}
          </button>
          
          {locationError && (
              <button 
                onClick={handleSkipLocation}
                className="text-sm text-[var(--text-body)]/60 hover:text-[var(--text-body)] underline text-center pb-2"
              >
                  Skip location (No proxy check)
              </button>
          )}
        </div>
      </div>
    </div>
  );
}

function StartAttendanceModalIconError() {
    return (
        <svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="mt-0.5 shrink-0"><circle cx="12" cy="12" r="10"/><line x1="12" x2="12" y1="8" y2="12"/><line x1="12" x2="12.01" y1="16" y2="16"/></svg>
    )
}

StartAttendanceModal.propTypes = {
  sessionId: PropTypes.string,
  subjectId: PropTypes.string,
  onClose: PropTypes.func.isRequired,
  onSaved: PropTypes.func,
  mode: PropTypes.oneOf(["qr", "face"]),
  fallbackLabel: PropTypes.string,
  facePresentIds: PropTypes.arrayOf(PropTypes.string),
};

// Keep one native dialog above both boundaries. Hiding the view during
// confirmation preserves its owner, the live subscription and the active tab.
function AttendanceSession({ onClose, onSaved, ...session }) {
  const dialog = useRef(null);
  const previousFocus = useRef(null);
  const keep = useRef(null);
  const atRiskRef = useRef(false);
  const [confirming, setConfirming] = useState(false);
  const [lostSession, setLostSession] = useState(false);

  const requestClose = useCallback(() => {
    if (!atRiskRef.current) {
      onClose();
      return;
    }
    if (!confirming) previousFocus.current = document.activeElement;
    setConfirming(true);
  }, [confirming, onClose]);

  const cancel = (event) => {
    event.preventDefault();
    if (confirming) setConfirming(false);
    else requestClose();
  };

  // The modal makes page controls inert. Also guard browser-initiated exits
  // while the session is open, including when the owner itself has failed.
  useEffect(() => {
    const beforeUnload = (event) => {
      event.preventDefault();
      event.returnValue = "";
    };
    const onNavigate = (event) => {
      if (atRiskRef.current && event.navigationType === "traverse" &&
          event.destination.sameDocument && event.cancelable) {
        event.preventDefault();
        requestClose();
      }
    };
    window.addEventListener("beforeunload", beforeUnload);
    window.navigation?.addEventListener("navigate", onNavigate);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      window.navigation?.removeEventListener("navigate", onNavigate);
    };
  }, [requestClose]);

  useLayoutEffect(() => {
    const element = dialog.current;
    element.showModal();
    return () => element.close();
  }, []);

  useLayoutEffect(() => {
    if (confirming) {
      keep.current.focus();
    } else if (previousFocus.current) {
      const target = previousFocus.current;
      previousFocus.current = null;
      if (target.isConnected && dialog.current.contains(target)) target.focus();
      else dialog.current.querySelector("button")?.focus();
    }
  }, [confirming]);

  return (
    <dialog
      ref={dialog}
      aria-modal="true"
      aria-labelledby={confirming ? "discard-title" : "attendance-error-title attendance-live-title"}
      aria-describedby={confirming ? "discard-description" : "attendance-error-description"}
      className="m-0 h-dvh max-h-none w-full max-w-none bg-transparent p-0 backdrop:bg-[var(--overlay)]"
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation();
        if (event.repeat) event.preventDefault();
        else cancel(event);
      }}
      onCancel={cancel}
      onClose={(event) => {
        // Native cancel can be non-cancelable. Only a parent unmount should
        // close this dialog. Restore it if the browser closed it first.
        const element = event.currentTarget;
        if (element.isConnected && !element.open) {
          element.showModal();
          keep.current?.focus();
        }
      }}
    >
      <div hidden={confirming} className="h-full">
        <ErrorBoundary onClose={requestClose} onRetry={() => {
          atRiskRef.current = true;
          setLostSession(true);
        }}>
          <LiveAttendanceModal
            {...session}
            lostSession={lostSession}
            atRiskRef={atRiskRef}
            onClose={requestClose}
            onSaved={() => {
              onSaved?.();
              onClose();
            }}
          />
        </ErrorBoundary>
      </div>
      {confirming && (
        <div className="flex min-h-full items-center justify-center p-4">
          <div className="w-full max-w-md space-y-4 rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-6 shadow-lg">
            <h2 id="discard-title" className="text-xl font-bold text-[var(--text-main)]">Discard local check-ins?</h2>
            <p id="discard-description" className="text-[var(--text-body)]">
              Some attendance records may be missing. Closing this session will discard the check-ins currently held on this device. Review or record them manually before closing.
            </p>
            <p className="text-sm text-[var(--text-body)]">Closing sends no save or end-session request. The server session may remain open.</p>
            <div className="flex flex-col gap-3">
              <button ref={keep} type="button" onClick={() => setConfirming(false)}
                className="rounded-xl bg-[var(--primary)] px-4 py-2 font-semibold text-[var(--text-on-primary)]">
                Keep reviewing
              </button>
              <button type="button" onClick={onClose}
                className="rounded-xl border border-[var(--danger)] px-4 py-2 font-semibold text-[var(--danger)]">
                Discard local scans and close
              </button>
            </div>
          </div>
        </div>
      )}
    </dialog>
  );
}

AttendanceSession.propTypes = { onClose: PropTypes.func.isRequired };
