import toast from "react-hot-toast";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import api from "../../../api/axiosClient";
import { toLocalDate } from "../../../utils/localDate";
import LiveAttendanceModal from "../LiveAttendanceModal";

const { mockSocket } = vi.hoisted(() => ({
  mockSocket: {
    connected: false,
    on: vi.fn(),
    off: vi.fn(),
    connect: vi.fn(),
    disconnect: vi.fn(),
    emit: vi.fn(),
  },
}));

vi.mock("../../../api/axiosClient", () => ({
  default: { get: vi.fn(async () => ({ data: { qr_token: "test", expires_in_seconds: 10 } })), post: vi.fn().mockResolvedValue({ data: { ok: true } }) },
}));
vi.mock("../../../api/teacher", () => ({
  fetchSubjectStudents: vi.fn().mockResolvedValue([
    { student_id: "student-1", name: "Test Student", roll: "1" },
  ]),
}));
vi.mock("../../../socket", () => ({
  createSocket: () => mockSocket,
}));
const socket = mockSocket;
vi.mock("../RotatingQR", () => ({ default: () => null }));

describe("LiveAttendanceModal", () => {
  afterEach(() => {
    toast.remove();
  });

  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage?.clear();
    socket.connected = false;
    socket.emit.mockReset();
    socket.on.mockReset();
    socket.off.mockReset();
    socket.connect.mockReset();
    socket.disconnect.mockReset();
    api.post.mockReset();
    api.post.mockResolvedValue({ data: { ok: true } });
  });

  it("sends today's date when the session is saved", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed" });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    toast.remove();
    expect(api.post).toHaveBeenCalledWith("/attendance/confirm", {
      subject_id: "subject-1",
      date: toLocalDate(),
      present_students: [],
      absent_students: ["student-1"],
      preserve_existing_present: true,
    });
  });

  it("saves recognised faces as present when it runs as a QR fallback", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session") cb?.({ ok: true, sessionId: payload.sessionId, generation: 1 });
      if (event === "end_session") cb?.({ ok: true, status: "closed" });
    });
    const onClose = vi.fn();
    render(
      <LiveAttendanceModal
        sessionId="session-1" subjectId="subject-1" onClose={onClose}
        mode="face" fallbackLabel="The camera is unavailable." facePresentIds={["student-1"]}
      />
    );
    expect(screen.getByText(/The camera is unavailable/)).toHaveTextContent("(1) will be saved as present");
    expect(socket.emit).toHaveBeenCalledWith(
      "join_session", expect.objectContaining({ mode: "face" }), expect.any(Function)
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");
    fireEvent.click(screen.getByText(/Stop & save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(api.post).toHaveBeenCalledWith("/attendance/confirm", expect.objectContaining({
      present_students: ["student-1"], absent_students: [],
    }));
  });

  it("confirms attendance and closes on successful end_session ack", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed" });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));

    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(socket.emit).toHaveBeenCalledWith(
      "end_session",
      { sessionId: "session-1", generation: 1 },
      expect.any(Function)
    );
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("keeps modal open and skips /attendance/confirm on reconciliation_pending ack", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({
          ok: false,
          status: "reconciliation_pending",
          status_code: 409,
          message: "Session not saved",
          details: "2 scans pending reconciliation",
          pending: 2,
        });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("pending reconciliation");
    expect(api.post).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("keeps modal open and skips /attendance/confirm on socket ack timeout", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByText(/Stop & save$/));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(8500);
      });
    } finally {
      vi.useRealTimers();
    }

    const alert = screen.getByRole("alert");
    expect(alert.textContent.toLowerCase()).toContain("timed out");
    expect(api.post).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("allows retrying after a reconciliation_pending failure", async () => {
    socket.connected = true;
    let attempt = 0;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        attempt += 1;
        if (attempt === 1) {
          cb({
            ok: false,
            status: "reconciliation_pending",
            status_code: 409,
            details: "Pending reconciliation",
          });
        } else {
          cb({ ok: true, status: "closed", message: "Session closed" });
        }
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await screen.findByRole("alert");
    expect(api.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText(/Retry save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    const endSessionCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endSessionCalls).toHaveLength(2);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("retries /attendance/confirm without re-emitting end_session if HTTP confirm fails", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed" });
      }
    });
    api.post
      .mockRejectedValueOnce({ response: { data: { detail: "Server error" } } })
      .mockResolvedValueOnce({ data: { ok: true } });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await screen.findByRole("alert");
    expect(onClose).not.toHaveBeenCalled();
    expect(socket.emit.mock.calls.filter(([event]) => event === "end_session")).toHaveLength(1);
    expect(api.post).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByText(/Retry save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(socket.emit.mock.calls.filter(([event]) => event === "end_session")).toHaveLength(1);
    expect(api.post).toHaveBeenCalledTimes(2);
  });

  it("prevents duplicate end_session submissions on rapid double-click", async () => {
    socket.connected = true;
    let pendingCb = null;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session") {
        pendingCb = cb;
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    const saveBtn = screen.getByText(/Stop & save$/);
    fireEvent.click(saveBtn);
    fireEvent.click(saveBtn);

    await waitFor(() =>
      expect(socket.emit.mock.calls.filter(([event]) => event === "end_session")).toHaveLength(1)
    );

    await act(async () => {
      pendingCb({ ok: true, status: "closed", message: "Session closed" });
    });
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it("registers and cleans up session_save_error and scan_error listeners", async () => {
    const onClose = vi.fn();
    const { unmount } = render(
      <LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />
    );

    const registeredEvents = socket.on.mock.calls.map(([event]) => event);
    expect(registeredEvents).toContain("student_scanned");
    expect(registeredEvents).toContain("session_save_error");
    expect(registeredEvents).toContain("scan_error");

    unmount();

    const removedEvents = socket.off.mock.calls.map(([event]) => event);
    expect(removedEvents).toContain("student_scanned");
    expect(removedEvents).toContain("session_save_error");
    expect(removedEvents).toContain("scan_error");
  });

  it("ignores delayed scan notifications from a previous room generation", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, ack) => {
      if (event === "join_session") ack({ sessionId: payload.sessionId, generation: "new" });
    });
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={vi.fn()} />);
    await screen.findByText(/0 checked in/);
    const onScan = socket.on.mock.calls.find(([event]) => event === "student_scanned")[1];
    const scan = { sessionId: "session-1", subjectId: "subject-1", student: { id: "student-1" } };
    await act(async () => onScan({ ...scan, generation: "old" }));
    expect(screen.getByText(/0 checked in/)).toBeInTheDocument();
    await act(async () => onScan({ ...scan, generation: "new" }));
    expect(await screen.findByText(/1 checked in/)).toBeInTheDocument();
  });

  it("handles both nested student and flat studentId student_scanned payloads", async () => {
    socket.connected = true;
    let studentScannedCb = null;
    socket.on.mockImplementation((event, cb) => {
      if (event === "student_scanned") studentScannedCb = cb;
    });
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed" });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    await act(async () => {
      studentScannedCb({ studentId: "student-1", isProxy: false, timestamp: new Date().toISOString() });
    });

    fireEvent.click(screen.getByText(/Stop & save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(api.post).toHaveBeenCalledWith(
      "/attendance/confirm",
      expect.objectContaining({
        present_students: ["student-1"],
        absent_students: [],
        preserve_existing_present: true,
      })
    );
  });

  it("recovers socketFlushed state across remount without re-emitting end_session", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed" });
      }
    });
    api.post
      .mockRejectedValueOnce({ response: { data: { detail: "Network error" } } })
      .mockResolvedValueOnce({ data: { ok: true } });

    const onClose = vi.fn();
    const { unmount } = render(
      <LiveAttendanceModal sessionId="session-recover" subjectId="subject-1" onClose={onClose} />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await screen.findByRole("alert");
    unmount();

    vi.clearAllMocks();
    socket.connected = true;
    render(
      <LiveAttendanceModal sessionId="session-recover" subjectId="subject-1" onClose={onClose} />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(socket.emit.mock.calls.filter(([event]) => event === "end_session")).toHaveLength(0);
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("prevents closing or minimizing while pending reconciliation error is active", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 1 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({
          ok: false,
          status: "reconciliation_pending",
          status_code: 409,
          details: "Pending reconciliation",
        });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await screen.findByRole("alert");

    fireEvent.click(screen.getByLabelText("Close attendance"));
    fireEvent.click(screen.getByText(/Minimize/));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("captures session_joined generation, sends it on end_session, and recovers after timeout retry", async () => {
    socket.connected = true;
    let sessionJoinedCb = null;
    socket.on.mockImplementation((event, cb) => {
      if (event === "session_joined") sessionJoinedCb = cb;
    });

    let endAttempt = 0;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "end_session") {
        endAttempt += 1;
        if (endAttempt === 1) {
          // Simulate lost ack / slow save causing client timeout
          return;
        }
        if (typeof cb === "function") {
          cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
        }
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-gen" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    await act(async () => {
      sessionJoinedCb({ sessionId: "session-gen", generation: 42 });
    });

    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByText(/Stop & save$/));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(8500);
      });
    } finally {
      vi.useRealTimers();
    }

    expect(screen.getByRole("alert").textContent.toLowerCase()).toContain("timed out");
    expect(api.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByText(/Retry save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    const endCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endCalls).toHaveLength(2);
    expect(endCalls[0][1]).toEqual({ sessionId: "session-gen", generation: 42 });
    expect(endCalls[1][1]).toEqual({ sessionId: "session-gen", generation: 42 });
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("recovers delayed generation via join_session ack before sending end_session", async () => {
    socket.connected = true;
    let joinCalls = 0;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session") {
        joinCalls += 1;
        // First join (on mount) loses ack/event; recovery join returns generation 77
        if (joinCalls >= 2 && typeof cb === "function") {
          cb({ ok: true, sessionId: payload.sessionId, generation: 77 });
        }
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-delayed" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    const endCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endCalls).toHaveLength(1);
    expect(endCalls[0][1]).toEqual({ sessionId: "session-delayed", generation: 77 });
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("blocks unversioned end_session and shows actionable message when generation is unavailable", async () => {
    socket.connected = true;
    socket.emit.mockImplementation(() => {});

    const onClose = vi.fn();
    render(
      <LiveAttendanceModal
        sessionId="session-nogen"
        subjectId="subject-1"
        onClose={onClose}
        endSessionTimeoutMs={200}
      />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByText(/Stop & save$/));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(250);
      });
    } finally {
      vi.useRealTimers();
    }

    const alert = screen.getByRole("alert");
    expect(alert.textContent.toLowerCase()).toContain("syncing");
    expect(socket.emit.mock.calls.filter(([event]) => event === "end_session")).toHaveLength(0);
    expect(api.post).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("keeps modal open and skips /attendance/confirm when socket is disconnected before Stop & Save", async () => {
    socket.connected = false;
    const onClose = vi.fn();
    render(
      <LiveAttendanceModal
        sessionId="session-disc"
        subjectId="subject-1"
        onClose={onClose}
        endSessionTimeoutMs={200}
      />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByText(/Stop & save$/));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(250);
      });
    } finally {
      vi.useRealTimers();
    }

    const alert = screen.getByRole("alert");
    expect(alert.textContent.toLowerCase()).toContain("disconnected");
    expect(api.post).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("skips /attendance/confirm when socket disconnects during save, then recovers generation on retry after reconnect", async () => {
    socket.connected = true;
    let disconnectCb = null;
    let connectCb = null;
    socket.on.mockImplementation((event, cb) => {
      if (event === "disconnect") disconnectCb = cb;
      if (event === "connect") connectCb = cb;
    });

    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 88 });
      }
      if (event === "end_session") {
        if (socket.connected && disconnectCb) {
          // Simulate socket dropping mid-save before ack arrives
          socket.connected = false;
          disconnectCb();
          return;
        }
        if (typeof cb === "function") {
          cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
        }
      }
    });

    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-drop" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    // 1. Socket disconnects mid-save -> modal stays open, no /attendance/confirm
    fireEvent.click(screen.getByText(/Stop & save$/));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent.toLowerCase()).toContain("connection lost");
    expect(api.post).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();

    // 2. Retry Save reconnects socket, recovers original generation 88, and confirms once
    socket.connect.mockImplementation(() => {
      socket.connected = true;
      if (connectCb) connectCb();
    });
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 88 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });

    fireEvent.click(screen.getByText(/Retry save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    const endCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endCalls).toHaveLength(2);
    expect(endCalls[0][1]).toEqual({ sessionId: "session-drop", generation: 88 });
    expect(endCalls[1][1]).toEqual({ sessionId: "session-drop", generation: 88 });
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("does not trust generation 10 flush marker when session ID is reused with generation 11", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 10 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });
    api.post
      .mockRejectedValueOnce({ response: { data: { detail: "Network error" } } })
      .mockResolvedValueOnce({ data: { ok: true } });

    const onClose = vi.fn();
    const { unmount } = render(
      <LiveAttendanceModal sessionId="session-reuse" subjectId="subject-1" onClose={onClose} />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    // 1. Generation 10 flushes socket, but HTTP confirm fails, leaving "10" in sessionStorage.
    fireEvent.click(screen.getByText(/Stop & save$/));
    await screen.findByRole("alert");
    expect(window.sessionStorage.getItem("live_attendance_flushed_session-reuse")).toBe("10");
    unmount();

    // 2. Same session ID is reused with generation 11: must NOT skip end_session!
    vi.clearAllMocks();
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: 11 });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });

    render(
      <LiveAttendanceModal sessionId="session-reuse" subjectId="subject-1" onClose={onClose} />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    const endCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endCalls).toHaveLength(1);
    expect(endCalls[0][1]).toEqual({ sessionId: "session-reuse", generation: 11 });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem("live_attendance_flushed_session-reuse")).toBeNull();
  });

  it("does not trust an old-epoch generation marker after backend restart with same counter", async () => {
    window.sessionStorage.setItem("live_attendance_flushed_session-epoch", "epochA:1");
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        cb({ ok: true, sessionId: payload.sessionId, generation: "epochB:1" });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });

    const onClose = vi.fn();
    render(
      <LiveAttendanceModal sessionId="session-epoch" subjectId="subject-1" onClose={onClose} />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));

    const endCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endCalls).toHaveLength(1);
    expect(endCalls[0][1]).toEqual({ sessionId: "session-epoch", generation: "epochB:1" });
    expect(api.post).toHaveBeenCalledTimes(1);
    expect(window.sessionStorage.getItem("live_attendance_flushed_session-epoch")).toBeNull();
  });

  it("invalidates stale epoch-A:1 on disconnect/reconnect and sends only epoch-B:1 on Retry Save", async () => {
    socket.connected = true;
    const listeners = {};
    socket.on.mockImplementation((event, cb) => {
      listeners[event] = listeners[event] || [];
      listeners[event].push(cb);
    });
    socket.off.mockImplementation((event, cb) => {
      if (listeners[event]) {
        listeners[event] = listeners[event].filter((fn) => fn !== cb);
      }
    });

    let currentEpoch = "epoch-A:1";
    let delayReconnectJoinAck = false;
    let delayedJoinAck = null;

    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        if (delayReconnectJoinAck) {
          delayedJoinAck = () =>
            cb({ ok: true, sessionId: payload.sessionId, generation: currentEpoch });
          return;
        }
        cb({ ok: true, sessionId: payload.sessionId, generation: currentEpoch });
      }
      if (event === "end_session" && typeof cb === "function") {
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });

    const onClose = vi.fn();
    render(
      <LiveAttendanceModal sessionId="session-reconn" subjectId="subject-1" onClose={onClose} />
    );
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    // 1. Click Stop & save (holds epoch-A:1), then socket disconnects mid-save; backend restarts with epoch-B:1.
    let firstEnd = true;
    socket.emit.mockImplementation((event, payload, cb) => {
      if (event === "join_session" && typeof cb === "function") {
        if (delayReconnectJoinAck) {
          delayedJoinAck = () =>
            cb({ ok: true, sessionId: payload.sessionId, generation: currentEpoch });
          return;
        }
        cb({ ok: true, sessionId: payload.sessionId, generation: currentEpoch });
      }
      if (event === "end_session" && typeof cb === "function") {
        if (firstEnd) {
          firstEnd = false;
          socket.connected = false;
          (listeners.disconnect || []).forEach((fn) => fn());
          return;
        }
        cb({ ok: true, status: "closed", message: "Session closed", pending: 0 });
      }
    });

    fireEvent.click(screen.getByText(/Stop & save$/));
    await screen.findByRole("alert");

    currentEpoch = "epoch-B:1";
    delayReconnectJoinAck = true;

    // 2. Socket reconnects, but join_session ack is still in flight when teacher clicks Retry save.
    await act(async () => {
      socket.connected = true;
      (listeners.connect || []).forEach((fn) => fn());
    });

    // Trigger Retry save before the reconnect join_session ack resolves; release ack asynchronously.
    delayReconnectJoinAck = false;
    fireEvent.click(screen.getByText(/Retry save$/));
    await act(async () => {
      if (delayedJoinAck) delayedJoinAck();
    });

    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    const endCalls = socket.emit.mock.calls.filter(([event]) => event === "end_session");
    expect(endCalls).toHaveLength(2);
    expect(endCalls[0][1]).toEqual({ sessionId: "session-reconn", generation: "epoch-A:1" });
    expect(endCalls[1][1]).toEqual({ sessionId: "session-reconn", generation: "epoch-B:1" });
    expect(api.post).toHaveBeenCalledTimes(1);
  });
});
