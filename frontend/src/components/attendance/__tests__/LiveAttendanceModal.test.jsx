import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "../../../api/axiosClient";
import socket from "../../../socket";
import { toLocalDate } from "../../../utils/localDate";
import LiveAttendanceModal from "../LiveAttendanceModal";

vi.mock("../../../api/axiosClient", () => ({
  default: { post: vi.fn().mockResolvedValue({ data: { ok: true } }) },
}));
vi.mock("../../../api/teacher", () => ({
  fetchSubjectStudents: vi.fn().mockResolvedValue([
    { student_id: "student-1", name: "Test Student", roll: "1" },
  ]),
}));
vi.mock("../../../socket", () => ({
  default: { connected: false, on: vi.fn(), off: vi.fn(), connect: vi.fn(), emit: vi.fn() },
}));
vi.mock("../RotatingQR", () => ({ default: () => null }));

describe("LiveAttendanceModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage?.clear();
    socket.connected = false;
    api.post.mockResolvedValue({ data: { ok: true } });
  });

  it("sends today's date when the session is saved", async () => {
    const onClose = vi.fn();
    render(<LiveAttendanceModal sessionId="session-1" subjectId="subject-1" onClose={onClose} />);
    fireEvent.click(screen.getByText("All students"));
    await screen.findByText("Test Student");

    fireEvent.click(screen.getByText(/Stop & save$/));

    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(api.post).toHaveBeenCalledWith("/attendance/confirm", {
      subject_id: "subject-1",
      date: toLocalDate(),
      present_students: [],
      absent_students: ["student-1"],
      preserve_existing_present: true,
    });
  });

  it("confirms attendance and closes on successful end_session ack", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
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
      { sessionId: "session-1" },
      expect.any(Function)
    );
    expect(api.post).toHaveBeenCalledTimes(1);
  });

  it("keeps modal open and skips /attendance/confirm on reconciliation_pending ack", async () => {
    socket.connected = true;
    socket.emit.mockImplementation((event, payload, cb) => {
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
    socket.emit.mockImplementation(() => {});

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

    expect(socket.emit.mock.calls.filter(([event]) => event === "end_session")).toHaveLength(1);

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

  it("handles both nested student and flat studentId student_scanned payloads", async () => {
    socket.connected = true;
    let studentScannedCb = null;
    socket.on.mockImplementation((event, cb) => {
      if (event === "student_scanned") studentScannedCb = cb;
    });
    socket.emit.mockImplementation((event, payload, cb) => {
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

    fireEvent.click(screen.getByLabelText("Close modal"));
    fireEvent.click(screen.getByText(/Minimize/));
    expect(onClose).not.toHaveBeenCalled();
  });
});
