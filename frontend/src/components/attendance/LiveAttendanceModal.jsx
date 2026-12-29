import React, { useEffect, useState } from "react";
import api from "../../api/axiosClient";
import { createSocket } from "../../socket";
import ErrorBoundary from "../common/ErrorBoundary";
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

export default function LiveAttendanceModal({ sessionId, subjectId, onClose, onSaved = onClose, atRiskRef, subjectName = "Attendance Session", initialLocation = null, lostSession = false }) {
  const [scannedStudents, setScannedStudents] = useState([]);
  const [allStudents, setAllStudents] = useState(null);
  const [isSaving, setIsSaving] = useState(false);
  const [socket] = useState(createSocket);
  // Keep the latest received event available even before React commits its render.
  const scansById = React.useRef(new Map());
  const confirmation = React.useRef(null);
  const saving = React.useRef(false);
  const [teacherLocation, setTeacherLocation] = useState(initialLocation);

  const isMounted = React.useRef(true);

  // Timer state for QR refresh
  const [timeLeft, setTimeLeft] = useState(60);
  const [qrToken, setQrToken] = useState("");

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

  // Scan events can omit the session ID. Own a separate connection so a
  // previous room cannot deliver scans to this session or the shared ML socket.
  useEffect(() => {
    if (!subjectId) return;
    const onConnect = () => {
      if (!interrupted.current && !confirmation.current) setStatus("Live");
      if (!confirmation.current) socket.emit("join_session", { sessionId, subjectId, ...teacherLocation });
    };
    const onDisconnect = () => {
      if (atRiskRef) atRiskRef.current = true;
      interrupted.current = true;
      setStatus("Interrupted");
    };

    const onStudentScanned = (data) => {
      if (confirmation.current) return;
      if (data?.sessionId && data.sessionId !== sessionId) return;
      if (data?.subjectId && data.subjectId !== subjectId) return;
      // The HTTP scan route sends student.id, the socket service sends studentId.
      const id = data?.student?.id || data?.studentId;
      if (typeof id !== "string" || !id.trim() || data.status === "Duplicate") return;
      const scan = {
        ...data,
        student: { ...data.student, id },
        is_proxy_suspected: data.is_proxy_suspected ?? data.isProxy,
      };
      if (scansById.current.has(id)) return;
      if (atRiskRef) atRiskRef.current = true;
      scansById.current.set(id, scan);
      setScannedStudents((prev) => [scan, ...prev]);
    };

    socket.on("student_scanned", onStudentScanned);
    socket.on("connect", onConnect);
    socket.on("disconnect", onDisconnect);
    if (socket.connected) onConnect();
    else socket.connect();

    return () => {
      socket.off("student_scanned", onStudentScanned);
      socket.off("connect", onConnect);
      socket.off("disconnect", onDisconnect);
    };
  }, [socket, sessionId, subjectId, teacherLocation, atRiskRef]);

  useEffect(() => () => { socket.disconnect(); }, [socket]);

  const handleStopAndSave = async () => {
    if (!subjectId || saving.current || !allStudents?.length) return;
    if (interrupted.current || !socket.connected) return;
    if (atRiskRef) atRiskRef.current = true;
    saving.current = true;
    setIsSaving(true);
    const toastId = toast.loading("Saving attendance data...");

    try {
      // Freeze one confirmation at Stop. A failed request can retry the same
      // snapshot without re-ending the session or accepting late room events.
      if (!confirmation.current) {
        const presentStudents = [];
        const absentStudents = [];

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

            if (scan && !isProxy) {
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
        };
        setStatus("Stopped");
        socket.emit("end_session", { sessionId });
      }

      await api.post("/attendance/confirm", confirmation.current);
      toast.success("Session saved successfully!", { id: toastId });
      if (isMounted.current) onSaved();
    } catch (error) {
      saving.current = false;
      if (isMounted.current) setIsSaving(false);
      console.error("Failed to save session:", error);
      toast.error("Failed to save session. Please try again.", { id: toastId });
    }
  };

  const enrolled = new Set(allStudents?.map(student => student.student_id || student.id));
  // A failed render must not tear down the roster, scan listener or pending save.
  return (
    <ErrorBoundary onClose={onClose}>
      <LiveAttendanceView
        sessionId={sessionId}
        subjectName={subjectName}
        onClose={onClose}
        teacherLocation={teacherLocation}
        allStudents={allStudents ?? []}
        status={status}
        scannedStudents={scannedStudents.filter(scan => enrolled.has(scan.student.id))}
        timeLeft={timeLeft}
        qrToken={qrToken}
        handleStopAndSave={handleStopAndSave}
        isSaving={isSaving}
      />
    </ErrorBoundary>
  );
}

