import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ThemeProvider } from "../../theme/ThemeContext";
import { updateOfflineSession } from "../../utils/offlineStorage";
import Settings from "../Settings";

vi.mock("../../api/settings", () => ({
  getSettings: vi.fn().mockResolvedValue({ profile: {} }),
  patchSettings: vi.fn(),
  uploadAvatar: vi.fn(),
  addSubject: vi.fn(),
  sendLowAttendanceNotice: vi.fn(),
}));
vi.mock("../../api/auth", () => ({
  logout: vi.fn().mockRejectedValue(new Error("offline")),
}));
vi.mock("../../utils/offlineStorage", () => ({ updateOfflineSession: vi.fn() }));

describe("Settings logout", () => {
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
      </MemoryRouter>
    );

    fireEvent.click((await screen.findAllByRole("button", { name: /logout/i }))[0]);
    fireEvent.click(screen.getAllByRole("button", { name: /logout/i }).at(-1));

    await waitFor(() => expect(updateOfflineSession).toHaveBeenCalledTimes(1));
    expect(tokenAtUpdate).toBeNull();
  });
});
