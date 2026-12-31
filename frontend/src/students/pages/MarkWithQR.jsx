import React, { useState, useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import {
    ArrowLeft,
    CheckCircle2,
    XCircle,
    Loader2,
    MapPin,
    QrCode,
    ShieldCheck,
    Navigation
} from "lucide-react";
import api from "../../api/axiosClient";
import QRScanner from "../components/QRScanner";
import DeviceBindingOTPModal from "../../components/DeviceBindingOtpModal";
import { authenticateDevice } from "../../api/webauthn";

const MAX_LOCATION_AGE_MS = 60000;

function locate(enableHighAccuracy) {
    return new Promise((resolve, reject) => {
        navigator.geolocation.getCurrentPosition(resolve, reject, {
            enableHighAccuracy,
            timeout: 10000,
            maximumAge: enableHighAccuracy ? 10000 : MAX_LOCATION_AGE_MS,
        });
    });
}

export default function MarkWithQR() {
    const navigate = useNavigate();
    const preparedScan = useRef(null);
    const [status, setStatus] = useState("idle"); // idle, scanning, geolocating, submitting, success, error, verifying_bio
    const [errorMsg, setErrorMsg] = useState("");
    const [usedFallback, setUsedFallback] = useState(false);
    const [showDeviceBindingModal, setShowDeviceBindingModal] = useState(false);
    const [userEmail, setUserEmail] = useState("");

    // Device binding state validity: 5 minutes in milliseconds
    const DEVICE_BINDING_STATE_VALIDITY_MS = 5 * 60 * 1000;

    // Check if device binding is required on mount
    useEffect(() => {
        const deviceBindingState = sessionStorage.getItem("deviceBindingRequired");
        if (deviceBindingState) {
            const { timestamp } = JSON.parse(deviceBindingState);
            // Show modal if the error was recent (within last 5 minutes)
            if (Date.now() - timestamp < DEVICE_BINDING_STATE_VALIDITY_MS) {
                const user = JSON.parse(localStorage.getItem("user") || "{}");
                setUserEmail(user.email || "");
                setShowDeviceBindingModal(true);
            }
        }
    }, [DEVICE_BINDING_STATE_VALIDITY_MS]);

    const startScanning = async () => {
        preparedScan.current = null;
        setErrorMsg("");
        if (!navigator.geolocation) {
            setStatus("error");
            setErrorMsg("Geolocation is not supported by your browser.");
            return;
        }

        // Start WebAuthn from the button click, before the QR lifetime matters.
        setStatus("verifying_bio");
        let credential;
        try {
            credential = await authenticateDevice();
            if (!credential) throw new Error("No device proof received.");
        } catch (error) {
            setStatus("error");
            const cancelled = error.name === "NotAllowedError" || /cancelled/i.test(error.message);
            setErrorMsg(cancelled
                ? "Biometric check cancelled. Attendance not marked."
                : `Device verification failed: ${error.message || "Unknown error"}`);
            return;
        }

        setStatus("geolocating");
        try {
            const position = await locate(true).catch((error) => {
                if (error.code != null && error.code === error.TIMEOUT) return locate(false);
                throw error;
            });
            const { latitude, longitude } = position.coords;
            preparedScan.current = {
                credential,
                location: { lat: latitude, lng: longitude },
                locatedAt: position.timestamp ?? Date.now(),
            };
            setStatus("scanning");
        } catch (error) {
            setStatus("error");
            setErrorMsg(error.code != null && error.code === error.PERMISSION_DENIED
                ? "Location access is required to verify you are in class."
                : "Could not retrieve your location. Check your GPS settings and try again.");
        }
    };

    const handleScanSuccess = async (qrToken) => {
        const scan = preparedScan.current;
        if (!scan) return;
        // Consume this preparation once. No permission prompts or GPS waits after decoding.
        preparedScan.current = null;
        if (!qrToken || Date.now() - scan.locatedAt > MAX_LOCATION_AGE_MS) {
            setStatus("error");
            setErrorMsg(qrToken
                ? "Your location is out of date. Please verify again and rescan."
                : "Could not read the QR code. Please scan again.");
            return;
        }

        setStatus("submitting");
        try {
            const response = await api.post("/attendance/qr-mark", {
                qr_token: qrToken,
                location: scan.location,
                webauthn_credential: scan.credential,
            });
            setUsedFallback(response.data.method === "qr_fallback");
            setStatus(response.data.proxy_suspected ? "proxy" : "success");
            sessionStorage.removeItem("deviceBindingRequired");
        } catch (error) {
            const detail = error.response?.data?.detail;
            const message = typeof detail === "string" ? detail : "Unable to mark attendance. Scan the current code and try again.";
            if (error.response?.status === 403 && 
                message.includes("New device detected")) {
                // Get user email
                const user = JSON.parse(localStorage.getItem("user") || "{}");
                setUserEmail(user.email || "");
                
                // Show device binding modal
                setShowDeviceBindingModal(true);
                setStatus("idle");
            } else if (error.response?.status === 409 && /attendance already marked/i.test(message)) {
                setStatus("already-marked");
            } else {
                setStatus("error");
                setErrorMsg(message);
            }
        }
    };

    const handleDeviceBindingSuccess = () => {
        setShowDeviceBindingModal(false);
        sessionStorage.removeItem("deviceBindingRequired");
        startScanning();
    };

    return (
        <div className="min-h-screen bg-[var(--bg-primary)] flex flex-col font-sans text-[var(--text-main)]">
            {/* Header */}
            <header className="px-6 py-5 bg-[var(--bg-card)] border-b border-[var(--border-color)] flex items-center justify-between sticky top-0 z-10">
                <button
                    onClick={() => navigate(-1)}
                    className="p-2 -ml-2 text-[var(--text-body)]/80 hover:bg-[var(--bg-secondary)] rounded-full transition-colors"
                    aria-label="Go back"
                >
                    <ArrowLeft size={24} />
                </button>
                <h1 className="text-xl font-bold text-[var(--text-main)]">Mark Attendance</h1>
                <div className="w-10"></div> {/* Spacer */}
            </header>

            <main className="flex-1 p-6 flex flex-col items-center justify-center max-w-lg mx-auto w-full">

                {status === "idle" && (
                    <div className="space-y-8 text-center animate-in fade-in slide-in-from-bottom-4 duration-500">
                        <div className="relative mx-auto w-48 h-48 bg-[var(--action-info-bg)]/10 rounded-full flex items-center justify-center text-[var(--action-info-bg)] shadow-inner">
                            <QrCode size={80} strokeWidth={1.5} />
                            <div className="absolute -bottom-2 -right-2 bg-[var(--success)] text-[var(--text-on-primary)] p-3 rounded-2xl shadow-lg animate-bounce duration-[2000ms]">
                                <ShieldCheck size={28} />
                            </div>
                        </div>

                        <div className="space-y-3">
                            <h2 className="text-2xl font-black text-[var(--text-main)] leading-tight">Ready to check in?</h2>
                            <p className="text-[var(--text-body)]/80 text-sm max-w-xs mx-auto">
                                Approve your passkey and allow location access, then scan the code on your teacher&apos;s screen.
                            </p>
                        </div>

                        <div className="space-y-4">
                            <div className="flex items-center gap-3 text-xs font-bold text-[var(--text-body)]/80 uppercase tracking-widest justify-center">
                                <span className="w-8 h-px bg-[var(--border-color)]"></span>
                                Requirements
                                <span className="w-8 h-px bg-[var(--border-color)]"></span>
                            </div>
                            <div className="flex justify-center gap-6">
                                <div className="flex flex-col items-center gap-2">
                                    <div className="w-12 h-12 bg-[var(--bg-card)] rounded-2xl border border-[var(--border-color)]/40 shadow-sm flex items-center justify-center text-[var(--text-body)]/80">
                                        <Navigation size={20} />
                                    </div>
                                    <span className="text-[10px] font-bold text-[var(--text-body)]/80">Live GPS</span>
                                </div>
                                <div className="flex flex-col items-center gap-2">
                                    <div className="w-12 h-12 bg-[var(--bg-card)] rounded-2xl border border-[var(--border-color)]/40 shadow-sm flex items-center justify-center text-[var(--text-body)]/80">
                                        <MapPin size={20} />
                                    </div>
                                    <span className="text-[10px] font-bold text-[var(--text-body)]/80">In Class</span>
                                </div>
                            </div>
                        </div>

                        <button
                            onClick={startScanning}
                            className="w-full bg-[var(--action-info-bg)]  hover:bg-[var(--action-info-hover)] active:scale-95 text-[var(--text-on-primary)] py-4 px-8 rounded-2xl font-bold shadow-xl shadow-black/10 transition-all flex items-center justify-center gap-3 text-lg"
                        >
                            <QrCode size={22} />
                            Allow Location & Scan
                        </button>
                    </div>
                )}

                {(status === "geolocating" || status === "submitting" || status === "verifying_bio") && (
                    <div className="text-center space-y-6">
                        <div className="relative">
                            <div className="w-24 h-24 border-4 border-[var(--border-color)]/40 border-t-[var(--action-info-bg)] rounded-full animate-spin mx-auto"></div>
                            <div className="absolute inset-0 flex items-center justify-center text-[var(--action-info-bg)]">
                                {status === "geolocating" ? <Navigation size={32} /> : status === "verifying_bio" ? <ShieldCheck size={32} /> : <Loader2 size={32} className="animate-spin" />}
                            </div>
                        </div>
                        <div className="space-y-2">
                            <h3 className="text-xl font-bold text-[var(--text-main)]">
                                {status === "geolocating" ? "Locating you..." : status === "verifying_bio" ? "Verify Identity" : "Processing..."}
                            </h3>
                            <p className="text-[var(--text-body)]/80 text-sm">
                                {status === "geolocating"
                                    ? "We’re checking your location before opening the camera."
                                    : status === "verifying_bio" ? "Approve the passkey request on your registered device." : "Hang tight, we&apos;re marking your attendance."}
                            </p>
                        </div>
                    </div>
                )}

                {status === "success" && (
                    <div className="text-center space-y-8 animate-in zoom-in duration-300">
                        <div className="w-24 h-24 bg-[var(--success)]/15 text-[var(--success)] rounded-full flex items-center justify-center mx-auto shadow-lg shadow-black/10">
                            <CheckCircle2 size={56} strokeWidth={2.5} />
                        </div>
                        <div className="space-y-4">
                            <h2 className="text-3xl font-black text-[var(--text-main)]">Success!</h2>
                            <p className="text-[var(--text-body)]">
                                Your attendance has been marked successfully. Have a great class!
                            </p>
                            {usedFallback && (
                                <p className="text-sm text-[var(--text-body)]">
                                    Checked in by QR because face recognition is unavailable in this class.
                                </p>
                            )}
                        </div>
                        <button
                            onClick={() => navigate("/student-dashboard")}
                            className="w-full bg-[var(--primary)] hover:bg-[var(--primary-hover)] text-[var(--text-on-primary)] py-4 px-8 rounded-2xl font-bold transition-all shadow-xl"
                        >
                            Back to Dashboard
                        </button>
                    </div>
                )}

                {status === "proxy" && (
                    <div className="text-center space-y-8 animate-in zoom-in duration-300">
                        <div className="w-24 h-24 bg-[var(--danger)]/15 text-[var(--danger)] rounded-full flex items-center justify-center mx-auto shadow-lg shadow-black/10">
                            <XCircle size={56} strokeWidth={2.5} />
                        </div>
                        <div className="space-y-4">
                            <h2 className="text-3xl font-black text-[var(--text-main)]">Location flagged</h2>
                            <p className="text-[var(--text-body)]">
                                You are too far from the classroom. Your check-in was recorded and flagged for review.
                            </p>
                        </div>
                        <button
                            onClick={() => navigate("/student-dashboard")}
                            className="w-full bg-[var(--danger)] hover:bg-[var(--danger)]/80 text-white py-4 px-8 rounded-2xl font-bold transition-all shadow-xl"
                        >
                            Back to Dashboard
                        </button>
                    </div>
                )}

                {status === "already-marked" && (
                    <div className="text-center space-y-8 animate-in zoom-in duration-300">
                         <div className="w-24 h-24 bg-[var(--action-info-bg)]/15 text-[var(--action-info-bg)] rounded-full flex items-center justify-center mx-auto shadow-lg shadow-black/10">
                             <CheckCircle2 size={56} strokeWidth={2.5} />
                         </div>
                         <div className="space-y-4">
                             <h2 className="text-3xl font-black text-[var(--text-main)]">Already Marked!</h2>
                             <p className="text-[var(--text-body)]">
                                 Attendance has already been recorded for this subject today.
                             </p>
                         </div>
                         <button
                             onClick={() => navigate("/student-dashboard")}
                             className="w-full bg-[var(--action-info-bg)] hover:bg-[var(--action-info-hover)] text-[var(--text-on-primary)] py-4 px-8 rounded-2xl font-bold transition-all shadow-xl"
                         >
                             Back to Dashboard
                         </button>
                    </div>
                )}

                {status === "error" && (
                    <div className="text-center space-y-8">
                        <div className="w-24 h-24 bg-[var(--danger)]/15 text-[var(--danger)] rounded-full flex items-center justify-center mx-auto shadow-lg shadow-black/10">
                            <XCircle size={56} strokeWidth={2.5} />
                        </div>
                        <div className="space-y-4">
                            <h2 className="text-3xl font-black text-[var(--text-main)]">Oops!</h2>
                            <div className="p-4 bg-[var(--danger)]/10 border border-[var(--danger)]/20 rounded-2xl text-[var(--danger)] text-sm leading-relaxed">
                                {errorMsg || "Something went wrong while marking your attendance."}
                            </div>
                        </div>
                        <div className="flex flex-col gap-3 w-full">
                            <button
                                onClick={startScanning}
                                className="w-full bg-[var(--action-info-bg)] hover:bg-[var(--action-info-hover)] text-[var(--text-on-primary)] py-4 px-8 rounded-2xl font-bold transition-all shadow-xl shadow-black/10"
                            >
                                Try Again
                            </button>
                            <button
                                onClick={() => navigate("/student-dashboard")}
                                className="w-full bg-[var(--bg-card)] border border-[var(--border-color)] text-[var(--text-body)] py-4 px-8 rounded-2xl font-bold transition-all"
                            >
                                Cancel
                            </button>
                        </div>
                    </div>
                )}

                {status === "scanning" && (
                    <QRScanner
                        onScanSuccess={handleScanSuccess}
                        onClose={() => {
                            preparedScan.current = null;
                            setStatus("idle");
                        }}
                    />
                )}

                {/* Device Binding OTP Modal */}
                {showDeviceBindingModal && (
                    <DeviceBindingOTPModal
                        isOpen={showDeviceBindingModal}
                        onClose={() => setShowDeviceBindingModal(false)}
                        onSuccess={handleDeviceBindingSuccess}
                        email={userEmail}
                    />
                )}
            </main>

            {/* Privacy Footer */}
            <footer className="p-8 text-center bg-[var(--bg-primary)] border-t border-[var(--border-color)]">
                <div className="flex items-center justify-center gap-2 text-[var(--text-body)]/80 mb-3">
                    <ShieldCheck size={16} />
                    <span className="text-xs font-bold uppercase tracking-widest">Secure Verification</span>
                </div>
                <p className="text-[10px] text-[var(--text-body)]/80 leading-relaxed max-w-[200px] mx-auto">
                    This app validates your session using live location and camera data to prevent proxy attendance.
                </p>
            </footer>
        </div>
    );
}
