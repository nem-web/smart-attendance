import React, { useEffect, useState } from "react";
import socket from "../../socket";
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
  subjectName = "Attendance Session",
  initialLocation = null,
  endSessionTimeoutMs = 8000,
}) {
  const [scannedStudents, setScannedStudents] = useState([]);
  const [allStudents, setAllStudents] = useState([]);
  const [teacherLocation, setTeacherLocation] = useState(initialLocation);
  const [activeTab, setActiveTab] = useState("Present");
  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState(null);
  const flushStorageKey = `live_attendance_flushed_${sessionId}`;
  const isMounted = React.useRef(true);
  const isSavingRef = React.useRef(false);
  const sessionGenerationRef = React.useRef(null);
  const socketFlushedRef = React.useRef(null);

  // Timer state for QR refresh
  const [timeLeft, setTimeLeft] = useState(60);
  const [qrToken, setQrToken] = useState("");

  // Fetch all enrolled students
  useEffect(() => {
    const loadStudents = async () => {
      try {
        const students = await fetchSubjectStudents(subjectId);
        if (isMounted.current) {
          setAllStudents(students);
        }
      } catch (error) {
        console.error("Failed to load students:", error);
      }
    };
    if (subjectId) {
      loadStudents();
    }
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

  // Generate QR Token
  useEffect(() => {
    const generateToken = () => {
      const data = {
        subjectId,
        sessionId,
        date: new Date().toISOString(),
        token: `${sessionId}-${Date.now()}` // Unique token
      };
      setQrToken(JSON.stringify(data));
    };

    generateToken(); // Initial token

    const timer = setInterval(() => {
      setTimeLeft((prev) => {
        if (prev <= 1) {
          generateToken();
          return 60;
        }
        return prev - 1;
      });
    }, 1000);

    return () => clearInterval(timer);
  }, [sessionId, subjectId]);



  // Socket connection
  useEffect(() => {
    const onConnect = () => {
      sessionGenerationRef.current = null;
      const payload = { sessionId, subjectId };
      if (teacherLocation) {
          payload.latitude = teacherLocation.latitude;
          payload.longitude = teacherLocation.longitude;
      }
      socket.emit("join_session", payload, (ack) => {
        if (
          ack?.sessionId === sessionId &&
          ack?.generation !== undefined &&
          ack?.generation !== null
        ) {
          sessionGenerationRef.current = ack.generation;
        }
      });
    };

    const onSocketDisconnect = () => {
      sessionGenerationRef.current = null;
    };

    const onSessionJoined = (data) => {
      if (
        data?.sessionId === sessionId &&
        data?.generation !== undefined &&
        data?.generation !== null
      ) {
        sessionGenerationRef.current = data.generation;
      }
    };

    const onStudentScanned = (data) => {
      if (!data) return;
      const studentId = data.student?.id ?? data.studentId;
      const studentRoll = data.student?.roll ?? "";
      const normalized = {
        ...data,
        student: {
          id: studentId,
          name: data.student?.name || "Unknown",
          roll: studentRoll,
        },
        is_proxy_suspected:
          data.is_proxy_suspected !== undefined
            ? data.is_proxy_suspected
            : Boolean(data.isProxy),
      };
      setScannedStudents((prev) => {
        const duplicate = prev.some((s) => {
          if (studentId && s.student?.id) {
            return s.student.id === studentId;
          }
          return Boolean(studentRoll) && s.student?.roll === studentRoll;
        });
        if (duplicate) return prev;
        return [normalized, ...prev];
      });
    };

    const onSessionSaveError = (err) => {
      if (!isMounted.current || isSavingRef.current) return;
      const msg =
        err?.details ||
        err?.message ||
        "Some scans are still pending reconciliation.";
      setSaveError(msg);
      toast.error(msg);
    };

    const onScanError = (err) => {
      if (!isMounted.current || isSavingRef.current) return;
      if (err?.message) {
        toast.error(err.message);
      }
    };

    socket.on("connect", onConnect);
    socket.on("disconnect", onSocketDisconnect);
    socket.on("session_joined", onSessionJoined);
    socket.on("student_scanned", onStudentScanned);
    socket.on("session_save_error", onSessionSaveError);
    socket.on("scan_error", onScanError);

    if (socket.connected) {
      onConnect();
    } else {
      socket.connect();
    }

    // Safety warning on refresh/close
    const handleBeforeUnload = (e) => {
        e.preventDefault();
        e.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);

    return () => {
      socket.off("connect", onConnect);
      socket.off("disconnect", onSocketDisconnect);
      socket.off("session_joined", onSessionJoined);
      socket.off("student_scanned", onStudentScanned);
      socket.off("session_save_error", onSessionSaveError);
      socket.off("scan_error", onScanError);
      window.removeEventListener('beforeunload', handleBeforeUnload);
    };
  }, [sessionId, subjectId, teacherLocation]);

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
      const payload = { sessionId, subjectId };
      if (teacherLocation) {
        payload.latitude = teacherLocation.latitude;
        payload.longitude = teacherLocation.longitude;
      }
      socket.emit("join_session", payload, (ack) => {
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
    if (isSavingRef.current) return;
    isSavingRef.current = true;
    setIsSaving(true);
    setSaveError(null);

    const toastId = toast.loading("Saving attendance data...");

    try {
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

      // Calculate present and absent students
      const presentStudents = [];
      const absentStudents = [];

      allStudents.forEach((student) => {
        const studentId = student.student_id || student.id;
        const scan = scannedStudents.find(
          (s) =>
            (studentId && s.student?.id === studentId) ||
            (Boolean(student.roll) && s.student?.roll === student.roll)
        );
        let isProxy = false;

        if (scan) {
          if (scan.is_proxy_suspected !== undefined) {
            isProxy = scan.is_proxy_suspected;
          } else if (teacherLocation && scan.location) {
            const lat = scan.location.lat || scan.location.latitude;
            const lon =
              scan.location.lon || scan.location.lng || scan.location.longitude;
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

        if (scan && !isProxy) {
          presentStudents.push(studentId);
        } else {
          absentStudents.push(studentId);
        }
      });

      // Call API to confirm attendance
      const api = (await import("../../api/axiosClient")).default;
      await api.post("/attendance/confirm", {
        subject_id: subjectId,
        date: toLocalDate(),
        present_students: presentStudents,
        absent_students: absentStudents,
        preserve_existing_present: true,
      });

      try {
        window.sessionStorage?.removeItem(flushStorageKey);
      } catch {
        // Ignore storage errors
      }
      socketFlushedRef.current = null;

      if (isMounted.current) {
        toast.success("Session saved successfully!", { id: toastId });
        onClose();
      }
    } catch (error) {
      console.error("Failed to save session:", error);
      if (isMounted.current) {
        setSaveError("Failed to confirm attendance. Please retry.");
      }
      toast.error("Failed to save session. Please try again.", { id: toastId });
    } finally {
      isSavingRef.current = false;
      if (isMounted.current) {
        setIsSaving(false);
      }
    }
  };
  
  const handleMinimize = () => {
    if (isSavingRef.current) return;
    if (saveError) {
      toast.error("Pending scans remain. Please retry save before closing.");
      return;
    }
    // TODO: Implement true minimize (keep socket alive in background)
    // For now, we will just toast and close, but in full app this should dock.
    toast("Minimizing session...", { icon: 'ℹ️' });
    onClose(); 
  }

  const handleCloseAttempt = () => {
    if (isSavingRef.current) return;
    if (saveError) {
      toast.error("Pending scans remain. Please retry save before closing.");
      return;
    }
    onClose();
  };

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 backdrop-blur-sm p-0 md:p-4 animate-in fade-in duration-200 font-sans">
      <div className="bg-[var(--bg-card)] md:rounded-2xl w-full max-w-[1100px] h-full md:h-[80vh] flex flex-col shadow-2xl overflow-hidden relative border border-[var(--border-color)]">
        
        {/* Header */}
        <div className="px-4 md:px-6 py-4 md:py-5 flex justify-between items-start bg-[var(--bg-card)]">
          <div className="space-y-1">
            <h2 className="text-xl font-bold text-[var(--text-main)] tracking-tight">
              Live Attendance Session
            </h2>
            <p className="text-sm font-medium text-[var(--text-body)]">{subjectName} • {new Date().toLocaleDateString()}</p>
            <div className="flex items-center gap-3 mt-3">
                <span className="text-xs font-medium text-[var(--text-body)]">Session ID: {sessionId.slice(0, 8)}...</span>
                <div className="px-3 py-1 rounded-full text-xs font-bold bg-[var(--primary)]/10 text-[var(--primary)] flex items-center gap-1.5 ">
                    <ShieldCheck size={14} fill="currentColor" className="text-[var(--primary)]/20" strokeWidth={2} />
                    Secure QR mode
                </div>
            </div>
          </div>
          <button 
            onClick={handleCloseAttempt}
            disabled={isSaving}
            aria-label="Close modal"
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
                    Live • {scannedStudents.length} checked in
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
                                strokeDashoffset={904.78 - (904.78 * timeLeft) / 5}
                                strokeLinecap="round"
                            />
                         </svg>
                    </div>
                    
                    {/* White Card Container */}
                    <div className="relative p-6 bg-[var(--bg-card)] rounded-2xl shadow-xl shadow-[var(--primary)]/20 border border-[var(--bg-card)] z-10">
                        <RotatingQR 
                           token={qrToken} 
                           onClose={() => {}} 
                           compact={true} 
                        />
                    </div>
                </div>
                {/* Timer Text */}
                <p className="text-[var(--warning)] font-bold text-xs mt-6 relative z-10">Code refreshes in: {timeLeft.toString().padStart(2, '0')}s</p>
            </div>

            <div className="mt-auto flex items-end justify-between text-xs text-[var(--text-body)] relative z-10 w-full mb-1">
                <div className="flex items-start gap-1.5 max-w-[160px]">
                    <div className="mt-0.5 text-[var(--primary)]">
                        <Info size={14} />
                    </div>
                    <p className="leading-tight text-[var(--text-body)] font-medium">Ask students to scan from the Student app</p>
                </div>
                <span className="opacity-40 font-bold text-[10px]">Auto-rotate every 60s</span>
            </div>
            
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
                            const scan = scannedStudents.find(s => s.student.roll === student.roll || s.student.id === studentId);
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
                                                Absent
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
                                    key={scan.student.roll || scan.student.id || scan.timestamp} 
                                    className={`flex items-center justify-between p-3 rounded-lg transition-all duration-300 animate-in slide-in-from-top-2 border ${
                                        isProxy ? 'bg-[var(--danger)]/10 border-[var(--danger)]/10' : 'bg-[var(--success)]/10 border-[var(--success)]/10'
                                    }`}
                                >
                                    <div className="flex items-center gap-3">
                                        <div className="relative">
                                            <div className="w-9 h-9 rounded-full bg-[var(--bg-secondary)] overflow-hidden border border-[var(--bg-card)] shadow-sm">
                                                {/* Avatar: Ideally fetch from DB/URL */}
                                                 <img 
                                                    src={`https://api.dicebear.com/7.x/notionists/svg?seed=${scan.student.name}`} 
                                                    alt="avatar"
                                                    className="w-full h-full object-cover"
                                                 />
                                            </div>
                                        </div>
                                        <div className="flex flex-col">
                                            <h4 className="font-bold text-[var(--text-main)] text-sm leading-tight">{scan.student.name}</h4>
                                            <p className="text-[10px] text-[var(--text-body)] font-medium flex items-center gap-1">
                                                Roll {scan.student.roll} • <span className="text-[var(--text-body)]/40">•</span> <span className="text-[var(--text-body)]/60">{formatTimeAgo(scan.timestamp)}</span>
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
            <div className="text-center sm:text-left">
                 <p className="font-bold text-[var(--text-main)] text-sm">Stop & save to lock this session.</p>
                 <p className="text-xs text-[var(--text-body)] font-medium">Students who haven&apos;t scanned will remain marked absent until updated manually.</p>
            </div>
            <div className="flex gap-3 w-full sm:w-auto">
                <button 
                    onClick={handleMinimize}
                    disabled={isSaving}
                    className="flex-1 sm:flex-none justify-center px-4 py-2 rounded-lg bg-[var(--bg-secondary)] text-[var(--text-body)] font-bold hover:opacity-80 disabled:opacity-50 transition flex items-center gap-2 text-sm"
                >
                    <Minimize2 size={16} /> Minimize
                </button>
                <button 
                    onClick={handleStopAndSave}
                    disabled={isSaving}
                    className="flex-1 sm:flex-none justify-center px-5 py-2 rounded-lg bg-[var(--danger)] text-white font-bold hover:opacity-90 disabled:opacity-50 transition shadow-lg shadow-[var(--danger)]/20 flex items-center gap-2 text-sm"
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
  endSessionTimeoutMs: PropTypes.number,
};
