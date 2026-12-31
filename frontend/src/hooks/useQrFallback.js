import { useCallback, useEffect, useRef, useState } from "react";
import socket from "../socket";

// Opening the fallback can make the server probe the ML service for 5 seconds.
const ACK_TIMEOUT_MS = 10000;

/**
 * Sends one control event. Resolves to the server's answer, or to
 * `{ ok: false }` if it refused without one or did not answer in time.
 */
const request = (event, payload) =>
  new Promise((resolve) => {
    socket.timeout(ACK_TIMEOUT_MS).emit(event, payload, (error, ack) => {
      resolve(error || !ack ? { ok: false } : ack);
    });
  });

/**
 * Controls the QR fallback of one face session. The server owns the policy and
 * decides whether the fallback opens. This hook only mirrors its answers.
 */
export default function useQrFallback(sessionId, subjectId) {
  const [enabledFor, setEnabledFor] = useState(null);
  const [busy, setBusy] = useState(false);
  const room = useRef(null);
  const enabled = sessionId !== null && enabledFor === sessionId;

  // Do not leave a face room open on the server after the teacher moves on.
  useEffect(() => () => {
    if (room.current) socket.emit("end_session", room.current);
    room.current = null;
  }, [sessionId]);

  const run = useCallback(async (action) => {
    setBusy(true);
    try {
      return await action();
    } finally {
      setBusy(false);
    }
  }, []);

  // Joining again is harmless, and restores the room if the server restarted.
  const applyPolicy = useCallback(async (allow) => {
    const joined = await request("join_session", { sessionId, subjectId, mode: "face" });
    if (!joined.ok) return joined;
    const control = { sessionId, generation: joined.generation };
    room.current = control;
    const result = await request("set_qr_fallback", { ...control, enabled: allow });
    if (result.ok) setEnabledFor(allow ? sessionId : null);
    return result;
  }, [sessionId, subjectId]);

  const setEnabled = useCallback(
    (allow) => run(() => applyPolicy(allow)),
    [run, applyPolicy],
  );

  const open = useCallback((reason) => run(async () => {
    const policy = await applyPolicy(true);
    if (!policy.ok) return policy;
    return request("open_qr_fallback", { ...room.current, reason });
  }), [run, applyPolicy]);

  // The live QR view ends the room itself when it saves.
  const markClosed = useCallback(() => { room.current = null; }, []);

  return { enabled, busy, setEnabled, open, markClosed };
}
