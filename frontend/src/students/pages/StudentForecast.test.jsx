import React from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { useQuery } from "@tanstack/react-query";
import StudentForecast from "./StudentForecast";

vi.mock("@tanstack/react-query", () => ({ useQuery: vi.fn() }));
vi.mock("../../api/auth", () => ({ fetchMyStudentProfile: vi.fn() }));
vi.mock("../components/StudentNavigation", () => ({ default: () => null }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({ i18n: {}, t: (key, opts) => opts?.defaultValue ?? key }),
}));
vi.mock("recharts", () => ({
  ResponsiveContainer: () => null, PieChart: () => null,
  Pie: () => null, Cell: () => null,
}));

afterEach(cleanup);

it("projects from recorded counts and the default 12 future classes", () => {
  useQuery.mockReturnValue({
    data: { attendance: { present: 2, total_classes: 5, percentage: 40 } },
  });
  render(<StudentForecast />);
  expect(screen.getByText("40%")).toBeTruthy();
  expect(screen.getAllByText("82%")).toHaveLength(2);
});

it.each([
  [{ isError: true }, "Could not load attendance."],
  [{ data: { attendance: { total_classes: 0 } } }, "No attendance recorded yet."],
])("avoids demo percentages for unavailable data", (state, message) => {
  useQuery.mockReturnValue(state);
  render(<StudentForecast />);
  expect(screen.getByRole("status").textContent).toBe(message);
  expect(screen.queryByText(/%/)).toBeNull();
});
