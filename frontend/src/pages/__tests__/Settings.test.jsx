import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Settings from "../Settings";
import { ThemeProvider } from "../../theme/ThemeContext";

vi.mock("../../api/settings", () => ({
  getSettings: vi.fn(),
  patchSettings: vi.fn(),
  uploadAvatar: vi.fn(),
  addSubject: vi.fn(),
  sendLowAttendanceNotice: vi.fn(),
}));

vi.mock("../../api/auth", () => ({
  logout: vi.fn(),
}));

import { getSettings } from "../../api/settings";

describe("Settings Credits tab", () => {
  beforeEach(() => {
    getSettings.mockResolvedValue({
      name: "Test User",
      email: "test@example.com",
      role: "teacher",
      settings: {},
    });

    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        json: vi.fn().mockResolvedValue([]),
      }),
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("does not display the inert Send Thanks button", async () => {
    render(
      <MemoryRouter>
        <ThemeProvider>
          <Settings />
        </ThemeProvider>
      </MemoryRouter>,
    );

    await waitFor(() => {
      expect(getSettings).toHaveBeenCalled();
    });

    fireEvent.click(screen.getAllByRole("button", { name: "Credits" })[0]);

    await waitFor(() => {
      expect(screen.queryByText("settings.credits.send_thanks")).not.toBeInTheDocument();
    });

    expect(
      screen.queryByRole("button", {
        name: "settings.credits.send_thanks",
      }),
    ).not.toBeInTheDocument();
  });
});