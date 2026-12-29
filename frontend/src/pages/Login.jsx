import React, { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Mail, Lock, Eye, EyeOff, Globe } from "lucide-react";
import { useTranslation } from "react-i18next";
import EnhancedThemeToggle from "../components/EnhancedThemeToggle";
import { updateOfflineSession } from "../utils/offlineStorage";
import { removeBrowserPushSubscription } from "../utils/pushSubscription";
// Make sure this path matches your actual file structure
import DeviceBindingOtpModal from "../components/DeviceBindingOtpModal"; 
import { getApiBaseUrl } from "../api/apiBase";

export default function Login() {
  const { t, i18n } = useTranslation();
  const [showPassword, setShowPassword] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [showOtpModal, setShowOtpModal] = useState(false);

  const changeLanguage = (lng) => {
    i18n.changeLanguage(lng);
  };

  const [remember, setRemeber] = useState(false);
  const navigate = useNavigate();


  const apiUrl = getApiBaseUrl();


  // Google Login
  const googleLogin = () => {
    window.location.href = `${apiUrl}/auth/google`;
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError("");

    try {
      const res = await fetch(`${apiUrl}/auth/login`, {
        method: "POST",
        headers: {
          "Content-type": "application/json",
          // Send existing device UUID if it exists
          "X-Device-ID": localStorage.getItem("device_uuid") || "",
        },
        body: JSON.stringify({ email, password }),
      });

      if (!res.ok) {
        const data = await res.json();
        // This will throw the string "DEVICE_BINDING_REQUIRED" if the backend sends it
        throw new Error(data.detail?.message || data.detail || t('alerts.login_failed'));
      }

      const data = await res.json();

      // Clear all existing session data before storing new session
      // localStorage.clear(); // <-- DON'T CLEAR EVERYTHING abruptly. It might clear theme or other settings. And if we rely on device_uuid 

      // Save the tokens AND the Device ID
      localStorage.setItem("token", data.token);
      if (data.refresh_token) localStorage.setItem("refresh_token", data.refresh_token);
      // We must stringify user data properly
      // Ensure 'data' object actually contains the user details as expected by other components
      // The backend response for login should be checked.
      localStorage.setItem("user", JSON.stringify(data)); 
      
      // Save the device_id returned by the backend
      if (data.device_id) {
        localStorage.setItem("device_uuid", data.device_id);
      }
      updateOfflineSession();
      // A previous account's session may have ended without a logout
      removeBrowserPushSubscription();

      // Handle role case sensitivity
      const userRole = data.role ? data.role.toLowerCase() : "";

      if (userRole === "teacher") {
        navigate("/dashboard");
      } else if (userRole === "student") {
        navigate("/student-dashboard");
      } else if (userRole === "parent") {
        navigate("/parent/dashboard");
      } else {
        // Only redirect to login if role is completely unknown? 
        // Or maybe show error? 
        console.error("Unknown role:", userRole);
        setError("Unknown user role. Please contact support.");
        // navigate("/login"); // Staying on page to show error might be better
      }

    } catch (err) {
      // FIX 1: Properly catch the standard JS Error thrown by the fetch block above
      const isDeviceBindingError = err.message === "DEVICE_BINDING_REQUIRED";

      if (isDeviceBindingError) {
        setShowOtpModal(true); // Open the modal instantly
      } else {
        console.error("Login error:", err);
        setError(err.message); // Show normal errors (wrong password, etc.) on the UI
      }
    }
  };

  return (
    <div className="min-h-screen flex items-center justify-center bg-[var(--bg-primary)] p-4 relative">
      {/* Theme Toggle in Top-Right Corner */}
      <EnhancedThemeToggle position="absolute" />
      
      <div className="max-w-5xl w-full bg-[var(--bg-card)] rounded-2xl sm:rounded-3xl shadow-xl overflow-hidden flex flex-col md:flex-row min-h-[500px] md:h-[600px]">

        {/* Left Side: Login Form */}
        <div className="w-full md:w-1/2 p-6 sm:p-8 md:p-12 flex flex-col justify-center">
          <div className="w-full max-w-md mx-auto space-y-8">

            {/* Header */}
            <div className="space-y-2">
              <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-3 sm:gap-0">
                <h1 className="text-2xl sm:text-3xl font-bold text-[var(--text-main)]">{t('auth.signInTitle')}</h1>
                {/* Language Switcher */}
                <div className="flex gap-2 text-sm">
                  <button 
                    onClick={() => changeLanguage('en')} 
                    className={`${i18n.language === 'en' ? 'font-bold text-[var(--primary)] border-b-2 border-[var(--primary)]' : 'text-[var(--text-body)]/80 hover:text-[var(--text-main)]'}`}
                  >
                    English
                  </button>
                  <span className="text-[var(--text-body)]/60">|</span>
                  <button 
                    onClick={() => changeLanguage('hi')} 
                    className={`${i18n.language === 'hi' ? 'font-bold text-[var(--primary)] border-b-2 border-[var(--primary)] ' : 'text-[var(--text-body)]/80 hover:text-[var(--text-main)]'}`}
                  >
                    हिंदी
                  </button>
                </div>
              </div>
              <p className="text-[var(--text-body)]">{t('login.subtitle')}</p>
            </div>

            {/* Social Login Buttons */}
            <div className="w-full">
              <button 
                onClick={googleLogin} 
                type="button"
                className="w-full flex items-center justify-center gap-2 py-2.5 border border-[var(--border-color)] rounded-xl hover:bg-[var(--bg-secondary)] transition"
                aria-label="Sign in with Google"
              >
                <img src="https://www.svgrepo.com/show/475656/google-color.svg" alt="" className="w-5 h-5" aria-hidden="true" />
                <span className="text-sm font-medium text-[var(--text-body)]">{t('login.google')}</span>
              </button>
            </div>

            <div className="relative">
              <div className="absolute inset-0 flex items-center">
                <span className="w-full border-t border-[var(--border-color)]" />
              </div>
              <div className="relative flex justify-center text-xs uppercase">
                <span className="bg-[var(--bg-card)] px-2 text-[var(--text-body)]/70 font-medium">{t('login.or_continue')}</span>
              </div>
            </div>

            {/* Form */}
            <form className="space-y-6" onSubmit={handleSubmit}>
              <div className="space-y-4">

                {/* Email Input */}
                <div className="space-y-1.5">
                  <label htmlFor="email-input" className="text-sm font-semibold text-[var(--text-body)]">{t('auth.emailLabel')}</label>
                  <div className="relative">
                    <input
                      id="email-input"
                      type="email"
                      placeholder={t('login.email_placeholder')}
                      className="w-full px-4 py-3 bg-[var(--bg-secondary)] border border-[var(--border-color)] rounded-xl text-sm focus:outline-none focus:ring-2 focus:ring-[var(--primary)] focus:border-[var(--primary)] focus:bg-[var(--bg-card)] transition-all pl-10"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      required
                      autoComplete="email"
                    />
                    <Mail size={18} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-body)]/70" aria-hidden="true" />
                  </div>
                </div>

                {/* Password Input */}
                <div className="space-y-1.5">
                  <label htmlFor="password-input" className="text-sm font-semibold text-[var(--text-body)]">{t('login.password_label')}</label>
                  <div className="relative">
                    <input
                      id="password-input"
                      type={showPassword ? "text" : "password"}
                      placeholder={t('login.password_placeholder')}
                      className="w-full px-4 py-3 bg-[var(--bg-secondary)] border border-[var(--border-color)] rounded-xl text-sm focus:outline-none focus:ring-2 focus:ring-[var(--primary)] focus:border-[var(--primary)] focus:bg-[var(--bg-card)] transition-all pl-10 pr-10"
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      required
                      autoComplete="current-password"
                    />
                    <Lock size={18} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-body)]/70" aria-hidden="true" />
                    <button
                      type="button"
                      onClick={() => setShowPassword(!showPassword)}
                      className="absolute right-3 top-1/2 -translate-y-1/2 text-[var(--text-body)]/70 hover:text-[var(--text-body)] focus:outline-none"
                      aria-label={showPassword ? "Hide password" : "Show password"}
                    >
                      {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                    </button>
                  </div>
                </div>

                {/* Additional Options */}
                <div className="flex items-center justify-between">
                  <label htmlFor="remember-checkbox" className="flex items-center gap-2 cursor-pointer">
                    <input 
                      id="remember-checkbox"
                      type="checkbox"
                      checked={remember}
                      onChange={(e) => setRemeber(e.target.checked)}
                      className="w-4 h-4 rounded border-[var(--border-color)] text-[var(--primary)] focus:ring-[var(--primary)]" 
                    />
                    <span className="text-sm text-[var(--text-body)] select-none">{t('login.remember_me')}</span>
                  </label>
                  <Link to="/forgot-password" className="text-sm font-medium text-[var(--primary)]/80 hover:text-[var(--primary)] hover:underline">
                    {t('login.forgot_password')}
                  </Link>
                </div>
              </div>

              {/* Error Message */}
              {error && (
                <p className="text-[var(--danger)] text-sm font-medium text-center">{error}</p>
              )}

              <button 
                type="submit"
                className="w-full py-3 bg-[var(--primary)] text-[var(--text-on-primary)] rounded-xl font-semibold hover:bg-[var(--primary-hover)] hover:text-[var(--text-main)] hover:opacity-95 shadow-md transition-all active:scale-[0.98]"
                aria-label="Submit login form"
              >
                {t('login.submit')}
              </button>
            </form>

            <p className="text-center text-sm text-[var(--text-body)]">
              {t('login.no_account')}{" "}
              <Link to="/register" className="font-semibold text-[var(--primary)] hover:underline">
                {t('login.register_link')}
              </Link>
            </p>

          </div>
        </div>

        {/* Right Side: Illustration/Image */}
        <div className="hidden md:block w-1/2 bg-[var(--bg-secondary)] relative overflow-hidden">
          {/* Abstract blobs/gradient for background */}
          <div className="absolute top-0 right-0 w-full h-full bg-gradient-to-br from-[var(--primary)] to-[var(--primary)] opacity-10"></div>

          <div className="absolute inset-0 flex items-center justify-center p-12">
            <div className="text-center space-y-4 relative z-10">
              <div className="w-64 h-64 bg-[var(--bg-card)]/30 backdrop-blur-xl rounded-full mx-auto flex items-center justify-center border border-[var(--bg-card)]/50 shadow-lg mb-8 relative">
                <div className="w-48 h-48 bg-[var(--primary)] rounded-full opacity-20 blur-3xl absolute"></div>
                <span className="text-6xl">🎓</span>
              </div>
              <h2 className="text-2xl font-bold text-[var(--text-main)]">{t('login.hero_title')}</h2>
              <p className="text-[var(--text-body)] max-w-sm mx-auto">
                {t('login.hero_subtitle')}
              </p>
            </div>
          </div>
        </div>
      </div>

      {/* OTP Modal */}
      {showOtpModal && (
        <DeviceBindingOtpModal 
          isOpen={showOtpModal} 
          onClose={() => setShowOtpModal(false)}
          // FIX 2: Prop name must match exactly what the modal expects (userEmail)
          userEmail={email} 
        />
      )}
    </div>
  );
}
