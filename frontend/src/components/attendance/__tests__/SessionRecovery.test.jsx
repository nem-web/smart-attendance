import toast from "react-hot-toast";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import api from "../../../api/axiosClient";
import { fetchSubjectStudents } from "../../../api/teacher";
import StartAttendanceModal from "../StartAttendanceModal";

const { socket, qr } = vi.hoisted(() => ({
  socket: {
    connected: true, on: vi.fn(), off: vi.fn(), emit: vi.fn(),
    connect: vi.fn(), disconnect: vi.fn(),
  },
  qr: vi.fn(() => null),
}));

vi.mock("../../../socket", () => ({ default: socket, createSocket: () => socket }));
vi.mock("../RotatingQR", () => ({ default: () => qr() }));
vi.mock("../../../api/axiosClient", () => ({
  default: { get: vi.fn(async () => ({ data: { qr_token: "test", expires_in_seconds: 10 } })), post: vi.fn(async () => ({})) },
}));
vi.mock("../../../api/teacher", () => ({
  fetchSubjectStudents: vi.fn(async () => [
    { student_id: "a", name: "Alex", roll: "1" },
    { student_id: "b", name: "Bo", roll: "2" },
    { student_id: "c", name: "Chris", roll: "3" },
  ]),
}));

beforeEach(() => {
  vi.clearAllMocks();
  window.sessionStorage?.clear();
  socket.connected = true;
  socket.emit.mockImplementation((event, payload, cb) => {
    if (event === "join_session" && typeof cb === "function") {
      cb({ ok: true, sessionId: payload?.sessionId, generation: "test:1" });
    }
    if (event === "end_session" && typeof cb === "function") {
      cb({ ok: true, status: "closed", message: "Session closed" });
    }
  });
});

afterEach(() => {
  toast.remove();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  qr.mockImplementation(() => null);
});

async function start() {
  // Only jsdom needs stand-ins for the native dialog methods.
  const create = document.createElement.bind(document);
  vi.spyOn(document, "createElement").mockImplementation((tag, options) => {
    const element = create(tag, options);
    if (tag === "dialog") {
      element.showModal = () => { element.open = true; };
      element.close = () => { element.open = false; };
    }
    return element;
  });
  vi.stubGlobal("navigator", {
    geolocation: { getCurrentPosition: (ok) => ok({ coords: { latitude: 1, longitude: 1 } }) },
  });
  const props = { subjectId: "math", sessionId: "first", onClose: vi.fn() };
  const view = render(<StartAttendanceModal {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Generate QR" }));
  expect(screen.getByText(/Stop & save$/)).toBeDisabled();
  fireEvent.click(screen.getByText("All students"));
  await screen.findByText("Alex");
  return { ...view, props };
}

function emit(data) {
  const listener = socket.on.mock.calls.findLast(([event]) => event === "student_scanned")[1];
  act(() => listener(data));
}

const alex = { student: { id: "a", name: "Alex", roll: "1" } };

it("saves earlier check-ins after a mid-session render failure and retry", async () => {
  await start();
  emit(alex);
  expect(screen.getByText(/1 checked in/)).toBeInTheDocument();
  qr.mockImplementation(() => { throw new Error("QR render failed"); });
  fireEvent.click(screen.getByText(/Present •/));
  const dialog = screen.getByRole("dialog");
  expect(dialog).toHaveAccessibleName("Error loading component");
  qr.mockImplementation(() => null);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  fireEvent.click(screen.getByText("All students"));
  await screen.findByText("Alex");
  fireEvent.click(screen.getByText(/Stop & save$/));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/attendance/confirm", expect.objectContaining({
    present_students: ["a"], absent_students: ["b", "c"],
  })));
});

it("keeps a single subscription during retries and separates IDs sharing a roll", async () => {
  fetchSubjectStudents.mockResolvedValueOnce([
    { student_id: "a", name: "Alex", roll: "1" },
    { student_id: "b", name: "Bo", roll: "1" },
    { student_id: "c", name: "Chris", roll: "1" },
    { student_id: "c", name: "Chris", roll: "1" },
  ]);
  await start();
  emit(alex);
  qr.mockImplementation(() => { throw new Error("QR render failed"); });
  fireEvent.click(screen.getByText(/Present •/));
  emit(alex);
  emit({ studentId: "b", subjectId: "math", isProxy: false });
  emit({ studentId: "c", sessionId: "old" });
  emit({ studentId: "c", subjectId: "history" });
  emit({ student: {} });
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  qr.mockImplementation(() => null);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByText(/2 checked in/)).toBeInTheDocument();
  expect(screen.getByText("Bo")).toBeInTheDocument();
  expect(socket.on.mock.calls.filter(([event]) => event === "student_scanned")).toHaveLength(1);
  expect(fetchSubjectStudents).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByText(/Stop & save$/));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/attendance/confirm", expect.objectContaining({
    present_students: ["a", "b"], absent_students: ["c"],
  })));
});

