import React, { useEffect, useState } from "react";
import api from "../../api/axiosClient";
import { createSocket } from "../../socket";
import ErrorBoundary from "../common/ErrorBoundary";
import useSignedQR from "./useSignedQR";
import RotatingQR from "./RotatingQR";
import { 
  X, 
  Minimize2, 
  Info,
  ShieldCheck,
  StopCircle,
  Users
} from "lucide-react";
import PropTypes from 'prop-types';
import toast from 'react-hot-toast';
import { fetchSubjectStudents } from "../../api/teacher";
import { toLocalDate } from "../../utils/localDate";

// Helper for distance calculation (Haversine formula)
const calculateDistance = (lat1, lon1, lat2, lon2) => {
  if (lat1 == null || lon1 == null || lat2 == null || lon2 == null) return null;
  const R = 6371e3; // metres
  const φ1 = lat1 * Math.PI/180;
  const φ2 = lat2 * Math.PI/180;
  const Δφ = (lat2-lat1) * Math.PI/180;
  const Δλ = (lon2-lon1) * Math.PI/180;

  const a = Math.sin(Δφ/2) * Math.sin(Δφ/2) +
          Math.cos(φ1) * Math.cos(φ2) *
          Math.sin(Δλ/2) * Math.sin(Δλ/2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1-a));

  return R * c; // in metres
};

const formatTimeAgo = (timestamp) => {
    if (!timestamp) return 'Just now';
    const diff = Date.now() - new Date(timestamp).getTime();
    const seconds = Math.floor(diff / 1000);
    if (seconds < 60) return 'Just now';
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    return new Date(timestamp).toLocaleDateString();
};

