import { useEffect, useState } from "react";
import api from "../../api/axiosClient";

const empty = { token: "", seconds: 0, ttl: 0, error: "" };

export default function useSignedQR(subjectId, sessionId, generation) {
  const [qr, setQR] = useState(empty);
  useEffect(() => {
    if (!generation) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer;

    async function refresh() {
      const started = Date.now();
      setQR(empty);
      try {
        const { data } = await api.get("/qr/generate", {
          params: { course_id: subjectId, session_id: sessionId, generation },
          signal,
          timeout: 8000,
        });
        if (signal.aborted) return;
        const ttl = data.expires_in_seconds;
        const token = data.qr_token;
        // Charge the round trip against the server's remaining lifetime.
        const deadline = started + ttl * 1000;
        if (!token || !Number.isFinite(ttl) || ttl <= 0 || deadline <= Date.now()) {
          throw new Error("Invalid or stale QR response");
        }
        const tick = () => {
          const remaining = deadline - Date.now();
          if (remaining <= 0) {
            refresh();
            return;
          }
          setQR({ token, ttl, seconds: Math.ceil(remaining / 1000), error: "" });
          timer = setTimeout(tick, Math.min(1000, remaining));
        };
        tick();
      } catch (error) {
        if (signal.aborted) return;
        const denied = [400, 403, 404].includes(error.response?.status);
        setQR({ ...empty, error: denied
          ? "QR unavailable. Check the subject and restart the session."
          : "QR unavailable. Retrying in 3 seconds." });
        if (!denied) timer = setTimeout(refresh, 3000);
      }
    }
    refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [subjectId, sessionId, generation]);

  return generation ? qr : empty;
}
