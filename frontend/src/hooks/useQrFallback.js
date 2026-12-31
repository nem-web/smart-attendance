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
 *
 * Every answer can arrive after the teacher has moved to another class. Such an
 * answer is `{ ok: false, stale: true }`, and never changes the new session.
 *
 * @param {string|null} sessionId The face session, or null before a class is chosen.
 * @param {string|null} subjectId The class.
 * @param {boolean} active False while the QR view owns the room, or after saving.
 */
export default function useQrFallback(sessionId, subjectId, active) {
  const [enabledFor, setEnabledFor] = useState(null);
  const [busyFor, setBusyFor] = useState(null);
  const current = useRef(null);
  const room = useRef(null);

  // Do not leave a face room open on the server after the teacher moves on.
  useEffect(() => {
    current.current = sessionId;
    return () => {
      current.current = null;
      if (room.current) socket.emit("end_session", room.current);
      room.current = null;
    };
  }, [sessionId]);

  // Remember a joined room. Close it if the teacher left while it was opening.
  const keepRoom = useCallback((joined) => {
    const control = { sessionId, generation: joined.generation };
    if (current.current === sessionId) {
      room.current = control;
      return control;
    }
    socket.emit("end_session", control);
    return null;
  }, [sessionId]);

  // Join from the first frame, so that the server's counts of failed liveness
  // checks and unrecognised faces include those from before the policy is on.
  useEffect(() => {
    if (!sessionId || !active) return;
    const join = () => socket.emit(
      "join_session",
      { sessionId, subjectId, mode: "face" },
      (ack) => { if (ack?.ok) keepRoom(ack); },
    );
    socket.on("connect", join);
    if (socket.connected) join();
    return () => { socket.off("connect", join); };
  }, [sessionId, subjectId, active, keepRoom]);

  const run = useCallback(async (action) => {
    setBusyFor(sessionId);
    const result = await action();
    if (current.current !== sessionId) return { ok: false, stale: true };
    setBusyFor(null);
    return result;
  }, [sessionId]);

  // Joining again is harmless, and restores the room if the server restarted.
  const applyPolicy = useCallback(async (allow) => {
    const joined = await request("join_session", { sessionId, subjectId, mode: "face" });
    if (!joined.ok) return joined;
    const control = keepRoom(joined);
    if (!control) return { ok: false, stale: true };
    const result = await request("set_qr_fallback", { ...control, enabled: allow });
    if (current.current !== sessionId) return { ok: false, stale: true };
    if (result.ok) setEnabledFor(allow ? sessionId : null);
    return { ...result, control };
  }, [sessionId, subjectId, keepRoom]);

  const setEnabled = useCallback(
    (allow) => run(() => applyPolicy(allow)),
    [run, applyPolicy],
  );

  const open = useCallback((reason) => run(async () => {
    const policy = await applyPolicy(true);
    if (!policy.ok) return policy;
    return request("open_qr_fallback", { ...policy.control, reason });
  }), [run, applyPolicy]);

  // The live QR view ends the room itself when it saves.
  const markClosed = useCallback(() => { room.current = null; }, []);

  return {
    enabled: sessionId !== null && enabledFor === sessionId,
    busy: sessionId !== null && busyFor === sessionId,
    setEnabled,
    open,
    markClosed,
  };
}
