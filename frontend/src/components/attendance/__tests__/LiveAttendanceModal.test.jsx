import toast from "react-hot-toast";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import api from "../../../api/axiosClient";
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
  createSocket: () => ({ connected: true, on: vi.fn(), off: vi.fn(), connect: vi.fn(), disconnect: vi.fn(), emit: vi.fn() }),
}));
vi.mock("../RotatingQR", () => ({ default: () => null }));

describe("LiveAttendanceModal", () => {
  it("sends today's date when the session is saved", async () => {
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
    });
  });
});