export default function LiveAttendanceModal({
  sessionId,
  subjectId,
  onClose,
  onSaved = onClose,
  atRiskRef,
  subjectName = "Attendance Session",
  initialLocation = null,
  lostSession = false,
  endSessionTimeoutMs = 8000,
  mode,
  fallbackLabel = null,
  facePresentIds = [],
}) {
  const [scannedStudents, setScannedStudents] = useState([]);
  const [allStudents, setAllStudents] = useState(null);
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState(null);
  const [socket] = useState(createSocket);
  // Keep the latest received event available even before React commits its render.
  const scansById = React.useRef(new Map());
  const confirmation = React.useRef(null);
  const saving = React.useRef(false);
  const sessionGenerationRef = React.useRef(null);
  const socketFlushedRef = React.useRef(null);
  const flushStorageKey = `live_attendance_flushed_${sessionId}`;
  const [teacherLocation, setTeacherLocation] = useState(initialLocation);

  const isMounted = React.useRef(true);

  const [generation, setGeneration] = useState(null);

  // Rejoining a room does not replay missed scans. Only a new session can
  // clear this flag. The ref also guards Stop before React renders the warning.
  const interrupted = React.useRef(lostSession);
  const [status, setStatus] = useState(lostSession ? "Interrupted" : "Connecting");

  useEffect(() => {
    if (!subjectId) return;
    let cancelled = false;
    fetchSubjectStudents(subjectId).then((students) => {
      if (cancelled) return;
      const roster = new Map();
      for (const student of students) {
        const id = student.student_id || student.id;
        if (id) roster.set(id, student);
      }
      setAllStudents([...roster.values()]);
    }).catch((error) => {
      if (cancelled) return;
      console.error("Failed to load students:", error);
      toast.error("Could not load students. Attendance cannot be saved.");
    });
    return () => { cancelled = true; };
  }, [subjectId]);

  // If no initialLocation provided, try to get it again on mount (fallback)
  useEffect(() => {
    isMounted.current = true;
    if (!teacherLocation && navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        (position) => {
          if (isMounted.current) {
            setTeacherLocation({
              latitude: position.coords.latitude,
              longitude: position.coords.longitude
            });
          }
        },
        (error) => {
            console.error("Error getting location:", error);
        },
        { enableHighAccuracy: true, timeout: 20000, maximumAge: 10000 }
      );
    }
    return () => { isMounted.current = false; };
  }, [teacherLocation]);

  const qr = useSignedQR(subjectId, sessionId, status === "Live" ? generation : null);

  // Scan events can omit the session ID. Own a separate connection so a
  // previous room cannot deliver scans to this session or the shared ML socket.
  useEffect(() => {
    if (!subjectId) return;
    const onConnect = () => {
      sessionGenerationRef.current = null;
      setGeneration(null);
      if (!interrupted.current && !confirmation.current) setStatus("Live");
      if (!confirmation.current || !socketFlushedRef.current) {
        socket.emit(
          "join_session",
          { sessionId, subjectId, ...(mode && { mode }), ...teacherLocation },
          (ack) => {
            if (
              ack?.sessionId === sessionId &&
              ack?.generation !== undefined &&
              ack?.generation !== null
            ) {
              sessionGenerationRef.current = ack.generation;
              setGeneration(ack.generation);
            }
          }
        );
      }
    };
    const onDisconnect = () => {
      sessionGenerationRef.current = null;
      setGeneration(null);
      if (!confirmation.current) {
        if (atRiskRef) atRiskRef.current = true;
        interrupted.current = true;
        setStatus("Interrupted");
      }
    };

    const onSessionJoined = (data) => {
      if (
        data?.sessionId === sessionId &&
        data?.generation !== undefined &&
        data?.generation !== null
      ) {
        sessionGenerationRef.current = data.generation;
        setGeneration(data.generation);
      }
    };

    const onStudentScanned = (data) => {
      if (confirmation.current) return;
      if (data?.sessionId && data.sessionId !== sessionId) return;
      if (data?.generation != null && data.generation !== sessionGenerationRef.current) return;
      if (data?.subjectId && data.subjectId !== subjectId) return;
      // The HTTP scan route sends student.id, the socket service sends studentId.
      const id = data?.student?.id || data?.studentId;
      if (typeof id !== "string" || !id.trim() || data.status === "Duplicate") return;
      const scan = {
        ...data,
        student: {
          name: data.student?.name || "Unknown",
          roll: data.student?.roll ?? "",
          ...data.student,
          id,
        },
        is_proxy_suspected:
          data.is_proxy_suspected !== undefined
            ? data.is_proxy_suspected
            : Boolean(data.isProxy),
      };
      if (scansById.current.has(id)) return;
      if (atRiskRef) atRiskRef.current = true;
      scansById.current.set(id, scan);
      setScannedStudents((prev) => [scan, ...prev]);
    };

    const onSessionSaveError = (err) => {
      if (!isMounted.current || saving.current) return;
      const msg =
        err?.details ||
        err?.message ||
        "Some scans are still pending reconciliation.";
      setSaveError(msg);
      toast.error(msg);
    };

    const onScanError = (err) => {
      if (!isMounted.current || saving.current) return;
      if (err?.message) {
        toast.error(err.message);
      }
    };

    socket.on("student_scanned", onStudentScanned);
    socket.on("session_joined", onSessionJoined);
    socket.on("session_save_error", onSessionSaveError);
    socket.on("scan_error", onScanError);
    socket.on("connect", onConnect);
    socket.on("disconnect", onDisconnect);
    if (socket.connected) onConnect();
    else socket.connect();

    return () => {
      socket.off("student_scanned", onStudentScanned);
      socket.off("session_joined", onSessionJoined);
      socket.off("session_save_error", onSessionSaveError);
      socket.off("scan_error", onScanError);
      socket.off("connect", onConnect);
      socket.off("disconnect", onDisconnect);
    };
  }, [socket, sessionId, subjectId, mode, teacherLocation, atRiskRef]);

  useEffect(() => () => { socket.disconnect(); }, [socket]);

  const ensureSocketConnected = () =>
    new Promise((resolve) => {
      if (socket.connected) {
        resolve(true);
        return;
      }

      let settled = false;
      const finish = (connected) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        socket.off("connect", onConnected);
        resolve(connected);
      };

      const onConnected = () => finish(true);

      const timer = setTimeout(() => {
        finish(Boolean(socket.connected));
      }, Math.min(1500, endSessionTimeoutMs));

      socket.on("connect", onConnected);
      socket.connect();
    });

  const recoverSessionGeneration = () =>
    new Promise((resolve) => {
      if (
        sessionGenerationRef.current !== null &&
        sessionGenerationRef.current !== undefined
      ) {
        resolve(sessionGenerationRef.current);
        return;
      }
      if (!socket.connected) {
        resolve(null);
        return;
      }

      let settled = false;
      const finish = (gen) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        socket.off("session_joined", onJoined);
        resolve(gen ?? null);
      };

      const onJoined = (data) => {
        if (
          data?.sessionId === sessionId &&
          data?.generation !== undefined &&
          data?.generation !== null
        ) {
          sessionGenerationRef.current = data.generation;
          finish(data.generation);
        }
      };

      const timer = setTimeout(() => {
        finish(sessionGenerationRef.current);
      }, Math.min(1500, endSessionTimeoutMs));

      socket.on("session_joined", onJoined);
      socket.emit("join_session", { sessionId, subjectId, ...(mode && { mode }), ...teacherLocation }, (ack) => {
        if (
          ack?.sessionId === sessionId &&
          ack?.generation !== undefined &&
          ack?.generation !== null
        ) {
          sessionGenerationRef.current = ack.generation;
          finish(ack.generation);
        }
      });
    });

  const isGenerationAlreadyFlushed = (generation) => {
    if (generation === null || generation === undefined) return false;
    if (socketFlushedRef.current === generation) return true;
    try {
      return (
        typeof window !== "undefined" &&
        window.sessionStorage?.getItem(flushStorageKey) === String(generation)
      );
    } catch {
      return false;
    }
  };

  const emitEndSessionWithAck = async () => {
    const connected = await ensureSocketConnected();
    if (!connected) {
      return {
        ok: false,
        status: "disconnected",
        details: "Socket is disconnected. Reconnect and retry save.",
      };
    }

    const generation = await recoverSessionGeneration();
    if (generation === null || generation === undefined) {
      return {
        ok: false,
        status: "missing_generation",
        details:
          "Session lifecycle handshake is still syncing. Please retry.",
      };
    }

    if (isGenerationAlreadyFlushed(generation)) {
      socketFlushedRef.current = generation;
      return { ok: true, status: "already_flushed", generation };
    }

    return new Promise((resolve) => {
      let settled = false;
      const finish = (res) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        socket.off("disconnect", onDisconnect);
        resolve(res);
      };

      const onDisconnect = () => {
        finish({
          ok: false,
          status: "disconnected",
          details: "Connection lost while saving session. Please retry.",
        });
      };

      const timer = setTimeout(() => {
        finish({
          ok: false,
          status: "timeout",
          details: "Timed out waiting for session save confirmation. Please retry.",
        });
      }, endSessionTimeoutMs);

      socket.on("disconnect", onDisconnect);
      socket.emit("end_session", { sessionId, generation }, (ack) => {
        finish(
          ack
            ? { ...ack, generation }
            : { ok: false, status: "error", details: "Session save failed." }
        );
      });
    });
  };

  const handleStopAndSave = async () => {
    if (!subjectId || saving.current || !allStudents?.length) return;
    if (interrupted.current && !confirmation.current) return;
    if (atRiskRef) atRiskRef.current = true;
    saving.current = true;
    setIsSaving(true);
    setSaveError(null);
    const toastId = toast.loading("Saving attendance data...");

    try {
      // Freeze one confirmation at Stop. A failed request can retry the same
      // snapshot without re-ending the session or accepting late room events.
      if (!confirmation.current) {
        const presentStudents = [];
        const absentStudents = [];
        const recognised = new Set(facePresentIds);

        allStudents.forEach((student) => {
            const studentId = student.student_id || student.id;
            const scan = scansById.current.get(studentId);
            let isProxy = false;

            if (scan) {
                if (scan.is_proxy_suspected !== undefined) {
                    isProxy = scan.is_proxy_suspected;
                } else if (teacherLocation && scan.location) {
                    const lat = scan.location.lat || scan.location.latitude;
                    const lon = scan.location.lon || scan.location.lng || scan.location.longitude;
                    if (lat && lon) {
                        const distance = calculateDistance(
                            teacherLocation.latitude,
                            teacherLocation.longitude,
                            lat,
                            lon
                        );
                        if (distance > 50) isProxy = true;
                    }
                }
            }

            if ((scan && !isProxy) || recognised.has(studentId)) {
                presentStudents.push(studentId);
            } else {
                absentStudents.push(studentId);
            }
        });

        confirmation.current = {
          subject_id: subjectId,
          date: toLocalDate(),
          present_students: presentStudents,
          absent_students: absentStudents,
          preserve_existing_present: true,
        };
        setStatus("Stopped");
      }

      const currentGen = sessionGenerationRef.current;
      const alreadyFlushedInMemory =
        currentGen !== null &&
        currentGen !== undefined &&
        socketFlushedRef.current === currentGen;

      if (!alreadyFlushedInMemory) {
        const ack = await emitEndSessionWithAck();
        if (!ack || ack.ok === false || ack.message === "Session not saved") {
          const isPending =
            ack?.status === "reconciliation_pending" || ack?.status_code === 409;
          const errMsg = isPending
            ? `Some scans are still pending reconciliation (${ack?.pending ?? 1} pending). Resolve the conflict and retry.`
            : ack?.details || ack?.message || "Failed to flush live scans. Please retry.";
          if (isMounted.current) {
            setSaveError(errMsg);
          }
          toast.error(errMsg, { id: toastId });
          return;
        }
        const flushedGen = ack.generation ?? sessionGenerationRef.current;
        if (flushedGen !== null && flushedGen !== undefined) {
          socketFlushedRef.current = flushedGen;
          try {
            window.sessionStorage?.setItem(flushStorageKey, String(flushedGen));
          } catch {
            // Ignore storage errors
          }
        }
      }

      await api.post("/attendance/confirm", confirmation.current);
      try {
        window.sessionStorage?.removeItem(flushStorageKey);
      } catch {
        // Ignore storage errors
      }
      socketFlushedRef.current = null;

      toast.success("Session saved successfully!", { id: toastId });
      if (isMounted.current) onSaved();
    } catch (error) {
      console.error("Failed to save session:", error);
      if (isMounted.current) {
        setSaveError("Failed to confirm attendance. Please retry.");
      }
      toast.error("Failed to save session. Please try again.", { id: toastId });
    } finally {
      saving.current = false;
      if (isMounted.current) setIsSaving(false);
    }
  };

  const handleCloseAttempt = () => {
    if (saving.current) return;
    if (saveError && !atRiskRef) {
      toast.error("Pending scans remain. Please retry save before closing.");
      return;
    }
    onClose();
  };

  const enrolled = new Set(allStudents?.map(student => student.student_id || student.id));
  // A failed render must not tear down the roster, scan listener or pending save.
  return (
    <ErrorBoundary onClose={handleCloseAttempt}>
      <LiveAttendanceView
        sessionId={sessionId}
        subjectName={subjectName}
        onClose={handleCloseAttempt}
        teacherLocation={teacherLocation}
        allStudents={allStudents ?? []}
        status={status}
        scannedStudents={scannedStudents.filter(scan => enrolled.has(scan.student.id))}
        qr={qr}
        fallbackLabel={fallbackLabel}
        facePresentCount={facePresentIds.length}
        handleStopAndSave={handleStopAndSave}
        isSaving={isSaving}
        saveError={saveError}
      />
    </ErrorBoundary>
  );
}

