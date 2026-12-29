import React from "react";
import {
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import Analytics from "../Analytics";

import {
  fetchSubjectAnalytics,
  fetchGlobalStats,
  fetchTopPerformers,
  fetchClassRisk,
  fetchAttendanceTrend,
} from "../../api/analytics";

import { fetchMySubjects } from "../../api/teacher";

// Mock API modules
vi.mock("../../api/analytics", () => ({
  fetchSubjectAnalytics: vi.fn(),
  fetchGlobalStats: vi.fn(),
  fetchTopPerformers: vi.fn(),
  fetchClassRisk: vi.fn(),
  fetchAttendanceTrend: vi.fn(),
}));

vi.mock("../../api/teacher", () => ({
  fetchMySubjects: vi.fn(),
}));

// Mock Recharts
vi.mock("recharts", () => ({
  ResponsiveContainer: ({ children }) => (
    <div data-testid="chart-container">{children}</div>
  ),
  AreaChart: () => <div data-testid="area-chart">AreaChart</div>,
  Area: () => <div />,
  XAxis: () => <div />,
  YAxis: () => <div />,
  CartesianGrid: () => <div />,
  Tooltip: () => <div />,
  PieChart: () => <div data-testid="pie-chart">PieChart</div>,
  Pie: () => <div />,
  Cell: () => <div />,
}));

describe("Analytics Page", () => {
  beforeEach(() => {
    vi.resetAllMocks();

    fetchMySubjects.mockResolvedValue([
      { _id: "1", name: "Math" },
      { _id: "2", name: "Science" },
    ]);

    fetchGlobalStats.mockResolvedValue({
      attendance: 85,
      avgLate: 3,
      riskCount: 1,
      lateTime: "N/A",
      totalPresent: 100,
      totalLate: 10,
      totalAbsent: 20,
      topSubjects: [],
    });

    fetchTopPerformers.mockResolvedValue({
      data: [
        { name: "Grade 9A", score: 95 },
        { name: "Grade 10A", score: 92 },
      ],
    });

    fetchClassRisk.mockResolvedValue({
      data: [
        { className: "Grade 11C", attendancePercentage: 60 },
      ],
    });

    fetchAttendanceTrend.mockResolvedValue({ data: [] });

    fetchSubjectAnalytics.mockResolvedValue({
      attendance: 90,
      avgLate: 5,
      riskCount: 2,
      lateTime: "09:00 AM",
      bestPerforming: [
        { name: "Rahul Kumar", score: 95 },
        { name: "Anjali Singh", score: 92 },
      ],
      needsSupport: [],
    });
  });

  it("renders global leaderboard by default", async () => {
    render(<Analytics />);

    const bestList = await screen.findByTestId(
      "best-performing-list"
    );

    const supportList = screen.getByTestId(
      "needing-support-list"
    );

    expect(
      within(bestList).getByText("Grade 9A")
    ).toBeInTheDocument();

    expect(
      within(bestList).getByText("Grade 10A")
    ).toBeInTheDocument();

    expect(
      within(supportList).getByText("Grade 11C")
    ).toBeInTheDocument();

    expect(
      within(bestList).queryByText("Rahul Kumar")
    ).not.toBeInTheDocument();
  });

  it("shows analytics skeleton while data is loading", async () => {
    fetchAttendanceTrend.mockReturnValue(
      new Promise(() => {})
    );

    render(<Analytics />);

    expect(
      await screen.findByRole("status", {
        name: "Loading analytics",
      })
    ).toBeInTheDocument();
  });

  it("renders student leaderboard when a subject is selected", async () => {
    render(<Analytics />);

    await waitFor(() => {
      expect(fetchMySubjects).toHaveBeenCalled();
    });

    const select = await screen.findByRole("combobox");

    fireEvent.change(select, {
      target: { value: "1" },
    });

    await waitFor(() => {
      expect(fetchSubjectAnalytics).toHaveBeenCalledWith("1");
    });

    const bestList = await screen.findByTestId(
      "best-performing-list"
    );

    expect(
      within(bestList).getByText("Rahul Kumar")
    ).toBeInTheDocument();

    expect(
      within(bestList).getByText("Anjali Singh")
    ).toBeInTheDocument();

    expect(
      within(bestList).queryByText("Grade 9A")
    ).not.toBeInTheDocument();
  });

  it("allows retry after analytics fails", async () => {
    fetchGlobalStats
      .mockRejectedValueOnce(new Error("API failed"))
      .mockResolvedValueOnce({
        attendance: 85,
        avgLate: 3,
        riskCount: 1,
        lateTime: "N/A",
        totalPresent: 100,
        totalLate: 10,
        totalAbsent: 20,
        topSubjects: [],
      });

    render(<Analytics />);

    const retryButton = await screen.findByRole(
      "button",
      { name: "Retry" }
    );

    fireEvent.click(retryButton);

    await waitFor(() => {
      expect(fetchGlobalStats).toHaveBeenCalledTimes(2);
    });

    expect(
      await screen.findByTestId("best-performing-list")
    ).toBeInTheDocument();
  });

  it("hides previous analytics while the new period is loading", async () => {
    let resolveTrendRequest;

    fetchAttendanceTrend
      .mockResolvedValueOnce({ data: [] })
      .mockReturnValueOnce(
        new Promise((resolve) => {
          resolveTrendRequest = resolve;
        })
      );

    render(<Analytics />);

    // Wait until initial analytics finishes loading.
    expect(
      await screen.findByText("Grade 9A")
    ).toBeInTheDocument();

    // Open the period dropdown using its actual translated label.
    fireEvent.click(
      screen.getByRole("button", {
        name: "analytics.chart.month",
      })
    );

    // Select the Week period.
    fireEvent.click(
      screen.getByRole("button", {
        name: "analytics.chart.week",
      })
    );

    // Skeleton should appear while the new request is pending.
    expect(
      await screen.findByRole("status", {
        name: "Loading analytics",
      })
    ).toBeInTheDocument();

    // Previous results must not be visible.
    expect(
      screen.queryByText("Grade 9A")
    ).not.toBeInTheDocument();

    // Complete the pending request.
    resolveTrendRequest({ data: [] });

    await waitFor(() => {
      expect(fetchAttendanceTrend).toHaveBeenCalledTimes(2);
    });
  });

  it("renders empty states when analytics has no results", async () => {
  fetchTopPerformers.mockResolvedValue({ data: [] });
  fetchClassRisk.mockResolvedValue({ data: [] });

  render(<Analytics />);

  const bestList = await screen.findByTestId(
    "best-performing-list"
  );

  const supportList = screen.getByTestId(
    "needing-support-list"
  );

  expect(bestList).toBeInTheDocument();
  expect(supportList).toBeInTheDocument();

  expect(within(bestList).queryByText("Grade 9A")).not.toBeInTheDocument();
  expect(within(supportList).queryByText("Grade 11C")).not.toBeInTheDocument();
});
});