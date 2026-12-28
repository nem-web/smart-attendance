import { afterEach, describe, expect, it, vi } from "vitest";

describe("socket handshake auth", () => {
  afterEach(() => {
    localStorage.clear();
    vi.resetModules();
  });

  it("sends the stored JWT in the Socket.IO auth callback", async () => {
    localStorage.setItem("token", "jwt-token-123");
    const { default: socket } = await import("../socket");
    const cb = vi.fn();
    socket.auth(cb);
    expect(cb).toHaveBeenCalledWith({ token: "jwt-token-123" });
  });

  it("sends an empty auth object when no token is stored", async () => {
    const { default: socket } = await import("../socket");
    const cb = vi.fn();
    socket.auth(cb);
    expect(cb).toHaveBeenCalledWith({});
  });
});
