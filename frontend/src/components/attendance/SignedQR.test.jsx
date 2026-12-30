import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import api from "../../api/axiosClient";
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
  default: ({ onScanSuccess }) => <button onClick={() => onScanSuccess("exact.signed.text")}>Scan</button>,
}));
vi.mock("../../api/webauthn", () => ({ authenticateDevice: async () => ({ id: "proof" }) }));
vi.mock("../DeviceBindingOtpModal", () => ({ default: () => null }));

beforeEach(() => {
  vi.stubGlobal("navigator", {
    geolocation: { getCurrentPosition: (done) => done({ coords: { latitude: 10, longitude: 76 } }) },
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
  fireEvent.click(screen.getByText("Scan"));
  expect(await screen.findByText(/marked successfully/)).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledExactlyOnceWith("/attendance/qr-mark", {
    qr_token: "exact.signed.text", location: { lat: 10, lng: 76 },
    webauthn_credential: { id: "proof" },
  });
});

it("reports a duplicate without showing a second success", async () => {
  api.post.mockRejectedValue({
    response: { status: 409, data: { detail: "Attendance already marked for today" } },
  });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(screen.getByText("Scan"));
  expect(await screen.findByText("Already Marked!")).toBeInTheDocument();
  expect(screen.queryByText(/marked successfully/)).toBeNull();
});

it("does not report a replay conflict as confirmed attendance", async () => {
  api.post.mockRejectedValue({
    response: { status: 409, data: { detail: "QR code already used. Check attendance before retrying." } },
  });
  render(<MemoryRouter><MarkWithQR /></MemoryRouter>);
  fireEvent.click(screen.getByText("Allow Location & Scan"));
  fireEvent.click(screen.getByText("Scan"));
  expect(await screen.findByText(/check attendance before retrying/i)).toBeInTheDocument();
  expect(screen.queryByText("Already Marked!")).toBeNull();
});
