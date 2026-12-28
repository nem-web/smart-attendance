import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import App from "./App";

vi.mock("./theme/ThemeContext", () => ({
  useTheme: () => ({ theme: "light", setTheme: vi.fn() }),
}));

vi.mock("./hooks/useDeviceBinding", () => ({
  useDeviceBinding: () => ({
    isModalOpen: false,
    closeModal: vi.fn(),
    userEmail: "",
    handleSuccess: vi.fn(),
  }),
}));

vi.mock("./components/Header", () => ({
  default: () => <div data-testid="header">Header</div>,
}));

vi.mock("./components/DeviceBindingOtpModal", () => ({
  default: () => null,
}));

vi.mock("./pages/Login", () => ({
  default: () => <div data-testid="login-page">Login Page</div>,
}));
vi.mock("./pages/Register", () => ({
  default: () => <div data-testid="register-page">Register Page</div>,
}));
vi.mock("./pages/ForgotPassword", () => ({
  default: () => <div data-testid="forgot-password-page">Forgot Password Page</div>,
}));
vi.mock("./pages/OAuthCallback", () => ({
  default: () => <div data-testid="oauth-callback-page">OAuth Callback Page</div>,
}));

vi.mock("./pages/Dashboard", () => ({
  default: () => <div data-testid="teacher-dashboard">Teacher Dashboard</div>,
}));
vi.mock("./pages/MarkAttendance", () => ({
  default: () => <div data-testid="teacher-attendance">Mark Attendance</div>,
}));
vi.mock("./pages/StudentList", () => ({
  default: () => <div data-testid="teacher-students">Student List</div>,
}));
vi.mock("./pages/Analytics", () => ({
  default: () => <div data-testid="teacher-analytics">Analytics</div>,
}));
vi.mock("./pages/Reports", () => ({
  default: () => <div data-testid="teacher-reports">Reports</div>,
}));
vi.mock("./pages/ManageSchedule", () => ({
  default: () => <div data-testid="teacher-schedule">Manage Schedule</div>,
}));
vi.mock("./pages/Messaging", () => ({
  default: () => <div data-testid="teacher-messaging">Messaging</div>,
}));
vi.mock("./pages/Settings", () => ({
  default: () => <div data-testid="teacher-settings">Settings</div>,
}));
vi.mock("./pages/AddStudents", () => ({
  default: () => <div data-testid="teacher-add-students">Add Students</div>,
}));

vi.mock("./students/pages/StudentDashboard", () => ({
  default: () => <div data-testid="student-dashboard">Student Dashboard</div>,
}));
vi.mock("./students/pages/StudentSubjects", () => ({
  default: () => <div data-testid="student-subjects">Student Subjects</div>,
}));
vi.mock("./students/pages/StudentForecast", () => ({
  default: () => <div data-testid="student-forecast">Student Forecast</div>,
}));
vi.mock("./students/pages/StudentProfile", () => ({
  default: () => <div data-testid="student-profile">Student Profile</div>,
}));
vi.mock("./students/pages/MarkWithQR", () => ({
  default: () => <div data-testid="student-mark-qr">Mark With QR</div>,
}));

vi.mock("./pages/Parents/layouts/ParentDashboardLayout", async () => {
  const { Outlet } = await import("react-router-dom");
  return {
    default: () => (
      <div data-testid="parent-layout">
        <Outlet />
      </div>
    ),
  };
});
vi.mock("./pages/Parents/ParentOverview", () => ({
  default: () => <div data-testid="parent-dashboard">Parent Dashboard</div>,
}));

function renderAt(path) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>
  );
}

function setAuth(role, token = "valid-token") {
  localStorage.setItem("token", token);
  localStorage.setItem("user", JSON.stringify({ id: 1, role }));
}

describe("App route guards", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  describe("Anonymous user", () => {
    it.each([
      "/dashboard",
      "/attendance",
      "/students",
      "/analytics",
      "/reports",
      "/manage-schedule",
      "/messaging",
      "/settings",
      "/add-students",
      "/student-dashboard",
      "/student-subjects",
      "/student-forecast",
      "/student-profile",
      "/student-mark-qr",
      "/parent/dashboard",
    ])("redirects %s to /login without rendering protected UI", async (path) => {
      renderAt(path);
      expect(await screen.findByTestId("login-page")).toBeInTheDocument();
    });

    it("redirects to /login when user JSON is malformed", async () => {
      localStorage.setItem("token", "valid-token");
      localStorage.setItem("user", "{bad-json");
      renderAt("/dashboard");
      expect(await screen.findByTestId("login-page")).toBeInTheDocument();
    });

    it("redirects to /login when user role is not a string", async () => {
      localStorage.setItem("token", "valid-token");
      localStorage.setItem("user", JSON.stringify({ id: 1, role: 123 }));
      renderAt("/dashboard");
      expect(await screen.findByTestId("login-page")).toBeInTheDocument();
    });

    it.each([
      ["/login", "login-page"],
      ["/register", "register-page"],
      ["/forgot-password", "forgot-password-page"],
      ["/oauth-callback", "oauth-callback-page"],
    ])("allows access to public route %s", async (path, testId) => {
      renderAt(path);
      expect(await screen.findByTestId(testId)).toBeInTheDocument();
    });
  });

  describe("Teacher user", () => {
    beforeEach(() => {
      setAuth("teacher");
    });

    it("allows access to teacher routes", async () => {
      renderAt("/dashboard");
      expect(await screen.findByTestId("teacher-dashboard")).toBeInTheDocument();
    });

    it("redirects student and parent routes to /dashboard", async () => {
      renderAt("/student-dashboard");
      expect(await screen.findByTestId("teacher-dashboard")).toBeInTheDocument();
    });

    it("redirects parent routes to /dashboard", async () => {
      renderAt("/parent/dashboard");
      expect(await screen.findByTestId("teacher-dashboard")).toBeInTheDocument();
    });
  });

  describe("Student user", () => {
    beforeEach(() => {
      setAuth("student");
    });

    it("allows access to student routes", async () => {
      renderAt("/student-dashboard");
      expect(await screen.findByTestId("student-dashboard")).toBeInTheDocument();
    });

    it("redirects teacher routes to /student-dashboard", async () => {
      renderAt("/dashboard");
      expect(await screen.findByTestId("student-dashboard")).toBeInTheDocument();
    });

    it("redirects parent routes to /student-dashboard", async () => {
      renderAt("/parent/dashboard");
      expect(await screen.findByTestId("student-dashboard")).toBeInTheDocument();
    });
  });

  describe("Parent user", () => {
    beforeEach(() => {
      setAuth("parent");
    });

    it("allows access to parent routes", async () => {
      renderAt("/parent/dashboard");
      expect(await screen.findByTestId("parent-dashboard")).toBeInTheDocument();
    });

    it("redirects teacher routes to /parent/dashboard", async () => {
      renderAt("/dashboard");
      expect(await screen.findByTestId("parent-dashboard")).toBeInTheDocument();
    });

    it("redirects student routes to /parent/dashboard", async () => {
      renderAt("/student-dashboard");
      expect(await screen.findByTestId("parent-dashboard")).toBeInTheDocument();
    });
  });
});