function LiveAttendanceView({
  sessionId, subjectName, onClose, teacherLocation, allStudents, scannedStudents,
  qr, handleStopAndSave, isSaving, status, saveError, fallbackLabel, facePresentCount,
}) {
  const incomplete = status === "Interrupted";
  const [activeTab, setActiveTab] = useState("Present");

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 backdrop-blur-sm p-0 md:p-4 animate-in fade-in duration-200 font-sans">
      <div className="bg-[var(--bg-card)] md:rounded-2xl w-full max-w-[1100px] h-full md:h-[80vh] flex flex-col shadow-2xl overflow-hidden relative border border-[var(--border-color)]">
        
        {/* Header */}
        <div className="px-4 md:px-6 py-4 md:py-5 flex justify-between items-start bg-[var(--bg-card)]">
          <div className="space-y-1">
            <h2 id="attendance-live-title" className="text-xl font-bold text-[var(--text-main)] tracking-tight">
              Live Attendance Session
            </h2>
            <p className="text-sm font-medium text-[var(--text-body)]">{subjectName} • {new Date().toLocaleDateString()}</p>
            <div className="flex items-center gap-3 mt-3">
                <span className="text-xs font-medium text-[var(--text-body)]">Session ID: {sessionId.slice(0, 8)}...</span>
                <div className="px-3 py-1 rounded-full text-xs font-bold bg-[var(--primary)]/10 text-[var(--primary)] flex items-center gap-1.5 ">
                    <ShieldCheck size={14} fill="currentColor" className="text-[var(--primary)]/20" strokeWidth={2} />
                    {fallbackLabel ? "QR fallback" : "Secure QR mode"}
                </div>
            </div>
            {fallbackLabel && (
              <p className="text-xs text-[var(--text-body)] mt-2">
                {fallbackLabel}
                {facePresentCount > 0 &&
                  ` Students already recognised by face (${facePresentCount}) will be saved as present.`}
              </p>
            )}
          </div>
          <button 
            onClick={onClose}
            autoFocus
            disabled={isSaving}
            aria-label="Close attendance"
            className="p-1.5 hover:bg-[var(--bg-secondary)] rounded-full text-[var(--text-body)]/60 hover:text-[var(--text-body)] disabled:opacity-50 transition-colors"
          >
            <X size={20} />
          </button>
        </div>

        {/* Main Content - Split Screen */}
        <div className="flex-1 flex flex-col md:flex-row overflow-y-auto md:overflow-hidden px-4 md:px-6 pb-4 gap-4 md:gap-6">
          
          {/* Left Panel: QR & Controls */}
          <div className="w-full md:w-5/12 flex flex-col h-auto md:h-full min-h-[400px] shrink-0 bg-[var(--primary)]/5 rounded-3xl p-4 md:p-6 relative overflow-hidden border border-[var(--primary)]/10">
             
            <div className="flex justify-between items-center mb-4 relative z-10 w-full">
                <h3 className="font-semibold text-[var(--text-body)] text-sm">Teacher command center</h3>
                <div className="px-2.5 py-1 bg-[var(--success)]/10 text-[var(--success)] text-[10px] font-bold rounded-full flex items-center gap-1.5 shadow-sm border border-[var(--success)]/20">
                    <span className="w-1.5 h-1.5 rounded-full bg-[var(--success)] animate-pulse"></span>
                    {status} • {scannedStudents.length} checked in
                </div>
            </div>

            <div className="flex-1 flex flex-col items-center justify-center relative z-10 mb-8 scale-75 sm:scale-90 md:scale-100 origin-center transition-transform">
                <div className="relative">
                    {/* Rotating Time Indicator (SVG Ring) */}
                    <div className="absolute -inset-4 flex items-center justify-center pointer-events-none">
                         <svg className="w-[300px] h-[300px] -rotate-90">
                            {/* Background Track */}
                            <circle 
                                cx="150" cy="150" r="144" 
                                className="stroke-[var(--primary)]/20 fill-none" 
                                strokeWidth="4"
                            />
                            {/* Animated Progress */}
                            <circle 
                                cx="150" cy="150" r="144" 
                                className="stroke-[var(--primary)] fill-none transition-all duration-1000 ease-linear shadow-[0_0_10px_rgba(var(--primary),0.5)]" 
                                strokeWidth="4"
                                strokeDasharray="904.78" // 2 * PI * 144
                                strokeDashoffset={904.78 * (1 - (qr.ttl ? Math.min(qr.seconds / qr.ttl, 1) : 0))}
                                strokeLinecap="round"
                            />
                         </svg>
                    </div>
                    
                    {/* White Card Container */}
                    <div className="relative p-6 bg-[var(--bg-card)] rounded-2xl shadow-xl shadow-[var(--primary)]/20 border border-[var(--bg-card)] z-10">
                        {status === "Live" ? (
                          qr.error ? <p role="alert" className="max-w-[200px]">{qr.error}</p> :
                          <RotatingQR token={qr.token} onClose={() => {}} compact />
                        ) : (
                          <p className="text-[var(--text-main)]">{incomplete ? "Check-ins paused" : status}</p>
                        )}
                    </div>
                </div>
                {/* Timer Text */}
                {status === "Live" && qr.token && (
                  <p className="text-[var(--warning)] font-bold text-xs mt-6 relative z-10">Code refreshes in: {qr.seconds.toString().padStart(2, '0')}s</p>
                )}
            </div>

            {status === "Live" && <div className="mt-auto flex items-end justify-between text-xs text-[var(--text-body)] relative z-10 w-full mb-1">
                <div className="flex items-start gap-1.5 max-w-[160px]">
                    <div className="mt-0.5 text-[var(--primary)]">
                        <Info size={14} />
                    </div>
                    <p className="leading-tight text-[var(--text-body)] font-medium">Ask students to scan from the Student app</p>
                </div>
            </div>}
            
            {/* Decorative background blur */}
            <div className="absolute top-1/2 left-1/2 -translate-x-1/2 -translate-y-1/2 w-64 h-64 bg-[var(--primary)]/20 rounded-full blur-3xl pointer-events-none"></div>
          </div>

          {/* Right Panel: Live Feed */}
          <div className="w-full md:w-7/12 flex flex-col h-[400px] md:h-full border border-[var(--border-color)] rounded-3xl bg-[var(--bg-card)] shadow-sm overflow-hidden shrink-0">
            <div className="px-4 md:px-6 pt-4 md:pt-6 pb-2">
                <div className="flex flex-col sm:flex-row justify-between items-start mb-4 md:mb-6 gap-2">
                    <div>
                        <h3 className="font-bold text-[var(--text-main)] text-base">Live check-in feed</h3>
                        <p className="text-xs text-[var(--text-body)] mt-1 font-medium">Newest scans appear at the top</p>
                    </div>
                    <div className="flex bg-[var(--bg-card)] gap-2 w-full sm:w-auto overflow-x-auto">
                        <button 
                            onClick={() => setActiveTab('Present')}
                            className={`flex-1 sm:flex-none whitespace-nowrap px-3 py-1 text-xs font-semibold rounded-full transition border ${activeTab === 'Present' ? 'bg-[var(--primary)]/10 text-[var(--primary)] border-[var(--primary)]/20' : 'text-[var(--text-body)] border-[var(--border-color)] hover:text-[var(--text-main)]'}`}
                        >
                            Present • {scannedStudents.length}
                        </button>
                        <button 
                            onClick={() => setActiveTab('All')}
                            className={`flex-1 sm:flex-none whitespace-nowrap px-3 py-1 text-xs font-semibold rounded-full transition border ${activeTab === 'All' ? 'bg-[var(--primary)]/10 text-[var(--primary)] border-[var(--primary)]/20' : 'text-[var(--text-body)] border-[var(--border-color)] hover:text-[var(--text-main)]'}`}
                        >
                            All students
                        </button>
                    </div>
                </div>
                
                <div className="flex justify-between text-[10px] font-bold text-[var(--text-body)] uppercase tracking-widest mb-2 border-b border-[var(--border-color)] pb-2">
                    <span className="pl-2">Student</span>
                    <span className="pr-2">Status</span>
                </div>
            </div>

            <div className="flex-1 overflow-y-auto px-4 pb-4 space-y-2 custom-scrollbar">
                {activeTab === 'All' ? (
                     allStudents.length === 0 ? (
                        <div className="h-full flex flex-col items-center justify-center text-[var(--text-body)] gap-3">
                            <Users size={32} strokeWidth={1.5} className="opacity-30" />
                            <p className="text-sm font-medium opacity-60">No students enrolled</p>
                        </div>
                     ) : (
                        allStudents.map((student) => {
                            const studentId = student.student_id || student.id;
                            const scan = scannedStudents.find(s => s.student.id === studentId);
                            const isPresent = !!scan;
                            let isProxy = false;

                            if (isPresent) {
                                if (scan.is_proxy_suspected !== undefined) {
                                    isProxy = scan.is_proxy_suspected;
                                } else if (teacherLocation && scan.location) {
                                    const lat = scan.location.lat || scan.location.latitude;
                                    const lon = scan.location.lon || scan.location.lng || scan.location.longitude;
                                    if (lat && lon) {
                                        const distance = calculateDistance(
                                            teacherLocation.latitude, 
                                            teacherLocation.longitude,
                                            lat,
                                            lon
                                        );
                                        if (distance > 50) isProxy = true;
                                    }
                                }
                            }
                            
                            return (
                                <div 
                                    key={studentId || student.roll} 
                                    className={`flex items-center justify-between p-3 rounded-lg transition-all duration-300 border ${
                                        isPresent 
                                            ? (isProxy ? 'bg-[var(--danger)]/10 border-[var(--danger)]/10' : 'bg-[var(--success)]/10 border-[var(--success)]/10')
                                            : 'bg-[var(--bg-secondary)] border-[var(--border-color)]'
                                    }`}
                                >
                                    <div className="flex items-center gap-3">
                                        <div className="relative">
                                            <div className="w-9 h-9 rounded-full bg-[var(--bg-card)] overflow-hidden border border-[var(--border-color)] shadow-sm">
                                                 <img 
                                                    src={`https://api.dicebear.com/7.x/notionists/svg?seed=${student.name}`} 
                                                    alt="avatar"
                                                    className="w-full h-full object-cover"
                                                 />
                                            </div>
                                        </div>
                                        <div className="flex flex-col">
                                            <h4 className="font-bold text-[var(--text-main)] text-sm leading-tight">{student.name}</h4>
                                            <p className="text-[10px] text-[var(--text-body)] font-medium">
                                                Roll {student.roll}
                                            </p>
                                        </div>
                                    </div>
                                    
                                    <div className="">
                                        {isPresent ? (
                                            isProxy ? (
                                                <span className="px-3 py-1 bg-[var(--danger)]/10 text-[var(--danger)] rounded-lg text-xs font-bold">
                                                    Proxy
                                                </span>
                                            ) : (
                                                <span className="px-3 py-1 bg-[var(--success)]/20 text-[var(--success)] rounded-lg text-xs font-bold">
                                                    Present
                                                </span>
                                            )
                                        ) : (
                                            <span className="px-3 py-1 bg-[var(--text-body)]/10 text-[var(--text-body)] rounded-lg text-xs font-bold opacity-60">
                                                {incomplete ? "Unverified" : "Absent"}
                                            </span>
                                        )}
                                    </div>
                                </div>
                            );
                        })
                     )
                ) : (
                    scannedStudents.length === 0 ? (
                        <div className="h-full flex flex-col items-center justify-center text-[var(--text-body)] gap-3">
                            <div className="w-12 h-12 bg-[var(--bg-secondary)] rounded-full flex items-center justify-center">
                                <Users size={20} className="opacity-30" />
                            </div>
                            <p className="text-xs font-medium opacity-50">Waiting for scans...</p>
                        </div>
                    ) : (
                        scannedStudents.map((scan) => {
                            const student = allStudents.find(
                              (entry) => (entry.student_id || entry.id) === scan.student.id
                            ) ?? scan.student;
                            let isProxy = false;

                            // Check for location data (supports {lat, lon} or {lat, lng} or {latitude, longitude})
                            const lat = scan.location?.lat || scan.location?.latitude;
                            const lon = scan.location?.lon || scan.location?.lng || scan.location?.longitude;

                            if (scan.is_proxy_suspected !== undefined) {
                                isProxy = scan.is_proxy_suspected;
                            } else if (teacherLocation && lat && lon) {
                                const distance = calculateDistance(
                                    teacherLocation.latitude, 
                                    teacherLocation.longitude,
                                    lat,
                                    lon
                                );
                                if (distance > 50) isProxy = true; 
                            }
    
                            return (
                                <div 
                                    key={scan.student.id}
                                    className={`flex items-center justify-between p-3 rounded-lg transition-all duration-300 animate-in slide-in-from-top-2 border ${
                                        isProxy ? 'bg-[var(--danger)]/10 border-[var(--danger)]/10' : 'bg-[var(--success)]/10 border-[var(--success)]/10'
                                    }`}
                                >
                                    <div className="flex items-center gap-3">
                                        <div className="relative">
                                            <div className="w-9 h-9 rounded-full bg-[var(--bg-secondary)] overflow-hidden border border-[var(--bg-card)] shadow-sm">
                                                {/* Avatar: Ideally fetch from DB/URL */}
                                                 <img 
                                                    src={`https://api.dicebear.com/7.x/notionists/svg?seed=${student.name}`}
                                                    alt="avatar"
                                                    className="w-full h-full object-cover"
                                                 />
                                            </div>
                                        </div>
                                        <div className="flex flex-col">
                                            <h4 className="font-bold text-[var(--text-main)] text-sm leading-tight">{student.name}</h4>
                                            <p className="text-[10px] text-[var(--text-body)] font-medium flex items-center gap-1">
                                                Roll {student.roll} • <span className="text-[var(--text-body)]/40">•</span> <span className="text-[var(--text-body)]/60">{formatTimeAgo(scan.timestamp)}</span>
                                            </p>
                                        </div>
                                    </div>
                                    
                                    <div className="">
                                        {isProxy ? (
                                            <span className="px-3 py-1 bg-[var(--danger)]/10 text-[var(--danger)] rounded-lg text-xs font-bold">
                                                Proxy
                                            </span>
                                        ) : (
                                            <span className="px-3 py-1 bg-[var(--success)]/20 text-[var(--success)] rounded-lg text-xs font-bold">
                                                Present
                                            </span>
                                        )}
                                    </div>
                                </div>
                            );
                        })
                    )
                )}
            </div>
          </div>
        </div>

        {/* Footer */}
        {saveError && (
            <div
                role="alert"
                className="px-6 py-2.5 bg-[var(--danger)]/10 border-t border-[var(--danger)]/30 text-[var(--danger)] text-xs font-semibold"
            >
                {saveError}
            </div>
        )}
        <div className="px-6 py-4 border-t border-[var(--border-color)] bg-[var(--bg-card)] flex flex-col sm:flex-row justify-between items-center gap-4 z-20">
            {incomplete && !saveError ? (
              <p role="alert" className="text-sm font-semibold text-[var(--danger)]">
                Some check-ins may be missing. Saving is disabled. Review attendance manually before closing.
              </p>
            ) : (
              <div className="text-center sm:text-left">
                <p className="font-bold text-[var(--text-main)] text-sm">Stop & save to lock this session.</p>
                <p className="text-xs text-[var(--text-body)] font-medium">Students who haven&apos;t scanned will remain marked absent until updated manually.</p>
              </div>
            )}
            <div className="flex gap-3 w-full sm:w-auto">
                {!incomplete && <button
                    onClick={onClose}
                    disabled={isSaving}
                    className="flex-1 sm:flex-none justify-center px-4 py-2 rounded-lg bg-[var(--bg-secondary)] text-[var(--text-body)] font-bold hover:opacity-80 disabled:opacity-50 transition flex items-center gap-2 text-sm"
                >
                    <Minimize2 size={16} /> Minimize
                </button>}
                <button 
                    disabled={isSaving || !allStudents.length || (incomplete && !saveError)}
                    onClick={handleStopAndSave}
                    className="flex-1 sm:flex-none justify-center px-5 py-2 rounded-lg bg-[var(--danger)] text-white font-bold hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed transition shadow-lg shadow-[var(--danger)]/20 flex items-center gap-2 text-sm"
                >
                    <StopCircle size={16} /> {isSaving ? "Saving..." : saveError ? "Retry save" : "Stop & save"}
                </button>
            </div>
        </div>
      </div>
    </div>
  );
}

