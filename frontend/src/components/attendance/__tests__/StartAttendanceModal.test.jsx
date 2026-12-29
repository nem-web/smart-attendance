import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import StartAttendanceModal from "../StartAttendanceModal";

vi.mock("../LiveAttendanceModal", () => ({
  default: () => {
    throw new Error("Live attendance render failed");
  },
}));

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it.each(["Close", "Escape"])("dismisses a failed live attendance dialog via %s", (action) => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.stubGlobal("navigator", {
    geolocation: {
      getCurrentPosition: (success) => success({ coords: { latitude: 0, longitude: 0 } }),
    },
  });
  // jsdom does not implement the native modal dialog lifecycle.
  const create = document.createElement.bind(document);
  vi.spyOn(document, "createElement").mockImplementation((tag, options) => {
    const element = create(tag, options);
    if (tag === "dialog") {
      element.showModal = () => { element.open = true; };
      element.close = () => { element.open = false; };
    }
    return element;
  });
  const onClose = vi.fn();
  render(<button>Start session</button>);
  const opener = screen.getByRole("button", { name: "Start session" });
  opener.focus();
  const modal = render(
    <StartAttendanceModal sessionId="session" subjectId="subject" onClose={onClose} />
  );
  const generate = screen.getByRole("button", { name: "Generate QR" });
  generate.focus();
  fireEvent.click(generate);
  const dialog = screen.getByRole("dialog", { name: "Error loading component" });
  expect(dialog).toHaveAttribute("aria-modal", "true");
  expect(dialog).toHaveAccessibleDescription("Live attendance could not be displayed.");
  if (action === "Escape") {
    fireEvent(dialog, new Event("cancel"));
  } else {
    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
  }
  expect(onClose).toHaveBeenCalledOnce();
  modal.unmount();
  expect(opener).toHaveFocus();
});
