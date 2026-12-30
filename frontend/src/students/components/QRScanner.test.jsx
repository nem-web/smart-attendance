import React from "react";
import { fireEvent, render, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { Html5Qrcode } from "html5-qrcode";
import QRScanner from "./QRScanner";

it("requests the camera on click and permits retry after denial", async () => {
  const cameras = vi.spyOn(Html5Qrcode, "getCameras").mockRejectedValue("Permission denied");
  try {
    render(<QRScanner onScanSuccess={vi.fn()} onClose={vi.fn()} />);
    const button = document.getElementById("html5-qrcode-button-camera-permission");
    expect(button.innerText).toMatch(/request camera permissions/i);
    expect(cameras).not.toHaveBeenCalled();
    fireEvent.click(button);
    await waitFor(() => expect(button).toBeEnabled());
    expect(cameras).toHaveBeenCalledTimes(1);
    fireEvent.click(button);
    await waitFor(() => expect(cameras).toHaveBeenCalledTimes(2));
  } finally {
    cameras.mockRestore();
  }
});