LiveAttendanceModal.propTypes = {
  sessionId: PropTypes.string.isRequired,
  subjectId: PropTypes.string.isRequired,
  onClose: PropTypes.func.isRequired,
  subjectName: PropTypes.string,
  initialLocation: PropTypes.object,
  lostSession: PropTypes.bool,
  atRiskRef: PropTypes.shape({ current: PropTypes.bool }),
  onSaved: PropTypes.func,
  endSessionTimeoutMs: PropTypes.number,
};

LiveAttendanceView.propTypes = {
  sessionId: PropTypes.string.isRequired,
  subjectName: PropTypes.string.isRequired,
  onClose: PropTypes.func.isRequired,
  teacherLocation: PropTypes.object,
  allStudents: PropTypes.array.isRequired,
  status: PropTypes.oneOf(["Live", "Stopped", "Connecting", "Interrupted"]).isRequired,
  scannedStudents: PropTypes.array.isRequired,
  qr: PropTypes.shape({
    token: PropTypes.string.isRequired,
    seconds: PropTypes.number.isRequired,
    ttl: PropTypes.number.isRequired,
    error: PropTypes.string.isRequired,
  }).isRequired,
  handleStopAndSave: PropTypes.func.isRequired,
  isSaving: PropTypes.bool.isRequired,
  saveError: PropTypes.string,
};