function LiveAttendanceView({
  sessionId, subjectName, onClose, teacherLocation, allStudents, scannedStudents,
  timeLeft, qrToken, handleStopAndSave, isSaving, status,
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
                    Secure QR mode
                </div>
            </div>
          </div>
          <button 
            onClick={onClose}
            autoFocus
            aria-label="Close attendance"
            className="p-1.5 hover:bg-[var(--bg-secondary)] rounded-full text-[var(--text-body)]/60 hover:text-[var(--text-body)] transition-colors"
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
                                strokeDashoffset={904.78 - (904.78 * timeLeft) / 5}
                                strokeLinecap="round"
                            />
                         </svg>
                    </div>
                    
                    {/* White Card Container */}
                    <div className="relative p-6 bg-[var(--bg-card)] rounded-2xl shadow-xl shadow-[var(--primary)]/20 border border-[var(--bg-card)] z-10">
                        {status === "Live" ? (
                          <RotatingQR token={qrToken} onClose={() => {}} compact />
                        ) : (
                          <p className="text-[var(--text-main)]">{incomplete ? "Check-ins paused" : status}</p>
                        )}
                    </div>
                </div>
                {/* Timer Text */}
                {status === "Live" && (
                  <p className="text-[var(--warning)] font-bold text-xs mt-6 relative z-10">Code refreshes in: {timeLeft.toString().padStart(2, '0')}s</p>
                )}
            </div>

            {status === "Live" && <div className="mt-auto flex items-end justify-between text-xs text-[var(--text-body)] relative z-10 w-full mb-1">
                <div className="flex items-start gap-1.5 max-w-[160px]">
                    <div className="mt-0.5 text-[var(--primary)]">
                        <Info size={14} />
                    </div>
                    <p className="leading-tight text-[var(--text-body)] font-medium">Ask students to scan from the Student app</p>
                </div>
                <span className="opacity-40 font-bold text-[10px]">Auto-rotate every 60s</span>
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
        <div className="px-6 py-4 border-t border-[var(--border-color)] bg-[var(--bg-card)] flex flex-col sm:flex-row justify-between items-center gap-4 z-20">
            {incomplete ? (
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
                    className="flex-1 sm:flex-none justify-center px-4 py-2 rounded-lg bg-[var(--bg-secondary)] text-[var(--text-body)] font-bold hover:opacity-80 transition flex items-center gap-2 text-sm"
                >
                    <Minimize2 size={16} /> Minimize
                </button>}
                <button 
                    disabled={isSaving || !allStudents.length || status === "Connecting" || incomplete}
                    onClick={handleStopAndSave}
                    className="flex-1 sm:flex-none justify-center px-5 py-2 rounded-lg bg-[var(--danger)] text-white font-bold hover:opacity-90 disabled:opacity-50 disabled:cursor-not-allowed transition shadow-lg shadow-[var(--danger)]/20 flex items-center gap-2 text-sm"
                >
                    <StopCircle size={16} /> Stop & save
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
};

LiveAttendanceView.propTypes = {
  sessionId: PropTypes.string.isRequired,
  subjectName: PropTypes.string.isRequired,
  onClose: PropTypes.func.isRequired,
  teacherLocation: PropTypes.object,
  allStudents: PropTypes.array.isRequired,
  status: PropTypes.oneOf(["Live", "Stopped", "Connecting", "Interrupted"]).isRequired,
  scannedStudents: PropTypes.array.isRequired,
  timeLeft: PropTypes.number.isRequired,
  qrToken: PropTypes.string.isRequired,
  handleStopAndSave: PropTypes.func.isRequired,
  isSaving: PropTypes.bool.isRequired,
};
