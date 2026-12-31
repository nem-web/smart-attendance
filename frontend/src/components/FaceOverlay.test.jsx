// @vitest-environment jsdom
import React from "react";
import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import FaceOverlay from "./FaceOverlay";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function mountPreview(width, height) {
  const video = document.createElement("video");
  Object.defineProperties(video, {
    videoWidth: { writable: true, value: width },
    videoHeight: { writable: true, value: height },
    clientWidth: { writable: true, value: 640 },
    clientHeight: { writable: true, value: 360 },
  });
  let notify;
  const disconnect = vi.fn();
  vi.stubGlobal("ResizeObserver", class {
    constructor(callback) {
      notify = callback;
    }
    observe() {}
    disconnect = disconnect;
  });
  const videoRef = { current: { video } };
  const faces = [{ box: { top: 80, left: 400, right: 600, bottom: 240 } }];
  const view = render(<FaceOverlay videoRef={videoRef} faces={faces} />);
  return { ...view, video, disconnect, resize: () => act(() => notify()) };
}

it("shows detections when metadata arrives after mount", () => {
  const { container, video, getByText } = mountPreview(0, 0);
  expect(container.firstChild).toBeNull();
  video.videoWidth = 1280;
  video.videoHeight = 720;
  fireEvent.loadedMetadata(video);
  expect(getByText("Unknown").parentElement.style.left).toBe("200px");
});

it("tracks display and source sizes and disconnects on unmount", () => {
  const { video, getByText, resize, unmount, disconnect } = mountPreview(1280, 720);
  const box = getByText("Unknown").parentElement;
  expect(box.style.left).toBe("200px");
  video.clientWidth = 320;
  video.clientHeight = 180;
  resize();
  expect(box.style.left).toBe("100px");
  video.videoWidth = 960;
  fireEvent(video, new Event("resize"));
  // A 4:3 feed in a 16:9 preview adds 40px of padding on the left.
  expect(box.style.left).toBe("140px");
  unmount();
  expect(disconnect).toHaveBeenCalledOnce();
});
