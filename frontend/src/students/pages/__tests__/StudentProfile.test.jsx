import { render, screen, waitFor } from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";

import StudentProfile from "../StudentProfile";

import { fetchMyStudentProfile, logout } from "../../../api/auth.js";
import {
  fetchAvailableSubjects,
  fetchMySubjects,
  addSubjectToStudent,
  removeSubjectFromStudent,
  uploadFaceImage,
} from "../../../api/students.js";
import { registerDevice } from "../../../api/webauthn";
import { updateOfflineSession } from "../../../utils/offlineStorage";

vi.mock("../../../api/auth.js", () => ({
  fetchMyStudentProfile: vi.fn(),
  logout: vi.fn(),
}));

vi.mock("../../../api/students.js", () => ({
  fetchAvailableSubjects: vi.fn(),
  fetchMySubjects: vi.fn(),
  addSubjectToStudent: vi.fn(),
  removeSubjectFromStudent: vi.fn(),
  uploadFaceImage: vi.fn(),
}));

vi.mock("../../../api/webauthn", () => ({
  registerDevice: vi.fn(),
}));

vi.mock("../../../utils/offlineStorage", () => ({
  updateOfflineSession: vi.fn(),
}));

vi.mock("../../../components/LogoutConfirmDialog.jsx", () => ({
  default: () => null,
}));

vi.mock("../../components/StudentNavigation", () => ({
  default: () => null,
}));

vi.mock("../../components/ProfileSkeleton", () => ({
  default: () => <div>Loading profile...</div>,
}));

vi.mock("../../../components/SubjectAttendanceCard", () => ({
  default: () => null,
}));

vi.mock("../../../theme/ThemeContext", () => ({
  useTheme: () => ({
    theme: "Light",
    setTheme: vi.fn(),
  }),
}));

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });

  return ({ children }) => (
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>
  );
};

const createProfile = (overrides = {}) => ({
  name: "Test Student",
  roll: "TEST001",
  year: "2nd",
  branch: "CSE",
  email: "test@example.com",
  image_url: null,
  attendance: {
    present: 8,
    total_classes: 10,
    absent: 2,
    percentage: 80,
  },
  ...overrides,
});

const renderProfile = () =>
  render(<StudentProfile />, { wrapper: createWrapper() });

describe("StudentProfile", () => {
  beforeEach(() => {
    vi.clearAllMocks();

    fetchMyStudentProfile.mockResolvedValue(createProfile());
    fetchMySubjects.mockResolvedValue([]);
    fetchAvailableSubjects.mockResolvedValue([]);

    addSubjectToStudent.mockResolvedValue({});
    removeSubjectFromStudent.mockResolvedValue({});
    uploadFaceImage.mockResolvedValue({});
    registerDevice.mockResolvedValue({});
    updateOfflineSession.mockResolvedValue({});
    logout.mockResolvedValue({});
  });

  it("shows the loading skeleton while the profile request is pending", () => {
    fetchMyStudentProfile.mockReturnValue(new Promise(() => {}));

    renderProfile();

    expect(screen.getByText("Loading profile...")).toBeInTheDocument();
  });

  // Add error test here
  it("shows an error state when the profile request fails", async () => {
    fetchMyStudentProfile.mockRejectedValue(
      new Error("Unable to load student profile"),
    );

    renderProfile();

    expect(await screen.findByText("profile.error")).toBeInTheDocument();
  });

  it("does not display invented personal details when profile fields are missing", async () => {
    fetchMyStudentProfile.mockResolvedValue(
      createProfile({
        name: "",
        roll: "",
        year: "",
        branch: "",
        email: "",
      }),
    );

    renderProfile();

    await waitFor(() => {
      expect(screen.queryByText("Loading profile...")).not.toBeInTheDocument();
    });

    expect(screen.queryByText("John")).not.toBeInTheDocument();
    expect(screen.queryByText("21CS045")).not.toBeInTheDocument();
    expect(screen.queryByText("ananya@example.edu")).not.toBeInTheDocument();

    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(1);
  });

  it("shows no attendance recorded when there are zero classes", async () => {
    fetchMyStudentProfile.mockResolvedValue(
      createProfile({
        attendance: {
          present: 0,
          total_classes: 0,
          absent: 0,
          percentage: 0,
        },
      }),
    );

    renderProfile();

    expect(
      await screen.findByText("No attendance recorded"),
    ).toBeInTheDocument();

    expect(
      screen.getByText("profile.summary.attended").parentElement,
    ).toHaveTextContent("0");

    expect(
      screen.getByText("profile.summary.total").parentElement,
    ).toHaveTextContent("0");

    expect(
      screen.queryByText("profile.summary.off_track"),
    ).not.toBeInTheDocument();
  });

  it("uses the profile attendance summary instead of conflicting subject data", async () => {
    fetchMyStudentProfile.mockResolvedValue(
      createProfile({
        attendance: {
          present: 2,
          total_classes: 10,
          absent: 8,
          percentage: 90,
        },
      }),
    );

    fetchMySubjects.mockResolvedValue([
      {
        _id: "subject-1",
        name: "Mathematics",
        attendance: {
          present: 9,
          total_classes: 10,
          percentage: 90,
        },
      },
    ]);

    const { container } = renderProfile();

    expect(await screen.findByText("20.00%")).toBeInTheDocument();

    expect(
      screen.getByText("profile.summary.attended").parentElement,
    ).toHaveTextContent("2");

    expect(
      screen.getByText("profile.summary.total").parentElement,
    ).toHaveTextContent("10");

    expect(screen.getByText("profile.summary.off_track")).toBeInTheDocument();

    const progressBar = container.querySelector(".h-full.rounded-full");

    expect(progressBar).toHaveStyle({ width: "20%" });
  });

  it("shows on track when attendance is at least 75%", async () => {
    fetchMyStudentProfile.mockResolvedValue(
      createProfile({
        attendance: {
          present: 8,
          total_classes: 10,
          absent: 2,
          percentage: 80,
        },
      }),
    );

    renderProfile();

    expect(await screen.findByText("80.00%")).toBeInTheDocument();

    expect(screen.getByText("profile.summary.on_track")).toBeInTheDocument();
  });

  it("shows attendance unavailable when the summary is incomplete", async () => {
    fetchMyStudentProfile.mockResolvedValue(
      createProfile({
        attendance: {
          present: 5,
          percentage: 50,
        },
      }),
    );

    renderProfile();

    expect(
      await screen.findByText("Attendance data unavailable"),
    ).toBeInTheDocument();

    expect(screen.getAllByText("N/A").length).toBeGreaterThanOrEqual(1);
  });

  it("shows attendance unavailable when counts are invalid", async () => {
    fetchMyStudentProfile.mockResolvedValue(
      createProfile({
        attendance: {
          present: 12,
          total_classes: 10,
        },
      }),
    );

    renderProfile();

    expect(
      await screen.findByText("Attendance data unavailable"),
    ).toBeInTheDocument();
  });
});
