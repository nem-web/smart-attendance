import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { toast } from "react-hot-toast";
import StudentList, { STUDENTS_PAGE_SIZE } from "../StudentList";
import {
  fetchMySubjects,
  fetchStudentsTrends,
  fetchSubjectStudents,
} from "../../api/teacher";

vi.mock("../../api/teacher", () => ({
  fetchMySubjects: vi.fn(),
  fetchSubjectStudents: vi.fn(),
  fetchStudentsTrends: vi.fn(),
  exportStudentRoster: vi.fn(),
}));

vi.mock("react-hot-toast", () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

const makeStudent = (index, overrides = {}) => {
  const present = overrides.present ?? (index % 2 === 0 ? 19 : 14);
  const absent = overrides.absent ?? (20 - present);
  return {
    student_id: `student-${index}`,
    name: `Student ${String(index).padStart(2, "0")}`,
    roll: `R${String(index).padStart(3, "0")}`,
    avatar: `https://example.com/${index}.png`,
    verified: true,
    attendance: { present, absent },
    ...overrides,
  };
};

const makeStudents = (count, prefix = "Maths") =>
  Array.from({ length: count }, (_, idx) => {
    const num = idx + 1;
    // Decreasing attendance so default desc sort preserves numeric order
    const present = Math.max(0, 100 - num);
    const absent = 100 - present;
    return {
      student_id: `${prefix.toLowerCase()}-${num}`,
      name: `${prefix} Student ${String(num).padStart(2, "0")}`,
      roll: `${prefix[0]}${String(num).padStart(3, "0")}`,
      avatar: `https://example.com/${prefix}-${num}.png`,
      verified: true,
      attendance: { present, absent },
    };
  });

const subjects = [
  { _id: "maths", name: "Maths", code: "M1" },
  { _id: "physics", name: "Physics", code: "P1" },
];

const renderPage = () =>
  render(
    <MemoryRouter>
      <StudentList />
    </MemoryRouter>
  );

const getPrevButton = () =>
  screen.getByRole("button", { name: "students.pagination.previous" });
const getNextButton = () =>
  screen.getByRole("button", { name: "students.pagination.next" });

const selectSubject = async (id) => {
  await screen.findByText("Maths (M1)");
  fireEvent.change(screen.getByRole("combobox"), { target: { value: id } });
};

const getTableBody = () => screen.getAllByRole("rowgroup")[1];

describe("StudentList pagination and subject scoping", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    fetchMySubjects.mockResolvedValue(subjects);
    fetchStudentsTrends.mockResolvedValue({});
  });

  it("disables both pagination buttons when there are no results", async () => {
    fetchSubjectStudents.mockResolvedValue([]);
    renderPage();

    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();

    await selectSubject("maths");
    expect(await screen.findByText("students.no_students_found")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();
  });

  it("disables both pagination buttons when all verified students fit on one page", async () => {
    fetchSubjectStudents.mockResolvedValue([
      ...makeStudents(3, "Maths"),
      makeStudent(99, { verified: false, name: "Unverified Student" }),
    ]);
    renderPage();

    await selectSubject("maths");
    const tbody = getTableBody();
    expect(await within(tbody).findByText("Maths Student 01")).toBeInTheDocument();
    expect(within(tbody).queryByText("Unverified Student")).not.toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();
  });

  it("navigates forward and backward across pages with correct boundary states", async () => {
    const total = STUDENTS_PAGE_SIZE + 5;
    fetchSubjectStudents.mockResolvedValue(makeStudents(total, "Maths"));
    renderPage();

    await selectSubject("maths");
    const tbody = getTableBody();
    expect(await within(tbody).findByText("Maths Student 01")).toBeInTheDocument();
    expect(within(tbody).getByText(`Maths Student ${STUDENTS_PAGE_SIZE}`)).toBeInTheDocument();
    expect(within(tbody).queryByText(`Maths Student ${STUDENTS_PAGE_SIZE + 1}`)).not.toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeEnabled();

    fireEvent.click(getNextButton());
    expect(within(tbody).queryByText("Maths Student 01")).not.toBeInTheDocument();
    expect(within(tbody).getByText(`Maths Student ${STUDENTS_PAGE_SIZE + 1}`)).toBeInTheDocument();
    expect(within(tbody).getByText(`Maths Student ${total}`)).toBeInTheDocument();
    expect(getPrevButton()).toBeEnabled();
    expect(getNextButton()).toBeDisabled();

    fireEvent.click(getPrevButton());
    expect(within(tbody).getByText("Maths Student 01")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeEnabled();
  });

  it("resets to page 1 on search, filter, and sort changes and handles empty filtered results", async () => {
    const list = [
      ...makeStudents(26, "Maths"),
      makeStudent(900, { name: "Null Roll Student", roll: null, present: 10, absent: 10 }),
    ];
    fetchSubjectStudents.mockResolvedValue(list);
    renderPage();

    await selectSubject("maths");
    const tbody = getTableBody();
    expect(await within(tbody).findByText("Maths Student 01")).toBeInTheDocument();

    // Advance to page 2
    fireEvent.click(getNextButton());
    expect(within(tbody).getByText("Maths Student 26")).toBeInTheDocument();

    // Search resets to page 1 and safely matches records with missing roll
    const searchInput = screen.getByPlaceholderText("students.search_placeholder");
    fireEvent.change(searchInput, { target: { value: "Null Roll" } });
    expect(within(tbody).getByText("Null Roll Student")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();

    // Non-matching search yields empty state with disabled boundaries
    fireEvent.change(searchInput, { target: { value: "DoesNotExist" } });
    expect(within(tbody).getByText("students.no_students_found")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();

    // Clear search and move to page 2 again, then toggle sort -> resets to page 1
    fireEvent.change(searchInput, { target: { value: "" } });
    fireEvent.click(getNextButton());
    expect(getPrevButton()).toBeEnabled();
    fireEvent.click(screen.getByTitle("students.sort_by_attendance"));
    expect(getPrevButton()).toBeDisabled();
    expect(within(tbody).getByText("Null Roll Student")).toBeInTheDocument();

    // Move to page 2, then apply a filter -> resets to page 1
    fireEvent.click(getNextButton());
    expect(getPrevButton()).toBeEnabled();
    fireEvent.click(screen.getByTitle("students.filters.high"));
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();
    expect(within(tbody).getByText("Maths Student 01")).toBeInTheDocument();
  });

  it("resets page and hides stale results when changing or clearing subjects", async () => {
    const mathsStudents = makeStudents(STUDENTS_PAGE_SIZE + 2, "Maths");
    const physicsStudents = makeStudents(STUDENTS_PAGE_SIZE + 1, "Physics");

    let resolvePhysics;
    fetchSubjectStudents.mockImplementation((subjectId) => {
      if (subjectId === "maths") return Promise.resolve(mathsStudents);
      return new Promise((resolve) => {
        resolvePhysics = resolve;
      });
    });

    renderPage();
    await selectSubject("maths");
    const tbody = getTableBody();
    expect(await within(tbody).findByText("Maths Student 01")).toBeInTheDocument();

    fireEvent.click(getNextButton());
    expect(within(tbody).getByText(`Maths Student ${STUDENTS_PAGE_SIZE + 1}`)).toBeInTheDocument();

    // Switch to physics before it resolves: maths rows must disappear immediately
    await selectSubject("physics");
    expect(within(tbody).queryByText(`Maths Student ${STUDENTS_PAGE_SIZE + 1}`)).not.toBeInTheDocument();
    expect(within(tbody).getByText("Loading...")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();

    resolvePhysics(physicsStudents);
    expect(await within(tbody).findByText("Physics Student 01")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeEnabled();

    // Clearing the subject removes previous subject results immediately
    await selectSubject("");
    expect(within(tbody).queryByText("Physics Student 01")).not.toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();
  });

  it("ignores out-of-order responses from an earlier subject request", async () => {
    const resolvers = {};
    fetchSubjectStudents.mockImplementation(
      (subjectId) =>
        new Promise((resolve) => {
          resolvers[subjectId] = resolve;
        })
    );

    renderPage();
    await selectSubject("maths");
    await selectSubject("physics");

    // Resolve physics first, then stale maths response
    resolvers.physics(makeStudents(2, "Physics"));
    const tbody = getTableBody();
    expect(await within(tbody).findByText("Physics Student 01")).toBeInTheDocument();

    resolvers.maths(makeStudents(2, "Maths"));
    await waitFor(() => {
      expect(within(tbody).getByText("Physics Student 01")).toBeInTheDocument();
      expect(within(tbody).queryByText("Maths Student 01")).not.toBeInTheDocument();
    });
  });

  it("shows error toast and clears loading without stale data if fetch fails", async () => {
    fetchSubjectStudents.mockRejectedValueOnce(new Error("Network error"));
    renderPage();

    await selectSubject("maths");
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith("Failed to load student data");
    });
    expect(screen.getByText("students.no_students_found")).toBeInTheDocument();
    expect(getPrevButton()).toBeDisabled();
    expect(getNextButton()).toBeDisabled();
  });
});
