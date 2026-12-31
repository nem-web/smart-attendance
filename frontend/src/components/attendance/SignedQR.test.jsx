import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import api from "../../api/axiosClient";
import { authenticateDevice } from "../../api/webauthn";
import LiveAttendanceModal from "./LiveAttendanceModal";
import MarkWithQR from "../../students/pages/MarkWithQR";

vi.mock("../../api/axiosClient", () => ({
  default: { get: vi.fn(), post: vi.fn() },
}));
vi.mock("../../api/teacher", () => ({ fetchSubjectStudents: async () => [] }));
vi.mock("../../socket", () => ({
  createSocket: () => ({
    connected: true, on: vi.fn(), off: vi.fn(), disconnect: vi.fn(),
    emit: (event, body, ack) => {
      if (event === "join_session") ack({ sessionId: body.sessionId, generation: "room:1" });
    },
  }),
}));
vi.mock("qrcode.react", () => ({ QRCodeCanvas: ({ value }) => <output>{value}</output> }));
vi.mock("../../students/components/QRScanner", () => ({
  default: ({ onScanSuccess, onClose }) => <>
    <button onClick={() => onScanSuccess("exact.signed.text")}>Scan</button>
    <button onClick={onClose}>Close scanner</button>
  </>,
}));
vi.mock("../../api/webauthn", () => ({ authenticateDevice: vi.fn() }));
vi.mock("../DeviceBindingOtpModal", () => ({ default: () => null }));

beforeEach(() => {
  authenticateDevice.mockResolvedValue({ id: "proof" });
  vi.stubGlobal("navigator", {
    geolocation: { getCurrentPosition: vi.fn((done) => done({ coords: { latitude: 10, longitude: 76 } })) },
  });
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.resetAllMocks();
});

it("uses the server session and drops the old QR when refresh fails", async () => {
  vi.useFakeTimers();
  api.get.mockResolvedValueOnce({ data: { qr_token: "signed", expires_in_seconds: 5 } })
    .mockRejectedValueOnce(new Error("offline"));
  await act(async () => {
    render(<LiveAttendanceModal sessionId="issued" subjectId="course" onClose={vi.fn()} />);
  });
  expect(api.get).toHaveBeenCalledWith("/qr/generate", expect.objectContaining({
    params: { course_id: "course", session_id: "issued", generation: "room:1" },
  }));
  expect(screen.getByText("signed")).toBeInTheDocument();
  await act(async () => vi.advanceTimersByTimeAsync(5000));
  expect(screen.queryByText("signed")).toBeNull();
  expect(screen.getByText(/QR unavailable/)).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(2);
});

it("submits the unmodified scan with location and device proof, without identity claims", async () => {
  api.post.mockResolvedValue({ data: { success: true } });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(await screen.findByText("Scan"));
  expect(await screen.findByText(/marked successfully/)).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledExactlyOnceWith("/attendance/qr-mark", {
    qr_token: "exact.signed.text", location: { lat: 10, lng: 76 },
    webauthn_credential: { id: "proof" },
  });
});

it.each([["qr_fallback", true], ["qr", false]])("explains a %s check-in", async (method, explained) => {
  api.post.mockResolvedValue({ data: { success: true, method } });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(await screen.findByText("Scan"));
  expect(await screen.findByText(/marked successfully/)).toBeInTheDocument();
  expect(screen.queryByText(/face recognition is unavailable/) !== null).toBe(explained);
});

it("reports a duplicate without showing a second success", async () => {
  api.post.mockRejectedValue({
    response: { status: 409, data: { detail: "Attendance already marked for today" } },
  });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(await screen.findByText("Scan"));
  expect(await screen.findByText("Already Marked!")).toBeInTheDocument();
  expect(screen.queryByText(/marked successfully/)).toBeNull();
});

it("does not report a replay conflict as confirmed attendance", async () => {
  api.post.mockRejectedValue({
    response: { status: 409, data: { detail: "QR code already used. Check attendance before retrying." } },
  });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(await screen.findByText("Scan"));
  expect(await screen.findByText(/check attendance before retrying/i)).toBeInTheDocument();
  expect(screen.queryByText("Already Marked!")).toBeNull();
});

it("waits for both passkey and location before reading a short-lived code", async () => {
  let approve;
  authenticateDevice.mockReturnValueOnce(new Promise((resolve) => { approve = resolve; }));
  let allowLocation;
  const locate = navigator.geolocation.getCurrentPosition;
  locate.mockImplementationOnce((done) => { allowLocation = done; });
  api.post.mockResolvedValue({ data: { success: true } });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  expect(screen.queryByText("Scan")).toBeNull();
  await act(async () => approve({ id: "pre-approved" }));
  expect(screen.queryByText("Scan")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
  await act(async () => allowLocation({ coords: { latitude: 1, longitude: 2 } }));
  fireEvent.click(screen.getByText("Scan"));
  expect(api.post).toHaveBeenCalledExactlyOnceWith("/attendance/qr-mark", {
    qr_token: "exact.signed.text", location: { lat: 1, lng: 2 },
    webauthn_credential: { id: "pre-approved" },
  });
  expect(authenticateDevice).toHaveBeenCalledTimes(1);
  expect(locate).toHaveBeenCalledTimes(1);
  expect(await screen.findByText(/marked successfully/)).toBeInTheDocument();
});

it("keeps the camera closed on passkey cancellation and requests fresh proof on retry", async () => {
  authenticateDevice.mockRejectedValueOnce(new DOMException("Denied", "NotAllowedError"));
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  expect(await screen.findByText(/check cancelled/)).toBeInTheDocument();
  expect(screen.queryByText("Scan")).toBeNull();
  fireEvent.click(screen.getByText("Try Again"));
  fireEvent.click(await screen.findByText("Close scanner"));
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  expect(await screen.findByText("Scan")).toBeInTheDocument();
  expect(authenticateDevice).toHaveBeenCalledTimes(3);
  expect(api.post).not.toHaveBeenCalled();
});

it("finishes the GPS timeout fallback before opening the scanner", async () => {
  const locate = navigator.geolocation.getCurrentPosition;
  locate.mockImplementationOnce((_, fail) => fail({ code: 3, TIMEOUT: 3 }));
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  expect(await screen.findByText("Scan")).toBeInTheDocument();
  expect(locate).toHaveBeenCalledTimes(2);
  expect(locate.mock.calls[1][2].enableHighAccuracy).toBe(false);
  expect(api.post).not.toHaveBeenCalled();
});

it("does not post with a stale location after a long camera wait", async () => {
  navigator.geolocation.getCurrentPosition.mockImplementationOnce((done) =>
    done({ coords: { latitude: 10, longitude: 76 }, timestamp: Date.now() - 61000 }));
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(await screen.findByText("Scan"));
  expect(screen.getByText(/location is out of date/)).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});
