import React from "react";
import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import ErrorBoundary from "../ErrorBoundary";
import * as telemetry from "../../utils/telemetry";

function BrokenComponent() {
  throw new Error("Render crash for student@university.edu");
}

describe("ErrorBoundary", () => {
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders children when no error occurs", () => {
    render(
      <ErrorBoundary>
        <div>Healthy content</div>
      </ErrorBoundary>,
    );
    expect(screen.getByText("Healthy content")).toBeInTheDocument();
  });

  it("catches render errors, shows safe fallback, and reports via telemetry", () => {
    const reportSpy = vi.spyOn(telemetry, "reportClientError").mockReturnValue(null);

    render(
      <ErrorBoundary>
        <BrokenComponent />
      </ErrorBoundary>,
    );

    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.getByText("Something went wrong")).toBeInTheDocument();
    expect(screen.queryByText(/student@university\.edu/i)).not.toBeInTheDocument();
    expect(reportSpy).toHaveBeenCalledWith(
      expect.any(Error),
      { source: "react.error_boundary" },
    );
  });
});
