import { useEffect, useRef } from "react";
import { useNavigate } from "react-router-dom";
import { getHomeRouteForRole } from "../utils/auth";
import { updateOfflineSession } from "../utils/offlineStorage";
import { removeBrowserPushSubscription } from "../utils/pushSubscription";

export default function OAuthCallback() {
  const navigate = useNavigate();
  const processedRef = useRef(false); // prevents double-processing (StrictMode/dev reloads)

  useEffect(() => {
    if (processedRef.current) return; // already handled
    processedRef.current = true;

    const rawHash = window.location.hash || "";
    const cleanHash = rawHash.replace(/^#/, ""); // remove leading '#'
    const hashParams = new URLSearchParams(cleanHash);

    const queryParams = new URLSearchParams(window.location.search);

    const token =
      hashParams.get("token") || queryParams.get("token") || null;
    const refreshToken =
      hashParams.get("refresh_token") || queryParams.get("refresh_token") || null;
    const email =
      hashParams.get("email") || queryParams.get("email") || null;
    const role =
      hashParams.get("role") || queryParams.get("role") || null;
    const userId =
      hashParams.get("user_id") || queryParams.get("user_id") || null;
    const name =
      hashParams.get("name") || queryParams.get("name") || null;


    const homeRoute = getHomeRouteForRole(role);

    if (!token || homeRoute === "/login") {
      // No token or no usable role: go back to login without storing a session
      navigate("/login");
      return;
    }

    // Save as your normal login flow does
    try {
      // Clear all existing session data before storing new session
      // This ensures no residual data from previous accounts remains
      // This is required for Scenario B (acceptance criteria):
      // When User A logs in, then User B logs in on same browser,
      // User A's data must be completely cleared
      localStorage.clear();

      localStorage.setItem("token", token);
      if (refreshToken) localStorage.setItem("refresh_token", refreshToken);
      localStorage.setItem("user", JSON.stringify({ email, role, name, userId }));
      updateOfflineSession();
      removeBrowserPushSubscription();
      // optionally set global auth header for axios/fetch here
      // axios.defaults.headers.common['Authorization'] = `Bearer ${token}`;
    } catch (err) {
      console.error("Failed to save OAuth token to localStorage", err);
    }

    // Remove token from URL so re-loads/mounts don't see it again
    // We replace the current history entry with same path but no hash/search
    const cleanUrl =
      window.location.origin + window.location.pathname + window.location.search;
    window.history.replaceState({}, document.title, cleanUrl);

    // Navigate to role-based dashboard
    navigate(homeRoute);
  }, [navigate]);

  return <div>Signing you in…</div>;
}
