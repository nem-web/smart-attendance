
import React from "react";
import {
  describe,
  it,
  expect,
  vi,
  beforeEach,
  afterEach,
} from "vitest";
import {
  render,
  screen,
  fireEvent,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { ThemeProvider } from "../../theme/ThemeContext";
import { updateOfflineSession } from "../../utils/offlineStorage";
import Settings from "../Settings";

vi.mock("../../api/settings", () => ({
  getSettings: vi.fn(),
  patchSettings: vi.fn(),
  uploadAvatar: vi.fn(),
  addSubject: vi.fn(),
  sendLowAttendanceNotice: vi.fn(),
}));

vi.mock("../../api/auth", () => ({
  logout: vi.fn().mockRejectedValue(new Error("offline")),
}));

vi.mock("../../utils/offlineStorage", () => ({
  updateOfflineSession: vi.fn(),
}));

import { getSettings } from "../../api/settings";

describe("Settings", () => {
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
    localStorage.clear();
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

    fireEvent.click(
      screen.getAllByRole("button", { name: "Credits" })[0],
    );

    await waitFor(() => {
      expect(
        screen.queryByText("settings.credits.send_thanks"),
      ).not.toBeInTheDocument();
    });

    expect(
      screen.queryByRole("button", {
        name: "settings.credits.send_thanks",
      }),
    ).not.toBeInTheDocument();
  });

  it("ends the offline session after the token is removed", async () => {
    localStorage.setItem("token", "token");

    let tokenAtUpdate;

    updateOfflineSession.mockImplementation(() => {
      tokenAtUpdate = localStorage.getItem("token");
    });

    render(
      <MemoryRouter>
        <ThemeProvider>
          <Settings />
        </ThemeProvider>
      </MemoryRouter>,
    );

    fireEvent.click(
      (await screen.findAllByRole("button", { name: /logout/i }))[0],
    );

    fireEvent.click(
      screen.getAllByRole("button", { name: /logout/i }).at(-1),
    );

    await waitFor(() => {
      expect(updateOfflineSession).toHaveBeenCalledTimes(1);
    });

    expect(tokenAtUpdate).toBeNull();
  });
});