it("drops prior scans and removes old listeners when the session changes", async () => {
  const { rerender, props } = await start();
  emit(alex);
  const old = socket.on.mock.calls.find(([event]) => event === "student_scanned")[1];
  rerender(<StartAttendanceModal {...props} sessionId="second" />);
  expect(socket.off).toHaveBeenCalledWith("student_scanned", old);
  expect(socket.disconnect).toHaveBeenCalledOnce();
  expect(socket.emit).toHaveBeenCalledWith(
    "join_session",
    expect.objectContaining({ sessionId: "second" }),
    expect.any(Function)
  );
  expect(screen.getByText(/0 checked in/)).toBeInTheDocument();
  fireEvent.click(screen.getByText("All students"));
  await screen.findByText("Alex");
  emit({ studentId: "b", isProxy: true });
  emit({ studentId: "b", isProxy: false, status: "Duplicate" });
  fireEvent.click(screen.getByText(/Stop & save$/));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith("/attendance/confirm", expect.objectContaining({
    present_students: [], absent_students: ["a", "b", "c"],
  })));
});

it("blocks duplicate saves and includes a scan received in the same turn", async () => {
  let resolveSave;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { resolveSave = resolve; }));
  const { props } = await start();
  const save = screen.getByText(/Stop & save$/);
  act(() => {
    emit(alex);
    fireEvent.click(save);
  });
  expect(save).toBeDisabled();
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1].present_students).toEqual(["a"]);
  await act(async () => resolveSave({}));
  expect(props.onClose).toHaveBeenCalledOnce();
});

function signal(event) {
  socket.connected = event === "connect";
  act(() => {
    for (const [name, listener] of socket.on.mock.calls) {
      if (name === event) listener();
    }
  });
}

it("keeps scans but blocks confirmation and termination after a missed event", async () => {
  const { unmount } = await start();
  emit(alex);
  const save = screen.getByText(/Stop & save$/);
  signal("disconnect");
  expect(save).toBeDisabled();
  // Bo scanned during the gap. Neither the stale roster nor a rejoin replays Bo.
  signal("connect");
  await screen.findByText("Alex");
  emit(alex);
  emit({ studentId: "c" });
  expect(screen.getByText(/2 checked in/)).toBeInTheDocument();
  await act(async () => { fireEvent.click(save); });
  expect(socket.emit).not.toHaveBeenCalledWith("end_session", expect.anything());
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByRole("alert")).toHaveTextContent(/missing/i);
  expect(save).toBeDisabled();
  expect(screen.queryByText(/Ask students to scan/)).not.toBeInTheDocument();
  expect(screen.queryByText("Minimize")).not.toBeInTheDocument();
  expect(fetchSubjectStudents).toHaveBeenCalledTimes(1);
  expect(socket.emit.mock.calls.filter(([event]) => event === "join_session")).toHaveLength(2);
  unmount();
  for (const [event, listener] of socket.on.mock.calls) {
    expect(socket.off).toHaveBeenCalledWith(event, listener);
  }
});

it("blocks Stop in the same turn as a disconnect and reconnect", async () => {
  await start();
  const save = screen.getByText(/Stop & save$/);
  act(() => {
    signal("disconnect");
    signal("connect");
    fireEvent.click(save);
  });
  expect(socket.emit).not.toHaveBeenCalledWith("end_session", expect.anything());
  expect(api.post).not.toHaveBeenCalled();
});

it("does not start a session from the dashboard without a subject", () => {
  render(<StartAttendanceModal onClose={vi.fn()} />);
  expect(screen.getByRole("button", { name: "Generate QR" })).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent(/subject/i);
  expect(fetchSubjectStudents).not.toHaveBeenCalled();
  expect(socket.emit).not.toHaveBeenCalled();
});

it("keeps the interruption warning across a presentation retry", async () => {
  await start();
  emit(alex);
  qr.mockImplementation(() => { throw new Error("QR render failed"); });
  fireEvent.click(screen.getByText(/Present •/));
  signal("disconnect");
  signal("connect");
  qr.mockImplementation(() => null);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByRole("alert")).toHaveTextContent(/missing/i);
  expect(screen.getByText(/1 checked in/)).toBeInTheDocument();
  expect(screen.getByText(/Stop & save$/)).toBeDisabled();
  expect(api.post).not.toHaveBeenCalled();
  expect(socket.emit).not.toHaveBeenCalledWith("end_session", expect.anything());
});

it("blocks saving after a retry that replaced the session owner", async () => {
  const student = { student_id: "a", name: "Alex" };
  fetchSubjectStudents.mockResolvedValueOnce([student]);
  await start();
  // Fail while the owner computes enrollment, outside the presentation boundary.
  Object.defineProperty(student, "student_id", {
    get() { throw new Error("Roster unavailable"); },
  });
  emit(alex);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  fireEvent.click(screen.getByText("All students"));
  await screen.findByText("Alex");
  expect(screen.getByRole("alert")).toHaveTextContent(/missing/i);
  expect(screen.getByText(/Stop & save$/)).toBeDisabled();
  expect(socket.emit).not.toHaveBeenCalledWith("end_session", expect.anything());
  expect(api.post).not.toHaveBeenCalled();
});

