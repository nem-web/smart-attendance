import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import api from "../../api/axiosClient";
import Reports from "../Reports";

vi.mock("../../api/axiosClient", () => ({ default: { get: vi.fn() } }));
vi.mock("react-hot-toast", () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

const student = (name) => ({ student_id: name, name, roll: "1", present: 1, absent: 1 });
const manyStudents = Array.from({ length: 30 }, (_, i) => student(`Student ${i + 1}`));

/** Answers each preview request when the test says so. */
let requests;
const answer = async (index, students, days_without_details = 0) => {
  requests[index].resolve({ data: { students, days_without_details } });
};

const type = (label, value) =>
  fireEvent.change(screen.getByPlaceholderText(label), { target: { value } });
const selectSubject = async (id = "maths") => {
  await screen.findByText("Maths (M1)");
  fireEvent.change(screen.getByRole("combobox"), { target: { value: id } });
};
const lastParams = () => requests.at(-1).params;

describe("Reports date range", () => {
  beforeEach(() => {
    requests = [];
    api.get.mockImplementation((url, config) => {
      if (url !== "/reports/preview") {
        return Promise.resolve({
          data: [
            { _id: "maths", name: "Maths", code: "M1" },
            { _id: "physics", name: "Physics", code: "P1" },
          ],
        });
      }
      return new Promise((resolve, reject) => {
        requests.push({ params: config.params, resolve, reject });
      });
    });
    render(<Reports />);
  });

  it("selects, keeps and clears both dates", async () => {
    await selectSubject();
    expect(lastParams()).toEqual({ subject_id: "maths" });

    type("Start date", "05/01/2026");
    type("End date", "07/01/2026");
    expect(screen.getByPlaceholderText("Start date")).toHaveValue("05/01/2026");
    expect(screen.getByPlaceholderText("End date")).toHaveValue("07/01/2026");
    expect(lastParams()).toEqual({
      subject_id: "maths",
      start_date: "2026-01-05",
      end_date: "2026-01-07",
    });

    fireEvent.click(screen.getAllByRole("button", { name: /close/i })[0]);
    expect(screen.getByPlaceholderText("Start date")).toHaveValue("");
    expect(lastParams()).toEqual({ subject_id: "maths", end_date: "2026-01-07" });
  });

  it("accepts one day and rejects an end date before the start date", async () => {
    await selectSubject();
    type("Start date", "05/01/2026");
    type("End date", "05/01/2026");
    expect(screen.queryByRole("alert")).toBeNull();
    const count = requests.length;

    type("End date", "04/01/2026");
    expect(screen.getByRole("alert")).toHaveTextContent("reports.filters.invalid_range");
    expect(requests).toHaveLength(count);

    global.fetch = vi.fn();
    fireEvent.click(screen.getByText("Export CSV"));
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("exports the same dates as the preview", async () => {
    await selectSubject();
    type("Start date", "05/01/2026");
    type("End date", "07/01/2026");

    global.fetch = vi.fn().mockResolvedValue({ ok: false });
    fireEvent.click(screen.getByText("Export CSV"));
    await waitFor(() => expect(global.fetch).toHaveBeenCalled());

    const url = new URL(global.fetch.mock.calls[0][0], "http://localhost");
    expect(Object.fromEntries(url.searchParams)).toEqual(lastParams());
  });

  it("never shows an old answer for new filters", async () => {
    await selectSubject();
    await answer(0, [student("All time")]);
    expect(await screen.findByText("All time")).toBeInTheDocument();

    type("Start date", "05/01/2026");
    expect(screen.queryByText("All time")).toBeNull();
    expect(screen.getByText("reports.table.loading")).toBeInTheDocument();

    type("Start date", "06/01/2026");
    await answer(2, [student("From 6 January")]);
    await answer(1, [student("From 5 January")]);
    expect(await screen.findByText("From 6 January")).toBeInTheDocument();
    expect(screen.queryByText("From 5 January")).toBeNull();
  });

  it("goes back to page 1 for new dates or another subject", async () => {
    await selectSubject();
    await answer(0, manyStudents);
    const next = () => fireEvent.click(screen.getByText("reports.pagination.next"));
    await screen.findByText("Student 1");
    next();
    expect(screen.getByText("Student 26")).toBeInTheDocument();

    type("Start date", "05/01/2026");
    await answer(1, manyStudents);
    expect(await screen.findByText("Student 1")).toBeInTheDocument();
    next();

    await selectSubject("physics");
    await answer(2, manyStudents);
    expect(await screen.findByText("Student 1")).toBeInTheDocument();
  });

  it("says when days are missing and when loading fails", async () => {
    await selectSubject();
    await answer(0, [student("Asha")], 3);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "reports.preview.missing_days"
    );

    type("Start date", "05/01/2026");
    requests[1].reject(new Error("500"));
    expect(await screen.findByText("reports.table.load_failed")).toBeInTheDocument();
  });
});