const discard = "Discard local scans and close";
const warning = "Some attendance records may be missing. Closing this session will discard the check-ins currently held on this device. Review or record them manually before closing.";

function escapeDialog() {
  const cancel = new Event("cancel", { cancelable: true });
  fireEvent(screen.getByRole("dialog"), cancel);
  expect(cancel.defaultPrevented).toBe(true);
}

it.each(["Close", "Escape", "X"])("guards interrupted %s until explicit discard", async (action) => {
  const { props, unmount } = await start();
  emit(alex);
  if (action !== "X") {
    qr.mockImplementation(() => { throw new Error("QR render failed"); });
    fireEvent.click(screen.getByText(/Present •/));
  }
  act(() => {
    signal("disconnect");
    signal("connect");
  });
  const dismiss = () => action === "Escape" ? escapeDialog() :
    fireEvent.click(screen.getByRole("button", { name: action === "X" ? "Close attendance" : "Close" }));
  dismiss();
  expect(screen.getByRole("dialog")).toHaveAccessibleDescription(warning);
  expect(screen.getByRole("button", { name: "Keep reviewing" })).toHaveFocus();
  escapeDialog();
  expect(props.onClose).not.toHaveBeenCalled();
  dismiss();
  emit({ studentId: "b" });
  fireEvent.click(screen.getByRole("button", { name: "Keep reviewing" }));
  expect(props.onClose).not.toHaveBeenCalled();
  expect(socket.disconnect).not.toHaveBeenCalled();
  if (action !== "X") {
    qr.mockImplementation(() => null);
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  }
  expect(screen.getByText(/2 checked in/)).toBeInTheDocument();
  expect(screen.getByText(/Stop & save$/)).toBeDisabled();
  expect(socket.on.mock.calls.filter(([name]) => name === "student_scanned")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Close attendance" }));
  fireEvent.click(screen.getByRole("button", { name: discard }));
  expect(props.onClose).toHaveBeenCalledOnce();
  unmount();
  expect(socket.disconnect).toHaveBeenCalledOnce();
  for (const [name, listener] of socket.on.mock.calls) {
    expect(socket.off).toHaveBeenCalledWith(name, listener);
  }
  expect(socket.emit).not.toHaveBeenCalledWith("end_session", expect.anything());
  expect(api.post).not.toHaveBeenCalled();
  render(<StartAttendanceModal {...props} sessionId="new" />);
  fireEvent.click(screen.getByRole("button", { name: "Generate QR" }));
  fireEvent.click(screen.getByText("All students"));
  await screen.findByText("Alex");
  expect(screen.getByText(/0 checked in/)).toBeInTheDocument();
});

it("protects unsaved scans on minimize and still allows normal saving after cancel", async () => {
  const { props } = await start();
  emit(alex);
  fireEvent.click(screen.getByText("Minimize"));
  fireEvent.click(screen.getByText("Keep reviewing"));
  expect(props.onClose).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(/Stop & save$/));
  await waitFor(() => expect(props.onClose).toHaveBeenCalledOnce());
  expect(api.post.mock.calls[0][1].present_students).toEqual(["a"]);
});

it("does not resubmit or end twice when closing after failed HTTP confirmation", async () => {
  const { props } = await start();
  api.post.mockRejectedValueOnce(new Error("No response"));
  fireEvent.click(screen.getByText(/Stop & save$/));
  await waitFor(() => expect(screen.getByRole("button", { name: /Stop & save|Retry save/ })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "Close attendance" }));
  fireEvent.click(screen.getByText("Keep reviewing"));
  expect(props.onClose).not.toHaveBeenCalled();
  escapeDialog();
  fireEvent.click(screen.getByText(discard));
  expect(props.onClose).toHaveBeenCalledOnce();
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(socket.emit.mock.calls.filter(([name]) => name === "end_session")).toHaveLength(1);
});

it("keeps repeated keyboard Escape and native close from hiding the session", async () => {
  const { props } = await start();
  emit(alex);
  signal("disconnect");
  const dialog = screen.getByRole("dialog");
  for (let attempt = 0; attempt < 3; attempt++) {
    expect(fireEvent.keyDown(dialog, { key: "Escape" })).toBe(false);
    expect(screen.getByText("Keep reviewing")).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Escape", repeat: true });
    expect(screen.getByText("Keep reviewing")).toHaveFocus();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.getByText(/1 checked in/)).toBeInTheDocument();
  }
  // Some platforms send a non-cancelable cancel followed by native close.
  fireEvent(dialog, new Event("cancel"));
  dialog.close();
  fireEvent(dialog, new Event("close"));
  expect(dialog.open).toBe(true);
  expect(screen.getByText("Keep reviewing")).toHaveFocus();
  expect(props.onClose).not.toHaveBeenCalled();
  expect(api.post).not.toHaveBeenCalled();
  expect(socket.emit).not.toHaveBeenCalledWith("end_session", expect.anything());
});
